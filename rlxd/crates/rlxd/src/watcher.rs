//! The fleet watcher under rlxd (#105; handoff 3.3 and 7.3): the `fleet` and `board` topics'
//! one publisher, a child rlxd runs while clients follow them.
//!
//! - **When.** A followed `events.subscribe` whose connection is `app`, `cli` or `tui` and
//!   whose `topics` NAME `fleet` or `board` holds an [`Interest`] for as long as its stream
//!   lasts. The first interest starts the child; 30 s ([`LINGER`]) after the last one ends,
//!   rlxd ends it, so a window hidden and shown inside that time restarts nothing. A stream of
//!   every topic (no `topics`), a `remote` one and a replay hold none: a bare `rlxd events
//!   --follow` costs nothing. A test build alone can shorten the 30 s (`debug-methods`).
//! - **The child** is `rlx fleet watch --under-rlxd` (the `rlx` the brain runs:
//!   `install::rlx_to_run`), in a tree of its own (`crate::child`), its stdin rlxd's lines
//!   (`WatchInput`: the topics wanted now) and its stdout its own (`WatchOutput`), its stderr
//!   in `<home>/rlxd/logs/watch.log`. [`PARENT_ENV`] names rlxd's pid to it, which it checks
//!   against its parent's. It ends when its stdin does, so rlxd's SIGKILL ends it; on Windows
//!   its Job does. rlxd registers it in `<home>/daemons/` as kind `fleet_watch`, not
//!   restartable, and ends it before the rlx service and the brain when it stops. It is a
//!   child, not a client: it never keeps rlxd running.
//! - **Supervision** is the brain's (`crate::supervise`): a child that ends while clients
//!   follow is started again after a backoff that doubles from 250 ms to 30 s, and starts
//!   over once one has run 30 s from its hello. A hello of another protocol is
//!   `watcher_incompatible`, and the child is ended.
//! - **What is published.** Only lines that decode (`WatchOutput::read`): five types, every
//!   field known, of the `fleet` and `board` topics alone, after the child's hello, for
//!   `app`, `cli` and `tui` (`Audience::LOCAL`). A line over 64 KiB, or one that does not
//!   decode, is dropped, told once a streak. More than [`BURST`] lines at once, or
//!   [`PER_SECOND`] a second on end, are a flood: what goes past it is dropped, and once the
//!   child has been quiet a second, one `daemon.gap` for each topic it flooded says so.
//! - **Gaps** (`Bus::publish_gap`). Each topic is told from when the child, ready, is told
//!   it is wanted, until the child ends or it is wanted no more. Each time a topic starts to
//!   be told, the first time included, rlxd publishes `daemon.gap {from, to, topics: [it]}`
//!   from where it was last told (this rlxd's first seq, at first) to the gap itself, for
//!   that topic's followers alone: whatever changed meanwhile was never told, and a follower
//!   reads again. `status.watcher.since` is the latest such gap's seq.

use std::collections::BTreeSet;
use std::ffi::OsString;
use std::path::PathBuf;
use std::process::Command;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use rlxd_client::{Home, install};
use rlxd_proto::{
    EnvValues, ErrorBody, WATCH_LINE_MAX, WATCH_PROTOCOL, WATCH_TOPICS, WatchInput, WatchOutput,
    codes, daemon_kinds, watcher_codes,
};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::process::{ChildStdin, ChildStdout};
use tokio::sync::watch;
use tokio::task::JoinHandle;
use tokio::time::{Instant, sleep, sleep_until, timeout};

use crate::bus::{Audience, Bus};
use crate::child::{self, Exit, Tree};
use crate::log::{LogFile, info, warning};
use crate::supervise::{Failures, Record};

/// What names rlxd's pid to the child, which it checks against its parent's.
pub const PARENT_ENV: &str = "RLXD_WATCH_PARENT";

/// What the child runs: `rlx` and these.
pub const CHILD_ARGS: [&str; 3] = ["fleet", "watch", "--under-rlxd"];

/// How long after the last interest ends the child is ended.
pub const LINGER: Duration = Duration::from_secs(30);

/// Test builds only: the linger, in milliseconds, instead of [`LINGER`].
#[cfg(feature = "debug-methods")]
pub const LINGER_ENV: &str = "RLXD_TEST_WATCH_LINGER_MS";

/// The most lines the child may write at once before a flood begins.
pub const BURST: u32 = 600;

/// The lines a second the child may write on end. It coalesces at 0.5 s, two batches a
/// second: this is a batch of 100 agents' changes, with room to spare.
pub const PER_SECOND: u32 = 200;

/// How long the child, flooding, must be quiet before its gap is published.
const FLOOD_QUIET: Duration = Duration::from_secs(1);

/// How long the child, its stdin closed, has to end on its own.
const CHILD_GRACE: Duration = Duration::from_secs(5);

/// How long after a SIGTERM before a SIGKILL.
const KILL_GRACE: Duration = Duration::from_secs(2);

/// How long a write to the child's stdin may take.
const WRITE_WAIT: Duration = Duration::from_secs(2);

/// The log, its size and the old logs kept.
const LOG_NAME: &str = "watch.log";
const LOG_MAX: u64 = 1 << 20;
const LOG_KEEP: u32 = 1;

/// The topics, as [`WATCH_TOPICS`] orders them: how many interests follow each.
type Wanted = [u32; WATCH_TOPICS.len()];

/// The fleet watcher, as rlxd keeps it.
pub struct Watcher {
    shared: Arc<Shared>,
    stop: watch::Sender<bool>,
    task: Mutex<Option<JoinHandle<()>>>,
}

/// What the supervisor, `status` and the interests share.
struct Shared {
    home: Home,
    bus: Arc<Bus>,
    state: Mutex<rlxd_proto::Watcher>,
    wanted: watch::Sender<Wanted>,
    /// For each topic, the seq from which it has not been told, while it is not.
    untold_from: Mutex<[u64; WATCH_TOPICS.len()]>,
    env: watch::Receiver<EnvValues>,
}

impl Shared {
    fn state(&self) -> MutexGuard<'_, rlxd_proto::Watcher> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn untold_from(&self) -> MutexGuard<'_, [u64; WATCH_TOPICS.len()]> {
        self.untold_from
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
    }
}

/// A followed stream's hold on the watcher: its topics wanted while it lasts.
pub struct Interest {
    shared: Arc<Shared>,
    topics: [bool; WATCH_TOPICS.len()],
}

impl Drop for Interest {
    fn drop(&mut self) {
        let topics = self.topics;
        self.shared.wanted.send_modify(|wanted| {
            for (count, follows) in wanted.iter_mut().zip(topics) {
                if follows {
                    *count = count.saturating_sub(1);
                }
            }
        });
    }
}

impl Watcher {
    /// Keeps the home's fleet watcher, on the current runtime, publishing on `bus`: started
    /// once an [`Interest`] asks. `env` is the app's environment, which each start adds to
    /// rlxd's, as the brain's does.
    pub fn start(home: &Home, env: watch::Receiver<EnvValues>, bus: Arc<Bus>) -> Arc<Self> {
        let first = bus.head().saturating_add(1);
        let shared = Arc::new(Shared {
            home: home.clone(),
            bus,
            state: Mutex::new(rlxd_proto::Watcher::default()),
            wanted: watch::Sender::new([0; WATCH_TOPICS.len()]),
            untold_from: Mutex::new([first; WATCH_TOPICS.len()]),
            env,
        });
        let (stop, stopping) = watch::channel(false);
        let task = tokio::spawn(supervise(Arc::clone(&shared), stopping));
        Arc::new(Self {
            shared,
            stop,
            task: Mutex::new(Some(task)),
        })
    }

    /// The hold of a followed stream that names `topics`, for a connection that reads as
    /// `reader`: `None` unless it names `fleet` or `board` and reads as `app`, `cli` or
    /// `tui`.
    pub fn interest(&self, topics: &[String], reader: Audience) -> Option<Interest> {
        if !Audience::LOCAL.holds(reader) {
            return None;
        }
        let follows: [bool; WATCH_TOPICS.len()] =
            std::array::from_fn(|at| topics.iter().any(|named| named == WATCH_TOPICS[at]));
        if !follows.iter().any(|&follows| follows) {
            return None;
        }
        self.shared.wanted.send_modify(|wanted| {
            for (count, follows) in wanted.iter_mut().zip(follows) {
                if follows {
                    *count += 1;
                }
            }
        });
        Some(Interest {
            shared: Arc::clone(&self.shared),
            topics: follows,
        })
    }

    /// `status.watcher`.
    pub fn status(&self) -> rlxd_proto::Watcher {
        let mut state = self.shared.state().clone();
        state.topics = names(*self.shared.wanted.borrow());
        state
    }

    /// Ends the child, if one runs, and waits until it is gone.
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

/// The topics `wanted` follows, in [`WATCH_TOPICS`]'s order.
fn names(wanted: Wanted) -> Vec<String> {
    WATCH_TOPICS
        .iter()
        .zip(wanted)
        .filter(|(_, count)| *count > 0)
        .map(|(topic, _)| (*topic).to_owned())
        .collect()
}

fn any(wanted: &Wanted) -> bool {
    wanted.iter().any(|&count| count > 0)
}

/// The linger: [`LINGER`], or in a test build what [`LINGER_ENV`] says.
fn linger() -> Duration {
    #[cfg(feature = "debug-methods")]
    if let Some(ms) = std::env::var(LINGER_ENV)
        .ok()
        .and_then(|text| text.parse::<u64>().ok())
    {
        return Duration::from_millis(ms);
    }
    LINGER
}

/// How one child's run ended.
enum Ended {
    /// rlxd is stopping.
    Stopping,
    /// Nobody followed for the linger: it was ended.
    Unwanted,
    /// It ended or could not start: why, as `status.watcher.error` says.
    Failed(ErrorBody),
}

/// Runs the child while clients follow, and starts it again whenever it ends while they
/// do, until rlxd stops.
async fn supervise(shared: Arc<Shared>, mut stopping: watch::Receiver<bool>) {
    let mut wanted = shared.wanted.subscribe();
    let mut env = shared.env.clone();
    let mut failures = Failures::default();
    let mut started_once = false;
    loop {
        let asked = tokio::select! {
            biased;
            () = stopped(&mut stopping) => false,
            asked = wanted.wait_for(any) => asked.is_ok(),
        };
        if !asked {
            break;
        }
        let (ended, ready) = run(
            &shared,
            &mut wanted,
            &mut stopping,
            &mut env,
            &mut started_once,
        )
        .await;
        let error = match ended {
            Ended::Stopping => break,
            Ended::Unwanted => {
                failures.clear();
                continue;
            }
            Ended::Failed(error) => error,
        };
        let wait = failures.ended(ready);
        warning!(
            "fleet watcher: {} ({}); starting it again in {} ms",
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
            _ = wanted.wait_for(|wanted| !any(wanted)) => {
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
    state.running = false;
}

/// One child, from its start to its end: how it ended, and when it said its hello.
async fn run(
    shared: &Shared,
    wanted: &mut watch::Receiver<Wanted>,
    stopping: &mut watch::Receiver<bool>,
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
            Ended::Failed(failure(watcher_codes::WATCHER_NOT_FOUND, &message)),
            None,
        );
    };
    let log = match LogFile::open(&shared.home.logs().join(LOG_NAME), LOG_MAX, LOG_KEEP) {
        Ok(log) => Arc::new(Mutex::new(log)),
        Err(e) => {
            let message = format!("its log could not be opened: {e}");
            return (
                Ended::Failed(failure(watcher_codes::WATCHER_START_FAILED, &message)),
                None,
            );
        }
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
    let spawned = match child::spawn(&mut command, log) {
        Ok(spawned) => spawned,
        Err(e) => {
            let message = format!("{} could not start: {e}", program.display());
            return (
                Ended::Failed(failure(watcher_codes::WATCHER_START_FAILED, &message)),
                None,
            );
        }
    };
    if std::mem::replace(started_once, true) {
        shared.state().restarts += 1;
    }
    let pid = spawned.pid;
    info!(
        "fleet watcher: started {} {}, pid {pid}",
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
        "fleet watcher",
        daemon_kinds::FLEET_WATCH,
        pid,
        argv,
    );
    let mut child = Running {
        stdin: spawned.stdin,
        exit: Exit(spawned.exit),
        tree: spawned.tree,
    };
    let mut told = Told::new(shared);
    let outcome = serve(
        shared,
        &mut child,
        spawned.stdout,
        wanted,
        stopping,
        &mut told,
    )
    .await;
    told.untold_all();
    record.leave();
    {
        let mut state = shared.state();
        state.pid = None;
        state.running = false;
        state.since = None;
    }
    outcome
}

/// A child that runs: its stdin (its lifeline), its end, and its tree.
struct Running {
    stdin: Option<ChildStdin>,
    exit: Exit,
    tree: Tree,
}

impl Running {
    /// Ends it: its stdin closed, [`CHILD_GRACE`] to end on its own, then SIGTERM to its
    /// tree, [`KILL_GRACE`], then SIGKILL. How it ended.
    async fn end(&mut self) -> String {
        drop(self.stdin.take());
        if let Ok(said) = timeout(CHILD_GRACE, self.exit.wait()).await {
            return said;
        }
        self.tree.terminate();
        if let Ok(said) = timeout(KILL_GRACE, self.exit.wait()).await {
            return said;
        }
        self.tree.kill();
        self.exit.wait().await
    }
}

/// Which topics are told now, and from where each that is not was last told: the gaps.
struct Told<'a> {
    shared: &'a Shared,
    /// Whether each topic is told now: the child is ready, and the topic wanted.
    now: [bool; WATCH_TOPICS.len()],
    /// For each topic the child flooded, the seq from which what it said was dropped.
    flooded: [Option<u64>; WATCH_TOPICS.len()],
}

impl<'a> Told<'a> {
    fn new(shared: &'a Shared) -> Self {
        Self {
            shared,
            now: [false; WATCH_TOPICS.len()],
            flooded: [None; WATCH_TOPICS.len()],
        }
    }

    /// The child is ready and these topics are wanted: each that starts to be told now
    /// gets its gap, from where it was last told.
    fn tell(&mut self, wanted: Wanted) {
        for (at, topic) in WATCH_TOPICS.iter().enumerate() {
            let tell = wanted[at] > 0;
            if tell == self.now[at] {
                continue;
            }
            self.now[at] = tell;
            if !tell {
                self.untold(at);
                continue;
            }
            let from = self.shared.untold_from()[at];
            match self.shared.bus.publish_gap(Audience::LOCAL, topic, from) {
                Ok(seq) => self.shared.state().since = Some(seq),
                Err(e) => warning!("fleet watcher: the {topic} gap was not published: {e}"),
            }
        }
    }

    /// `topic` is told no more: from the next seq, or from what a flood dropped first.
    fn untold(&mut self, at: usize) {
        let next = self.shared.bus.head().saturating_add(1);
        let from = self.flooded[at]
            .take()
            .map_or(next, |first| first.min(next));
        self.shared.untold_from()[at] = from;
    }

    /// The child ended: nothing is told any more.
    fn untold_all(&mut self) {
        for at in 0..WATCH_TOPICS.len() {
            if self.now[at] {
                self.now[at] = false;
                self.untold(at);
            }
        }
    }

    /// A line of `topic` was dropped in a flood.
    fn drop_in_flood(&mut self, topic: &str) {
        if let Some(at) = WATCH_TOPICS.iter().position(|t| *t == topic) {
            let next = self.shared.bus.head().saturating_add(1);
            self.flooded[at].get_or_insert(next);
        }
    }

    /// The flood is over: one gap for each topic it dropped lines of, while it is told.
    fn flood_over(&mut self) {
        for (at, topic) in WATCH_TOPICS.iter().enumerate() {
            let Some(from) = self.flooded[at] else {
                continue;
            };
            if !self.now[at] {
                continue; // its gap comes when it is told again
            }
            self.flooded[at] = None;
            if let Err(e) = self.shared.bus.publish_gap(Audience::LOCAL, topic, from) {
                warning!("fleet watcher: the {topic} flood's gap was not published: {e}");
            }
        }
    }

    fn flooding(&self) -> bool {
        self.flooded.iter().any(Option::is_some)
    }
}

/// The lines the child may write now: [`BURST`] at once, filled at [`PER_SECOND`].
struct Bucket {
    tokens: f64,
    at: Instant,
}

impl Bucket {
    fn new() -> Self {
        Self {
            tokens: f64::from(BURST),
            at: Instant::now(),
        }
    }

    /// Whether one more line may be published now.
    fn take(&mut self) -> bool {
        let now = Instant::now();
        let filled = now.duration_since(self.at).as_secs_f64() * f64::from(PER_SECOND);
        self.tokens = (self.tokens + filled).min(f64::from(BURST));
        self.at = now;
        if self.tokens < 1.0 {
            return false;
        }
        self.tokens -= 1.0;
        true
    }
}

/// What woke the watcher's supervisor.
enum Next {
    Stop(Ended),
    Ended(String),
    Wanted,
    Lingered,
    FloodQuiet,
    Line(Option<Read>),
}

/// One read of the child's stdout.
enum Read {
    /// A line, its newline taken off.
    Line(Vec<u8>),
    /// A line over [`WATCH_LINE_MAX`], read to its end and dropped.
    TooLong,
}

/// The problems a streak is told once of.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum Problem {
    TooLong,
    Unreadable,
    BeforeHello,
    Flood,
}

/// Reads the child's lines and publishes them, tells it the topics wanted, ends it once
/// nobody has followed for the linger, until it ends or rlxd stops.
async fn serve(
    shared: &Shared,
    child: &mut Running,
    stdout: Option<ChildStdout>,
    wanted: &mut watch::Receiver<Wanted>,
    stopping: &mut watch::Receiver<bool>,
    told: &mut Told<'_>,
) -> (Ended, Option<Instant>) {
    let mut lines = stdout.map(BufReader::new);
    let mut ready: Option<Instant> = None;
    let mut lingering: Option<Instant> = None;
    let mut bucket = Bucket::new();
    let mut last_drop: Option<Instant> = None;
    let mut problems: BTreeSet<Problem> = BTreeSet::new();
    let mut topics = *wanted.borrow_and_update();
    say_topics(child, topics).await;
    if !any(&topics) {
        lingering = Some(Instant::now() + linger()); // all left while it started
    }
    loop {
        let flood_quiet = last_drop
            .filter(|_| told.flooding())
            .map(|at| at + FLOOD_QUIET);
        let next = tokio::select! {
            biased;
            () = stopped(stopping) => Next::Stop(Ended::Stopping),
            said = child.exit.wait() => Next::Ended(said),
            changed = wanted.changed() => match changed {
                Ok(()) => Next::Wanted,
                Err(_) => Next::Stop(Ended::Stopping),
            },
            () = at_or_never(lingering) => Next::Lingered,
            () = at_or_never(flood_quiet) => Next::FloodQuiet,
            line = read_line(&mut lines) => Next::Line(line),
        };
        match next {
            Next::Stop(ended) => {
                let said = child.end().await;
                info!("fleet watcher: stopped ({said})");
                return (ended, ready);
            }
            Next::Ended(said) => {
                let message = format!("it ended ({said})");
                return (
                    Ended::Failed(failure(watcher_codes::WATCHER_EXITED, &message)),
                    ready,
                );
            }
            Next::Wanted => {
                let now = *wanted.borrow_and_update();
                lingering = if any(&now) {
                    None
                } else {
                    lingering.or_else(|| Some(Instant::now() + linger()))
                };
                if now != topics && any(&now) {
                    topics = now;
                    say_topics(child, topics).await;
                    if ready.is_some() {
                        told.tell(topics);
                    }
                }
            }
            Next::Lingered => {
                if !any(&wanted.borrow()) {
                    told.untold_all();
                    let said = child.end().await;
                    info!("fleet watcher: nobody follows: ended ({said})");
                    return (Ended::Unwanted, ready);
                }
                lingering = None;
            }
            Next::FloodQuiet => {
                told.flood_over();
                if problems.remove(&Problem::Flood) {
                    info!("fleet watcher: its flood is over");
                }
            }
            Next::Line(None) => lines = None, // its stdout closed: it is ending
            Next::Line(Some(Read::TooLong)) => {
                problem(
                    &mut problems,
                    Problem::TooLong,
                    "a line over 64 KiB: dropped",
                );
            }
            Next::Line(Some(Read::Line(line))) => match WatchOutput::read(&line) {
                Ok(WatchOutput::Hello {
                    protocol,
                    pid,
                    rlx_version,
                }) => {
                    if protocol != WATCH_PROTOCOL {
                        let said = child.end().await;
                        let message = format!(
                            "it speaks watcher protocol {protocol}, rlxd {WATCH_PROTOCOL}: \
                             rlx and rlxd are of different releases ({said})"
                        );
                        return (
                            Ended::Failed(failure(watcher_codes::WATCHER_INCOMPATIBLE, &message)),
                            ready,
                        );
                    }
                    if ready.is_none() {
                        ready = Some(Instant::now());
                        info!("fleet watcher: pid {pid} runs, rlx {rlx_version}");
                        shared.state().running = true;
                        told.tell(topics);
                    }
                }
                Ok(output) => {
                    let Some((topic, r#type, data)) = output.event() else {
                        continue;
                    };
                    if ready.is_none() {
                        problem(
                            &mut problems,
                            Problem::BeforeHello,
                            "a line before its hello",
                        );
                        continue;
                    }
                    if !bucket.take() {
                        told.drop_in_flood(topic);
                        last_drop = Some(Instant::now());
                        problem(&mut problems, Problem::Flood, "a flood: its lines dropped");
                        continue;
                    }
                    if told.flooding() {
                        // Its gap comes before what follows it: within a second of the last
                        // line dropped, this one goes too; after it, the gap, then this.
                        if last_drop.is_some_and(|at| at.elapsed() < FLOOD_QUIET) {
                            told.drop_in_flood(topic);
                            continue;
                        }
                        told.flood_over();
                    }
                    problems.retain(|p| *p == Problem::Flood);
                    if let Err(e) = shared.bus.publish_to(Audience::LOCAL, topic, r#type, data) {
                        warning!("fleet watcher: {type} was not published: {e}");
                    }
                }
                Err(why) => problem(&mut problems, Problem::Unreadable, &why),
            },
        }
    }
}

/// Tells a problem once a streak: a warning the first time, and nothing after until a line
/// is published again.
fn problem(problems: &mut BTreeSet<Problem>, which: Problem, said: &str) {
    if problems.insert(which) {
        warning!("fleet watcher: {said}");
    }
}

/// Resolves at `at`, or never for `None`.
async fn at_or_never(at: Option<Instant>) {
    match at {
        Some(at) => sleep_until(at).await,
        None => std::future::pending().await,
    }
}

/// The next read of the child's stdout: `None` at its end. A line longer than
/// [`WATCH_LINE_MAX`] is read to its newline and dropped ([`Read::TooLong`]).
async fn read_line(lines: &mut Option<BufReader<ChildStdout>>) -> Option<Read> {
    let Some(reader) = lines.as_mut() else {
        return std::future::pending().await;
    };
    let mut line = Vec::new();
    let read = (&mut *reader)
        .take(WATCH_LINE_MAX as u64 + 1)
        .read_until(b'\n', &mut line)
        .await;
    match read {
        Ok(0) | Err(_) => None,
        Ok(_) if line.last() == Some(&b'\n') => {
            line.pop();
            Some(Read::Line(line))
        }
        Ok(_) if line.len() <= WATCH_LINE_MAX => Some(Read::Line(line)), // the last, unended
        Ok(_) => {
            // Over the bound: the rest of it, to its newline, goes too.
            let mut rest = Vec::new();
            loop {
                rest.clear();
                match (&mut *reader)
                    .take(1 << 16)
                    .read_until(b'\n', &mut rest)
                    .await
                {
                    Ok(0) | Err(_) => return None,
                    Ok(_) if rest.last() == Some(&b'\n') => return Some(Read::TooLong),
                    Ok(_) => {}
                }
            }
        }
    }
}

/// Writes the topics `wanted` on the child's stdin, as one line: a child that does not read
/// it within [`WRITE_WAIT`] misses it, which is logged.
async fn say_topics(child: &mut Running, wanted: Wanted) {
    let Some(stdin) = child.stdin.as_mut() else {
        return;
    };
    let said = WatchInput::Topics {
        topics: names(wanted),
    };
    let mut line = match serde_json::to_vec(&said) {
        Ok(line) => line,
        Err(e) => {
            warning!("fleet watcher: a line for the child could not be made: {e}");
            return;
        }
    };
    line.push(b'\n');
    let written = timeout(WRITE_WAIT, async {
        stdin.write_all(&line).await?;
        stdin.flush().await
    })
    .await;
    match written {
        Ok(Ok(())) => {}
        Ok(Err(e)) => warning!("fleet watcher: the topics could not be written: {e}"),
        Err(_) => {
            warning!("fleet watcher: the child did not read its topics within {WRITE_WAIT:?}")
        }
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
    fn a_bucket_lets_a_burst_through_then_its_rate() {
        let mut bucket = Bucket::new();
        let through = (0..BURST + 10).filter(|_| bucket.take()).count();
        assert!(
            (BURST as usize..BURST as usize + 5).contains(&through),
            "{through}"
        );
    }

    #[test]
    fn the_wanted_topics_are_named_in_order() {
        assert_eq!(names([1, 0]), ["fleet"]);
        assert_eq!(names([0, 2]), ["board"]);
        assert_eq!(names([3, 1]), ["fleet", "board"]);
        assert!(names([0, 0]).is_empty());
    }
}
