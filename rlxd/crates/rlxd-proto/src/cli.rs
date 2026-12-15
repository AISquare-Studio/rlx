//! The rlx CLI's documents under `--json --schema-version 1` (#7; handoff 0.11.0, 3.1 and 7.2).
//!
//! Five commands have a v1 form, the ones rlx.app reads through the CLI (7.1). Each prints
//! one [`CliEnvelope`], the [`Envelope`](crate::Envelope) rlxd's socket answers with, its
//! `data` typed as that command's:
//!
//! | Command | `data` | Schema |
//! |---|---|---|
//! | `rlx --json --schema-version 1 accounts list [--usage]` | [`AccountsListData`] | `cli-accounts-list.json` |
//! | `rlx --json --schema-version 1 board [--project P]` | [`BoardData`] | `cli-board.json` |
//! | `rlx --json --schema-version 1 doctor [--fix] [--live]` | [`DoctorData`] | `cli-doctor.json` |
//! | `rlx --json --schema-version 1 fleet ls [--all] [--project P] [--follow]` | [`FleetLsData`], each line | `cli-fleet-ls.json` |
//! | `rlx --json --schema-version 1 fleet ls --all --every-project [--follow]` | [`FleetLsEveryProjectLine`], each line | `cli-fleet-ls-every-project.json` |
//! | `rlx --json --schema-version 1 upgrade --check` | [`UpgradeCheckData`] | `cli-upgrade-check.json` |
//!
//! `data` is what the command's bare `--json` prints, unchanged, but `doctor`'s, whose
//! rows bare `--json` prints as a list: here they are `data.checks`, beside `data.fixes`.
//!
//! The types name the fields rlx.app reads (7.1, 7.4, 7.8, and the dev app's surfaces),
//! typed and nullable as rlx writes them. Every object takes fields it does not name, so a
//! field rlx adds keeps v1 (7.2's versioning); removing or retyping a named one does not.
//! An open set of words (a state, a route) is a string; a closed one is an enum: a
//! slot's `keychain` and a check's `status`.

use std::collections::BTreeMap;

use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

use crate::envelope::{Data, ErrorBody};
use crate::marker::{False, True, V1};

/// One `rlx --json --schema-version 1 <command>` document: the envelope, its `data` the
/// command's `T`. `ok` decides, as in [`Envelope`](crate::Envelope): `ok: true` carries
/// `data` and no `error`, `ok: false` carries `error` and no `data`. The CLI's has no `id`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct CliEnvelope<T> {
    /// The schema version this document follows.
    pub schema_version: V1,
    /// Whether it worked, and what it printed or why it did not.
    #[serde(flatten)]
    pub outcome: CliOutcome<T>,
}

/// A CLI envelope's `ok`, with the `data` or the `error` that goes with it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(untagged)]
#[schemars(transform = crate::envelope::one_or_the_other)]
pub enum CliOutcome<T> {
    /// It worked: the process exits 0. The exit follows `ok`, so a `doctor` that ran exits 0
    /// with its failing checks in its data (its bare `--json` exits 1 for one, as before), and
    /// so does `upgrade --check`.
    Ok {
        /// `true`.
        ok: True,
        /// What the command printed.
        data: T,
    },
    /// It was refused or failed: exit 1, 2 on a usage error (`usage`, `unknown_command`,
    /// `unsupported_schema_version`), or 70 when not implemented. A command with no v1 form
    /// yet is refused before it runs, `no_versioned_form`, with 70; one with no `--json` form
    /// at all refuses itself, `no_json_form`, with 1. `rlx` may put a `ref` beside the
    /// error's fields, naming what it refers to (an agent's label, a setting).
    Err {
        /// `false`.
        ok: False,
        /// What went wrong.
        error: ErrorBody,
    },
}

// --- accounts list ------------------------------------------------------------------------

/// `accounts list`'s data: the coding agents installed, and every account slot (7.4, 4.3).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct AccountsListData {
    /// Claude Code's install.
    pub claude: AgentInstall,
    /// Every account slot, in priority order.
    pub accounts: Vec<AccountRow>,
    /// Each agent with account slots, by its adapter id (Claude Code's is `claude`).
    pub installs: BTreeMap<String, AgentInstall>,
}

/// Whether a coding agent is on this machine, and which one.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct AgentInstall {
    /// Whether it is installed.
    pub installed: bool,
    /// The program, when it is.
    pub binary: Option<String>,
    /// Its version, when it says one.
    pub version: Option<String>,
}

/// One account slot.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct AccountRow {
    /// The slot and its homes.
    pub account: AccountSlot,
    /// Its name in rlx: `default` for slot 1, its alias, or `account N`.
    pub label: String,
    /// Who is signed in, when anyone is.
    pub identity: Option<AccountIdentity>,
    /// Whether it is signed in.
    pub signed_in: bool,
    /// The stored OAuth token's state: `ok`, `expired`, `missing` or `unreadable` (a
    /// Keychain that would not show it; the slot still counts as signed in).
    pub token_state: String,
    /// The plan its credentials name (`max`, `team`, …), when they do.
    pub subscription: Option<String>,
    /// Whether rlx's hooks are in its settings.
    pub hooks_installed: bool,
    /// One line about it, for a person.
    pub detail: String,
    /// Its session and weekly usage, with `--usage` (and why there is none); `null`
    /// without.
    pub usage: Option<Data>,
    /// What its Keychain item answered here (4.3); `none` off macOS.
    pub keychain: KeychainCode,
}

/// A slot's number, its agent and its homes.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct AccountSlot {
    /// Its number.
    pub slot: u32,
    /// The agent whose account it is (`claude-code`, `codex`).
    pub agent: String,
    /// Its config dir (`CLAUDE_CONFIG_DIR`).
    pub config_dir: String,
    /// Its alias, when it has one.
    pub alias: Option<String>,
    /// Whether it is out of automatic selection.
    pub disabled: bool,
}

/// Who is signed in on a slot.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct AccountIdentity {
    /// The account's email.
    pub email: String,
    /// Its organization, when it names one.
    pub organization: Option<String>,
}

/// What a slot's Keychain item answered (4.3): the six codes.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum KeychainCode {
    /// It was read.
    Ok,
    /// The login Keychain is locked.
    Locked,
    /// Access was refused, or the unlock cancelled.
    Denied,
    /// It did not answer in time.
    Timeout,
    /// The read failed another way.
    Failed,
    /// There is no Keychain to ask (off macOS), or no item.
    #[serde(rename = "none")]
    NoKeychain,
}

// --- board --------------------------------------------------------------------------------

/// `board`'s data: one project's sessions, tasks and recent updates.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct BoardData {
    /// The board's project.
    pub project: CliProject,
    /// Its sessions.
    pub sessions: Vec<TeamSessionRow>,
    /// Its tasks.
    pub tasks: Vec<BoardTask>,
    /// Its recent updates, newest last.
    pub events: Vec<BoardEvent>,
}

/// A project rlx tracks.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct CliProject {
    /// Its id.
    #[schemars(length(min = 1))]
    pub id: String,
    /// Its folder.
    pub root: String,
    /// Its fleet codename (`amber-otter`), once it has entered the fleet.
    pub codename: Option<String>,
    /// What a person calls it, when they named it.
    pub nickname: Option<String>,
    /// When it was added on purpose; `null` for a folder a session merely ran in.
    #[schemars(extend("format" = "date-time"))]
    pub onboarded_at: Option<String>,
}

/// One session on a board: an agent's, or a person's.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct TeamSessionRow {
    /// Its id.
    #[schemars(length(min = 1))]
    pub id: String,
    /// Its role (`manager`, `coder`, …, `unassigned`).
    pub role: String,
    /// Its label, when it has one.
    pub label: Option<String>,
    /// What it is doing (`working`, `waiting`, …).
    pub state: String,
    /// Its model, when known.
    pub model: Option<String>,
    /// Its effort, when known.
    pub effort: Option<String>,
    /// When its account's limit resets, while it is held by one.
    #[schemars(extend("format" = "date-time"))]
    pub limit_resets_at: Option<String>,
    /// Its persona's name, when it has one.
    pub persona: Option<String>,
}

/// One task on a board.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct BoardTask {
    /// Its id.
    #[schemars(length(min = 1))]
    pub id: String,
    /// Its number on the board (`#7`), when it has one.
    pub number: Option<u32>,
    /// Its title.
    pub title: String,
    /// Its status (`todo`, `doing`, `review`, `blocked`, `done`, …).
    pub status: String,
    /// The role it is for, when it names one.
    pub role: Option<String>,
    /// The session that claimed it, while one has.
    pub claimed_by: Option<String>,
    /// When it last changed.
    #[schemars(extend("format" = "date-time"))]
    pub updated_at: String,
    /// Its detail, when it has one.
    pub detail: Option<String>,
}

/// One update on a board.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct BoardEvent {
    /// What happened (`team.note`, `team.task.claimed`, …).
    pub kind: String,
    /// When.
    #[schemars(extend("format" = "date-time"))]
    pub ts: String,
    /// What it says.
    pub payload: BoardEventPayload,
}

/// What a board update says.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct BoardEventPayload {
    /// Its text.
    pub text: String,
}

// --- doctor -------------------------------------------------------------------------------

/// `doctor`'s data: its checks, and what `--fix` did.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct DoctorData {
    /// Every check, as bare `--json` lists them.
    pub checks: Vec<DoctorCheck>,
    /// What `--fix` repaired, one line each, before the checks ran; empty without it.
    pub fixes: Vec<String>,
}

/// One check.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct DoctorCheck {
    /// What it checks.
    pub name: String,
    /// Its outcome.
    pub status: CheckStatus,
    /// What it found.
    pub detail: String,
    /// The shell's fix, when it is not ok.
    pub fix: Option<String>,
    /// What rlx's Doctor page says in place of `fix`, where rlx itself has the way.
    pub ui_fix: Option<String>,
    /// An ok row's optional improvement, as the shell would run it.
    pub offer: Option<String>,
}

/// A check's outcome.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum CheckStatus {
    /// Fine.
    Ok,
    /// Works, but wants attention.
    Warn,
    /// Broken. Bare `doctor` exits 1 for one; under `--schema-version 1` it exits 0, the
    /// check saying so.
    Fail,
}

// --- fleet ls -----------------------------------------------------------------------------

/// `fleet ls`'s data: one project's fleet agents (every form: the default, `--all`,
/// `--project P`). `fleet ls --follow` (#91) prints one envelope of this per line, each a
/// whole snapshot; `--every-project`'s lines are [`FleetLsEveryProjectLine`]s.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct FleetLsData {
    /// The fleet's project.
    pub project: CliProject,
    /// Its name, as rlx shows it.
    pub name: String,
    /// Its fleet codename, once it has one.
    pub codename: Option<String>,
    /// Its tmux session (`asq-<codename>`), once it has a codename.
    pub tmux_session: Option<String>,
    /// The host newly spawned agents run on, `fleet.host` now: `tmux` or `rlxd` (#88).
    #[serde(default)]
    pub spawn_host: Option<String>,
    /// Its agents.
    pub agents: Vec<FleetRow>,
}

/// One line of `rlx --json fleet ls --all --every-project [--follow]` (#91): one project's
/// snapshot, a project gone from asq's sidebar, or, once after `--follow`'s start batch, the
/// synced line. An app that restarts the stream drops every project it has not seen since.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(untagged)]
pub enum FleetLsEveryProjectLine {
    /// A project's snapshot: what `fleet ls --all --project <id>` prints for it.
    Snapshot(FleetLsData),
    /// A project gone from the sidebar.
    Removed(FleetLsRemoved),
    /// Every project is said: printed once, after `--follow`'s start batch.
    Synced(FleetLsSynced),
}

/// A project gone from asq's sidebar (`--every-project --follow`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct FleetLsRemoved {
    /// The project, by its id alone.
    pub project: RemovedProject,
    /// Its codename as last printed, when it had one.
    pub codename: Option<String>,
    /// `true`.
    pub removed: True,
}

/// A removed project's id.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct RemovedProject {
    /// Its id.
    #[schemars(length(min = 1))]
    pub id: String,
}

/// The line after `--every-project --follow`'s start batch: every project is said.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct FleetLsSynced {
    /// `true`.
    pub synced: True,
    /// How many projects the start batch said.
    pub projects: u32,
}

/// One fleet agent and its live state.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct FleetRow {
    /// The agent.
    pub agent: FleetAgent,
    /// Its live state (`working`, `waiting`, `exited`, …).
    pub state: String,
    /// More about its state, when there is more.
    pub detail: Option<String>,
    /// Its board session, when it has one.
    pub session: Option<TeamSessionRow>,
    /// The tmux session its pane is in, while it runs.
    pub tmux_session: Option<String>,
    /// The tmux socket it was found on, while it runs.
    pub socket_at: Option<String>,
    /// Whether it is held: started, waiting on its account's limit.
    pub held: bool,
    /// Whether it was spawned with Claude Code's Remote Control asked for.
    pub remote_control: bool,
    /// What a stop types into it.
    pub exit_command: Option<String>,
    /// The host it runs on, `tmux` or `rlxd`; absent or `null` is tmux, to a reader from
    /// before 0.11.0 (#88).
    #[serde(default)]
    pub host: Option<String>,
}

/// A fleet agent's row.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct FleetAgent {
    /// Its id: its `fleet_agent` row's, which each of its processes carries as
    /// `AISQUARE_FLEET_AGENT`, its stdio MCP servers too. A restart, resume or switch makes a
    /// new row under the same label, with a new id.
    #[schemars(length(min = 1))]
    pub id: String,
    /// Its label (`manager`, `coder-auth`).
    #[schemars(length(min = 1))]
    pub label: String,
    /// Its role.
    pub role: String,
    /// Its tmux pane: its handle on the tmux host; `null` for an rlxd agent (#88), whose
    /// handle is `pty_id`. The key is always there.
    pub pane_id: Option<String>,
    /// Its rlxd PTY: its handle on the rlxd host; `null` for a tmux agent (#88).
    #[serde(default)]
    pub pty_id: Option<String>,
    /// The tmux socket's name it runs on; `null` for an rlxd agent (#88).
    pub tmux_socket: Option<String>,
    /// The tmux socket's path, when rlx recorded one.
    pub socket_path: Option<String>,
    /// Its folder.
    pub cwd: String,
    /// Whether it runs in a worktree of its own.
    pub worktree: bool,
    /// The board task it is for, when it is for one.
    pub task_id: Option<String>,
    /// Its branch, when rlx recorded one.
    pub branch: Option<String>,
    /// Its persona's name, when it has one.
    pub persona: Option<String>,
    /// The account slot it runs on, when rlx chose one.
    pub account_slot: Option<u32>,
    /// Its exit status, once it has ended.
    pub exit_status: Option<i64>,
    /// When it started.
    #[schemars(extend("format" = "date-time"))]
    pub created_at: String,
    /// When it ended, once it has.
    #[schemars(extend("format" = "date-time"))]
    pub ended_at: Option<String>,
    /// When it was paused, while it is.
    #[schemars(extend("format" = "date-time"))]
    pub paused_at: Option<String>,
}

// --- upgrade --check ----------------------------------------------------------------------

/// `upgrade --check`'s data (7.8): today's keys, among them the 11 rlx.app reads, which are
/// required, and the daemons, runs in flight and live PTYs an upgrade reckons with (4.2).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct UpgradeCheckData {
    /// The rlx that runs.
    pub current: String,
    /// The newest release, when it could be read.
    pub latest: Option<String>,
    /// Whether it is newer than `current`; `null` when that can't be told.
    pub update_available: Option<bool>,
    /// The fleet agents that run, by label: the upgrade restarts none of them.
    pub live_agents: Vec<String>,
    /// Remote Control, when it is on.
    pub remote: Option<String>,
    /// The asq UIs that run on this home: the upgrade refuses while one does.
    pub asqs: Vec<String>,
    /// The `rlx launch` sessions holding the install's files (Windows): the same.
    pub launchers: Vec<String>,
    /// Another program's `rlx` or `relax` the reinstall would replace: the same.
    pub commands_taken: Vec<String>,
    /// rlx's non-UI processes (4.1).
    pub daemons: Vec<UpgradeDaemon>,
    /// rlxd's runs in flight.
    pub runs_in_flight: Vec<RunInFlight>,
    /// rlxd's live PTYs.
    pub ptys: Vec<LivePty>,
    /// The version it upgrades to: a pin, or `latest`.
    #[serde(default)]
    pub target: Option<String>,
    /// How this install upgrades (`uv-tool`, `pipx`, …).
    #[serde(default)]
    pub route: Option<String>,
    /// Whether `rlx upgrade` can run it here.
    #[serde(default)]
    pub runnable: Option<bool>,
    /// Why not, when it can't.
    #[serde(default)]
    pub reason: Option<String>,
    /// The command that upgrades this install.
    #[serde(default)]
    pub command: Option<String>,
    /// Why rlxd's runs and PTYs are not known, when they are not.
    #[serde(default)]
    pub rlxd_error: Option<String>,
    /// The version this host's rlxd says it is, when it answers.
    #[serde(default)]
    pub rlxd_version: Option<String>,
    /// Whether that rlxd is behind the rlx that runs.
    #[serde(default)]
    pub rlxd_version_mismatch: Option<bool>,
}

/// One of rlx's non-UI processes, as the upgrade counts it (4.1).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct UpgradeDaemon {
    /// Its record's id.
    pub id: String,
    /// What it is (`rlxd`, `watch`, …).
    pub kind: String,
    /// Its process id; `null` for a record this release can't read.
    pub pid: Option<u32>,
    /// Whether this release could read its record.
    pub readable: bool,
}

/// One of rlxd's runs in flight.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct RunInFlight {
    /// The run's id.
    pub run_id: Option<String>,
    /// Its kind (`task`, `watch`, …).
    pub kind: Option<String>,
    /// Its state.
    pub state: Option<String>,
    /// The job that started it, when one did.
    pub job_id: Option<String>,
}

/// One of rlxd's live PTYs.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, JsonSchema)]
pub struct LivePty {
    /// The PTY's id.
    pub pty_id: Option<String>,
    /// Its label, when it has one.
    pub label: Option<String>,
    /// Its process id.
    pub pid: Option<u32>,
    /// Its command line.
    pub argv: Option<Vec<String>>,
}
