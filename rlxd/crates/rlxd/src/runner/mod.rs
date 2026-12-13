//! The headless runner (handoff 0.11.0, 2.1, 5.4 and 7.5): Claude Code runs with no tmux
//! and no PTY, streamed as run events, each in a space (2.5), each with a durable log.
//!
//! - **`run.start`** checks the params ([`Runner::start`]), records the run, and either
//!   starts it or, over its kind's pool, queues it (`run.queued {position}`). Pools are
//!   per kind (`RunKind::pool`), so a kind never waits behind another.
//! - **An attempt** resolves Claude Code to an absolute path, makes the space, writes the
//!   attempt's own settings (the gate's hook, 5.1), starts Claude Code in a process tree
//!   of its own ([`process`]) with the exact command line of [`argv`], sends the prompt as
//!   a stream-json user message, and keeps stdin open for the whole run. Each stream-json
//!   line becomes run events ([`stream`]). At the `result`, stdin is closed, and the
//!   tree is killed if it has not exited [`EXIT_GRACE`] later.
//! - **The end.** `run.done`; `run.needs_you {reason: "question"}` when the output matches
//!   `needs_you_when`, after `needs_you.raised` on the `needs_you` topic; or `run.failed
//!   {reason}`: `error` when Claude Code fails, crashes, or can't be found or started,
//!   `timeout` when `timeout_s` runs out, `cancelled` on `run.cancel`, and
//!   `engine_restarted` when rlxd stops with the run in flight, or is found to have
//!   stopped so at its next start ([`Runner::new`]). Each failure keeps the assistant text
//!   the run got out (`partial_text`).
//! - **The lifecycle** (5.4): `run.resume` goes on with a run that has no live process as
//!   a new attempt; `run.get` and `run.list` read what rlxd holds, which its records on
//!   disk hold too, so they survive a restart; `run.events` replays a run's log from disk
//!   ([`Replay`]) and follows it while it is live; `space.erase` deletes a space with its
//!   runs' sessions and records.
//! - **Events** go through one funnel ([`Runner::publish`]), under the run's own lock and
//!   no other: the run numbers its own events. An event that changes the run's state
//!   (`run.started`, each end) is made durable before it is published: the log so far is
//!   fsynced and the run's record rewritten with the event. Any other event is published,
//!   then appended, and fsynced with the run's next state event or every
//!   [`UNSYNCED_MAX`]. So an app never sees an end that a restart would not find, the log
//!   holds every event in `run_seq` order, and a slow disk under one run holds up no
//!   other run and no other topic: the bus's lock is held only in memory, and the
//!   runner's never across a write.
//! - **The connector gate** (5.5, [`gate`]): a run with `needs_connectors` makes up to
//!   three tries, each its own Claude Code, and starts no turn until each named
//!   connector is `connected`. Each `system/init` taken as a run's truth updates the
//!   connectors' cache ([`crate::connectors`]).
//! - **Claude Code's environment** is the allowlist of rlxd's own ([`crate::child_env`],
//!   hub #4436) with the app's `PATH`, config directories and Claude Code's selectors on
//!   top, raw ([`run_env`], 4.3), and its program the absolute `claude`
//!   the app's environment resolved to ([`claude_from`]), both read together when each
//!   attempt starts. `RLXD_CLAUDE_BIN` is read from rlxd's own environment only; no
//!   client names the program. A `connectors.call`'s attempt, the connectors' probe and a
//!   connector's login start Claude Code the same way.
//!
//! Locks: the runner's (its runs and pools), then a run's, never the other way round.

use std::collections::{BTreeMap, HashMap, VecDeque};
use std::ffi::{OsStr, OsString};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant, UNIX_EPOCH};

use rlxd_client::Home;
use rlxd_proto::{
    Data, EnvValues, EraseSkipped, ErrorBody, Event, FailReason, Mount, NeedsYouClearedData,
    NeedsYouRaisedData, NeedsYouReason, RouteBy, RunAccount, RunCancelData, RunDoneData,
    RunEventsData, RunEventsParams, RunFailedData, RunGetData, RunId, RunKind, RunListData,
    RunListParams, RunNeedsYouData, RunQueuedData, RunRateLimitedData, RunRef, RunResumeData,
    RunResumeParams, RunStartParams, RunStartedData, RunState, RunSummary, RunTextData,
    RunToolResultData, SpaceEraseData, codes, run_types, topics,
};
use serde::Serialize;
use serde_json::{Value, json};
use tokio::io::{AsyncBufRead, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::process::{ChildStderr, ChildStdin};
use tokio::sync::watch;

use crate::bus::{self, Bus};
use crate::claude::{self, Resolved};
use crate::connectors::{Account, Connectors, RanOn};
use crate::env::Env;
use crate::log::{info, warning};
use crate::pending::PendingSink;
use crate::secrets::Secrets;
use crate::{clock, spaces};

mod argv;
mod binary;
mod call;
mod connector_gate;
mod discover;
mod erase_layouts;
mod gate;
#[cfg(unix)]
pub(crate) mod guard;
pub(crate) mod jcs;
mod mirror;
mod observe;
mod probe;
mod process;
mod remove;
mod store;
mod stream;

use connector_gate::{Gate, Verdict};
pub use probe::probe_deny;
use process::{Launch, Spawner, Tree};
use store::{Record, RunDir};
use stream::Line;

/// How long Claude Code has to exit after its `result`, once its stdin is closed, before
/// its tree is killed.
const EXIT_GRACE: Duration = Duration::from_secs(10);

/// How much of Claude Code's stderr a failure quotes: its last 4 KiB.
const STDERR_TAIL: usize = 4 << 10;

/// The most of a run's assistant text kept for `run.failed`'s `partial_text`: its last
/// 1 MiB.
const PARTIAL_TEXT: usize = 1 << 20;

/// How long `run.cancel` waits for a running run to end before it answers.
const CANCEL_WAIT: Duration = Duration::from_secs(10);

/// The scheduler job a run was fired for (7.6): its id, its `loud`, which rlxd only
/// echoes on the run's `run.done` and `run.needs_you`, and whether it is a watch job,
/// whose pinned call's result is `job.watch_result`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct JobTag {
    pub job_id: String,
    pub loud: bool,
    pub watch: bool,
    /// A `run_when: always` job's app-absent policy, as the job held it at the fire (#26).
    pub absent: Option<AbsentPolicy>,
}

/// A `run_when: always` job's policy (#26, hub decision B): while no app gate client is
/// connected, rlxd allows its run's gated call only when the tool is one of
/// `allowed_tools`, by its exact name, AND its read-only hint is `true` ([`gate::hint_of`]);
/// it denies every other one `app_absent`, into a pending candidate. The run keeps the
/// policy its fire had, in `run.json` too, so a resume decides the same way.
#[derive(Clone, Debug, Default, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct AbsentPolicy {
    pub allowed_tools: std::collections::BTreeSet<String>,
}

impl AbsentPolicy {
    /// The policy that allows reads of `tools`.
    pub fn new(tools: impl IntoIterator<Item = String>) -> Self {
        Self {
            allowed_tools: tools.into_iter().collect(),
        }
    }
}

/// What a run a scheduler job fired did that the scheduler acts on.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum RunNote {
    /// A `rate_limit_event`: until `resets_at` (RFC 3339), in `status` (Claude Code's
    /// word: `allowed_warning` lets the run go on, `rejected` means the limit is hit).
    RateLimited {
        job_id: String,
        run_id: RunId,
        resets_at: Option<String>,
        status: Option<String>,
    },
    /// The run's attempt ended in `state`.
    Ended {
        job_id: String,
        run_id: RunId,
        state: RunState,
    },
    /// A `connectors.call` run found no route to a call with no model turn (a Claude
    /// Code without `mcp_call_check_permissions_v1`): its watch fire falls back (5.3).
    /// Noted before the run's `Ended`.
    NoRoute { job_id: String, run_id: RunId },
    /// A watch run's pinned call, allowed, gave its result (7.6): `content` as
    /// `run.tool_result` carries it, bounded.
    WatchResult {
        job_id: String,
        run_id: RunId,
        tool: String,
        input_sha256: String,
        content: Value,
        is_error: bool,
        truncated: bool,
    },
}

pub use gate::Ask;
pub(crate) use gate::claude_server_name;
#[cfg(feature = "debug-methods")]
pub use gate::{HOOK_KEY_ENV, output as hook_output};

/// The runner of one rlxd.
pub struct Runner {
    home: Home,
    bus: Arc<Bus>,
    /// The app's environment (4.3): passed raw to every Claude Code, and the absolute
    /// `claude` it resolved to when the app set it or rlxd started, which every run starts.
    env: Arc<Env>,
    /// The connectors' cache, which each run's `system/init` updates.
    connectors: Arc<Connectors>,
    /// Claude Code's secrets the app set (#52): each Claude Code start asks for them.
    secrets: Arc<Secrets>,
    spawner: Spawner,
    /// `rlxd-hook` beside this rlxd, which each run's settings name, or why it can't be
    /// named: then `run.start` refuses `hook_not_found`.
    hook: Result<PathBuf, String>,
    /// Test builds only: how long a place given back waits before its next run starts,
    /// to widen the window a cancel can land in (`RLXD_TEST_LAUNCH_DELAY_MS`).
    launch_delay: Option<Duration>,
    /// Test builds only: a space whose runs' state events wait this long before they are
    /// made durable, to show a slow disk under one run holds up nothing else
    /// (`RLXD_TEST_SLOW_PERSIST=<space>:<ms>`).
    slow_persist: Option<(String, Duration)>,
    /// Test builds only: a space whose `run.start`s write their records this long, and so
    /// stay being started (`RLXD_TEST_SLOW_START=<space>:<ms>`).
    slow_start: Option<(String, Duration)>,
    /// Test builds only: a space whose erases take this long before they remove anything
    /// (`RLXD_TEST_SLOW_ERASE=<space>:<ms>`).
    slow_erase: Option<(String, Duration)>,
    /// Test builds only: holds a start in this space after its binary is hashed and
    /// before it is spawned (`RLXD_TEST_HOLD_SPAWN=<space>:<ms>`), the window the
    /// post-spawn identity check guards (#5867).
    hold_spawn: Option<(String, Duration)>,
    /// A test build's slow read of a try's `system/init` in `space`: the stream waits this
    /// long after reading the init line before taking it (`RLXD_TEST_SLOW_INIT=<space>:<ms>`),
    /// the window in which a hook's call comes before rlxd has its listing (#70).
    slow_init: Option<(String, Duration)>,
    /// The SHA-256 of each Claude Code binary runs have executed, by file identity.
    binaries: Arc<binary::Hashes>,
    /// The settings: `policy.claude_memory`, which spaces' runs keep Claude Code's memory
    /// (#68).
    settings: Arc<crate::settings::Settings>,
    /// Test builds only: a space whose runs' state events wait this long, once published,
    /// before their lines are appended to the log (`RLXD_TEST_SLOW_APPEND=<space>:<ms>`).
    slow_append: Option<(String, Duration)>,
    /// Test builds only: a space whose runs' records wait this long before a resume or a
    /// launch writes their new state ([`Runner::write_state`]), to widen the window in
    /// which showing or publishing it first would show (`RLXD_TEST_SLOW_RECORD=<space>:<ms>`).
    slow_record: Option<(String, Duration)>,
    /// Test builds only: a space whose runs' ends, once durable, wait this long before
    /// their `needs_you.raised` (`RLXD_TEST_SLOW_RAISE=<space>:<ms>`): a crash in between
    /// is a crash after the end is on disk and before anyone heard of its needs-you.
    slow_raise: Option<(String, Duration)>,
    /// Test builds only: how long `run.cancel` waits before it answers, once the attempt
    /// it cancelled has ended (`RLXD_TEST_CANCEL_REPLY_DELAY_MS`): room for a resume.
    cancel_reply_delay: Option<Duration>,
    /// Test builds only: how long `run.resume` waits with the run held for it, before it
    /// decides (`RLXD_TEST_RESUME_DELAY_MS`): room for an erase or another resume.
    resume_delay: Option<Duration>,
    runs: Mutex<Runs>,
    /// Set once rlxd stops: no run starts from then on.
    stopping: AtomicBool,
    /// Held while the connectors' probe runs: one at a time.
    probing: tokio::sync::Mutex<()>,
    /// The probe's tree while it runs, for rlxd's stop to end.
    probe_tree: Mutex<Option<Arc<Tree>>>,
    /// The app gate's connections, as the gate counts them ([`Runner::follow_apps`]).
    apps: std::sync::OnceLock<watch::Receiver<u32>>,
    /// Test builds only: bumped to end every hook connection waiting on the gate
    /// (`debug.drop_hook_connections`).
    #[cfg(feature = "debug-methods")]
    hooks_dropped: watch::Sender<u64>,
    /// Test builds only: how many hook connections wait on the gate now.
    #[cfg(feature = "debug-methods")]
    hooks_waiting: watch::Sender<u64>,
    /// Test builds only: rlxd itself as each run's hook, and the subcommand it runs as
    /// (`rlxd __test-hook pre-tool-use`, which asks `debug.pre_tool_use`), until
    /// rlxd-hook's own pre-tool-use is wired (`RLXD_TEST_HOOK`).
    test_hook: Option<(PathBuf, &'static str)>,
    /// Test builds only: the space whose runs' ledger writes fail
    /// (`RLXD_TEST_FAIL_LEDGER`).
    fail_ledger: Option<String>,
    /// Where notes on runs scheduler jobs fired go ([`Runner::notes`]).
    notes: std::sync::OnceLock<tokio::sync::mpsc::UnboundedSender<RunNote>>,
    /// Where a call denied `app_absent` is kept, as a pending candidate (#26).
    pending: Arc<dyn PendingSink>,
}

#[derive(Default)]
struct Runs {
    by_id: HashMap<RunId, Arc<Run>>,
    pools: HashMap<RunKind, Pool>,
    /// Runs being started (their records written) or resumed (decided under their own
    /// locks), outside this lock, by id, with their spaces: an erase counts them live.
    reserved: HashMap<RunId, String>,
    /// Spaces being erased, outside this lock: no run starts or resumes in one.
    erasing: std::collections::HashSet<String>,
}

#[derive(Default)]
struct Pool {
    /// Runs holding a place.
    active: usize,
    /// Runs waiting for one, the next first.
    waiting: VecDeque<Arc<Run>>,
}

/// One run rlxd knows.
struct Run {
    params: RunStartParams,
    /// The scheduler job that fired the run (7.6), which only rlxd sets.
    job_id: Option<String>,
    /// The job's `loud`, for a run a scheduler job fired.
    loud: Option<bool>,
    /// Whether a watch job fired the run: then its pinned call's result goes to the
    /// scheduler as `job.watch_result`. Not kept across a restart, which ends the run.
    watch_job: bool,
    /// The app-absent policy of the `run_when: always` job that fired it (#26).
    absent: Option<AbsentPolicy>,
    /// A `connectors.call` run's own facts ([`call`]): its attempt is one call on a
    /// control channel, and it is never resumed.
    call: Option<call::CallRun>,
    client: String,
    dir: RunDir,
    inner: Mutex<RunInner>,
    /// Changes with the run's state: what `run.cancel` and `run.events` wait on.
    state: watch::Sender<RunState>,
    /// The last `run_seq` in the run's log on disk: what `run.events` follows.
    logged: watch::Sender<u64>,
    /// Where the run's log ends after its last append that succeeded: how far a follower
    /// reads, so it never reads what an append that failed wrote before it was cut back.
    /// Set before `logged`.
    logged_len: std::sync::atomic::AtomicU64,
    /// What `run.list` shows of the run, as last published: its own lock, held for a copy
    /// and never over the disk, so a listing never waits on a run's lock.
    view: Mutex<View>,
    /// How each of its attempts ended, the latest last (at most [`ENDS_KEPT`]): what a
    /// `run.cancel` answers from, the attempt it cancelled's own end, whatever a resume did
    /// since.
    ends: watch::Sender<Vec<(u64, RunState)>>,
    /// Where its current try's `system/init` is ([`InitSeen`], #70): what the gate waits on
    /// before it judges a hook's call by what the init listed.
    init: watch::Sender<InitSeen>,
}

/// A run's current try and its `system/init` (#70): the try's number in this rlxd,
/// whether rlxd has taken its init (so [`RunInner::listed`] is the init's), and whether the
/// try has ended. A watch, so no change is missed by a gate that looks after it came.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(super) struct InitSeen {
    pub(super) try_seq: u64,
    pub(super) taken: bool,
    pub(super) ended: bool,
}

/// How many attempts' ends a run keeps for `run.cancel`.
const ENDS_KEPT: usize = 16;

/// A run as `run.list` shows it.
#[derive(Clone)]
struct View {
    state: RunState,
    attempt: u64,
    started_at: String,
    ended_at: Option<String>,
    last_run_seq: u64,
    account: RunAccount,
}

impl View {
    fn of(inner: &RunInner) -> Self {
        Self {
            state: inner.state,
            attempt: inner.attempt,
            started_at: inner.started_at.clone(),
            ended_at: inner.ended_at.clone(),
            last_run_seq: inner.last_run_seq,
            account: inner.account,
        }
    }
}

struct RunInner {
    state: RunState,
    attempt: u64,
    started_at: String,
    ended_at: Option<String>,
    last_run_seq: u64,
    session: Option<String>,
    structured_output: Option<Value>,
    process: Option<store::Process>,
    /// The running attempt's process tree, to kill.
    tree: Option<Arc<Tree>>,
    /// Why rlxd is ending the running attempt: a cancel, the timeout, or rlxd stopping.
    ending: Option<FailReason>,
    /// Whether the run holds a place in its pool.
    placed: bool,
    /// Whether the bus numbers this run on from `last_run_seq`.
    seeded: bool,
    /// The event log, open to append while the run is in flight.
    events: Option<std::fs::File>,
    /// This attempt's assistant text: its last [`PARTIAL_TEXT`] bytes.
    text: String,
    /// The run's last event, as published.
    last_line: Option<bus::Line>,
    /// The next attempt's first user message, when it is not the prompt: a resume's.
    reply: Option<String>,
    /// The `needs_you.raised` the run has out, to clear when it goes on or ends.
    needs_you: Option<String>,
    /// The connectors its `needs_you {reason: "auth"}` waits on (5.5): it is cleared,
    /// too, once each is `connected` again on the account [`RunInner::home`] is. Empty
    /// when it has none out.
    auth: Vec<String>,
    /// The `CLAUDE_CONFIG_DIR` its latest attempt ran on: for a `default` run, the one the
    /// app's values gave when it started (4.3), `None` when they gave none (then it ran
    /// on rlxd's own: [`own_config_dir`]), whose sign-in its `auth` waits on; for a
    /// pinned or routed run (#15), its account's, the plain account's `~/.claude`.
    /// `space.erase` takes the run's transcript from there alone.
    home: Option<String>,
    /// The account the run is on, and why (#15): its route, decided at `run.start` and
    /// kept by every attempt. A `default` run's slot is worked out again at each attempt,
    /// from [`RunInner::home`]; a pinned or routed run's never changes.
    account: RunAccount,
    /// Events appended to the log since its last fsync.
    unsynced: u32,
    /// The last `run_seq` in the run's log: an event whose append failed is not counted,
    /// so `run.events` never waits for it.
    logged: u64,
    /// Whether some attempt reached `run.started` with its session kept: only then is
    /// there a session for `run.resume`.
    session_started: bool,
    /// The gate's ledger of the run's calls (5.1), as `run.json` keeps it.
    calls: Vec<rlxd_proto::RunCall>,
    /// Whether the run's pinned call was allowed once: every later call is denied, in any
    /// attempt, after a restart too.
    pinned_call_used: bool,
    /// The running attempt's hook key ([`gate`]): in memory only, never logged or written.
    hook_key: Option<String>,
    /// The run's launch id ([`crate::marks`], #97): each attempt's Claude Code has it, and
    /// everything below it, so a board command run there acts only as the run's own. Made
    /// at its first attempt in this rlxd; in memory only, never logged or written.
    launch_id: Option<String>,
    /// The Claude Code versions its attempts ran on, each once, as `run.json` keeps them:
    /// which of Claude Code's session files `space.erase` may take ([`erase_layouts`]).
    claude_versions: Vec<String>,
    /// The Claude Code processes started whose `system/init` has not named a version yet,
    /// as `run.json` keeps them; `None` for a record from before, which can't tell.
    unversioned_starts: Option<u32>,
    /// Each Claude Code process started, the binary it ran and its version, as `run.json`
    /// keeps them; `None` for a record from before.
    claude_binaries: Option<Vec<store::BinaryStart>>,
    /// What the attempt's `system/init` listed: its tools, its MCP servers and each
    /// tool's `readOnlyHint`, which rlxd's rules decide by. Empty until the init comes.
    listed: gate::Listed,
    /// The run's last state event, as its record keeps it until its log line is fsynced
    /// (`last_event`): every record written keeps it, the gate's too.
    last_state_event: Option<Value>,
    /// The calls the gate is deciding or decided in this rlxd, by `call_id`.
    gate: HashMap<String, gate::Status>,
    /// The call whose denial the app ended the run on (`run.decide` with `stop: true`).
    stopped: Option<String>,
}

/// How durable an event is before it is published.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Durability {
    /// Appended to the log once published, and fsynced later ([`UNSYNCED_MAX`]).
    Logged,
    /// Made durable, the log so far fsynced and the run's record rewritten with it,
    /// before it is published: an event that changes the run's state, so an app never
    /// sees an end that a restart would not find.
    State,
}

/// What the `needs_you` topic hears of a run's end, once the end is durable
/// ([`Runner::tell`]): the needs-you it settled, and the one it raised.
struct Heard {
    cleared: Option<String>,
    raised: Vec<NeedsYouRaisedData>,
}

/// The most events of a run appended to its log without an fsync. After an OS crash, at
/// most this many of a run's last events are lost, and the next rlxd numbers past them
/// (5.4).
pub(crate) const UNSYNCED_MAX: u32 = 64;

/// What `run.cancel` did, under the run's lock.
enum Cancel {
    /// Ended the run, queued or waiting for the user, as it now is.
    Ended(RunState),
    /// Killed attempt `n`'s tree, whose end comes.
    Ends(u64),
}

/// How an attempt ended.
enum End {
    Done(RunDoneData),
    NeedsYou(RunNeedsYouData, RunDoneData),
    Failed(RunFailedData),
}

/// How one try of an attempt ended.
enum Tried {
    /// The attempt's end.
    End(End),
    /// A gated try that was not confirmed (see [`Streamed::Missed`]).
    Missed {
        connectors: Vec<rlxd_proto::ConnectorStatus>,
        stop: bool,
        init: Option<stream::Init>,
    },
}

/// Writes the first user message to Claude Code.
async fn send(stdin: &mut ChildStdin, first: &str) -> std::io::Result<()> {
    stdin.write_all(first.as_bytes()).await?;
    stdin.flush().await
}

/// What a read of Claude Code's output that failed says.
fn read_error(e: &stream::ReadError) -> String {
    match e {
        stream::ReadError::TooLong => format!(
            "line_too_long: Claude Code wrote a stream-json line longer than {} bytes, which \
             rlxd does not read",
            stream::MAX_LINE
        ),
        stream::ReadError::Io(e) => format!("Claude Code's output could not be read: {e}"),
    }
}

/// What `resume` says a Claude Code told to go on, when the app sends no reply.
const CONTINUE: &str = "Continue.";

/// What reading an attempt's stream came to.
enum Streamed {
    /// Its `result`, and its stdin, still open.
    Result(stream::Outcome, ChildStdin),
    /// A gated try that was not confirmed: the named connectors not connected, whether
    /// another try may find them (`stop` when not), and the `system/init` it read.
    Missed {
        connectors: Vec<rlxd_proto::ConnectorStatus>,
        stop: bool,
        init: Option<stream::Init>,
    },
    /// rlxd ended it, for this reason.
    Ended(FailReason),
    /// It could not go on: why.
    Broken(String),
    /// Claude Code's output ended before a `result`.
    Eof,
}

impl Runner {
    /// The runner of `home`, publishing on `bus`. It must be made inside rlxd's runtime.
    ///
    /// It reads every run an earlier rlxd recorded, so `run.list` and `run.get` know them.
    /// A run that was queued or running then is ended `failed {reason:
    /// "engine_restarted"}`, after its process tree, if it still runs, is killed: its
    /// leader's pid is killed only when the process with that pid started when the
    /// record says, so a pid the OS has given another process since is left alone.
    pub fn new(
        home: Home,
        bus: Arc<Bus>,
        env: Arc<Env>,
        connectors: Arc<Connectors>,
        secrets: Arc<Secrets>,
        pending: Arc<dyn PendingSink>,
        settings: Arc<crate::settings::Settings>,
    ) -> Arc<Self> {
        let rlxd = std::env::current_exe().ok();
        // An erase holds a folder open per level it is down.
        #[cfg(unix)]
        if let Some(limit) = process::raise_fd_limit() {
            info!("open files: up to {limit}");
        }
        let runner = Arc::new(Self {
            home,
            bus,
            env,
            connectors,
            secrets,
            spawner: Spawner::start(),
            hook: argv::hook_beside(rlxd.as_deref()),
            launch_delay: test_delay("RLXD_TEST_LAUNCH_DELAY_MS"),
            slow_persist: test_slow_in("RLXD_TEST_SLOW_PERSIST"),
            slow_start: test_slow_in("RLXD_TEST_SLOW_START"),
            slow_erase: test_slow_in("RLXD_TEST_SLOW_ERASE"),
            hold_spawn: test_slow_in("RLXD_TEST_HOLD_SPAWN"),
            slow_init: test_slow_in("RLXD_TEST_SLOW_INIT"),
            binaries: Arc::new(binary::Hashes::default()),
            settings,
            slow_append: test_slow_in("RLXD_TEST_SLOW_APPEND"),
            slow_record: test_slow_in("RLXD_TEST_SLOW_RECORD"),
            slow_raise: test_slow_in("RLXD_TEST_SLOW_RAISE"),
            cancel_reply_delay: test_delay("RLXD_TEST_CANCEL_REPLY_DELAY_MS"),
            resume_delay: test_delay("RLXD_TEST_RESUME_DELAY_MS"),
            runs: Mutex::new(Runs::default()),
            stopping: AtomicBool::new(false),
            probing: tokio::sync::Mutex::new(()),
            probe_tree: Mutex::new(None),
            apps: std::sync::OnceLock::new(),
            #[cfg(feature = "debug-methods")]
            hooks_dropped: watch::Sender::new(0),
            #[cfg(feature = "debug-methods")]
            hooks_waiting: watch::Sender::new(0),
            test_hook: test_hook(rlxd.as_deref()),
            fail_ledger: test_space("RLXD_TEST_FAIL_LEDGER"),
            notes: std::sync::OnceLock::new(),
            pending,
        });
        runner.load();
        let told = Arc::downgrade(&runner);
        runner
            .connectors
            .on_connected(Box::new(move |slot, connected| {
                if let Some(runner) = told.upgrade() {
                    runner.signed_in(slot, connected);
                }
            }));
        runner
    }

    /// Reads the runs on disk, ending those an earlier rlxd left in flight.
    fn load(&self) {
        let Ok(entries) = std::fs::read_dir(store::runs_dir(&self.home)) else {
            return;
        };
        let boot = process::boot_id();
        let mut restarted = Vec::new();
        let mut put_back = Vec::new();
        for entry in entries.flatten() {
            let Some(id) = entry
                .file_name()
                .to_str()
                .and_then(|name| RunId::new(name).ok())
            else {
                continue;
            };
            let dir = RunDir::of(&self.home, &id);
            let mut record = match dir.read_record() {
                Ok(record) if record.run_id == id && record.version <= store::RECORD_VERSION => {
                    record
                }
                Ok(record) if record.run_id != id => {
                    warning!("run {id}: its record names another run; it is left as it is");
                    continue;
                }
                Ok(record) => {
                    warning!(
                        "run {id}: its record is version {}, newer than this rlxd reads; it is \
                         left as it is",
                        record.version
                    );
                    continue;
                }
                Err(e) => {
                    warning!("run {id}: its record could not be read ({e}); it is left as it is");
                    continue;
                }
            };
            // A record written in another boot: its processes are gone, and its last
            // unsynced events may be too.
            let rebooted = matches!((&record.boot, &boot), (Some(then), Some(now)) if !process::same_boot(then, now));
            // Swept only in the boot it ran in, known to be: in another, its pid and group
            // id may be any process's, and on Linux its start time counts from another boot.
            let this_boot = matches!((&record.boot, &boot), (Some(then), Some(now)) if process::same_boot(then, now));
            if record.state.is_live()
                && this_boot
                && let Some(process) = &record.process
                && let Some(started) = &process.started
                && process::sweep(process.pid, started, id.as_str())
            {
                info!("run {id}: ended what an earlier rlxd left of its process group");
            }
            if let Err(e) = store::repair(&dir.events()) {
                warning!("run {id}: its log could not be repaired: {e}");
            }
            let tail = store::tail(&dir.events()).unwrap_or_else(|e| {
                warning!("run {id}: its log could not be read: {e}");
                store::Tail::default()
            });
            // An end the log holds and the record doesn't: the crash came between them.
            if record.state.is_live()
                && let Some(adopted) = store::adopt_end(&tail, record.attempt, &mut record)
            {
                info!("run {id}: took its logged {adopted} into its record");
                if let Err(e) = dir.write_record(&record) {
                    warning!("run {id}: its record was not written: {e}");
                }
            }
            let log_len = std::fs::metadata(dir.events()).map_or(0, |log| log.len());
            let live = record.state.is_live();
            let text = if live {
                store::attempt_text(&dir.events(), record.attempt)
            } else {
                String::new()
            };
            // A state event the record holds and the log lost (a crash between the two):
            // it is put back, numbered as before.
            let lost = record
                .last_event
                .as_ref()
                .filter(|event| {
                    event["run_seq"]
                        .as_u64()
                        .is_some_and(|n| n > tail.last_run_seq)
                })
                .cloned();
            let mut last_run_seq = match &lost {
                Some(event) => event["run_seq"].as_u64().unwrap_or(1) - 1,
                None => record.last_run_seq.max(tail.last_run_seq),
            };
            // Up to UNSYNCED_MAX events a client saw may be gone with the old boot: what
            // comes next is numbered past them, so no run_seq is given twice. A lost state
            // event is put back at its own run_seq first.
            let skip = if live && rebooted {
                u64::from(UNSYNCED_MAX)
            } else {
                0
            };
            if lost.is_none() {
                last_run_seq += skip;
            }
            // A failed run's sign-in needs-you stays out until its connectors are back.
            let auth = if record.state == RunState::Failed {
                record.auth.clone()
            } else {
                Vec::new()
            };
            let needs_you = (record.state == RunState::NeedsYou || !auth.is_empty())
                .then(|| format!("run:{id}:{}", record.attempt));
            let run = Arc::new(Run {
                job_id: record.job_id.clone(),
                loud: record.loud,
                watch_job: false,
                absent: record.app_absent.clone(),
                call: record.connectors_call.then(call::CallRun::ended),
                client: record.client.clone(),
                dir,
                inner: Mutex::new(RunInner {
                    state: record.state,
                    attempt: record.attempt,
                    started_at: record.started_at.clone(),
                    ended_at: record.ended_at.clone(),
                    last_run_seq,
                    session: record.session.clone(),
                    session_started: record.session_started,
                    structured_output: record.structured_output.clone(),
                    process: None,
                    tree: None,
                    ending: None,
                    placed: false,
                    seeded: false,
                    events: None,
                    text,
                    last_line: tail.last_line.map(bus::Line::from),
                    reply: None,
                    needs_you,
                    auth,
                    home: record.home.clone(),
                    claude_versions: record.claude_versions.clone(),
                    unversioned_starts: record.unversioned_starts,
                    claude_binaries: record.claude_binaries.clone(),
                    account: record
                        .account
                        .unwrap_or(RunAccount::new(None, RouteBy::Default)),
                    unsynced: 0,
                    logged: tail.last_run_seq,
                    // A call still executing when its rlxd stopped may have run: unknown.
                    calls: record
                        .calls
                        .iter()
                        .cloned()
                        .map(|mut call| {
                            if call.state == rlxd_proto::CallState::Executing {
                                call.state = rlxd_proto::CallState::Unknown;
                            }
                            call
                        })
                        .collect(),
                    pinned_call_used: record.pinned_call_used,
                    hook_key: None,
                    launch_id: None,
                    listed: gate::Listed::default(),
                    last_state_event: record.last_event.clone(),
                    gate: HashMap::new(),
                    stopped: None,
                }),
                state: watch::Sender::new(record.state),
                logged: watch::Sender::new(tail.last_run_seq),
                logged_len: std::sync::atomic::AtomicU64::new(log_len),
                view: Mutex::new(View {
                    state: record.state,
                    attempt: record.attempt,
                    started_at: record.started_at.clone(),
                    ended_at: record.ended_at.clone(),
                    last_run_seq,
                    account: record
                        .account
                        .unwrap_or(RunAccount::new(None, RouteBy::Default)),
                }),
                ends: watch::Sender::new(if record.state.is_live() {
                    Vec::new()
                } else {
                    vec![(record.attempt, record.state)]
                }),
                init: watch::Sender::new(InitSeen::default()),
                params: record.params,
            });
            if let Some(event) = lost {
                put_back.push((Arc::clone(&run), event, skip));
            }
            if live {
                restarted.push(Arc::clone(&run));
            }
            self.runs().by_id.insert(id, run);
        }
        for (run, event, skip) in put_back {
            let mut inner = run.inner();
            let r#type = event["type"].as_str().unwrap_or_default().to_owned();
            let Some(Value::Object(data)) = event.get("data").cloned() else {
                continue;
            };
            info!(
                "run {}: put back its {type}, which its log had lost",
                run.params.run_id
            );
            let _ = self.publish(&run, &mut inner, &r#type, data, Durability::Logged);
            inner.last_run_seq += skip;
        }
        for run in restarted {
            let mut inner = run.inner();
            let failed = RunFailedData::new(
                FailReason::EngineRestarted,
                "rlxd stopped while the run was in flight; run.resume goes on with it",
                inner.text.clone(),
            );
            self.end(&run, &mut inner, End::Failed(failed));
        }
    }

    /// Notes on the runs scheduler jobs fire, from now on: for the scheduler, once.
    pub fn notes(&self) -> tokio::sync::mpsc::UnboundedReceiver<RunNote> {
        let (send, notes) = tokio::sync::mpsc::unbounded_channel();
        if self.notes.set(send).is_err() {
            warning!("runner: a second follower of job runs' notes is ignored");
        }
        notes
    }

    fn note(&self, note: RunNote) {
        if let Some(notes) = self.notes.get() {
            let _ = notes.send(note);
        }
    }

    /// Whether run `id` is queued or running, without its lock: for a job's overlap.
    pub fn live(&self, id: &RunId) -> bool {
        self.state(id).is_some_and(RunState::is_live)
    }

    /// Run `id`'s state now, without its lock; `None` for a run rlxd doesn't know.
    pub fn state(&self, id: &RunId) -> Option<RunState> {
        self.runs().by_id.get(id).map(|run| *run.state.borrow())
    }

    fn runs(&self) -> MutexGuard<'_, Runs> {
        self.runs.lock().unwrap_or_else(|p| p.into_inner())
    }

    /// The `claude` a run starts: the absolute path the app's environment resolved to
    /// (4.3), or the refusal `run.start` gives when it resolved to none rlxd runs.
    fn claude_to_run(&self) -> Result<PathBuf, ErrorBody> {
        claude_from(self.env.claude())
    }

    /// Every run rlxd knows now, to read with the runner's lock let go.
    fn snapshot(&self) -> Vec<Arc<Run>> {
        self.runs().by_id.values().cloned().collect()
    }

    /// `status`'s `runs`: how many run, and how many wait.
    pub fn counts(&self) -> (u64, u64) {
        // Each run's state is read from its watch, with no lock of the run's or the
        // runner's held: a run's own lock may be held over a slow disk, and status never
        // waits on it.
        let runs = self.snapshot();
        let states: Vec<RunState> = runs.iter().map(|r| *r.state.borrow()).collect();
        let count = |state| {
            let n = states.iter().filter(|s| **s == state).count();
            u64::try_from(n).unwrap_or(u64::MAX)
        };
        (count(RunState::Running), count(RunState::Queued))
    }

    /// `run.start`: the run is recorded, and started or queued. Refused with
    /// `kind_mount_mismatch`, `pinned_call_required` (only that it is there: the gate
    /// enforces it, 5.1), `run_exists`, `claude_not_found` or `claude_not_runnable` when
    /// the `claude` resolved for the app's environment (4.3) is none rlxd runs, or
    /// `run_start_failed` when rlxd is stopping or the run's record can't be written.
    ///
    /// `account` is the run's route (#15, [`crate::route::Router::route`]): the account a
    /// pinned or routed run starts on, which every attempt keeps, or `default`.
    pub fn start(
        self: &Arc<Self>,
        params: RunStartParams,
        client: &str,
        job: Option<JobTag>,
        account: RunAccount,
    ) -> Result<RunRef, ErrorBody> {
        check_start(&params)?;
        let job = Started::of(job);
        self.start_checked(params, client, job, None, account)
    }

    /// [`Runner::start`], its params checked; `call` for a `connectors.call` run.
    fn start_checked(
        self: &Arc<Self>,
        params: RunStartParams,
        client: &str,
        job: Started,
        call: Option<call::CallRun>,
        account: RunAccount,
    ) -> Result<RunRef, ErrorBody> {
        if self.stopping.load(Ordering::SeqCst) {
            return Err(refusal(
                codes::RUN_START_FAILED,
                "rlxd is stopping: start the run once it is back".to_owned(),
            ));
        }
        if let Err(why) = &self.hook {
            return Err(refusal(
                codes::HOOK_NOT_FOUND,
                format!(
                    "{why}; a run's gate hook is always rlxd-hook by its absolute path, \
                     never a name looked up on PATH"
                ),
            ));
        }
        self.claude_to_run()?;
        let id = params.run_id.clone();
        let dir = RunDir::of(&self.home, &id);
        {
            // The id is taken here; the record is written outside the runner's lock.
            let mut runs = self.runs();
            if runs.erasing.contains(&params.space) {
                return Err(refusal(
                    codes::RUN_START_FAILED,
                    format!(
                        "the space {:?} is being erased: start the run once it is",
                        params.space
                    ),
                ));
            }
            if runs.by_id.contains_key(&id) || runs.reserved.contains_key(&id) {
                return Err(refusal(
                    codes::RUN_EXISTS,
                    format!("rlxd already knows a run {id}: pick a new run_id"),
                ));
            }
            runs.reserved.insert(id.clone(), params.space.clone());
        }
        // A folder rlxd didn't read at its start is a run too: the disk is looked at with
        // the id reserved, and no lock held.
        if blocking(|| dir.exists()) {
            self.runs().reserved.remove(&id);
            return Err(refusal(
                codes::RUN_EXISTS,
                format!("rlxd already knows a run {id}: pick a new run_id"),
            ));
        }
        let started_at = clock::now();
        let run = Arc::new(Run {
            job_id: job.job_id,
            loud: job.loud,
            watch_job: job.watch,
            absent: job.absent,
            call,
            client: client.to_owned(),
            dir,
            inner: Mutex::new(RunInner {
                state: RunState::Queued,
                attempt: 1,
                started_at: started_at.clone(),
                ended_at: None,
                last_run_seq: 0,
                session: None,
                structured_output: None,
                process: None,
                tree: None,
                ending: None,
                placed: false,
                seeded: false,
                events: None,
                text: String::new(),
                last_line: None,
                reply: None,
                needs_you: None,
                auth: Vec::new(),
                home: None,
                claude_versions: Vec::new(),
                unversioned_starts: Some(0),
                claude_binaries: Some(Vec::new()),
                account,
                unsynced: 0,
                logged: 0,
                session_started: false,
                calls: Vec::new(),
                pinned_call_used: false,
                hook_key: None,
                launch_id: None,
                listed: gate::Listed::default(),
                last_state_event: None,
                gate: HashMap::new(),
                stopped: None,
            }),
            state: watch::Sender::new(RunState::Queued),
            logged: watch::Sender::new(0),
            logged_len: std::sync::atomic::AtomicU64::new(0),
            view: Mutex::new(View {
                state: RunState::Queued,
                attempt: 1,
                started_at,
                ended_at: None,
                last_run_seq: 0,
                account,
            }),
            ends: watch::Sender::new(Vec::new()),
            init: watch::Sender::new(InitSeen::default()),
            params,
        });
        let created = blocking(|| {
            wait_if(self.slow_start.as_ref(), &run.params.space);
            run.dir.create()?;
            let mut inner = run.inner();
            inner.events = Some(run.dir.open_events()?);
            run.dir.write_record(&run.record(&inner))
        });
        if let Err(e) = created {
            let _ = std::fs::remove_dir_all(run.dir.path());
            self.runs().reserved.remove(&id);
            return Err(refusal(
                codes::RUN_START_FAILED,
                format!("the run's record could not be written: {e}"),
            ));
        }
        let mut runs = self.runs();
        runs.reserved.remove(&id);
        if runs.erasing.contains(&run.params.space) {
            // The space began to be erased while the record was written: back out.
            drop(runs);
            let _ = std::fs::remove_dir_all(run.dir.path());
            return Err(refusal(
                codes::RUN_START_FAILED,
                format!(
                    "the space {:?} is being erased: start the run once it is",
                    run.params.space
                ),
            ));
        }
        runs.by_id.insert(id.clone(), Arc::clone(&run));
        let kind = run.params.kind;
        let pool = runs.pools.entry(kind).or_default();
        let queued = if pool.active < kind.pool() {
            pool.active += 1;
            None
        } else {
            pool.waiting.push_back(Arc::clone(&run));
            Some(u32::try_from(pool.waiting.len()).unwrap_or(u32::MAX))
        };
        drop(runs);
        info!("run {id}: a {kind} run, from {client}");
        match queued {
            None => self.launch(&run),
            Some(position) => {
                let mut inner = run.inner();
                self.emit(
                    &run,
                    &mut inner,
                    run_types::QUEUED,
                    &RunQueuedData::new(position),
                );
            }
        }
        Ok(RunRef::new(id))
    }

    /// `run.cancel`: a queued run leaves its queue, and a running one has its process tree
    /// killed; both end `failed {reason: "cancelled"}` with their partial text, and so
    /// does one that waits for the user. A run that has ended is left as it was.
    pub async fn cancel(self: &Arc<Self>, id: &RunId) -> Result<RunCancelData, ErrorBody> {
        let run = self.find(id)?;
        let mut ends = run.ends.subscribe();
        {
            // Out of its queue first, under the runner's lock, so no place goes to it. No
            // run's lock is taken under it: a run's may be held over a slow disk. (A run
            // not waiting is not in the queue, and stays out of it.)
            let mut runs = self.runs();
            if let Some(pool) = runs.pools.get_mut(&run.params.kind) {
                pool.waiting.retain(|waiting| !Arc::ptr_eq(waiting, &run));
            }
        }
        // The run's lock may be held over a slow disk: wait for it as blocking work, so no
        // other task waits behind this one on its worker.
        let decided = blocking(|| {
            let mut inner = run.inner();
            match inner.state {
                state @ (RunState::Queued | RunState::NeedsYou) => {
                    let message = if state == RunState::Queued {
                        "the run was cancelled while it waited for its turn"
                    } else {
                        "the run was cancelled while it waited for the user"
                    };
                    let failed =
                        RunFailedData::new(FailReason::Cancelled, message, inner.text.clone());
                    let placed = self.end(&run, &mut inner, End::Failed(failed));
                    let ended = inner.state;
                    drop(inner);
                    self.release_if(placed, run.params.kind);
                    Ok(Cancel::Ended(ended))
                }
                RunState::Running => {
                    inner.ending.get_or_insert(FailReason::Cancelled);
                    // A tree not started yet sees `ending` before it starts.
                    if let Some(tree) = &inner.tree {
                        tree.kill();
                    }
                    Ok(Cancel::Ends(inner.attempt))
                }
                state @ (RunState::Done | RunState::Failed) => Err(state),
            }
        });
        let attempt = match decided {
            Err(state) => return Ok(RunCancelData::new(id.clone(), false, state)),
            Ok(Cancel::Ended(state)) => {
                return Ok(RunCancelData::new(
                    id.clone(),
                    state == RunState::Failed,
                    state,
                ));
            }
            Ok(Cancel::Ends(attempt)) => attempt,
        };
        // The answer is how the attempt it cancelled ended, whatever a resume did since.
        let of_it = |ends: &Vec<(u64, RunState)>| {
            ends.iter()
                .rev()
                .find(|(ended, _)| *ended == attempt)
                .map(|(_, state)| *state)
        };
        let _ =
            tokio::time::timeout(CANCEL_WAIT, ends.wait_for(|ends| of_it(ends).is_some())).await;
        if let Some(delay) = self.cancel_reply_delay {
            tokio::time::sleep(delay).await;
        }
        let ended = of_it(&ends.borrow());
        Ok(match ended {
            Some(state) => RunCancelData::new(id.clone(), state == RunState::Failed, state),
            // Not ended within the wait: as it is now.
            None => RunCancelData::new(id.clone(), false, *run.state.borrow()),
        })
    }

    /// `run.resume`: a run with no live process goes on as a new attempt, with the same
    /// `run_id` and `--resume <run_id>`, its own settings file, and the app's reply (or
    /// "Continue.") as its first message. It takes its place in its pool, as a start does.
    /// Refused: `run_alive` for a queued or running run, `not_resumable` for a
    /// `send_executor` (a send is never retried), `no_session` for a session-less run, and
    /// `claude_not_found` or `claude_not_runnable` as `run.start` is (4.3).
    pub fn resume(self: &Arc<Self>, params: RunResumeParams) -> Result<RunResumeData, ErrorBody> {
        if self.stopping.load(Ordering::SeqCst) {
            return Err(refusal(
                codes::RUN_START_FAILED,
                "rlxd is stopping: resume the run once it is back".to_owned(),
            ));
        }
        let run = self.find(&params.run_id)?;
        // Only a scheduled fire starts or goes on with a run under an app-absent policy
        // (#26, #4766): with no app, its resume is no one's, whatever the role.
        if run.absent.is_some() && !self.app_present() {
            return Err(refusal(
                codes::APP_ABSENT,
                format!(
                    "run {} is a run_when: always job's: with no app gate client connected, \
                     only the job's scheduled fires run; resume it once an app is connected, \
                     which then decides each of its calls",
                    params.run_id
                ),
            ));
        }
        self.claude_to_run()?;
        let id = params.run_id;
        {
            // The run is held for this resume under the runner's lock, and no run's lock
            // is taken under it: an erase of its space counts it live meanwhile, and a
            // second resume is refused.
            let mut runs = self.runs();
            // An erase may have taken the run between find() and here: then it is gone.
            if !runs
                .by_id
                .get(&id)
                .is_some_and(|known| Arc::ptr_eq(known, &run))
            {
                return Err(refusal(
                    codes::UNKNOWN_RUN,
                    format!("rlxd knows no run {id}"),
                ));
            }
            if runs.erasing.contains(&run.params.space) {
                return Err(refusal(
                    codes::RUN_START_FAILED,
                    format!("the space {:?} is being erased", run.params.space),
                ));
            }
            if runs.reserved.contains_key(&id) {
                return Err(refusal(
                    codes::RUN_ALIVE,
                    format!("run {id} is being resumed already"),
                ));
            }
            runs.reserved.insert(id.clone(), run.params.space.clone());
        }
        if let Some(delay) = self.resume_delay {
            std::thread::sleep(delay);
        }
        let resumed = self
            .account_still_known(&run)
            .and_then(|()| self.resume_under_its_lock(&run, params.reply));
        let kind = run.params.kind;
        let queued = {
            let mut runs = self.runs();
            runs.reserved.remove(&id);
            if resumed.is_err() {
                None
            } else {
                let pool = runs.pools.entry(kind).or_default();
                if pool.active < kind.pool() {
                    pool.active += 1;
                    None
                } else {
                    pool.waiting.push_back(Arc::clone(&run));
                    Some(u32::try_from(pool.waiting.len()).unwrap_or(u32::MAX))
                }
            }
        };
        let attempt = resumed?;
        info!("run {id}: resumed, attempt {attempt}");
        match queued {
            None => self.launch(&run),
            Some(position) => {
                let mut inner = run.inner();
                // Unless a cancel ended it meanwhile: its place in the queue then goes on
                // when its turn comes (launch()). Its record says queued already
                // (resume_under_its_lock).
                if inner.state == RunState::Queued {
                    self.emit(
                        &run,
                        &mut inner,
                        run_types::QUEUED,
                        &RunQueuedData::new(position),
                    );
                }
            }
        }
        Ok(RunResumeData::new(id, attempt))
    }

    /// Whether a pinned or routed run's account is one rlx still knows, with both its
    /// homes (#15): a resume keeps the run's account and never picks another, so it is
    /// refused `no_such_account` (or `account_unknown`) otherwise. Worked out with no
    /// run's lock held.
    fn account_still_known(&self, run: &Run) -> Result<(), ErrorBody> {
        let account = run.inner().account;
        let Some(slot) = account.slot.filter(|_| account.by != RouteBy::Default) else {
            return Ok(());
        };
        match self.connectors.account(slot) {
            Some(known) if known.homes_known() => Ok(()),
            Some(_) => Err(refusal(
                codes::ACCOUNT_UNKNOWN,
                format!(
                    "run {} is on account {slot}, whose homes rlxd doesn't know now: it \
                     resumes there or nowhere",
                    run.params.run_id
                ),
            )),
            None => Err(refusal(
                codes::NO_SUCH_ACCOUNT,
                format!(
                    "run {} is on account {slot}, which rlx no longer knows: it resumes \
                     there or nowhere",
                    run.params.run_id
                ),
            )),
        }
    }

    /// `run.resume`'s checks and its new attempt, under the run's own lock alone: the
    /// attempt's number, or the refusal.
    fn resume_under_its_lock(&self, run: &Run, reply: Option<String>) -> Result<u64, ErrorBody> {
        let id = &run.params.run_id;
        let mut inner = run.inner();
        if inner.state.is_live() {
            return Err(refusal(
                codes::RUN_ALIVE,
                format!(
                    "run {id} is {}: only a run with no live process resumes",
                    inner.state
                ),
            ));
        }
        if run.call.is_some() {
            return Err(refusal(
                codes::NOT_RESUMABLE,
                format!(
                    "run {id} is a connectors.call, which is never resumed: make the call again"
                ),
            ));
        }
        if run.params.kind == RunKind::SendExecutor {
            return Err(refusal(
                codes::NOT_RESUMABLE,
                format!(
                    "run {id} is a send_executor, which is never resumed: a send is never retried"
                ),
            ));
        }
        if run.params.persists() && !inner.session_started {
            return Err(refusal(
                codes::NO_SESSION,
                format!(
                    "run {id} never reached run.started, so Claude Code holds no session \
                     of it to resume: start a new run"
                ),
            ));
        }
        if !run.params.persists() {
            return Err(refusal(
                codes::NO_SESSION,
                format!(
                    "run {id} kept no session (persist_session: false), so there is none to resume"
                ),
            ));
        }
        inner.attempt += 1;
        inner.ending = None;
        inner.reply = reply;
        inner.ended_at = None;
        inner.state = RunState::Queued;
        // Durable before shown or published: the record holds the new attempt, queued and
        // with no needs-you out, before run.list shows it or anyone hears the needs-you
        // cleared. The next rlxd after a crash between the two never finds it out again.
        inner.auth.clear();
        let needs_you = inner.needs_you.take();
        self.write_state(run, &inner);
        run.state.send_replace(RunState::Queued);
        run.show(&inner);
        self.publish_cleared(needs_you);
        Ok(inner.attempt)
    }

    /// Writes `run`'s record as `inner` holds it, a new state of the run's, before
    /// anything shows or publishes it (test builds: held for `RLXD_TEST_SLOW_RECORD`).
    fn write_state(&self, run: &Run, inner: &RunInner) {
        let record = run.record(inner);
        let written = blocking(|| {
            wait_if(self.slow_record.as_ref(), &run.params.space);
            run.dir.write_record(&record)
        });
        if let Err(e) = written {
            warning!("run {}: its record was not written: {e}", run.params.run_id);
        }
    }

    /// Publishes `needs_you.cleared` for `needs_you`, a needs-you the run's record no
    /// longer holds.
    fn publish_cleared(&self, needs_you: Option<String>) {
        if let Some(id) = needs_you {
            self.publish_needs_you(run_types::NEEDS_YOU_CLEARED, &NeedsYouClearedData::new(id));
        }
    }

    /// Publishes what `run`'s end settled and raised on the `needs_you` topic, its record
    /// holding the end already (test builds: the raise held for `RLXD_TEST_SLOW_RAISE`).
    fn tell(&self, run: &Run, heard: Heard) {
        self.publish_cleared(heard.cleared);
        if !heard.raised.is_empty() {
            blocking(|| wait_if(self.slow_raise.as_ref(), &run.params.space));
        }
        for raised in &heard.raised {
            self.publish_needs_you(run_types::NEEDS_YOU_RAISED, raised);
        }
    }

    /// `run.get`: one run, from what rlxd holds of it, which its record and log on disk
    /// hold too, so it survives a restart. For an app-role reader holding the gate
    /// (`app`), each pending candidate in the ledger carries its drafted input (#26), read
    /// from the sink with the run's lock let go; any other reader gets its id alone.
    pub fn get_for(&self, id: &RunId, app: bool) -> Result<RunGetData, ErrorBody> {
        let mut data = self.get_data(id)?;
        if app {
            for call in &mut data.calls {
                if let Some(candidate) = call.candidate.take() {
                    let input = self.pending.input_of(id.as_str(), &candidate.id);
                    call.candidate = Some(match input {
                        Some(input) => candidate.with_input(input),
                        None => candidate,
                    });
                }
            }
        }
        Ok(data)
    }

    fn get_data(&self, id: &RunId) -> Result<RunGetData, ErrorBody> {
        let run = self.find(id)?;
        let inner = run.inner();
        let mut data = RunGetData::new(
            id.clone(),
            run.params.kind,
            inner.state,
            inner.started_at.clone(),
        );
        data.attempt = inner.attempt;
        data.space.clone_from(&run.params.space);
        data.client.clone_from(&run.client);
        data.job_id.clone_from(&run.job_id);
        data.ended_at.clone_from(&inner.ended_at);
        data.finished_at.clone_from(&inner.ended_at);
        data.last_run_seq = inner.last_run_seq;
        data.last_event = inner
            .last_line
            .as_ref()
            .and_then(|line| serde_json::from_slice::<Event>(line).ok());
        data.session.clone_from(&inner.session);
        data.structured_output.clone_from(&inner.structured_output);
        // The gate's ledger: what the app reads of a send after any end (5.1).
        data.calls.clone_from(&inner.calls);
        data.account = Some(inner.account);
        Ok(data)
    }

    /// `run.list`: every run rlxd knows, live or ended, those from before a restart too,
    /// the latest started first, of `states` and `job_id` when given, at most `limit`.
    pub fn list(&self, params: &RunListParams) -> RunListData {
        // Each run's view is read with the runner's lock let go, and not its own lock,
        // which may be held over a slow disk.
        let mut summaries: Vec<RunSummary> = self
            .snapshot()
            .iter()
            .filter(|run| params.job_id.is_none() || run.job_id == params.job_id)
            .filter_map(|run| {
                let view = run.view();
                if let Some(states) = &params.states
                    && !states.contains(&view.state)
                {
                    return None;
                }
                let mut summary = RunSummary::new(
                    run.params.run_id.clone(),
                    run.params.kind,
                    view.state,
                    view.started_at,
                );
                summary.ended_at = view.ended_at;
                summary.last_run_seq = view.last_run_seq;
                summary.job_id.clone_from(&run.job_id);
                summary.client.clone_from(&run.client);
                summary.attempt = view.attempt;
                summary.space.clone_from(&run.params.space);
                summary.account = Some(view.account);
                Some(summary)
            })
            .collect();
        summaries.sort_by(|a, b| {
            b.started_at
                .cmp(&a.started_at)
                .then_with(|| a.run_id.cmp(&b.run_id))
        });
        if let Some(limit) = params.limit {
            summaries.truncate(usize::try_from(limit).unwrap_or(usize::MAX));
        }
        RunListData::new(summaries)
    }

    /// `run.events`: where a replay of the run's log on disk starts. It never reads the
    /// bus's buffer, so a run the buffer has dropped replays whole.
    pub fn replay(&self, params: &RunEventsParams) -> Result<Replay, ErrorBody> {
        let run = self.find(&params.run_id)?;
        Ok(Replay {
            reader: store::Reader::new(run.dir.events()),
            from: params.from_run_seq,
            through: 0,
            logged: run.logged.subscribe(),
            states: run.state.subscribe(),
            run,
        })
    }

    /// `space.erase`: deletes the space's folder, the Claude Code session files of its
    /// runs, and rlxd's records of them (2.5).
    ///
    /// - Refused, removing nothing: `runs_live` while a run in the space is queued or
    ///   running; `link_refused`, with `detail.paths`, when a link (a junction on Windows)
    ///   is on the way: `<home>/spaces`, the space itself, a config directory, its
    ///   `projects`, the space's project folder there, or (for a run whose session files
    ///   go) its `file-history`, `tasks`, `session-env` or `debug`.
    /// - A link inside the space goes as a link, never followed, and is named in `links`;
    ///   so does one at or inside a run's session folder or file in its config directory.
    /// - A run's session file is `projects/<encoded space dir>/<run_id>.jsonl` (2.5's
    ///   alone), the space dir encoded as Claude Code does ([`project_folder`]), for its
    ///   resolved path and the path as given, under the one home that run recorded
    ///   ([`transcript_home`], contract #4276), and under no other. No other project folder
    ///   is touched, and a home that is gone has nothing of the run's.
    /// - Besides it, the files Claude Code keeps for that one session, keyed on its
    ///   session id (the `run_id`), under that same home ([`erase_layouts`], task #50):
    ///   `projects/<folder>/<run_id>/`, `file-history/<run_id>/`, `tasks/<run_id>/`,
    ///   `session-env/<run_id>/` and `debug/<run_id>.txt`, as far as the evidence row of
    ///   every Claude Code version the run ran on says. A run whose versions are not all
    ///   evidenced, or unknown, keeps them, and is named in `extra.skipped_unverified`. A
    ///   run that recorded no version is taken as on `probed`, the version installed now.
    /// - Some data may remain in Claude Code's own storage backend, whose place on disk is
    ///   not verified: unless every run of the space ran only Claude Code versions proven to
    ///   build no such backend on this machine's platforms ([`erase_layouts::backend_absent`],
    ///   task #58), judged on each process's own recorded version and never the installed
    ///   one, with no start unversioned, no record unread and no downloads mirror named
    ///   ([`mirror`]), `extra.storage_backend_unverified` names its keys and
    ///   `extra.complete` is `false` (#4875). A run with a start whose version is unknown
    ///   also keeps its session files, and is named in `extra.skipped_unverified`.
    /// - Claude Code's memory may hold the runs' data, and rlxd leaves it (a user's own
    ///   project memory may share its folder): `memory` is named whenever the space had a
    ///   run, so a space with one is never a full erase.
    /// - A run whose files can't all be removed keeps its record, and the erase fails
    ///   `erase_incomplete` with `detail {removed, failed}`; erasing again finishes it.
    /// - The runner's lock is held only to decide; every removal happens outside it, while
    ///   the space is marked as being erased, so no run starts in it meanwhile.
    pub fn erase(&self, name: &str, probed: Option<&str>) -> Result<SpaceEraseData, ErrorBody> {
        let root = spaces::root(&self.home);
        let space = root.join(name);
        let (ours, unread) = {
            let mut runs = self.runs();
            if runs.erasing.contains(name) {
                return Err(refusal(
                    codes::ERASE_IN_PROGRESS,
                    format!("the space {name:?} is being erased already: wait for that erase"),
                ));
            }
            let ours: Vec<Arc<Run>> = runs
                .by_id
                .values()
                .filter(|run| run.params.space == name)
                .cloned()
                .collect();
            let mut live: Vec<String> = ours
                .iter()
                .filter(|run| run.state.borrow().is_live())
                .map(|run| run.params.run_id.to_string())
                .collect();
            // A run being started in the space counts as live.
            live.extend(
                runs.reserved
                    .iter()
                    .filter(|(_, space)| *space == name)
                    .map(|(id, _)| id.to_string()),
            );
            if !live.is_empty() {
                let message = format!(
                    "the space {name:?} has runs in flight ({}): cancel them, or wait for \
                     them, first",
                    live.join(", ")
                );
                return Err(with_detail(
                    refusal(codes::RUNS_LIVE, message),
                    json!({"run_ids": live}),
                ));
            }
            runs.erasing.insert(name.to_owned());
            // Run records this rlxd did not load (unreadable, newer, or another run's): whose
            // space they are can't be told, so none can be vouched for (#5816, minor 7).
            let unread = unread_records(&store::runs_dir(&self.home), |id| {
                runs.by_id.keys().any(|run| run.as_str() == id)
            });
            (ours, unread)
        };
        let erased = blocking(|| {
            wait_if(self.slow_erase.as_ref(), name);
            self.erase_files(&root, &space, &ours, probed)
        });
        let mut runs = self.runs();
        runs.erasing.remove(name);
        let Erased {
            removed,
            links,
            failed,
            gone,
            skipped,
            mirror,
            memory,
        } = erased?;
        for run in &gone {
            runs.by_id.remove(&run.params.run_id);
        }
        drop(runs);
        // Their pending candidates hold the user's drafts: they go with the runs.
        blocking(|| {
            for run in &gone {
                self.pending.forget_run(run.params.run_id.as_str());
            }
        });
        for run in &gone {
            let mut inner = run.inner();
            self.clear_needs_you(&mut inner);
        }
        if !failed.is_empty() {
            let message = format!(
                "the space {name:?} was erased only in part: {} paths could not be removed; \
                 erase it again once they can be",
                failed.len()
            );
            return Err(with_detail(
                refusal(codes::ERASE_INCOMPLETE, message),
                json!({"removed": removed, "failed": failed, "links": links}),
            ));
        }
        // Claude Code's own storage backend may hold a run's data where rlxd has not verified
        // it on disk: never a full erase unless every run is proven to have built none (#4875,
        // task #58). Not when a record went unread, nor a downloads mirror is named, nor a
        // run started a Claude Code that named no version (an older record can't tell), nor
        // its versions are not proven on this machine's platforms. The installed version is
        // never taken for one a run used. And Claude Code's memory, which rlxd leaves (it
        // may be the user's own), may hold any run's data: named whenever there was one.
        let unproven = if !unread.is_empty() {
            Some(format!("run records not read: {}", unread.join(", ")))
        } else if let Some(mirror) = mirror {
            Some(format!(
                "a downloads mirror may have served Claude Code: {mirror}"
            ))
        } else {
            ours.iter().find_map(|run| {
                let inner = run.inner();
                let id = run.params.run_id.as_str();
                if inner.unversioned_starts != Some(0) {
                    Some(format!(
                        "run {id} started a Claude Code that named no version"
                    ))
                } else if !erase_layouts::binaries_proven(inner.claude_binaries.as_deref()) {
                    Some(format!(
                        "run {id} ran a Claude Code binary the evidence does not hold, or one \
                         not hashed"
                    ))
                } else if !erase_layouts::backend_absent(&inner.claude_versions) {
                    Some(format!(
                        "run {id} ran Claude Code {} on platforms not all read",
                        inner.claude_versions.join(", ")
                    ))
                } else {
                    None
                }
            })
        };
        let mut storage: Vec<String> = Vec::new();
        if !ours.is_empty() || !unread.is_empty() {
            if unproven.is_some() {
                storage.extend(
                    erase_layouts::STORAGE_UNVERIFIED
                        .iter()
                        .map(|key| (*key).to_owned()),
                );
            }
            // Claude Code's memory: left out only when every start of every run had it
            // off by the proven switch (#68), and no memory of the space is there.
            let memory_off = unproven.is_none()
                && memory.is_none()
                && ours.iter().all(|run| {
                    erase_layouts::memory_off_proven(run.inner().claude_binaries.as_deref())
                });
            if !memory_off {
                storage.push(erase_layouts::MEMORY.to_owned());
            }
        }
        info!(
            "space {name:?} erased: {} paths removed, {} run(s) left unverified; Claude Code's \
             own storage: {}",
            removed.len(),
            skipped.len(),
            match (&unproven, storage.is_empty()) {
                (_, true) => "nothing of its runs".to_owned(),
                (None, false) => "its memory may remain".to_owned(),
                (Some(why), false) => format!("not verified ({why}), so some data may remain"),
            }
        );
        Ok(SpaceEraseData::new(removed, links).with_unverified(skipped, storage))
    }

    /// The removals of `space.erase`, with no lock held: what it removed, the links inside
    /// the space it removed as links, what failed, and the runs now gone. Every folder on
    /// the way is opened once without following a link, and checked and removed through
    /// what was opened ([`remove`]): `<home>` and each run's home are roots, taken as they
    /// resolve; `spaces/`, the space, `projects/` and the space's project folder must not
    /// be links. Each run's home is gone into once, for the runs that recorded it, and
    /// only their session files are removed there; one that is a link goes as a link.
    fn erase_files(
        &self,
        root: &std::path::Path,
        space: &std::path::Path,
        ours: &[Arc<Run>],
        probed: Option<&str>,
    ) -> Result<Erased, ErrorBody> {
        let name = remove::name_of(space).to_owned();
        // The space as Claude Code saw it: resolved, before anything is removed.
        let resolved = spaces::resolved(space)
            .or_else(|_| spaces::resolved(root).map(|root| root.join(&name)))
            .unwrap_or_else(|_| space.to_path_buf());
        let mut folders = vec![project_folder(&resolved)];
        let given = project_folder(space);
        if !folders.contains(&given) {
            folders.push(given);
        }
        let internal = |e: std::io::Error| {
            refusal(
                codes::INTERNAL,
                format!("the space could not be erased: {e}"),
            )
        };
        let mut linked: Vec<String> = Vec::new();
        // The way to the space: <home> (a root), then spaces/, held.
        let spaces_held = match remove::walk(self.home.root(), &[OsStr::new("spaces")]) {
            Ok(Ok(held)) => held,
            Ok(Err(link)) => {
                linked.push(link.display().to_string());
                None
            }
            Err(e) => return Err(internal(e)),
        };
        if let Some(held) = &spaces_held
            && let Some(spaces_dir) = held.last()
            && matches!(
                spaces_dir.child(&name).map_err(internal)?,
                remove::Opened::Link | remove::Opened::Mount
            )
        {
            linked.push(spaces_dir.path().join(&name).display().to_string());
        }
        // Each run's transcript is under the home that run recorded, else rlxd's own (2.5,
        // contract #4276), and nowhere else: the space's project folder there, held, for
        // each such home once. A home is a root, resolved once (a relative one against the
        // space Claude Code ran in); below it, nothing follows a link, and what is joined
        // is one plain name each, never `..`.
        let mut homes: BTreeMap<PathBuf, Vec<usize>> = BTreeMap::new();
        for (i, run) in ours.iter().enumerate() {
            let recorded = run.inner().home.clone();
            if let Some(home) = transcript_home(recorded.as_deref(), &resolved) {
                homes.entry(home).or_default().push(i);
            }
        }
        // A downloads mirror any of their config directories or this machine's managed
        // settings name (task #58): read before anything goes.
        let mirror = mirror::why(
            &homes.keys().cloned().collect::<Vec<_>>(),
            &mirror::Sources::machine(),
        );
        // And Claude Code's memory of the space, which rlxd leaves (#68).
        let memory = mirror::memory_why(
            &homes.keys().cloned().collect::<Vec<_>>(),
            &folders,
            space,
            &mirror::Sources::machine(),
        );
        if folders.iter().any(|folder| !plain_name(OsStr::new(folder))) {
            return Err(internal(std::io::Error::other(
                "the space's project folder is not one plain name",
            )));
        }
        // Each run's session files beyond the transcript (task #50): only those the evidence
        // rows of every Claude Code version it ran on name, else none, and it is named.
        let mut skipped = Vec::new();
        let extra: Vec<Vec<erase_layouts::SessionPath>> = ours
            .iter()
            .map(|run| {
                let (mut versions, unsettled) = {
                    let inner = run.inner();
                    let unsettled = inner.unversioned_starts.is_some_and(|starts| starts > 0);
                    (inner.claude_versions.clone(), unsettled)
                };
                // A start whose init never named its version (task #58): what it wrote
                // is not known, so nothing beyond the transcript goes.
                if unsettled {
                    skipped.push(EraseSkipped::new(run.params.run_id.as_str(), versions));
                    return Vec::new();
                }
                if versions.is_empty()
                    && let Some(probed) = probed
                {
                    versions.push(probed.to_owned());
                }
                erase_layouts::evidenced(&versions).unwrap_or_else(|| {
                    skipped.push(EraseSkipped::new(run.params.run_id.as_str(), versions));
                    Vec::new()
                })
            })
            .collect();
        // The config directory's folders those files are in, held, under each home that
        // runs needing them recorded: `file-history`, `tasks`, `session-env`, `debug`.
        let mut config_held: Vec<(Vec<usize>, erase_layouts::SessionPath, Vec<remove::Dir>)> =
            Vec::new();
        for (home, runs) in &homes {
            for kind in erase_layouts::SessionPath::IN_CONFIG_HOME {
                let needing: Vec<usize> = runs
                    .iter()
                    .copied()
                    .filter(|&i| extra[i].contains(&kind))
                    .collect();
                if needing.is_empty() {
                    continue;
                }
                match remove::walk(home, &[OsStr::new(kind.folder())]) {
                    Ok(Ok(Some(held))) => config_held.push((needing, kind, held)),
                    Ok(Ok(None)) => {}
                    Ok(Err(link)) => linked.push(link.display().to_string()),
                    Err(e) => return Err(internal(e)),
                }
            }
        }
        let mut projects_held: Vec<(Vec<usize>, Vec<remove::Dir>)> = Vec::new();
        for (home, runs) in &homes {
            for folder in &folders {
                match remove::walk(home, &[OsStr::new("projects"), OsStr::new(folder)]) {
                    Ok(Ok(Some(held))) => projects_held.push((runs.clone(), held)),
                    // The home, its projects/ or the space's folder there is gone: nothing
                    // of the run's to remove there.
                    Ok(Ok(None)) => {}
                    Ok(Err(link)) => linked.push(link.display().to_string()),
                    Err(e) => return Err(internal(e)),
                }
            }
        }
        linked.sort();
        linked.dedup();
        if !linked.is_empty() {
            let message = format!(
                "erasing the space would go through links or mount points, which rlxd does \
                 not follow ({}); nothing was removed",
                linked.join(", ")
            );
            return Err(with_detail(
                refusal(codes::LINK_REFUSED, message),
                json!({"paths": linked}),
            ));
        }
        let mut removed = Vec::new();
        let mut links: Vec<String> = Vec::new();
        let mut failed: Vec<Value> = Vec::new();
        let fail = |failed: &mut Vec<Value>, path: &std::path::Path, e: &std::io::Error| {
            failed.push(json!({"path": path.display().to_string(), "error": e.to_string()}));
        };
        // Each run's transcript, through the project folders held under its own home.
        let mut kept: Vec<&Arc<Run>> = Vec::new();
        for (i, run) in ours.iter().enumerate() {
            let file = std::ffi::OsString::from(format!("{}.jsonl", run.params.run_id));
            if !plain_name(&file) {
                continue;
            }
            let before = failed.len();
            for (runs, held) in &projects_held {
                if !runs.contains(&i) {
                    continue;
                }
                let Some(project) = held.last() else {
                    continue;
                };
                let path = project.path().join(&file);
                match project.remove_file(&file) {
                    Ok(true) => removed.push(path.display().to_string()),
                    Ok(false) => {}
                    Err(e) => fail(&mut failed, &path, &e),
                }
            }
            // Its session's own files beside it (task #50), keyed on its session id alone.
            let session = std::ffi::OsString::from(run.params.run_id.as_str());
            if plain_name(&session) {
                if extra[i].contains(&erase_layouts::SessionPath::SessionDir) {
                    for (runs, held) in &projects_held {
                        if runs.contains(&i)
                            && let Some(project) = held.last()
                        {
                            remove_entry(project, &session, &mut removed, &mut links, &mut failed);
                        }
                    }
                }
                for (runs, kind, held) in &config_held {
                    let Some(folder) = held.last() else {
                        continue;
                    };
                    if !runs.contains(&i) {
                        continue;
                    }
                    let entry = kind.entry(&session);
                    if plain_name(&entry) {
                        remove_entry(folder, &entry, &mut removed, &mut links, &mut failed);
                    }
                }
            }
            if failed.len() > before {
                kept.push(run);
            }
        }
        // The space, through the held spaces/ folder.
        if let Some(held) = &spaces_held
            && let Some(spaces_dir) = held.last()
            && !matches!(spaces_dir.child(&name), Ok(remove::Opened::Missing))
        {
            // Named under the space's resolved path, as removed[] and space.ensure name it.
            let held_space = spaces_dir.path().join(&name);
            let shown = |path: &std::path::Path| {
                path.strip_prefix(&held_space)
                    .map_or_else(|_| path.to_path_buf(), |rest| resolved.join(rest))
            };
            let mut found = Vec::new();
            match spaces_dir.remove_tree(&name, &mut found) {
                Ok(()) => removed.push(resolved.display().to_string()),
                Err(e) => fail(&mut failed, &shown(&e.path), &e.error),
            }
            links.extend(found.iter().map(|path| shown(path).display().to_string()));
        }
        // rlxd's records of its runs: its own folder.
        let mut gone = Vec::new();
        for run in ours {
            if kept.iter().any(|k| Arc::ptr_eq(k, run)) {
                // Its record stays, so erasing again finds the run and finishes.
                continue;
            }
            match std::fs::remove_dir_all(run.dir.path()) {
                Ok(()) => {
                    removed.push(run.dir.path().display().to_string());
                    gone.push(Arc::clone(run));
                }
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => gone.push(Arc::clone(run)),
                Err(e) => fail(&mut failed, run.dir.path(), &e),
            }
        }
        drop(config_held);
        drop(projects_held);
        drop(spaces_held);
        Ok(Erased {
            removed,
            links,
            failed,
            gone,
            skipped,
            mirror,
            memory,
        })
    }

    /// Ends every run in flight as rlxd stops: no run starts from then on, each process
    /// tree is killed, and each run, queued or running, ends `failed {reason:
    /// "engine_restarted"}`, which `run.resume` goes on from.
    pub fn shutdown(&self) {
        self.stopping.store(true, Ordering::SeqCst);
        if let Some(tree) = self
            .probe_tree
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .as_ref()
        {
            tree.kill();
        }
        for run in self.snapshot() {
            let mut inner = run.inner();
            if !inner.state.is_live() {
                continue;
            }
            inner.ending.get_or_insert(FailReason::EngineRestarted);
            if let Some(tree) = &inner.tree {
                tree.kill();
            }
            let failed = RunFailedData::new(
                FailReason::EngineRestarted,
                "rlxd stopped while the run was in flight; run.resume goes on with it",
                inner.text.clone(),
            );
            // No place is given back: nothing starts while rlxd stops.
            self.end(&run, &mut inner, End::Failed(failed));
        }
    }

    /// The run `id`, or `unknown_run`.
    fn find(&self, id: &RunId) -> Result<Arc<Run>, ErrorBody> {
        self.runs()
            .by_id
            .get(id)
            .cloned()
            .ok_or_else(|| refusal(codes::UNKNOWN_RUN, format!("rlxd knows no run {id}")))
    }

    /// Starts `run`'s attempt, which holds a place in its pool.
    ///
    /// The run may have been cancelled after it left its queue and before this: then it
    /// is not started, and the place goes to the next run instead. So no Claude Code ever
    /// starts for a run that has ended.
    fn launch(self: &Arc<Self>, run: &Arc<Run>) {
        {
            let mut inner = run.inner();
            if inner.state != RunState::Queued || inner.ending.is_some() {
                drop(inner);
                info!(
                    "run {}: ended before its turn came; its place goes on",
                    run.params.run_id
                );
                self.release_if(true, run.params.kind);
                return;
            }
            inner.placed = true;
            inner.state = RunState::Running;
            inner.text.clear();
            // Durable before shown: run.list never says running of a run whose record
            // does not.
            self.write_state(run, &inner);
            run.state.send_replace(RunState::Running);
            run.show(&inner);
        }
        let runner = Arc::clone(self);
        let run = Arc::clone(run);
        tokio::spawn(async move {
            let end = if run.call.is_some() {
                runner.call_attempt(&run).await
            } else {
                runner.attempt(&run).await
            };
            let mut inner = run.inner();
            let placed = runner.end(&run, &mut inner, end);
            drop(inner);
            runner.release_if(placed, run.params.kind);
        });
    }

    /// Ends `run` as `end` says, unless it has ended already: its last event and its
    /// record. Whether it held a place in its pool, which the caller gives back
    /// ([`Runner::release_if`]) once it has let the run's lock go.
    fn end(&self, run: &Run, inner: &mut RunInner, end: End) -> bool {
        if !(inner.state.is_live() || inner.state == RunState::NeedsYou) {
            return false;
        }
        let mut question = None;
        let mut auth = Vec::new();
        let (state, r#type, data) = match end {
            End::Done(done) => {
                inner.session.clone_from(&done.session);
                inner.structured_output.clone_from(&done.structured_output);
                (RunState::Done, run_types::DONE, serde_json::to_value(&done))
            }
            End::NeedsYou(needs, done) => {
                inner.session.clone_from(&done.session);
                inner.structured_output.clone_from(&done.structured_output);
                question = Some(needs.clone());
                (
                    RunState::NeedsYou,
                    run_types::NEEDS_YOU,
                    serde_json::to_value(&needs),
                )
            }
            End::Failed(failed) => {
                // An identity read raises no needs-you (#4218): nobody waits on it, it is
                // never resumed, and what it found is filed under its account already
                // (`connector.changed` tells the app).
                if !run.call.as_ref().is_some_and(call::CallRun::is_identity) {
                    auth = failed
                        .connectors
                        .iter()
                        .flatten()
                        .filter(|c| c.status == rlxd_proto::ConnectorState::NeedsAuth.as_str())
                        .map(|c| c.id.clone())
                        .collect::<Vec<_>>();
                }
                (
                    RunState::Failed,
                    run_types::FAILED,
                    serde_json::to_value(&failed),
                )
            }
        };
        // A needs-you that was out is settled by any end, a new needs-you included. Each is
        // heard, settled or raised, only once the end is durable ([`Runner::
        // publish_telling`]): no client hears of a needs-you that the next rlxd, after a
        // crash, would hold otherwise.
        inner.auth.clear();
        let mut heard = Heard {
            cleared: inner.needs_you.take(),
            raised: Vec::new(),
        };
        // A call still open as the run ends is denied; one still executing may have run
        // (5.1). The attempt's hook key goes, so no hook of it is answered from now on.
        self.settle_open(run, inner);
        for call in &mut inner.calls {
            if call.state == rlxd_proto::CallState::Executing {
                call.state = rlxd_proto::CallState::Unknown;
            }
        }
        inner.hook_key = None;
        inner.state = state;
        inner.ended_at = Some(clock::now());
        inner.tree = None;
        inner.process = None;
        if let Some(needs) = question {
            // Raised once the end is durable and before the run's own event, so a capture
            // that stops at run.needs_you holds it (7.3).
            let id = format!("run:{}:{}", run.params.run_id, inner.attempt);
            let reason = match needs.reason {
                NeedsYouReason::Question => "question",
                NeedsYouReason::Denied => "denied",
            };
            let text = needs
                .question
                .clone()
                .unwrap_or_else(|| "The run needs you.".to_owned());
            let raised = NeedsYouRaisedData::run(&id, run.params.run_id.as_str(), reason, text);
            heard.raised.push(raised);
            inner.needs_you = Some(id);
        }
        if !auth.is_empty() {
            // A connector's sign-in lapsed (5.5). Raised before run.failed, as a question
            // is, and kept in the run's record. The user signs it in again
            // (`connectors.login`, or Claude Code itself), and once rlxd sees each
            // connector `connected` again (the login's end, or a later system/init) it is
            // cleared ([`Runner::signed_in`]); a resume or the space's erase clears it
            // too. A run that never reached run.started has no session to resume
            // (`no_session`): a new run is the way on.
            let id = format!("run:{}:{}", run.params.run_id, inner.attempt);
            let text = format!(
                "Sign in again to {}: its sign-in has lapsed.",
                auth.join(", ")
            );
            let raised = NeedsYouRaisedData::run(&id, run.params.run_id.as_str(), "auth", text);
            heard.raised.push(raised);
            inner.needs_you = Some(id);
            inner.auth = auth;
        }
        let mut heard = Some(heard);
        let published = match data {
            Ok(Value::Object(data)) => {
                self.publish_telling(run, inner, r#type, data, Durability::State, &mut heard)
            }
            other => Err(format!("it did not print as an object: {other:?}")),
        };
        if let Err(why) = published {
            // A run always gets its end: a small one, when its own can't be published. What
            // the unpublished end said is not kept.
            inner.session = None;
            inner.structured_output = None;
            warning!(
                "run {}: {type} was not published ({why}); it ends failed",
                run.params.run_id
            );
            inner.state = RunState::Failed;
            let failed = RunFailedData::new(
                FailReason::Error,
                format!("end_not_published: the run's {type} could not be published: {why}"),
                "",
            );
            if let Ok(Value::Object(data)) = serde_json::to_value(&failed)
                && let Err(why) = self.publish_telling(
                    run,
                    inner,
                    run_types::FAILED,
                    data,
                    Durability::State,
                    &mut heard,
                )
            {
                warning!(
                    "run {}: its end was not published either: {why}",
                    run.params.run_id
                );
            }
        }
        // Whatever was published, what the end settled or raised is heard.
        if let Some(heard) = heard.take() {
            self.tell(run, heard);
        }
        inner.events = None;
        let state = inner.state;
        self.bus.end_run(run.params.run_id.as_str());
        inner.seeded = false;
        run.state.send_replace(state);
        run.show(inner);
        run.ended_as(inner.attempt, state);
        if let Some(job_id) = &run.job_id {
            self.note(RunNote::Ended {
                job_id: job_id.clone(),
                run_id: run.params.run_id.clone(),
                state,
            });
        }
        info!("run {}: {state}", run.params.run_id);
        std::mem::take(&mut inner.placed)
    }

    /// Clears the `needs_you.raised` the run has out, if it has one, at once: for a run
    /// whose record is gone already (space.erase). A run that goes on writes its record
    /// first ([`Runner::write_state`], [`Runner::publish_telling`]).
    fn clear_needs_you(&self, inner: &mut RunInner) {
        inner.auth.clear();
        if let Some(id) = inner.needs_you.take() {
            self.publish_needs_you(run_types::NEEDS_YOU_CLEARED, &NeedsYouClearedData::new(id));
        }
    }

    /// Clears each failed run's `needs_you {reason: "auth"}` whose connectors are all
    /// among `connected` on account `slot` (5.5), when its own attempt ran on that account
    /// ([`RunInner::home`]): their sign-in is back there. A run on another home keeps its
    /// needs-you. Called with no run's lock held.
    fn signed_in(&self, slot: u32, connected: &[String]) {
        let waits = |inner: &RunInner| {
            !inner.auth.is_empty() && inner.auth.iter().all(|id| connected.contains(id))
        };
        for run in self.snapshot() {
            let (home, account) = {
                let inner = run.inner();
                if !waits(&inner) {
                    continue;
                }
                (inner.home.clone(), inner.account)
            };
            // Only a sign-in on the account its own attempt ran on (4.3), worked out with no
            // run's lock held: a pinned or routed run's own (#15), else its home's.
            let ran = match account.by {
                RouteBy::Default => self.connectors.slot_of_home(home.as_deref()),
                RouteBy::Pinned | RouteBy::Connectors | RouteBy::Preference => account.slot,
            };
            if ran != Some(slot) {
                continue;
            }
            let mut inner = run.inner();
            if !waits(&inner) || inner.home != home {
                continue;
            }
            info!(
                "run {}: its connectors are signed in again; its needs-you is cleared",
                run.params.run_id
            );
            // Durable before published: the record holds the needs-you no more before
            // anyone hears it is cleared, so a client that reads the run then, or the next
            // rlxd after a crash between the two, never finds it still out.
            inner.auth.clear();
            let needs_you = inner.needs_you.take();
            let record = run.record(&inner);
            if let Err(e) = blocking(|| run.dir.write_record(&record)) {
                warning!("run {}: its record was not written: {e}", run.params.run_id);
            }
            if let Some(id) = needs_you {
                self.publish_needs_you(run_types::NEEDS_YOU_CLEARED, &NeedsYouClearedData::new(id));
            }
        }
    }

    /// Publishes `data` on the `needs_you` topic.
    fn publish_needs_you(&self, r#type: &str, data: &impl Serialize) {
        let published = match serde_json::to_value(data) {
            Ok(Value::Object(data)) => self
                .bus
                .publish(topics::NEEDS_YOU, r#type, data)
                .map(|_| ())
                .map_err(|e| e.to_string()),
            other => Err(format!("it did not print as an object: {other:?}")),
        };
        if let Err(e) = published {
            warning!("{type} was not published: {e}");
        }
    }

    /// When `placed`, gives a place in `kind`'s pool back, to the next run waiting if
    /// there is one. Called with no run's lock held.
    fn release_if(self: &Arc<Self>, placed: bool, kind: RunKind) {
        if !placed {
            return;
        }
        let next = {
            let mut runs = self.runs();
            let pool = runs.pools.entry(kind).or_default();
            pool.active = pool.active.saturating_sub(1);
            if self.stopping.load(Ordering::SeqCst) {
                None
            } else {
                let next = pool.waiting.pop_front();
                if next.is_some() {
                    pool.active += 1;
                }
                next
            }
        };
        if let Some(next) = next {
            match self.launch_delay {
                Some(delay) => {
                    let runner = Arc::clone(self);
                    tokio::spawn(async move {
                        tokio::time::sleep(delay).await;
                        runner.launch(&next);
                    });
                }
                None => self.launch(&next),
            }
        }
    }

    /// One attempt of `run`, from finding Claude Code to its end.
    async fn attempt(self: &Arc<Self>, run: &Arc<Run>) -> End {
        let params = &run.params;
        let attempt = run.inner().attempt;
        let failed = |message: String| {
            End::Failed(RunFailedData::new(
                FailReason::Error,
                message,
                run.inner().text.clone(),
            ))
        };
        // The absolute path resolved when the app set its environment or rlxd started,
        // never a lookup now (4.3), read with the values it goes with. Refused at run.start
        // when there was none; this is for an environment changed since.
        let (values, resolved) = self.env.snapshot();
        run.inner().home.clone_from(&values.claude_config_dir);
        // The account this attempt runs on (#15): a pinned or routed run's own, which it
        // keeps; else the app's environment, as before routing.
        let on = match self.account_of(run, &values) {
            Ok(on) => on,
            Err(message) => return failed(message),
        };
        if let Some(account) = &on {
            // The home it really runs on, where its transcript is: its account's.
            run.inner().home = account_home(account).map(|dir| dir.display().to_string());
        }
        let ran = match &on {
            Some(account) => RanOn::Account(account.slot),
            None => RanOn::Home(values.claude_config_dir.as_deref()),
        };
        let program = match claude_from(resolved) {
            Ok(program) => program,
            Err(refused) => return failed(refused.message),
        };
        // Whether this attempt's Claude Code keeps its own memory (#68): read once, at the
        // attempt's start, so a change applies to the next one.
        let keep_memory = self.memory_kept(&params.space);
        let prepared = blocking(|| -> std::io::Result<(PathBuf, PathBuf)> {
            let space = spaces::ensure(&self.home, &params.space)?;
            let hook = self
                .hook
                .as_ref()
                .map_err(|why| std::io::Error::other(why.clone()))?;
            let settings = match &self.test_hook {
                Some((rlxd, via)) => argv::settings_via(params, attempt, rlxd, Some(via)),
                None => argv::settings(params, attempt, hook),
            };
            // And in its settings' env too (the tester's B1 on #718): applied after the
            // space's project settings and the legacy .claude.json env.
            let settings = if keep_memory {
                settings
            } else {
                argv::with_memory_off(settings)
            };
            let settings = run.dir.write_settings(attempt, &settings)?;
            Ok((space, settings))
        });
        let (space, settings) = match prepared {
            Ok(prepared) => prepared,
            Err(e) => return failed(format!("the run could not be set up: {e}")),
        };
        let ending = run.inner().ending;
        if let Some(reason) = ending {
            return ended_early(run, reason);
        }
        let gate = self.gate_of(params);
        let deadline = params
            .timeout_s
            .map(|s| Instant::now() + Duration::from_secs(s));
        // What a missed try may add to the session, to take back: a resumed attempt's
        // session as it was before its first try.
        let kept = gate
            .as_ref()
            .map(|_| self.session_kept(run, &space, attempt, on.as_ref()));
        let mut tries = 0;
        loop {
            tries += 1;
            let mut confirmed = false;
            let end = match self
                .try_once(
                    run,
                    attempt,
                    &program,
                    (&values, on.as_ref()),
                    &space,
                    &settings,
                    keep_memory,
                    gate.as_ref(),
                    deadline,
                    &mut confirmed,
                )
                .await
            {
                Tried::End(end) => {
                    // A gated try that ended before its connectors were confirmed (a
                    // cancel, the timeout, rlxd stopping, a broken read, Claude Code's
                    // exit) is taken back as a miss is: on route 2 it may have written
                    // the undelivered message to the session.
                    if !confirmed && let Some(kept) = &kept {
                        blocking(|| self.forget_try(run, kept));
                    }
                    end
                }
                Tried::Missed {
                    connectors,
                    stop,
                    init,
                } => {
                    info!(
                        "run {}: try {tries} of {}: {}",
                        params.run_id,
                        connector_gate::TRIES,
                        connector_gate::failure_message(&connectors, tries)
                    );
                    if let Some(kept) = &kept {
                        blocking(|| self.forget_try(run, kept));
                    }
                    if !stop && tries < connector_gate::TRIES {
                        if let Some(reason) = self
                            .back_off(run, connector_gate::backoff(tries), deadline)
                            .await
                        {
                            return ended_early(run, reason);
                        }
                        continue;
                    }
                    if let Some(init) = init.filter(|_| reads_connectors(params)) {
                        // Filed by the account or home this attempt ran on, never the runs'
                        // home now.
                        blocking(|| self.connectors.observe_ran(init.observed(), ran));
                    }
                    End::Failed(
                        RunFailedData::new(
                            FailReason::Connectors,
                            connector_gate::failure_message(&connectors, tries),
                            "",
                        )
                        .with_connectors(connectors),
                    )
                }
            };
            let ending = run.inner().ending;
            return match ending {
                // rlxd ended the run as its result came: rlxd's reason stands.
                Some(reason) if !matches!(&end, End::Failed(f) if f.reason == reason) => {
                    ended_early(run, reason)
                }
                _ => end,
            };
        }
    }

    /// The gate of a run with `needs_connectors`, on this rlxd's route; `None` for a run
    /// without.
    fn gate_of(&self, params: &RunStartParams) -> Option<Gate> {
        let named = gated(params);
        if named.is_empty() {
            return None;
        }
        let times = self.connectors.gate_times();
        Some(Gate {
            named,
            route_1: self.connectors.route_1(),
            wait: times.wait,
            settle: times.settle,
        })
    }

    /// The account a run's attempt runs on (#15), its environment snapshot `values` in
    /// hand: a pinned or routed run's own, as rlx knows it now (`None` for a `default`
    /// run, whose slot is worked out again from its home, as its init is filed); or why it
    /// can't run there, for an account rlx no longer knows or whose homes it doesn't. A
    /// route is never picked again. Worked out with no lock of the run's held across it.
    fn account_of(&self, run: &Run, values: &EnvValues) -> Result<Option<Account>, String> {
        let account = run.inner().account;
        let slot = match account.by {
            RouteBy::Default => {
                let slot = self
                    .connectors
                    .slot_of_home(values.claude_config_dir.as_deref());
                run.inner().account = RunAccount::new(slot, RouteBy::Default);
                return Ok(None);
            }
            RouteBy::Pinned | RouteBy::Connectors | RouteBy::Preference => account.slot,
        };
        let Some(slot) = slot else {
            return Err("the run's account was never recorded: it runs nowhere".to_owned());
        };
        match self.connectors.account(slot) {
            Some(known) if known.homes_known() => Ok(Some(known)),
            Some(_) => Err(format!(
                "rlxd doesn't know both homes of account {slot}, which the run is on: it runs \
                 there or nowhere"
            )),
            None => Err(format!(
                "rlx no longer knows account {slot}, which the run is on: it runs there or \
                 nowhere"
            )),
        }
    }

    /// The session files a gated attempt's tries write to, each with its length before
    /// the first try when the attempt resumes one ([`Kept`]). None for a run whose
    /// session isn't kept. A run on a managed account (`on`, #15) keeps its sessions in
    /// that account's `CLAUDE_CONFIG_DIR`.
    /// Whether a run in `space` keeps Claude Code's memory: only when `policy.claude_memory`
    /// names the space (#68). A setting that can't be read keeps it off.
    fn memory_kept(&self, space: &str) -> bool {
        self.settings
            .get(rlxd_proto::setting_keys::CLAUDE_MEMORY)
            .is_ok_and(|setting| rlxd_proto::claude_memory_kept(setting.value.as_ref(), space))
    }

    fn session_kept(
        &self,
        run: &Run,
        space: &std::path::Path,
        attempt: u64,
        on: Option<&Account>,
    ) -> Kept {
        if !run.params.persists() {
            return Kept::default();
        }
        let file = format!("{}.jsonl", run.params.run_id);
        let mut dirs = config_dirs();
        if let Some(dir) = on.and_then(|account| account.config_dir.clone())
            && !dirs.contains(&dir)
        {
            dirs.push(dir);
        }
        let files = dirs
            .into_iter()
            .map(|dir| {
                let path = dir.join("projects").join(project_folder(space)).join(&file);
                let length = std::fs::symlink_metadata(&path)
                    .ok()
                    .filter(|m| m.file_type().is_file())
                    .map(|m| m.len());
                (path, length)
            })
            .collect();
        Kept {
            resumed: attempt > 1,
            files,
        }
    }

    /// After a gated try that was ended unconfirmed (a miss, or any other end before its
    /// connectors were confirmed): what it wrote to its session is taken back, so the
    /// next try (or a later resume) has nothing the run didn't deliver. A first attempt's
    /// session started with the try, so its file goes. A resumed attempt's file is the
    /// run's whole session: it is never removed, only cut back to its length before the
    /// attempt's first try, and left as it is (with a warning) when it is shorter than
    /// that or is no file.
    fn forget_try(&self, run: &Run, kept: &Kept) {
        for (path, before) in &kept.files {
            let now = std::fs::symlink_metadata(path)
                .ok()
                .filter(|m| m.file_type().is_file())
                .map(|m| m.len());
            let forgotten = match (kept.resumed, before, now) {
                (_, _, None) => Ok(()),
                (false, _, Some(_)) => std::fs::remove_file(path),
                (true, Some(before), Some(now)) if now > *before => std::fs::OpenOptions::new()
                    .write(true)
                    .open(path)
                    .and_then(|file| file.set_len(*before)),
                (true, Some(before), Some(now)) if now < *before => Err(std::io::Error::other(
                    "it is shorter than before the attempt, so it is left as it is",
                )),
                (true, Some(_), Some(_)) => Ok(()),
                (true, None, Some(_)) => Err(std::io::Error::other(
                    "it was not there before the attempt, so it is left as it is",
                )),
            };
            if let Err(e) = forgotten {
                warning!(
                    "run {}: the last try's session was not taken back from {}: {e}",
                    run.params.run_id,
                    path.display()
                );
            }
        }
    }

    /// Waits `wait` between a gated run's tries: the reason when a cancel, rlxd stopping
    /// or the timeout ends the run meanwhile.
    async fn back_off(
        &self,
        run: &Run,
        wait: Duration,
        deadline: Option<Instant>,
    ) -> Option<FailReason> {
        let until = Instant::now() + wait;
        loop {
            if let Some(reason) = run.inner().ending {
                return Some(reason);
            }
            let now = Instant::now();
            if deadline.is_some_and(|at| now >= at) {
                return Some(*run.inner().ending.get_or_insert(FailReason::Timeout));
            }
            if now >= until {
                return None;
            }
            let step = (until - now).min(Duration::from_millis(50));
            tokio::time::sleep(step).await;
        }
    }

    /// One Claude Code of an attempt: started, streamed, and ended. `confirmed` says,
    /// after, whether its connectors were confirmed (always, ungated).
    #[allow(clippy::too_many_arguments, reason = "one try's facts, each its own")]
    async fn try_once(
        &self,
        run: &Arc<Run>,
        attempt: u64,
        program: &std::path::Path,
        (values, on): (&EnvValues, Option<&Account>),
        space: &std::path::Path,
        settings: &std::path::Path,
        keep_memory: bool,
        gate: Option<&Gate>,
        deadline: Option<Instant>,
        confirmed: &mut bool,
    ) -> Tried {
        let params = &run.params;
        let failed = |message: String| {
            Tried::End(End::Failed(RunFailedData::new(
                FailReason::Error,
                message,
                run.inner().text.clone(),
            )))
        };
        let ending = run.inner().ending;
        if let Some(reason) = ending {
            return Tried::End(ended_early(run, reason));
        }
        // A pinned or routed run's on its account's homes, as #618's reads are (#15); else
        // the app's values as they are.
        let (mut env, mut unset) = match on {
            Some(account) => account_env(values, account),
            None => (run_env(values), Vec::new()),
        };
        // Claude Code's secrets the app set (#52): none had, no start.
        match self.secrets.for_child().await {
            Ok(secrets) => env.extend(secrets),
            Err(unavailable) => {
                return Tried::End(End::Failed(RunFailedData::new(
                    FailReason::SecretUnavailable,
                    unavailable.message,
                    run.inner().text.clone(),
                )));
            }
        }
        // Claude Code's auto-memory off, unless the space keeps it (#68): set last, over
        // anything the app's values hold.
        if !keep_memory {
            memory_off(&mut env);
        }
        // Every process of the run inherits it: the start sweep's way to know them.
        env.push((process::RUN_ID_ENV.into(), params.run_id.as_str().into()));
        // The attempt's hook key: its hooks inherit it, and the gate wants it back (5.1).
        let Some(key) = gate::new_key() else {
            return failed("the attempt's hook key could not be made: no randomness".to_owned());
        };
        env.push((gate::HOOK_KEY_ENV.into(), key.as_str().into()));
        {
            let mut inner = run.inner();
            inner.hook_key = Some(key);
            inner.listed = gate::Listed::default();
            inner.stopped = None;
        }
        // An agent's marks (#97), last: rlx's board rule binds what runs below it, rlx's MCP
        // server too, to its space and to the run's own launch.
        let Some(launch_id) = run.launch_id() else {
            return failed("the run's launch id could not be made: no randomness".to_owned());
        };
        crate::marks::mark(&mut env, &mut unset, &launch_id, space);
        run.try_started();
        // The binary this start runs (task #58): hashed off the runtime, once per file.
        let hashed = {
            let hashes = Arc::clone(&self.binaries);
            let target = program.to_owned();
            tokio::task::spawn_blocking(move || hashes.of(&target))
                .await
                .ok()
                .flatten()
        };
        // Claude Code's memory of the space before it starts (#68, the hub's per-run
        // observation): in this start's own config directory, read off the runtime.
        // And the space's project folder, and the space's other runs rlxd saw end.
        let home = run.inner().home.clone();
        let place = memory_place(home.as_deref(), space);
        let quiet: Vec<String> = self
            .runs()
            .by_id
            .values()
            .filter(|other| {
                other.params.space == params.space
                    && other.params.run_id != params.run_id
                    && !other.state.borrow().is_live()
            })
            .map(|other| other.params.run_id.to_string())
            .collect();
        let since = std::time::SystemTime::now();
        let seen_before = match place.clone() {
            Some(place) => {
                let own = params.run_id.to_string();
                tokio::task::spawn_blocking(move || {
                    (
                        observe::memory(&place, &mirror::Sources::machine()),
                        observe::list(&place, &own),
                    )
                })
                .await
                .ok()
            }
            None => None,
        };
        let (memory_before, listed_before) = seen_before.unzip();
        if let Some((held, delay)) = &self.hold_spawn
            && held == &params.space
        {
            // A test swaps the binary now, once it sees the mark.
            let _ = std::fs::write(self.home.rlxd_dir().join("test-spawn-held"), b"");
            tokio::time::sleep(*delay).await;
        }
        let launch = Launch {
            program: program.to_owned(),
            args: argv::args(params, attempt, settings),
            cwd: space.to_owned(),
            env,
            unset,
        };
        let (mut child, tree) = match self.spawner.spawn(launch).await {
            Ok(spawned) => spawned,
            Err(e) => {
                return failed(format!(
                    "Claude Code ({}) could not start: {e}",
                    program.display()
                ));
            }
        };
        let tree = Arc::new(tree);
        // This start's entry in the record, for what is seen once it ended.
        let mut observed = None;
        {
            let mut inner = run.inner();
            inner.process = Some(store::Process {
                pid: tree.pid,
                started: tree.started.clone(),
            });
            inner.tree = Some(Arc::clone(&tree));
            // Claude Code runs now, its version unknown until its init: durable before a
            // line of it is read, so a process that dies first still counts (task #58).
            if let Some(starts) = inner.unversioned_starts.as_mut() {
                *starts += 1;
            }
            // The file it ran, unless it changed since it was hashed.
            let sha256 = hashed
                .filter(|(was, _)| blocking(|| binary::identity(program)).as_ref() == Some(was))
                .map(|(_, sha256)| sha256);
            if let Some(binaries) = inner.claude_binaries.as_mut() {
                binaries.push(store::BinaryStart {
                    sha256,
                    version: None,
                    memory: Some(if keep_memory {
                        erase_layouts::MEMORY_ON.to_owned()
                    } else {
                        erase_layouts::MEMORY_OFF.to_owned()
                    }),
                    memory_before,
                    memory_after: None,
                    other_session: None,
                });
                observed = Some(binaries.len() - 1);
            }
            let record = run.record(&inner);
            if let Err(e) = blocking(|| run.dir.write_record(&record)) {
                warning!("run {}: its record was not written: {e}", params.run_id);
            }
            if inner.ending.is_some() {
                tree.kill();
            }
        }
        // Every way it ends comes out here, its process reaped (#68).
        let tried = 'ran: {
            let (Some(stdin), Some(stdout), Some(stderr)) =
                (child.stdin.take(), child.stdout.take(), child.stderr.take())
            else {
                tree.kill();
                tree.reap(&mut child, None).await;
                break 'ran failed("Claude Code's stdio was not piped".to_owned());
            };
            let stderr = tokio::spawn(tail(stderr));
            let streamed = self
                .stream(
                    run,
                    attempt,
                    stdin,
                    BufReader::new(stdout),
                    &tree,
                    gate,
                    deadline,
                    confirmed,
                    match on {
                        Some(account) => RanOn::Account(account.slot),
                        None => RanOn::Home(values.claude_config_dir.as_deref()),
                    },
                )
                .await;
            // Its init comes no more: a gate still waiting for it judges now (#70).
            run.try_ended();
            let end = match streamed {
                Streamed::Result(outcome, mut stdin) => {
                    // Claude Code reads stdin for another turn: closing it ends it. Whatever
                    // is left of the tree goes with it (the guard), or is killed after the
                    // grace.
                    let _ = stdin.shutdown().await;
                    drop(stdin);
                    if tree.reap(&mut child, Some(EXIT_GRACE)).await.is_none() {
                        tree.kill();
                        tree.reap(&mut child, None).await;
                    }
                    outcome_of(run, outcome)
                }
                Streamed::Missed {
                    connectors,
                    stop,
                    init,
                } => {
                    tree.kill();
                    tree.reap(&mut child, None).await;
                    let mut inner = run.inner();
                    inner.tree = None;
                    inner.process = None;
                    drop(inner);
                    break 'ran Tried::Missed {
                        connectors,
                        stop,
                        init,
                    };
                }
                Streamed::Ended(reason) => {
                    tree.kill();
                    tree.reap(&mut child, None).await;
                    ended_early(run, reason)
                }
                Streamed::Broken(message) => {
                    tree.kill();
                    tree.reap(&mut child, None).await;
                    break 'ran failed(message);
                }
                Streamed::Eof => {
                    let mut status = tree.reap(&mut child, Some(EXIT_GRACE)).await;
                    if status.is_none() {
                        tree.kill();
                        status = tree.reap(&mut child, None).await;
                    }
                    let (ending, stopped) = {
                        let mut inner = run.inner();
                        (inner.ending, inner.stopped.take())
                    };
                    if let Some(reason) = ending {
                        break 'ran Tried::End(ended_early(run, reason));
                    }
                    // The app stopped the run as it denied a call, and rlxd's kill came
                    // before Claude Code's result: the user is wanted all the same (5.1).
                    if let Some(call_id) = stopped {
                        break 'ran Tried::End(stopped_by_the_app(run, call_id));
                    }
                    let said = stderr.await.unwrap_or_default();
                    let how = how_it_ended(status, &tree);
                    let mut message = format!("Claude Code {how} before its result");
                    if !said.trim().is_empty() {
                        message.push_str(": ");
                        message.push_str(said.trim());
                    }
                    break 'ran failed(message);
                }
            };
            let (ending, stopped) = {
                let mut inner = run.inner();
                (inner.ending, inner.stopped.take())
            };
            Tried::End(match ending {
                // rlxd ended the run as its result came: rlxd's reason stands.
                Some(reason) if !matches!(&end, End::Failed(f) if f.reason == reason) => {
                    ended_early(run, reason)
                }
                // The app ended the run as it denied a call: the user is wanted (5.1).
                None if stopped.is_some() => stopped_by_the_app(run, stopped.unwrap_or_default()),
                _ => end,
            })
        };
        let before = Before {
            place,
            since,
            listed: listed_before,
            quiet,
        };
        Self::observe_after(run, before, observed).await;
        tried
    }

    /// Claude Code's memory of the space once a start ended, and whether another Claude
    /// Code may have written in the space's project folder while it ran (#68, the hub's
    /// per-run observation; [`observe`]): read off the runtime, kept in the start's entry
    /// of the record (`at`), and written. Nothing when the start had no place to read.
    async fn observe_after(run: &Arc<Run>, before: Before, at: Option<usize>) {
        let (Some(place), Some(at)) = (before.place, at) else {
            return;
        };
        let own = run.params.run_id.to_string();
        let since = before
            .since
            .checked_sub(observe::SLACK)
            .unwrap_or(std::time::SystemTime::UNIX_EPOCH);
        let read = tokio::task::spawn_blocking(move || {
            let after = observe::list(&place, &own);
            let other = match &before.listed {
                Some(listed) => observe::other_session(listed, &after, since, &before.quiet),
                None => Some("the space's project folder was not listed before".to_owned()),
            };
            (observe::memory(&place, &mirror::Sources::machine()), other)
        })
        .await;
        let Ok((after, other)) = read else {
            return;
        };
        if let Some(why) = &other {
            info!(
                "run {}: another Claude Code may have written in its space's project folder: \
                 {why}",
                run.params.run_id
            );
        }
        let mut inner = run.inner();
        if let Some(start) = inner
            .claude_binaries
            .as_mut()
            .and_then(|starts| starts.get_mut(at))
        {
            start.memory_after = Some(after);
            start.other_session = Some(other.is_some());
        }
        let record = run.record(&inner);
        if let Err(e) = blocking(|| run.dir.write_record(&record)) {
            warning!("run {}: its record was not written: {e}", run.params.run_id);
        }
    }

    /// Sends the prompt, then reads the stream until its `result`, its end, or the
    /// timeout. A cancel kills the tree, which ends the stream.
    ///
    /// A gated try ([`connector_gate`]) settles first on route 2, or holds the prompt on route 1
    /// until a `system/init` shows each named connector connected. Until its connectors
    /// are confirmed, nothing it reads is published, and a miss ends the read
    /// ([`Streamed::Missed`]). `delivered` is set once they are (at once, ungated).
    #[allow(clippy::too_many_arguments, reason = "one try's facts, each its own")]
    async fn stream<R: AsyncBufRead + Unpin>(
        &self,
        run: &Run,
        attempt: u64,
        mut stdin: ChildStdin,
        mut stdout: R,
        tree: &Tree,
        gate: Option<&Gate>,
        deadline: Option<Instant>,
        delivered: &mut bool,
        ran: RanOn<'_>,
    ) -> Streamed {
        let params = &run.params;
        let try_started = Instant::now();
        // A resumed attempt starts with the app's reply, or is told to go on. A try after
        // a gated miss sends what the missed one would have.
        let text = {
            let inner = run.inner();
            match &inner.reply {
                Some(reply) => reply.clone(),
                None if attempt > 1 => CONTINUE.to_owned(),
                None => params.prompt.clone(),
            }
        };
        let prompt = json!({"type": "user", "message": {"role": "user",
            "content": [{"type": "text", "text": text}]},
            "parent_tool_use_id": null, "session_id": params.run_id.as_str()});
        let mut first = prompt.to_string();
        first.push('\n');
        let timeout = move || async move {
            match deadline {
                Some(at) => tokio::time::sleep_until(at.into()).await,
                None => std::future::pending().await,
            }
        };
        let mut line = Vec::new();
        if let Some(gate) = gate.filter(|gate| !gate.route_1) {
            // Route 2: stdin open, nothing sent, for the settle. Claude Code writes
            // nothing before the first message; what it might is not read as the run's.
            let settled = tokio::time::Instant::from(
                try_started + gate.settle + connector_gate::START_ALLOWANCE,
            );
            loop {
                let read = tokio::select! {
                    read = stream::next_line(&mut stdout, &mut line, stream::MAX_LINE) => read,
                    () = tokio::time::sleep_until(settled) => break,
                    () = timeout() => {
                        let reason = *run.inner().ending.get_or_insert(FailReason::Timeout);
                        tree.kill();
                        return Streamed::Ended(reason);
                    }
                };
                let ending = run.inner().ending;
                if let Some(reason) = ending {
                    return Streamed::Ended(reason);
                }
                match read {
                    Ok(Some(())) => {}
                    Ok(None) => return Streamed::Eof,
                    Err(e) => return Streamed::Broken(read_error(&e)),
                }
            }
        }
        let mut sent = false;
        if !gate.is_some_and(|gate| gate.route_1) {
            if let Err(e) = send(&mut stdin, &first).await {
                return Streamed::Broken(format!(
                    "the prompt could not be sent to Claude Code: {e}"
                ));
            }
            sent = true;
        }
        let mut confirmed = gate.is_none();
        *delivered = confirmed;
        if confirmed {
            run.inner().reply = None;
        }
        // Route 1: the last states a try saw before its wait ran out.
        let mut last: Option<(Vec<rlxd_proto::ConnectorStatus>, stream::Init)> = None;
        let mut tools: HashMap<String, String> = HashMap::new();
        let mut started = false;
        // Whether this process's init has named its version to the record yet.
        let mut noted = false;
        loop {
            let waited = async {
                match gate.filter(|gate| gate.route_1 && !confirmed) {
                    Some(gate) => tokio::time::sleep_until((try_started + gate.wait).into()).await,
                    None => std::future::pending().await,
                }
            };
            let read = tokio::select! {
                read = stream::next_line(&mut stdout, &mut line, stream::MAX_LINE) => read,
                () = timeout() => {
                    let reason = *run.inner().ending.get_or_insert(FailReason::Timeout);
                    tree.kill();
                    return Streamed::Ended(reason);
                }
                () = waited => {
                    let (connectors, init) = match last.take() {
                        Some((connectors, init)) => (connectors, Some(init)),
                        None => (gate.map(Gate::none_seen).unwrap_or_default(), None),
                    };
                    return Streamed::Missed { connectors, stop: false, init };
                }
            };
            let ending = run.inner().ending;
            if let Some(reason) = ending {
                return Streamed::Ended(reason);
            }
            match read {
                Ok(Some(())) => {}
                Ok(None) => return Streamed::Eof,
                Err(e) => return Streamed::Broken(read_error(&e)),
            }
            for parsed in stream::parse(&line) {
                if let Line::Init(init) = &parsed
                    && !noted
                {
                    noted = true;
                    note_version(run, &init.claude_version);
                }
                let parsed = match (parsed, confirmed, gate) {
                    (parsed, true, _) | (parsed, _, None) => parsed,
                    (Line::Init(init), false, Some(gate)) => {
                        match gate.verdict(&init.mcp_servers) {
                            Verdict::Connected => {
                                confirmed = true;
                                *delivered = true;
                                // Delivered from here on: a later attempt is a resume's.
                                run.inner().reply = None;
                                if !sent {
                                    if let Err(e) = send(&mut stdin, &first).await {
                                        return Streamed::Broken(format!(
                                            "the prompt could not be sent to Claude Code: {e}"
                                        ));
                                    }
                                    sent = true;
                                }
                                Line::Init(init)
                            }
                            Verdict::Stopped(connectors) => {
                                return Streamed::Missed {
                                    connectors,
                                    stop: true,
                                    init: Some(init),
                                };
                            }
                            Verdict::Missed(connectors) if gate.route_1 => {
                                last = Some((connectors, init));
                                continue;
                            }
                            Verdict::Missed(connectors) => {
                                return Streamed::Missed {
                                    connectors,
                                    stop: false,
                                    init: Some(init),
                                };
                            }
                        }
                    }
                    (Line::Result(_), false, Some(_)) => {
                        return Streamed::Broken(
                            "Claude Code ended its turn before its system/init named the \
                             run's connectors"
                                .to_owned(),
                        );
                    }
                    // Nothing of a try is the run's before its connectors are confirmed.
                    (_, false, Some(_)) => continue,
                };
                // A test build's slow read of the init (#70): the window a hook's call may
                // come in before rlxd has its listing.
                if matches!(parsed, Line::Init(_))
                    && !started
                    && let Some((space, delay)) = &self.slow_init
                    && space == &params.space
                {
                    tokio::time::sleep(*delay).await;
                }
                // The init to take as the truth of the connectors, once the run has it.
                let mut seen = None;
                let mut inner = run.inner();
                match parsed {
                    Line::Init(init) if !started => {
                        started = true;
                        // A no_tools run loads none, and says nothing of them.
                        if reads_connectors(params) {
                            seen = Some(init.clone());
                        }
                        inner.listed = gate::Listed {
                            tools: init.tools.iter().cloned().collect(),
                            servers: init
                                .mcp_servers
                                .iter()
                                .map(|server| gate::Server {
                                    name: server.name.clone(),
                                    source: init.sources.get(&server.name).cloned(),
                                })
                                .collect(),
                            hints: init.hints.clone(),
                            listing: false,
                        };
                        // A gate waiting for it judges by it now (#70).
                        run.init_taken();
                        // Its version is the record's already ([`note_version`]).
                        let data = RunStartedData::new(init.cwd, init.model, init.claude_version)
                            .with_tools(init.tools, init.mcp_servers)
                            .resumed(attempt > 1)
                            .on_account(inner.account);
                        self.emit(run, &mut inner, run_types::STARTED, &data);
                    }
                    Line::Text(text) => {
                        keep_text(&mut inner.text, &text);
                        for piece in stream::pieces(&text) {
                            let data = RunTextData::new(piece, false);
                            self.emit(run, &mut inner, run_types::TEXT, &data);
                        }
                    }
                    Line::Partial(text) if params.partial => {
                        for piece in stream::pieces(&text) {
                            let data = RunTextData::new(piece, true);
                            self.emit(run, &mut inner, run_types::TEXT, &data);
                        }
                    }
                    Line::ToolUse { id, name } => {
                        if tools.len() < 4096 {
                            tools.insert(id, name);
                        }
                    }
                    Line::ToolResult {
                        call_id,
                        is_error,
                        content,
                    } => {
                        // The ledger's outcome for an allowed call (5.1), before its event.
                        let ran = self.tool_ran(run, &mut inner, &call_id, is_error);
                        let (content, truncated) = stream::bounded(content);
                        // A watch job's pinned call: its raw result goes to the scheduler,
                        // as job.watch_result (7.6). A run job's never does, whatever
                        // its template's kind.
                        if let (Some(ran), Some(job_id), Some(pinned)) =
                            (ran, &run.job_id, &run.params.pinned_call)
                            && run.watch_job
                            && run.params.kind == RunKind::Watch
                            && ran.tool == pinned.tool
                            && ran.input_sha256 == pinned.input_sha256
                        {
                            self.note(RunNote::WatchResult {
                                job_id: job_id.clone(),
                                run_id: run.params.run_id.clone(),
                                tool: ran.tool,
                                input_sha256: ran.input_sha256,
                                content: content.clone(),
                                is_error,
                                truncated,
                            });
                        }
                        let tool = tools.get(&call_id).cloned().unwrap_or_default();
                        let data = RunToolResultData::new(call_id, tool, is_error, content)
                            .truncated(truncated);
                        self.emit(run, &mut inner, run_types::TOOL_RESULT, &data);
                    }
                    Line::RateLimit { resets_at, status } => {
                        let resets_at =
                            resets_at.map(|s| clock::format(UNIX_EPOCH + Duration::from_secs(s)));
                        let data = RunRateLimitedData::new(resets_at.clone(), status.clone());
                        self.emit(run, &mut inner, run_types::RATE_LIMITED, &data);
                        if let Some(job_id) = &run.job_id {
                            self.note(RunNote::RateLimited {
                                job_id: job_id.clone(),
                                run_id: run.params.run_id.clone(),
                                resets_at,
                                status,
                            });
                        }
                    }
                    Line::Result(outcome) => return Streamed::Result(outcome, stdin),
                    Line::Init(_) | Line::Partial(_) | Line::Other => {}
                }
                drop(inner);
                // Into the connectors' cache, its file written with no run's lock held, and
                // only after the gate has what the init listed: a hook that asks about the
                // turn's first call never waits on the cache (5.1).
                if let Some(init) = seen {
                    // Filed by the account or home this attempt ran on (4.3, #15), never the
                    // runs' home now, which an env.set may have changed since it started.
                    blocking(|| self.connectors.observe_ran(init.observed(), ran));
                }
            }
        }
    }

    /// Publishes a run event: the funnel every run event but an end goes through.
    /// `run.started` changes the run's state, so it is made durable first ([`Runner::
    /// publish`]); any other event is logged once it is published.
    fn emit(&self, run: &Run, inner: &mut RunInner, r#type: &str, data: &impl Serialize) {
        match serde_json::to_value(data) {
            Ok(Value::Object(data)) => {
                let durability = if r#type == run_types::STARTED {
                    if run.params.persists() {
                        inner.session_started = true;
                    }
                    Durability::State
                } else {
                    Durability::Logged
                };
                // A failure is logged where it happens; the run goes on.
                let _ = self.publish(run, inner, r#type, data, durability);
            }
            other => warning!(
                "run {}: {type} did not print as an object: {other:?}",
                run.params.run_id
            ),
        }
    }

    /// Publishes `data` as `run`'s next event, numbered by the run itself, under the
    /// run's own lock (`inner`) and no other: the bus's lock is held only to append it in
    /// memory, and the runner's not at all, so a slow disk under one run holds up no
    /// other run and no other topic.
    ///
    /// - A [`Durability::State`] event (`run.started`, `run.needs_you`, each end) is made
    ///   durable before anyone sees it: the log so far is fsynced, then the run's record
    ///   is rewritten with the new state and the event itself (`last_event`), then it is
    ///   published, then its line is appended to the log. A crash between the record and
    ///   the line leaves the event in the record, from which the next rlxd puts it back.
    /// - Any other event is published, then appended, and fsynced with the run's next
    ///   state event or every [`UNSYNCED_MAX`] appends, whichever comes first.
    fn publish(
        &self,
        run: &Run,
        inner: &mut RunInner,
        r#type: &str,
        data: Data,
        durability: Durability,
    ) -> Result<(), String> {
        self.publish_telling(run, inner, r#type, data, durability, &mut None)
    }

    /// [`Runner::publish`], telling `heard` ([`Runner::tell`]) once the event is durable
    /// and before it is published: an end's needs-you, settled or raised.
    fn publish_telling(
        &self,
        run: &Run,
        inner: &mut RunInner,
        r#type: &str,
        data: Data,
        durability: Durability,
        heard: &mut Option<Heard>,
    ) -> Result<(), String> {
        let id = run.params.run_id.as_str();
        if !inner.seeded {
            self.bus.seed_run(id, inner.last_run_seq);
            inner.seeded = true;
        }
        let run_seq = inner.last_run_seq + 1;
        if durability == Durability::State {
            blocking(|| self.persist_state(run, inner, run_seq, r#type, &data));
            // Durable: the run's new state is what everything that reads it sees from now
            // on, before anyone hears of the event. A client acting on run.done never
            // finds the run live (space.erase, status, run.list).
            run.state.send_replace(inner.state);
            let mut view = View::of(inner);
            view.last_run_seq = run_seq;
            run.set_view(view);
            if !inner.state.is_live() {
                run.ended_as(inner.attempt, inner.state);
            }
        }
        if let Some(heard) = heard.take() {
            self.tell(run, heard);
        }
        let scope = bus::Run {
            id,
            kind: run.params.kind.as_str(),
            attempt: inner.attempt,
            job_id: run.job_id.as_deref(),
        };
        let (_, line) = self
            .bus
            .publish_run_as(scope, run_seq, r#type, data)
            .map_err(|e| {
                warning!("run {id}: {type} was not published: {e}");
                e.to_string()
            })?;
        inner.last_run_seq = run_seq;
        inner.last_line = Some(bus::Line::clone(&line));
        run.show(inner);
        let logged = blocking(|| {
            if durability == Durability::State {
                wait_if(self.slow_append.as_ref(), &run.params.space);
            }
            log_line(run, inner, run_seq, r#type, &line)
        });
        if let Some(end) = logged {
            inner.logged = run_seq;
            run.logged_len.store(end, Ordering::SeqCst);
            run.logged.send_replace(run_seq);
        }
        Ok(())
    }

    /// Makes `type`, the run's event `run_seq`, durable before it is published: fsyncs the
    /// log so far, then rewrites the record with the run's new state and the event.
    fn persist_state(
        &self,
        run: &Run,
        inner: &mut RunInner,
        run_seq: u64,
        r#type: &str,
        data: &Data,
    ) {
        let id = run.params.run_id.as_str();
        wait_if(self.slow_persist.as_ref(), &run.params.space);
        if let Some(events) = inner.events.as_mut()
            && let Err(e) = events.sync_data()
        {
            warning!("run {id}: its log could not be fsynced: {e}");
        }
        inner.unsynced = 0;
        inner.last_state_event = Some(json!({"run_seq": run_seq, "type": r#type, "data": data}));
        let mut record = run.record(inner);
        record.last_run_seq = run_seq;
        if let Err(e) = run.dir.write_record(&record) {
            warning!("run {id}: its record was not written: {e}");
        }
    }
}

/// The run folders in `runs_dir` whose ids `loaded` does not know: records this rlxd did
/// not load. A folder that can't be listed counts as one of them.
fn unread_records(runs_dir: &std::path::Path, loaded: impl Fn(&str) -> bool) -> Vec<String> {
    let entries = match std::fs::read_dir(runs_dir) {
        Ok(entries) => entries,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Vec::new(),
        Err(e) => return vec![format!("{} ({e})", runs_dir.display())],
    };
    let mut unread = Vec::new();
    for entry in entries {
        match entry {
            Ok(entry) if entry.path().is_dir() => {
                let id = entry.file_name().to_string_lossy().into_owned();
                if !loaded(&id) {
                    unread.push(id);
                }
            }
            Ok(_) => {}
            Err(e) => unread.push(format!("{} ({e})", runs_dir.display())),
        }
    }
    unread.sort();
    unread
}

/// Takes the version a started Claude Code's first `system/init` named into the run's
/// record, durably at once, whether the try goes on or is missed and taken back: the
/// version its session files were written with (task #50), and its start settled (task
/// #58). An init that names no version leaves the start unsettled.
fn note_version(run: &Run, version: &str) {
    let mut inner = run.inner();
    if version.is_empty() {
        return;
    }
    if !inner.claude_versions.iter().any(|v| v == version) {
        inner.claude_versions.push(version.to_owned());
    }
    if let Some(starts) = inner.unversioned_starts.as_mut() {
        *starts = starts.saturating_sub(1);
    }
    // This process's start is the last one recorded.
    if let Some(start) = inner
        .claude_binaries
        .as_mut()
        .and_then(|binaries| binaries.last_mut())
        .filter(|start| start.version.is_none())
    {
        start.version = Some(version.to_owned());
    }
    // Written under the run's lock, as every write of its record is, so none lands out of
    // order.
    let record = run.record(&inner);
    if let Err(e) = blocking(|| run.dir.write_record(&record)) {
        warning!("run {}: its record was not written: {e}", run.params.run_id);
    }
}

/// Appends the published event `run_seq`'s line to the run's log, fsyncing it after
/// [`UNSYNCED_MAX`] unsynced appends: where the log ends then, or `None` when it wasn't
/// appended.
fn log_line(
    run: &Run,
    inner: &mut RunInner,
    run_seq: u64,
    r#type: &str,
    line: &[u8],
) -> Option<u64> {
    let id = run.params.run_id.as_str();
    if inner.events.is_none() {
        match run.dir.open_events() {
            Ok(events) => inner.events = Some(events),
            Err(e) => warning!("run {id}: its log could not be opened: {e}"),
        }
    }
    let events = inner.events.as_mut()?;
    inner.unsynced += 1;
    let sync = inner.unsynced >= UNSYNCED_MAX;
    match store::append(events, line, sync) {
        Ok(end) => {
            if sync {
                inner.unsynced = 0;
            }
            Some(end)
        }
        Err(e) => {
            warning!("run {id}: {type} (run_seq {run_seq}) was not logged: {e}");
            None
        }
    }
}

impl Run {
    /// The run's launch id ([`RunInner::launch_id`]), made now at its first attempt in this
    /// rlxd. `None` when the OS gives no randomness.
    fn launch_id(&self) -> Option<String> {
        let mut inner = self.inner();
        if inner.launch_id.is_none() {
            inner.launch_id = crate::marks::new_launch_id();
        }
        inner.launch_id.clone()
    }

    /// A try of the run starts (#70): its init not taken yet.
    fn try_started(&self) {
        self.init.send_modify(|seen| {
            *seen = InitSeen {
                try_seq: seen.try_seq + 1,
                taken: false,
                ended: false,
            };
        });
    }

    /// The current try's init is taken: [`RunInner::listed`] is what it listed.
    fn init_taken(&self) {
        self.init.send_modify(|seen| seen.taken = true);
    }

    /// The current try has ended: no init of it comes any more.
    fn try_ended(&self) {
        self.init.send_modify(|seen| seen.ended = true);
    }

    /// Shows `inner`, the run as it is now, in `run.list`.
    fn show(&self, inner: &RunInner) {
        self.set_view(View::of(inner));
    }

    /// Shows `view` in `run.list`.
    fn set_view(&self, view: View) {
        *self.view.lock().unwrap_or_else(|p| p.into_inner()) = view;
    }

    /// Notes that `attempt` ended `state` (once: an end published again, as a failure, is
    /// noted again).
    fn ended_as(&self, attempt: u64, state: RunState) {
        self.ends.send_if_modified(|ends| {
            if ends.last() == Some(&(attempt, state)) {
                return false;
            }
            ends.push((attempt, state));
            if ends.len() > ENDS_KEPT {
                ends.remove(0);
            }
            true
        });
    }

    /// The run as `run.list` shows it.
    fn view(&self) -> View {
        self.view.lock().unwrap_or_else(|p| p.into_inner()).clone()
    }

    /// The run's lock. It may be held over a slow disk (a state event is fsynced under
    /// it), so when it is taken, the wait is blocking work: no tokio worker waits on it.
    fn inner(&self) -> MutexGuard<'_, RunInner> {
        match self.inner.try_lock() {
            Ok(inner) => inner,
            Err(std::sync::TryLockError::Poisoned(p)) => p.into_inner(),
            Err(std::sync::TryLockError::WouldBlock) => {
                blocking(|| self.inner.lock().unwrap_or_else(|p| p.into_inner()))
            }
        }
    }

    fn record(&self, inner: &RunInner) -> Record {
        Record {
            version: store::RECORD_VERSION,
            run_id: self.params.run_id.clone(),
            kind: self.params.kind,
            params: self.params.clone(),
            client: self.client.clone(),
            state: inner.state,
            attempt: inner.attempt,
            started_at: inner.started_at.clone(),
            ended_at: inner.ended_at.clone(),
            last_run_seq: inner.last_run_seq,
            session: inner.session.clone(),
            structured_output: inner.structured_output.clone(),
            process: inner.process.clone(),
            job_id: self.job_id.clone(),
            loud: self.loud,
            last_event: inner.last_state_event.clone(),
            boot: process::boot_id(),
            session_started: inner.session_started,
            calls: inner.calls.clone(),
            pinned_call_used: inner.pinned_call_used,
            auth: inner.auth.clone(),
            home: inner.home.clone(),
            account: Some(inner.account),
            connectors_call: self.call.is_some(),
            claude_versions: inner.claude_versions.clone(),
            unversioned_starts: inner.unversioned_starts,
            claude_binaries: inner.claude_binaries.clone(),
            app_absent: self.absent.clone(),
        }
    }
}

/// The app-absent policy that decides a call of attempt `attempt` of a run fired with
/// `policy` (#26, #4766): the scheduled fire's own attempt alone, the first. A resumed
/// attempt never runs under it, though an app was there to resume it and has left since:
/// its calls with no app are unreachable, as any run's.
pub(crate) fn absent_for(policy: Option<&AbsentPolicy>, attempt: u64) -> Option<&AbsentPolicy> {
    policy.filter(|_| attempt == 1)
}

/// What a start takes of the job that fired it, if one did.
pub(crate) struct Started {
    job_id: Option<String>,
    loud: Option<bool>,
    watch: bool,
    absent: Option<AbsentPolicy>,
}

impl Started {
    fn of(job: Option<JobTag>) -> Self {
        match job {
            Some(job) => Self {
                job_id: Some(job.job_id),
                loud: Some(job.loud),
                watch: job.watch,
                absent: job.absent,
            },
            None => Self {
                job_id: None,
                loud: None,
                watch: false,
                absent: None,
            },
        }
    }
}

/// A `run.events` stream: the run's log on disk, read from where it was asked, then
/// followed while the run is live.
pub struct Replay {
    run: Arc<Run>,
    reader: store::Reader,
    from: u64,
    /// The last `run_seq` read, sent or not.
    through: u64,
    logged: watch::Receiver<u64>,
    states: watch::Receiver<RunState>,
}

impl Replay {
    /// The next lines to send, a few MiB at a time: none once it has caught up with the
    /// log.
    ///
    /// A batch of lines all before `from_run_seq` is read past, not returned empty: an empty
    /// answer always means the log has been read to its end.
    pub fn read(&mut self) -> Vec<bus::Line> {
        loop {
            let limit = self.run.logged_len.load(Ordering::SeqCst);
            let lines = match self.reader.read(limit) {
                Ok(lines) => lines,
                Err(e) => {
                    warning!(
                        "run {}: its log could not be read: {e}",
                        self.run.params.run_id
                    );
                    return Vec::new();
                }
            };
            if lines.is_empty() {
                return Vec::new();
            }
            let mut sent = Vec::new();
            for line in lines {
                let Some(run_seq) = serde_json::from_slice::<Value>(&line)
                    .ok()
                    .and_then(|event| event["data"]["run_seq"].as_u64())
                else {
                    continue;
                };
                self.through = self.through.max(run_seq);
                if run_seq >= self.from {
                    sent.push(bus::Line::from(line));
                }
            }
            if !sent.is_empty() {
                return sent;
            }
        }
    }

    /// Whether the stream is over: the run has no live process, and every event in its
    /// log has been read, or its log is gone (an erase).
    pub fn done(&self) -> bool {
        let inner = self.run.inner();
        !inner.state.is_live() && (self.through >= inner.logged || self.reader.gone())
    }

    /// Waits until the run logs more, or its state changes.
    pub async fn changed(&mut self) {
        tokio::select! {
            _ = self.logged.changed() => {}
            _ = self.states.changed() => {}
        }
    }

    /// The reply that ends the stream.
    pub fn reply(&self) -> RunEventsData {
        RunEventsData::new(self.run.params.run_id.clone(), self.through)
    }
}

/// Whether a run's `system/init` is the truth of the connectors: a `no_tools` run loads
/// none (`--strict-mcp-config`), so it says nothing of them.
fn reads_connectors(params: &RunStartParams) -> bool {
    params.mount != Mount::NoTools
}

/// The connectors a run's every try checks at init (5.5): its `needs_connectors`, then
/// those it is routed by (`connectors`, #15) that they don't name, each once.
fn gated(params: &RunStartParams) -> Vec<String> {
    let mut named = params.needs_connectors.clone();
    for connector in &params.connectors {
        if !named.contains(connector) {
            named.push(connector.clone());
        }
    }
    named
}

/// A gated attempt's session files ([`Runner::session_kept`]).
#[derive(Debug, Default)]
struct Kept {
    /// Whether the attempt resumes the run's session (`--resume`).
    resumed: bool,
    /// Each file a try may write, with its length before the attempt's first try where
    /// it was a file then.
    files: Vec<(PathBuf, Option<u64>)>,
}

/// The Claude Code config directories a gated try takes its session back from: the
/// `CLAUDE_CONFIG_DIR` a child keeps of rlxd's environment (none, unless the allowlist
/// passes it: [`crate::child_env::kept`]), and the default `~/.claude`, and a pinned or
/// routed try's account's own (#15). (`space.erase` takes each run's transcript from
/// the one home that run recorded: [`transcript_home`].)
fn config_dirs() -> Vec<PathBuf> {
    let mut dirs: Vec<PathBuf> = Vec::new();
    if let Some(dir) = crate::child_env::kept("CLAUDE_CONFIG_DIR").filter(|v| !v.is_empty()) {
        dirs.push(PathBuf::from(dir));
    }
    if let Some(home) = std::env::home_dir() {
        let default = home.join(".claude");
        if !dirs.contains(&default) {
            dirs.push(default);
        }
    }
    dirs
}

/// The `CLAUDE_CONFIG_DIR` Claude Code takes on rlxd's own environment, as a child gets it
/// ([`crate::child_env`]): the `CLAUDE_CONFIG_DIR` the allowlist passes of rlxd's (none, as
/// ruled), else the default `~/.claude`.
fn own_config_dir() -> Option<PathBuf> {
    crate::child_env::kept("CLAUDE_CONFIG_DIR")
        .filter(|dir| !dir.is_empty())
        .map(PathBuf::from)
        .or_else(|| std::env::home_dir().map(|home| home.join(".claude")))
}

/// The `CLAUDE_CONFIG_DIR` an account's runs take (#15): a managed one's own, the plain
/// account's default `~/.claude` (its runs have the variable taken away).
fn account_home(account: &Account) -> Option<PathBuf> {
    if account.slot == rlxd_proto::DEFAULT_ACCOUNT {
        return std::env::home_dir().map(|home| home.join(".claude"));
    }
    account.config_dir.clone()
}

/// What `space.erase`'s removals did: what they removed, the links inside the space that
/// went as links, what failed, the runs now gone, and the runs whose session files beyond
/// the transcript were left unverified.
struct Erased {
    removed: Vec<String>,
    links: Vec<String>,
    failed: Vec<Value>,
    gone: Vec<Arc<Run>>,
    skipped: Vec<EraseSkipped>,
    /// Why a run's Claude Code may have come from a downloads mirror ([`mirror`]), read
    /// before anything was removed.
    mirror: Option<String>,
    /// Why Claude Code's memory of the space may hold data ([`mirror::memory_why`]), read
    /// before anything was removed.
    memory: Option<String>,
}

/// Removes `name` in the held `folder`, whatever it is, following no link: a folder with
/// all it holds, a file, or a link as a link. Nothing there is nothing to do. What it
/// removed, each link it removed as a link (`name` itself, or one inside it), or why it
/// could not, is added.
fn remove_entry(
    folder: &remove::Dir,
    name: &OsStr,
    removed: &mut Vec<String>,
    links: &mut Vec<String>,
    failed: &mut Vec<Value>,
) {
    let path = folder.path().join(name);
    let mut fail = |at: &std::path::Path, error: &std::io::Error| {
        failed.push(json!({"path": at.display().to_string(), "error": error.to_string()}));
    };
    match folder.child(name) {
        Ok(remove::Opened::Missing) => {}
        // A file, such as a debug log, goes as a file: Windows' tree removal takes
        // folders only.
        Ok(remove::Opened::File) => match folder.remove_file(name) {
            Ok(_) => removed.push(path.display().to_string()),
            Err(e) => fail(&path, &e),
        },
        Ok(opened) => {
            let mut found = Vec::new();
            let removal = folder.remove_tree(name, &mut found);
            // The entry itself a link goes as a link, and is named, on every OS: Windows'
            // tree removal names only the links inside what it removes.
            if matches!(opened, remove::Opened::Link) && !found.contains(&path) {
                found.insert(0, path.clone());
            }
            links.extend(found.iter().map(|link| link.display().to_string()));
            match removal {
                Ok(()) => removed.push(path.display().to_string()),
                Err(e) => fail(&e.path, &e.error),
            }
        }
        Err(e) => fail(&path, &e),
    }
}

/// Where `space.erase` takes a run's transcript from: the home it `recorded`
/// ([`RunInner::home`]), else rlxd's own; a relative one as Claude Code took it, in the
/// space it ran in (`space`, resolved).
fn transcript_home(recorded: Option<&str>, space: &std::path::Path) -> Option<PathBuf> {
    match recorded.filter(|home| !home.is_empty()).map(PathBuf::from) {
        Some(home) if home.is_relative() => Some(space.join(home)),
        Some(home) => Some(home),
        None => own_config_dir(),
    }
}

/// Claude Code's auto-memory off in a start's environment `env` (#68): the switch set last,
/// over any value it held.
fn memory_off(env: &mut Vec<(OsString, OsString)>) {
    let (name, value) = erase_layouts::MEMORY_SWITCH;
    env.retain(|(key, _)| key.as_os_str() != name);
    env.push((name.into(), value.into()));
}

/// What a start saw before its spawn, for [`Runner::observe_after`] (#68): where its
/// memory of the space is, when it was first read, the project folder's listing then, and
/// the space's other runs rlxd had seen end.
struct Before {
    place: Option<observe::Place>,
    since: std::time::SystemTime,
    listed: Option<observe::Listing>,
    quiet: Vec<String>,
}

/// Where a start's Claude Code keeps its memory of the space `space` (#68): the config
/// directory its transcript goes to ([`transcript_home`], of the home the attempt
/// `recorded`), and the space's project folder names there, resolved and as given, as
/// `space.erase` takes them.
fn memory_place(recorded: Option<&str>, space: &std::path::Path) -> Option<observe::Place> {
    let resolved = spaces::resolved(space).unwrap_or_else(|_| space.to_path_buf());
    let config = transcript_home(recorded, &resolved)?;
    let mut folders = vec![project_folder(&resolved)];
    let given = project_folder(space);
    if !folders.contains(&given) {
        folders.push(given);
    }
    Some(observe::Place {
        config,
        folders,
        space: space.to_path_buf(),
    })
}

/// Whether `name` is one plain name: no separator, and not `.` or `..`.
fn plain_name(name: &OsStr) -> bool {
    let mut parts = std::path::Path::new(name).components();
    matches!(
        (parts.next(), parts.next()),
        (Some(std::path::Component::Normal(part)), None) if part == name
    )
}

/// How Claude Code ended, for `run.failed`'s message: as its guard wrote it to its pipe
/// (macOS and Linux), else as the exit status of rlxd's child says.
fn how_it_ended(status: Option<std::process::ExitStatus>, tree: &process::Tree) -> String {
    #[cfg(unix)]
    {
        if let Some(ended) = tree.ended_how() {
            return format!("exited ({ended})");
        }
        if let Some(status) = status {
            // The guard ended before Claude Code did, and took the run's group with it.
            return format!("was ended with its guard ({status})");
        }
    }
    #[cfg(not(unix))]
    let _ = tree;
    match status {
        Some(status) => format!("exited ({status})"),
        None => "closed its output".to_owned(),
    }
}

/// How a run ends that the app stopped as it denied `call_id` (`run.decide` with `stop:
/// true`): `run.needs_you {reason: "denied"}` (5.1), its session kept when the run's
/// persists. Whether Claude Code's result came first or rlxd's kill of its tree did.
fn stopped_by_the_app(run: &Run, call_id: String) -> End {
    let params = &run.params;
    let session = params.persists().then(|| params.run_id.to_string());
    let mut done = RunDoneData::new(session, "", rlxd_proto::Usage::default());
    done.loud = run.loud;
    let mut needs = RunNeedsYouData::denied(call_id);
    needs.loud = run.loud;
    End::NeedsYou(needs, done)
}

/// The end of an attempt rlxd ended itself, for `reason`.
fn ended_early(run: &Run, reason: FailReason) -> End {
    let message = match reason {
        FailReason::Cancelled => "the run was cancelled".to_owned(),
        FailReason::Timeout => format!(
            "the run took longer than its timeout_s, {} s",
            run.params.timeout_s.unwrap_or_default()
        ),
        FailReason::EngineRestarted => {
            "rlxd stopped while the run was in flight; run.resume goes on with it".to_owned()
        }
        _ => "rlxd ended the run".to_owned(),
    };
    End::Failed(RunFailedData::new(
        reason,
        message,
        run.inner().text.clone(),
    ))
}

/// The run's end, from its `result`.
fn outcome_of(run: &Run, outcome: stream::Outcome) -> End {
    let text = run.inner().text.clone();
    if !outcome.success {
        let mut message = format!("Claude Code's result was an error ({})", outcome.subtype);
        let said: Vec<&str> = outcome
            .errors
            .iter()
            .map(String::as_str)
            .chain((!outcome.result.is_empty()).then_some(outcome.result.as_str()))
            .collect();
        if !said.is_empty() {
            message.push_str(": ");
            message.push_str(&said.join("; "));
        }
        return End::Failed(RunFailedData::new(FailReason::Error, message, text));
    }
    let structured = outcome
        .structured_output
        .as_ref()
        .map_or(0, |output| output.to_string().len());
    if outcome.result.len() > stream::MAX_CONTENT || structured > stream::MAX_CONTENT {
        let message = format!(
            "output_too_large: the result is {} bytes and its structured output {structured}, \
             and run.done carries at most {} of each",
            outcome.result.len(),
            stream::MAX_CONTENT
        );
        return End::Failed(RunFailedData::new(FailReason::Error, message, text));
    }
    let session = run.params.persists().then(|| run.params.run_id.to_string());
    let mut done = RunDoneData::new(session, outcome.result, outcome.usage)
        .with_turns(outcome.duration_ms, outcome.num_turns);
    done.structured_output = outcome.structured_output;
    done.cost_usd = outcome.cost_usd;
    done.loud = run.loud;
    match needs_you(&run.params, &done) {
        Some(mut needs) => {
            needs.loud = run.loud;
            End::NeedsYou(needs, done)
        }
        None => End::Done(done),
    }
}

/// Whether a finished run needs the user, as its `needs_you_when` says: its output,
/// `structured_output` or else the result's text read as JSON, holds `equals` at
/// `pointer`. The question is the text at `question_pointer`.
fn needs_you(params: &RunStartParams, done: &RunDoneData) -> Option<RunNeedsYouData> {
    let when = params.needs_you_when.as_ref()?;
    let parsed;
    let output = match &done.structured_output {
        Some(output) => output,
        None => {
            parsed = serde_json::from_str::<Value>(done.result.trim()).ok()?;
            &parsed
        }
    };
    if output.pointer(&when.pointer) != Some(&when.equals) {
        return None;
    }
    let question = when
        .question_pointer
        .as_deref()
        .and_then(|pointer| output.pointer(pointer))
        .map(|value| match value {
            Value::String(text) => text.clone(),
            other => other.to_string(),
        });
    Some(RunNeedsYouData::question(question))
}

/// The `claude` Claude Code starts as, for a run (a `connectors.call`'s too), the
/// connectors' probe or a connector's login, from what the app's environment resolved to and where it looked (`Env::claude`,
/// `Env::snapshot`): its absolute path (4.3), or the refusal (`claude_not_found`,
/// `claude_not_runnable`), which says where rlxd looked.
pub(crate) fn claude_from(
    (resolved, source): (Resolved, claude::Source),
) -> Result<PathBuf, ErrorBody> {
    let looked = match source {
        claude::Source::App => "on the app's PATH".to_owned(),
        claude::Source::Rlxd => "on rlxd's PATH, as the app set none".to_owned(),
        claude::Source::RlxdClaudeBin => format!("where {} names", claude::BIN_ENV),
    };
    match resolved {
        Resolved::Found(program) => Ok(program),
        Resolved::NotFound => Err(refusal(
            codes::CLAUDE_NOT_FOUND,
            format!(
                "Claude Code was not found: there is no claude {looked}. rlxd looks when \
                 the app sets PATH and when it starts"
            ),
        )),
        Resolved::NotRunnable(program) => Err(refusal(
            codes::CLAUDE_NOT_RUNNABLE,
            format!(
                "the claude found first {looked}, {}, is a batch file, which rlxd does not \
                 run through cmd: install Claude Code's native build",
                program.display()
            ),
        )),
    }
}

/// The environment a run's Claude Code gets on top of the allowlist of rlxd's own
/// ([`crate::child_env`]): the app's `PATH`, `CLAUDE_CONFIG_DIR` and
/// `CLAUDE_SECURESTORAGE_CONFIG_DIR` (4.3), and Claude Code's selectors (hub #4527), raw,
/// those it set. A run takes the values current when its attempt starts, and the brain those
/// current when it starts (`crate::brain`).
pub(crate) fn run_env(values: &EnvValues) -> Vec<(OsString, OsString)> {
    values
        .pairs()
        .into_iter()
        .map(|(key, value)| (OsString::from(key), OsString::from(value)))
        .collect()
}

/// The environment of an account's own Claude Code, the connectors' reads (no-turn
/// discovery and the one-turn probe), and what it takes away: a run's ([`run_env`], the
/// app's values), then the account's. A managed slot's `CLAUDE_CONFIG_DIR` and
/// `CLAUDE_CODE_TMPDIR` are those of its record, in place of the app's. The plain account
/// gets neither, even when the app's values carry `CLAUDE_CONFIG_DIR`: both are left out
/// and taken away from rlxd's own. No account gets `CLAUDE_SECURESTORAGE_CONFIG_DIR`,
/// the app's or rlxd's, which picks whose Keychain login Claude Code reads: Claude Code
/// then keys on the account's own `CLAUDE_CONFIG_DIR`, or the default item for the plain
/// account. Only a managed slot rlx gave one gets its own ([`Account::env`],
/// [`Account::unset`]). A run keeps the app's values as they are.
pub(crate) fn account_env(
    values: &EnvValues,
    account: &Account,
) -> (Vec<(OsString, OsString)>, Vec<OsString>) {
    let set = account.env();
    let unset = account.unset();
    let mut env: Vec<(OsString, OsString)> = run_env(values)
        .into_iter()
        .filter(|(name, _)| !unset.contains(name) && !set.iter().any(|(own, _)| own == name))
        .collect();
    env.extend(set);
    (env, unset)
}

/// Adds `text` to `kept`, which holds at most the last [`PARTIAL_TEXT`] bytes.
fn keep_text(kept: &mut String, text: &str) {
    kept.push_str(text);
    if kept.len() > PARTIAL_TEXT {
        let mut cut = kept.len() - PARTIAL_TEXT;
        while !kept.is_char_boundary(cut) {
            cut += 1;
        }
        kept.drain(..cut);
    }
}

/// The last [`STDERR_TAIL`] bytes `stderr` wrote, as text.
async fn tail(mut stderr: ChildStderr) -> String {
    let mut kept: Vec<u8> = Vec::new();
    let mut buffer = [0u8; 4096];
    while let Ok(n) = stderr.read(&mut buffer).await {
        if n == 0 {
            break;
        }
        kept.extend_from_slice(&buffer[..n]);
        if kept.len() > STDERR_TAIL {
            kept.drain(..kept.len() - STDERR_TAIL);
        }
    }
    String::from_utf8_lossy(&kept).into_owned()
}

/// Test builds only: the delay `name` sets in rlxd's environment, in milliseconds. A
/// release build reads no such variable.
#[cfg(feature = "debug-methods")]
fn test_delay(name: &str) -> Option<Duration> {
    let ms: u64 = std::env::var(name).ok()?.parse().ok()?;
    Some(Duration::from_millis(ms))
}

#[cfg(not(feature = "debug-methods"))]
fn test_delay(_name: &str) -> Option<Duration> {
    None
}

/// Test builds only: with `RLXD_TEST_HOOK` set, rlxd itself (`rlxd`) as each run's hook,
/// run as `rlxd __test-hook`.
#[cfg(feature = "debug-methods")]
fn test_hook(rlxd: Option<&std::path::Path>) -> Option<(PathBuf, &'static str)> {
    std::env::var_os("RLXD_TEST_HOOK")
        .filter(|on| !on.is_empty())
        .and(rlxd.map(|rlxd| (rlxd.to_path_buf(), "__test-hook")))
}

#[cfg(not(feature = "debug-methods"))]
fn test_hook(_rlxd: Option<&std::path::Path>) -> Option<(PathBuf, &'static str)> {
    None
}

/// Test builds only: the space the variable `name` names.
#[cfg(feature = "debug-methods")]
fn test_space(name: &str) -> Option<String> {
    std::env::var(name).ok().filter(|space| !space.is_empty())
}

#[cfg(not(feature = "debug-methods"))]
fn test_space(_name: &str) -> Option<String> {
    None
}

/// Test builds only: `<name>=<space>:<ms>`, a space and how long something of it waits.
#[cfg(feature = "debug-methods")]
fn test_slow_in(name: &str) -> Option<(String, Duration)> {
    let value = std::env::var(name).ok()?;
    let (space, ms) = value.split_once(':')?;
    Some((space.to_owned(), Duration::from_millis(ms.parse().ok()?)))
}

#[cfg(not(feature = "debug-methods"))]
fn test_slow_in(_name: &str) -> Option<(String, Duration)> {
    None
}

/// Waits as `slow` says when `space` is its space: a test build's slow disk.
fn wait_if(slow: Option<&(String, Duration)>, space: &str) {
    if let Some((slowed, delay)) = slow
        && slowed == space
    {
        std::thread::sleep(*delay);
    }
}

/// `error`, with `detail` when it takes it.
fn with_detail(error: ErrorBody, detail: Value) -> ErrorBody {
    match detail {
        Value::Object(detail) => error.clone().with_detail(detail).unwrap_or(error),
        _ => error,
    }
}

/// The project folder Claude Code keeps the sessions of a working directory in:
/// `path` with each character but an ASCII letter or digit as `-` (one per UTF-16 unit,
/// as Claude Code counts them).
pub(crate) fn project_folder(path: &std::path::Path) -> String {
    let mut folder = String::new();
    for c in path.to_string_lossy().chars() {
        if c.is_ascii_alphanumeric() {
            folder.push(c);
        } else {
            for _ in 0..c.len_utf16() {
                folder.push('-');
            }
        }
    }
    folder
}

/// What `run.start` refuses of its params before it looks at anything else, with its own
/// codes: `kind_mount_mismatch` and `pinned_call_required`. A `needs_connectors` passes:
/// the gate (5.5) serves it at each start. The scheduler checks a run job's template with it at
/// `job.put`, so a template `run.start` would refuse is refused then, not at each fire.
pub fn check_start(params: &RunStartParams) -> Result<(), ErrorBody> {
    if params.kind.needs_no_tools() && params.mount != Mount::NoTools {
        return Err(refusal(
            codes::KIND_MOUNT_MISMATCH,
            format!(
                "a {} run takes only mount {{\"kind\": \"no_tools\"}}",
                params.kind
            ),
        ));
    }
    if !params.needs_connectors.is_empty() && params.mount == Mount::NoTools {
        return Err(refusal(
            codes::KIND_MOUNT_MISMATCH,
            "a run with needs_connectors takes a mount that loads them: mount \
             {\"kind\": \"no_tools\"} loads none"
                .to_owned(),
        ));
    }
    if !params.connectors.is_empty() && params.mount == Mount::NoTools {
        return Err(refusal(
            codes::KIND_MOUNT_MISMATCH,
            "a run with connectors takes a mount that loads them: mount \
             {\"kind\": \"no_tools\"} loads none"
                .to_owned(),
        ));
    }
    if params.kind.needs_pinned_call() && params.pinned_call.is_none() {
        return Err(refusal(
            codes::PINNED_CALL_REQUIRED,
            format!(
                "a {} run needs pinned_call {{tool, input_sha256}}",
                params.kind
            ),
        ));
    }
    Ok(())
}

/// An error body for a refused runner call.
fn refusal(code: &str, message: String) -> ErrorBody {
    ErrorBody::new(code, message).expect("a runner refusal has a code and a message")
}

/// Runs `work`, which writes and fsyncs files, as blocking work on rlxd's multi-thread
/// runtime, so no other task waits on the disk; directly anywhere else.
fn blocking<T>(work: impl FnOnce() -> T) -> T {
    match tokio::runtime::Handle::try_current() {
        Ok(handle) if handle.runtime_flavor() == tokio::runtime::RuntimeFlavor::MultiThread => {
            tokio::task::block_in_place(work)
        }
        _ => work(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_scheduled_fires_own_attempt_runs_under_its_absent_policy() {
        let policy = AbsentPolicy::new(["mcp__s__t".to_owned()]);
        assert_eq!(absent_for(Some(&policy), 1), Some(&policy));
        for resumed in [2, 3, 17] {
            assert_eq!(absent_for(Some(&policy), resumed), None, "{resumed}");
        }
        assert_eq!(absent_for(None, 1), None);
    }

    #[test]
    fn only_one_plain_name_is_joined_below_a_home() {
        assert!(plain_name(OsStr::new(
            "0f8e2d6c-3b1a-4c5d-9e7f-1a2b3c4d5e6f.jsonl"
        )));
        assert!(plain_name(OsStr::new("-private-tmp-home-spaces-default")));
        for bad in ["", ".", "..", "a/b", "../x", "/abs", "x/.."] {
            assert!(!plain_name(OsStr::new(bad)), "{bad:?}");
        }
    }

    #[test]
    fn a_runs_transcript_is_under_the_home_it_recorded_else_rlxds_own() {
        let space = std::path::Path::new("/spaces/default");
        assert_eq!(
            transcript_home(Some("/accounts/2"), space),
            Some(PathBuf::from("/accounts/2"))
        );
        // A relative one as Claude Code took it: in the space it ran in.
        assert_eq!(
            transcript_home(Some("cc"), space),
            Some(PathBuf::from("/spaces/default/cc"))
        );
        assert_eq!(transcript_home(None, space), own_config_dir());
        assert_eq!(transcript_home(Some(""), space), own_config_dir());
    }

    #[test]
    fn an_accounts_runs_take_its_own_home_and_the_plain_ones_the_default() {
        let mut managed = Account::default_one();
        managed.slot = 2;
        managed.config_dir = Some(PathBuf::from("/accounts/2"));
        assert_eq!(account_home(&managed), Some(PathBuf::from("/accounts/2")));
        let mut plain = Account::default_one();
        // Whatever rlxd's own CLAUDE_CONFIG_DIR: the plain account's runs have it taken away.
        plain.config_dir = Some(PathBuf::from("/never"));
        assert_eq!(
            account_home(&plain),
            std::env::home_dir().map(|home| home.join(".claude"))
        );
    }

    #[test]
    fn an_accounts_read_keeps_to_its_own_homes_and_keychain_login() {
        let mut values = EnvValues::default();
        values.path = Some("/app/bin".to_owned());
        values.claude_config_dir = Some("/app/claude".to_owned());
        values.claude_securestorage_config_dir = Some("/app/secure".to_owned());
        let named = |env: &[(OsString, OsString)], name: &str| {
            env.iter()
                .find(|(each, _)| each == name)
                .map(|(_, value)| value.to_str().unwrap().to_owned())
        };
        let homes = [
            "CLAUDE_CONFIG_DIR",
            "CLAUDE_CODE_TMPDIR",
            "CLAUDE_SECURESTORAGE_CONFIG_DIR",
        ];
        // A run keeps the app's values as they are.
        let run = run_env(&values);
        assert_eq!(
            named(&run, "CLAUDE_CONFIG_DIR").as_deref(),
            Some("/app/claude")
        );
        assert_eq!(
            named(&run, "CLAUDE_SECURESTORAGE_CONFIG_DIR").as_deref(),
            Some("/app/secure")
        );

        // The plain account: the app's PATH, and none of the three, here or inherited.
        let (env, unset) = account_env(&values, &Account::default_one());
        assert_eq!(named(&env, "PATH").as_deref(), Some("/app/bin"));
        for name in homes {
            assert_eq!(named(&env, name), None, "{name}: {env:?}");
            assert!(unset.iter().any(|each| each == name), "{name}: {unset:?}");
        }

        // A managed slot: its own two homes, never the app's, and no Keychain login dir.
        let mut managed = Account {
            slot: 2,
            label: None,
            config_dir: Some(PathBuf::from("/accounts/2")),
            tmp_dir: Some(PathBuf::from("/accounts/2-tmp")),
            secure_storage_dir: None,
            login: None,
        };
        let (env, unset) = account_env(&values, &managed);
        assert_eq!(named(&env, "PATH").as_deref(), Some("/app/bin"));
        assert_eq!(
            named(&env, "CLAUDE_CONFIG_DIR").as_deref(),
            Some("/accounts/2")
        );
        assert_eq!(
            named(&env, "CLAUDE_CODE_TMPDIR").as_deref(),
            Some("/accounts/2-tmp")
        );
        assert_eq!(
            named(&env, "CLAUDE_SECURESTORAGE_CONFIG_DIR"),
            None,
            "{env:?}"
        );
        assert_eq!(unset, ["CLAUDE_SECURESTORAGE_CONFIG_DIR"]);
        for name in homes {
            let set = env.iter().filter(|(each, _)| each == name).count();
            assert!(set <= 1, "{name} set once at most: {env:?}");
        }

        // The seam: a managed slot rlx gave its own Keychain login dir reads with it.
        managed.secure_storage_dir = Some(PathBuf::from("/accounts/2-secure"));
        let (env, unset) = account_env(&values, &managed);
        assert_eq!(
            named(&env, "CLAUDE_SECURESTORAGE_CONFIG_DIR").as_deref(),
            Some("/accounts/2-secure")
        );
        assert_eq!(
            env.iter()
                .filter(|(each, _)| each == "CLAUDE_SECURESTORAGE_CONFIG_DIR")
                .count(),
            1,
            "{env:?}"
        );
        assert!(unset.is_empty(), "{unset:?}");
        // The plain account never takes one.
        let plain = Account {
            secure_storage_dir: Some(PathBuf::from("/accounts/1-secure")),
            ..Account::default_one()
        };
        let (env, _) = account_env(&values, &plain);
        assert_eq!(
            named(&env, "CLAUDE_SECURESTORAGE_CONFIG_DIR"),
            None,
            "{env:?}"
        );
    }

    #[test]
    fn partial_text_keeps_the_last_mebibyte_on_a_character_boundary() {
        let mut kept = String::new();
        keep_text(&mut kept, &"a".repeat(PARTIAL_TEXT - 1));
        keep_text(&mut kept, "éé");
        assert!(kept.len() <= PARTIAL_TEXT);
        assert!(kept.ends_with("éé"));
    }
}
