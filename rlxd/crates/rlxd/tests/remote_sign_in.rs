//! A connector sign-in is `app`, `cli` and `tui`'s alone (hub #4416): its URL, with its
//! OAuth state, is a live credential. A `remote` client gets none of the
//! `connector.login.*` events and none of the sign-in's PTY, by any path: the event
//! stream live or replayed, on the `connector` or `pty` topic, nor `pty.list`,
//! `pty.screen`, `pty.subscribe` or `pty.write`. Each check is made through real socket
//! connections to a running rlxd, with fake-claude as Claude Code.

mod common;

use std::sync::mpsc;
use std::thread;
use std::time::Duration;

use common::runs::{gated_start, home_with, home_with_scenario_file, seq};
use common::{TestHome, eventually};
use rlxd_client::proto::{HelloParams, PtySubscribeParams, Role, SubscribeParams};
use rlxd_client::{Connection, Home, Next};
use serde_json::{Value, json};

const SLACK: &str = "claude.ai Slack";

/// What fake-claude's login URL holds: its host and path, and its made-up secrets.
const URL_PARTS: &[&str] = &[
    "claude.ai/oauth",
    "fake-state-5e3c7a",
    "fake-challenge-91d2",
    "client_id=",
];

/// A run that mounts Slack, whose init tells rlxd how Slack is.
fn mounting() -> Value {
    json!({"kind": "widget_refresh", "prompt": "digest",
        "mount": {"kind": "connectors", "connectors": [SLACK]}, "space": "default"})
}

/// The gate credential the home's test app was paired with as the home started.
fn credential(home: &TestHome) -> String {
    let file = Home::at(home.root()).test_gate_credential();
    std::fs::read_to_string(&file)
        .unwrap_or_else(|e| panic!("{}: {e}", file.display()))
        .trim()
        .to_owned()
}

/// A connection to `home`'s rlxd that has said hello as `role`, with `credential` for
/// `app`.
fn connect(home: &TestHome, role: Role, credential: Option<&str>) -> Connection {
    let home = Home::at(home.root());
    let token = std::fs::read_to_string(home.token()).unwrap();
    let mut connection = Connection::open(&home).unwrap();
    let mut hello = HelloParams::new(token.trim(), "sign-in-test", "0", role).unwrap();
    if let Some(credential) = credential {
        hello = hello.with_gate_credential(credential.to_owned()).unwrap();
    }
    let reply = connection.hello(&hello).unwrap();
    assert!(reply.is_ok(), "{}", reply.line);
    connection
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

/// Slack's `connector.changed` to `connected`: what the sign-in that succeeded ends with.
fn slack_connected(event: &Value) -> bool {
    event["type"] == "connector.changed"
        && event["data"]["id"] == SLACK
        && event["data"]["status"] == "connected"
}

fn types(events: &[Value]) -> Vec<&str> {
    events.iter().map(|e| e["type"].as_str().unwrap()).collect()
}

fn login_types(events: &[Value]) -> Vec<&str> {
    types(events)
        .into_iter()
        .filter(|t| t.starts_with("connector.login."))
        .collect()
}

/// Each event as it came, with the bytes of a `pty.output`'s output too.
fn text_of(events: &[Value]) -> String {
    let mut text = String::new();
    for event in events {
        text.push_str(&event.to_string());
        if let Some(bytes) = event["data"]["bytes_b64"].as_str() {
            let bytes = rlxd::pty::unbase64(bytes).unwrap();
            text.push_str(&String::from_utf8_lossy(&bytes));
        }
    }
    text
}

/// Signs Slack in from a `cli` connection with fake-claude `scenario`, and waits for the
/// login's end.
fn sign_in(home: &TestHome, scenario: &str) {
    std::fs::write(home.root().join("scenario"), scenario).unwrap();
    let since = seq(home);
    let login = home.rlxd(&[
        "call",
        "connectors.login",
        &json!({"id": SLACK}).to_string(),
    ]);
    assert_eq!(login.code(), Some(0), "{login:?}");
    let ended = home.rlxd(&[
        "events",
        "--topics",
        "connector",
        "--since",
        &since.to_string(),
        "--follow",
        "--until",
        "connector.login.done,connector.login.error",
        "--timeout",
        "30",
    ]);
    assert_eq!(ended.code(), Some(0), "{ended:?}");
}

/// What the app got: every sign-in event, the URL among them, and the sign-ins' PTYs'.
fn assert_app_got_every_one(events: &[Value], ptys: bool, what: &str) {
    assert_eq!(
        login_types(events),
        [
            "connector.login.open_url",
            "connector.login.waiting",
            "connector.login.error",
            "connector.login.open_url",
            "connector.login.waiting",
            "connector.login.done",
        ],
        "{what}: {events:#?}"
    );
    assert!(events.iter().any(slack_connected), "{what}: {events:#?}");
    assert!(
        text_of(events).contains("fake-state-5e3c7a"),
        "{what}: {events:#?}"
    );
    if ptys {
        let types = types(events);
        assert!(types.contains(&"pty.output"), "{what}: {events:#?}");
        assert!(types.contains(&"pty.exited"), "{what}: {events:#?}");
    }
}

/// What a remote got: Slack's change, and nothing of either sign-in.
fn assert_remote_got_none(events: &[Value], what: &str) {
    assert!(login_types(events).is_empty(), "{what}: {events:#?}");
    // The sign-ins' PTYs are the home's only ones.
    assert!(
        !types(events).iter().any(|t| t.starts_with("pty.")),
        "{what}: {events:#?}"
    );
    assert!(events.iter().any(slack_connected), "{what}: {events:#?}");
    let text = text_of(events);
    for part in URL_PARTS {
        assert!(!text.contains(part), "{what}: {part} in {events:#?}");
    }
}

#[test]
fn a_remote_subscriber_gets_no_sign_in_event_live_or_replayed_and_an_app_one_gets_all() {
    // A run first, whose init shows Slack needs-auth, so the sign-in's end is a change
    // every subscriber gets.
    let home = home_with_scenario_file("init-needs-auth");
    let (_, events) = gated_start(&home, &mounting(), 60).wait();
    assert!(
        events.iter().any(|e| e["type"] == "run.done"),
        "{events:#?}"
    );
    let credential = credential(&home);
    let since = seq(&home);
    let app = || connect(&home, Role::App, Some(&credential));
    let remote = || connect(&home, Role::Remote, None);
    let connector: Option<&[&str]> = Some(&["connector"]);
    let last = Some(slack_connected as fn(&Value) -> bool);
    let live = [
        ("app, connector", stream(app(), connector, since, last)),
        ("app, every topic", stream(app(), None, since, last)),
        (
            "remote, connector",
            stream(remote(), connector, since, last),
        ),
        ("remote, every topic", stream(remote(), None, since, last)),
    ];
    // One sign-in that fails, then one that succeeds: every type of sign-in event.
    sign_in(&home, "mcp-login-fails");
    sign_in(&home, "mcp-login");
    let [app_connector, app_all, remote_connector, remote_all] =
        live.map(|(what, events)| (what, read(&events, what)));
    assert_app_got_every_one(&app_connector.1, false, app_connector.0);
    assert_app_got_every_one(&app_all.1, true, app_all.0);
    assert_remote_got_none(&remote_connector.1, remote_connector.0);
    assert_remote_got_none(&remote_all.1, remote_all.0);
    // The same, replayed from the buffer.
    let replayed = |connection, what| read(&stream(connection, None, since, None), what);
    assert_app_got_every_one(&replayed(app(), "app replay"), true, "app replay");
    assert_remote_got_none(&replayed(remote(), "remote replay"), "remote replay");
    let replayed = read(&stream(remote(), connector, since, None), "remote replay");
    assert_remote_got_none(&replayed, "remote replay, connector");
}

/// A command that prints `ready` then waits.
fn ready_argv() -> Value {
    if cfg!(windows) {
        json!(["cmd", "/c", "echo ready & timeout /t 30"])
    } else {
        json!(["sh", "-c", "echo ready; sleep 30"])
    }
}

/// `method` with `params` on `connection`: its reply.
fn request(connection: &mut Connection, method: &str, params: Value) -> rlxd_client::Reply {
    connection
        .request(method, params.as_object().cloned().unwrap_or_default())
        .unwrap()
}

/// The PTY ids `pty.list` gives `connection`.
fn listed(connection: &mut Connection) -> Vec<String> {
    let reply = request(connection, "pty.list", json!({}));
    assert!(reply.is_ok(), "{}", reply.line);
    reply.data().unwrap()["ptys"]
        .as_array()
        .unwrap()
        .iter()
        .map(|pty| pty["pty_id"].as_str().unwrap().to_owned())
        .collect()
}

fn assert_role_not_allowed(reply: &rlxd_client::Reply, method: &str) {
    let error = reply
        .error()
        .unwrap_or_else(|| panic!("{method}: {}", reply.line));
    assert_eq!(error.code, "role_not_allowed", "{method}: {}", reply.line);
    assert!(
        !URL_PARTS.iter().any(|part| reply.line.contains(part)),
        "{}",
        reply.line
    );
}

#[test]
fn a_remote_client_may_not_list_read_watch_or_write_a_sign_ins_pty() {
    let home = home_with("mcp-login-waits", &[]);
    let spawned = home.rlxd(&[
        "call",
        "pty.spawn",
        &json!({"argv": ready_argv(), "cols": 80, "rows": 24}).to_string(),
    ]);
    assert_eq!(spawned.code(), Some(0), "{spawned:?}");
    let other = spawned.data()["pty_id"].as_str().unwrap().to_owned();
    let login = home.rlxd(&[
        "call",
        "connectors.login",
        &json!({"id": SLACK}).to_string(),
    ]);
    assert_eq!(login.code(), Some(0), "{login:?}");
    // The sign-in's PTY, as a cli connection lists it, once its screen shows the URL.
    let label = format!("connectors.login {SLACK}");
    let mut sign_in = String::new();
    eventually("the sign-in's pty shows its URL", || {
        let list = home.rlxd(&["call", "pty.list"]).data();
        let Some(pty) = list["ptys"]
            .as_array()
            .unwrap()
            .iter()
            .find(|pty| pty["label"] == label.as_str())
        else {
            return false;
        };
        sign_in = pty["pty_id"].as_str().unwrap().to_owned();
        let screen = home.rlxd(&[
            "call",
            "pty.screen",
            &json!({ "pty_id": sign_in }).to_string(),
        ]);
        screen.data()["text"]
            .as_str()
            .is_some_and(|text| text.contains("fake-state-5e3c7a"))
    });

    let mut remote = connect(&home, Role::Remote, None);
    assert_eq!(
        listed(&mut remote),
        std::slice::from_ref(&other),
        "listed, but not the sign-in's"
    );
    let screen = request(&mut remote, "pty.screen", json!({ "pty_id": sign_in }));
    assert_role_not_allowed(&screen, "pty.screen");
    let write = request(
        &mut remote,
        "pty.write",
        json!({ "pty_id": sign_in, "text": "x" }),
    );
    assert_role_not_allowed(&write, "pty.write");
    // Nor does it read another PTY (hub #4574): `remote_pty.rs`.
    let theirs = request(&mut remote, "pty.screen", json!({ "pty_id": other }));
    assert_role_not_allowed(&theirs, "pty.screen");
    let watch = PtySubscribeParams::new(&sign_in, true).unwrap();
    let mut refused = connect(&home, Role::Remote, None)
        .subscribe_pty(&watch)
        .unwrap();
    match refused.next_frame().unwrap() {
        Next::End(reply) => assert_role_not_allowed(&reply, "pty.subscribe"),
        Next::Event(event) => panic!("remote watched the sign-in's pty: {}", event.line),
    }

    // The app lists it, reads it and watches it.
    let credential = credential(&home);
    let mut app = connect(&home, Role::App, Some(&credential));
    let listed = listed(&mut app);
    assert!(listed.contains(&sign_in), "{listed:?}");
    let screen = request(&mut app, "pty.screen", json!({ "pty_id": sign_in }));
    assert!(screen.is_ok(), "{}", screen.line);
    assert!(screen.line.contains("fake-state-5e3c7a"), "{}", screen.line);
    let mut watching = connect(&home, Role::App, Some(&credential))
        .subscribe_pty(&watch)
        .unwrap();
    match watching.next_frame().unwrap() {
        Next::Event(event) => {
            let event: Value = serde_json::from_str(&event.line).unwrap();
            assert_eq!(event["type"], "pty.snapshot", "{event}");
        }
        Next::End(reply) => panic!("the app may watch the sign-in's pty: {}", reply.line),
    }
    // And its stream carries the PTY's events after the snapshot: its end, here.
    let killed = home.rlxd(&[
        "call",
        "pty.kill",
        &json!({ "pty_id": sign_in }).to_string(),
    ]);
    assert_eq!(killed.code(), Some(0), "{killed:?}");
    let mut after = Vec::new();
    let end = loop {
        match watching.next_frame().unwrap() {
            Next::Event(event) => after.push(serde_json::from_str::<Value>(&event.line).unwrap()),
            Next::End(reply) => break reply,
        }
    };
    assert!(end.is_ok(), "{}", end.line);
    assert!(
        after
            .iter()
            .any(|e| e["type"] == "pty.exited" && e["data"]["pty_id"] == sign_in.as_str()),
        "{after:#?}"
    );
}
