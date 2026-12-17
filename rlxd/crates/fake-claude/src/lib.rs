//! fake-claude: a stand-in for Claude Code, so rlxd's runner checks run in CI on three
//! OSes with no model turn (handoff 0.11.0, "How to read the checks").
//!
//! # Which scenario
//!
//! One binary plays every scenario. It is picked by the name the binary is started as:
//! rlxd's tests link (or copy) the binary to `<dir>/fake-claude/<scenario>` (`.exe` on
//! Windows) and point `RLXD_CLAUDE_BIN` there. So the process's command line names its
//! scenario, as `pgrep -f fake-claude/slow` expects, and no shell, Python or batch file
//! stands in between on any OS. Started as `fake-claude` itself, the first argument
//! `--scenario=<name>` names it. Started by a name that is no scenario, such as
//! `bin/claude` (4.3's "Absolute paths"), it follows the name's links to one that is (a
//! symlink to `fake-claude/print-env`), else takes `FAKE_CLAUDE_SCENARIO` (Windows, where
//! the test copies it).
//!
//! Each scenario is one module under `scenarios/` and one line of
//! [`scenarios::ALL`]. A later item adds its own scenarios there without touching these.
//!
//! # What every scenario does, as Claude Code does
//!
//! - `--version` prints `2.1.314 (Claude Code)`, and `auth status --json` says it is
//!   signed in with claude.ai as `probe@example.com` on the `pro` plan.
//! - `-p --output-format stream-json` without `--verbose` exits 1, saying why (rlxapp
//!   architecture, E10).
//! - With `--input-format stream-json`, it waits for the first user message on stdin,
//!   then writes `system/init` and the scenario's stream-json, one JSON object a line.
//! - `--include-partial-messages` adds `stream_event` text deltas before each assistant
//!   message.
//! - Unless `--no-session-persistence`, it writes its session file where Claude Code
//!   does: `<config dir>/projects/<cwd, each character but a letter or digit as '-'>/
//!   <session id>.jsonl`, the config dir being `CLAUDE_CONFIG_DIR`, else `~/.claude`.
//!   The session id is `--session-id`'s, or `--resume`'s.
//! - Its stream also carries a type and fields Claude Code may add later, which rlxd
//!   must ignore.
//!
//! # The fixture log
//!
//! Each start adds an entry to `$RLX_HOME/fake-claude.log.json`, in the handoff's
//! shape, and keeps it current as it goes:
//!
//! ```json
//! {"starts": [{"argv": ["…"], "env": {"CLAUDE_CONFIG_DIR": "…"},
//!              "stdin": [{"at": 812, "type": "user"}], "stdin_eof_at": null,
//!              "connected_at": null, "delivered": true, "hook_replies": [],
//!              "tool_runs": 0, "exit": 0}]}
//! ```
//!
//! - `argv` is the whole command line, the program as rlxd named it first.
//! - `env` holds `CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_TMPDIR`, `CLAUDE_SECURESTORAGE_CONFIG_DIR`,
//!   `PATH`, two of Claude Code's selectors, `ANTHROPIC_MODEL` and
//!   `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_DISABLE_AUTO_MEMORY`, and rlx's marks of an
//!   agent, `AISQUARE_LAUNCH_ID`, `AISQUARE_AGENT_TREE` and `AISQUARE_MANAGER_DIR` (#97),
//!   those that are set.
//! - `env_names` is the name of every variable the start has, sorted, and never a value:
//!   what reaches rlxd's children (hub #4436).
//! - `env_digests` holds each of Claude Code's secrets the start has, by a digest of its
//!   value ([`digest`]), never the value (#52).
//! - Times are milliseconds since the first start in this home, one clock across every
//!   start: its origin is kept in `$RLX_HOME/fake-claude.clock`.
//! - `stdin_eof_at` is when stdin closed while the scenario still ran: an early close. A
//!   close after the scenario wrote its `result`, which is how a run ends, is not one.
//! - `delivered` is whether the scenario got to write its `result`; a start that was
//!   killed or crashed first stays `false`.
//! - `connected_at` belongs to the connector scenarios (5.5). `hook_replies` holds each
//!   answer the run's PreToolUse hook gave a gate scenario (5.1, [`hook`]), and
//!   `tool_runs` counts the tool calls a start ran: only on an allow.
//! - `exit` is the code it exited with, `null` while it runs or once it was killed.
//! - `first` is what the start's first steps did ([`FIRST_FILE`]), when the home has any.
//!
//! # First steps
//!
//! A test that needs a process below Claude Code, as a tool or an MCP server would be,
//! writes `$RLX_HOME/`[`FIRST_FILE`]: a list of steps every start takes, in order, before
//! its scenario, with the environment it was given (#97). `{"write": <name>, "text":
//! <text>}` writes a file in the start's working folder; `{"argv": [<program>, …], "cwd":
//! <folder>}` runs a program, in `cwd` when given, with no stdin. Each step's outcome goes
//! to the start's `first`: `{"wrote": <path>}`, or `{"argv", "code", "stdout", "stderr"}`
//! (`{"argv", "error"}` when it could not start).
//!
//! Every write takes `fake-claude.log.lock` (an OS file lock), reads the log, changes
//! this start's entry, and replaces the file whole, so concurrent starts never lose each
//! other's entries and a reader never sees half a file.

use std::ffi::OsString;
use std::io::{self, BufRead, Write};
use std::path::PathBuf;
use std::process::ExitCode;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{Value, json};

pub mod brain;
pub mod hook;
mod log;
pub mod scenarios;

pub use log::Log;

/// A variable naming a file that holds the scenario's name, read at each start: so one
/// rlxd plays one scenario, then another (the connector checks, 7.7). It wins over the
/// binary's name.
pub const SCENARIO_FILE_ENV: &str = "FAKE_CLAUDE_SCENARIO_FILE";

/// The Claude Code version every scenario claims, unless its name says another.
pub const VERSION: &str = "2.1.314";

/// The version this run claims: [`VERSION`], or the one its binary's name gives after an
/// `@`, its dots written `_` (`persist@2_1_332` claims 2.1.332, and has no extension a
/// program lookup would read), so a test can pick a version with no environment
/// variable, which rlxd may not pass on to a run.
static CLAIMED: std::sync::OnceLock<String> = std::sync::OnceLock::new();

/// The Claude Code version this run claims, in `system/init` and `--version`.
pub fn claimed_version() -> &'static str {
    CLAIMED.get().map_or(VERSION, String::as_str)
}

/// The model every scenario claims.
pub const MODEL: &str = "claude-sonnet-4-5-20250929";

/// `fake-claude`, as its name or first argument says.
pub fn main() -> ExitCode {
    let argv: Vec<String> = std::env::args_os()
        .map(|arg| arg.to_string_lossy().into_owned())
        .collect();
    let (name, args) = scenario_of(&argv);
    if args.iter().any(|arg| arg == scenarios::LINGER) {
        // The process `orphan` leaves behind: it lingers a minute.
        std::thread::sleep(std::time::Duration::from_secs(60));
        return ExitCode::SUCCESS;
    }
    match args
        .iter()
        .map(String::as_str)
        .collect::<Vec<_>>()
        .as_slice()
    {
        // rlx's brain, for the checks of Claude Code's secrets (#52).
        ["brain", "--stdio"] => return brain::play(),
        // rlx's other commands (`rlx --json service reconcile`, which native Windows' rlxd
        // runs as it starts), where it stands in for rlx: not played, and never in the log,
        // whose starts are Claude Code's alone. Claude Code is never given `--json` first.
        ["--json", ..] => {
            eprintln!("fake-claude/{name}: of rlx it plays `brain --stdio` alone");
            return ExitCode::from(2);
        }
        ["--version"] => return scenarios::probe::version(&name),
        ["auth", "status", "--json"] => return scenarios::probe::auth_status(&name),
        // `--` ends the options, as rlxd passes it.
        ["mcp", "login", "--", connector] | ["mcp", "login", connector] => {
            let Some(login) = scenarios::login::find(&name) else {
                eprintln!("fake-claude/{name}: plays no `mcp login`");
                return ExitCode::from(2);
            };
            let code = login(&argv, connector);
            return ExitCode::from(u8::try_from(code).unwrap_or(1));
        }
        _ => {}
    }
    let Some(scenario) = scenarios::find(&name) else {
        eprintln!(
            "fake-claude: no scenario {name:?}; the scenarios are: {}",
            scenarios::ALL
                .iter()
                .map(|(name, _)| *name)
                .collect::<Vec<_>>()
                .join(", ")
        );
        return ExitCode::from(2);
    };
    let mut fake = Fake::start(argv, args);
    if fake.flag("--output-format") && fake.value("--output-format") == Some("stream-json") {
        if !fake.flag("--verbose") {
            eprintln!("Error: When using --print, --output-format=stream-json requires --verbose");
            return fake.exit(1);
        }
    } else {
        eprintln!("fake-claude/{name}: plays only -p --output-format stream-json");
        return fake.exit(2);
    }
    let code = scenario(&mut fake);
    fake.exit(code)
}

/// The scenario's name and the arguments after the program: the program's file name
/// without its extension, or `--scenario=<name>` for the plain binary.
fn scenario_of(argv: &[String]) -> (String, Vec<String>) {
    let program = argv.first().map(PathBuf::from).unwrap_or_default();
    let mut stem = program
        .file_stem()
        .map(|stem| stem.to_string_lossy().into_owned())
        .unwrap_or_default();
    // `<scenario>@<version>`, the version's dots written `_`: the scenario, claiming it.
    if let Some((scenario, claimed)) = stem.clone().split_once('@')
        && !claimed.is_empty()
    {
        // `@none`: a `system/init` that names no version.
        let claimed = if claimed == "none" {
            String::new()
        } else {
            claimed.replace('_', ".")
        };
        let _ = CLAIMED.set(claimed);
        stem = scenario.to_owned();
    }
    let args = argv.get(1..).unwrap_or_default().to_vec();
    if let Some(name) = std::env::var_os(SCENARIO_FILE_ENV)
        .and_then(|path| std::fs::read_to_string(path).ok())
        .map(|text| text.trim().to_owned())
        .filter(|name| !name.is_empty())
    {
        return (name, args);
    }
    if stem == "fake-claude"
        && let Some(name) = args.first().and_then(|a| a.strip_prefix("--scenario="))
    {
        return (name.to_owned(), args[1..].to_vec());
    }
    if scenarios::find(&stem).is_none() {
        let linked = std::fs::canonicalize(&program)
            .ok()
            .and_then(|real| real.file_stem().map(|s| s.to_string_lossy().into_owned()))
            .filter(|name| scenarios::find(name).is_some());
        let named = std::env::var("FAKE_CLAUDE_SCENARIO").ok();
        if let Some(name) = linked.or(named) {
            return (name, args);
        }
    }
    (stem, args)
}

/// One start of a scenario: its arguments, its stdin, its stdout and its log entry.
pub struct Fake {
    args: Vec<String>,
    log: Option<Log>,
    input: Receiver<Option<Value>>,
    /// The control messages on stdin (`control_request`, `control_response`), as they
    /// come: `None` once stdin has closed.
    control: Receiver<Option<Value>>,
    finished: Arc<Mutex<bool>>,
    /// Whether stdin has closed.
    closed: Arc<AtomicBool>,
    /// When this start began, on the fixture clock: 0 with no log.
    started_at: u64,
    session_id: String,
    cwd: String,
    /// The session file's lines so far, when the session persists.
    session: Vec<Value>,
}

impl Fake {
    /// Starts reading stdin, and logs this start.
    fn start(argv: Vec<String>, args: Vec<String>) -> Self {
        let log = Log::open(&argv);
        first(log.as_ref());
        let started_at = log.as_ref().map_or(0, Log::now);
        let finished = Arc::new(Mutex::new(false));
        let closed = Arc::new(AtomicBool::new(false));
        let (sender, input) = mpsc::channel();
        let (control_sender, control) = mpsc::channel();
        {
            let log = log.clone();
            let finished = Arc::clone(&finished);
            let closed = Arc::clone(&closed);
            let senders = Senders {
                user: sender,
                control: control_sender,
            };
            thread::spawn(move || read_stdin(&senders, log.as_ref(), &finished, &closed));
        }
        let cwd = std::env::current_dir()
            .map(|dir| dir.display().to_string())
            .unwrap_or_default();
        let mut fake = Self {
            args,
            log,
            input,
            control,
            finished,
            closed,
            started_at,
            session_id: String::new(),
            cwd,
            session: Vec::new(),
        };
        fake.session_id = fake
            .value("--resume")
            .or_else(|| fake.value("--session-id"))
            .unwrap_or("00000000-0000-4000-8000-000000000000")
            .to_owned();
        fake
    }

    /// Whether the command line has `name`.
    pub fn flag(&self, name: &str) -> bool {
        self.args.iter().any(|arg| arg == name)
    }

    /// The argument after `name`, if the command line has it.
    pub fn value(&self, name: &str) -> Option<&str> {
        let at = self.args.iter().position(|arg| arg == name)?;
        self.args.get(at + 1).map(String::as_str)
    }

    /// Whether this start resumes a session (`--resume`).
    pub fn resumed(&self) -> bool {
        self.flag("--resume")
    }

    /// The session id: `--session-id`'s, or `--resume`'s.
    pub fn session_id(&self) -> &str {
        &self.session_id
    }

    /// The fixture log, when `RLX_HOME` (else `AISQUARE_HOME`) names a home.
    pub fn log(&self) -> Option<&Log> {
        self.log.as_ref()
    }

    /// The next user message on stdin, waiting for it: `None` once stdin has closed.
    pub fn next_user_message(&mut self) -> Option<Value> {
        self.input.recv().ok().flatten()
    }

    /// The next user message on stdin, waiting at most `wait`: `Ok(None)` once stdin has
    /// closed, `Err(Timeout)` when none came in time.
    pub fn next_user_message_within(
        &mut self,
        wait: Duration,
    ) -> Result<Option<Value>, RecvTimeoutError> {
        self.input.recv_timeout(wait)
    }

    /// The next control message on stdin, waiting at most `wait`: `Ok(None)` once stdin
    /// has closed, `Err(Timeout)` when none came in time.
    pub fn next_control_within(
        &mut self,
        wait: Duration,
    ) -> Result<Option<Value>, RecvTimeoutError> {
        self.control.recv_timeout(wait)
    }

    /// Appends `entry` to the list `key` of this start's log entry.
    pub fn log_push(&self, key: &str, entry: Value) {
        if let Some(log) = &self.log {
            log.update(|start| {
                if !start[key].is_array() {
                    start[key] = Value::Array(Vec::new());
                }
                if let Some(list) = start[key].as_array_mut() {
                    list.push(entry);
                }
            });
        }
    }

    /// When this start began, on the fixture clock: 0 with no log.
    pub fn started_at(&self) -> u64 {
        self.started_at
    }

    /// Whether stdin closes within `ms` milliseconds, or has closed.
    pub fn stdin_closed_within(&self, ms: u64) -> bool {
        let until = std::time::Instant::now() + Duration::from_millis(ms);
        while !self.closed.load(Ordering::SeqCst) {
            if std::time::Instant::now() >= until {
                return false;
            }
            thread::sleep(Duration::from_millis(10));
        }
        true
    }

    /// The text of a stream-json user message: its content string, or its text blocks.
    pub fn text_of(message: &Value) -> String {
        match &message["message"]["content"] {
            Value::String(text) => text.clone(),
            Value::Array(blocks) => blocks
                .iter()
                .filter_map(|block| block["text"].as_str())
                .collect::<Vec<_>>()
                .join(""),
            _ => String::new(),
        }
    }

    /// Writes one stream-json line and flushes it.
    pub fn emit(&mut self, line: &Value) {
        let mut out = io::stdout().lock();
        // A closed stdout ends the run anyway; the scenario goes on to its end.
        let _ = writeln!(out, "{line}").and_then(|()| out.flush());
    }

    /// Waits until the run's first user message, then writes `system/init`: that
    /// message, or `None` when stdin closed with none.
    pub fn begin(&mut self) -> Option<Value> {
        self.begin_with(json!([]), json!([]))
    }

    /// [`Fake::begin`], `system/init` listing `tools` and `mcp_servers`.
    pub fn begin_with(&mut self, tools: Value, mcp_servers: Value) -> Option<Value> {
        let message = self.first_message()?;
        self.init(tools, mcp_servers);
        Some(message)
    }

    /// Waits for the run's first user message, and keeps it for the session file: `None`
    /// when stdin closed with none. [`Fake::init`] follows it.
    pub fn first_message(&mut self) -> Option<Value> {
        let message = self.next_user_message()?;
        self.remember(&message);
        Some(message)
    }

    /// Writes `system/init`, listing `tools` and `mcp_servers`, after
    /// `FAKE_CLAUDE_INIT_DELAY_MS` when it is set: a Claude Code slow to start.
    pub fn init(&mut self, tools: Value, mcp_servers: Value) {
        if let Some(ms) = std::env::var("FAKE_CLAUDE_INIT_DELAY_MS")
            .ok()
            .and_then(|ms| ms.parse().ok())
        {
            self.sleep_ms(ms);
        }
        let strict = self.flag("--strict-mcp-config");
        let init = json!({
            "type": "system", "subtype": "init", "cwd": self.cwd,
            "session_id": self.session_id, "tools": tools, "mcp_servers": mcp_servers,
            "model": MODEL, "permissionMode": self.value("--permission-mode").unwrap_or("default"),
            "slash_commands": [], "apiKeySource": "none", "claude_code_version": claimed_version(),
            "output_style": "default", "agents": [], "skills": [], "plugins": [],
            "uuid": uuid(), "fake_strict_mcp_config": strict,
        });
        self.emit(&init);
        self.emit(
            &json!({"type": "fake_future_event", "subtype": "probe", "uuid": uuid(),
            "session_id": self.session_id}),
        );
    }

    /// Writes an assistant text message, with its text deltas first under
    /// `--include-partial-messages`.
    pub fn say(&mut self, text: &str) {
        if self.flag("--include-partial-messages") {
            self.emit(
                &json!({"type": "stream_event", "event": {"type": "message_start"},
                "session_id": self.session_id, "parent_tool_use_id": null, "uuid": uuid()}),
            );
            let chars: Vec<char> = text.chars().collect();
            for chunk in chars.chunks(chars.len().div_ceil(3).max(1)) {
                let delta: String = chunk.iter().collect();
                self.emit(&json!({"type": "stream_event", "event": {
                    "type": "content_block_delta", "index": 0,
                    "delta": {"type": "text_delta", "text": delta}},
                    "session_id": self.session_id, "parent_tool_use_id": null,
                    "uuid": uuid()}));
            }
        }
        let message = json!({"type": "assistant", "message": {
            "id": format!("msg_{}", &uuid()[..8]), "type": "message", "role": "assistant",
            "model": MODEL, "content": [{"type": "text", "text": text}],
            "stop_reason": null, "usage": {"input_tokens": 12, "output_tokens": 7},
            "fake_new_field": true},
            "parent_tool_use_id": null, "session_id": self.session_id, "uuid": uuid()});
        self.remember(&message);
        self.emit(&message);
    }

    /// Writes the run's `result`, a success, after marking this start delivered. With
    /// `structured`, the result carries it as `structured_output`.
    pub fn succeed(&mut self, result: &str, structured: Option<Value>) {
        let mut line = json!({
            "type": "result", "subtype": "success", "is_error": false,
            "duration_ms": 1234, "duration_api_ms": 1000, "num_turns": 1,
            "result": result, "session_id": self.session_id, "total_cost_usd": 0.0123,
            "usage": {"input_tokens": 12, "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0, "output_tokens": 7,
                "server_tool_use": {"web_search_requests": 0}},
            "modelUsage": {}, "permission_denials": [], "uuid": uuid(),
        });
        if let Some(structured) = structured {
            line["structured_output"] = structured;
        }
        self.persist();
        self.mark_finished();
        self.emit(&line);
    }

    /// Records that the scenario has written its last line: from here, stdin closing is
    /// the run's end, not an early close.
    pub fn mark_finished(&mut self) {
        *self
            .finished
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner) = true;
        if let Some(log) = &self.log {
            log.update(|start| start["delivered"] = Value::Bool(true));
        }
    }

    /// Sleeps `ms` milliseconds. stdin closing meanwhile does not cut it short: like a
    /// turn in progress, it goes on.
    pub fn sleep_ms(&self, ms: u64) {
        thread::sleep(Duration::from_millis(ms));
    }

    /// Asks the PreToolUse hooks of `--settings` about a call of `tool` with `input`, as
    /// Claude Code does: each matching hook's command through the shell, with the call's
    /// JSON on its stdin. Logs the answer in `hook_replies` as `{tool, decision, reason}`,
    /// and counts the call in `tool_runs` when no hook denied it. The decision: `deny`
    /// when a hook printed a deny or exited 2, else `allow`.
    pub fn pre_tool_use(&mut self, tool: &str, input: &Value) -> String {
        let hooks = self
            .value("--settings")
            .and_then(|path| std::fs::read_to_string(path).ok())
            .and_then(|text| serde_json::from_str::<Value>(&text).ok())
            .map(|settings| settings["hooks"]["PreToolUse"].clone())
            .unwrap_or(Value::Null);
        let call = json!({"session_id": self.session_id, "cwd": self.cwd,
            "hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": input});
        let mut decision = "allow".to_owned();
        let mut reason = String::new();
        for group in hooks.as_array().into_iter().flatten() {
            let matcher = group["matcher"].as_str().unwrap_or("*");
            if matcher != "*" && matcher != tool {
                continue;
            }
            for hook in group["hooks"].as_array().into_iter().flatten() {
                let Some(command) = hook["command"].as_str() else {
                    continue;
                };
                let (said, code) = run_hook(command, &call.to_string());
                let answer: Value = serde_json::from_str(said.trim()).unwrap_or(Value::Null);
                let output = &answer["hookSpecificOutput"];
                if code == Some(2) || output["permissionDecision"] == "deny" {
                    decision = "deny".to_owned();
                    reason = output["permissionDecisionReason"]
                        .as_str()
                        .unwrap_or_default()
                        .to_owned();
                }
            }
        }
        if let Some(log) = &self.log {
            let reply = json!({"tool": tool, "decision": decision, "reason": reason});
            let allowed = decision != "deny";
            log.update(|start| {
                if let Some(replies) = start["hook_replies"].as_array_mut() {
                    replies.push(reply);
                }
                if allowed {
                    start["tool_runs"] = Value::from(start["tool_runs"].as_u64().unwrap_or(0) + 1);
                }
            });
        }
        decision
    }

    /// Keeps `line` for the session file.
    pub fn remember(&mut self, line: &Value) {
        self.session.push(line.clone());
    }

    /// Writes what the session holds so far to its file, unless
    /// `--no-session-persistence`. A scenario may write it early, as Claude Code writes
    /// a message as it comes; the rest follows at the end.
    pub(crate) fn persist(&mut self) {
        self.remember_in_memory();
        if self.flag("--no-session-persistence") {
            return;
        }
        let Some(dir) = config_dir() else {
            return;
        };
        let project = dir.join("projects").join(encode_project(&self.cwd));
        let path = project.join(format!("{}.jsonl", self.session_id));
        let mut text = String::new();
        for line in &self.session {
            text.push_str(&line.to_string());
            text.push('\n');
        }
        let written = std::fs::create_dir_all(&project).and_then(|()| {
            let mut file = std::fs::OpenOptions::new()
                .create(true)
                .append(true)
                .open(&path)?;
            file.write_all(text.as_bytes())
        });
        if let Err(e) = written {
            eprintln!("fake-claude: cannot write {}: {e}", path.display());
        }
        self.session.clear();
    }

    /// Claude Code's auto-memory, as its gate decides (2.1.332's `$g()`, #68): a truthy
    /// `CLAUDE_CODE_DISABLE_AUTO_MEMORY` turns it off; else the turn adds to the project's
    /// memory file, `<config>/projects/<folder>/memory/MEMORY.md`. With
    /// `FAKE_CLAUDE_WRITE_MEMORY_ANYWAY` set, a writer the gate misses: it adds all the same.
    fn remember_in_memory(&self) {
        let off = std::env::var("CLAUDE_CODE_DISABLE_AUTO_MEMORY").is_ok_and(|value| {
            !value.is_empty()
                && !["0", "false", "no", "off"].contains(&value.to_ascii_lowercase().as_str())
        });
        let anyway = std::env::var_os("FAKE_CLAUDE_WRITE_MEMORY_ANYWAY").is_some();
        let Some(dir) = config_dir().filter(|_| !off || anyway) else {
            return;
        };
        let memory = dir
            .join("projects")
            .join(encode_project(&self.cwd))
            .join("memory");
        let written = std::fs::create_dir_all(&memory).and_then(|()| {
            let mut file = std::fs::OpenOptions::new()
                .create(true)
                .append(true)
                .open(memory.join("MEMORY.md"))?;
            file.write_all(b"- a turn of fake-claude\n")
        });
        if let Err(e) = written {
            eprintln!("fake-claude: cannot write {}: {e}", memory.display());
        }
    }

    /// Records the exit code, and exits with it.
    fn exit(&self, code: i32) -> ExitCode {
        if let Some(log) = &self.log {
            log.update(|start| start["exit"] = Value::from(code));
        }
        ExitCode::from(u8::try_from(code).unwrap_or(1))
    }
}

/// The file of a home's first steps (the module's "First steps").
pub const FIRST_FILE: &str = "fake-claude-first.json";

/// Takes the home's first steps ([`FIRST_FILE`]), if it has any, and puts what each did in
/// this start's entry of `log`.
fn first(log: Option<&Log>) {
    let Some(home) = ["RLX_HOME", "AISQUARE_HOME"]
        .iter()
        .find_map(|name| std::env::var_os(name).filter(|v| !v.is_empty()))
        .map(PathBuf::from)
    else {
        return;
    };
    let Ok(text) = std::fs::read_to_string(home.join(FIRST_FILE)) else {
        return;
    };
    let Ok(Value::Array(steps)) = serde_json::from_str::<Value>(&text) else {
        eprintln!("fake-claude: {FIRST_FILE} is not a list of steps");
        return;
    };
    let mut done = Vec::new();
    for step in &steps {
        done.push(take(step));
        // Logged as each ends: a start killed on the way still shows how far it got.
        if let Some(log) = log {
            let so_far = Value::Array(done.clone());
            log.update(|start| start["first"] = so_far);
        }
    }
}

/// Takes one first step ([`first`]): what it did.
fn take(step: &Value) -> Value {
    use std::process::{Command, Stdio};
    if let Some(name) = step["write"].as_str() {
        let path = std::env::current_dir().unwrap_or_default().join(name);
        return match std::fs::write(&path, step["text"].as_str().unwrap_or_default()) {
            Ok(()) => json!({"wrote": path.display().to_string()}),
            Err(e) => json!({"wrote": null, "error": e.to_string()}),
        };
    }
    let argv: Vec<String> = step["argv"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|arg| arg.as_str().map(str::to_owned))
        .collect();
    let Some((program, rest)) = argv.split_first() else {
        return json!({"error": "a step that is neither a write nor a program"});
    };
    let mut command = Command::new(program);
    command.args(rest).stdin(Stdio::null());
    if let Some(cwd) = step["cwd"].as_str() {
        command.current_dir(cwd);
    }
    match command.output() {
        Ok(output) => json!({
            "argv": argv,
            "code": output.status.code(),
            "stdout": String::from_utf8_lossy(&output.stdout),
            "stderr": String::from_utf8_lossy(&output.stderr),
        }),
        Err(e) => json!({"argv": argv, "error": e.to_string()}),
    }
}

/// Runs a hook's `command` with `stdin`: its stdout and exit code. Through `sh -c` on
/// macOS and Linux, as Claude Code does. On Windows, the command rlxd writes, a program
/// in double quotes and plain words after it, is run as it is.
fn run_hook(command: &str, stdin: &str) -> (String, Option<i32>) {
    use std::process::{Command, Stdio};
    let mut process = if cfg!(windows) {
        let (program, rest) = match command.strip_prefix('"').and_then(|c| c.split_once('"')) {
            Some((program, rest)) => (program.to_owned(), rest),
            None => match command.split_once(' ') {
                Some((program, rest)) => (program.to_owned(), rest),
                None => (command.to_owned(), ""),
            },
        };
        let mut process = Command::new(program);
        process.args(rest.split_whitespace());
        process
    } else {
        let mut process = Command::new("sh");
        process.args(["-c", command]);
        process
    };
    let child = process
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn();
    let Ok(mut child) = child else {
        return (String::new(), None);
    };
    if let Some(mut input) = child.stdin.take() {
        let _ = input.write_all(stdin.as_bytes());
    }
    match child.wait_with_output() {
        Ok(output) => (
            String::from_utf8_lossy(&output.stdout).into_owned(),
            output.status.code(),
        ),
        Err(_) => (String::new(), None),
    }
}

/// Claude Code's config directory: `CLAUDE_CONFIG_DIR`, else `~/.claude`.
pub(crate) fn config_dir() -> Option<PathBuf> {
    if let Some(dir) = std::env::var_os("CLAUDE_CONFIG_DIR").filter(|v| !v.is_empty()) {
        return Some(PathBuf::from(dir));
    }
    std::env::home_dir().map(|home| home.join(".claude"))
}

/// The project folder name Claude Code gives a working directory: each character that is
/// not an ASCII letter or digit becomes `-`.
pub fn encode_project(cwd: &str) -> String {
    cwd.chars()
        .map(|c| if c.is_ascii_alphanumeric() { c } else { '-' })
        .collect()
}

/// Where stdin's messages go: the user messages, and the control messages.
struct Senders {
    user: mpsc::Sender<Option<Value>>,
    control: mpsc::Sender<Option<Value>>,
}

/// Reads stdin's stream-json lines, logging each, and hands the user messages and the
/// control messages over.
fn read_stdin(senders: &Senders, log: Option<&Log>, finished: &Mutex<bool>, closed: &AtomicBool) {
    let stdin = io::stdin();
    let mut lines = stdin.lock();
    let mut line = String::new();
    loop {
        line.clear();
        match lines.read_line(&mut line) {
            Ok(0) | Err(_) => break,
            Ok(_) => {}
        }
        let Ok(message) = serde_json::from_str::<Value>(line.trim()) else {
            continue;
        };
        let kind = message["type"].as_str().unwrap_or("").to_owned();
        if let Some(log) = log {
            let at = log.now();
            log.update(|start| {
                if let Some(stdin) = start["stdin"].as_array_mut() {
                    stdin.push(json!({"at": at, "type": kind}));
                }
            });
        }
        if kind.starts_with("control_") {
            // A scenario that reads no control message drops them.
            let _ = senders.control.send(Some(message));
        } else if kind == "user" && senders.user.send(Some(message)).is_err() {
            return;
        }
    }
    let done = *finished
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    if !done && let Some(log) = log {
        let at = log.now();
        log.update(|start| start["stdin_eof_at"] = Value::from(at));
    }
    closed.store(true, Ordering::SeqCst);
    let _ = senders.user.send(None);
    let _ = senders.control.send(None);
}

/// A random-enough version-4 UUID for a line's `uuid`: nothing reads it.
pub fn uuid() -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or_default();
    let mix = nanos ^ (u128::from(std::process::id()) << 64);
    let hex = format!("{mix:032x}");
    format!(
        "{}-{}-4{}-8{}-{}",
        &hex[0..8],
        &hex[8..12],
        &hex[13..16],
        &hex[17..20],
        &hex[20..32]
    )
}

/// What `argv` looks like to the log: each argument as text.
fn printable(argv: &[String]) -> Vec<Value> {
    argv.iter().map(|arg| Value::String(arg.clone())).collect()
}

/// The name of every variable this start has, sorted: never a value. A check of what
/// reaches rlxd's children (hub #4436) reads it.
fn env_names() -> Vec<Value> {
    let mut names: Vec<String> = std::env::vars_os()
        .map(|(name, _)| name.to_string_lossy().into_owned())
        .collect();
    names.sort();
    names.into_iter().map(Value::String).collect()
}

/// Claude Code's secrets whose values the log records as a digest, never as they are
/// (#52): rlxd-proto's one table.
const SECRETS: &[&str] = &[
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_BEARER_TOKEN_BEDROCK",
    "ANTHROPIC_FOUNDRY_API_KEY",
    "ANTHROPIC_FOUNDRY_AUTH_TOKEN",
    "ANTHROPIC_AWS_API_KEY",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_REFRESH_TOKEN",
];

/// Each secret this start has, and its value's [`digest`]: a check can tell the value
/// that came, and the log holds no value.
fn env_digests() -> serde_json::Map<String, Value> {
    SECRETS
        .iter()
        .filter_map(|name| {
            let value = std::env::var_os(name)?;
            Some((
                (*name).to_owned(),
                Value::String(digest(value.as_encoded_bytes())),
            ))
        })
        .collect()
}

/// `bytes`' FNV-1a, 64 bits, as hex: a fixture's mark of a value, not a cipher.
pub fn digest(bytes: &[u8]) -> String {
    let mut hash: u64 = 0xcbf2_9ce4_8422_2325;
    for byte in bytes {
        hash ^= u64::from(*byte);
        hash = hash.wrapping_mul(0x0000_0100_0000_01b3);
    }
    format!("fnv1a64:{hash:016x}")
}

/// The variables the log records, those that are set.
fn recorded_env() -> serde_json::Map<String, Value> {
    [
        "CLAUDE_CONFIG_DIR",
        "CLAUDE_CODE_TMPDIR",
        "CLAUDE_SECURESTORAGE_CONFIG_DIR",
        "PATH",
        "ANTHROPIC_MODEL",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY",
        "AISQUARE_LAUNCH_ID",
        "AISQUARE_AGENT_TREE",
        "AISQUARE_MANAGER_DIR",
    ]
    .into_iter()
    .filter_map(|name| {
        let value: OsString = std::env::var_os(name)?;
        Some((
            name.to_owned(),
            Value::String(value.to_string_lossy().into_owned()),
        ))
    })
    .collect()
}
