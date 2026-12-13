//! The user's connectors (handoff 0.11.0, 2.4, 5.3's listing, 5.5 and 7.7): the MCP
//! servers Claude Code's `system/init` lists, the claude.ai connectors among them, with
//! their status and the tools it mounted.
//!
//! - **The cache.** Each `system/init` rlxd takes as the truth of a run updates it: an
//!   ungated run's, a gated run's once its connectors are confirmed, the last try's of a
//!   gated run that failed, and a one-turn refresh's. A gated try's `system/init` that is
//!   not confirmed and is followed by another try changes nothing, so a connector warming
//!   up is no change. A run with mount `no_tools` lists none (`--strict-mcp-config`) and
//!   is not read, and no `system/init` that lists no server at all empties the cache: a
//!   Claude Code that loaded none says so too (E9's stdin at EOF). The cache is kept in
//!   `<home>/rlxd/connectors.json` (0600), written whole ([`crate::durable::write`])
//!   before any change is published, so a restarted rlxd lists what it listed.
//! - **Events** (topic `connector`): `connector.added` and `connector.removed`, and
//!   `connector.changed {id, status, previous_status}` once for each real change. A
//!   change that leaves a connector `connected` is also told to the runner
//!   ([`Connectors::on_connected`]), which clears a run's `needs_you {reason: "auth"}`
//!   once each connector it named is back.
//! - **`connectors.list`** gives the cache: `from: "init"`, `model_turns: 0`.
//! - **The listing.** Each account's latest listing with no model turn (`mcp_status`,
//!   capability `connectors.no_turn`) is kept apart from its entry, which every read
//!   replaces: the read-only hints the tool-call gate takes for a tool when a run's own
//!   `system/init` carries none (hub #2718, ruled in #4436), for that run's account alone.
//!   Its staleness rule is [`Listing`]'s.
//! - **`connectors.login {id}`** runs `claude mcp login <id>` in an rlxd PTY and reports
//!   its steps as `connector.login.*` events. Only an `https://` URL is passed on, and no
//!   URL's query, which holds the login's secrets, is ever in rlxd's log. It starts the
//!   `claude` the app's environment resolved to, with that environment, as a run does
//!   (4.3). The URL with its OAuth state is a live credential, so only `app`, `cli` and
//!   `tui` get the login's events and its PTY (hub #4416), as only they may log in: the
//!   events are published for [`Audience::LOCAL`] and the PTY is a sign-in's
//!   ([`Host::spawn_sign_in`]). `connector.added`, `removed` and `changed` reach every
//!   subscriber.

use std::collections::{BTreeMap, HashMap};
use std::ffi::OsString;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};
use std::time::{Duration, Instant};

use rlxd_client::Home;
use rlxd_proto::{
    AccountConnectors, Connector, ConnectorChanged, ConnectorId, ConnectorIdentity,
    ConnectorLoginDone, ConnectorLoginError, ConnectorLoginOpenUrl, ConnectorLoginWaiting,
    ConnectorState, ConnectorTool, ConnectorsList, ConnectorsLoginData, DEFAULT_ACCOUNT, ErrorBody,
    ListedFrom, LoginErrorCode, McpServer, PtyKillParams, PtyScreenParams, PtySpawnParams,
    capabilities, codes, connector_types, topics,
};
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::bus::{Audience, Bus};
use crate::env::Env;
use crate::log::{info, warning};
use crate::pty::Host;
use crate::secrets::Unavailable;
use crate::{clock, durable};

/// The cache's file, under `<home>/rlxd/`.
const FILE: &str = "connectors.json";

/// What a login's events' types begin with: each goes to [`Audience::LOCAL`] alone.
const LOGIN_EVENTS: &str = "connector.login.";

/// How long a login may print nothing to open before it is ended `no_url`.
const URL_WAIT: Duration = Duration::from_secs(60);

/// How long a login may take in all before it is ended `timed_out`: the user has the
/// browser to go through.
const LOGIN_WAIT: Duration = Duration::from_secs(300);

/// How often a login's screen is read.
const LOGIN_POLL: Duration = Duration::from_millis(100);

/// The width of a login's PTY, the widest there is, so its URL is on one line.
const LOGIN_COLS: u16 = rlxd_proto::MAX_PTY_SIZE;

/// How long a gated run's try waits on route 1 for its connectors to be connected, and
/// settles before its prompt on route 2 (5.5).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct GateTimes {
    /// `connector_wait_s`: route 1's wait, 10 s.
    pub wait: Duration,
    /// `connector_settle_s`: route 2's settle, 5 s.
    pub settle: Duration,
}

impl Default for GateTimes {
    fn default() -> Self {
        Self {
            wait: Duration::from_secs(10),
            settle: Duration::from_secs(5),
        }
    }
}

/// What a login or call ran on, to file what it found under (4.3).
#[derive(Clone, Copy, Debug)]
pub enum RanOn<'a> {
    /// The `CLAUDE_CONFIG_DIR` its own snapshot of the app's values gave (`None`: rlxd's
    /// own): the account a run's init on that home is filed under
    /// ([`Connectors::slot_of_home`]).
    Home(Option<&'a str>),
    /// An account's own read (an identity read): that account, when rlx knows it.
    Account(u32),
}

/// Told an account's slot and every connector it holds `connected`, after a change left
/// one so.
pub type OnConnected = Box<dyn Fn(u32, &[String]) + Send + Sync>;

/// One Claude Code account rlx knows: its slot, and the environment Claude Code runs on
/// there. The brain says which there are (`accounts`); with no brain, only the default.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Account {
    /// Its rlx slot: [`DEFAULT_ACCOUNT`] for the plain `claude` on rlxd's own environment.
    pub slot: u32,
    /// Its alias in rlx.
    #[serde(default)]
    pub label: Option<String>,
    /// Its `CLAUDE_CONFIG_DIR`. Never set for the default account, which runs on rlxd's
    /// own environment as it is: pointing the variable at `~/.claude` is not the same.
    #[serde(default)]
    pub config_dir: Option<PathBuf>,
    /// Its `CLAUDE_CODE_TMPDIR`, which goes with `config_dir`.
    #[serde(default)]
    pub tmp_dir: Option<PathBuf>,
    /// Its `CLAUDE_SECURESTORAGE_CONFIG_DIR`, which picks the Keychain login Claude Code
    /// reads: a seam the brain fills once rlx pins one for the account (0.10.2's
    /// `keychain_pin`). Without it, a read of the account has none, and Claude Code keys
    /// on its `CLAUDE_CONFIG_DIR`. Never set for the default account.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub secure_storage_dir: Option<PathBuf>,
    /// An opaque mark of who is signed in there: another one is another sign-in.
    #[serde(default)]
    pub login: Option<String>,
}

impl Account {
    /// The default account, slot 1: rlxd's own environment.
    pub fn default_one() -> Self {
        Self {
            slot: DEFAULT_ACCOUNT,
            label: None,
            config_dir: None,
            tmp_dir: None,
            secure_storage_dir: None,
            login: None,
        }
    }

    /// What Claude Code's environment adds for this account: a managed one's two homes,
    /// and its `CLAUDE_SECURESTORAGE_CONFIG_DIR` when rlx gave one, or nothing for the
    /// default account.
    pub fn env(&self) -> Vec<(OsString, OsString)> {
        let mut env = Vec::new();
        if self.slot == DEFAULT_ACCOUNT {
            return env;
        }
        if let Some(dir) = &self.config_dir {
            env.push(("CLAUDE_CONFIG_DIR".into(), dir.clone().into_os_string()));
        }
        if let Some(dir) = &self.tmp_dir {
            env.push(("CLAUDE_CODE_TMPDIR".into(), dir.clone().into_os_string()));
        }
        if let Some(dir) = &self.secure_storage_dir {
            env.push((SECURE_STORAGE.into(), dir.clone().into_os_string()));
        }
        env
    }

    /// Whether rlxd knows both of this account's homes, as a read on its own needs: always
    /// for the default account; for a managed one, its `CLAUDE_CONFIG_DIR` and its
    /// `CLAUDE_CODE_TMPDIR` alike, so a read never mixes one account's home with another's.
    pub fn homes_known(&self) -> bool {
        self.slot == DEFAULT_ACCOUNT || (self.config_dir.is_some() && self.tmp_dir.is_some())
    }

    /// What Claude Code's environment takes away for this account: for the default one,
    /// both homes, as rlxd itself may run under a managed slot's; for every account,
    /// `CLAUDE_SECURESTORAGE_CONFIG_DIR`, which would read another account's Keychain
    /// login, unless rlx gave a managed one its own ([`Account::env`]).
    pub fn unset(&self) -> Vec<OsString> {
        if self.slot == DEFAULT_ACCOUNT {
            return vec![
                "CLAUDE_CONFIG_DIR".into(),
                "CLAUDE_CODE_TMPDIR".into(),
                SECURE_STORAGE.into(),
            ];
        }
        if self.secure_storage_dir.is_some() {
            return Vec::new();
        }
        vec![SECURE_STORAGE.into()]
    }

    /// Whether `self` is signed in as someone else than when `entry` was read: its
    /// connectors are to be read again.
    fn signed_in_again(&self, entry: &Entry) -> bool {
        self.login != entry.login
    }
}

/// The variable that picks which Keychain login Claude Code reads.
const SECURE_STORAGE: &str = "CLAUDE_SECURESTORAGE_CONFIG_DIR";

/// `dir`, resolved, or as it is when it can't be.
fn canonical(dir: &std::path::Path) -> PathBuf {
    std::fs::canonicalize(dir).unwrap_or_else(|_| dir.to_path_buf())
}

/// The `CLAUDE_CONFIG_DIR` a run runs on, resolved: `app`'s, the app's value, when it is
/// one, as the run's Claude Code gets it (4.3), else rlxd's own (`rlxd`, resolved already).
fn runs_home(app: Option<&str>, rlxd: Option<&std::path::Path>) -> Option<PathBuf> {
    app.filter(|dir| !dir.is_empty())
        .map(|dir| canonical(std::path::Path::new(dir)))
        .or_else(|| rlxd.map(std::path::Path::to_path_buf))
}

/// Which account rlxd's own runs use, as they run on their `CLAUDE_CONFIG_DIR`: the app's
/// when it set one (4.3), else rlxd's own.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Runs {
    /// The runs' environment names a `CLAUDE_CONFIG_DIR`, and rlx hasn't yet said which
    /// accounts there are: a run's init is held until it has.
    Waiting,
    /// This slot's.
    Slot(u32),
    /// No account rlx knows: rlxd's `CLAUDE_CONFIG_DIR` is none of theirs. A run's init
    /// is filed nowhere, never under a guess.
    Nowhere,
}

impl Runs {
    fn slot(self) -> Option<u32> {
        match self {
            Self::Slot(slot) => Some(slot),
            Self::Waiting | Self::Nowhere => None,
        }
    }
}

/// Which account rlxd's own runs use: the plain one when their environment names no
/// `CLAUDE_CONFIG_DIR` (`own`, resolved: the app's, else rlxd's own); else, once rlx has said which accounts there
/// are or couldn't (`told`), the one whose resolved `CLAUDE_CONFIG_DIR` it is. While no
/// brain has ever listed the accounts (`listed`, kept in the file across restarts), rlx
/// knows the plain account alone, so it is the plain one's, as before accounts; once one
/// has, a home that is none of them is filed nowhere. Resolves each home: never under
/// the cache's lock.
fn runs_of(
    own: Option<&std::path::Path>,
    accounts: &BTreeMap<u32, Account>,
    told: bool,
    listed: bool,
) -> Runs {
    let Some(own) = own else {
        return Runs::Slot(DEFAULT_ACCOUNT);
    };
    if !told {
        return Runs::Waiting;
    }
    let managed = accounts.values().find(|account| {
        account.slot != DEFAULT_ACCOUNT
            && account
                .config_dir
                .as_deref()
                .is_some_and(|dir| canonical(dir) == own)
    });
    match managed {
        Some(account) => Runs::Slot(account.slot),
        None if !listed => Runs::Slot(DEFAULT_ACCOUNT),
        None => Runs::Nowhere,
    }
}

/// Logs that a run's `system/init` is filed under no account.
fn filed_nowhere() {
    info!(
        "connectors: a run's connectors are filed under no account: its CLAUDE_CONFIG_DIR is \
         no account rlx knows"
    );
}

/// What a run's `system/init` listed, kept until rlx says which account it belongs to.
#[derive(Clone, Debug, Default)]
struct Seen {
    servers: Vec<McpServer>,
    sources: HashMap<String, String>,
    tools: Vec<String>,
    hints: HashMap<String, bool>,
}

impl Seen {
    fn of(init: Observed<'_>) -> Self {
        Self {
            servers: init.servers.to_vec(),
            sources: init.sources.clone(),
            tools: init.tools.to_vec(),
            hints: init.hints.clone(),
        }
    }

    fn observed(&self) -> Observed<'_> {
        Observed {
            servers: &self.servers,
            sources: &self.sources,
            tools: &self.tools,
            hints: &self.hints,
        }
    }
}

/// What the file holds: each account's entry, by slot.
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
struct Saved {
    accounts: BTreeMap<u32, Entry>,
    /// Whether a brain has ever listed the accounts ([`runs_of`]).
    #[serde(default)]
    listed: bool,
}

/// One account's connectors, as rlxd last read them.
///
/// It keeps the account's home and login mark as the brain gave them: the cache is keyed
/// by each account's home, and a new mark is a new sign-in to read at once. They are
/// rlxd's own, in its 0600 file, and never on the wire, in an event or in rlxd's log.
#[derive(Clone, Debug, Serialize, Deserialize)]
struct Entry {
    #[serde(default)]
    label: Option<String>,
    /// The account's home and sign-in when they were read ([`Account`]).
    #[serde(default)]
    config_dir: Option<PathBuf>,
    #[serde(default)]
    tmp_dir: Option<PathBuf>,
    #[serde(default)]
    login: Option<String>,
    /// When they were last read.
    as_of: Option<String>,
    /// When a read of them was last tried, whether it succeeded or failed: what the
    /// background ages them by.
    #[serde(default)]
    tried_at: Option<String>,
    #[serde(default = "from_init")]
    from: ListedFrom,
    /// Why the latest refresh failed.
    #[serde(default)]
    error: Option<ErrorBody>,
    /// The connectors, by `id`.
    connectors: Vec<Connector>,
    /// The account's latest listing with no model turn, as far as it still holds.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    listing: Option<Listing>,
}

impl Default for Entry {
    fn default() -> Self {
        Self {
            label: None,
            config_dir: None,
            tmp_dir: None,
            login: None,
            as_of: None,
            tried_at: None,
            from: ListedFrom::Init,
            error: None,
            connectors: Vec::new(),
            listing: None,
        }
    }
}

/// An account's latest listing with no model turn (`mcp_status`), kept apart from its
/// entry, which every read replaces (a run's `system/init` too, whose tools carry no
/// annotations): the read-only hints the tool-call gate takes for a tool of a run on that
/// account when the run's init carries none (hub #2718, ruled in #4436).
///
/// **The staleness rule:** a server's entries hold until that server is listed again.
/// - The account's next listing replaces this one whole. A tool it lacks has no entry,
///   and nothing of an older listing is kept.
/// - A later `system/init` of the account that lists servers, but not this one, or lists
///   it `connected` with another set of tools, drops its entries until the next listing:
///   the server went, or changed. One that shows it `pending`, `needs-auth` or `failed`
///   lists none of its tools, and leaves them.
/// - A `connectors.call`'s own `mcp_status` of the account that shows it `connected`
///   with other tools, or other hints, drops them too ([`Connectors::relisted`]). It
///   never adds any.
/// - Another sign-in (another login mark) drops the whole listing, as it forgets who the
///   account was.
/// - The gate takes an entry only while the run's own init lists that server, from the
///   same source, with exactly its tools ([`Connectors::listing_hint`]).
///
/// There is no age bound: an entry is as good as its server's tools are unchanged, and
/// the background lists each account again daily.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
struct Listing {
    /// When it was read.
    as_of: String,
    /// The login mark it was read under.
    #[serde(default)]
    login: Option<String>,
    /// Each server it listed `connected`, by name.
    servers: BTreeMap<String, ListedServer>,
}

/// One server of a [`Listing`].
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
struct ListedServer {
    /// Its `source`, where the listing carried one: `claudeai` for a claude.ai connector.
    #[serde(default)]
    source: Option<String>,
    /// Its tools as Claude Code names them, each with its `readOnlyHint`: `true`, or
    /// `null` (`mcp_status` gives no other value).
    tools: BTreeMap<String, Option<bool>>,
}

/// What one `mcp_status` listed, server by server: each `connected` server's own tools,
/// as Claude Code names them, each with its own row's `readOnly`, never another row's.
/// A tool whose name fits two listed servers (as Claude Code writes their names: a local
/// `claude_ai_Slack` beside the connector `claude.ai Slack`, or one named
/// `claude_ai_Slack__x`) is left out, so it has no hint: a write. A server named twice is
/// left out whole. What a [`Listing`] is made of, and what a `connectors.call`'s own
/// `mcp_status` is compared with ([`Connectors::relisted`]).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ListedRows {
    servers: BTreeMap<String, ListedServer>,
}

impl ListedRows {
    /// `mcp_status`'s `rows`, each `{name, status, source?, tools: [{name, annotations}]}`.
    pub fn of(rows: &[Value]) -> Self {
        let prefixes = prefixes_of(rows);
        let mut named: HashMap<&str, usize> = HashMap::new();
        for row in rows {
            if let Some(name) = row["name"].as_str() {
                *named.entry(name).or_default() += 1;
            }
        }
        let mut servers = BTreeMap::new();
        for row in rows {
            let Some(name) = row["name"].as_str() else {
                continue;
            };
            if row["status"] != "connected"
                || named.get(name) != Some(&1)
                || rlxd_proto::check_connector_id("id", name).is_err()
            {
                continue;
            }
            let prefix = tool_prefix(name);
            let tools = row["tools"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|tool| {
                    let own = tool["name"].as_str().filter(|n| !n.is_empty())?;
                    let full = format!("{prefix}{own}");
                    if fits_more_than_one(&full, &prefixes) {
                        return None;
                    }
                    let hint = (tool["annotations"]["readOnly"] == true).then_some(true);
                    Some((full, hint))
                })
                .collect();
            let listed = ListedServer {
                source: row["source"].as_str().map(str::to_owned),
                tools,
            };
            servers.insert(name.to_owned(), listed);
        }
        Self { servers }
    }
}

impl Listing {
    /// What a listing with no model turn listed (`rows`), read under the sign-in `login`
    /// at `at`.
    fn of(rows: &ListedRows, at: String, login: Option<String>) -> Self {
        Self {
            as_of: at,
            login,
            servers: rows.servers.clone(),
        }
    }

    /// Drops each server's entries that `seen`, a later `system/init` of the account,
    /// lists otherwise ([`Listing`]'s rule): gone from it (an init lists them all), or
    /// `connected` with another set of tools. Whether any went.
    fn relist_init(&mut self, seen: &Observed<'_>) -> bool {
        if seen.servers.is_empty() {
            // It can't be told from a Claude Code that loaded no server.
            return false;
        }
        let before = self.servers.len();
        self.servers.retain(|name, listed| {
            let Some(server) = seen.servers.iter().find(|s| &s.name == name) else {
                return false;
            };
            ConnectorState::of(&server.status) != ConnectorState::Connected
                || tools_of(name, seen).keys().eq(listed.tools.keys())
        });
        self.servers.len() != before
    }

    /// Drops each server's entries that `rows`, a `connectors.call`'s own `mcp_status` of
    /// the account, shows `connected` otherwise: another source, other tools or other
    /// hints. A server it doesn't show connected stays (the call waited for its own
    /// connector alone), and nothing is added. Whether any went.
    fn relist_call(&mut self, rows: &ListedRows) -> bool {
        let before = self.servers.len();
        self.servers
            .retain(|name, listed| rows.servers.get(name).is_none_or(|now| now == listed));
        self.servers.len() != before
    }
}

/// The tools of the server `name` in `read`, each with its hint where `read` carried one:
/// those Claude Code names with its prefix ([`tool_prefix`]).
fn tools_of(name: &str, read: &Observed<'_>) -> BTreeMap<String, Option<bool>> {
    let prefix = tool_prefix(name);
    read.tools
        .iter()
        .filter(|tool| tool.starts_with(&prefix))
        .map(|tool| (tool.clone(), read.hints.get(tool).copied()))
        .collect()
}

fn from_init() -> ListedFrom {
    ListedFrom::Init
}

/// The file before rlxd kept accounts apart: the default account's alone.
#[derive(Deserialize)]
struct SavedV1 {
    as_of: Option<String>,
    connectors: Vec<Connector>,
}

impl Saved {
    /// The file's text as a cache: either version.
    fn read(text: &str) -> serde_json::Result<Self> {
        let value: Value = serde_json::from_str(text)?;
        if value.get("accounts").is_some() {
            return serde_json::from_value(value);
        }
        let old: SavedV1 = serde_json::from_value(value)?;
        let entry = Entry {
            as_of: old.as_of,
            connectors: old.connectors,
            ..Entry::default()
        };
        Ok(Self {
            accounts: BTreeMap::from([(DEFAULT_ACCOUNT, entry)]),
            listed: false,
        })
    }

    fn entry(&mut self, slot: u32) -> &mut Entry {
        self.accounts.entry(slot).or_default()
    }
}

impl Entry {
    /// Keeps `account`'s label, homes and mark, as rlx gave them, with what was read.
    fn keep(&mut self, account: &Account) {
        if account.signed_in_again(self) {
            self.forget_sign_in();
        }
        self.label.clone_from(&account.label);
        self.config_dir.clone_from(&account.config_dir);
        self.tmp_dir.clone_from(&account.tmp_dir);
        self.login.clone_from(&account.login);
    }

    /// Forgets who the account was on each connector: another sign-in may be another
    /// workspace's.
    fn forget_identities(&mut self) {
        for connector in &mut self.connectors {
            connector.identity = None;
        }
    }

    /// Forgets what was read under the account's last sign-in that another may not share:
    /// who it was on each connector, and its listing. Whether anything was forgotten.
    fn forget_sign_in(&mut self) -> bool {
        let known = self.connectors.iter().any(|c| c.identity.is_some()) || self.listing.is_some();
        self.forget_identities();
        self.listing = None;
        known
    }
}

/// What a read of one account's connectors found ([`Connectors::observe_on`]).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Read<'a> {
    /// A `system/init`: a run's, or a one-turn probe's.
    Init,
    /// A listing with no model turn (`mcp_status`), its rows server by server: the
    /// account's [`Listing`] is made of them.
    Listing(&'a ListedRows),
}

/// The home's connectors, for each account.
pub struct Connectors {
    home: Home,
    bus: Arc<Bus>,
    cache: Mutex<Saved>,
    /// The accounts rlx knows, by slot: the default one at least. Lock order: the
    /// cache's, then this; never this, then the cache's.
    accounts: Mutex<BTreeMap<u32, Account>>,
    /// rlxd's own `CLAUDE_CONFIG_DIR`, resolved once, when its environment names one.
    rlxd_dir: Option<PathBuf>,
    /// Whether rlx has said which accounts there are, or couldn't.
    told: AtomicBool,
    /// Held while an account is worked out for the runs or for a run's init and taken, so
    /// that never crosses a change to the accounts.
    settling: Mutex<()>,
    /// Which account rlxd's runs use now: what a run, call or login started now runs on,
    /// the plain one when their environment names no `CLAUDE_CONFIG_DIR` (the app's when
    /// it set one, 4.3, else rlxd's own), else the one whose resolved `CLAUDE_CONFIG_DIR`
    /// it is.
    runs: Mutex<Runs>,
    /// The latest run's `system/init` that came before rlx said which accounts there are,
    /// with the resolved home its attempt ran on: filed by that home once rlx has said.
    held: Mutex<Option<(Seen, Option<PathBuf>)>>,
    /// Whether this Claude Code reports connector states before the first message (5.5,
    /// route 1): the capability `connectors.gate_before_turn`.
    route_1: bool,
    /// Whether this rlxd makes `connectors.call` (capability `connectors.call`, 5.3): off
    /// until the owner-run probe confirms Claude Code's route.
    call_route: bool,
    /// Whether this rlxd reads the connectors with no model turn (capability
    /// `connectors.no_turn`, `mcp_status`): off until the owner-run probe confirms it.
    no_turn: bool,
    gate: GateTimes,
    /// The logins running, by connector: their `login_id`s.
    logins: Mutex<HashMap<String, String>>,
    /// Who is told when a change leaves a connector `connected`: the runner.
    on_connected: OnceLock<OnConnected>,
    /// The app's environment (4.3): a login's `claude` and the environment it gets.
    env: Arc<Env>,
    /// Each account's [`Listing`], by slot, as the cache holds it: what the tool-call gate
    /// reads, under a run's lock, so it never waits on the cache's (held across its file's
    /// fsync). Lock order: the cache's, then this.
    listings: Mutex<HashMap<u32, Arc<Listing>>>,
}

impl Connectors {
    /// The connectors of `home`, as its file last held them, their events published on
    /// `bus`. A login starts the `claude` `env` resolved to, with its values, as do the
    /// connectors' reads, on each account's environment.
    pub fn new(home: Home, bus: Arc<Bus>, env: Arc<Env>) -> Arc<Self> {
        // rlxd's own, as a child gets it (none, as the allowlist is ruled): `child_env`.
        let own_dir = crate::child_env::kept("CLAUDE_CONFIG_DIR")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from);
        Self::with_own_dir(home, bus, env, own_dir.as_deref())
    }

    /// [`Connectors::new`], rlxd's own `CLAUDE_CONFIG_DIR` being `own_dir`.
    fn with_own_dir(
        home: Home,
        bus: Arc<Bus>,
        env: Arc<Env>,
        own_dir: Option<&std::path::Path>,
    ) -> Arc<Self> {
        let path = home.rlxd_dir().join(FILE);
        let saved = match std::fs::read_to_string(&path) {
            Ok(text) => Saved::read(&text).unwrap_or_else(|e| {
                warning!(
                    "connectors: {} is not valid ({e}); the list starts empty",
                    path.display()
                );
                Saved::default()
            }),
            Err(_) => Saved::default(),
        };
        // The accounts the file holds are known until the brain says otherwise, each as
        // the brain gave it.
        let mut accounts = BTreeMap::from([(DEFAULT_ACCOUNT, Account::default_one())]);
        for (slot, entry) in &saved.accounts {
            let account = Account {
                slot: *slot,
                label: entry.label.clone(),
                config_dir: entry.config_dir.clone(),
                tmp_dir: entry.tmp_dir.clone(),
                secure_storage_dir: None,
                login: entry.login.clone(),
            };
            accounts.insert(
                *slot,
                if *slot == DEFAULT_ACCOUNT {
                    Account {
                        label: account.label,
                        login: account.login,
                        ..Account::default_one()
                    }
                } else {
                    account
                },
            );
        }
        let rlxd_dir = own_dir.map(canonical);
        let runs_dir = runs_home(
            env.values().claude_config_dir.as_deref(),
            rlxd_dir.as_deref(),
        );
        let runs = runs_of(runs_dir.as_deref(), &accounts, false, saved.listed);
        let listings = Mutex::new(listings_of(&saved));
        Arc::new(Self {
            home,
            bus,
            cache: Mutex::new(saved),
            accounts: Mutex::new(accounts),
            rlxd_dir,
            told: AtomicBool::new(false),
            settling: Mutex::new(()),
            runs: Mutex::new(runs),
            held: Mutex::new(None),
            route_1: test_route_1(),
            call_route: test_call_route(),
            no_turn: test_no_turn(),
            gate: GateTimes::default(),
            logins: Mutex::new(HashMap::new()),
            on_connected: OnceLock::new(),
            env,
            listings,
        })
    }

    /// Has `told` called, with no lock of the cache's held, with every connector the
    /// default account holds `connected` each time a change leaves one so. The first
    /// caller's stands.
    pub fn on_connected(&self, told: OnConnected) {
        if self.on_connected.set(told).is_err() {
            warning!("connectors: a second on_connected is not taken");
        }
    }

    /// Tells [`Connectors::on_connected`]'s callee who is connected now.
    fn tell_connected(&self, slot: u32, connected: &[String]) {
        if let Some(told) = self.on_connected.get() {
            told(slot, connected);
        }
    }

    /// The account a run, call or login ran on, whose attempt started with `home`, the
    /// `CLAUDE_CONFIG_DIR` its snapshot of the app's values gave (`None`: rlxd's own), by
    /// the rules a run's init is filed by ([`Connectors::observe`]): `None` while rlx has
    /// yet to say which accounts there are, and when that home is none of theirs. What it
    /// found is filed there, or nowhere. Takes no lock of the runs'.
    /// The account `on` names: [`Connectors::slot_of_home`] for a start's home, or an
    /// account's own read's, when rlx knows it. `None`: what it found is filed nowhere.
    pub fn slot_of(&self, on: RanOn<'_>) -> Option<u32> {
        match on {
            RanOn::Home(home) => self.slot_of_home(home),
            RanOn::Account(slot) => self.known().contains_key(&slot).then_some(slot),
        }
    }

    pub fn slot_of_home(&self, home: Option<&str>) -> Option<u32> {
        let home = runs_home(home, self.rlxd_dir.as_deref());
        let known = self.known().clone();
        let listed = self.cache().listed;
        runs_of(
            home.as_deref(),
            &known,
            self.told.load(Ordering::SeqCst),
            listed,
        )
        .slot()
    }

    fn cache(&self) -> MutexGuard<'_, Saved> {
        self.cache.lock().unwrap_or_else(|p| p.into_inner())
    }

    fn known(&self) -> MutexGuard<'_, BTreeMap<u32, Account>> {
        self.accounts.lock().unwrap_or_else(|p| p.into_inner())
    }

    /// Whether a gated try waits for the states before its prompt (route 1).
    pub fn route_1(&self) -> bool {
        self.route_1
    }

    /// Whether this rlxd makes `connectors.call` (5.3).
    pub fn call_route(&self) -> bool {
        self.call_route
    }

    /// Whether this rlxd reads the connectors with no model turn (5.3).
    pub fn no_turn(&self) -> bool {
        self.no_turn
    }

    /// What the cache of the account a call runs on (`on`) says of `connector`'s `tool`:
    /// its `read_only_hint`, and what the read that gave it was (the account's latest: an
    /// init or a listing), or `None` when it doesn't list that tool of that connector, or
    /// that account is not known ([`Connectors::slot_of`]).
    pub fn read_only_hint(
        &self,
        connector: &str,
        tool: &str,
        on: RanOn<'_>,
    ) -> Option<(Option<bool>, ListedFrom)> {
        let slot = self.slot_of(on)?;
        let cache = self.cache();
        let entry = cache.accounts.get(&slot)?;
        entry
            .connectors
            .iter()
            .find(|c| c.id == connector)
            .and_then(|c| c.tools.iter().find(|t| t.name == tool))
            .map(|t| (t.read_only_hint, entry.from))
    }

    /// What the latest listing with no model turn of account `slot` says of `tool`, a tool
    /// of the server `server` (from `source`) whose tools a run's own `system/init` lists as
    /// `tools`: its `readOnlyHint` (`Some(None)`: listed with none), or `None` when that
    /// listing has no entry for it that holds ([`Listing`]'s rule): none read, that server
    /// not in it, from another source or with other tools than the init's. `None` too when
    /// this rlxd reads no listing (`connectors.no_turn` off): a listing another build kept
    /// is not taken. Another account's listing is never read. No I/O, and not the cache's
    /// lock: the gate asks under a run's.
    pub fn listing_hint(
        &self,
        slot: u32,
        server: &str,
        source: Option<&str>,
        tools: &std::collections::BTreeSet<String>,
        tool: &str,
    ) -> Option<Option<bool>> {
        if !self.no_turn {
            return None;
        }
        let listing = self
            .listings
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .get(&slot)
            .cloned()?;
        let listed = listing.servers.get(server)?;
        if listed.source.as_deref() != source || !listed.tools.keys().eq(tools.iter()) {
            return None;
        }
        listed.tools.get(tool).copied()
    }

    /// Takes what a `connectors.call` run's own `mcp_status` (`rows`) shows of the account
    /// it ran on (`on`) as that account's servers listed again: a listing entry it shows
    /// otherwise no longer holds ([`Listing`]'s rule). It adds none: it is the servers as
    /// far as the call waited.
    pub fn relisted(&self, rows: &ListedRows, on: RanOn<'_>) {
        let Some(slot) = self.slot_of(on) else {
            return;
        };
        let mut cache = self.cache();
        let dropped = cache
            .accounts
            .get_mut(&slot)
            .and_then(|entry| entry.listing.as_mut())
            .is_some_and(|listing| listing.relist_call(rows));
        if dropped {
            info!("connectors: a call listed account {slot}'s servers otherwise: their hints go");
            self.save(&cache);
        }
    }

    /// The gate's times.
    pub fn gate_times(&self) -> GateTimes {
        self.gate
    }

    /// The capabilities connectors add to `hello` and `status`.
    pub fn capabilities(&self) -> Vec<&'static str> {
        let mut named = Vec::new();
        if self.route_1 {
            named.push(capabilities::CONNECTORS_GATE_BEFORE_TURN);
        }
        if self.no_turn {
            named.push(capabilities::CONNECTORS_NO_TURN);
        }
        if self.call_route {
            named.push(capabilities::CONNECTORS_CALL);
        }
        named
    }

    /// The accounts rlx knows, by slot: the default one first.
    pub fn accounts(&self) -> Vec<Account> {
        self.known().values().cloned().collect()
    }

    /// The account of `slot`, when rlx knows it.
    pub fn account(&self, slot: u32) -> Option<Account> {
        self.known().get(&slot).cloned()
    }

    /// Each account rlx knows, as a run's route sees it (#15): whether rlxd knows both
    /// its homes, and its connectors as last read (`None` when they never were), each with
    /// its status and identity. Lock order: the cache's, then the accounts'.
    /// `None` too for an entry no read has filled.
    pub fn route_view(&self) -> Vec<crate::route::Seen> {
        let cache = self.cache();
        let known = self.known();
        known
            .values()
            .map(|account| crate::route::Seen {
                slot: account.slot,
                homes_known: account.homes_known(),
                // An entry no read has filled (a failed refresh's alone) was never read.
                connectors: cache
                    .accounts
                    .get(&account.slot)
                    .filter(|entry| entry.as_of.is_some())
                    .map(|entry| {
                        entry
                            .connectors
                            .iter()
                            .map(|c| crate::route::Held {
                                id: c.id.clone(),
                                state: c.status,
                                identity: c.identity.clone(),
                            })
                            .collect()
                    }),
            })
            .collect()
    }

    /// Whether rlx has yet to say which accounts there are while it matters: the runs'
    /// environment names a `CLAUDE_CONFIG_DIR`, or a run's init waits for it.
    pub fn runs_account_unknown(&self) -> bool {
        self.runs_now() == Runs::Waiting
            || self
                .held
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .is_some()
    }

    fn runs_now(&self) -> Runs {
        *self.runs.lock().unwrap_or_else(|p| p.into_inner())
    }

    /// Notes that rlx couldn't say which accounts there are: the accounts stay as they
    /// were, and rlxd's runs are filed by them from now on.
    pub fn unanswered(&self) {
        let _settling = self.settling.lock().unwrap_or_else(|p| p.into_inner());
        self.told.store(true, Ordering::SeqCst);
        let known = self.known().clone();
        let listed = self.cache().listed;
        let home = self.runs_home_now();
        self.settle_runs(runs_of(home.as_deref(), &known, true, listed));
    }

    /// The `CLAUDE_CONFIG_DIR` a run started now runs on, resolved: the app's when it set
    /// one (4.3), else rlxd's own.
    fn runs_home_now(&self) -> Option<PathBuf> {
        runs_home(
            self.env.values().claude_config_dir.as_deref(),
            self.rlxd_dir.as_deref(),
        )
    }

    /// Works out again which account rlxd's runs use now, after a change to the app's
    /// values: what a run, call or login started from now on runs on. A run's
    /// `system/init` is filed by the home its own attempt ran on ([`Connectors::observe`]),
    /// never by this. Resolves the home: never under the cache's lock.
    pub fn env_changed(&self) {
        let _settling = self.settling.lock().unwrap_or_else(|p| p.into_inner());
        let home = self.runs_home_now();
        let known = self.known().clone();
        let listed = self.cache().listed;
        let told = self.told.load(Ordering::SeqCst);
        *self.runs.lock().unwrap_or_else(|p| p.into_inner()) =
            runs_of(home.as_deref(), &known, told, listed);
    }

    /// Each change to the app's values from here on: what [`Connectors::env_changed`]
    /// follows.
    pub fn env_changes(&self) -> tokio::sync::watch::Receiver<rlxd_proto::EnvValues> {
        self.env.subscribe()
    }

    /// Takes `runs` as the runs' account now, and files the `system/init` held until rlx
    /// said which accounts there are, by the home its own attempt ran on: under the
    /// account whose home that is, or nowhere when it is no account rlx knows.
    fn settle_runs(&self, runs: Runs) {
        *self.runs.lock().unwrap_or_else(|p| p.into_inner()) = runs;
        if runs == Runs::Waiting {
            return;
        }
        let held = self.held.lock().unwrap_or_else(|p| p.into_inner()).take();
        let Some((seen, home)) = held else {
            return;
        };
        let known = self.known().clone();
        let listed = self.cache().listed;
        match runs_of(home.as_deref(), &known, true, listed) {
            Runs::Slot(slot) => match known.get(&slot) {
                Some(account) => self.observe_on(account, seen.observed(), Read::Init),
                None => filed_nowhere(),
            },
            Runs::Waiting | Runs::Nowhere => filed_nowhere(),
        }
    }

    /// Takes `listed` as the accounts rlx knows (the default one is always known), and
    /// gives those whose connectors are to be read at once: each new one, and each signed
    /// in as someone else since it was read (another mark). An account no longer listed
    /// is dropped from the cache, with `connector.removed` for each of its connectors.
    pub fn set_accounts(&self, listed: Vec<Account>) -> Vec<Account> {
        let _settling = self.settling.lock().unwrap_or_else(|p| p.into_inner());
        self.told.store(true, Ordering::SeqCst);
        let mut now = BTreeMap::from([(DEFAULT_ACCOUNT, Account::default_one())]);
        for account in listed {
            if account.slot == 0 {
                continue;
            }
            if account.slot == DEFAULT_ACCOUNT {
                // Its label only: it runs on rlxd's own environment.
                now.insert(
                    DEFAULT_ACCOUNT,
                    Account {
                        label: account.label,
                        login: account.login,
                        ..Account::default_one()
                    },
                );
                continue;
            }
            now.insert(account.slot, account);
        }
        // Each home resolved before the cache's lock is taken.
        let home = self.runs_home_now();
        let runs = runs_of(home.as_deref(), &now, true, true);
        let mut cache = self.cache();
        let mut changed = !cache.listed;
        cache.listed = true;
        let gone: Vec<u32> = cache
            .accounts
            .keys()
            .copied()
            .filter(|slot| !now.contains_key(slot))
            .collect();
        let mut removed = Vec::new();
        for slot in gone {
            info!("connectors: account {slot} is no longer known; its connectors are dropped");
            if let Some(entry) = cache.accounts.remove(&slot) {
                removed.extend(
                    entry
                        .connectors
                        .into_iter()
                        .map(|c| ConnectorId::new(c.id).on(slot)),
                );
            }
            changed = true;
        }
        let mut to_read = Vec::new();
        for account in now.values() {
            match cache.accounts.get_mut(&account.slot) {
                None => to_read.push(account.clone()),
                Some(entry) => {
                    if account.signed_in_again(entry) {
                        // Signed in as someone else: who it was, and its listing, are
                        // forgotten at once.
                        if entry.forget_sign_in() {
                            changed = true;
                        }
                        to_read.push(account.clone());
                    }
                    if entry.label != account.label {
                        entry.label.clone_from(&account.label);
                        changed = true;
                    }
                }
            }
        }
        if changed {
            self.save(&cache);
        }
        for gone in removed {
            self.publish(connector_types::REMOVED, json_of(&gone));
        }
        // The accounts rlx knows change under the cache's lock, as its forgets do: a
        // set_identity, which reads them under that lock too, sees both or neither.
        *self.known() = now;
        drop(cache);
        self.settle_runs(runs);
        to_read
    }

    /// The accounts whose connectors a read last tried longer than `age` ago (whether it
    /// succeeded or failed), or never.
    pub fn stale(&self, age: Duration) -> Vec<Account> {
        let accounts = self.accounts();
        let cache = self.cache();
        accounts
            .into_iter()
            .filter(|account| {
                let read = cache
                    .accounts
                    .get(&account.slot)
                    .and_then(|entry| entry.tried_at.as_deref().or(entry.as_of.as_deref()))
                    .and_then(clock::parse);
                read.is_none_or(|read| clock::since(read) > age)
            })
            .collect()
    }

    /// `connectors.list`: the plain account's connectors (slot 1's), and every account's
    /// (or `only`'s), having made `model_turns`.
    pub fn list(&self, model_turns: u32, only: Option<u32>) -> ConnectorsList {
        let accounts = self.accounts();
        let cache = self.cache();
        let default = cache.accounts.get(&DEFAULT_ACCOUNT);
        let listed = accounts
            .iter()
            .filter(|account| only.is_none_or(|slot| slot == account.slot))
            .map(|account| {
                let entry = cache.accounts.get(&account.slot);
                AccountConnectors::new(
                    account.slot,
                    entry.map(|e| e.connectors.clone()).unwrap_or_default(),
                    entry.and_then(|e| e.as_of.clone()),
                    entry.map_or(ListedFrom::Init, |e| e.from),
                )
                .with_label(account.label.clone())
                .with_error(entry.and_then(|e| e.error.clone()))
            })
            .collect();
        ConnectorsList::new(
            default.map(|e| e.connectors.clone()).unwrap_or_default(),
            default.and_then(|e| e.as_of.clone()),
            default.map_or(ListedFrom::Init, |e| e.from),
            model_turns,
        )
        .with_accounts(listed)
    }

    /// Takes a run's `system/init` as the connectors now of the account its attempt ran on
    /// ([`Connectors::observe_on`]), as rlx knows that account: the one whose resolved
    /// `CLAUDE_CONFIG_DIR` is `home`'s, the plain account when it names none, and none
    /// when no account has that home. `home` is the `CLAUDE_CONFIG_DIR` the app's values
    /// gave that attempt when it started, `None` when they gave none: then it ran on
    /// rlxd's own. Never the runs' home now, which an `env.set` may have changed since.
    /// Until rlx has said which accounts there are, the latest such init is held with its
    /// home, and filed by it then.
    pub fn observe(&self, init: Observed<'_>, home: Option<&str>) {
        let home = runs_home(home, self.rlxd_dir.as_deref());
        let account = {
            let _settling = self.settling.lock().unwrap_or_else(|p| p.into_inner());
            let known = self.known().clone();
            let listed = self.cache().listed;
            match runs_of(
                home.as_deref(),
                &known,
                self.told.load(Ordering::SeqCst),
                listed,
            ) {
                Runs::Waiting => {
                    info!("connectors: a run's connectors wait for rlx to say which account it is");
                    *self.held.lock().unwrap_or_else(|p| p.into_inner()) =
                        Some((Seen::of(init), home));
                    return;
                }
                Runs::Slot(slot) => known.get(&slot).cloned(),
                Runs::Nowhere => None,
            }
        };
        match account {
            Some(account) => self.observe_on(&account, init, Read::Init),
            None => filed_nowhere(),
        }
    }

    /// Takes a run's `system/init` as the connectors now of the account it ran on (`on`):
    /// by its attempt's home ([`Connectors::observe`]), or, for a run pinned or routed to
    /// an account (#15), that account's, when rlx still knows it; nowhere else.
    pub fn observe_ran(&self, init: Observed<'_>, on: RanOn<'_>) {
        match on {
            RanOn::Home(home) => self.observe(init, home),
            RanOn::Account(slot) => match self.account(slot) {
                Some(account) => self.observe_on(&account, init, Read::Init),
                None => filed_nowhere(),
            },
        }
    }

    /// Takes what was read of `account`'s connectors (`read`) as its connectors now: its
    /// `servers`, with each one's `source` where it carried one (`sources`), and the
    /// `tools` it mounted, with each tool's `readOnlyHint` where it carried one (`hints`).
    /// The account's entry and the file are replaced, then each change is published. A
    /// read that lists no server changes nothing in an entry that holds some.
    /// `account` is as rlx knows it: its home and mark are kept with the entry.
    pub fn observe_on(&self, account: &Account, init: Observed<'_>, read: Read<'_>) {
        let seen = init;
        let Observed {
            servers,
            sources,
            tools,
            hints,
        } = init;
        let slot = account.slot;
        let at = clock::now();
        let mut now: BTreeMap<String, Connector> = BTreeMap::new();
        for server in servers {
            if now.contains_key(&server.name)
                || rlxd_proto::check_connector_id("id", &server.name).is_err()
            {
                continue;
            }
            let prefix = tool_prefix(&server.name);
            let mounted = tools
                .iter()
                .filter(|tool| tool.starts_with(&prefix))
                .map(|tool| ConnectorTool::new(tool.clone(), hints.get(tool).copied()))
                .collect();
            let connector = Connector::new(
                server.name.clone(),
                source_of(&server.name, sources.get(&server.name).map(String::as_str)),
                ConnectorState::of(&server.status),
                mounted,
            )
            .checked_at(at.clone());
            now.insert(server.name.clone(), connector);
        }
        let mut cache = self.cache();
        let entry = cache.entry(slot);
        if now.is_empty() && !entry.connectors.is_empty() {
            // It can't be told from a Claude Code that loaded no server (E9's stdin at
            // EOF, a `no_tools` start), so it empties nothing.
            return;
        }
        let before: BTreeMap<&str, ConnectorState> = entry
            .connectors
            .iter()
            .map(|c| (c.id.as_str(), c.status))
            .collect();
        let mut events: Vec<(&str, Value)> = Vec::new();
        for (id, connector) in &now {
            match before.get(id.as_str()) {
                None => events.push((
                    connector_types::ADDED,
                    json_of(&ConnectorId::new(id).on(slot)),
                )),
                Some(&previous) if previous != connector.status => events.push((
                    connector_types::CHANGED,
                    json_of(&ConnectorChanged::new(id, connector.status, previous).on(slot)),
                )),
                Some(_) => {}
            }
        }
        for id in before.keys() {
            if !now.contains_key(*id) {
                events.push((
                    connector_types::REMOVED,
                    json_of(&ConnectorId::new(*id).on(slot)),
                ));
            }
        }
        let connected_now = now.iter().any(|(id, connector)| {
            connector.status == ConnectorState::Connected
                && before.get(id.as_str()) != Some(&ConnectorState::Connected)
        });
        // Who the account is on each connector stays as last read, until it is signed in
        // as someone else.
        if !account.signed_in_again(entry) {
            for connector in now.values_mut() {
                connector.identity = entry
                    .connectors
                    .iter()
                    .find(|c| c.id == connector.id)
                    .and_then(|c| c.identity.clone());
            }
        }
        entry.connectors = now.into_values().collect();
        entry.error = None;
        entry.tried_at = Some(at.clone());
        entry.as_of = Some(at.clone());
        entry.from = match read {
            Read::Init => ListedFrom::Init,
            Read::Listing(_) => ListedFrom::Listing,
        };
        // Another sign-in forgets the listing first ([`Listing`]'s rule).
        entry.keep(account);
        match read {
            Read::Listing(rows) => {
                entry.listing = Some(Listing::of(rows, at, account.login.clone()));
            }
            Read::Init => {
                if let Some(listing) = entry.listing.as_mut()
                    && listing.relist_init(&seen)
                {
                    info!(
                        "connectors: an init listed account {slot}'s servers otherwise: their \
                         hints go until the next listing"
                    );
                }
            }
        }
        let connected = connected_now.then(|| connected_in(entry));
        // Kept, then published, both under the cache's lock: two reads' changes are
        // written and published in their order, and none is published before it is
        // kept.
        self.save(&cache);
        for (r#type, data) in events {
            self.publish(r#type, data);
        }
        drop(cache);
        if let Some(connected) = connected {
            self.tell_connected(slot, &connected);
        }
    }

    /// The connectors whose identity a call may read for `slot` now: each `connected` one
    /// the identity table has an entry for, whose tool that account's own listing holds
    /// with `read_only_hint: true`.
    pub fn identity_sources(&self, slot: u32) -> Vec<crate::identity::Source> {
        let cache = self.cache();
        let Some(entry) = cache.accounts.get(&slot) else {
            return Vec::new();
        };
        entry
            .connectors
            .iter()
            .filter(|c| c.status == ConnectorState::Connected)
            .filter_map(|c| {
                let source = crate::identity::source_of(&c.id)?;
                c.tools
                    .iter()
                    .any(|tool| tool.name == source.tool && tool.read_only_hint == Some(true))
                    .then_some(source)
            })
            .collect()
    }

    /// Takes `identity`, read under the sign-in `login`, as who `slot`'s account is on
    /// `id`: only while both rlx's account of that slot and its entry are still that
    /// sign-in, and the entry still lists `id`. A call that came back after the account
    /// was signed in as someone else is dropped, so its answer is never the new sign-in's.
    /// Whether it was stored.
    pub fn set_identity(
        &self,
        slot: u32,
        login: Option<&str>,
        id: &str,
        identity: ConnectorIdentity,
    ) -> bool {
        // rlx's account read under the cache's lock, as set_accounts changes it: so no
        // forget of a new sign-in can come between this check and the store.
        let mut cache = self.cache();
        let known = self
            .known()
            .get(&slot)
            .is_some_and(|account| account.login.as_deref() == login);
        let Some(entry) = cache.accounts.get_mut(&slot) else {
            return false;
        };
        if !known || entry.login.as_deref() != login {
            return false;
        }
        let Some(connector) = entry.connectors.iter_mut().find(|c| c.id == id) else {
            return false;
        };
        connector.identity = Some(identity);
        self.save(&cache);
        true
    }

    /// Notes that a refresh of `account` failed with `error`: its connectors stay as they
    /// were read before.
    pub fn refresh_failed(&self, account: &Account, error: ErrorBody) {
        let mut cache = self.cache();
        let entry = cache.entry(account.slot);
        entry.keep(account);
        entry.error = Some(error);
        entry.tried_at = Some(clock::now());
        self.save(&cache);
    }

    /// Sets `id`'s status in the account a login or call ran on (`on`), when it has it: a
    /// login's end, or a call's `mcp_status` that found it `needs-auth` or `failed`. For a
    /// start on the app's values, the account a run's init on its own snapshot's home is
    /// filed under; for an identity read, its account ([`Connectors::slot_of`]); none
    /// when that is not known. Never the runs' account now, which an `env.set` may have
    /// changed since it started.
    pub fn set_status(&self, id: &str, status: ConnectorState, on: RanOn<'_>) {
        let Some(slot) = self.slot_of(on) else {
            info!(
                "connectors: {id}'s status is filed under no account: its home is none rlx knows"
            );
            return;
        };
        let mut cache = self.cache();
        let entry = cache.entry(slot);
        let Some(connector) = entry.connectors.iter_mut().find(|c| c.id == id) else {
            return;
        };
        let previous = connector.status;
        connector.checked_at = Some(clock::now());
        if previous == status {
            self.save(&cache);
            return;
        }
        connector.status = status;
        let connected = (status == ConnectorState::Connected).then(|| connected_in(entry));
        self.save(&cache);
        self.publish(
            connector_types::CHANGED,
            json_of(&ConnectorChanged::new(id, status, previous).on(slot)),
        );
        drop(cache);
        if let Some(connected) = connected {
            self.tell_connected(slot, &connected);
        }
    }

    fn path(&self) -> PathBuf {
        self.home.rlxd_dir().join(FILE)
    }

    /// Writes `saved`, the cache, whole, and takes its listings as the gate's.
    fn save(&self, saved: &Saved) {
        *self.listings.lock().unwrap_or_else(|p| p.into_inner()) = listings_of(saved);
        let path = self.path();
        let written = serde_json::to_string_pretty(saved)
            .map_err(std::io::Error::other)
            .and_then(|text| {
                std::fs::create_dir_all(self.home.rlxd_dir())?;
                durable::write(&path, text.as_bytes())
            });
        if let Err(e) = written {
            warning!("connectors: {} was not written: {e}", path.display());
        }
    }

    /// Publishes `type` on the `connector` topic. A login's (`connector.login.*`) goes to
    /// `app`, `cli` and `tui` alone ([`Audience::LOCAL`], hub #4416): its `open_url` holds
    /// the URL with its OAuth state, a live credential.
    fn publish(&self, r#type: &str, data: Value) {
        let Value::Object(data) = data else {
            warning!("connectors: {type} did not print as an object");
            return;
        };
        let audience = if r#type.starts_with(LOGIN_EVENTS) {
            Audience::LOCAL
        } else {
            Audience::EVERYONE
        };
        let published = self
            .bus
            .publish_to(audience, topics::CONNECTOR, r#type, data);
        if let Err(e) = published {
            warning!("connectors: {type} was not published: {e}");
        }
    }

    /// How many sign-ins are going, each from before its reply, when it has no PTY yet, until
    /// it has ended: what `stop_if_idle` counts, so none is ended as its PTY starts (#88).
    pub fn logins_going(&self) -> usize {
        self.logins.lock().unwrap_or_else(|p| p.into_inner()).len()
    }

    /// `connectors.login {id}`: starts `claude mcp login <id>` in a PTY of `host`, and
    /// watches it on a thread of its own. A login of `id` already running is the same
    /// login.
    pub fn login(
        self: &Arc<Self>,
        host: &Arc<Host>,
        id: &str,
        secrets: Result<Vec<(OsString, OsString)>, Unavailable>,
    ) -> ConnectorsLoginData {
        let mut logins = self.logins.lock().unwrap_or_else(|p| p.into_inner());
        if let Some(login_id) = logins.get(id) {
            return ConnectorsLoginData::new(login_id.clone());
        }
        let login_id = format!("login-{}", random_hex());
        logins.insert(id.to_owned(), login_id.clone());
        drop(logins);
        info!("connectors.login {login_id}: for {id}");
        let connectors = Arc::clone(self);
        let host = Arc::clone(host);
        let (id, watched) = (id.to_owned(), login_id.clone());
        let started = std::thread::Builder::new()
            .name("connector-login".to_owned())
            .spawn({
                let (connectors, id, watched) =
                    (Arc::clone(&connectors), id.clone(), watched.clone());
                move || {
                    test_login_hold();
                    connectors.watch_login(&host, &id, &watched, secrets);
                    connectors
                        .logins
                        .lock()
                        .unwrap_or_else(|p| p.into_inner())
                        .remove(&id);
                }
            });
        if let Err(e) = started {
            connectors.login_failed(
                &watched,
                LoginErrorCode::Failed,
                &format!("rlxd could not watch the login: {e}"),
            );
            connectors
                .logins
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .remove(&id);
        }
        ConnectorsLoginData::new(login_id)
    }

    fn login_failed(&self, login_id: &str, code: LoginErrorCode, message: &str) {
        warning!(
            "connectors.login {login_id}: {}: {message}",
            code_name(code)
        );
        self.publish(
            connector_types::LOGIN_ERROR,
            json_of(&ConnectorLoginError::new(login_id, code, message)),
        );
    }

    /// Runs and watches one login to its end, its Claude Code given `secrets` (#52), or
    /// ended `secret_unavailable` before it starts when they could not be had.
    fn watch_login(
        &self,
        host: &Host,
        id: &str,
        login_id: &str,
        secrets: Result<Vec<(OsString, OsString)>, Unavailable>,
    ) {
        let secrets = match secrets {
            Ok(secrets) => secrets,
            Err(unavailable) => {
                self.login_failed(
                    login_id,
                    LoginErrorCode::SecretUnavailable,
                    &unavailable.message,
                );
                return;
            }
        };
        // The `claude` the app's environment resolved to, read with the values it goes
        // with, and refused as a run's start is (4.3).
        let (values, resolved) = self.env.snapshot();
        let program = match crate::runner::claude_from(resolved) {
            Ok(program) => program,
            Err(refused) => {
                let code = if refused.code == codes::CLAUDE_NOT_RUNNABLE {
                    LoginErrorCode::ClaudeNotRunnable
                } else {
                    LoginErrorCode::ClaudeNotFound
                };
                self.login_failed(login_id, code, &refused.message);
                return;
            }
        };
        // `--` first, so no id is read as an option (`connectors.login` refuses one that
        // begins with `-` anyway).
        let argv = vec![
            program.to_string_lossy().into_owned(),
            "mcp".to_owned(),
            "login".to_owned(),
            "--".to_owned(),
            id.to_owned(),
        ];
        let spawned = PtySpawnParams::new(argv, LOGIN_COLS, 50)
            .map(|params| {
                // Claude Code's environment, as a run's (run_env): the allowlist of rlxd's
                // own, which the PTY gets, the app's (4.3), raw, and the secrets (#52).
                crate::runner::run_env(&values)
                    .into_iter()
                    .chain(secrets)
                    .filter_map(|(name, value)| {
                        Some((name.into_string().ok()?, value.into_string().ok()?))
                    })
                    .fold(params, |params, (name, value)| {
                        params.with_env(name, Some(value))
                    })
                    .labelled(format!("connectors.login {id}"))
            })
            .and_then(|params| params.validate().map(|()| params))
            .map_err(|e| e.to_string())
            .and_then(|params| {
                // A sign-in's PTY: its screen holds the URL, so only app, cli and tui see
                // it (hub #4416).
                host.spawn_sign_in(&params, "rlxd connectors.login")
                    .map_err(|e| e.to_string())
            });
        let pty_id = match spawned {
            Ok(pty) => pty.pty_id,
            Err(why) => {
                self.login_failed(
                    login_id,
                    LoginErrorCode::Failed,
                    &format!("`claude mcp login` could not start: {why}"),
                );
                return;
            }
        };
        let ended = self.follow_login(host, &pty_id, id, login_id);
        if let Ok(params) = PtyKillParams::new(&pty_id) {
            let _ = host.kill(&params, "rlxd connectors.login");
        }
        if let Some(status) = ended {
            info!("connectors.login {login_id}: done");
            self.publish(
                connector_types::LOGIN_DONE,
                json_of(&ConnectorLoginDone::new(login_id, id, status)),
            );
            // On the account this login ran on: its own snapshot's home.
            self.set_status(id, status, RanOn::Home(values.claude_config_dir.as_deref()));
        }
    }

    /// Reads the login's screen until it ends: the connector's status when it signed in,
    /// or `None` once it has said why not.
    fn follow_login(
        &self,
        host: &Host,
        pty_id: &str,
        id: &str,
        login_id: &str,
    ) -> Option<ConnectorState> {
        let start = Instant::now();
        let mut opened = false;
        loop {
            let screen = PtyScreenParams::new(pty_id)
                .map_err(|e| e.to_string())
                .and_then(|params| {
                    host.screen(&params.with_scrollback(2000))
                        .map_err(|e| e.to_string())
                });
            let screen = match screen {
                Ok(screen) => screen,
                Err(why) => {
                    self.login_failed(
                        login_id,
                        LoginErrorCode::Failed,
                        &format!("the login's terminal could not be read: {why}"),
                    );
                    return None;
                }
            };
            if !opened && let Some(url) = find_url(&screen.text) {
                if !url.starts_with("https://") {
                    self.login_failed(
                        login_id,
                        LoginErrorCode::NotHttps,
                        "`claude mcp login` printed a URL that is not https://, which rlxd \
                         does not pass on",
                    );
                    return None;
                }
                info!(
                    "connectors.login {login_id}: a URL to open, {}",
                    without_query(&url)
                );
                self.publish(
                    connector_types::LOGIN_OPEN_URL,
                    json_of(&ConnectorLoginOpenUrl::new(login_id, id, url)),
                );
                self.publish(
                    connector_types::LOGIN_WAITING,
                    json_of(&ConnectorLoginWaiting::new(login_id)),
                );
                opened = true;
            }
            if screen.exited {
                return match (opened, screen.status) {
                    (false, _) => {
                        self.login_failed(
                            login_id,
                            LoginErrorCode::NoUrl,
                            "`claude mcp login` ended without printing a URL to open",
                        );
                        None
                    }
                    (true, Some(0)) => Some(ConnectorState::Connected),
                    (true, status) => {
                        let how =
                            status.map_or_else(|| "ended".to_owned(), |s| format!("exited {s}"));
                        self.login_failed(
                            login_id,
                            LoginErrorCode::Failed,
                            &format!("`claude mcp login` {how} without signing in"),
                        );
                        None
                    }
                };
            }
            let waited = start.elapsed();
            if !opened && waited >= URL_WAIT {
                self.login_failed(
                    login_id,
                    LoginErrorCode::NoUrl,
                    &format!(
                        "`claude mcp login` printed no URL to open in {} s",
                        URL_WAIT.as_secs()
                    ),
                );
                return None;
            }
            if waited >= LOGIN_WAIT {
                self.login_failed(
                    login_id,
                    LoginErrorCode::TimedOut,
                    &format!("the login took longer than {} s", LOGIN_WAIT.as_secs()),
                );
                return None;
            }
            std::thread::sleep(LOGIN_POLL);
        }
    }
}

/// A `system/init`'s facts of the connectors ([`Connectors::observe`]).
#[derive(Clone, Copy, Debug)]
pub struct Observed<'a> {
    pub servers: &'a [McpServer],
    /// Each server's `source`, where its entry carried one.
    pub sources: &'a HashMap<String, String>,
    pub tools: &'a [String],
    /// Each tool's `readOnlyHint`, where its entry carried one.
    pub hints: &'a HashMap<String, bool>,
}

/// Each account's listing in `saved`, by slot, read under the sign-in its entry holds now.
fn listings_of(saved: &Saved) -> HashMap<u32, Arc<Listing>> {
    saved
        .accounts
        .iter()
        .filter_map(|(slot, entry)| {
            let listing = entry.listing.as_ref()?;
            (listing.login == entry.login).then(|| (*slot, Arc::new(listing.clone())))
        })
        .collect()
}

/// The connectors `entry` holds `connected`.
fn connected_in(entry: &Entry) -> Vec<String> {
    entry
        .connectors
        .iter()
        .filter(|c| c.status == ConnectorState::Connected)
        .map(|c| c.id.clone())
        .collect()
}

/// The prefix of the tools Claude Code mounts for the server `name`: `mcp__`, its name
/// as Claude Code writes it in tool names (the tool-call gate's
/// [`crate::runner::claude_server_name`]), then `__`.
pub fn tool_prefix(name: &str) -> String {
    format!("mcp__{}__", crate::runner::claude_server_name(name))
}

/// The tool prefix of each server `mcp_status`'s `rows` list, whatever its status.
pub fn prefixes_of(rows: &[Value]) -> Vec<String> {
    rows.iter()
        .filter_map(|row| row["name"].as_str())
        .map(tool_prefix)
        .collect()
}

/// Whether the tool named `full` could be a tool of more than one of the servers whose
/// tool prefixes are `prefixes`: then no row's hint is its own.
pub fn fits_more_than_one(full: &str, prefixes: &[String]) -> bool {
    prefixes
        .iter()
        .filter(|p| full.starts_with(p.as_str()))
        .count()
        > 1
}

/// Where a server comes from: `claude.ai` for a claude.ai connector, else `mcp`. A
/// `source` from `system/init` decides (`claudeai` is a claude.ai connector, so a local
/// server named like one is not); with none, a name that begins `claude.ai ` is one.
fn source_of(name: &str, source: Option<&str>) -> &'static str {
    match source {
        Some("claudeai") => "claude.ai",
        Some(_) => "mcp",
        None if name.starts_with("claude.ai ") => "claude.ai",
        None => "mcp",
    }
}

/// The first URL on a screen, as `capture-pane -e` prints it: an `http://` or `https://`
/// in its text, else an OSC 8 link's target.
fn find_url(screen: &str) -> Option<String> {
    let (text, links) = visible(screen);
    let first = ["https://", "http://"]
        .iter()
        .filter_map(|scheme| text.find(scheme))
        .min();
    if let Some(at) = first {
        let url: String = text[at..]
            .chars()
            .take_while(|&c| !c.is_whitespace() && !c.is_control() && !"\"'<>".contains(c))
            .collect();
        return Some(url.trim_end_matches(['.', ',', ';', ')']).to_owned());
    }
    links
        .into_iter()
        .find(|link| link.starts_with("https://") || link.starts_with("http://"))
}

/// A screen's text without its escape sequences, and the targets of its OSC 8 links.
fn visible(screen: &str) -> (String, Vec<String>) {
    let mut text = String::with_capacity(screen.len());
    let mut links = Vec::new();
    let mut chars = screen.chars().peekable();
    while let Some(c) = chars.next() {
        if c != '\x1b' {
            text.push(c);
            continue;
        }
        match chars.next() {
            Some('[') => {
                for c in chars.by_ref() {
                    if ('\x40'..='\x7e').contains(&c) {
                        break;
                    }
                }
            }
            Some(']') => {
                let mut body = String::new();
                while let Some(c) = chars.next() {
                    if c == '\x07' {
                        break;
                    }
                    if c == '\x1b' {
                        if chars.peek() == Some(&'\\') {
                            chars.next();
                        }
                        break;
                    }
                    body.push(c);
                }
                if let Some(rest) = body.strip_prefix("8;")
                    && let Some((_, target)) = rest.split_once(';')
                    && !target.is_empty()
                {
                    links.push(target.to_owned());
                }
            }
            _ => {}
        }
    }
    (text, links)
}

/// `url` as rlxd's log may hold it: its query and fragment, where a login's secrets are,
/// left out.
fn without_query(url: &str) -> String {
    let end = url.find(['?', '#']).unwrap_or(url.len());
    let mut kept = url[..end].to_owned();
    if end < url.len() {
        kept.push_str(" (its query is not logged)");
    }
    kept
}

fn code_name(code: LoginErrorCode) -> String {
    serde_json::to_value(code)
        .ok()
        .and_then(|v| v.as_str().map(str::to_owned))
        .unwrap_or_default()
}

fn json_of(data: &impl Serialize) -> Value {
    serde_json::to_value(data).unwrap_or(Value::Null)
}

fn random_hex() -> String {
    let mut bytes = [0u8; 8];
    getrandom::fill(&mut bytes).expect("the OS gives random bytes");
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// Test builds only: `RLXD_TEST_LOGIN_MS` holds a sign-in that long between its reply and
/// its PTY, so a test asks something in the gap.
#[cfg(feature = "debug-methods")]
fn test_login_hold() {
    let hold = std::env::var("RLXD_TEST_LOGIN_MS").ok();
    if let Some(ms) = hold.and_then(|text| text.parse().ok()) {
        std::thread::sleep(Duration::from_millis(ms));
    }
}

/// A release build has no gap to hold open.
#[cfg(not(feature = "debug-methods"))]
fn test_login_hold() {}

/// Test builds only: `RLXD_TEST_CONNECTOR_ROUTE=1` makes this rlxd take route 1, as the
/// probe finding it would, and announce `connectors.gate_before_turn`.
#[cfg(feature = "debug-methods")]
fn test_route_1() -> bool {
    std::env::var("RLXD_TEST_CONNECTOR_ROUTE").is_ok_and(|route| route == "1")
}

/// A release build takes route 2 until the probe has found route 1 in Claude Code.
#[cfg(not(feature = "debug-methods"))]
fn test_route_1() -> bool {
    false
}

/// Test builds only: `RLXD_TEST_CONNECTORS_CALL=1` makes this rlxd serve `connectors.call`
/// and announce it, as the owner-run probe confirming Claude Code's route would.
#[cfg(feature = "debug-methods")]
fn test_call_route() -> bool {
    std::env::var("RLXD_TEST_CONNECTORS_CALL").is_ok_and(|on| on == "1")
}

/// A release build makes no `connectors.call` until the owner-run probe confirms the
/// route (spike #5): `connectors.call` is `no_route`, and watch jobs take the fallback.
#[cfg(not(feature = "debug-methods"))]
fn test_call_route() -> bool {
    false
}

/// Test builds only: `RLXD_TEST_CONNECTORS_NO_TURN=1` makes this rlxd read the
/// connectors with no model turn and announce `connectors.no_turn`, as the owner-run
/// probe confirming the route would.
#[cfg(feature = "debug-methods")]
fn test_no_turn() -> bool {
    std::env::var("RLXD_TEST_CONNECTORS_NO_TURN").is_ok_and(|on| on == "1")
}

/// A release build reads no connectors with no turn until the owner-run probe confirms
/// the route (spike #5's `mcp_status`): `refresh` is `no_route` without `allow_turn`, and
/// no account is read in the background.
#[cfg(not(feature = "debug-methods"))]
fn test_no_turn() -> bool {
    false
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn a_servers_tools_are_those_with_its_prefix() {
        assert_eq!(tool_prefix("claude.ai Slack"), "mcp__claude_ai_Slack__");
        assert_eq!(
            tool_prefix("claude.ai Slack (Beta)"),
            "mcp__claude_ai_Slack_Beta__"
        );
        assert_eq!(tool_prefix("my-server_2"), "mcp__my-server_2__");
    }

    #[test]
    fn init_s_source_decides_where_a_server_comes_from() {
        assert_eq!(source_of("claude.ai Slack", Some("claudeai")), "claude.ai");
        // A local server named like a connector is not one.
        assert_eq!(source_of("claude.ai Slack", Some("local")), "mcp");
        assert_eq!(source_of("claude.ai Slack", None), "claude.ai");
        assert_eq!(source_of("claude.aiSlack", None), "mcp");
    }

    /// A home of its own, removed after.
    struct Dir(PathBuf);

    impl Dir {
        fn new() -> Self {
            static NEXT: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
            let n = NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
            let dir = std::env::temp_dir().join(format!("rlxd-conn-{}-{n}", std::process::id()));
            let _ = std::fs::remove_dir_all(&dir);
            std::fs::create_dir_all(&dir).unwrap();
            Self(dir)
        }

        fn connectors(&self) -> Arc<Connectors> {
            let bus = crate::bus::Bus::open_at(self.0.join("seq"), crate::bus::Limits::DEFAULT);
            let home = Home::at(&self.0);
            let env = Arc::new(Env::open(&home));
            Connectors::with_own_dir(home, Arc::new(bus.unwrap()), env, None)
        }
    }

    impl Drop for Dir {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    fn seen<'a>(
        servers: &'a [McpServer],
        tools: &'a [String],
        none: &'a (HashMap<String, String>, HashMap<String, bool>),
    ) -> Observed<'a> {
        Observed {
            servers,
            sources: &none.0,
            tools,
            hints: &none.1,
        }
    }

    #[test]
    fn an_init_with_no_server_empties_no_cache() {
        let dir = Dir::new();
        let connectors = dir.connectors();
        let none = (HashMap::new(), HashMap::new());
        let slack = [McpServer::new("claude.ai Slack", "connected")];
        let tools = ["mcp__claude_ai_Slack__read".to_owned()];
        connectors.observe(seen(&slack, &tools, &none), None);
        connectors.observe(seen(&[], &[], &none), None);
        let list = connectors.list(0, None);
        assert_eq!(list.connectors.len(), 1);
        assert_eq!(list.connectors[0].tools.len(), 1);
    }

    #[test]
    fn a_change_that_connects_one_is_told_with_every_connected_one() {
        let dir = Dir::new();
        let connectors = dir.connectors();
        let told = Arc::new(Mutex::new(Vec::new()));
        connectors.on_connected(Box::new({
            let told = Arc::clone(&told);
            move |slot, ids: &[String]| {
                assert_eq!(slot, DEFAULT_ACCOUNT, "the account it changed in");
                told.lock().unwrap().push(ids.to_vec());
            }
        }));
        let none = (HashMap::new(), HashMap::new());
        let slack = |status| McpServer::new("claude.ai Slack", status);
        let local = McpServer::new("local", "connected");
        for status in ["needs-auth", "needs-auth", "connected", "connected"] {
            connectors.observe(seen(&[slack(status), local.clone()], &[], &none), None);
        }
        let both = vec!["claude.ai Slack".to_owned(), "local".to_owned()];
        // local's coming, then Slack's sign-in back; nothing for no change.
        assert_eq!(
            *told.lock().unwrap(),
            [vec!["local".to_owned()], both.clone()]
        );
        connectors.set_status(
            "claude.ai Slack",
            ConnectorState::NeedsAuth,
            RanOn::Home(None),
        );
        connectors.set_status(
            "claude.ai Slack",
            ConnectorState::Connected,
            RanOn::Home(None),
        );
        assert_eq!(told.lock().unwrap().len(), 3);
        assert_eq!(told.lock().unwrap()[2], both);
    }

    fn managed(slot: u32, login: &str) -> Account {
        Account {
            slot,
            label: Some(format!("slot{slot}")),
            config_dir: Some(PathBuf::from(format!("/accounts/{slot}"))),
            tmp_dir: Some(PathBuf::from(format!("/tmp-accounts/{slot}"))),
            secure_storage_dir: None,
            login: Some(login.to_owned()),
        }
    }

    #[test]
    fn each_account_keeps_its_own_connectors_and_the_default_is_the_top_level() {
        let dir = Dir::new();
        let connectors = dir.connectors();
        let none = (HashMap::new(), HashMap::new());
        assert_eq!(connectors.set_accounts(vec![managed(2, "b")]).len(), 2);
        let slack = |status| [McpServer::new("claude.ai Slack", status)];
        connectors.observe(seen(&slack("connected"), &[], &none), None);
        connectors.observe_on(
            &managed(2, "b"),
            seen(&slack("needs-auth"), &[], &none),
            Read::Listing(&ListedRows::default()),
        );
        let list = connectors.list(0, None);
        assert_eq!(list.connectors[0].status, ConnectorState::Connected);
        assert!(list.connectors[0].checked_at.is_some());
        let slots: Vec<u32> = list.accounts.iter().map(|a| a.account).collect();
        assert_eq!(slots, [1, 2]);
        assert_eq!(
            list.accounts[1].connectors[0].status,
            ConnectorState::NeedsAuth
        );
        assert_eq!(list.accounts[1].from, ListedFrom::Listing);
        assert_eq!(list.accounts[1].label.as_deref(), Some("slot2"));
        let only = connectors.list(0, Some(2));
        assert_eq!(only.accounts.len(), 1);
        // Read, the same home and sign-in again: nothing to read; signed in again: 2.
        assert!(connectors.set_accounts(vec![managed(2, "b")]).is_empty());
        let again = connectors.set_accounts(vec![managed(2, "c")]);
        assert_eq!(again.iter().map(|a| a.slot).collect::<Vec<_>>(), [2]);
        // An account no longer listed is dropped.
        connectors.set_accounts(Vec::new());
        assert_eq!(connectors.list(0, None).accounts.len(), 1);
    }

    #[test]
    fn a_file_from_before_accounts_is_the_default_accounts() {
        let dir = Dir::new();
        std::fs::create_dir_all(dir.0.join("rlxd")).unwrap();
        std::fs::write(
            dir.0.join("rlxd").join(FILE),
            r#"{"as_of": "2026-11-27T09:00:00.000Z", "connectors": [{"id": "claude.ai Slack",
                "source": "claude.ai", "status": "needs-auth", "tools": []}]}"#,
        )
        .unwrap();
        let connectors = dir.connectors();
        let list = connectors.list(0, None);
        assert_eq!(list.connectors.len(), 1);
        assert_eq!(list.as_of.as_deref(), Some("2026-11-27T09:00:00.000Z"));
        assert_eq!(list.accounts.len(), 1);
        assert_eq!(list.accounts[0].account, DEFAULT_ACCOUNT);
        assert!(list.connectors[0].identity.is_none());
        // Stale: read a day ago and more, or never.
        assert_eq!(connectors.stale(Duration::from_secs(1)).len(), 1);
        let none = (HashMap::new(), HashMap::new());
        let slack = [McpServer::new("claude.ai Slack", "connected")];
        connectors.observe(seen(&slack, &[], &none), None);
        assert!(connectors.stale(Duration::from_secs(3600)).is_empty());
    }

    #[test]
    fn under_a_managed_slots_home_a_runs_init_waits_for_the_accounts_then_files_there() {
        let dir = Dir::new();
        let slot = dir.0.join("slot-2");
        std::fs::create_dir_all(&slot).unwrap();
        let bus = crate::bus::Bus::open_at(dir.0.join("seq"), crate::bus::Limits::DEFAULT);
        let home = Home::at(&dir.0);
        let env = Arc::new(Env::open(&home));
        let connectors = Connectors::with_own_dir(home, Arc::new(bus.unwrap()), env, Some(&slot));
        let none = (HashMap::new(), HashMap::new());
        let slack = [McpServer::new("claude.ai Slack", "connected")];
        connectors.observe(seen(&slack, &[], &none), None);
        assert!(
            connectors.list(0, None).accounts[0].connectors.is_empty(),
            "held"
        );
        let mut two = managed(2, "b");
        // The same folder by another spelling.
        two.config_dir = Some(slot.join("..").join("slot-2"));
        connectors.set_accounts(vec![two]);
        let list = connectors.list(0, None);
        assert_eq!(row_of(&list, 2).connectors.len(), 1, "filed under slot 2");
        assert!(row_of(&list, 1).connectors.is_empty());
        assert!(
            list.connectors.is_empty(),
            "the top level is the plain account's"
        );
        assert_eq!(
            connectors.read_only_hint("claude.ai Slack", "x", RanOn::Home(None)),
            None
        );
    }

    // --- the listing (task #49) ----------------------------------------------------------

    const SLACK_ID: &str = "claude.ai Slack";
    const SEARCH: &str = "mcp__claude_ai_Slack__search";
    const SEND: &str = "mcp__claude_ai_Slack__send";

    impl Dir {
        /// [`Dir::connectors`], reading with no turn (`connectors.no_turn`), as test builds
        /// do with `RLXD_TEST_CONNECTORS_NO_TURN=1`.
        fn listing_connectors(&self) -> Arc<Connectors> {
            let mut connectors = self.connectors();
            Arc::get_mut(&mut connectors).expect("new").no_turn = true;
            connectors
        }
    }

    /// What one read lists: each server with its status, from claude.ai, and each tool
    /// with its hint where it has one.
    struct Lists {
        servers: Vec<McpServer>,
        sources: HashMap<String, String>,
        tools: Vec<String>,
        hints: HashMap<String, bool>,
        /// The same, as `mcp_status`'s rows: each server's own tools, by their own names.
        rows: Vec<Value>,
    }

    impl Lists {
        fn of(servers: &[(&str, &str)], tools: &[(&str, Option<bool>)]) -> Self {
            let rows = servers
                .iter()
                .map(|(name, status)| {
                    let prefix = tool_prefix(name);
                    let own: Vec<Value> = tools
                        .iter()
                        .filter_map(|(tool, hint)| {
                            let own = tool.strip_prefix(prefix.as_str())?;
                            let annotations = match hint {
                                Some(true) => json!({"readOnly": true}),
                                _ => json!({}),
                            };
                            Some(json!({"name": own, "annotations": annotations}))
                        })
                        .collect();
                    json!({"name": name, "status": status, "source": "claudeai", "tools": own})
                })
                .collect();
            Self {
                rows,
                servers: servers
                    .iter()
                    .map(|(name, status)| McpServer::new(*name, *status))
                    .collect(),
                sources: servers
                    .iter()
                    .map(|(name, _)| ((*name).to_owned(), "claudeai".to_owned()))
                    .collect(),
                tools: tools.iter().map(|(t, _)| (*t).to_owned()).collect(),
                hints: tools
                    .iter()
                    .filter_map(|(t, h)| Some(((*t).to_owned(), (*h)?)))
                    .collect(),
            }
        }

        /// Slack `connected`, its search read-only and its send with no hint: a listing.
        fn slack_listing() -> Self {
            Self::of(
                &[(SLACK_ID, "connected")],
                &[(SEARCH, Some(true)), (SEND, None)],
            )
        }

        /// Slack `connected` with the same tools, and no hint at all: an init.
        fn slack_init() -> Self {
            Self::of(&[(SLACK_ID, "connected")], &[(SEARCH, None), (SEND, None)])
        }

        fn observed(&self) -> Observed<'_> {
            Observed {
                servers: &self.servers,
                sources: &self.sources,
                tools: &self.tools,
                hints: &self.hints,
            }
        }

        /// Its rows, server by server, as a listing takes them.
        fn listed(&self) -> ListedRows {
            ListedRows::of(&self.rows)
        }
    }

    fn both() -> std::collections::BTreeSet<String> {
        [SEARCH, SEND].iter().map(|t| (*t).to_owned()).collect()
    }

    /// What account `slot`'s listing says of `tool` for a run whose init lists Slack's
    /// two tools, from claude.ai.
    fn hint(connectors: &Connectors, slot: u32, tool: &str) -> Option<Option<bool>> {
        connectors.listing_hint(slot, SLACK_ID, Some("claudeai"), &both(), tool)
    }

    fn plain(connectors: &Connectors) -> Account {
        connectors.account(DEFAULT_ACCOUNT).unwrap()
    }

    #[test]
    fn a_listing_outlives_the_init_that_replaces_its_entry_and_is_its_accounts_alone() {
        let dir = Dir::new();
        let connectors = dir.listing_connectors();
        connectors.set_accounts(vec![managed(2, "b")]);
        let one = plain(&connectors);
        connectors.observe_on(
            &one,
            Lists::slack_listing().observed(),
            Read::Listing(&Lists::slack_listing().listed()),
        );
        // A run's init, with no annotations, replaces the entry, not the listing.
        connectors.observe(Lists::slack_init().observed(), None);
        let list = connectors.list(0, None);
        assert_eq!(list.from, ListedFrom::Init);
        assert!(
            list.connectors[0]
                .tools
                .iter()
                .all(|t| t.read_only_hint.is_none())
        );
        assert_eq!(hint(&connectors, 1, SEARCH), Some(Some(true)));
        assert_eq!(
            hint(&connectors, 1, SEND),
            Some(None),
            "listed, with no hint"
        );
        // Never another account's.
        assert_eq!(hint(&connectors, 2, SEARCH), None);
        // Nor what the file holds of it, on the wire.
        let text = serde_json::to_string(&list).unwrap();
        assert!(!text.contains("\"listing\":"), "{text}");
    }

    /// `mcp_status` rows: the connector, from claude.ai, with `connector`'s tools, and a
    /// local server named `local` with `others`, each `(own name, readOnly)`.
    fn beside(connector: &[(&str, bool)], local: &str, others: &[(&str, bool)]) -> Value {
        let tools = |tools: &[(&str, bool)]| -> Vec<Value> {
            tools
                .iter()
                .map(|(name, read_only)| {
                    let annotations = if *read_only {
                        json!({"readOnly": true})
                    } else {
                        json!({})
                    };
                    json!({"name": name, "annotations": annotations})
                })
                .collect()
        };
        json!([
            {"name": SLACK_ID, "status": "connected", "source": "claudeai",
                "tools": tools(connector)},
            {"name": local, "status": "connected", "source": "local", "tools": tools(others)},
        ])
    }

    #[test]
    fn each_server_is_its_own_rows_and_a_look_alike_lends_it_no_hint() {
        // #4556's 7a: the connector lists its search with no readOnly, and a local server
        // Claude Code names as it does lists a search read-only. 7b: the connector lists
        // no search at all.
        let seven_a = beside(
            &[("search", false), ("send", false)],
            "claude_ai_Slack",
            &[("search", true)],
        );
        let seven_b = beside(&[("send", false)], "claude_ai_Slack", &[("search", true)]);
        for rows in [seven_a, seven_b] {
            let dir = Dir::new();
            let connectors = dir.listing_connectors();
            let listed = ListedRows::of(rows.as_array().unwrap());
            // A name both could own is in neither's entry.
            for (name, server) in &listed.servers {
                assert!(!server.tools.contains_key(SEARCH), "{name}: {listed:?}");
            }
            let none = (HashMap::new(), HashMap::new());
            let servers = [
                McpServer::new(SLACK_ID, "connected"),
                McpServer::new("claude_ai_Slack", "connected"),
            ];
            let one = plain(&connectors);
            connectors.observe_on(&one, seen(&servers, &[], &none), Read::Listing(&listed));
            let search_only: std::collections::BTreeSet<String> = [SEARCH.to_owned()].into();
            for tools in [both(), search_only] {
                assert_eq!(
                    connectors.listing_hint(1, SLACK_ID, Some("claudeai"), &tools, SEARCH),
                    None,
                    "{rows}"
                );
            }
        }
        // A nested name: the connector keeps its own tool and hint; the nested server's
        // tool, which the connector's name also begins, is neither's.
        let nested = beside(&[("send", true)], "claude_ai_Slack__x", &[("y", true)]);
        let listed = ListedRows::of(nested.as_array().unwrap());
        assert_eq!(
            listed.servers[SLACK_ID].tools,
            BTreeMap::from([(SEND.to_owned(), Some(true))])
        );
        assert!(listed.servers["claude_ai_Slack__x"].tools.is_empty());
        // Another server's rows never reach the connector's entry by its name's prefix.
        let apart = beside(&[("send", false)], "claude.ai Gmail", &[("search", true)]);
        let listed = ListedRows::of(apart.as_array().unwrap());
        assert_eq!(
            listed.servers[SLACK_ID].tools,
            BTreeMap::from([(SEND.to_owned(), None)])
        );
    }

    #[test]
    fn the_gate_takes_an_entry_only_as_the_runs_own_init_lists_its_server() {
        let dir = Dir::new();
        let connectors = dir.listing_connectors();
        let one = plain(&connectors);
        connectors.observe_on(
            &one,
            Lists::slack_listing().observed(),
            Read::Listing(&Lists::slack_listing().listed()),
        );
        let search_only: std::collections::BTreeSet<String> = [SEARCH.to_owned()].into();
        let more: std::collections::BTreeSet<String> =
            [SEARCH, SEND, "mcp__claude_ai_Slack__delete"]
                .iter()
                .map(|t| (*t).to_owned())
                .collect();
        for tools in [&search_only, &more] {
            assert_eq!(
                connectors.listing_hint(1, SLACK_ID, Some("claudeai"), tools, SEARCH),
                None,
                "{tools:?}"
            );
        }
        // Another source, another server.
        for (server, source) in [(SLACK_ID, Some("local")), (SLACK_ID, None), ("x", None)] {
            assert_eq!(
                connectors.listing_hint(1, server, source, &both(), SEARCH),
                None
            );
        }
        // A tool the listing lacks.
        assert_eq!(hint(&connectors, 1, "mcp__claude_ai_Slack__other"), None);
    }

    #[test]
    fn the_next_listing_replaces_the_last_whole() {
        let dir = Dir::new();
        let connectors = dir.listing_connectors();
        let one = plain(&connectors);
        connectors.observe_on(
            &one,
            Lists::slack_listing().observed(),
            Read::Listing(&Lists::slack_listing().listed()),
        );
        let unhinted = Lists::of(&[(SLACK_ID, "connected")], &[(SEARCH, None), (SEND, None)]);
        connectors.observe_on(&one, unhinted.observed(), Read::Listing(&unhinted.listed()));
        assert_eq!(
            hint(&connectors, 1, SEARCH),
            Some(None),
            "never the older true"
        );
        let gmail = Lists::of(
            &[("claude.ai Gmail", "connected"), (SLACK_ID, "needs-auth")],
            &[("mcp__claude_ai_Gmail__search", Some(true))],
        );
        connectors.observe_on(&one, gmail.observed(), Read::Listing(&gmail.listed()));
        assert_eq!(hint(&connectors, 1, SEARCH), None, "not listed connected");
    }

    #[test]
    fn an_init_that_lists_a_server_otherwise_drops_its_entries_until_the_next_listing() {
        let dir = Dir::new();
        let connectors = dir.listing_connectors();
        let one = plain(&connectors);
        let listing = Lists::slack_listing();
        connectors.observe_on(&one, listing.observed(), Read::Listing(&listing.listed()));
        // Pending (no tools) or the same tools: it holds.
        let pending = Lists::of(&[(SLACK_ID, "pending")], &[]);
        connectors.observe(pending.observed(), None);
        connectors.observe(Lists::slack_init().observed(), None);
        assert_eq!(hint(&connectors, 1, SEARCH), Some(Some(true)));
        // Another set of tools: the server changed.
        let changed = Lists::of(
            &[(SLACK_ID, "connected")],
            &[
                (SEARCH, None),
                (SEND, None),
                ("mcp__claude_ai_Slack__delete", None),
            ],
        );
        connectors.observe(changed.observed(), None);
        assert_eq!(hint(&connectors, 1, SEARCH), None);
        // Listed again, then gone from an init that lists another server.
        connectors.observe_on(&one, listing.observed(), Read::Listing(&listing.listed()));
        assert_eq!(hint(&connectors, 1, SEARCH), Some(Some(true)));
        let gone = Lists::of(&[("claude.ai Gmail", "connected")], &[]);
        connectors.observe(gone.observed(), None);
        assert_eq!(hint(&connectors, 1, SEARCH), None);
    }

    #[test]
    fn a_new_sign_in_drops_the_listing_and_a_restart_keeps_it() {
        let dir = Dir::new();
        let connectors = dir.listing_connectors();
        connectors.set_accounts(vec![managed(2, "b")]);
        let two = managed(2, "b");
        connectors.observe_on(
            &two,
            Lists::slack_listing().observed(),
            Read::Listing(&Lists::slack_listing().listed()),
        );
        assert_eq!(hint(&connectors, 2, SEARCH), Some(Some(true)));
        drop(connectors);
        let again = dir.listing_connectors();
        assert_eq!(
            hint(&again, 2, SEARCH),
            Some(Some(true)),
            "kept in the file"
        );
        // A release rlxd (no connectors.no_turn) takes none, and deletes none.
        let release = dir.connectors();
        assert_eq!(hint(&release, 2, SEARCH), None);
        drop(release);
        assert_eq!(hint(&dir.listing_connectors(), 2, SEARCH), Some(Some(true)));
        // Signed in as someone else: forgotten at once, in the file too.
        again.set_accounts(vec![managed(2, "c")]);
        assert_eq!(hint(&again, 2, SEARCH), None);
        assert_eq!(hint(&dir.listing_connectors(), 2, SEARCH), None);
        // So too when a read comes back under another mark.
        again.observe_on(
            &managed(2, "c"),
            Lists::slack_listing().observed(),
            Read::Listing(&Lists::slack_listing().listed()),
        );
        assert_eq!(hint(&again, 2, SEARCH), Some(Some(true)));
        again.observe_on(&managed(2, "d"), Lists::slack_init().observed(), Read::Init);
        assert_eq!(hint(&again, 2, SEARCH), None);
    }

    #[test]
    fn a_calls_own_listing_drops_what_it_shows_otherwise_and_adds_nothing() {
        let dir = Dir::new();
        let connectors = dir.listing_connectors();
        let one = plain(&connectors);
        connectors.observe_on(
            &one,
            Lists::slack_listing().observed(),
            Read::Listing(&Lists::slack_listing().listed()),
        );
        // As listed, or without Slack (the call waited for its own connector alone).
        connectors.relisted(&Lists::slack_listing().listed(), RanOn::Home(None));
        let other = Lists::of(&[("claude.ai Gmail", "connected")], &[]);
        connectors.relisted(&other.listed(), RanOn::Home(None));
        assert_eq!(hint(&connectors, 1, SEARCH), Some(Some(true)));
        // Its hints otherwise: the listing's no longer holds.
        connectors.relisted(&Lists::slack_init().listed(), RanOn::Home(None));
        assert_eq!(hint(&connectors, 1, SEARCH), None);
        // It never adds one.
        connectors.relisted(&Lists::slack_listing().listed(), RanOn::Home(None));
        assert_eq!(hint(&connectors, 1, SEARCH), None);
    }

    fn row_of(list: &ConnectorsList, slot: u32) -> AccountConnectors {
        list.accounts
            .iter()
            .find(|a| a.account == slot)
            .unwrap()
            .clone()
    }

    #[test]
    fn an_identity_is_read_only_of_a_connected_connector_with_the_tables_tool_read_only() {
        let dir = Dir::new();
        let connectors = dir.connectors();
        let whoami = "mcp__claude_ai_Fixture__whoami".to_owned();
        let read_only = HashMap::from([(whoami.clone(), true)]);
        let sources = HashMap::new();
        let read = |status: &str, tools: &[String], hints: &HashMap<String, bool>| {
            let servers = [McpServer::new("claude.ai Fixture", status)];
            connectors.observe(
                Observed {
                    servers: &servers,
                    sources: &sources,
                    tools,
                    hints,
                },
                None,
            );
            connectors
                .identity_sources(DEFAULT_ACCOUNT)
                .iter()
                .map(|source| source.tool)
                .collect::<Vec<_>>()
        };
        let tools = [whoami.clone()];
        assert_eq!(read("connected", &tools, &read_only), [whoami.as_str()]);
        // Its tool still mounted, but signed out: no call.
        assert!(read("needs-auth", &tools, &read_only).is_empty());
        // Connected, its tool not read-only, or not the table's: no call.
        assert!(read("connected", &tools, &HashMap::new()).is_empty());
        let other = ["mcp__claude_ai_Fixture__whois".to_owned()];
        let other_read_only = HashMap::from([(other[0].clone(), true)]);
        assert!(read("connected", &other, &other_read_only).is_empty());
    }

    #[test]
    fn an_identity_whose_call_spans_a_new_sign_in_is_dropped() {
        let dir = Dir::new();
        let connectors = dir.connectors();
        let whoami = "mcp__claude_ai_Fixture__whoami".to_owned();
        let hints = HashMap::from([(whoami.clone(), true)]);
        let sources = HashMap::new();
        let servers = [McpServer::new("claude.ai Fixture", "connected")];
        let tools = [whoami];
        let fixture = Observed {
            servers: &servers,
            sources: &sources,
            tools: &tools,
            hints: &hints,
        };
        connectors.set_accounts(vec![managed(2, "b")]);
        connectors.observe_on(
            &managed(2, "b"),
            fixture,
            Read::Listing(&ListedRows::default()),
        );
        let said = |user: &str| {
            let mut identity = ConnectorIdentity::default();
            identity.user = Some(user.to_owned());
            identity
        };
        // A call under b that lands under b: stored.
        assert!(connectors.set_identity(2, Some("b"), "claude.ai Fixture", said("ada-b")));
        // A call started under b (its mark taken then); rlxd hears c before it lands.
        let asked_under = connectors.account(2).unwrap().login;
        connectors.set_accounts(vec![managed(2, "c")]);
        assert!(!connectors.set_identity(
            2,
            asked_under.as_deref(),
            "claude.ai Fixture",
            said("old-b")
        ));
        let list = connectors.list(0, Some(2));
        assert_eq!(
            list.accounts[0].connectors[0].identity, None,
            "forgotten, not restored"
        );
    }

    #[test]
    fn a_route_sees_an_account_only_a_failed_read_has_touched_as_never_read() {
        let dir = Dir::new();
        let connectors = dir.connectors();
        connectors.set_accounts(vec![managed(2, "b")]);
        let seen = |slot: u32| {
            connectors
                .route_view()
                .into_iter()
                .find(|seen| seen.slot == slot)
                .unwrap()
        };
        assert_eq!(seen(2).connectors, None, "never read");
        let error = ErrorBody::new(codes::SETTLE_TIMEOUT, "no server settled").unwrap();
        connectors.refresh_failed(&managed(2, "b"), error);
        assert_eq!(seen(2).connectors, None, "a failed read is no read");
        assert!(seen(2).homes_known);
        let servers = [McpServer::new("claude.ai Slack", "needs-auth")];
        let (sources, hints) = (HashMap::new(), HashMap::new());
        let listing = Observed {
            servers: &servers,
            sources: &sources,
            tools: &[],
            hints: &hints,
        };
        connectors.observe_on(
            &managed(2, "b"),
            listing,
            Read::Listing(&ListedRows::default()),
        );
        let rows = seen(2).connectors.expect("read now");
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0].state, ConnectorState::NeedsAuth);
    }

    #[test]
    fn a_failed_refresh_keeps_the_connectors_with_its_error() {
        let dir = Dir::new();
        let connectors = dir.connectors();
        let none = (HashMap::new(), HashMap::new());
        let slack = [McpServer::new("claude.ai Slack", "connected")];
        connectors.observe(seen(&slack, &[], &none), None);
        let error = ErrorBody::new("no_route", "no mcp_status").unwrap();
        connectors.refresh_failed(&Account::default_one(), error.clone());
        let list = connectors.list(0, None);
        assert_eq!(list.connectors.len(), 1);
        assert_eq!(list.accounts[0].error.as_ref(), Some(&error));
        connectors.observe(seen(&slack, &[], &none), None);
        assert_eq!(connectors.list(0, None).accounts[0].error, None);
    }

    #[test]
    fn the_first_url_is_found_in_text_or_a_link() {
        let screen = "Visit\x1b[1m https://claude.ai/oauth?state=s3cret&x=1.\x1b[0m then\n";
        assert_eq!(
            find_url(screen).as_deref(),
            Some("https://claude.ai/oauth?state=s3cret&x=1")
        );
        assert_eq!(
            find_url("go: http://claude.ai/a then https://claude.ai/b").as_deref(),
            Some("http://claude.ai/a")
        );
        let linked = "\x1b]8;;https://claude.ai/l?code=c\x1b\\click here\x1b]8;;\x1b\\\n";
        assert_eq!(
            find_url(linked).as_deref(),
            Some("https://claude.ai/l?code=c")
        );
        assert_eq!(find_url("Authenticating…\nDone.\n"), None);
    }

    #[test]
    fn the_log_never_holds_a_query() {
        assert_eq!(
            without_query("https://claude.ai/oauth?state=s3cret"),
            "https://claude.ai/oauth (its query is not logged)"
        );
        assert_eq!(
            without_query("https://claude.ai/a#frag"),
            "https://claude.ai/a (its query is not logged)"
        );
        assert_eq!(without_query("https://claude.ai/a"), "https://claude.ai/a");
    }
}
