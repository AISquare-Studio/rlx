//! The PTY host (handoff 0.11.0, 1.4): processes on pseudo-terminals rlxd holds, as tmux
//! held the fleet's panes, so they outlive every client. ConPTY on Windows.
//!
//! - **A PTY** is a process on a pseudo-terminal, its screen (`crate::vt`, which
//!   prints as tmux's `capture-pane -e -p` does), and three threads: one reads the
//!   process's output into the screen, one writes its input in order, and one waits for
//!   it to end. A process that ends keeps its last screen and exit status until
//!   `pty.kill`, as tmux's `remain-on-exit on` keeps a pane.
//! - **Every PTY is the home's.** One spawned by any connection is in every connection's
//!   `pty.list`; each has 128 random bits for its id. Each has an [`Audience`] too, the
//!   roles that see it: everyone, but for a connector sign-in's ([`Host::spawn_sign_in`],
//!   `connectors.login`'s), whose screen holds the sign-in URL with its OAuth state, and
//!   which only `app`, `cli` and `tui` see ([`Audience::LOCAL`], hub #4416). A PTY is
//!   listed only for the roles that see it ([`Host::list`]).
//! - **No PTY's events reach `remote`** in 0.11.0 (hub #4574): every PTY's `pty.output`
//!   and `pty.exited` go to `app`, `cli` and `tui` alone ([`EVENTS`], [`Bus::publish_to`]),
//!   as `remote` may call `pty.list` and no other PTY method. The fleet's panes it will
//!   read with 1.8, through a dedicated gated verb.
//! - **Keys are tmux's** (`keys`): a name is read as `send-keys` reads it, and sent as
//!   tmux sends it, honouring the program's modes; a name tmux doesn't know is typed.
//! - **Writes queue**, in order, behind the program's own replies to its queries: a
//!   `pty.write` returns once its bytes are queued, as tmux's `send-keys` returns once
//!   they are buffered. A program that reads none of them stops taking more at 16 MiB.
//! - **`pty.kill`** sends SIGHUP and SIGTERM to the process's whole group, SIGKILL to
//!   what is left after two seconds, and returns once the group is gone. A process that
//!   left the group itself is not ended, as under tmux.
//! - **Limits:** [`MAX_PTYS`] PTYs a home, the exited ones included ([`max_ptys`]), and
//!   [`SCROLLBACK`] lines of history each.

pub mod keys;
#[cfg(unix)]
mod unix;
#[cfg(windows)]
mod windows;

pub use keys::paste;
#[cfg(windows)]
pub use windows::shim;

use std::ffi::OsString;
use std::io::{Read, Write};
use std::panic::{self, AssertUnwindSafe};
use std::path::Path;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, OnceLock, Weak, mpsc};
use std::time::{Duration, Instant};

use portable_pty::{CommandBuilder, MasterPty, PtySize, native_pty_system};
use rlxd_proto::{
    MAX_PTY_LABEL, MAX_PTY_SCROLLBACK, PtyClaimSizeParams, PtyCursor, PtyExited, PtyInfo, PtyInput,
    PtyKillParams, PtyList, PtyMainScreen, PtyModes, PtyOutput, PtyRef, PtyResizeParams,
    PtyResized, PtyScreen, PtyScreenParams, PtySpawnParams, PtyWriteParams, VERSION, event_types,
    pty_errors, topics,
};

use crate::bus::{Audience, Bus, Line};
use crate::clock;
use crate::log::{error, info, warning};
use crate::vt::{self, Terminal};

/// The most PTYs a home holds, live and exited.
pub const MAX_PTYS: usize = 64;

/// Who reads every PTY's events, `pty.output` and `pty.exited`, whoever sees the PTY:
/// `app`, `cli` and `tui`, never `remote` (hub #4574). A PTY's screen is whatever its
/// program prints, so in 0.11.0 `remote` reads none, as it calls no `pty.screen` or
/// `pty.subscribe`.
pub const EVENTS: Audience = Audience::LOCAL;

/// The most PTYs this rlxd's home holds: [`MAX_PTYS`]. A test build takes a smaller
/// `RLXD_TEST_MAX_PTYS` (1 to [`MAX_PTYS`]), so the check of the cap needs no 64
/// pseudo-terminals at once on a shared machine.
pub fn max_ptys() -> usize {
    static MAX: std::sync::OnceLock<usize> = std::sync::OnceLock::new();
    *MAX.get_or_init(|| limit(test_max_ptys().as_deref()))
}

/// The limit `named` asks for, when it is a number from 1 to [`MAX_PTYS`]; else
/// [`MAX_PTYS`].
fn limit(named: Option<&str>) -> usize {
    named
        .and_then(|n| n.parse().ok())
        .filter(|n| (1..=MAX_PTYS).contains(n))
        .unwrap_or(MAX_PTYS)
}

/// Test builds only: `RLXD_TEST_MAX_PTYS`.
#[cfg(feature = "debug-methods")]
fn test_max_ptys() -> Option<String> {
    std::env::var("RLXD_TEST_MAX_PTYS").ok()
}

/// A release build holds [`MAX_PTYS`].
#[cfg(not(feature = "debug-methods"))]
fn test_max_ptys() -> Option<String> {
    None
}

/// Test builds only: with `RLXD_TEST_PTY_OUTLIVES_KILL` set, `pty.kill` ends no process, as
/// for one that outlives it, until it closes the terminal.
#[cfg(feature = "debug-methods")]
fn outlives_kill() -> bool {
    std::env::var_os("RLXD_TEST_PTY_OUTLIVES_KILL").is_some()
}

/// A release build ends what it kills.
#[cfg(not(feature = "debug-methods"))]
fn outlives_kill() -> bool {
    false
}

/// The lines of history each PTY keeps, as the fleet's tmux does (`history-limit`).
pub const SCROLLBACK: u32 = MAX_PTY_SCROLLBACK;

/// The most input queued for a program that isn't reading it.
const MAX_QUEUED: usize = 16 << 20;

/// How long `pty.kill` waits after SIGTERM before SIGKILL, and then for the group to go.
const KILL_GRACE: Duration = Duration::from_secs(2);

/// How long the end of a process waits for its last output to reach the screen.
const DRAIN: Duration = Duration::from_millis(500);

/// How much one read of a PTY's output takes: one `pty.output` event's worth at most.
const READ_CHUNK: usize = 32 << 10;

/// Why a PTY call was refused.
#[derive(Debug)]
pub enum Refused {
    /// The home holds [`max_ptys`] already.
    TooMany,
    /// No PTY has that id.
    Unknown(String),
    /// The PTY's process has ended.
    Exited(String),
    /// The process could not be started: why.
    SpawnFailed(String),
    /// The params can't be acted on: why.
    Invalid(String),
    /// The program is not reading its input, and the queue is full.
    Busy(String),
    /// The PTY's screen model failed, and rlxd is ending it, or has.
    ScreenFailed(String),
    /// Another connection owns the PTY's size: the PTY, and that client's name.
    SizeOwned(String, String),
}

impl std::fmt::Display for Refused {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::TooMany => write!(f, "the home holds {MAX_PTYS} ptys, the most it may"),
            Self::Unknown(id) => write!(f, "no pty {id}"),
            Self::Exited(id) => write!(f, "pty {id}'s process has ended"),
            Self::SizeOwned(id, client) => write!(f, "{client} owns pty {id}'s size"),
            Self::SpawnFailed(why)
            | Self::Invalid(why)
            | Self::Busy(why)
            | Self::ScreenFailed(why) => f.write_str(why),
        }
    }
}

/// How a PTY's process ended.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Exit {
    status: u32,
    signal: Option<u32>,
}

/// A connection, as it may own the size of a PTY ([`Host::claim_size`]). What it owns is
/// its own only while this lives, so it must be dropped with the connection.
pub struct Claimant {
    client: String,
    connected: Arc<()>,
}

impl Claimant {
    /// A connection whose `hello` named `client`, which can be any text: the name is kept as
    /// `pty.list` prints one, 1 to 128 characters and none of them a control character.
    pub fn new(client: &str) -> Self {
        let shown: String = client
            .chars()
            .filter(|c| !c.is_control())
            .take(MAX_PTY_LABEL)
            .collect();
        Self {
            client: if shown.is_empty() {
                "unnamed".to_owned()
            } else {
                shown
            },
            connected: Arc::new(()),
        }
    }
}

/// Who owns a PTY's size: gone with its connection, whatever ended that.
struct SizeOwner {
    client: String,
    connection: Weak<()>,
}

/// What a PTY's threads share, under its lock.
struct State {
    terminal: Terminal,
    exit: Option<Exit>,
    /// The output is read to its end: the terminal closed.
    drained: bool,
    /// Why rlxd is ending the process itself, once it is: [`pty_errors`].
    error: Option<&'static str>,
    /// When the program last printed (RFC 3339 UTC), for `pty.list` (#88).
    last_output_at: Option<String>,
    /// Who claimed its size last, if any: [`State::size_owner`] says whether it still is.
    claimed: Option<SizeOwner>,
}

impl State {
    /// Who owns the size, while that connection lasts.
    fn size_owner(&self) -> Option<&SizeOwner> {
        self.claimed
            .as_ref()
            .filter(|owner| owner.connection.strong_count() > 0)
    }

    /// Its name, as a list and a screen say it.
    fn owner_name(&self) -> Option<String> {
        self.size_owner().map(|owner| owner.client.clone())
    }

    /// Runs `work` on the screen model, which is `doing` it, for the PTY `id`.
    ///
    /// A panic there, a bug that a program's output found, stays this PTY's: the model,
    /// which may be half-changed, is set aside for a blank one the same size, `error`
    /// says why, and `None` tells the caller to end the PTY with [`ending`]. Neither rlxd
    /// nor its other PTYs see it. The PTY's lock is not poisoned either, as the panic
    /// never unwinds past its guard. (rlxd is built to unwind on a panic, cargo's
    /// default: with `panic = "abort"` there would be nothing to catch.)
    fn on_screen<R>(
        &mut self,
        id: &str,
        doing: &str,
        work: impl FnOnce(&mut Terminal) -> R,
    ) -> Option<R> {
        let terminal = &mut self.terminal;
        let payload = match panic::catch_unwind(AssertUnwindSafe(|| work(terminal))) {
            Ok(done) => return Some(done),
            Err(payload) => payload,
        };
        let why = payload
            .downcast_ref::<&str>()
            .map(|why| (*why).to_owned())
            .or_else(|| payload.downcast_ref::<String>().cloned())
            .unwrap_or_else(|| "a panic with no message".to_owned());
        let (cols, rows) = self.terminal.size();
        self.terminal = Terminal::new(cols, rows, SCROLLBACK, VERSION);
        self.error = Some(pty_errors::SCREEN_FAILED);
        error!("pty {id}: the screen model failed {doing}: {why}. Ending this pty alone");
        None
    }
}

/// One PTY.
struct Pty {
    id: String,
    label: Option<String>,
    argv: Vec<String>,
    cwd: String,
    pid: u32,
    started_at: String,
    state: Mutex<State>,
    changed: Condvar,
    master: Mutex<Option<Box<dyn MasterPty + Send>>>,
    input: Mutex<Option<mpsc::Sender<Vec<u8>>>>,
    queued: Arc<AtomicUsize>,
    /// The process has ended: known without the state's lock, which the reader can hold
    /// a while on a heavy write.
    exited: AtomicBool,
    /// rlxd is ending the PTY: the reader takes no more of its output.
    ending: AtomicBool,
    /// Who sees it: who has it in `pty.list` and may call it. Its events are [`EVENTS`]'s.
    audience: Audience,
    /// The Job Object that holds the PTY's processes.
    #[cfg(windows)]
    job: windows::Job,
    /// Its own first process, the shim, which is in no job as it starts.
    #[cfg(windows)]
    shim: Mutex<Box<dyn portable_pty::ChildKiller + Send + Sync>>,
    /// Its `pty.exited`, once published: what a stream of it says last.
    end: Arc<OnceLock<Line>>,
}

impl Pty {
    fn state(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|p| p.into_inner())
    }

    /// Publishes its event of `type`, for [`EVENTS`], whoever sees the PTY.
    fn publish(&self, bus: &Bus, r#type: &str, data: rlxd_proto::Data) -> Result<u64, String> {
        bus.publish_to(EVENTS, topics::PTY, r#type, data)
            .map_err(|e| e.to_string())
    }

    /// Queues `bytes` for the program, after what is queued already.
    fn send(&self, bytes: Vec<u8>) -> Result<(), Refused> {
        if bytes.is_empty() {
            return Ok(());
        }
        let input = self.input.lock().unwrap_or_else(|p| p.into_inner());
        let Some(input) = input.as_ref() else {
            return Err(Refused::Exited(self.id.clone()));
        };
        let len = bytes.len();
        if self.queued.load(Ordering::Acquire) + len > MAX_QUEUED {
            return Err(Refused::Busy(format!(
                "pty {} isn't reading its input: {} bytes wait already",
                self.id,
                self.queued.load(Ordering::Acquire)
            )));
        }
        self.queued.fetch_add(len, Ordering::AcqRel);
        input
            .send(bytes)
            .map_err(|_| Refused::Exited(self.id.clone()))
    }

    fn info(&self) -> Result<PtyInfo, Refused> {
        let state = self.state();
        let (cols, rows) = state.terminal.size();
        let info = PtyInfo::new(
            &self.id,
            self.argv.clone(),
            &self.cwd,
            self.pid,
            cols,
            rows,
            &self.started_at,
        )
        .and_then(|info| info.with_label(self.label.clone()));
        let info = match state.exit {
            Some(exit) => info.and_then(|info| info.with_exit(exit.status, exit.signal)),
            None => info,
        };
        info.and_then(|info| info.with_error(state.error.map(str::to_owned)))
            .and_then(|info| info.with_last_output(state.last_output_at.clone()))
            .and_then(|info| info.with_size_owner(state.owner_name()))
            .map_err(|e| Refused::Invalid(e.to_string()))
    }
}

/// The home's PTYs.
pub struct Host {
    ptys: Mutex<Vec<Arc<Pty>>>,
    bus: Arc<Bus>,
    /// Bumped each time a PTY goes, so a stream watching one can end.
    gone: tokio::sync::watch::Sender<u64>,
}

impl Host {
    /// No PTYs yet; each one's end is published on `bus`.
    pub fn new(bus: Arc<Bus>) -> Self {
        Self {
            ptys: Mutex::new(Vec::new()),
            bus,
            gone: tokio::sync::watch::Sender::new(0),
        }
    }

    /// Changes each time a PTY goes.
    pub fn gone(&self) -> tokio::sync::watch::Receiver<u64> {
        self.gone.subscribe()
    }

    /// Whether the PTY `id` is still the home's.
    pub fn exists(&self, id: &str) -> bool {
        self.ptys().iter().any(|pty| pty.id == id)
    }

    /// Where the PTY `id`'s `pty.exited` is once it is published, for a stream of it to
    /// keep past the PTY itself.
    pub fn end_of(&self, id: &str) -> Result<Arc<OnceLock<Line>>, Refused> {
        Ok(Arc::clone(&self.find(id)?.end))
    }

    /// How many PTYs' processes run, whoever sees them: a sign-in's too.
    pub fn live(&self) -> usize {
        let ptys = self.ptys();
        ptys.iter()
            .filter(|pty| !pty.exited.load(Ordering::Acquire))
            .count()
    }

    fn ptys(&self) -> MutexGuard<'_, Vec<Arc<Pty>>> {
        self.ptys.lock().unwrap_or_else(|p| p.into_inner())
    }

    fn find(&self, id: &str) -> Result<Arc<Pty>, Refused> {
        self.ptys()
            .iter()
            .find(|pty| pty.id == id)
            .cloned()
            .ok_or_else(|| Refused::Unknown(id.to_owned()))
    }

    /// Starts `params.argv` on a new PTY everyone sees, for `who`, as logged.
    pub fn spawn(&self, params: &PtySpawnParams, who: &str) -> Result<PtyRef, Refused> {
        self.start(params, who, Audience::EVERYONE)
    }

    /// Starts `params.argv` on a new PTY for a connector sign-in, for `who`: one only
    /// `app`, `cli` and `tui` see ([`Audience::LOCAL`]).
    pub fn spawn_sign_in(&self, params: &PtySpawnParams, who: &str) -> Result<PtyRef, Refused> {
        self.start(params, who, Audience::LOCAL)
    }

    /// Whether a connection that reads as `reader` sees the PTY `id`: one that is not the
    /// home's, any longer or ever, it does (a call on it fails `unknown_pty`).
    pub fn sees(&self, id: &str, reader: Audience) -> bool {
        self.ptys()
            .iter()
            .find(|pty| pty.id == id)
            .is_none_or(|pty| pty.audience.holds(reader))
    }

    fn start(
        &self,
        params: &PtySpawnParams,
        who: &str,
        audience: Audience,
    ) -> Result<PtyRef, Refused> {
        let mut ptys = self.ptys();
        if ptys.len() >= max_ptys() {
            return Err(Refused::TooMany);
        }
        let cwd = match &params.cwd {
            Some(cwd) => {
                let path = Path::new(cwd);
                if !path.is_absolute() || !path.is_dir() {
                    return Err(Refused::SpawnFailed(format!(
                        "cwd {cwd:?} is not an absolute path to a directory"
                    )));
                }
                cwd.clone()
            }
            None => home_dir(),
        };
        #[cfg(windows)]
        let job = {
            // The shim starts the program, so a program that isn't there is seen here,
            // as CreateProcess would look for it, while spawn_failed can still say so.
            let path = match params.env.as_ref().and_then(|env| env.get("PATH")) {
                Some(Some(path)) => Some(path.clone()),
                Some(None) => Some(String::new()),
                None => None,
            };
            if windows::find_program(&params.argv[0], path.as_deref(), Path::new(&cwd)).is_none() {
                return Err(Refused::SpawnFailed(format!(
                    "cannot start {:?}: no such program",
                    params.argv[0]
                )));
            }
            windows::Job::create(&new_id())
                .map_err(|e| Refused::SpawnFailed(format!("no job for the pty: {e}")))?
        };
        #[cfg(windows)]
        let mut command = {
            let rlxd = std::env::current_exe()
                .map_err(|e| Refused::SpawnFailed(format!("rlxd can't find itself: {e}")))?;
            let mut command = CommandBuilder::new(rlxd);
            command.args(["__pty-shim", "--job", job.name(), "--"]);
            command.args(&params.argv);
            command
        };
        #[cfg(not(windows))]
        let mut command = {
            let mut command = CommandBuilder::new(&params.argv[0]);
            command.args(&params.argv[1..]);
            command
        };
        command.cwd(&cwd);
        // Nothing of rlxd's own but the allowlist (`crate::child_env`, hub #4436), then the
        // terminal, then what the caller asked for: a value set, `null` taken away.
        let asked = params.env.iter().flatten();
        let terminal = [("TERM", "xterm-256color"), ("COLORTERM", "truecolor")]
            .map(|(name, value)| (OsString::from(name), OsString::from(value)));
        let added = terminal.into_iter().chain(
            asked
                .clone()
                .filter_map(|(name, value)| Some((name.into(), value.as_ref()?.into()))),
        );
        let unset: Vec<OsString> = asked
            .filter(|(_, value)| value.is_none())
            .map(|(name, _)| name.into())
            .collect();
        command.env_clear();
        for (name, value) in crate::child_env::vars(added, &unset) {
            command.env(name, value);
        }
        let size = PtySize {
            rows: params.rows,
            cols: params.cols,
            pixel_width: 0,
            pixel_height: 0,
        };
        let failed = |what: &str, e: &dyn std::fmt::Display| {
            Refused::SpawnFailed(format!("{what} {:?}: {e}", params.argv[0]))
        };
        // One program start at a time across rlxd (`crate::spawn`): the pseudo-terminal's
        // descriptors made, the program started, and the master's copies taken, never the
        // wait for its end. So no other start inherits this one's descriptors before they
        // are close-on-exec, nor this one another's.
        let (pair, child, reader, writer) = {
            let _alone = crate::spawn::alone();
            let pair = native_pty_system()
                .openpty(size)
                .map_err(|e| failed("no pseudo-terminal for", &e))?;
            let child = pair
                .slave
                .spawn_command(command)
                .map_err(|e| failed("cannot start", &e))?;
            let reader = pair
                .master
                .try_clone_reader()
                .map_err(|e| failed("no output for", &e))?;
            let writer = pair
                .master
                .take_writer()
                .map_err(|e| failed("no input for", &e))?;
            (pair, child, reader, writer)
        };
        drop(pair.slave);
        let Some(pid) = child.process_id() else {
            return Err(Refused::SpawnFailed(format!(
                "{:?} started with no process id",
                params.argv[0]
            )));
        };
        let id = new_id();
        let (input, queue) = mpsc::channel::<Vec<u8>>();
        let queued = Arc::new(AtomicUsize::new(0));
        let pty = Arc::new(Pty {
            id: id.clone(),
            label: params.label.clone(),
            argv: params.argv.clone(),
            cwd,
            pid,
            started_at: clock::now(),
            state: Mutex::new(State {
                terminal: Terminal::new(params.cols, params.rows, SCROLLBACK, VERSION),
                exit: None,
                drained: false,
                error: None,
                last_output_at: None,
                claimed: None,
            }),
            changed: Condvar::new(),
            master: Mutex::new(Some(pair.master)),
            input: Mutex::new(Some(input)),
            queued: Arc::clone(&queued),
            exited: AtomicBool::new(false),
            ending: AtomicBool::new(false),
            audience,
            #[cfg(windows)]
            job,
            #[cfg(windows)]
            shim: Mutex::new(child.clone_killer()),
            end: Arc::default(),
        });
        let short = &id[..8];
        let threads = [
            spawn_thread(format!("pty-{short}-in"), move || {
                write_input(queue, writer, &queued)
            }),
            {
                let pty = Arc::clone(&pty);
                let bus = Arc::clone(&self.bus);
                spawn_thread(format!("pty-{short}-out"), move || {
                    read_output(&pty, reader, &bus);
                })
            },
            {
                let pty = Arc::clone(&pty);
                let bus = Arc::clone(&self.bus);
                spawn_thread(format!("pty-{short}-wait"), move || {
                    wait_for_end(&pty, child, &bus);
                })
            },
        ];
        if let Some(e) = threads.into_iter().find_map(Result::err) {
            error!("pty {id}: a thread could not start: {e}");
        }
        info!(
            "pty {id} spawned: {:?} as pid {pid}, {}x{}, by {who}",
            params.argv[0], params.cols, params.rows
        );
        ptys.push(pty);
        PtyRef::new(id).map_err(|e| Refused::Invalid(e.to_string()))
    }

    /// Types, presses or pastes `params`' input into its PTY.
    pub fn write(&self, params: &PtyWriteParams) -> Result<PtyRef, Refused> {
        let pty = self.find(&params.pty_id)?;
        let bytes = {
            let state = pty.state();
            if state.exit.is_some() {
                return Err(Refused::Exited(pty.id.clone()));
            }
            if state.error.is_some() {
                return Err(Refused::ScreenFailed(pty.id.clone()));
            }
            let modes = state.terminal.input_modes();
            match params.input() {
                PtyInput::Text(text) => text.as_bytes().to_vec(),
                PtyInput::Paste(text) => paste(text, modes.bracketed_paste),
                PtyInput::Keys(names) => keys::send_keys(names, modes),
                _ => return Err(Refused::Invalid("no input this rlxd knows".to_owned())),
            }
        };
        pty.send(bytes)?;
        PtyRef::new(&pty.id).map_err(|e| Refused::Invalid(e.to_string()))
    }

    /// Resizes `params`' PTY for the connection `by`: whoever owns its size, whose claim
    /// stands, or with `unless_owned` only while no other connection does.
    pub fn resize(&self, params: &PtyResizeParams, by: &Claimant) -> Result<PtyRef, Refused> {
        let pty = self.find(&params.pty_id)?;
        let state = pty.state();
        if let Some(owner) = state.size_owner()
            && params.unless_owned
            && state.exit.is_none()
            && !std::ptr::eq(owner.connection.as_ptr(), Arc::as_ptr(&by.connected))
        {
            return Err(Refused::SizeOwned(pty.id.clone(), owner.client.clone()));
        }
        self.set_size(&pty, state, params.cols, params.rows)
            .and_then(|_| PtyRef::new(&pty.id).map_err(|e| Refused::Invalid(e.to_string())))
    }

    /// Resizes `params`' PTY and makes `by` the owner of its size, in whoever's place, until
    /// that connection ends or another claims it.
    pub fn claim_size(
        &self,
        params: &PtyClaimSizeParams,
        by: &Claimant,
    ) -> Result<PtyRef, Refused> {
        let pty = self.find(&params.pty_id)?;
        let mut state = self.set_size(&pty, pty.state(), params.cols, params.rows)?;
        state.claimed = Some(SizeOwner {
            client: by.client.clone(),
            connection: Arc::downgrade(&by.connected),
        });
        PtyRef::new(&pty.id).map_err(|e| Refused::Invalid(e.to_string()))
    }

    /// Gives `pty` its size, the program's terminal and the screen alike, and says so on the
    /// `pty` topic, under the lock its output is published under: what came before it was
    /// printed at the old size, and what comes after belongs to the new one. The size it has
    /// already changes nothing and says nothing, as in tmux.
    fn set_size<'a>(
        &self,
        pty: &'a Arc<Pty>,
        mut state: MutexGuard<'a, State>,
        cols: u16,
        rows: u16,
    ) -> Result<MutexGuard<'a, State>, Refused> {
        if state.exit.is_some() {
            return Err(Refused::Exited(pty.id.clone()));
        }
        if state.error.is_some() {
            return Err(Refused::ScreenFailed(pty.id.clone()));
        }
        if state.terminal.size() == (cols, rows) {
            return Ok(state);
        }
        if let Some(master) = pty
            .master
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .as_ref()
        {
            let size = PtySize {
                rows,
                cols,
                pixel_width: 0,
                pixel_height: 0,
            };
            master
                .resize(size)
                .map_err(|e| Refused::Invalid(format!("cannot resize pty {}: {e}", pty.id)))?;
        }
        if state
            .on_screen(&pty.id, "resizing", |terminal| terminal.resize(cols, rows))
            .is_none()
        {
            drop(state);
            ending(pty);
            return Err(Refused::ScreenFailed(pty.id.clone()));
        }
        let published = PtyResized::new(&pty.id, cols, rows)
            .and_then(|resized| resized.to_data())
            .map_err(|e| e.to_string())
            .and_then(|data| pty.publish(&self.bus, event_types::PTY_RESIZED, data));
        if let Err(why) = published {
            error!("pty {}: its new size was not published: {why}", pty.id);
        }
        Ok(state)
    }

    /// `params`' PTY's screen, as tmux's `capture-pane -e -p` prints it, or `-e -p -N`
    /// when they keep trailing spaces; with the modes and the main screen under an
    /// alternate one when they include modes.
    pub fn screen(&self, params: &PtyScreenParams) -> Result<PtyScreen, Refused> {
        let pty = self.find(&params.pty_id)?;
        let scrollback = params.scrollback.unwrap_or(0);
        let keep_trailing_spaces = params.keep_trailing_spaces;
        let include_modes = params.include_modes;
        let limit = params.limit;
        let print = |terminal: &mut Terminal| {
            let text = terminal.capture_first(scrollback, keep_trailing_spaces, limit);
            let (cols, rows) = terminal.size();
            let state = (terminal.alternate(), terminal.history());
            let modes = include_modes
                .then(|| (terminal.modes(), terminal.main_screen(keep_trailing_spaces)));
            (text, terminal.cursor(), cols, rows, state, modes)
        };
        let mut state = pty.state();
        let printed = match state.on_screen(&pty.id, "printing the screen", print) {
            Some(printed) => printed,
            None => {
                drop(state);
                ending(&pty);
                // The blank screen in the failed one's place.
                state = pty.state();
                state
                    .on_screen(&pty.id, "printing the screen", print)
                    .ok_or_else(|| Refused::ScreenFailed(pty.id.clone()))?
            }
        };
        let (text, (x, y, visible), cols, rows, (alternate, history), modes) = printed;
        let screen = PtyScreen::new(
            &pty.id,
            text,
            PtyCursor::new(x, y, visible),
            cols,
            rows,
            self.bus.head(),
        )
        .and_then(|screen| screen.with_state(alternate, history));
        let screen = match state.exit {
            Some(exit) => screen.and_then(|screen| screen.with_exit(exit.status, exit.signal)),
            None => screen,
        };
        let screen = screen
            .and_then(|screen| screen.with_error(state.error.map(str::to_owned)))
            .and_then(|screen| screen.with_size_owner(state.owner_name()));
        let screen = match modes {
            Some((modes, main)) => {
                screen.and_then(|screen| screen.with_modes(pty_modes(&modes), main_screen(main)))
            }
            None => screen,
        };
        screen.map_err(|e| Refused::Invalid(e.to_string()))
    }

    /// Every PTY of the home that a connection reading as `reader` sees, in the order
    /// they started.
    pub fn list(&self, reader: Audience) -> Result<PtyList, Refused> {
        let ptys: Vec<Arc<Pty>> = self.ptys().clone();
        let infos = ptys
            .iter()
            .filter(|pty| pty.audience.holds(reader))
            .map(|pty| pty.info())
            .collect::<Result<Vec<_>, _>>()?;
        PtyList::new(infos).map_err(|e| Refused::Invalid(e.to_string()))
    }

    /// Ends `params`' PTY's process and its whole group, and frees the PTY, for `who`.
    pub fn kill(&self, params: &PtyKillParams, who: &str) -> Result<PtyRef, Refused> {
        let pty = self.find(&params.pty_id)?;
        // The process ends first, so its pty.exited reaches a stream before the stream
        // ends with the PTY.
        end(&pty);
        let_go(&pty, &self.bus);
        close(&pty);
        self.ptys().retain(|held| !Arc::ptr_eq(held, &pty));
        free(&pty);
        self.gone.send_modify(|n| *n += 1);
        info!("pty {} killed, by {who}", pty.id);
        PtyRef::new(&pty.id).map_err(|e| Refused::Invalid(e.to_string()))
    }

    /// Test builds only: `debug.pty_panic`, which makes `id`'s screen model panic the next
    /// time rlxd calls it `at`.
    #[cfg(feature = "debug-methods")]
    pub fn panic_next(&self, id: &str, at: crate::vt::TestPanic) -> Result<PtyRef, Refused> {
        let pty = self.find(id)?;
        pty.state().terminal.panic_next(at);
        PtyRef::new(&pty.id).map_err(|e| Refused::Invalid(e.to_string()))
    }

    /// Ends every PTY, as rlxd stops.
    pub fn kill_all(&self) {
        let ptys: Vec<Arc<Pty>> = std::mem::take(&mut *self.ptys());
        if !ptys.is_empty() {
            info!("ending {} pty(s) as rlxd stops", ptys.len());
        }
        let handles: Vec<_> = ptys
            .into_iter()
            .map(|pty| {
                let bus = Arc::clone(&self.bus);
                std::thread::spawn(move || {
                    end(&pty);
                    let_go(&pty, &bus);
                    close(&pty);
                    free(&pty);
                })
            })
            .collect();
        for handle in handles {
            let _ = handle.join();
        }
        self.gone.send_modify(|n| *n += 1);
    }
}

/// Ends `pty`'s process and its group, and waits for its `pty.exited`: [`close`] comes next.
///
/// It takes none of the PTY's locks before the signals: the reader can hold the state's
/// a while on a heavy write, and `ending` makes it let go within 64 bytes. On macOS and
/// Linux the leader is a zombie from its end until it is reaped here, after the group's
/// signals, so the group's id is never another's when they are sent.
fn end(pty: &Pty) {
    pty.ending.store(true, Ordering::Release);
    #[cfg(unix)]
    if !outlives_kill() {
        if !pty.exited.load(Ordering::Acquire) {
            unix::signal_group(pty.pid, unix::SIGHUP);
            unix::signal_group(pty.pid, unix::SIGTERM);
            wait_for(KILL_GRACE, || pty.exited.load(Ordering::Acquire));
        }
        // Whatever of the group is left, a process that ignores both or one the leader
        // left behind: its id is still the zombie leader's.
        unix::signal_group(pty.pid, unix::SIGKILL);
        wait_for(KILL_GRACE, || pty.exited.load(Ordering::Acquire));
    }
    #[cfg(windows)]
    if !outlives_kill() {
        // The shim by itself, for a PTY killed as it starts: ConPTY holds its first process
        // until the terminal says where the cursor is, which nobody answers for a PTY that
        // is ending, so the shim may never get to join the job. portable-pty's result says
        // the opposite of what happened, so it is not read.
        let _ = pty.shim.lock().unwrap_or_else(|p| p.into_inner()).kill();
        // Then every process of the job at once; and again once the shim has ended, for a
        // program it was just starting.
        let end_job = || {
            if let Err(e) = pty.job.terminate(1) {
                warning!("pty {}: cannot end its job: {e}", pty.id);
            }
        };
        end_job();
        wait_for(KILL_GRACE, || pty.exited.load(Ordering::Acquire));
        end_job();
        let deadline = Instant::now() + KILL_GRACE;
        while pty.job.active().is_ok_and(|n| n > 0) && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(20));
        }
        if pty.job.active().is_ok_and(|n| n > 0) {
            warning!("pty {}: processes of its job still run", pty.id);
        }
    }
    wait_until(pty, KILL_GRACE, |state| state.exit.is_some());
}

/// Closes `pty`'s terminal, once [`end`] ended its process, and reaps that.
fn close(pty: &Pty) {
    pty.input.lock().unwrap_or_else(|p| p.into_inner()).take();
    pty.master.lock().unwrap_or_else(|p| p.into_inner()).take();
    #[cfg(unix)]
    {
        if !unix::reap(pty.pid, KILL_GRACE) {
            warning!("pty {}: pid {} could not be reaped", pty.id, pty.pid);
        }
        let deadline = Instant::now() + KILL_GRACE;
        while unix::group_alive(pty.pid) && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(20));
        }
        if unix::group_alive(pty.pid) {
            warning!(
                "pty {}: processes of group {} still run after SIGKILL",
                pty.id,
                pty.pid
            );
        }
    }
}

/// Ends `pty`, whose screen model failed, on a thread of its own: the caller is its
/// reader, which must go on draining the output meanwhile, or a call on one of rlxd's
/// workers, which must not wait. The caller holds none of `pty`'s locks.
fn ending(pty: &Arc<Pty>) {
    let held = Arc::clone(pty);
    if let Err(e) = spawn_thread(format!("pty-{}-end", &pty.id[..8]), move || {
        end(&held);
        close(&held);
    }) {
        error!(
            "pty {}: no thread to end it on ({e}): ending it here",
            pty.id
        );
        end(pty);
        close(pty);
    }
}

/// Says that `pty` ended, as rlxd lets go of it, if its process has not ended yet for all
/// [`end`] did: no stream may end with its PTY and never say so.
fn let_go(pty: &Pty, bus: &Bus) {
    if conclude(pty, UNENDED, bus) {
        warning!(
            "pty {}: pid {} had not ended when rlxd let the pty go",
            pty.id,
            pty.pid
        );
    }
}

/// Frees a PTY rlxd let go of: its screen and history, which its reader would keep for
/// as long as a process that left the group holds the terminal open.
fn free(pty: &Pty) {
    let blank = Terminal::new(1, 1, 0, VERSION);
    drop(std::mem::replace(&mut pty.state().terminal, blank));
}

/// Waits up to `timeout` for `done`, which needs no lock, to hold.
fn wait_for(timeout: Duration, done: impl Fn() -> bool) {
    let deadline = Instant::now() + timeout;
    while !done() && Instant::now() < deadline {
        std::thread::sleep(Duration::from_millis(10));
    }
}

/// Waits up to `timeout` for `done` to hold of `pty`'s state.
fn wait_until(pty: &Pty, timeout: Duration, done: impl Fn(&State) -> bool) {
    let deadline = Instant::now() + timeout;
    let mut state = pty.state();
    while !done(&state) {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return;
        }
        state = pty
            .changed
            .wait_timeout(state, left)
            .unwrap_or_else(|p| p.into_inner())
            .0;
    }
}

fn spawn_thread(
    name: String,
    run: impl FnOnce() + Send + 'static,
) -> std::io::Result<std::thread::JoinHandle<()>> {
    std::thread::Builder::new().name(name).spawn(run)
}

/// Writes the queued input in order, until the PTY goes.
fn write_input(
    queue: mpsc::Receiver<Vec<u8>>,
    mut writer: Box<dyn Write + Send>,
    queued: &AtomicUsize,
) {
    for bytes in queue {
        let written = writer.write_all(&bytes).and_then(|()| writer.flush());
        queued.fetch_sub(bytes.len(), Ordering::AcqRel);
        if written.is_err() {
            return;
        }
    }
}

/// Reads the program's output into the screen, and sends its queries' replies back.
fn read_output(pty: &Arc<Pty>, mut reader: Box<dyn Read + Send>, bus: &Bus) {
    let mut buf = vec![0u8; READ_CHUNK];
    let mut warned = false;
    loop {
        let n = match reader.read(&mut buf) {
            Ok(0) | Err(_) => break,
            Ok(n) => n,
        };
        let chunk = &buf[..n];
        let replies = {
            // The screen takes the bytes and the bus numbers them under one lock, so a
            // snapshot taken under it holds exactly the output up to the bus's head.
            let mut state = pty.state();
            if state.error.is_some() || pty.ending.load(Ordering::Acquire) {
                // The PTY is ending: the rest is drained, unread.
                continue;
            }
            let Some(replies) = state.on_screen(&pty.id, "on the program's output", |t| {
                t.feed_unless(chunk, &pty.ending)
            }) else {
                drop(state);
                ending(pty);
                continue;
            };
            if pty.ending.load(Ordering::Acquire) {
                // Cut short as the PTY ends: no one is to see this output.
                continue;
            }
            state.last_output_at = Some(clock::now());
            let data = PtyOutput::new(&pty.id, base64(chunk)).and_then(|o| o.to_data());
            let published = match data {
                Ok(data) => pty.publish(bus, event_types::PTY_OUTPUT, data).map(|_| ()),
                Err(e) => Err(e.to_string()),
            };
            if let Err(why) = published
                && !warned
            {
                warned = true;
                error!("pty {}: its output was not published: {why}", pty.id);
            }
            replies
        };
        if !replies.is_empty() {
            let _ = pty.send(replies);
        }
    }
    pty.state().drained = true;
    pty.changed.notify_all();
}

/// Waits for the program to end, keeps how it ended, and publishes `pty.exited`.
fn wait_for_end(pty: &Pty, child: Box<dyn portable_pty::Child + Send + Sync>, bus: &Bus) {
    let exit = ended(pty, child);
    pty.exited.store(true, Ordering::Release);
    // The last output can still be on its way: let it reach the screen first.
    wait_until(pty, DRAIN, |state| state.drained);
    let error = pty.state().error;
    conclude(pty, exit, bus);
    info!(
        "pty {}: pid {} ended, status {}{}{}",
        pty.id,
        pty.pid,
        exit.status,
        exit.signal
            .map(|s| format!(" (signal {s})"))
            .unwrap_or_default(),
        error
            .map(|e| format!(", ended by rlxd: {e}"))
            .unwrap_or_default()
    );
}

/// What a PTY's end says of a process that outlived everything [`end`] did to it: the last
/// thing that was.
const UNENDED: Exit = if cfg!(windows) {
    Exit {
        status: 1,
        signal: None,
    }
} else {
    Exit {
        status: 128 + 9,
        signal: Some(9),
    }
};

/// Keeps how `pty` ended and publishes its `pty.exited`, unless that was done before:
/// whether this did it.
fn conclude(pty: &Pty, exit: Exit, bus: &Bus) -> bool {
    let mut state = pty.state();
    if state.exit.is_some() {
        return false;
    }
    state.exit = Some(exit);
    // Published under the lock, as output is: a snapshot either shows the end, or comes
    // before its event.
    let data = PtyExited::new(&pty.id, exit.status, exit.signal)
        .and_then(|e| e.with_error(state.error.map(str::to_owned)))
        .and_then(|e| e.to_data());
    let published = data.map_err(|e| e.to_string()).and_then(|data| {
        bus.publish_line_to(EVENTS, topics::PTY, event_types::PTY_EXITED, data)
            .map_err(|e| e.to_string())
    });
    match published {
        Ok((_, line)) => {
            let _ = pty.end.set(line);
        }
        Err(why) => error!("pty {}: pty.exited was not published: {why}", pty.id),
    }
    drop(state);
    pty.changed.notify_all();
    true
}

#[cfg(unix)]
fn ended(pty: &Pty, child: Box<dyn portable_pty::Child + Send + Sync>) -> Exit {
    // `child` is std's, which would report a signal as code 1: wait by pid instead,
    // leaving a zombie for end() to reap.
    drop(child);
    match unix::wait(pty.pid) {
        Ok(ended) => Exit {
            status: ended.status,
            signal: ended.signal,
        },
        Err(e) => {
            error!("pty {}: cannot wait for pid {}: {e}", pty.id, pty.pid);
            Exit {
                status: 1,
                signal: None,
            }
        }
    }
}

#[cfg(windows)]
fn ended(pty: &Pty, mut child: Box<dyn portable_pty::Child + Send + Sync>) -> Exit {
    match child.wait() {
        Ok(status) => Exit {
            status: status.exit_code(),
            signal: None,
        },
        Err(e) => {
            error!("pty {}: cannot wait for pid {}: {e}", pty.id, pty.pid);
            Exit {
                status: 1,
                signal: None,
            }
        }
    }
}

/// `bytes` in standard base64, with padding.
pub fn base64(bytes: &[u8]) -> String {
    const DIGITS: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let b = [
            chunk[0],
            *chunk.get(1).unwrap_or(&0),
            *chunk.get(2).unwrap_or(&0),
        ];
        let n = (u32::from(b[0]) << 16) | (u32::from(b[1]) << 8) | u32::from(b[2]);
        for i in 0..4 {
            if i <= chunk.len() {
                out.push(DIGITS[((n >> (18 - 6 * i)) & 63) as usize] as char);
            } else {
                out.push('=');
            }
        }
    }
    out
}

/// Standard base64 back to bytes: `None` when it isn't.
pub fn unbase64(text: &str) -> Option<Vec<u8>> {
    let value = |c: u8| -> Option<u32> {
        Some(u32::from(match c {
            b'A'..=b'Z' => c - b'A',
            b'a'..=b'z' => c - b'a' + 26,
            b'0'..=b'9' => c - b'0' + 52,
            b'+' => 62,
            b'/' => 63,
            _ => return None,
        }))
    };
    let bytes = text.as_bytes();
    if !bytes.len().is_multiple_of(4) {
        return None;
    }
    let mut out = Vec::with_capacity(bytes.len() / 4 * 3);
    for chunk in bytes.chunks(4) {
        let pad = chunk.iter().rev().take_while(|&&c| c == b'=').count();
        if pad > 2 {
            return None;
        }
        let mut n = 0u32;
        for &c in &chunk[..4 - pad] {
            n = (n << 6) | value(c)?;
        }
        n <<= 6 * pad as u32;
        let decoded = [(n >> 16) as u8, (n >> 8) as u8, n as u8];
        out.extend_from_slice(&decoded[..3 - pad]);
    }
    Some(out)
}

/// 128 random bits, as 32 lowercase hex digits.
fn new_id() -> String {
    let mut bytes = [0u8; 16];
    getrandom::fill(&mut bytes).expect("the OS gives random bytes");
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// The directory a PTY starts in when `pty.spawn` names none: the user's home.
fn home_dir() -> String {
    let name = if cfg!(windows) { "USERPROFILE" } else { "HOME" };
    std::env::var(name)
        .ok()
        .filter(|home| Path::new(home).is_dir())
        .unwrap_or_else(|| {
            if cfg!(windows) {
                "C:\\".to_owned()
            } else {
                "/".to_owned()
            }
        })
}

/// The vt's `modes`, as `pty.screen` reports them (#95).
fn pty_modes(modes: &vt::Modes) -> PtyModes {
    // Rows are under MAX_SIZE, so they fit; the reply's own check refuses one that didn't.
    let row = |row: u32| u16::try_from(row).unwrap_or(u16::MAX);
    let (top, bottom) = modes.scroll_region;
    let mut reported = PtyModes::new([row(top), row(bottom)]);
    reported.wrap = modes.wrap;
    reported.insert = modes.insert;
    reported.origin = modes.origin;
    reported.cursor_keys_app = modes.cursor_keys;
    reported.keypad_app = modes.keypad;
    reported.mouse.standard = modes.mouse_standard;
    reported.mouse.button = modes.mouse_button;
    reported.mouse.any = modes.mouse_any;
    reported.mouse.sgr = modes.mouse_sgr;
    reported.mouse.utf8 = modes.mouse_utf8;
    reported.bracketed_paste = modes.bracketed_paste;
    reported.focus_events = modes.focus_events;
    reported.extended_keys = modes.extended_keys;
    reported
}

/// The vt's main screen under the alternate one, as `pty.screen` reports it (#95).
fn main_screen(main: Option<(String, Option<(u32, u32)>)>) -> Option<PtyMainScreen> {
    let cell = |at: u32| u16::try_from(at).unwrap_or(u16::MAX);
    main.map(|(text, cursor)| PtyMainScreen::new(text, cursor.map(|(x, y)| (cell(x), cell(y)))))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_limit_is_64_unless_a_test_build_asks_for_fewer() {
        assert_eq!(MAX_PTYS, 64);
        assert_eq!(limit(None), MAX_PTYS);
        assert_eq!(limit(Some("4")), 4);
        for named in ["0", "65", "-1", "x", ""] {
            assert_eq!(limit(Some(named)), MAX_PTYS, "{named:?}");
        }
    }

    #[test]
    fn base64_goes_there_and_back() {
        for bytes in [
            &b""[..],
            b"r",
            b"re",
            b"rea",
            b"ready\r\n",
            &[0, 255, 128, 7],
        ] {
            let text = base64(bytes);
            assert!(text.is_empty() || rlxd_proto::PtyOutput::new("0".repeat(32), &text).is_ok());
            assert_eq!(unbase64(&text).as_deref(), Some(bytes));
        }
        assert_eq!(base64(b"ready\r\n"), "cmVhZHkNCg==");
        assert_eq!(unbase64("abc"), None);
    }

    #[test]
    fn an_id_is_128_random_bits() {
        let (a, b) = (new_id(), new_id());
        assert_eq!(a.len(), 32);
        assert!(rlxd_proto::check_pty_id("id", &a).is_ok());
        assert_ne!(a, b);
    }
}
