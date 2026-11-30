//! In 0.10.3 `remote` reads no PTY (hub #4574), an ordinary one as well as a connector
//! sign-in's (`remote_sign_in.rs`). Its `pty.screen` and `pty.subscribe` get
//! `role_not_allowed` on every PTY, and no PTY's `pty.output` or `pty.exited` reaches a
//! `remote` event stream, on the `pty` topic or every topic, live or replayed from the
//! buffer. It still gets `pty.list`. `app`, `cli` and `tui` read as before. Each check is
//! made through real socket connections to a running rlxd.

mod common;

use std::sync::mpsc;
use std::thread;
use std::time::Duration;

use common::{TestHome, eventually};
use rlxd_client::proto::{HelloParams, PtySubscribeParams, Role, SubscribeParams};
use rlxd_client::{Connection, Home, Next, Reply};
use serde_json::{Value, json};

/// What the printing PTY prints, numbered.
const CANARY: &str = "remote-canary";

/// A running rlxd, in gate dev mode, with the test client's app paired.
struct Rlxd {
    home: TestHome,
    credential: String,
}

impl Rlxd {
    fn new() -> Self {
        let home = TestHome::new();
        home.start_dev();
        let paired = home.rlxd(&["call", "--as-app", "status"]);
        assert_eq!(paired.code(), Some(0), "{paired:?}");
        let credential = home
            .test_credential()
            .expect("the app's credential is kept");
        Self { home, credential }
    }

    /// A connection that has said hello as `role`, with the app's credential for `app`.
    fn connect(&self, role: Role) -> Connection {
        let home = Home::at(self.home.root());
        let token = std::fs::read_to_string(home.token()).unwrap();
        let mut connection = Connection::open(&home).unwrap();
        let mut hello = HelloParams::new(token.trim(), "remote-pty-test", "0", role).unwrap();
        if role == Role::App {
            hello = hello.with_gate_credential(self.credential.clone()).unwrap();
        }
        let reply = connection.hello(&hello).unwrap();
        assert!(reply.is_ok(), "{role:?}: {}", reply.line);
        connection
    }

    /// `argv` on a new PTY, spawned by a `cli` client: its id.
    fn spawn(&self, argv: Value) -> String {
        let params = json!({"argv": argv, "cols": 80, "rows": 24});
        let run = self.home.rlxd(&["call", "pty.spawn", &params.to_string()]);
        assert_eq!(run.code(), Some(0), "{run:?}");
        run.data()["pty_id"].as_str().unwrap().to_owned()
    }
}

/// A program that prints `ready`, then waits.
fn ready_argv() -> Value {
    if cfg!(windows) {
        json!(["cmd", "/c", "echo ready & timeout /t 30"])
    } else {
        json!(["sh", "-c", "echo ready; sleep 30"])
    }
}

/// A program that prints [`CANARY`] five times, numbered, and ends.
fn printing_argv() -> Value {
    if cfg!(windows) {
        json!([
            "cmd",
            "/c",
            format!("for /l %i in (1,1,5) do @echo {CANARY}-%i")
        ])
    } else {
        let script = format!("for i in 1 2 3 4 5; do echo {CANARY}-$i; sleep 0.1; done");
        json!(["sh", "-c", script])
    }
}

/// `method` with `params` on `connection`: its reply.
fn request(connection: &mut Connection, method: &str, params: Value) -> Reply {
    connection
        .request(method, params.as_object().cloned().unwrap_or_default())
        .unwrap()
}

/// The first frame of `connection`'s `pty.subscribe {pty_id, read_only}`: its first
/// event, or the reply that ended it.
fn watch(connection: Connection, pty_id: &str, read_only: bool) -> Result<Value, Box<Reply>> {
    let params = PtySubscribeParams::new(pty_id, read_only).unwrap();
    let mut stream = connection.subscribe_pty(&params).unwrap();
    match stream.next_frame().unwrap() {
        Next::Event(event) => Ok(serde_json::from_str(&event.line).unwrap()),
        Next::End(reply) => Err(Box::new(reply)),
    }
}

/// `reply` is `role_not_allowed` for a `remote` connection's `method`, and holds no data.
fn assert_remote_refused(reply: &Reply, method: &str) {
    let error = reply
        .error()
        .unwrap_or_else(|| panic!("remote {method}: {}", reply.line));
    assert_eq!(error.code, "role_not_allowed", "{method}: {}", reply.line);
    let line: Value = serde_json::from_str(&reply.line).unwrap();
    assert_eq!(
        line["error"]["detail"],
        json!({"role": "remote", "method": method}),
        "{}",
        reply.line
    );
    assert!(line.get("data").is_none(), "{}", reply.line);
}

#[test]
fn a_remote_client_lists_an_ordinary_pty_but_may_neither_read_nor_watch_it() {
    let rlxd = Rlxd::new();
    let id = rlxd.spawn(ready_argv());
    eventually("the screen says ready", || {
        let params = json!({ "pty_id": id }).to_string();
        let screen = rlxd.home.rlxd(&["call", "pty.screen", &params]).data();
        screen["text"]
            .as_str()
            .is_some_and(|text| text.contains("ready"))
    });

    // pty.list as before (#683): every PTY but a connector sign-in's.
    let mut remote = rlxd.connect(Role::Remote);
    let listed = request(&mut remote, "pty.list", json!({}));
    assert!(listed.is_ok(), "{}", listed.line);
    let ids: Vec<&str> = listed.data().unwrap()["ptys"]
        .as_array()
        .unwrap()
        .iter()
        .map(|pty| pty["pty_id"].as_str().unwrap())
        .collect();
    assert_eq!(ids, [id.as_str()], "{}", listed.line);
    let screen = request(&mut remote, "pty.screen", json!({ "pty_id": id }));
    assert_remote_refused(&screen, "pty.screen");
    for read_only in [true, false] {
        match watch(rlxd.connect(Role::Remote), &id, read_only) {
            Err(reply) => assert_remote_refused(&reply, "pty.subscribe"),
            Ok(event) => panic!("remote watched, read_only {read_only}: {event}"),
        }
    }

    // app, cli and tui as before: each reads the screen and watches it, from its
    // snapshot, read-only; cli and tui may watch to write too, and the app may not.
    for role in [Role::App, Role::Cli, Role::Tui] {
        let mut connection = rlxd.connect(role);
        let screen = request(&mut connection, "pty.screen", json!({ "pty_id": id }));
        assert!(screen.is_ok(), "{role:?}: {}", screen.line);
        let text = screen.data().unwrap()["text"].as_str().unwrap();
        assert!(text.contains("ready"), "{role:?}: {text}");
        for read_only in [true, false] {
            let watches = read_only || role != Role::App;
            match watch(rlxd.connect(role), &id, read_only) {
                Ok(event) if watches => {
                    assert_eq!(event["type"], "pty.snapshot", "{role:?}: {event}");
                }
                Err(reply) if !watches => {
                    let code = &reply.error().unwrap().code;
                    assert_eq!(code, "role_not_allowed", "{role:?}: {}", reply.line);
                }
                Ok(event) => panic!("{role:?} watched to write: {event}"),
                Err(reply) => panic!("{role:?}, read_only {read_only}: {}", reply.line),
            }
        }
    }
}

/// The events of `connection`'s stream of `topics` (every topic when `None`) after
/// `since`, read on a thread of its own: following, until `last` holds of one, which is
/// in them; else, without following, to the stream's end.
fn stream(
    connection: Connection,
    topics: Option<&[&str]>,
    since: u64,
    last: Option<fn(&Value) -> bool>,
) -> mpsc::Receiver<Vec<Value>> {
    let mut params = SubscribeParams::new()
        .with_since(since)
        .with_follow(last.is_some());
    if let Some(topics) = topics {
        params = params.with_topics(topics.iter().copied()).unwrap();
    }
    let (send, events) = mpsc::channel();
    thread::spawn(move || {
        let mut subscription = connection.subscribe(&params).unwrap();
        let mut seen = Vec::new();
        loop {
            match subscription.next_frame().unwrap() {
                Next::Event(event) => {
                    let event: Value = serde_json::from_str(&event.line).unwrap();
                    let done = last.is_some_and(|last| last(&event));
                    seen.push(event);
                    if done {
                        break;
                    }
                }
                Next::End(reply) => {
                    assert!(reply.is_ok(), "{}", reply.line);
                    break;
                }
            }
        }
        let _ = send.send(seen);
    });
    events
}

/// What a stream read, once it has: within 60 s.
fn read(events: &mpsc::Receiver<Vec<Value>>, what: &str) -> Vec<Value> {
    events
        .recv_timeout(Duration::from_secs(60))
        .unwrap_or_else(|e| panic!("{what}: no end to the stream within 60 s: {e}"))
}

/// A PTY's end: a local stream's last event.
fn exited(event: &Value) -> bool {
    event["type"] == "pty.exited"
}

/// `debug.emit`'s event, published after the PTY's end: a remote stream's last event.
fn marked(event: &Value) -> bool {
    event["type"] == "daemon.debug"
}

/// What the `pty.output` events among `events` carry, decoded.
fn output(events: &[Value]) -> String {
    let mut text = String::new();
    for event in events.iter().filter(|e| e["type"] == "pty.output") {
        let bytes = event["data"]["bytes_b64"].as_str().unwrap();
        let bytes = rlxd::pty::unbase64(bytes).unwrap();
        text.push_str(&String::from_utf8_lossy(&bytes));
    }
    text
}

/// What an `app`, `cli` or `tui` stream read: the PTY's output, with what it printed, and
/// its end.
fn assert_local_got_them(events: &[Value], pty_id: &str, what: &str) {
    let ours: Vec<&Value> = events
        .iter()
        .filter(|e| e["data"]["pty_id"] == pty_id)
        .collect();
    assert!(
        ours.iter().any(|e| e["type"] == "pty.output"),
        "{what}: {events:#?}"
    );
    assert!(ours.iter().any(|e| exited(e)), "{what}: {events:#?}");
    let printed = output(events);
    for n in 1..=5 {
        let line = format!("{CANARY}-{n}");
        assert!(printed.contains(&line), "{what}: {line} not in {printed:?}");
    }
}

/// What a `remote` stream read: nothing the PTY printed, in the bytes an event carries,
/// decoded, or in any event, and no PTY's event at all.
fn assert_remote_got_none(events: &[Value], what: &str) {
    let printed = output(events);
    assert!(
        !printed.contains(CANARY),
        "{what}: remote read the pty's output: {printed:?}"
    );
    let text: String = events.iter().map(Value::to_string).collect();
    assert!(!text.contains(CANARY), "{what}: {events:#?}");
    let types: Vec<&str> = events.iter().map(|e| e["type"].as_str().unwrap()).collect();
    assert!(
        !types.iter().any(|t| t.starts_with("pty.")),
        "{what}: {types:?}"
    );
}

#[test]
fn a_remote_subscriber_gets_no_event_of_a_printing_pty_live_or_replayed_and_others_do() {
    let rlxd = Rlxd::new();
    let since = rlxd.home.status()["seq"].as_u64().unwrap();
    let pty: Option<&[&str]> = Some(&["pty"]);
    // A remote stream of the `pty` topic alone would end on nothing that follows the
    // PTY's end, so the live one asks for `daemon` too, which `debug.emit` ends.
    let pty_and_daemon: Option<&[&str]> = Some(&["pty", "daemon"]);
    let remote = || rlxd.connect(Role::Remote);
    let live = [
        (
            "app, every topic",
            rlxd.connect(Role::App),
            None,
            exited as fn(&Value) -> bool,
        ),
        ("cli, pty", rlxd.connect(Role::Cli), pty, exited),
        ("tui, every topic", rlxd.connect(Role::Tui), None, exited),
        ("remote, every topic", remote(), None, marked),
        ("remote, pty and daemon", remote(), pty_and_daemon, marked),
    ]
    .map(|(what, connection, topics, last)| (what, stream(connection, topics, since, Some(last))));

    let id = rlxd.spawn(printing_argv());
    let [app, cli, tui, remote_all, remote_pty] = live;
    for (what, events) in [app, cli, tui] {
        assert_local_got_them(&read(&events, what), &id, what);
    }
    // Every local stream has read the PTY's end: the remote ones are past it at the
    // event after it.
    let mark = rlxd.home.rlxd(&["call", "debug.emit", r#"{"count":1}"#]);
    assert_eq!(mark.code(), Some(0), "{mark:?}");
    for (what, events) in [remote_all, remote_pty] {
        let events = read(&events, what);
        assert!(events.iter().any(marked), "{what}: {events:#?}");
        assert_remote_got_none(&events, what);
    }

    // The same, replayed from the buffer.
    let replayed = |connection, topics, what| read(&stream(connection, topics, since, None), what);
    let app = replayed(rlxd.connect(Role::App), pty, "app replay, pty");
    assert_local_got_them(&app, &id, "app replay, pty");
    let all = replayed(remote(), None, "remote replay, every topic");
    assert_remote_got_none(&all, "remote replay, every topic");
    let pty = replayed(remote(), pty, "remote replay, pty");
    assert!(pty.is_empty(), "remote replay, pty: {pty:#?}");
}
