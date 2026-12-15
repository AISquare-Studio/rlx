//! The fleet watcher under rlxd (#105; handoff 3.3 and 7.3): rlxd runs `rlx fleet watch
//! --under-rlxd` while a local client follows `fleet` or `board` by name, ends it 30 s after
//! the last one leaves (here a test build's shorter linger), publishes what its lines decode
//! to for `app`, `cli` and `tui` alone, and says with a `daemon.gap` for each topic when what
//! the watcher would have said is missing: at each start, and after a flood.
//!
//! The watcher here is `tests/fixtures/fake-watch`'s (its README), which also answers as the
//! brain. Every test runs on all three systems.

mod common;

use std::path::PathBuf;
use std::process::Child;
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

use common::{TestHome, alive, eventually, eventually_or, kill_hard, workspace};
use rlxd_client::proto::{HelloParams, Role};
use rlxd_client::{Connection, Home, Incoming};
use serde_json::{Map, Value, json};

/// The stand-in `rlx`, as this OS runs it.
fn fake_watch() -> PathBuf {
    let name = if cfg!(windows) { "watch.cmd" } else { "watch" };
    workspace()
        .join("tests")
        .join("fixtures")
        .join("fake-watch")
        .join(name)
}

/// A home whose rlx is the stand-in, its linger `linger_ms`.
fn home_lingering(linger_ms: u64) -> TestHome {
    TestHome::new()
        .with_rlx(fake_watch())
        .with_env("RLXD_TEST_WATCH_LINGER_MS", &linger_ms.to_string())
}

fn lines_of(home: &TestHome, name: &str) -> Vec<String> {
    std::fs::read_to_string(home.root().join(name))
        .unwrap_or_default()
        .lines()
        .map(str::to_owned)
        .collect()
}

/// How many times the watcher started.
fn starts(home: &TestHome) -> usize {
    lines_of(home, "fake-watch.starts").len()
}

fn watcher(home: &TestHome) -> Value {
    home.status()["watcher"].clone()
}

fn running(home: &TestHome) -> bool {
    watcher(home)["running"] == true
}

/// Has the stand-in say `lines`, once rlxd took what it was told before.
fn say(home: &TestHome, lines: &[String]) {
    let queue = home.root().join("fake-watch.queue");
    eventually("the last lines said", || !queue.exists());
    let staged = home.root().join("fake-watch.queue.tmp");
    let mut text = lines.join("\n");
    text.push('\n');
    std::fs::write(&staged, text).unwrap();
    std::fs::rename(&staged, &queue).unwrap();
}

fn spawned(agent: &str) -> String {
    json!({"type": "fleet.agent_spawned", "data": {"agent_id": agent, "project": "prj_1",
        "role": "coder", "pty_id": null}})
    .to_string()
}

/// `rlxd events --topics … --follow`, a cli client, its events read on a thread of its own.
struct Follower {
    child: Child,
    events: mpsc::Receiver<Value>,
}

impl Follower {
    /// Follows `topics` (every topic when empty).
    fn of(home: &TestHome, topics: &[&str]) -> Self {
        let joined = topics.join(",");
        let mut args = vec!["events", "--follow"];
        if !topics.is_empty() {
            args.extend(["--topics", &joined]);
        }
        let mut child = home.spawn(&args);
        let stdout = child.stdout.take().unwrap();
        let (sender, events) = mpsc::channel();
        thread::spawn(move || {
            use std::io::BufRead;
            for line in std::io::BufReader::new(stdout).lines() {
                let Ok(line) = line else { return };
                let Ok(event) = serde_json::from_str::<Value>(&line) else {
                    continue;
                };
                if sender.send(event).is_err() {
                    return;
                }
            }
        });
        Self { child, events }
    }

    /// The events until one matching `done`, `done`'s included; a failed test after 10 s.
    fn until(&self, what: &str, done: impl Fn(&Value) -> bool) -> Vec<Value> {
        let deadline = Instant::now() + Duration::from_secs(10);
        let mut seen = Vec::new();
        loop {
            let left = deadline.saturating_duration_since(Instant::now());
            let event = self
                .events
                .recv_timeout(left)
                .unwrap_or_else(|_| panic!("never: {what}; seen {seen:#?}"));
            let last = done(&event);
            seen.push(event);
            if last {
                return seen;
            }
        }
    }

    /// What came within `wait`.
    fn within(&self, wait: Duration) -> Vec<Value> {
        let deadline = Instant::now() + wait;
        let mut seen = Vec::new();
        while let Ok(event) = self
            .events
            .recv_timeout(deadline.saturating_duration_since(Instant::now()))
        {
            seen.push(event);
        }
        seen
    }
}

impl Drop for Follower {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn is_gap_of(event: &Value, topic: &str) -> bool {
    event["type"] == "daemon.gap" && event["data"]["topics"] == json!([topic])
}

fn of_type<'a>(events: &'a [Value], r#type: &str) -> Vec<&'a Value> {
    events.iter().filter(|e| e["type"] == r#type).collect()
}

/// A connection of `role` following `topics`, its frames read on a thread of its own.
fn connection_following(home: &TestHome, role: Role, topics: &[&str]) -> mpsc::Receiver<Value> {
    let token = std::fs::read_to_string(Home::at(home.root()).token()).unwrap();
    let mut connection = Connection::open(&Home::at(home.root())).unwrap();
    let hello = HelloParams::new(token.trim(), "watcher-test", "0", role).unwrap();
    assert!(connection.hello(&hello).unwrap().is_ok());
    let params = json!({"topics": topics, "follow": true});
    let Value::Object(params) = params else {
        unreachable!()
    };
    connection.send("events.subscribe", params).unwrap();
    connection.send("status", Map::new()).unwrap();
    let (sender, frames) = mpsc::channel();
    thread::spawn(move || {
        while let Ok(incoming) = connection.read_incoming() {
            let line = match incoming {
                Incoming::Event(event) => event.line,
                Incoming::Reply(_) => continue,
            };
            if sender.send(serde_json::from_str(&line).unwrap()).is_err() {
                return;
            }
        }
    });
    frames
}

#[test]
fn a_local_follower_naming_fleet_or_board_starts_the_watcher_and_nothing_else_does() {
    let home = home_lingering(60_000);
    let started = home.start();
    let rlxd_pid = started["pid"].as_u64().unwrap();
    let all = Follower::of(&home, &[]);
    let needs = Follower::of(&home, &["needs_you", "run"]);
    let remote = connection_following(&home, Role::Remote, &["fleet", "board"]);
    // A replay holds none, though its stream lasts: 10,000 events to a client that reads none.
    home.emit(10_000);
    let replay = replaying(&home, &["fleet", "daemon"]);
    thread::sleep(Duration::from_millis(1500));
    assert_eq!(
        starts(&home),
        0,
        "started for every topic, needs_you, remote or a replay"
    );
    assert_eq!(watcher(&home)["running"], false, "{}", watcher(&home));

    let fleet = Follower::of(&home, &["fleet"]);
    eventually_or(
        "the watcher runs",
        || running(&home),
        || watcher(&home).to_string(),
    );
    let status = watcher(&home);
    assert_eq!(status["topics"], json!(["fleet"]), "{status}");
    assert!(
        status["pid"].is_u64() && status["since"].is_u64(),
        "{status}"
    );
    let start = lines_of(&home, "fake-watch.starts").remove(0);
    let said: Vec<&str> = start.split(' ').collect();
    assert_eq!(
        said[1],
        rlxd_pid.to_string(),
        "its parent named to it: {start}"
    );
    assert_eq!(&said[2..], ["fleet", "watch", "--under-rlxd"], "{start}");
    eventually("its record", || {
        records(&home)
            .iter()
            .any(|record| record["pid"] == status["pid"])
    });
    let record = records(&home).remove(0);
    assert_eq!(record["restartable"], false, "{record}");
    eventually("it heard the topics", || {
        lines_of(&home, "fake-watch.heard") == [r#"{"type":"topics","topics":["fleet"]}"#]
    });
    drop((all, needs, remote, replay, fleet));
}

/// A cli connection replaying `topics` from seq 0, without following, that reads nothing:
/// rlxd's stream to it waits on a full socket for as long as it is held.
fn replaying(home: &TestHome, topics: &[&str]) -> Connection {
    let token = std::fs::read_to_string(Home::at(home.root()).token()).unwrap();
    let mut connection = Connection::open(&Home::at(home.root())).unwrap();
    let hello = HelloParams::new(token.trim(), "watcher-test", "0", Role::Cli).unwrap();
    assert!(connection.hello(&hello).unwrap().is_ok());
    let Value::Object(params) = json!({"topics": topics, "since": 0, "follow": false}) else {
        unreachable!()
    };
    connection.send("events.subscribe", params).unwrap();
    connection
}

/// The live records of kind `fleet_watch` in the home's registry.
fn records(home: &TestHome) -> Vec<Value> {
    let Ok(entries) = std::fs::read_dir(home.root().join("daemons")) else {
        return Vec::new();
    };
    entries
        .filter_map(Result::ok)
        .filter(|entry| entry.path().extension().is_some_and(|ext| ext == "json"))
        .filter_map(|entry| std::fs::read_to_string(entry.path()).ok())
        .filter_map(|text| serde_json::from_str::<Value>(&text).ok())
        .filter(|record| record["kind"] == "fleet_watch")
        .collect()
}

#[test]
fn followers_share_one_watcher_a_window_back_inside_the_linger_keeps_it_and_then_it_ends() {
    let home = home_lingering(3_000);
    home.start();
    let fleet = Follower::of(&home, &["fleet"]);
    eventually("the watcher runs", || running(&home));
    let first = watcher(&home)["pid"].clone();
    let board = Follower::of(&home, &["board"]);
    eventually("both topics wanted", || {
        watcher(&home)["topics"] == json!(["fleet", "board"])
    });
    eventually("it heard both", || {
        lines_of(&home, "fake-watch.heard")
            .last()
            .map(String::as_str)
            == Some(r#"{"type":"topics","topics":["fleet","board"]}"#)
    });
    drop(fleet);
    drop(board);
    // The window hidden, then shown again inside the linger: the same watcher.
    let back = Follower::of(&home, &["fleet"]);
    thread::sleep(Duration::from_millis(3_500));
    assert_eq!(watcher(&home)["pid"], first, "{}", watcher(&home));
    assert_eq!(starts(&home), 1);
    drop(back);
    eventually_or(
        "ended a linger after the last left",
        || !running(&home) && !watcher(&home)["pid"].is_u64(),
        || watcher(&home).to_string(),
    );
    let pid = first.as_u64().unwrap();
    eventually("its process gone", || !alive(pid));
    eventually("its record gone", || records(&home).is_empty());
    assert_eq!(
        lines_of(&home, "fake-watch.order").len(),
        1,
        "its stdin closed"
    );
    assert_eq!(starts(&home), 1);
}

#[test]
fn what_it_says_reaches_local_followers_after_its_start_gap_and_never_remote() {
    let home = home_lingering(60_000);
    home.start();
    let remote = connection_following(&home, Role::Remote, &["fleet", "board"]);
    let fleet = Follower::of(&home, &["fleet"]);
    let everything = Follower::of(&home, &[]);
    let seen = fleet.until("fleet's start gap", |e| is_gap_of(e, "fleet"));
    assert_eq!(of_type(&seen, "daemon.gap").len(), 1, "{seen:#?}");
    say(
        &home,
        &[
            spawned("agt_1"),
            json!({"type": "board.note_added", "data": {"project": "prj_1", "seq": 4}}).to_string(),
        ],
    );
    let seen = fleet.until("the spawn", |e| e["type"] == "fleet.agent_spawned");
    assert_eq!(seen.last().unwrap()["data"]["agent_id"], "agt_1");
    let all = everything.until("the board line", |e| e["type"] == "board.note_added");
    assert_eq!(of_type(&all, "fleet.agent_spawned").len(), 1, "{all:#?}");
    assert!(
        fleet.within(Duration::from_millis(500)).is_empty(),
        "fleet's follower got board's"
    );
    let heard: Vec<Value> = remote.try_iter().collect();
    assert!(
        heard
            .iter()
            .all(|e| e["topic"] != "fleet" && e["topic"] != "board" && e["type"] != "daemon.gap"),
        "remote read them: {heard:#?}"
    );
}

#[test]
fn it_can_say_nothing_but_the_five_types_and_no_line_over_64_kib() {
    let home = home_lingering(60_000);
    home.start();
    // The gate topic is an app's that holds the gate alone: a cli naming it is refused.
    let everything = Follower::of(&home, &["fleet", "board", "needs_you", "run"]);
    everything.until("fleet's start gap", |e| is_gap_of(e, "fleet"));
    let refused = [
        json!({"type": "needs_you.raised", "data": {"id": "x", "source": "fleet",
            "agent_id": "agt_1", "reason": "permission", "text": "coder-1 needs you"}}),
        json!({"type": "gate.paired", "data": {"device": "d"}}),
        json!({"type": "run.done", "data": {"run_id": "r"}}),
        json!({"type": "fleet.agent_state", "data": {"agent_id": "agt_1", "state": "waiting",
            "text": "an agent's own words"}}),
        json!({"type": "fleet.agent_state", "data": {"agent_id": "agt_1"}}),
        json!({"type": "fleet.agent_state", "topic": "gate",
            "data": {"agent_id": "agt_1", "state": "waiting"}}),
    ];
    let mut lines: Vec<String> = refused.iter().map(Value::to_string).collect();
    lines.push("not json".to_owned());
    // A good line but for its length: 70 KiB of the whitespace JSON allows between fields.
    let long = spawned("agt_long").replacen(',', &format!(",{}", " ".repeat(70 * 1024)), 1);
    lines.push(long);
    lines.push(spawned("agt_ok"));
    say(&home, &lines);
    let seen = everything.until("the good line", |e| e["type"] == "fleet.agent_spawned");
    let told: Vec<&Value> = seen.iter().filter(|e| e["type"] != "daemon.gap").collect();
    assert_eq!(told.len(), 1, "{told:#?}");
    assert_eq!(told[0]["data"]["agent_id"], "agt_ok");
    assert!(
        everything.within(Duration::from_millis(500)).is_empty(),
        "something more was published"
    );
}

#[test]
fn what_it_says_before_its_hello_is_never_published() {
    let home = home_lingering(60_000);
    std::fs::write(
        home.root().join("fake-watch.early"),
        format!("{}\n", spawned("agt_early")),
    )
    .unwrap();
    home.start();
    let fleet = Follower::of(&home, &["fleet"]);
    let first = fleet.until("fleet's start gap", |e| is_gap_of(e, "fleet"));
    assert!(
        of_type(&first, "fleet.agent_spawned").is_empty(),
        "{first:#?}"
    );
    say(&home, &[spawned("agt_after")]);
    let seen = fleet.until("the line after", |e| e["type"] == "fleet.agent_spawned");
    let told = of_type(&seen, "fleet.agent_spawned");
    assert_eq!(told.len(), 1, "{seen:#?}");
    assert_eq!(told[0]["data"]["agent_id"], "agt_after");
}

#[test]
fn a_flood_is_dropped_and_said_as_one_gap_then_it_is_heard_again() {
    let home = home_lingering(60_000);
    home.start();
    let fleet = Follower::of(&home, &["fleet"]);
    fleet.until("fleet's start gap", |e| is_gap_of(e, "fleet"));
    let flood: Vec<String> = (0..3_000).map(|n| spawned(&format!("agt_{n}"))).collect();
    say(&home, &flood);
    let seen = fleet.until("the flood's gap", |e| is_gap_of(e, "fleet"));
    let told = of_type(&seen, "fleet.agent_spawned").len();
    assert!((500..=1_000).contains(&told), "{told} of 3000 published");
    assert!(
        fleet
            .within(Duration::from_millis(1_500))
            .iter()
            .all(|e| e["type"] != "fleet.agent_spawned"),
        "the flood went on after its gap"
    );
    say(&home, &[spawned("agt_after")]);
    let seen = fleet.until("a line after it", |e| e["type"] == "fleet.agent_spawned");
    assert_eq!(seen.last().unwrap()["data"]["agent_id"], "agt_after");
}

#[test]
fn a_watcher_that_crashes_is_started_again_and_its_followers_get_a_gap() {
    let home = home_lingering(60_000);
    home.start();
    let fleet = Follower::of(&home, &["fleet"]);
    let first = fleet.until("fleet's start gap", |e| is_gap_of(e, "fleet"));
    let first_gap = first.last().unwrap()["seq"].as_u64().unwrap();
    eventually("the watcher runs", || running(&home));
    let pid = watcher(&home)["pid"].as_u64().unwrap();
    kill_hard(pid);
    // What changed while it was down is never told: the gap says so.
    let seen = fleet.until("the restart's gap", |e| is_gap_of(e, "fleet"));
    let gap = &seen.last().unwrap()["data"];
    assert!(gap["from"].as_u64().unwrap() > first_gap, "{gap}");
    assert_eq!(gap["to"], seen.last().unwrap()["seq"], "{gap}");
    eventually("it runs again", || running(&home));
    assert_eq!(watcher(&home)["restarts"], 1, "{}", watcher(&home));
    assert_ne!(watcher(&home)["pid"], json!(pid));
    say(&home, &[spawned("agt_after")]);
    fleet.until("heard again", |e| e["type"] == "fleet.agent_spawned");
}

#[test]
fn a_watcher_that_dies_backs_off_and_one_of_another_protocol_is_never_heard() {
    let home = home_lingering(60_000);
    std::fs::write(home.root().join("fake-watch-dies"), "").unwrap();
    home.start();
    let fleet = Follower::of(&home, &["fleet"]);
    eventually_or(
        "it waits to start again",
        || watcher(&home)["error"]["code"] == "watcher_exited",
        || watcher(&home).to_string(),
    );
    eventually("a backoff", || watcher(&home)["backoff_ms"].is_u64());
    assert!(!running(&home));
    std::fs::remove_file(home.root().join("fake-watch-dies")).unwrap();
    std::fs::write(home.root().join("fake-watch-protocol"), "9").unwrap();
    eventually_or(
        "another protocol",
        || watcher(&home)["error"]["code"] == "watcher_incompatible",
        || watcher(&home).to_string(),
    );
    assert!(!running(&home));
    std::fs::remove_file(home.root().join("fake-watch-protocol")).unwrap();
    eventually_or("it runs", || running(&home), || watcher(&home).to_string());
    let seen = fleet.until("its start gap", |e| is_gap_of(e, "fleet"));
    assert_eq!(of_type(&seen, "fleet.agent_spawned").len(), 0);
}

#[test]
fn an_rlxd_killed_outright_takes_its_watcher_with_it() {
    let home = home_lingering(60_000);
    let started = home.start();
    let fleet = Follower::of(&home, &["fleet"]);
    eventually("the watcher runs", || running(&home));
    let pid = watcher(&home)["pid"].as_u64().unwrap();
    kill_hard(started["pid"].as_u64().unwrap());
    let deadline = Instant::now() + Duration::from_secs(3);
    while alive(pid) {
        assert!(
            Instant::now() < deadline,
            "the watcher outlived rlxd by 3 s"
        );
        thread::sleep(Duration::from_millis(50));
    }
    drop(fleet);
    home.wait_until_gone();
}
