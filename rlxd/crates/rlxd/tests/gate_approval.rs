//! The new-device approval path (the hub's ruling of 2026-11-29 on review #1991, major 2;
//! task #23's acceptance), each against a fresh home, on every OS rlxd.yml runs:
//!
//! 1. the reviewer's repro: in dev mode, with one device paired, a plain cli client that
//!    asks to pair, and other plain clients that approve it, get `not_gate`, and nothing
//!    is minted;
//! 2. the user on the host approves only while no device is paired: the first device,
//!    and once after `rlxd gate unpair --all`;
//! 3. a paired app sees `gate.pair_requested` and approves; the new device gets its
//!    credential, and every paired app is told, with `approved_by`, the reset included;
//! 4. the audit survives a restart, is 0600, and holds no credential, hash or token;
//! 5. a cli, tui or remote subscriber never sees the `gate` topic.
//!
//! The test client is unsigned, so rlxd runs in gate dev mode, which relaxes only the
//! peer check: the approval rule holds in it as everywhere.

mod common;

use std::process::{Child, Stdio};
use std::sync::mpsc;
use std::time::Duration;

use common::{TestHome, assert_valid, eventually};
use rlxd_client::proto::{HelloParams, Role};
use rlxd_client::{Connection, Home, Incoming};
use serde_json::{Map, Value, json};

/// The gate's audit, beside gate.json.
fn audit_path(home: &TestHome) -> std::path::PathBuf {
    home.root().join("rlxd").join("gate-audit.jsonl")
}

fn object(value: Value) -> Map<String, Value> {
    match value {
        Value::Object(map) => map,
        other => panic!("not an object: {other}"),
    }
}

/// A new connection that said `hello` as `role`, with `credential` for an app.
fn connect(home: &TestHome, role: Role, credential: Option<&str>) -> Result<Connection, Value> {
    let mut connection = Connection::open(&Home::at(home.root())).unwrap();
    let mut hello = HelloParams::new(home.token(), "gate-approval-test", "0", role).unwrap();
    if let Some(credential) = credential {
        hello = hello.with_gate_credential(credential).unwrap();
    }
    let reply = connection.hello(&hello).unwrap();
    if reply.is_ok() {
        Ok(connection)
    } else {
        Err(serde_json::from_str(&reply.line).unwrap())
    }
}

/// A following event stream, read on its own thread: every frame, an event or a reply
/// (as `{"reply": …}`), comes through a channel, so a test never blocks on a frame that
/// does not come.
struct Stream {
    frames: mpsc::Receiver<Value>,
}

impl Stream {
    /// A stream of `topics` (every topic when `None`) for `role`, returned once rlxd
    /// carries it: a request sent after the subscribe is answered.
    fn open(
        home: &TestHome,
        role: Role,
        credential: Option<&str>,
        topics: Option<&[&str]>,
    ) -> Self {
        let mut connection = connect(home, role, credential).expect("its hello");
        let mut params = json!({"follow": true});
        if let Some(topics) = topics {
            params["topics"] = json!(topics);
        }
        connection.send("events.subscribe", object(params)).unwrap();
        let status = connection.send("status", Map::new()).unwrap();
        let (sender, frames) = mpsc::channel();
        std::thread::spawn(move || {
            loop {
                let frame = match connection.read_incoming() {
                    Ok(Incoming::Event(event)) => serde_json::from_str(&event.line).unwrap(),
                    Ok(Incoming::Reply(reply)) => {
                        json!({"reply": serde_json::from_str::<Value>(&reply.line).unwrap()})
                    }
                    Err(_) => return,
                };
                if sender.send(frame).is_err() {
                    return;
                }
            }
        });
        let stream = Self { frames };
        loop {
            let frame = stream.next().expect("the status reply");
            if let Some(reply) = frame.get("reply") {
                assert_eq!(reply["id"], json!(status), "the stream ended: {reply}");
                return stream;
            }
        }
    }

    fn next(&self) -> Option<Value> {
        self.frames.recv_timeout(Duration::from_secs(15)).ok()
    }

    /// The events up to and including the first of type `type`.
    fn until(&self, r#type: &str) -> Vec<Value> {
        let mut events = Vec::new();
        loop {
            let frame = self
                .next()
                .unwrap_or_else(|| panic!("no {type} came; read: {events:?}"));
            assert!(
                frame.get("reply").is_none(),
                "a reply before {type}: {frame}"
            );
            let done = frame["type"] == r#type;
            events.push(frame);
            if done {
                return events;
            }
        }
    }

    /// Whether the stream's next frame is the `not_gate` that drops it from the gate,
    /// with no id, after which the connection closes.
    fn ends_with_not_gate(&self) {
        let frame = self.next().expect("the not_gate envelope");
        let reply = &frame["reply"];
        assert_eq!(reply["error"]["code"], "not_gate", "{frame}");
        assert!(reply.get("id").is_none(), "{frame}");
        assert!(
            matches!(
                self.frames.recv_timeout(Duration::from_secs(15)),
                Err(mpsc::RecvTimeoutError::Disconnected)
            ),
            "the connection closes"
        );
    }
}

/// One request on `connection` and its reply envelope, within 15 s: a stream rlxd should
/// have refused but opened instead fails the test, rather than hang it (the tester's
/// naming-gate mutant, #4973).
fn request_within(connection: Connection, method: &str, params: Map<String, Value>) -> Value {
    let (sender, reply) = mpsc::channel();
    let method = method.to_owned();
    std::thread::spawn(move || {
        let mut connection = connection;
        let got = connection
            .request(&method, params)
            .map(|reply| reply.line)
            .map_err(|e| format!("{e:?}"));
        let _ = sender.send(got);
    });
    let line = reply
        .recv_timeout(Duration::from_secs(15))
        .expect("no reply within 15 s: rlxd opened what it should have refused")
        .unwrap_or_else(|e| panic!("the request failed: {e}"));
    serde_json::from_str(&line).unwrap()
}

/// Every event rlxd holds, replayed for `role`: none of another's.
fn replay(home: &TestHome, role: Role, credential: Option<&str>) -> Vec<Value> {
    let mut connection = connect(home, role, credential).unwrap();
    let params = object(json!({"since": 0, "follow": false}));
    connection.send("events.subscribe", params).unwrap();
    let mut events = Vec::new();
    loop {
        match connection.read_incoming().unwrap() {
            Incoming::Event(event) => events.push(serde_json::from_str(&event.line).unwrap()),
            Incoming::Reply(reply) => {
                assert!(reply.is_ok(), "{}", reply.line);
                return events;
            }
        }
    }
}

fn gate_events(events: &[Value]) -> Vec<&Value> {
    events.iter().filter(|e| e["topic"] == "gate").collect()
}

/// A first pairing, TOFU, as `device`: its credential.
fn pair(home: &TestHome, device: &str) -> String {
    let params = json!({"device": device}).to_string();
    let run = home.rlxd(&["call", "gate.pair", &params]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    run.data()["gate_credential"].as_str().unwrap().to_owned()
}

/// `rlxd call gate.pair {"device": device}` in the background: a new device's pairing,
/// which waits for an approval.
fn pair_in_background(home: &TestHome, device: &str) -> Child {
    let params = json!({"device": device}).to_string();
    home.command(&["call", "gate.pair", &params])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap()
}

/// What a background `rlxd call` printed and how it exited.
fn finish(child: Child) -> (Option<i32>, Value) {
    let out = child.wait_with_output().unwrap();
    let text = String::from_utf8_lossy(&out.stdout);
    let envelope = serde_json::from_str(text.trim())
        .unwrap_or_else(|e| panic!("not one envelope ({e}): {text}"));
    (out.status.code(), envelope)
}

/// `rlxd call method params` as the app of the device whose credential is `credential`.
fn as_device(home: &TestHome, credential: &str, method: &str, params: &Value) -> common::Run {
    home.rlxd(&[
        "call",
        "--role",
        "app",
        "--gate-credential",
        credential,
        method,
        &params.to_string(),
    ])
}

/// The waiting requests, as a paired app lists them.
fn requests_as(home: &TestHome, credential: &str) -> Vec<Value> {
    let run = as_device(home, credential, "gate.pair_requests", &json!({}));
    assert_eq!(run.code(), Some(0), "{run:?}");
    run.data()["requests"].as_array().unwrap().clone()
}

/// Waits until a request for `device` waits, as a paired app lists it: the request's id.
fn until_requested(home: &TestHome, credential: &str, device: &str) -> String {
    let mut found = String::new();
    eventually(
        &format!("a pairing request for {device}"),
        || match requests_as(home, credential)
            .iter()
            .find(|r| r["device"] == device)
        {
            Some(request) => {
                found = request["request_id"].as_str().unwrap().to_owned();
                true
            }
            None => false,
        },
    );
    found
}

/// Request `id` approved (or denied) by the app of the device whose credential is
/// `credential`.
fn answer_as(home: &TestHome, credential: &str, id: &str, approve: bool) -> common::Run {
    let params = json!({"request_id": id, "approve": approve});
    as_device(home, credential, "gate.pair_answer", &params)
}

fn device_names(home: &TestHome) -> Vec<String> {
    let run = home.rlxd(&["gate", "devices"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    run.data()["devices"]
        .as_array()
        .unwrap()
        .iter()
        .map(|d| d["device"].as_str().unwrap().to_owned())
        .collect()
}

/// The audit's records, as `(type, approved_by)`, from the file.
fn audited(home: &TestHome) -> Vec<(String, String)> {
    std::fs::read_to_string(audit_path(home))
        .unwrap_or_default()
        .lines()
        .map(|line| {
            let record: Value = serde_json::from_str(line).unwrap();
            (
                record["type"].as_str().unwrap().to_owned(),
                record["data"]["approved_by"].as_str().unwrap().to_owned(),
            )
        })
        .collect()
}

fn sha256_of(credential: &str) -> String {
    use sha2::{Digest, Sha256};
    Sha256::digest(credential.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

#[test]
fn the_reviewers_repro_a_cli_client_approving_its_own_request_is_not_gate_and_mints_nothing() {
    // Acceptance 1: dev mode, one device paired, plain clients ask and approve.
    let home = TestHome::new();
    home.start_dev();
    let laptop = pair(&home, "laptop");
    let gate_json = std::fs::read(home.gate_json()).unwrap();
    let audit = std::fs::read_to_string(audit_path(&home)).unwrap();

    // One plain cli connection asks to pair; other plain ones approve it, every way.
    let mut asking = pair_in_background(&home, "evil");
    let id = until_requested(&home, &laptop, "evil");
    let answer = json!({"request_id": id, "approve": true, "force": true}).to_string();
    for args in [
        &["gate", "pair", "--request-id", &id][..],
        &["gate", "pair", "--request-id", &id, "--force"],
        &["call", "gate.pair_answer", &answer],
        &["call", "--role", "tui", "gate.pair_answer", &answer],
        &["call", "--role", "remote", "gate.pair_answer", &answer],
    ] {
        let run = home.rlxd(args);
        assert_eq!(run.code(), Some(1), "{args:?}: {run:?}");
        assert_eq!(run.error_code(), "not_gate", "{args:?}");
        assert_valid("envelope.json", &run.json());
    }
    // Nor do they see it: once a device is paired, the host lists only an unsigned app's
    // pin requests, which it confirms with their code (#57 part 3).
    for args in [
        &["gate", "pair"][..],
        &["gate", "requests"],
        &["call", "gate.pair_requests"],
        &["call", "--role", "tui", "gate.pair_requests"],
    ] {
        let run = home.rlxd(args);
        assert_eq!(run.code(), Some(0), "{args:?}: {run:?}");
        assert_eq!(run.data()["requests"], json!([]), "{args:?}");
    }
    let refusal = home.rlxd(&["gate", "pair", "--request-id", &id]).json();
    assert!(
        refusal["error"]["hint"]
            .as_str()
            .is_some_and(|hint| hint.contains("rlxd gate unpair --all")),
        "{refusal}"
    );

    // Nothing was answered, minted or written: the request still waits.
    assert_eq!(requests_as(&home, &laptop).len(), 1);
    assert!(
        asking.try_wait().unwrap().is_none(),
        "the asker still waits"
    );
    assert_eq!(std::fs::read(home.gate_json()).unwrap(), gate_json);
    assert_eq!(std::fs::read_to_string(audit_path(&home)).unwrap(), audit);
    asking.kill().unwrap();
    let out = asking.wait_with_output().unwrap();
    assert!(
        !String::from_utf8_lossy(&out.stdout).contains("gate_credential"),
        "no credential reached the asker"
    );
    eventually("the request is withdrawn", || {
        requests_as(&home, &laptop).is_empty()
    });
    assert_eq!(device_names(&home), ["laptop"]);
    assert!(
        home.log().contains("gate.pair_answer refused"),
        "{}",
        home.log()
    );
}

#[test]
fn the_host_approves_only_while_no_device_is_paired_and_once_after_a_reset() {
    // Acceptance 2.
    let home = TestHome::new();
    home.start_dev();
    let a = pair(&home, "a");

    // While a is paired, the host may not answer.
    let waiting_b = pair_in_background(&home, "b");
    let b_id = until_requested(&home, &a, "b");
    let waiting_c = pair_in_background(&home, "c");
    let c_id = until_requested(&home, &a, "c");
    let run = home.rlxd(&["gate", "pair", "--request-id", &b_id]);
    assert_eq!(run.error_code(), "not_gate", "{run:?}");

    // The reset: with no device paired, the host lists and answers, once.
    let run = home.rlxd(&["gate", "unpair", "--all"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.data()["unpaired"], json!(["a"]));
    let run = home.rlxd(&["gate", "pair"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.data()["requests"].as_array().unwrap().len(), 2);
    let run = home.rlxd(&["gate", "pair", "--request-id", &b_id]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.data()["approved_by"], "cli-reset");
    let (code, envelope) = finish(waiting_b);
    assert_eq!(code, Some(0), "{envelope}");
    let b = envelope["data"]["gate_credential"]
        .as_str()
        .unwrap()
        .to_owned();
    // b is paired now: the host's second approval is not_gate, and b's app approves.
    let run = home.rlxd(&["gate", "pair", "--request-id", &c_id]);
    assert_eq!(run.error_code(), "not_gate", "once: {run:?}");
    let run = answer_as(&home, &b, &c_id, true);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.data()["approved_by"], "b");
    assert_eq!(finish(waiting_c).0, Some(0));
    assert_eq!(device_names(&home), ["b", "c"]);

    // A bare `rlxd gate unpair` is the reset too, and the next pairing is TOFU, once.
    let run = home.rlxd(&["gate", "unpair"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    let d = pair(&home, "d");
    let mut waiting_e = pair_in_background(&home, "e");
    let e_id = until_requested(&home, &d, "e");
    let run = home.rlxd(&["gate", "pair", "--request-id", &e_id]);
    assert_eq!(run.error_code(), "not_gate", "{run:?}");
    waiting_e.kill().unwrap();
    let _ = waiting_e.wait();

    assert_eq!(
        audited(&home),
        [
            ("gate.paired", "cli-tofu"),
            ("gate.unpaired", "cli-reset"),
            ("gate.pair_answered", "cli-reset"),
            ("gate.paired", "cli-reset"),
            ("gate.pair_answered", "b"),
            ("gate.paired", "b"),
            ("gate.unpaired", "cli-reset"),
            ("gate.paired", "cli-reset"),
        ]
        .map(|(t, by)| (t.to_owned(), by.to_owned()))
    );
}

#[test]
fn a_paired_app_sees_a_request_approves_it_and_every_paired_app_is_told() {
    // Acceptance 3.
    let home = TestHome::new();
    home.start_dev();
    let a = pair(&home, "a");
    let waiting = pair_in_background(&home, "b");
    let id = until_requested(&home, &a, "b");
    assert_eq!(answer_as(&home, &a, &id, true).code(), Some(0));
    let (code, envelope) = finish(waiting);
    assert_eq!(code, Some(0), "{envelope}");
    let b = envelope["data"]["gate_credential"]
        .as_str()
        .unwrap()
        .to_owned();

    let on_a = Stream::open(&home, Role::App, Some(&a), Some(&["gate"]));
    let on_b = Stream::open(&home, Role::App, Some(&b), None);

    // A new device asks: both apps see it, without polling.
    let waiting = pair_in_background(&home, "c");
    let requested: Vec<Value> = [&on_a, &on_b]
        .iter()
        .map(|stream| stream.until("gate.pair_requested").pop().unwrap())
        .collect();
    assert_eq!(requested[0], requested[1]);
    let request = &requested[0];
    assert_valid("gate-event.json", request);
    assert_eq!(request["topic"], "gate");
    assert_eq!(request["data"]["device"], "c");
    assert_eq!(request["data"]["route"], "local");
    assert_eq!(request["data"]["revoked"], false);
    assert!(
        request["data"]["peer"]["pid"]
            .as_u64()
            .is_some_and(|pid| pid > 0),
        "{request}"
    );
    let id = request["data"]["request_id"].as_str().unwrap().to_owned();

    // a's app approves it: c gets its credential, and both apps are told who approved.
    let run = answer_as(&home, &a, &id, true);
    assert_eq!(run.code(), Some(0), "{run:?}");
    let (code, envelope) = finish(waiting);
    assert_eq!(code, Some(0), "{envelope}");
    assert_eq!(envelope["data"]["device"], "c");
    for stream in [&on_a, &on_b] {
        let events = stream.until("gate.paired");
        let answered = events
            .iter()
            .find(|e| e["type"] == "gate.pair_answered")
            .expect("the answer");
        // Each names the process that asked, as the request did (#4975).
        let mut answered = answered["data"].clone();
        assert_eq!(answered["peer"], request["data"]["peer"], "{answered}");
        answered.as_object_mut().unwrap().remove("peer");
        assert_eq!(
            answered,
            json!({"request_id": id, "device": "c", "approved": true, "approved_by": "a"})
        );
        let mut paired = events.last().unwrap()["data"].clone();
        assert_eq!(paired["peer"], request["data"]["peer"], "{paired}");
        paired.as_object_mut().unwrap().remove("peer");
        assert_eq!(
            paired,
            json!({"device": "c", "route": "local", "approved_by": "a", "re_paired": false,
                   "trust": "dev", "request_id": id})
        );
        for event in &events {
            assert_valid("gate-event.json", event);
        }
    }

    // A request whose asker leaves is withdrawn, and the apps see that too.
    let mut leaving = pair_in_background(&home, "gone");
    let gone = on_a.until("gate.pair_requested").pop().unwrap();
    leaving.kill().unwrap();
    let _ = leaving.wait();
    let withdrawn = on_a.until("gate.pair_withdrawn").pop().unwrap();
    assert_eq!(withdrawn["data"]["request_id"], gone["data"]["request_id"]);
    assert_valid("gate-event.json", &withdrawn);

    // The audit is a paired app's to read.
    let run = as_device(&home, &b, "gate.audit", &json!({"limit": 2}));
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_valid("gate-audit-reply.json", &run.data());
    let records = run.data()["records"].as_array().unwrap().clone();
    assert_eq!(records.len(), 2);
    assert_eq!(records[1]["type"], "gate.paired");
    assert_eq!(records[1]["data"]["device"], "c");
    assert_eq!(records[1]["data"]["approved_by"], "a");

    // The reset is told too: every paired app gets it before it is dropped.
    let run = home.rlxd(&["gate", "unpair", "--all"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    for stream in [&on_a, &on_b] {
        let events = stream.until("gate.unpaired");
        let unpaired = events.last().unwrap();
        assert_valid("gate-event.json", unpaired);
        assert_eq!(unpaired["data"]["all"], true);
        assert_eq!(unpaired["data"]["approved_by"], "cli-reset");
        assert_eq!(unpaired["data"]["devices"], json!(["a", "b", "c"]));
        stream.ends_with_not_gate();
    }
    assert!(
        replay(&home, Role::Cli, None)
            .iter()
            .all(|e| e["topic"] != "gate")
    );
}

#[test]
fn the_audit_survives_a_restart_is_private_and_holds_no_credential_or_token() {
    // Acceptance 4.
    let home = TestHome::new();
    home.start_dev();
    let a = pair(&home, "a");
    let waiting = pair_in_background(&home, "b");
    let id = until_requested(&home, &a, "b");
    assert_eq!(answer_as(&home, &a, &id, true).code(), Some(0));
    let b = finish(waiting).1["data"]["gate_credential"]
        .as_str()
        .unwrap()
        .to_owned();
    let params = json!({"gate_credential": a}).to_string();
    let run = home.rlxd(&["call", "gate.pair", &params]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    let a2 = run.data()["gate_credential"].as_str().unwrap().to_owned();
    assert_eq!(home.rlxd(&["gate", "unpair", "b"]).code(), Some(0));

    home.stop();
    home.start_dev();
    let run = as_device(&home, &a2, "gate.audit", &json!({}));
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_valid("gate-audit-reply.json", &run.data());
    assert_eq!(run.data()["unreadable"], 0);
    let records = run.data()["records"].as_array().unwrap().clone();
    let types: Vec<&str> = records
        .iter()
        .map(|r| r["type"].as_str().unwrap())
        .collect();
    assert_eq!(
        types,
        [
            "gate.paired",
            "gate.pair_answered",
            "gate.paired",
            "gate.paired",
            "gate.unpaired",
        ]
    );
    assert_eq!(records[3]["data"]["re_paired"], true);
    // Each pairing and answer keeps the process that asked (#4466, #4975): its pid and
    // binary, never its credential.
    for (index, what) in [
        (0, "a's first pairing"),
        (1, "b's answer"),
        (2, "b's pairing"),
    ] {
        let peer = &records[index]["data"]["peer"];
        assert!(
            peer["pid"].as_u64().is_some_and(|pid| pid > 0),
            "{what}: {records:#?}"
        );
        assert!(
            peer["image"]
                .as_str()
                .is_some_and(|image| image.contains("rlxd")),
            "{what}: {records:#?}"
        );
    }
    assert_eq!(records[3]["data"]["approved_by"], "a", "a re-paired itself");
    assert_eq!(records[4]["data"]["approved_by"], "cli");

    let path = audit_path(&home);
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = std::fs::metadata(&path).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o600);
    }
    let text = std::fs::read_to_string(&path).unwrap();
    let token = home.token();
    for secret in [
        &a,
        &b,
        &a2,
        &sha256_of(&a),
        &sha256_of(&b),
        &sha256_of(&a2),
        &token,
    ] {
        assert!(!secret.is_empty());
        assert!(!text.contains(secret.as_str()), "the audit holds a secret");
    }

    // Only a paired app reads it.
    for args in [
        &["call", "gate.audit"][..],
        &["call", "--role", "tui", "gate.audit"],
        &["call", "--role", "remote", "gate.audit"],
    ] {
        let run = home.rlxd(args);
        assert_eq!(run.error_code(), "not_gate", "{args:?}: {run:?}");
    }
}

#[test]
fn a_cli_tui_or_remote_subscriber_never_sees_the_gate_topic() {
    // Acceptance 5, live and in a replay, with every topic and naming the gate's.
    let home = TestHome::new();
    home.start_dev();
    for role in [Role::Cli, Role::Tui, Role::Remote] {
        let connection = connect(&home, role, None).unwrap();
        // Not following, so a stream opened by mistake ends; and within a timeout.
        let params = object(json!({"topics": ["gate"], "since": 0, "follow": false}));
        let envelope = request_within(connection, "events.subscribe", params);
        assert_eq!(
            envelope["error"]["code"], "not_gate",
            "{role:?}: {envelope}"
        );
    }
    let followers: Vec<(Role, Stream)> = [Role::Cli, Role::Tui, Role::Remote]
        .into_iter()
        .map(|role| (role, Stream::open(&home, role, None, None)))
        .collect();

    let a = pair(&home, "a");
    let app = Stream::open(&home, Role::App, Some(&a), None);
    let waiting = pair_in_background(&home, "b");
    let id = until_requested(&home, &a, "b");
    assert_eq!(answer_as(&home, &a, &id, true).code(), Some(0));
    assert_eq!(finish(waiting).0, Some(0));
    assert_eq!(home.rlxd(&["gate", "unpair", "b"]).code(), Some(0));
    // An everyone's event last, which every follower reads past the gate's to.
    home.emit(1);

    let seen = app.until("daemon.debug");
    let types: Vec<&str> = gate_events(&seen)
        .iter()
        .map(|e| e["type"].as_str().unwrap())
        .collect();
    assert_eq!(
        types,
        [
            "gate.pair_requested",
            "gate.pair_answered",
            "gate.paired",
            "gate.unpaired",
        ]
    );
    for (role, stream) in &followers {
        let seen = stream.until("daemon.debug");
        assert!(gate_events(&seen).is_empty(), "{role:?}: {seen:?}");
    }
    for role in [Role::Cli, Role::Tui, Role::Remote] {
        let events = replay(&home, role, None);
        assert!(
            events.iter().any(|e| e["type"] == "daemon.debug"),
            "{role:?} replays"
        );
        assert!(gate_events(&events).is_empty(), "{role:?}: {events:?}");
    }
    let events = replay(&home, Role::App, Some(&a));
    // The first pairing too, before the app's stream opened.
    assert_eq!(gate_events(&events).len(), 5, "{events:?}");
}

#[test]
fn remote_never_lists_or_answers_pairing_requests_even_while_the_gate_is_empty() {
    // The hub's rule: the user on the host answers while no device is paired, and only the
    // host; a remote client never (M07, #4975).
    let home = TestHome::new();
    home.start_dev();
    let a = pair(&home, "a");
    let mut waiting = pair_in_background(&home, "b");
    let id = until_requested(&home, &a, "b");
    let run = home.rlxd(&["gate", "unpair", "--all"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    let answer = json!({"request_id": id, "approve": true}).to_string();
    for args in [
        &["call", "--role", "remote", "gate.pair_requests"][..],
        &["call", "--role", "remote", "gate.pair_answer", &answer],
    ] {
        let run = home.rlxd(args);
        assert_eq!(run.code(), Some(1), "{args:?}: {run:?}");
        assert_eq!(run.error_code(), "not_gate", "{args:?}");
    }
    // The request still waits, as the host, which may now, lists it.
    let run = home.rlxd(&["call", "--role", "tui", "gate.pair_requests"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    let listed = run.data();
    let waiting_ids: Vec<&str> = listed["requests"]
        .as_array()
        .unwrap()
        .iter()
        .map(|r| r["request_id"].as_str().unwrap())
        .collect();
    assert!(waiting_ids.contains(&id.as_str()), "{run:?}");
    assert!(device_names(&home).is_empty(), "nothing was paired");
    waiting.kill().unwrap();
    let _ = waiting.wait();
}

#[test]
fn an_unanswered_request_expires_and_every_paired_app_is_told() {
    // M27 (#4975): a test build's RLXD_TEST_PAIR_WAIT_MS stands for the 120 s wait.
    let home = TestHome::new().with_env("RLXD_TEST_PAIR_WAIT_MS", "1500");
    home.start_dev();
    let a = pair(&home, "a");
    let on_a = Stream::open(&home, Role::App, Some(&a), Some(&["gate"]));
    let asking = pair_in_background(&home, "late");
    let requested = on_a.until("gate.pair_requested").pop().unwrap();
    let expired = on_a.until("gate.pair_expired").pop().unwrap();
    assert_valid("gate-event.json", &expired);
    assert_eq!(
        expired["data"]["request_id"],
        requested["data"]["request_id"]
    );
    assert_eq!(expired["data"]["device"], "late");
    let (code, envelope) = finish(asking);
    assert_eq!(code, Some(1), "{envelope}");
    assert_eq!(envelope["error"]["code"], "not_gate", "{envelope}");
    assert!(
        envelope["error"]["message"]
            .as_str()
            .is_some_and(|m| m.contains("none came")),
        "{envelope}"
    );
    assert!(requests_as(&home, &a).is_empty(), "it waits no more");
    assert_eq!(device_names(&home), ["a"]);
}
