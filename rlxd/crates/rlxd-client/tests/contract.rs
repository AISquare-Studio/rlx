//! The app contract's socket rows (handoff 0.10.3 rev 7, 7.1, Part R): every call rlxapp
//! makes over rlxd's socket, made through rlxd-client as the app makes it, with the
//! params the handoff gives, and every reply and event validated against its schema in
//! `rlxd/schemas/v1`.
//!
//! ```sh
//! cargo test --manifest-path rlxd/Cargo.toml -p rlxd-client --test contract
//! ```
//!
//! - **One table.** [`ROWS`] is §7.1's socket rows: the shared id (R1 to R10, as Part P's
//!   table has them), the Call and Tag columns verbatim, and each method's params and
//!   reply schemas. Each method has a test named `r<N>_<method>`, and the self-checks fail
//!   the suite when one is missing ([`every_row_has_a_test`]), or when the held tests
//!   aren't exactly the rows §7.1 tags `needs 0.10.2` ([`the_held_set_is_the_handoffs`]):
//!   none of the socket rows, so none is held. Two parts of rows, the fleet and board
//!   topics (3.3) and the fleet's panes (1.8), wait for 0.10.2 and are held as tests of
//!   their own ([`HELD_PARTS`]), outside that set.
//! - **The real entry point.** Each test opens rlxd's socket with
//!   [`rlxd_client::Connection`], says `hello` as rlxapp does, and calls the row's method.
//!   It calls no function of rlxd's.
//! - **Every reply validated.** [`call`] checks the params against the method's params
//!   schema, the reply against `envelope.json`, and its `data` against the method's reply
//!   schema; every event read is checked against `event.json` and its type's schema
//!   ([`assert_event`]).
//! - **A temp home and fake-claude.** Each test has a home of its own ([`home`]): rlxd's
//!   `AISQUARE_HOME`, with `RLX_HOME` unset, and `HOME`, `USERPROFILE`,
//!   `CLAUDE_CONFIG_DIR` and `CLAUDE_SECURESTORAGE_CONFIG_DIR` folders inside it. rlxd
//!   runs fake-claude's scenarios as Claude Code, and fake-claude is the `claude` first on
//!   its `PATH`; rlxd's test harness fails a test before it starts anything that could
//!   start a real one. No test reads the owner's Claude config, connectors or Keychain.
//! - **rlxd's own fixtures.** The harness is rlxd's (`crates/rlxd/tests/common`), shared
//!   rather than copied. Cargo gives a package's tests only its own binaries, so it builds
//!   rlxd's (`rlxd`, `fake-claude`) once per run, with the features rlxd's tests turn on
//!   (`common::test_binaries`). Every test's rlxd stops when its home drops.

#[path = "../../rlxd/tests/common/mod.rs"]
mod common;

use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

use common::runs::{link, run_id};
use common::{TestHome, assert_valid, eventually};
use rlxd_client::proto::{
    Data, HelloParams, PROTOCOL_VERSION, PtySubscribeParams, Role, SubscribeParams,
};
use rlxd_client::{Connection, Home, Incoming, Next, Reply, Subscription};
use serde_json::{Value, json};

// --- The rows --------------------------------------------------------------------------------

/// One row of §7.1 that goes through rlxd's socket.
struct Row {
    /// The id both suites give it (#4359): R1 to R10, in the table's order.
    id: &'static str,
    /// The Call column, verbatim.
    call: &'static str,
    /// The Tag column, verbatim.
    tag: &'static str,
    /// The row's methods, in the Call column's order.
    methods: &'static [Method],
}

/// One method a row calls, and the schemas its params and reply are held to.
struct Method {
    /// The method, as the app sends it.
    name: &'static str,
    /// The schema of its params, when v1 has one.
    params: Option<&'static str>,
    /// The schema of its reply's `data`. `None` for the two streams whose closing reply,
    /// `{seq}`, v1 has no schema for: their events are what is checked ([`end_seq`]).
    reply: Option<&'static str>,
}

const fn method(
    name: &'static str,
    params: Option<&'static str>,
    reply: Option<&'static str>,
) -> Method {
    Method {
        name,
        params,
        reply,
    }
}

/// §7.1's socket rows, as rev 7 (a76e4592) has them.
const ROWS: &[Row] = &[
    Row {
        id: "R1",
        call: "`hello`",
        tag: "independent",
        methods: &[method(
            "hello",
            Some("hello.json"),
            Some("hello-reply.json"),
        )],
    },
    Row {
        id: "R2",
        call: "`gate.pair`",
        tag: "independent",
        methods: &[method("gate.pair", None, Some("gate-pair-reply.json"))],
    },
    Row {
        id: "R3",
        call: "`status`",
        tag: "independent",
        methods: &[method("status", None, Some("status-reply.json"))],
    },
    Row {
        id: "R4",
        call: "`events.subscribe`",
        tag: "independent (fleet and board topics: 3.3)",
        methods: &[method(
            "events.subscribe",
            Some("events-subscribe.json"),
            None,
        )],
    },
    Row {
        id: "R5",
        call: "`space.ensure`, `space.erase`",
        tag: "independent",
        methods: &[
            method(
                "space.ensure",
                Some("space.json"),
                Some("space-ensure-reply.json"),
            ),
            method(
                "space.erase",
                Some("space.json"),
                Some("space-erase-reply.json"),
            ),
        ],
    },
    Row {
        id: "R6",
        call: "`run.start`, `run.decide`, `run.resume`, `run.cancel`, `run.get`, `run.list`, \
               `run.events`",
        tag: "independent",
        methods: &[
            method("run.start", Some("run-start.json"), Some("run-ref.json")),
            method(
                "run.decide",
                Some("run-decide.json"),
                Some("run-decide-reply.json"),
            ),
            method(
                "run.resume",
                Some("run-resume.json"),
                Some("run-resume-reply.json"),
            ),
            method(
                "run.cancel",
                Some("run-ref.json"),
                Some("run-cancel-reply.json"),
            ),
            method("run.get", Some("run-ref.json"), Some("run-get-reply.json")),
            method(
                "run.list",
                Some("run-list.json"),
                Some("run-list-reply.json"),
            ),
            method(
                "run.events",
                Some("run-events.json"),
                Some("run-events-reply.json"),
            ),
        ],
    },
    Row {
        id: "R7",
        call: "`job.put`, `job.delete`, `job.list`, `job.pause`, `job.resume`, `job.run_now`",
        tag: "independent",
        methods: &[
            method("job.put", Some("job-put.json"), Some("job-ref.json")),
            method("job.delete", Some("job-ref.json"), Some("job-ref.json")),
            method(
                "job.list",
                Some("job-list.json"),
                Some("job-list-reply.json"),
            ),
            method("job.pause", Some("job-ref.json"), Some("job-ref.json")),
            method("job.resume", Some("job-ref.json"), Some("job-ref.json")),
            method(
                "job.run_now",
                Some("job-ref.json"),
                Some("job-run-now-reply.json"),
            ),
        ],
    },
    Row {
        id: "R8",
        call: "`connectors.list`, `connectors.call`, `connectors.login`",
        tag: "independent",
        methods: &[
            method(
                "connectors.list",
                Some("connectors-list.json"),
                Some("connectors.json"),
            ),
            method(
                "connectors.call",
                Some("connectors-call.json"),
                Some("connectors-call-reply.json"),
            ),
            method(
                "connectors.login",
                Some("connectors-login.json"),
                Some("connectors-login-reply.json"),
            ),
        ],
    },
    Row {
        id: "R9",
        call: "`pty.list`, `pty.subscribe {read_only: true}`",
        tag: "independent (fleet panes: after 1.8)",
        methods: &[
            method("pty.list", None, Some("pty-list-reply.json")),
            method("pty.subscribe", Some("pty-subscribe.json"), None),
        ],
    },
    Row {
        id: "R10",
        call: "`env.set`, `env.get`",
        tag: "independent",
        methods: &[
            method("env.set", Some("env.json"), Some("env.json")),
            method("env.get", None, Some("env.json")),
        ],
    },
];

/// Methods the tests call to set a row up, which no app row lists: a TUI's PTY.
const SUPPORT: &[Method] = &[
    method("pty.spawn", Some("pty-spawn.json"), Some("pty-ref.json")),
    method("pty.kill", Some("pty-kill.json"), Some("pty-ref.json")),
];

/// The parts of rows that wait for 0.10.2, each held as a test of its own: its name, and
/// the reason its `#[ignore]` gives.
const HELD_PARTS: &[(&str, &str)] = &[
    (
        "r4_events_subscribe_fleet_and_board_topics",
        "needs 0.10.2: #562, #554, #573 (3.3: the fleet and board topics)",
    ),
    (
        "r9_pty_list_fleet_panes",
        "after 1.8: the fleet's panes (needs 0.10.2: #562, #563, #565)",
    ),
];

/// The method `name`, from [`ROWS`] or [`SUPPORT`].
fn schemas_of(name: &str) -> &'static Method {
    ROWS.iter()
        .flat_map(|row| row.methods)
        .chain(SUPPORT)
        .find(|m| m.name == name)
        .unwrap_or_else(|| panic!("{name} is in no row: add it to ROWS or SUPPORT"))
}

/// The test a row's method has: `r<N>_<method>`, `.` as `_`.
fn test_name(row: &Row, method: &Method) -> String {
    format!(
        "{}_{}",
        row.id.to_ascii_lowercase(),
        method.name.replace('.', "_")
    )
}

// --- The app ---------------------------------------------------------------------------------

/// The app's `hello {client}`.
const CLIENT: &str = "rlxapp-contract";

/// The device the app pairs as.
const DEVICE: &str = "rlxapp contract";

/// How long a test waits for an event.
const STREAM_LIMIT: Duration = Duration::from_secs(60);

/// A home of its own for one test: its rlxd plays fake-claude `scenario`, with `envs`
/// set, in gate dev mode (5.1; the test client is unsigned). `HOME`, `USERPROFILE`,
/// `CLAUDE_CONFIG_DIR` and `CLAUDE_SECURESTORAGE_CONFIG_DIR` are folders inside it.
fn home(scenario: &str, envs: &[(&str, &str)]) -> TestHome {
    let home = TestHome::new();
    let claude = link(home.root(), scenario);
    let mut home = home.with_claude(claude);
    for (name, folder) in [
        ("HOME", "user-home"),
        ("USERPROFILE", "user-home"),
        ("CLAUDE_CONFIG_DIR", "claude-config"),
        ("CLAUDE_SECURESTORAGE_CONFIG_DIR", "claude-secure"),
    ] {
        let dir = folder_in(&home, folder);
        home = home.with_env(name, &dir);
    }
    for (name, value) in envs {
        home = home.with_env(name, value);
    }
    home.start_dev();
    home
}

/// `<home>/<name>`, made: its path.
fn folder_in(home: &TestHome, name: &str) -> String {
    let dir = home.root().join(name);
    std::fs::create_dir_all(&dir).unwrap();
    dir.to_str().unwrap().to_owned()
}

/// A `hello` as `role`, from the app's client.
fn hello_params(home: &TestHome, role: Role) -> HelloParams {
    HelloParams::new(home.token(), CLIENT, env!("CARGO_PKG_VERSION"), role).unwrap()
}

/// A connection to `home`'s rlxd that said `hello`: the connection, and the reply's
/// `data`, which must be `ok` and valid.
fn hello_with(home: &TestHome, hello: &HelloParams) -> (Connection, Value) {
    let method = schemas_of("hello");
    assert_valid(
        method.params.unwrap(),
        &serde_json::to_value(hello).unwrap(),
    );
    let mut connection = Connection::open(&Home::at(home.root())).unwrap();
    let reply = connection.hello(hello).unwrap();
    let data = ok_data(method, &reply.line);
    (connection, data)
}

/// The app, as rlxapp is to rlxd: paired as the gate (`gate.pair`, 5.1), then connected
/// with `hello {role: "app", gate_credential}`. Its connection is the gate while it lives.
struct App {
    credential: String,
    connection: Connection,
}

impl App {
    /// Pairs as rlxapp does on its first run, from a `cli` connection, as no device is
    /// paired yet: the app, and `gate.pair`'s reply.
    fn pair(home: &TestHome) -> (Self, Value) {
        let (mut pairing, _) = hello_with(home, &hello_params(home, Role::Cli));
        let paired = call(&mut pairing, "gate.pair", json!({"device": DEVICE}));
        let credential = paired["gate_credential"].as_str().unwrap().to_owned();
        let connection = Self::connect_with(home, &credential);
        (
            Self {
                credential,
                connection,
            },
            paired,
        )
    }

    /// The app, paired.
    fn new(home: &TestHome) -> Self {
        Self::pair(home).0
    }

    fn connect_with(home: &TestHome, credential: &str) -> Connection {
        let hello = hello_params(home, Role::App)
            .with_gate_credential(credential)
            .unwrap();
        hello_with(home, &hello).0
    }

    /// Another of the app's connections: for a stream, or a call that waits.
    fn connect(&self, home: &TestHome) -> Connection {
        Self::connect_with(home, &self.credential)
    }

    /// `method params` on the app's connection: its reply's `data` ([`call`]).
    fn call(&mut self, method: &str, params: Value) -> Value {
        call(&mut self.connection, method, params)
    }

    /// The events of `topics` from `since`, followed, on a connection of its own.
    fn watch(&self, home: &TestHome, topics: &[&str], since: u64) -> Stream {
        let params = SubscribeParams::new()
            .with_topics(topics.iter().copied())
            .unwrap()
            .with_since(since)
            .with_follow(true);
        subscribe(self.connect(home), &params)
    }

    /// `status`'s `seq` now: where a watch starts.
    fn seq(&mut self) -> u64 {
        self.call("status", json!({}))["seq"].as_u64().unwrap()
    }
}

/// `method params` on `connection`: the params checked against the method's schema, the
/// reply against `envelope.json`, `ok`, and its `data` against the method's reply schema.
/// The `data`.
fn call(connection: &mut Connection, method: &str, params: Value) -> Value {
    let schemas = schemas_of(method);
    if let Some(schema) = schemas.params {
        assert_valid(schema, &params);
    }
    let reply = connection
        .request(method, object(params))
        .unwrap_or_else(|e| panic!("{method}: {e}"));
    ok_data(schemas, &reply.line)
}

/// The `data` of the reply `line` to `method`: valid against `envelope.json`, `ok`, and
/// valid against the method's reply schema.
fn ok_data(method: &Method, line: &str) -> Value {
    let envelope: Value = serde_json::from_str(line).unwrap();
    assert_valid("envelope.json", &envelope);
    assert_eq!(envelope["ok"], true, "{}: {line}", method.name);
    assert!(envelope["id"].is_u64(), "{}: no id: {line}", method.name);
    let data = envelope["data"].clone();
    if let Some(schema) = method.reply {
        assert_valid(schema, &data);
    }
    data
}

fn object(params: Value) -> Data {
    match params {
        Value::Object(map) => map,
        other => panic!("params are an object, not {other}"),
    }
}

// --- Streams ---------------------------------------------------------------------------------

/// One frame of a stream: an event's line, or the reply that ends it.
enum Frame {
    Event(String),
    End(String),
    Failed(String),
}

/// An event stream, read on a thread of its own so that a wait can time out. Every event
/// is checked as it is read ([`assert_event`]).
struct Stream {
    frames: mpsc::Receiver<Frame>,
    /// Every event read so far.
    seen: Vec<Value>,
    /// The reply that ended the stream, once read.
    end: Option<String>,
}

impl Stream {
    /// Reads `next` until it gives the stream's end, on a thread of its own.
    fn read(mut next: impl FnMut() -> Frame + Send + 'static) -> Self {
        let (frames, receiver) = mpsc::channel();
        thread::spawn(move || {
            loop {
                let frame = next();
                let last = !matches!(frame, Frame::Event(_));
                if frames.send(frame).is_err() || last {
                    break;
                }
            }
        });
        Self {
            frames: receiver,
            seen: Vec::new(),
            end: None,
        }
    }

    /// The next event, checked, or `None` once the stream has ended.
    fn next(&mut self) -> Option<Value> {
        if self.end.is_some() {
            return None;
        }
        match self.frames.recv_timeout(STREAM_LIMIT) {
            Ok(Frame::Event(line)) => {
                let event = assert_event(&line);
                self.seen.push(event.clone());
                Some(event)
            }
            Ok(Frame::End(line)) => {
                self.end = Some(line);
                None
            }
            Ok(Frame::Failed(error)) => panic!("the stream failed: {error}: {:#?}", self.seen),
            Err(_) => panic!(
                "no event for {} s: {:#?}",
                STREAM_LIMIT.as_secs(),
                self.seen
            ),
        }
    }

    /// Reads until an event satisfies `done`: that event.
    fn until(&mut self, what: &str, done: impl Fn(&Value) -> bool) -> Value {
        let deadline = Instant::now() + STREAM_LIMIT;
        loop {
            assert!(Instant::now() < deadline, "never: {what}: {:#?}", self.seen);
            match self.next() {
                Some(event) if done(&event) => return event,
                Some(_) => {}
                None => panic!("the stream ended before {what}: {:?}", self.end),
            }
        }
    }

    /// Reads to the end: the events, and the ending reply's line.
    fn read_to_end(&mut self) -> (Vec<Value>, String) {
        let from = self.seen.len();
        while self.next().is_some() {}
        (self.seen[from..].to_vec(), self.end.clone().unwrap())
    }

    /// Reads until run `r` ends (`run.done`, `run.failed` or `run.needs_you`): its end.
    fn run_end(&mut self, r: &str) -> Value {
        self.until(&format!("the end of run {r}"), |e| {
            e["data"]["run_id"] == r
                && ["run.done", "run.failed", "run.needs_you"]
                    .contains(&e["type"].as_str().unwrap_or(""))
        })
    }
}

/// `events.subscribe params` on `connection`, the params checked: the stream.
fn subscribe(connection: Connection, params: &SubscribeParams) -> Stream {
    let schemas = schemas_of("events.subscribe");
    assert_valid(
        schemas.params.unwrap(),
        &serde_json::to_value(params).unwrap(),
    );
    of_subscription(connection.subscribe(params).unwrap())
}

fn of_subscription(mut subscription: Subscription) -> Stream {
    Stream::read(move || match subscription.next_frame() {
        Ok(Next::Event(event)) => Frame::Event(event.line),
        Ok(Next::End(reply)) => Frame::End(reply.line),
        Err(e) => Frame::Failed(e.to_string()),
    })
}

/// The `seq` of a subscription's closing reply `line`, `{seq}`: the last seq the stream
/// covered. v1 has no schema for it, so it is checked here: the envelope, `ok`, and
/// `data` an object holding `seq` only, an unsigned integer.
fn end_seq(method: &str, line: &str) -> u64 {
    let data = ok_data(schemas_of(method), line);
    let keys: Vec<&String> = data.as_object().unwrap().keys().collect();
    assert_eq!(keys, ["seq"], "{method}'s end: {line}");
    data["seq"].as_u64().unwrap()
}

/// Checks the event `line`: `event.json`, and its type's schema. The event.
fn assert_event(line: &str) -> Value {
    let event: Value = serde_json::from_str(line).unwrap();
    assert_valid("event.json", &event);
    let r#type = event["type"].as_str().unwrap();
    match event["topic"].as_str().unwrap() {
        "run" | "needs_you" => assert_valid("run-event.json", &event),
        "job" => assert_valid("job-event.json", &event),
        _ => {}
    }
    let data_schema = match r#type {
        "pty.snapshot" => Some("pty-screen-reply.json"),
        "pty.output" => Some("pty-output.json"),
        "pty.exited" => Some("pty-exited.json"),
        "connector.added" | "connector.removed" => Some("connector-id.json"),
        "connector.changed" => Some("connector-changed.json"),
        "connector.login.open_url" => Some("connector-login-open-url.json"),
        "connector.login.waiting" => Some("connector-login-waiting.json"),
        "connector.login.done" => Some("connector-login-done.json"),
        "connector.login.error" => Some("connector-login-error.json"),
        "settings.changed" | "settings.deleted" => Some("settings-changed.json"),
        hook if hook.starts_with("hook.") => Some("hook-event.json"),
        _ => None,
    };
    if let Some(schema) = data_schema {
        assert_valid(schema, &event["data"]);
    }
    event
}

/// The run of `params`, given a new `run_id`, started by the app: its id.
fn start(app: &mut App, params: &Value) -> String {
    let r = run_id();
    let mut params = params.clone();
    params["run_id"] = json!(r);
    let started = app.call("run.start", params);
    assert_eq!(started["run_id"], r.as_str());
    r
}

/// A task of fake-claude's `prompt`, with no tools, in the default space.
fn task(prompt: &str) -> Value {
    json!({"kind": "task", "prompt": prompt, "mount": {"kind": "no_tools"}, "space": "default"})
}

/// A task of the gate scenario `scenario`, mounting Slack (5.1).
fn gated_task(scenario: &str) -> Value {
    json!({"kind": "task", "prompt": scenario, "space": "default",
        "mount": {"kind": "connectors", "connectors": [SLACK]}})
}

/// A home playing `hello`, its app paired, and one task run to its end: the run's id.
fn one_run() -> (TestHome, App, String) {
    let home = home("hello", &[]);
    let mut app = App::new(&home);
    let since = app.seq();
    let mut watch = app.watch(&home, &["run"], since);
    let r = start(&mut app, &task("hi"));
    assert_eq!(watch.run_end(&r)["type"], "run.done");
    (home, app, r)
}

const SLACK: &str = "claude.ai Slack";

// --- R1 to R3: hello, gate.pair, status ------------------------------------------------------

#[test]
fn r1_hello() {
    let home = home("hello", &[]);
    let app = App::new(&home);
    eventually("the app holds the gate", || home.app_clients() == 1);
    // As rlxapp says it at each connect (7.2, 4.3): role app, its credential, and the
    // environment its runs get, every value a folder of the home.
    let env = BTreeMap::from([
        ("PATH".to_owned(), folder_in(&home, "app-bin")),
        (
            "CLAUDE_CONFIG_DIR".to_owned(),
            folder_in(&home, "claude-config"),
        ),
        (
            "CLAUDE_SECURESTORAGE_CONFIG_DIR".to_owned(),
            folder_in(&home, "claude-secure"),
        ),
    ]);
    let hello = hello_params(&home, Role::App)
        .with_gate_credential(&app.credential)
        .unwrap()
        .with_env(env.clone());
    let (mut connection, data) = hello_with(&home, &hello);
    assert_eq!(data["protocol_version"], PROTOCOL_VERSION);
    assert!(
        data["protocol_versions"]
            .as_array()
            .unwrap()
            .contains(&json!(PROTOCOL_VERSION)),
        "{data}"
    );
    eventually("the second app connection counts", || {
        home.app_clients() == 2
    });
    let stored = call(&mut connection, "env.get", json!({}));
    assert_eq!(stored, json!(env), "hello's env is what env.get reads back");
}

#[test]
fn r2_gate_pair() {
    let home = home("hello", &[]);
    let (_app, paired) = App::pair(&home);
    assert_eq!(paired["device"], DEVICE);
    assert_eq!(paired["route"], "local");
    eventually("the credential made the app the gate", || {
        home.app_clients() == 1
    });
    // Pairing again presents the current credential (5.1), and mints another.
    let (mut cli, _) = hello_with(&home, &hello_params(&home, Role::Cli));
    let again = call(
        &mut cli,
        "gate.pair",
        json!({"device": DEVICE, "gate_credential": paired["gate_credential"]}),
    );
    assert_eq!(again["device"], DEVICE);
    assert_ne!(again["gate_credential"], paired["gate_credential"]);
}

#[test]
fn r3_status() {
    let home = home("hello", &[]);
    let mut app = App::new(&home);
    let status = app.call("status", json!({}));
    assert_eq!(status["protocol_version"], PROTOCOL_VERSION);
    assert_eq!(status["clients"]["app"], 1, "{status:#}");
    assert!(status["seq"].is_u64(), "{status:#}");
}

// --- R4: events.subscribe --------------------------------------------------------------------

#[test]
fn r4_events_subscribe() {
    let (home, app, r) = one_run();
    // The replay of every topic from the start, unfollowed (`follow` is the default): it
    // ends with `{seq}`.
    let params = SubscribeParams::new().with_since(0).with_follow(false);
    let mut replay = subscribe(app.connect(&home), &params);
    let (events, end) = replay.read_to_end();
    let last = end_seq("events.subscribe", &end);
    let seqs: Vec<u64> = events.iter().map(|e| e["seq"].as_u64().unwrap()).collect();
    assert!(seqs.windows(2).all(|w| w[0] < w[1]), "{seqs:?}");
    assert_eq!(seqs.last(), Some(&last), "{events:#?}");
    assert_eq!(events[0]["type"], "daemon.started", "{events:#?}");
    let ours: Vec<&Value> = events
        .iter()
        .filter(|e| e["topic"] == "run" && e["data"]["run_id"] == r.as_str())
        .collect();
    let run_seqs: Vec<u64> = ours
        .iter()
        .map(|e| e["data"]["run_seq"].as_u64().unwrap())
        .collect();
    assert!(!run_seqs.is_empty(), "{events:#?}");
    assert!(run_seqs.windows(2).all(|w| w[0] < w[1]), "{run_seqs:?}");
    assert_eq!(ours.last().unwrap()["type"], "run.done");
    assert_valid(
        "run-event-list.json",
        &Value::Array(ours.into_iter().cloned().collect()),
    );
}

#[test]
#[ignore = "needs 0.10.2: #562, #554, #573 (3.3: the fleet and board topics)"]
fn r4_events_subscribe_fleet_and_board_topics() {
    // Un-holding this: make a fleet agent and a board change here (1.8, 3.3), and check
    // that their events come, each valid against the schemas 3.3 adds.
    let home = home("hello", &[]);
    let app = App::new(&home);
    let params = SubscribeParams::new()
        .with_topics(["fleet", "board"])
        .unwrap()
        .with_since(0)
        .with_follow(false);
    let mut replay = subscribe(app.connect(&home), &params);
    let (events, end) = replay.read_to_end();
    end_seq("events.subscribe", &end);
    assert!(
        events
            .iter()
            .any(|e| e["topic"] == "fleet" || e["topic"] == "board"),
        "{events:#?}"
    );
}

// --- R5: spaces -------------------------------------------------------------------------------

#[test]
fn r5_space_ensure() {
    let home = home("hello", &[]);
    let mut app = App::new(&home);
    let space = app.call("space.ensure", json!({"name": "contract"}));
    assert_eq!(space["name"], "contract");
    let path = PathBuf::from(space["path"].as_str().unwrap());
    assert!(path.is_absolute() && path.is_dir(), "{space:#}");
    // Ensuring it again is the same space.
    assert_eq!(app.call("space.ensure", json!({"name": "contract"})), space);
}

#[test]
fn r5_space_erase() {
    let home = home("hello", &[]);
    let mut app = App::new(&home);
    let space = app.call("space.ensure", json!({"name": "contract"}));
    let path = PathBuf::from(space["path"].as_str().unwrap());
    std::fs::write(path.join("note.txt"), "made in the space").unwrap();
    let erased = app.call("space.erase", json!({"name": "contract"}));
    assert!(!path.exists(), "{erased:#}");
    assert!(
        erased["removed"]
            .as_array()
            .unwrap()
            .iter()
            .any(|p| Path::new(p.as_str().unwrap()) == path),
        "{erased:#}"
    );
}

// --- R6: runs ---------------------------------------------------------------------------------

#[test]
fn r6_run_start() {
    let home = home("hello", &[]);
    let mut app = App::new(&home);
    let since = app.seq();
    let mut watch = app.watch(&home, &["run"], since);
    let r = start(&mut app, &task("hi"));
    let done = watch.run_end(&r);
    assert_eq!(done["type"], "run.done", "{:#?}", watch.seen);
}

#[test]
fn r6_run_decide() {
    let home = home("gate", &[("RLXD_TEST_HOOK", "1")]);
    let mut app = App::new(&home);
    let since = app.seq();
    let mut watch = app.watch(&home, &["run"], since);
    let r = start(&mut app, &gated_task("slack-send"));
    let asked = watch.until("the call reaches the app", |e| {
        e["type"] == "run.tool_call" && e["data"]["run_id"] == r.as_str()
    });
    let call_id = asked["data"]["call_id"].clone();
    let decided = app.call(
        "run.decide",
        json!({"run_id": r, "call_id": call_id, "decision": "allow",
            "reason": "the contract test allows it"}),
    );
    assert_eq!(decided["run_id"], r.as_str());
    assert_eq!(decided["call_id"], call_id);
    assert_eq!(decided["decision"], "allow");
    assert_eq!(watch.run_end(&r)["type"], "run.done", "{:#?}", watch.seen);
}

#[test]
fn r6_run_resume() {
    let home = home("asks", &[]);
    let mut app = App::new(&home);
    let since = app.seq();
    let mut watch = app.watch(&home, &["run", "needs_you"], since);
    let mut params = task("post the standup");
    params["needs_you_when"] =
        json!({"pointer": "/status", "equals": "needs_you", "question_pointer": "/question"});
    let r = start(&mut app, &params);
    assert_eq!(watch.run_end(&r)["type"], "run.needs_you");
    let resumed = app.call("run.resume", json!({"run_id": r, "reply": "#dev"}));
    assert_eq!(resumed["run_id"], r.as_str());
    assert_eq!(resumed["attempt"], 2);
    assert_eq!(watch.run_end(&r)["type"], "run.done", "{:#?}", watch.seen);
}

#[test]
fn r6_run_cancel() {
    let home = home("slow", &[]);
    let mut app = App::new(&home);
    let since = app.seq();
    let mut watch = app.watch(&home, &["run"], since);
    let r = start(&mut app, &task("hi"));
    watch.until("the run starts", |e| {
        e["type"] == "run.started" && e["data"]["run_id"] == r.as_str()
    });
    let cancelled = app.call("run.cancel", json!({"run_id": r}));
    assert_eq!(cancelled["run_id"], r.as_str());
    assert_eq!(cancelled["cancelled"], true, "{cancelled:#}");
    watch.run_end(&r);
}

#[test]
fn r6_run_get() {
    let (_home, mut app, r) = one_run();
    let run = app.call("run.get", json!({"run_id": r}));
    assert_eq!(run["run_id"], r.as_str());
    assert_eq!(run["state"], "done", "{run:#}");
}

#[test]
fn r6_run_list() {
    let (_home, mut app, r) = one_run();
    let list = app.call("run.list", json!({}));
    let runs = list["runs"].as_array().unwrap();
    assert!(
        runs.iter().any(|run| run["run_id"] == r.as_str()),
        "{list:#}"
    );
}

#[test]
fn r6_run_events() {
    let (home, app, r) = one_run();
    let params = json!({"run_id": r});
    let schemas = schemas_of("run.events");
    assert_valid(schemas.params.unwrap(), &params);
    let mut connection = app.connect(&home);
    connection.send("run.events", object(params)).unwrap();
    let mut stream = Stream::read(move || match connection.read_incoming() {
        Ok(Incoming::Event(event)) => Frame::Event(event.line),
        Ok(Incoming::Reply(Reply { line, .. })) => Frame::End(line),
        Err(e) => Frame::Failed(e.to_string()),
    });
    let (events, end) = stream.read_to_end();
    let ended = ok_data(schemas, &end);
    assert_eq!(ended["run_id"], r.as_str());
    let run_seqs: Vec<u64> = events
        .iter()
        .map(|e| {
            assert_eq!(e["data"]["run_id"], r.as_str(), "{e}");
            e["data"]["run_seq"].as_u64().unwrap()
        })
        .collect();
    assert_eq!(run_seqs.first(), Some(&1), "{events:#?}");
    assert!(run_seqs.windows(2).all(|w| w[0] < w[1]), "{run_seqs:?}");
    assert_eq!(
        Some(&ended["last_run_seq"].as_u64().unwrap()),
        run_seqs.last()
    );
    assert_eq!(events.last().unwrap()["type"], "run.done");
}

// --- R7: the scheduler ------------------------------------------------------------------------

/// A run job `id`, firing once a year, so it fires in no test unless asked to.
fn job(id: &str) -> Value {
    json!({"job_id": id, "type": "run", "schedule": {"cron": "0 0 1 1 *", "tz": "UTC"},
        "run": task("hi"), "catch_up": "skip", "enabled": true})
}

/// A home playing `hello`, its app paired, with job `contract` put.
fn one_job() -> (TestHome, App) {
    let home = home("hello", &[]);
    let mut app = App::new(&home);
    let put = app.call("job.put", job("contract"));
    assert_eq!(put["job_id"], "contract");
    (home, app)
}

/// Job `id` as `job.list` lists it.
fn listed(app: &mut App, id: &str) -> Value {
    let list = app.call("job.list", json!({}));
    list["jobs"]
        .as_array()
        .unwrap()
        .iter()
        .find(|job| job["job_id"] == id)
        .cloned()
        .unwrap_or(Value::Null)
}

#[test]
fn r7_job_put() {
    let (home, mut app) = one_job();
    let since = app.seq();
    let mut watch = app.watch(&home, &["job"], since);
    let mut changed = job("contract");
    changed["schedule"] = json!({"every_minutes": 600});
    assert_eq!(app.call("job.put", changed)["job_id"], "contract");
    let put = watch.until("job.put", |e| e["type"] == "job.put");
    assert_eq!(put["data"]["job_id"], "contract");
    assert_eq!(
        listed(&mut app, "contract")["schedule"],
        json!({"every_minutes": 600})
    );
}

#[test]
fn r7_job_delete() {
    let (_home, mut app) = one_job();
    let deleted = app.call("job.delete", json!({"job_id": "contract"}));
    assert_eq!(deleted["job_id"], "contract");
    assert_eq!(listed(&mut app, "contract"), Value::Null);
}

#[test]
fn r7_job_list() {
    let (_home, mut app) = one_job();
    let job = listed(&mut app, "contract");
    assert_eq!(job["type"], "run", "{job:#}");
    assert_eq!(job["enabled"], true, "{job:#}");
    assert_eq!(job["paused"], false, "{job:#}");
}

#[test]
fn r7_job_pause() {
    let (_home, mut app) = one_job();
    let paused = app.call("job.pause", json!({"job_id": "contract"}));
    assert_eq!(paused["job_id"], "contract");
    assert_eq!(listed(&mut app, "contract")["paused"], true);
}

#[test]
fn r7_job_resume() {
    let (_home, mut app) = one_job();
    app.call("job.pause", json!({"job_id": "contract"}));
    let resumed = app.call("job.resume", json!({"job_id": "contract"}));
    assert_eq!(resumed["job_id"], "contract");
    assert_eq!(listed(&mut app, "contract")["paused"], false);
}

#[test]
fn r7_job_run_now() {
    let (home, mut app) = one_job();
    let since = app.seq();
    let mut watch = app.watch(&home, &["job", "run"], since);
    let now = app.call("job.run_now", json!({"job_id": "contract"}));
    assert_eq!(now["job_id"], "contract");
    let r = now["run_id"].as_str().unwrap().to_owned();
    let fired = watch.until("job.fired", |e| e["type"] == "job.fired");
    assert_eq!(fired["data"]["run_id"], r.as_str());
    assert_eq!(fired["data"]["cause"], "run_now");
    assert_eq!(watch.run_end(&r)["type"], "run.done", "{:#?}", watch.seen);
}

// --- R8: connectors ---------------------------------------------------------------------------

#[test]
fn r8_connectors_list() {
    // A run first, whose `system/init` lists Slack connected: what the list then knows.
    let home = home("init-connectors", &[]);
    let mut app = App::new(&home);
    let since = app.seq();
    let mut watch = app.watch(&home, &["run"], since);
    let mut params = gated_task("digest");
    params["needs_connectors"] = json!([SLACK]);
    let r = start(&mut app, &params);
    assert_eq!(watch.run_end(&r)["type"], "run.done", "{:#?}", watch.seen);
    let list = app.call("connectors.list", json!({}));
    let slack = list["connectors"]
        .as_array()
        .unwrap()
        .iter()
        .find(|c| c["id"] == SLACK)
        .unwrap_or_else(|| panic!("no Slack: {list:#}"));
    assert_eq!(slack["status"], "connected", "{list:#}");
}

#[test]
fn r8_connectors_call() {
    let home = home("mcp-direct", &[("RLXD_TEST_CONNECTORS_CALL", "1")]);
    let mut app = App::new(&home);
    let since = app.seq();
    let mut watch = app.watch(&home, &["run"], since);
    // The call waits for the app's decision: it is made on a connection of its own.
    let r = run_id();
    let params = json!({"run_id": r, "connector": SLACK,
        "tool": "mcp__claude_ai_Slack__slack_search_public", "input": {"query": "probe"}});
    let mut caller = app.connect(&home);
    let calling = thread::spawn(move || call(&mut caller, "connectors.call", params));
    let asked = watch.until("the call reaches the app", |e| {
        e["type"] == "run.tool_call" && e["data"]["run_id"] == r.as_str()
    });
    app.call(
        "run.decide",
        json!({"run_id": r, "call_id": asked["data"]["call_id"], "decision": "allow",
            "reason": "the contract test allows it"}),
    );
    let reply = calling.join().unwrap();
    assert_eq!(reply["run_id"], r.as_str());
    assert_eq!(reply["decision"], "allow");
    assert_eq!(reply["model_turns"], 0);
    assert!(reply["content"].is_array(), "{reply:#}");
}

#[test]
fn r8_connectors_login() {
    let home = home("mcp-login", &[]);
    let mut app = App::new(&home);
    let since = app.seq();
    let mut watch = app.watch(&home, &["connector"], since);
    let login = app.call("connectors.login", json!({"id": SLACK}));
    let login_id = login["login_id"].clone();
    let done = watch.until("the login ends", |e| {
        e["data"]["login_id"] == login_id
            && ["connector.login.done", "connector.login.error"]
                .contains(&e["type"].as_str().unwrap_or(""))
    });
    assert_eq!(done["type"], "connector.login.done", "{:#?}", watch.seen);
    let steps: Vec<&str> = watch
        .seen
        .iter()
        .filter(|e| e["data"]["login_id"] == login_id)
        .map(|e| e["type"].as_str().unwrap())
        .collect();
    assert_eq!(
        steps,
        [
            "connector.login.open_url",
            "connector.login.waiting",
            "connector.login.done"
        ]
    );
}

// --- R9: PTYs, read-only ----------------------------------------------------------------------

/// A program that says `ready` and waits 30 s, on this OS.
fn ready_argv() -> Value {
    if cfg!(windows) {
        json!(["cmd", "/c", "echo ready & timeout /t 30"])
    } else {
        json!(["sh", "-c", "echo ready; sleep 30"])
    }
}

/// A home with a PTY that a TUI started (1.4), and its app paired: the TUI's connection,
/// and the PTY's id.
fn one_pty() -> (TestHome, App, Connection, String) {
    let home = home("hello", &[]);
    let app = App::new(&home);
    let (mut tui, _) = hello_with(&home, &hello_params(&home, Role::Tui));
    let spawned = call(
        &mut tui,
        "pty.spawn",
        json!({"argv": ready_argv(), "cols": 80, "rows": 24, "label": "contract"}),
    );
    let id = spawned["pty_id"].as_str().unwrap().to_owned();
    (home, app, tui, id)
}

#[test]
fn r9_pty_list() {
    let (_home, mut app, _tui, id) = one_pty();
    let list = app.call("pty.list", json!({}));
    let pty = list["ptys"]
        .as_array()
        .unwrap()
        .iter()
        .find(|p| p["pty_id"] == id.as_str())
        .unwrap_or_else(|| panic!("no {id}: {list:#}"));
    assert_eq!(pty["label"], "contract", "{list:#}");
    assert_eq!(pty["exited"], false, "{list:#}");
}

#[test]
fn r9_pty_subscribe() {
    let (home, app, mut tui, id) = one_pty();
    let params = PtySubscribeParams::new(&id, true).unwrap();
    let schemas = schemas_of("pty.subscribe");
    assert_valid(
        schemas.params.unwrap(),
        &serde_json::to_value(&params).unwrap(),
    );
    assert_eq!(serde_json::to_value(&params).unwrap()["read_only"], true);
    let mut watching = of_subscription(app.connect(&home).subscribe_pty(&params).unwrap());
    let snapshot = watching.next().expect("the screen first");
    assert_eq!(snapshot["type"], "pty.snapshot", "{snapshot:#}");
    assert_eq!(snapshot["data"]["pty_id"], id.as_str());
    call(&mut tui, "pty.kill", json!({"pty_id": id}));
    let (events, end) = watching.read_to_end();
    end_seq("pty.subscribe", &end);
    let exited = events
        .iter()
        .find(|e| e["type"] == "pty.exited")
        .unwrap_or_else(|| panic!("no pty.exited: {events:#?}"));
    assert_eq!(exited["data"]["pty_id"], id.as_str());
}

#[test]
#[ignore = "after 1.8: the fleet's panes (needs 0.10.2: #562, #563, #565)"]
fn r9_pty_list_fleet_panes() {
    // Un-holding this: start a fleet agent here (1.8), and check that pty.list lists its
    // pane and that the app can watch it read-only.
    let home = home("hello", &[]);
    let mut app = App::new(&home);
    let list = app.call("pty.list", json!({}));
    assert!(
        !list["ptys"].as_array().unwrap().is_empty(),
        "a fleet agent's pane: {list:#}"
    );
}

// --- R10: the app's environment ---------------------------------------------------------------

/// The environment the app gives its runs (4.3): every value a folder of the home.
fn app_env(home: &TestHome) -> Value {
    json!({
        "PATH": folder_in(home, "app-bin"),
        "CLAUDE_CONFIG_DIR": folder_in(home, "claude-config"),
        "CLAUDE_SECURESTORAGE_CONFIG_DIR": folder_in(home, "claude-secure"),
    })
}

#[test]
fn r10_env_set() {
    let home = home("hello", &[]);
    let mut app = App::new(&home);
    let env = app_env(&home);
    assert_eq!(app.call("env.set", env.clone()), env);
}

#[test]
fn r10_env_get() {
    let home = home("hello", &[]);
    let mut app = App::new(&home);
    let env = app_env(&home);
    app.call("env.set", env.clone());
    assert_eq!(app.call("env.get", json!({})), env);
}

// --- The self-checks --------------------------------------------------------------------------

/// This file's tests: each `#[test]` fn's name, and its `#[ignore]` reason when it has one.
fn tests_here() -> BTreeMap<String, Option<String>> {
    let source = include_str!("contract.rs");
    let mut tests = BTreeMap::new();
    let (mut is_test, mut ignored) = (false, None);
    for line in source.lines().map(str::trim) {
        if line == "#[test]" {
            is_test = true;
        } else if let Some(reason) = line
            .strip_prefix("#[ignore = \"")
            .and_then(|rest| rest.strip_suffix("\"]"))
        {
            ignored = Some(reason.to_owned());
        } else if let Some(rest) = line.strip_prefix("fn ") {
            if is_test {
                let name = rest.split('(').next().unwrap().to_owned();
                tests.insert(name, ignored.take());
            }
            (is_test, ignored) = (false, None);
        }
    }
    tests
}

#[test]
fn every_row_has_a_test() {
    let tests = tests_here();
    let mut missing = Vec::new();
    for row in ROWS {
        for method in row.methods {
            let name = test_name(row, method);
            if !tests.contains_key(&name) {
                missing.push(format!("{} {}: fn {name}", row.id, method.name));
            }
        }
    }
    assert!(
        missing.is_empty(),
        "rows with no test (a row with none fails the suite, 7.1): {missing:#?}"
    );
    // Every row-like test belongs to a row: no test outlives its row.
    let row_like = |name: &&String| {
        let id = name.split('_').next().unwrap();
        id.len() > 1 && id.starts_with('r') && id[1..].bytes().all(|b| b.is_ascii_digit())
    };
    for name in tests.keys().filter(row_like) {
        let id = name.split('_').next().unwrap().to_ascii_uppercase();
        assert!(
            ROWS.iter().any(|row| row.id == id),
            "{name} names no row of ROWS"
        );
    }
    // Every schema the table names is one of v1's.
    for method in ROWS.iter().flat_map(|row| row.methods).chain(SUPPORT) {
        for schema in [method.params, method.reply].into_iter().flatten() {
            let path = common::workspace().join("schemas").join("v1").join(schema);
            assert!(path.is_file(), "{}: no {}", method.name, path.display());
        }
    }
}

#[test]
fn the_held_set_is_the_handoffs() {
    // §7.1 tags a row held with "needs 0.10.2": its tests are held, with the reason and
    // the 0.10.2 PR, and no other row's are. Of the socket rows, none is.
    let tagged: BTreeSet<&str> = ROWS
        .iter()
        .filter(|row| row.tag.starts_with("needs 0.10.2"))
        .map(|row| row.id)
        .collect();
    let tests = tests_here();
    let mut held = BTreeSet::new();
    for row in ROWS {
        for method in row.methods {
            if let Some(Some(reason)) = tests.get(&test_name(row, method)) {
                assert!(
                    reason.starts_with("needs 0.10.2: #"),
                    "{}'s hold names its 0.10.2 PR: {reason}",
                    row.id
                );
                held.insert(row.id);
            }
        }
    }
    assert_eq!(held, tagged, "the held rows are the handoff's tagged rows");
    // The held parts are exactly HELD_PARTS, each with its reason.
    let parts: BTreeMap<&str, &str> = tests
        .iter()
        .filter(|(name, _)| {
            !ROWS
                .iter()
                .any(|row| row.methods.iter().any(|m| test_name(row, m) == **name))
        })
        .filter_map(|(name, reason)| Some((name.as_str(), reason.as_deref()?)))
        .collect();
    assert_eq!(parts, HELD_PARTS.iter().copied().collect());
}

#[test]
fn the_rows_are_the_handoffs_socket_rows() {
    // Once the tree's handoff is rev 7 or later (#577), its §7.1 socket rows must be
    // ROWS, call and tag, in order. Before then ROWS is rev 7's (a76e4592).
    let path = common::workspace()
        .parent()
        .unwrap()
        .join("docs/plans/0.10.3-handoff.md");
    let text = std::fs::read_to_string(&path).unwrap_or_default();
    let section: String = text
        .lines()
        .skip_while(|line| !line.starts_with("### 7.1 "))
        .skip(1)
        .take_while(|line| !line.starts_with("### "))
        .collect::<Vec<_>>()
        .join("\n");
    let rows: Vec<(String, String)> = section
        .lines()
        .filter_map(|line| {
            let cells: Vec<&str> = line.split(" | ").map(str::trim).collect();
            (cells.len() == 5 && cells[1] == "socket").then(|| {
                (
                    cells[0].trim_start_matches("| ").to_owned(),
                    cells[4].trim_end_matches(" |").to_owned(),
                )
            })
        })
        .collect();
    if !rows.iter().any(|(call, _)| call == "`gate.pair`") {
        eprintln!(
            "the tree's handoff ({}) predates rev 7: ROWS is rev 7's (a76e4592)",
            path.display()
        );
        return;
    }
    let ours: Vec<(String, String)> = ROWS
        .iter()
        .map(|row| (row.call.to_owned(), row.tag.to_owned()))
        .collect();
    assert_eq!(rows, ours, "§7.1's socket rows");
}
