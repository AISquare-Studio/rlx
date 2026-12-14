//! The rlx service under rlxd (#19, SP1; handoff addendum 7.1): rlxd runs 0.10.2's
//! Python service as its child, and that child's tray, when asked.
//!
//! - **When.** Only when asked: `rlxd serve --service` (or `--at-login`, what the login
//!   item's hand-over runs), or `service.start` on a running rlxd. Once asked, rlxd keeps
//!   it until rlxd stops, or the child says it ended on purpose (`{"ended": why}`: asked to
//!   quit, or refused to start beside another release). Nothing else starts it: not the
//!   app's start, not `rlxd here --start`, not a named home nobody asked for. What says
//!   the service is meant to run is rlx's (`service_host.start_when_meant`, an install's,
//!   an upgrade's), and rlx asks.
//! - **The child** is `rlx service run --under-rlxd` (the `rlx` the brain runs:
//!   `install::rlx_to_run`), in a tree of its own (`crate::child`), its stdin and stdout
//!   rlxd's pipe (`rlxd_proto::ServiceOutput`, `ServiceInput`), its stderr in
//!   `<home>/rlxd/logs/service.log`. [`PARENT_ENV`] names rlxd's pid to it, which it checks
//!   against its parent's: run any other way, it refuses. It ends when its stdin does, so
//!   rlxd's SIGKILL ends it; on Windows its Job does.
//! - **Supervision** is the brain's (`crate::supervise`): a child that ends without saying
//!   why is started again after a backoff that doubles from 250 ms to 30 s, and starts over
//!   once one has run 30 s from its hello. rlxd registers it in `<home>/daemons/` as kind
//!   `service`, not restartable.
//! - **The tray.** The child decides whether a tray can show, and with what (its argv, the
//!   desktop session's environment); rlxd starts it, in a tree of its own with its stdin a
//!   lifeline, its output in `<home>/rlxd/logs/tray.log`, and says on the child's stdin
//!   when it started and how it ended. The child never starts one itself: one tray.
//! - **The stop**, the reverse of the start, before the brain's: the tray (its stdin
//!   closed, SIGTERM to its group, [`TRAY_GRACE`], then SIGKILL), then the child (its stdin
//!   closed, which it takes as a quit request, [`CHILD_GRACE`] to wind Remote down, then
//!   SIGTERM, [`KILL_GRACE`], then SIGKILL). `rlxd stop` waits 30 s for all of rlxd's stop.
//! - **Stopped or restarted alone** (#101): `service.stop` ends the tray and the child as that
//!   stop does, and wants it no more; `service.restart` ends them and starts the child again
//!   at once. rlxd, and every agent it runs, goes on.
//! - **Native Windows** has no rlx service in this release (`rlx service run` refuses
//!   there): `service.start` starts nothing, and `status.service.error` says
//!   `service_unsupported`. Its logon task starts rlxd all the same (#19, SP3), so rlxd reads
//!   start at login itself there, as the child does elsewhere: `rlx service reconcile` as
//!   rlxd starts and every [`AUTOSTART_EVERY`].

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::path::PathBuf;
use std::process::Command;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError, Weak};
use std::time::Duration;

use rlxd_client::{Home, install};
use rlxd_proto::{
    Autostart, EnvValues, ErrorBody, ServiceInput, ServiceOutput, codes, daemon_kinds,
    service_codes,
};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::process::{ChildStdin, ChildStdout};
use tokio::sync::watch;
use tokio::task::JoinHandle;
use tokio::time::{Instant, sleep, timeout};

use crate::child::{self, Exit, Tree};
use crate::log::{LogFile, info, warning};
use crate::supervise::{Failures, Record};

/// What names rlxd's pid to the child, which it checks against its parent's.
pub const PARENT_ENV: &str = "RLXD_SERVICE_PARENT";

/// What the child runs: `rlx` and these.
pub const CHILD_ARGS: [&str; 3] = ["service", "run", "--under-rlxd"];

/// How long a stopping rlxd gives the child, its stdin closed, to wind its parts down.
pub const CHILD_GRACE: Duration = Duration::from_secs(10);

/// How long a stopping rlxd gives the tray, signalled, to end.
pub const TRAY_GRACE: Duration = Duration::from_secs(3);

/// How long after a SIGTERM before a SIGKILL.
const KILL_GRACE: Duration = Duration::from_secs(2);

/// How long `service.stop` and `service.restart` wait for the child to be gone: longer than
/// its tray's end and its own can take.
const GONE_WAIT: Duration = Duration::from_secs(20);

/// How long, once the child has ended, rlxd reads what it wrote just before.
const DRAIN_WAIT: Duration = Duration::from_millis(500);

/// How long a write to the child's stdin may take.
const WRITE_WAIT: Duration = Duration::from_secs(2);

/// The longest line the child may write; a longer one is passed over.
const MAX_LINE: usize = 1 << 20;

/// How often start at login is read again where no child reads it
/// (`service_rlxd.AUTOSTART_SECONDS`, the child's).
pub const AUTOSTART_EVERY: Duration = Duration::from_secs(600);

/// The logs, and their size and old logs kept.
const LOG_NAME: &str = "service.log";
const TRAY_LOG_NAME: &str = "tray.log";
const LOG_MAX: u64 = 1 << 20;
const LOG_KEEP: u32 = 1;

/// What `NOT_HERE` says in rlx (`service_host.NOT_HERE`).
const UNSUPPORTED: &str =
    "the rlx service runs on macOS and Linux, and on Windows inside WSL, where the fleet runs";

/// The rlx service, as rlxd keeps it.
pub struct Service {
    shared: Arc<Shared>,
    stop: watch::Sender<bool>,
    task: Mutex<Option<JoinHandle<()>>>,
}

/// What the supervisor, `status` and `service.start` share.
struct Shared {
    home: Home,
    state: Mutex<rlxd_proto::Service>,
    wanted: watch::Sender<bool>,
    /// Counted up to start another child now: the one that runs ended, or the wait before
    /// the next one cut short.
    turns: watch::Sender<u64>,
    /// How many children have ended.
    ended: watch::Sender<u64>,
    log: Arc<Mutex<LogFile>>,
    tray_log: Arc<Mutex<LogFile>>,
    /// `status.autostart`, as rlx last said it (#19, SP2).
    autostart: Mutex<Option<Autostart>>,
    /// The app's environment, for an `rlx` this runs.
    env: watch::Receiver<EnvValues>,
}

impl Shared {
    fn state(&self) -> MutexGuard<'_, rlxd_proto::Service> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn autostart_now(&self) -> MutexGuard<'_, Option<Autostart>> {
        self.autostart
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
    }
}

/// How one child's run ended.
enum Ended {
    /// rlxd is stopping.
    Stopping,
    /// It was asked to end alone (`service.stop`, `service.restart`).
    Turned,
    /// It said why it ended, and is not started again until asked.
    OnPurpose(String),
    /// It ended or could not start: why, as `status.service.error` says.
    Failed(ErrorBody),
}

impl Service {
    /// Starts keeping the home's service, on the current runtime: at once when `wanted`
    /// (`rlxd serve --service`), else once [`Service::ask`] asks. `env` is the app's
    /// environment, which each start adds to rlxd's, as the brain's does.
    pub fn start(
        home: &Home,
        env: watch::Receiver<EnvValues>,
        wanted: bool,
        at_login: bool,
    ) -> Result<Arc<Self>, String> {
        let open = |name: &str| {
            let path = home.logs().join(name);
            LogFile::open(&path, LOG_MAX, LOG_KEEP)
                .map(|log| Arc::new(Mutex::new(log)))
                .map_err(|e| format!("cannot open {}: {e}", path.display()))
        };
        let mut state = rlxd_proto::Service::default();
        state.at_login = at_login;
        let shared = Arc::new(Shared {
            home: home.clone(),
            state: Mutex::new(state),
            wanted: watch::Sender::new(false),
            turns: watch::Sender::new(0),
            ended: watch::Sender::new(0),
            log: open(LOG_NAME)?,
            tray_log: open(TRAY_LOG_NAME)?,
            autostart: Mutex::new(None),
            env: env.clone(),
        });
        let (stop, stopping) = watch::channel(false);
        let until = stopping.clone();
        let wants = shared.wanted.subscribe();
        let task = tokio::spawn(supervise(Arc::clone(&shared), wants, stopping, env));
        let service = Arc::new(Self {
            shared,
            stop,
            task: Mutex::new(Some(task)),
        });
        if wanted {
            service.ask();
        }
        if reads_autostart_itself() {
            tokio::spawn(keep_autostart_read(Arc::downgrade(&service), until));
        }
        Ok(service)
    }

    /// `service.start`: runs the service, unless it runs or waits to start again; on
    /// native Windows, nothing. `status.service` then.
    pub fn ask(&self) -> rlxd_proto::Service {
        if cfg!(windows) {
            let mut state = self.shared.state();
            state.wanted = false;
            state.error = Some(failure(service_codes::SERVICE_UNSUPPORTED, UNSUPPORTED));
            return state.clone();
        }
        {
            let mut state = self.shared.state();
            if !state.wanted {
                state.wanted = true;
                state.error = None;
            }
        }
        self.shared.wanted.send_replace(true);
        self.status()
    }

    /// `service.stop`: the service no longer wanted, its tray and its child ended, and
    /// `status.service` once they are gone. rlxd goes on.
    pub async fn end(&self) -> rlxd_proto::Service {
        {
            let mut state = self.shared.state();
            state.wanted = false;
            state.error = None;
        }
        // Read by the supervisor wherever it is: it starts no child, ends the one that runs,
        // or the one it was just about to start.
        self.until_one_ended(|| {
            self.shared.wanted.send_replace(false);
        })
        .await;
        self.status()
    }

    /// `service.restart`: its tray and its child ended, and the child started again at once,
    /// or started when the service was not wanted; `status.service` once the old one is gone.
    pub async fn restart(&self) -> rlxd_proto::Service {
        if !self.shared.state().wanted {
            return self.ask();
        }
        // One asked for between two children is for the one about to start.
        self.until_one_ended(|| self.shared.turns.send_modify(|turn| *turn += 1))
            .await;
        self.status()
    }

    /// Does `ask`, and waits until the child that ran then, if one did, is gone.
    async fn until_one_ended(&self, ask: impl FnOnce()) {
        let mut ended = self.shared.ended.subscribe();
        let before = *ended.borrow_and_update();
        let runs = self.shared.state().pid.is_some();
        ask();
        if runs {
            let gone = ended.wait_for(|ended| *ended > before);
            if timeout(GONE_WAIT, gone).await.is_err() {
                warning!("service: the child was not gone within {GONE_WAIT:?}");
            }
        }
    }

    /// `status.service`.
    pub fn status(&self) -> rlxd_proto::Service {
        self.shared.state().clone()
    }

    /// `status.autostart`, as rlx last said it; `None` before it has.
    pub fn autostart(&self) -> Option<Autostart> {
        *self.shared.autostart_now()
    }

    /// `autostart.refresh`: `rlx --json service reconcile` run now, and what it says kept as
    /// `status.autostart`. `autostart_failed` with rlx's message when it cannot be read.
    pub async fn refresh_autostart(&self) -> Result<Autostart, ErrorBody> {
        let Some(rlx) = crate::autostart::rlx() else {
            return Err(failure(
                service_codes::AUTOSTART_FAILED,
                "no rlx was found beside rlxd, in the install folders or on PATH: reinstall rlx",
            ));
        };
        let home = self.shared.home.clone();
        let values = self.shared.env.borrow().clone();
        let env = crate::child_env::vars(crate::runner::run_env(&values), &[]);
        let told = crate::autostart::Told::Exactly(env);
        let read =
            tokio::task::spawn_blocking(move || crate::autostart::reconcile(&rlx, &home, told))
                .await
                .unwrap_or_else(|e| Err(format!("the read stopped: {e}")));
        match read {
            Ok(autostart) => {
                *self.shared.autostart_now() = Some(autostart);
                Ok(autostart)
            }
            Err(message) => Err(failure(service_codes::AUTOSTART_FAILED, &message)),
        }
    }

    /// Stops the tray and the child, the tray first, and waits until they are gone.
    pub async fn stop(&self) {
        self.stop.send_replace(true);
        let task = self
            .task
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .take();
        if let Some(task) = task {
            let _ = task.await;
        }
    }
}

/// Whether rlxd reads start at login itself: on native Windows, whose rlx service has no
/// child to say it.
#[cfg(not(feature = "debug-methods"))]
fn reads_autostart_itself() -> bool {
    cfg!(windows)
}

/// Test builds: `RLXD_TEST_READS_AUTOSTART=1` too, so the read is tested on every platform.
#[cfg(feature = "debug-methods")]
fn reads_autostart_itself() -> bool {
    cfg!(windows) || std::env::var_os("RLXD_TEST_READS_AUTOSTART").is_some_and(|on| on == "1")
}

/// Reads start at login now and every [`AUTOSTART_EVERY`] until rlxd stops: the choice is
/// written off when the OS took the login item away, never added back (addendum 7.2). A read
/// that fails leaves `status.autostart` as it was, and is said once.
async fn keep_autostart_read(service: Weak<Service>, mut stopping: watch::Receiver<bool>) {
    let mut said = false;
    loop {
        let Some(now) = service.upgrade() else {
            return;
        };
        let read = tokio::select! {
            biased;
            () = stopped(&mut stopping) => return,
            read = now.refresh_autostart() => read,
        };
        drop(now);
        match read {
            Ok(_) => said = false,
            Err(error) if !said => {
                info!("start at login was not read: {}", error.message);
                said = true;
            }
            Err(_) => {}
        }
        if timeout(AUTOSTART_EVERY, stopped(&mut stopping))
            .await
            .is_ok()
        {
            return;
        }
    }
}

/// Runs the child whenever it is wanted, and starts it again whenever it ends without
/// saying why, until rlxd stops.
async fn supervise(
    shared: Arc<Shared>,
    mut wanted: watch::Receiver<bool>,
    mut stopping: watch::Receiver<bool>,
    mut env: watch::Receiver<EnvValues>,
) {
    let mut failures = Failures::default();
    let mut started_once = false;
    let mut turns = shared.turns.subscribe();
    loop {
        let asked = tokio::select! {
            biased;
            () = stopped(&mut stopping) => false,
            asked = wanted.wait_for(|wanted| *wanted) => asked.is_ok(),
        };
        if !asked {
            break;
        }
        turns.borrow_and_update(); // every turn until now is this child's start
        let mut asks = Asks {
            stopping: &mut stopping,
            wanted: &mut wanted,
            turns: &mut turns,
        };
        let (ended, ready) = run(&shared, &mut asks, &mut env, &mut started_once).await;
        shared.ended.send_modify(|ended| *ended += 1);
        let error = match ended {
            Ended::Stopping => break,
            Ended::Turned => {
                failures.clear();
                continue;
            }
            Ended::OnPurpose(why) => {
                info!("service: it ended on purpose: {why}");
                failures.clear();
                shared.wanted.send_replace(false);
                let mut state = shared.state();
                state.wanted = false;
                state.error = Some(failure(service_codes::SERVICE_ENDED, &why));
                continue;
            }
            Ended::Failed(error) => error,
        };
        let wait = failures.ended(ready);
        warning!(
            "service: {} ({}); starting it again in {} ms",
            error.message,
            error.code,
            wait.as_millis()
        );
        {
            let mut state = shared.state();
            state.error = Some(error);
            state.backoff_ms = Some(u64::try_from(wait.as_millis()).unwrap_or(u64::MAX));
        }
        let waited = tokio::select! {
            () = sleep(wait) => true,
            () = turned(&mut turns) => {
                failures.clear();
                true
            }
            () = unwanted(&mut wanted) => {
                failures.clear();
                true
            }
            () = stopped(&mut stopping) => false,
        };
        shared.state().backoff_ms = None;
        if !waited {
            break;
        }
    }
    let mut state = shared.state();
    state.pid = None;
    state.tray_pid = None;
}

/// One child, from its start to its end: how it ended, and when it said its hello.
async fn run(
    shared: &Shared,
    asks: &mut Asks<'_>,
    env: &mut watch::Receiver<EnvValues>,
    started_once: &mut bool,
) -> (Ended, Option<Instant>) {
    let beside = std::env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(PathBuf::from));
    let Some(program) = install::rlx_to_run(beside.as_deref()) else {
        let message = match std::env::var_os(install::RLX_BIN_ENV).filter(|v| !v.is_empty()) {
            Some(named) => format!(
                "{} names no program: {}",
                install::RLX_BIN_ENV,
                PathBuf::from(named).display()
            ),
            None => "no rlx was found beside rlxd, in the install folders or on PATH: \
                     reinstall rlx"
                .to_owned(),
        };
        return (
            Ended::Failed(failure(service_codes::SERVICE_NOT_FOUND, &message)),
            None,
        );
    };
    let values = env.borrow_and_update().clone();
    let mut added = crate::runner::run_env(&values);
    added.push((
        OsString::from(PARENT_ENV),
        OsString::from(std::process::id().to_string()),
    ));
    let mut command = Command::new(&program);
    command
        .args(CHILD_ARGS)
        .current_dir(shared.home.root())
        // Nothing of rlxd's own but the allowlist (hub #4436).
        .env_clear()
        .envs(crate::child_env::vars(added, &[]));
    let spawned = match child::spawn(&mut command, Arc::clone(&shared.log)) {
        Ok(spawned) => spawned,
        Err(e) => {
            let message = format!("{} could not start: {e}", program.display());
            return (
                Ended::Failed(failure(service_codes::SERVICE_START_FAILED, &message)),
                None,
            );
        }
    };
    if std::mem::replace(started_once, true) {
        shared.state().restarts += 1;
    }
    let pid = spawned.pid;
    info!(
        "service: started {} {}, pid {pid}",
        program.display(),
        CHILD_ARGS.join(" ")
    );
    {
        let mut state = shared.state();
        state.pid = Some(pid);
        state.error = None;
    }
    let mut argv = vec![program.display().to_string()];
    argv.extend(CHILD_ARGS.iter().map(|&arg| arg.to_owned()));
    let record = Record::keep(
        shared.home.clone(),
        "service",
        daemon_kinds::SERVICE,
        pid,
        argv,
    );
    let mut child = Running {
        stdin: spawned.stdin,
        exit: Exit(spawned.exit),
        tree: spawned.tree,
    };
    let outcome = serve(shared, &mut child, spawned.stdout, asks).await;
    record.leave();
    shared.state().pid = None;
    outcome
}

/// A child or a tray that runs: its stdin (its lifeline), its end, and its tree.
struct Running {
    stdin: Option<ChildStdin>,
    exit: Exit,
    tree: Tree,
}

impl Running {
    /// Ends it: its stdin closed, `grace` to end on its own, then SIGTERM to its tree,
    /// [`KILL_GRACE`], then SIGKILL. How it ended.
    async fn end(&mut self, grace: Duration, signal_first: bool) -> String {
        drop(self.stdin.take());
        if signal_first {
            self.tree.terminate();
        }
        if let Ok(said) = timeout(grace, self.exit.wait()).await {
            return said;
        }
        if !signal_first {
            self.tree.terminate();
            if let Ok(said) = timeout(KILL_GRACE, self.exit.wait()).await {
                return said;
            }
        }
        self.tree.kill();
        self.exit.wait().await
    }
}

/// Reads the child's lines, starts and stops its tray, until it ends or rlxd stops.
async fn serve(
    shared: &Shared,
    child: &mut Running,
    stdout: Option<ChildStdout>,
    asks: &mut Asks<'_>,
) -> (Ended, Option<Instant>) {
    let mut lines = stdout.map(BufReader::new);
    let mut tray: Option<Running> = None;
    let mut ready: Option<Instant> = None;
    let mut on_purpose: Option<String> = None;
    loop {
        let next = tokio::select! {
            biased;
            () = stopped(asks.stopping) => Next::Stop(Ended::Stopping),
            () = unwanted(asks.wanted) => Next::Stop(Ended::Turned),
            () = turned(asks.turns) => Next::Stop(Ended::Turned),
            said = child.exit.wait() => Next::Ended(said),
            said = tray_ended(&mut tray) => Next::TrayEnded(said),
            line = read_line(&mut lines) => Next::Line(line),
        };
        match next {
            Next::Stop(ended) => {
                end_tray(shared, &mut tray, None).await;
                let said = child.end(CHILD_GRACE, false).await;
                info!("service: stopped ({said})");
                return (ended, ready);
            }
            Next::Ended(said) => {
                end_tray(shared, &mut tray, None).await;
                // What it wrote just before it ended, such as why it ended, is read first:
                // its exit can be seen before its last lines are.
                while lines.is_some() {
                    match timeout(DRAIN_WAIT, read_line(&mut lines)).await {
                        Ok(Some(line)) => {
                            if let Ok(ServiceOutput::Ended(why)) = serde_json::from_slice(&line) {
                                on_purpose = Some(why);
                            }
                        }
                        Ok(None) | Err(_) => lines = None,
                    }
                }
                let ended = match on_purpose {
                    Some(why) => Ended::OnPurpose(why),
                    None => Ended::Failed(failure(
                        service_codes::SERVICE_EXITED,
                        &format!("it ended ({said})"),
                    )),
                };
                return (ended, ready);
            }
            Next::TrayEnded(said) => {
                tray = None;
                shared.state().tray_pid = None;
                info!("service: the tray ended ({said})");
                let code = exit_code(&said);
                say(child, &ServiceInput::TrayEnded { code, said }).await;
            }
            Next::Line(None) => {
                // Its stdout closed: it is ending, which its exit says.
                lines = None;
            }
            Next::Line(Some(line)) => match serde_json::from_slice::<ServiceOutput>(&line) {
                Ok(ServiceOutput::Hello { pid, rlx_version }) => {
                    ready = Some(Instant::now());
                    info!("service: pid {pid} runs, rlx {rlx_version}");
                }
                Ok(ServiceOutput::Tray(asked)) => {
                    end_tray(shared, &mut tray, Some(child)).await;
                    if let Some(asked) = asked {
                        tray = start_tray(shared, child, asked.argv, asked.env).await;
                    }
                }
                Ok(ServiceOutput::Ended(why)) => on_purpose = Some(why),
                Ok(ServiceOutput::Autostart(autostart)) => {
                    *shared.autostart_now() = Some(autostart);
                }
                Err(_) => warning!(
                    "service: it wrote a line of {} bytes rlxd cannot read: passed over",
                    line.len()
                ),
            },
        }
    }
}

/// What woke the service's supervisor.
enum Next {
    /// rlxd stops, or the child alone does (`service.stop`, `service.restart`).
    Stop(Ended),
    /// The child ended, so.
    Ended(String),
    /// The tray ended, so.
    TrayEnded(String),
    /// A line from the child, or its stdout's end.
    Line(Option<Vec<u8>>),
}

/// Starts the tray the child asked for, and says so on its stdin: `None` when it could
/// not start, which is said too.
async fn start_tray(
    shared: &Shared,
    child: &mut Running,
    argv: Vec<String>,
    env: BTreeMap<String, String>,
) -> Option<Running> {
    let Some((program, args)) = argv.split_first() else {
        let message = "it asked for a tray with no program".to_owned();
        say(child, &ServiceInput::TrayFailed { message }).await;
        return None;
    };
    let mut command = Command::new(program);
    // Exactly what the child computed: the desktop session's display and bus, as now.
    command
        .args(args)
        .current_dir(shared.home.root())
        .env_clear()
        .envs(env);
    match child::spawn(&mut command, Arc::clone(&shared.tray_log)) {
        Ok(spawned) => {
            let pid = spawned.pid;
            if let Some(stdout) = spawned.stdout {
                tokio::spawn(child::log_lines(stdout, Arc::clone(&shared.tray_log)));
            }
            info!("service: started the tray, pid {pid}");
            shared.state().tray_pid = Some(pid);
            say(child, &ServiceInput::TrayStarted { pid }).await;
            Some(Running {
                stdin: spawned.stdin,
                exit: Exit(spawned.exit),
                tree: spawned.tree,
            })
        }
        Err(e) => {
            let message = format!("{program} could not start: {e}");
            warning!("service: the tray {message}");
            say(child, &ServiceInput::TrayFailed { message }).await;
            None
        }
    }
}

/// Ends the tray, if one runs, and says how on the child's stdin (`child`), when the child
/// is there to hear it.
async fn end_tray(shared: &Shared, tray: &mut Option<Running>, child: Option<&mut Running>) {
    let Some(mut running) = tray.take() else {
        return;
    };
    let said = running.end(TRAY_GRACE, true).await;
    shared.state().tray_pid = None;
    info!("service: stopped the tray ({said})");
    if let Some(child) = child {
        let code = exit_code(&said);
        say(child, &ServiceInput::TrayEnded { code, said }).await;
    }
}

/// Resolves once the tray ends, with how; never while none runs.
async fn tray_ended(tray: &mut Option<Running>) -> String {
    match tray.as_mut() {
        Some(running) => running.exit.wait().await,
        None => std::future::pending().await,
    }
}

/// The next line of the child's stdout, without its newline: `None` at its end. A line
/// longer than [`MAX_LINE`] is returned cut, and so passed over as unreadable.
async fn read_line(lines: &mut Option<BufReader<ChildStdout>>) -> Option<Vec<u8>> {
    let Some(reader) = lines.as_mut() else {
        return std::future::pending().await;
    };
    let mut line = Vec::new();
    match reader
        .take(MAX_LINE as u64)
        .read_until(b'\n', &mut line)
        .await
    {
        Ok(0) | Err(_) => None,
        Ok(_) => {
            if line.last() == Some(&b'\n') {
                line.pop();
            }
            Some(line)
        }
    }
}

/// Writes `said` on the child's stdin, as one line: a child that does not read it within
/// [`WRITE_WAIT`] misses it, which is logged.
async fn say(child: &mut Running, said: &ServiceInput) {
    let Some(stdin) = child.stdin.as_mut() else {
        return;
    };
    let mut line = match serde_json::to_vec(said) {
        Ok(line) => line,
        Err(e) => {
            warning!("service: a line for the child could not be made: {e}");
            return;
        }
    };
    line.push(b'\n');
    let written = timeout(WRITE_WAIT, async {
        stdin.write_all(&line).await?;
        stdin.flush().await
    })
    .await;
    if !matches!(written, Ok(Ok(()))) {
        warning!("service: the child did not take a line on its stdin");
    }
}

/// The exit code `said` names (`exit status: 4`, Windows' `exit code: 4`), if any.
fn exit_code(said: &str) -> Option<i32> {
    said.strip_prefix("exit status: ")
        .or_else(|| said.strip_prefix("exit code: "))
        .and_then(|code| code.trim().parse().ok())
}

/// What ends a child that runs: rlxd stopping, the service no longer wanted
/// (`service.stop`), or a turn (`service.restart`).
struct Asks<'a> {
    stopping: &'a mut watch::Receiver<bool>,
    wanted: &'a mut watch::Receiver<bool>,
    turns: &'a mut watch::Receiver<u64>,
}

/// Resolves while the service is not wanted, so a stop is heard whenever it came.
async fn unwanted(wanted: &mut watch::Receiver<bool>) {
    if wanted.wait_for(|wanted| !*wanted).await.is_err() {
        std::future::pending().await
    }
}

/// Resolves once another child is asked for; never when nothing can ask any more.
async fn turned(turns: &mut watch::Receiver<u64>) {
    if turns.changed().await.is_err() {
        std::future::pending().await
    }
}

async fn stopped(stopping: &mut watch::Receiver<bool>) {
    let _ = stopping.wait_for(|stop| *stop).await;
}

fn failure(code: &str, message: &str) -> ErrorBody {
    ErrorBody::new(code, message).unwrap_or_else(|_| {
        ErrorBody::new(codes::INTERNAL, "an error with no message").expect("a valid error")
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_exit_code_is_read_from_how_a_child_ended() {
        assert_eq!(exit_code("exit status: 4"), Some(4));
        assert_eq!(exit_code("exit code: 3"), Some(3));
        assert_eq!(exit_code("signal: 15 (SIGTERM)"), None);
    }
}
