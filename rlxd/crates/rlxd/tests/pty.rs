//! The PTY host (handoff 0.11.0, 1.4) against a real rlxd in a fresh home: task #28's
//! acceptance, by number where it has one.
//!
//! An app-role connection is a device `gate.pair` paired, in gate dev mode, as the
//! settings tests pair one. A `tui` or `remote` connection says its role in its hello.

mod common;

use std::process::Command;
use std::time::{Duration, Instant};

use common::{TestHome, assert_valid, eventually};
use rlxd_client::proto::{HelloParams, PtySubscribeParams, Role};
use rlxd_client::{Connection, Home, Incoming, Next};
use serde_json::{Value, json};

/// A command that prints `ready` then waits, as the handoff's check runs.
fn ready_argv() -> Value {
    if cfg!(windows) {
        json!(["cmd", "/c", "echo ready & timeout /t 30"])
    } else {
        json!(["sh", "-c", "echo ready; sleep 30"])
    }
}

fn call(home: &TestHome, method: &str, params: &Value) -> common::Run {
    home.rlxd(&["call", method, &params.to_string()])
}

fn spawn(home: &TestHome, params: Value) -> String {
    let run = call(home, "pty.spawn", &params);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_valid("pty-ref.json", &run.data());
    run.data()["pty_id"].as_str().unwrap().to_owned()
}

fn screen(home: &TestHome, id: &str) -> Value {
    let run = call(home, "pty.screen", &json!({ "pty_id": id }));
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_valid("pty-screen-reply.json", &run.data());
    run.data()
}

fn list(home: &TestHome) -> Value {
    let run = home.rlxd(&["call", "pty.list"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_valid("pty-list-reply.json", &run.data());
    run.data()
}

/// A connection to `home`'s rlxd that has said hello as `role`.
fn connect(home: &TestHome, role: Role) -> Connection {
    let home = Home::at(home.root());
    let token = std::fs::read_to_string(home.token()).unwrap();
    let mut connection = Connection::open(&home).unwrap();
    let hello = HelloParams::new(token.trim(), "pty-test", "0", role).unwrap();
    assert!(connection.hello(&hello).unwrap().is_ok());
    connection
}

fn request(connection: &mut Connection, method: &str, params: Value) -> rlxd_client::Reply {
    connection
        .request(method, params.as_object().cloned().unwrap_or_default())
        .unwrap()
}

/// `pty.list` says when each PTY last printed (#88: the fleet tells a working agent from a
/// quiet one by it, as tmux's `window_activity`), no earlier than its start.
#[test]
fn the_list_says_when_a_pty_last_printed() {
    let home = TestHome::new();
    home.start();
    let id = spawn(&home, json!({"argv": ready_argv(), "cols": 80, "rows": 24}));
    eventually("it printed", || {
        screen(&home, &id)["text"]
            .as_str()
            .unwrap()
            .contains("ready")
    });
    let listed = list(&home);
    let row = listed["ptys"]
        .as_array()
        .unwrap()
        .iter()
        .find(|row| row["pty_id"] == id.as_str())
        .unwrap()
        .clone();
    let started = row["started_at"].as_str().unwrap();
    let printed = row["last_output_at"]
        .as_str()
        .expect("last_output_at, once it printed");
    assert!(printed >= started, "{printed} before {started}");
}

#[test]
fn check_1_spawn_then_the_screen_says_ready() {
    let home = TestHome::new();
    home.start();
    let id = spawn(&home, json!({"argv": ready_argv(), "cols": 80, "rows": 24}));
    assert_eq!(id.len(), 32);
    eventually("the screen says ready", || {
        screen(&home, &id)["text"]
            .as_str()
            .unwrap()
            .contains("ready")
    });
    let shown = screen(&home, &id);
    assert_eq!(
        (shown["cols"].clone(), shown["rows"].clone()),
        (json!(80), json!(24))
    );
    assert_eq!(shown["exited"], false);
    assert_eq!(
        shown["text"].as_str().unwrap().matches('\n').count(),
        24,
        "a newline after every row"
    );
}

#[test]
fn a_pane_rlxd_spawns_keeps_claude_codes_memory_on() {
    // #68: only rlxd's own runs get CLAUDE_CODE_DISABLE_AUTO_MEMORY. A PTY pane (an
    // interactive Claude Code, a fleet agent) relies on its memory, and gets no switch.
    let home = TestHome::new();
    home.start();
    let argv = if cfg!(windows) {
        json!([
            "cmd",
            "/c",
            "echo mem=%CLAUDE_CODE_DISABLE_AUTO_MEMORY% & timeout /t 30"
        ])
    } else {
        json!([
            "sh",
            "-c",
            "echo mem=${CLAUDE_CODE_DISABLE_AUTO_MEMORY:-unset}; sleep 30"
        ])
    };
    let id = spawn(&home, json!({"argv": argv, "cols": 80, "rows": 24}));
    let unset = if cfg!(windows) {
        "mem=%CLAUDE_CODE_DISABLE_AUTO_MEMORY%"
    } else {
        "mem=unset"
    };
    eventually("the pane says whether it has the switch", || {
        screen(&home, &id)["text"]
            .as_str()
            .unwrap()
            .contains("mem=")
    });
    let text = screen(&home, &id)["text"].as_str().unwrap().to_owned();
    assert!(text.contains(unset), "{text}");
}

#[test]
fn check_1_a_pty_outlives_the_connection_that_spawned_it() {
    let home = TestHome::new();
    home.start();
    let mut first = connect(&home, Role::Tui);
    let params = json!({"argv": ready_argv(), "cols": 80, "rows": 24, "label": "coder"});
    let reply = request(&mut first, "pty.spawn", params);
    assert!(reply.is_ok(), "{}", reply.line);
    let id = reply.data().unwrap()["pty_id"].as_str().unwrap().to_owned();
    drop(first);
    // Another process, another connection: the PTY is still the home's.
    let ptys = list(&home);
    let found: Vec<&Value> = ptys["ptys"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|p| p["pty_id"] == id.as_str())
        .collect();
    assert_eq!(found.len(), 1, "{ptys}");
    assert_eq!(found[0]["label"], "coder");
    assert_eq!(found[0]["exited"], false);
    assert!(found[0]["pid"].as_u64().unwrap() > 0);
}

#[test]
fn check_1_an_ended_process_keeps_its_screen_and_status() {
    let home = TestHome::new();
    home.start();
    let argv = if cfg!(windows) {
        json!(["cmd", "/c", "echo bye & exit 3"])
    } else {
        json!(["sh", "-c", "echo bye; exit 3"])
    };
    let id = spawn(&home, json!({"argv": argv, "cols": 80, "rows": 24}));
    eventually("the process ends", || screen(&home, &id)["exited"] == true);
    let shown = screen(&home, &id);
    assert_eq!(shown["status"], 3, "{shown}");
    assert!(shown["text"].as_str().unwrap().contains("bye"), "{shown}");
    let ptys = list(&home);
    assert_eq!(ptys["ptys"][0]["status"], 3);
    // Its screen stays; it takes no more input or size, until it is killed.
    for (method, params) in [
        ("pty.write", json!({"pty_id": id, "text": "x"})),
        ("pty.resize", json!({"pty_id": id, "cols": 100, "rows": 30})),
    ] {
        let run = call(&home, method, &params);
        assert_eq!(run.error_code(), "pty_exited", "{method}: {run:?}");
    }
    assert_eq!(
        call(&home, "pty.kill", &json!({ "pty_id": id })).code(),
        Some(0)
    );
    assert_eq!(list(&home)["ptys"], json!([]));
    let gone = call(&home, "pty.screen", &json!({ "pty_id": id }));
    assert_eq!(gone.error_code(), "unknown_pty");
}

#[test]
fn check_1_a_process_ended_by_a_signal_says_so() {
    if cfg!(windows) {
        return;
    }
    let home = TestHome::new();
    home.start();
    let id = spawn(
        &home,
        json!({"argv": ["sh", "-c", "kill -TERM $$"], "cols": 80, "rows": 24}),
    );
    eventually("the process ends", || screen(&home, &id)["exited"] == true);
    let shown = screen(&home, &id);
    assert_eq!(
        (shown["status"].clone(), shown["signal"].clone()),
        (json!(143), json!(15))
    );
}

#[test]
fn the_pty_topic_carries_pty_exited() {
    let home = TestHome::new();
    home.start();
    let since = home.status()["seq"].as_u64().unwrap().to_string();
    let argv = if cfg!(windows) {
        json!(["cmd", "/c", "exit 3"])
    } else {
        json!(["sh", "-c", "exit 3"])
    };
    spawn(&home, json!({"argv": argv, "cols": 80, "rows": 24}));
    let events = home.rlxd(&[
        "events",
        "--topics",
        "pty",
        "--since",
        &since,
        "--follow",
        "--until",
        "pty.exited",
        "--timeout",
        "10",
    ]);
    let exited: Vec<Value> = events
        .lines()
        .into_iter()
        .filter(|e| e["type"] == "pty.exited")
        .collect();
    assert_eq!(exited.len(), 1, "{events:?}");
    assert_eq!(exited[0]["data"]["status"], 3);
    assert_valid("pty-exited.json", &exited[0]["data"]);
}

/// A program that counts, a line every 200 ms, for as long as it runs.
/// The test build's ticker (src/bin/ticker.rs): `tick <n>` every 200 ms, started in
/// moments on every OS. Windows PowerShell, the counter before, took past 10 s to start on
/// a loaded runner (#2794).
fn counter_argv() -> Value {
    json!([env!("CARGO_BIN_EXE_ticker")])
}

/// Waits for PTY `id` to count past `after`. The minute is a ceiling for a loaded runner,
/// not what the ticker takes. Fails showing what the PTY printed, and whether it ended.
fn counts_past(home: &TestHome, id: &str, after: u64, what: &str) {
    let deadline = Instant::now() + Duration::from_secs(60);
    loop {
        let shown = screen(home, id);
        let counted = count_in(&shown);
        if counted > after {
            return;
        }
        assert!(
            Instant::now() < deadline,
            "never: {what} (past {after} within 60 s): its screen {:?}, exited {}, \
             status {}, signal {}, error {}",
            shown["text"],
            shown["exited"],
            shown["status"],
            shown["signal"],
            shown["error"]
        );
        std::thread::sleep(Duration::from_millis(100));
    }
}

/// The highest count on `id`'s screen, 0 before the first.
fn count(home: &TestHome, id: &str) -> u64 {
    count_in(&screen(home, id))
}

/// The highest `tick <n>` on `shown`, a `pty.screen` reply.
fn count_in(shown: &Value) -> u64 {
    shown["text"]
        .as_str()
        .unwrap()
        .lines()
        .filter_map(|line| line.trim().strip_prefix("tick ")?.parse().ok())
        .max()
        .unwrap_or(0)
}

/// #2479: a panic in a PTY's screen model, which parses what a program writes, ends that
/// PTY, `error: screen_failed`, and neither rlxd nor its other PTYs. A test-only method
/// plants the panic: in the parser on the program's next output, in printing the screen,
/// or in a resize.
#[test]
fn a_panic_in_one_ptys_screen_model_ends_that_pty_alone() {
    let home = TestHome::new();
    home.start();
    let pid = home.status()["pid"].clone();
    let since = home.status()["seq"].as_u64().unwrap().to_string();
    let bystander = spawn(
        &home,
        json!({"argv": counter_argv(), "cols": 80, "rows": 24}),
    );
    let mut failed = Vec::new();
    for at in ["output", "screen", "resize"] {
        let id = spawn(
            &home,
            json!({"argv": counter_argv(), "cols": 80, "rows": 24}),
        );
        counts_past(&home, &id, 0, &format!("{at}: it counts"));
        let run = call(&home, "debug.pty_panic", &json!({"pty_id": id, "at": at}));
        assert_eq!(run.code(), Some(0), "{at}: {run:?}");
        match at {
            // The call that panics is answered, from the blank screen in its place.
            "screen" => assert_eq!(screen(&home, &id)["error"], "screen_failed", "{at}"),
            "resize" => {
                let resize = json!({"pty_id": id, "cols": 100, "rows": 30});
                let run = call(&home, "pty.resize", &resize);
                assert_eq!(run.error_code(), "pty_exited", "{at}: {run:?}");
            }
            _ => {}
        }
        eventually("rlxd ends the pty", || screen(&home, &id)["exited"] == true);
        let shown = screen(&home, &id);
        assert_eq!(shown["error"], "screen_failed", "{at}: {shown}");
        assert!(
            !shown["text"].as_str().unwrap().contains("tick"),
            "{at}: {shown}"
        );
        let run = call(&home, "pty.write", &json!({"pty_id": id, "text": "x"}));
        assert_eq!(run.error_code(), "pty_exited", "{at}: {run:?}");
        #[cfg(unix)]
        {
            let pgid = list(&home)["ptys"]
                .as_array()
                .unwrap()
                .iter()
                .find(|pty| pty["pty_id"] == id.as_str())
                .unwrap()["pid"]
                .as_u64()
                .unwrap();
            eventually("its processes are gone", || group(pgid).is_empty());
        }

        // The same rlxd goes on, and so does the other PTY: its output, screen and size.
        assert_eq!(home.status()["pid"], pid, "{at}");
        let before = count(&home, &bystander);
        counts_past(
            &home,
            &bystander,
            before,
            &format!("{at}: the other pty counts on"),
        );
        let resize = json!({"pty_id": bystander, "cols": 81, "rows": 24});
        assert_eq!(call(&home, "pty.resize", &resize).code(), Some(0), "{at}");
        assert!(screen(&home, &bystander)["error"].is_null(), "{at}");
        failed.push(id);
    }

    let ptys = list(&home)["ptys"].as_array().unwrap().clone();
    assert_eq!(ptys.len(), 4);
    for pty in &ptys {
        let id = pty["pty_id"].as_str().unwrap();
        if id == bystander {
            assert_eq!(
                (&pty["exited"], &pty["error"]),
                (&json!(false), &Value::Null)
            );
        } else {
            assert_eq!(
                (&pty["exited"], &pty["error"]),
                (&json!(true), &json!("screen_failed"))
            );
        }
    }
    let events = home.rlxd(&["events", "--topics", "pty", "--since", &since]);
    let exited: Vec<Value> = events
        .lines()
        .into_iter()
        .filter(|e| e["type"] == "pty.exited")
        .collect();
    assert_eq!(exited.len(), 3, "{events:?}");
    for (event, id) in exited.iter().zip(&failed) {
        assert_eq!(event["data"]["pty_id"], id.as_str());
        assert_eq!(event["data"]["error"], "screen_failed");
        assert_valid("pty-exited.json", &event["data"]);
    }
    let log = home.log();
    assert_eq!(log.matches("the screen model failed").count(), 3, "{log}");
    assert!(log.contains("debug.pty_panic: the screen model panics on the program's output"));
}

#[test]
fn text_goes_to_the_program_as_typed() {
    let home = TestHome::new();
    home.start();
    let argv = if cfg!(windows) {
        json!(["cmd", "/q"])
    } else {
        json!(["cat"])
    };
    let id = spawn(&home, json!({"argv": argv, "cols": 80, "rows": 24}));
    let text = if cfg!(windows) {
        "echo hello\r"
    } else {
        "hello\r"
    };
    let run = call(&home, "pty.write", &json!({"pty_id": id, "text": text}));
    assert_eq!(run.code(), Some(0), "{run:?}");
    eventually("the program echoes it", || {
        screen(&home, &id)["text"]
            .as_str()
            .unwrap()
            .matches("hello")
            .count()
            >= 2
    });
}

#[cfg(unix)]
#[test]
fn a_resize_reaches_the_program() {
    let home = TestHome::new();
    home.start();
    let id = spawn(
        &home,
        json!({"argv": ["sh", "-c", "read x; stty size; sleep 30"], "cols": 80, "rows": 24}),
    );
    let run = call(
        &home,
        "pty.resize",
        &json!({"pty_id": id, "cols": 100, "rows": 30}),
    );
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(
        call(&home, "pty.write", &json!({"pty_id": id, "text": "\r"})).code(),
        Some(0)
    );
    eventually("stty sees the new size", || {
        screen(&home, &id)["text"]
            .as_str()
            .unwrap()
            .contains("30 100")
    });
    let shown = screen(&home, &id);
    assert_eq!(
        (shown["cols"].clone(), shown["rows"].clone()),
        (json!(100), json!(30))
    );
}

/// The pids in process group `pgid`, by `pgrep`.
#[cfg(unix)]
fn group(pgid: u64) -> Vec<String> {
    let out = Command::new("pgrep")
        .args(["-g", &pgid.to_string()])
        .output()
        .unwrap();
    String::from_utf8_lossy(&out.stdout)
        .split_whitespace()
        .map(str::to_owned)
        .collect()
}

#[cfg(unix)]
#[test]
fn check_4_pty_kill_leaves_no_process_of_the_tree() {
    let home = TestHome::new();
    home.start();
    // The whole tree ignores SIGHUP and SIGTERM, as an ignored signal stays ignored
    // across exec: only the SIGKILL after the grace period ends it.
    let script = "trap '' HUP TERM; sleep 300 & sleep 300 & echo started; wait";
    let id = spawn(
        &home,
        json!({"argv": ["sh", "-c", script], "cols": 80, "rows": 24}),
    );
    eventually("the tree is up", || {
        screen(&home, &id)["text"]
            .as_str()
            .unwrap()
            .contains("started")
    });
    let pid = list(&home)["ptys"][0]["pid"].as_u64().unwrap();
    assert!(group(pid).len() >= 3, "sh and two sleeps: {:?}", group(pid));
    let started = Instant::now();
    assert_eq!(
        call(&home, "pty.kill", &json!({ "pty_id": id })).code(),
        Some(0)
    );
    assert_eq!(
        group(pid),
        Vec::<String>::new(),
        "after {:?}",
        started.elapsed()
    );
    assert_eq!(list(&home)["ptys"], json!([]));
}

/// `ps`'s state for `pid`: "" once there is no such process.
#[cfg(unix)]
fn process_state(pid: u64) -> String {
    let out = Command::new("ps")
        .args(["-o", "stat=", "-p", &pid.to_string()])
        .output()
        .unwrap();
    String::from_utf8_lossy(&out.stdout).trim().to_owned()
}

/// #2574 major 2: a process that ended stays a zombie until `pty.kill`, so its pid and
/// group id can be no one else's when the kill signals the group; then it is reaped.
/// `rlxd stop` reaps the ones it holds too.
#[cfg(unix)]
#[test]
fn an_ended_leader_stays_a_zombie_until_pty_kill_reaps_it() {
    let home = TestHome::new();
    home.start();
    let mut pids = Vec::new();
    for code in [3, 4] {
        let argv = json!(["sh", "-c", format!("exit {code}")]);
        let id = spawn(&home, json!({"argv": argv, "cols": 80, "rows": 24}));
        eventually("it ends", || screen(&home, &id)["exited"] == true);
        let pid = list(&home)["ptys"]
            .as_array()
            .unwrap()
            .iter()
            .find(|pty| pty["pty_id"] == id.as_str())
            .unwrap()["pid"]
            .as_u64()
            .unwrap();
        assert!(
            process_state(pid).starts_with('Z'),
            "{}",
            process_state(pid)
        );
        pids.push((id, pid));
    }
    std::thread::sleep(Duration::from_millis(500));
    assert!(
        process_state(pids[0].1).starts_with('Z'),
        "kept, not reaped"
    );
    let run = call(&home, "pty.kill", &json!({ "pty_id": pids[0].0 }));
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(process_state(pids[0].1), "", "reaped by pty.kill");
    assert!(process_state(pids[1].1).starts_with('Z'));
    home.stop();
    assert_eq!(process_state(pids[1].1), "", "reaped by rlxd stop");
}

/// #2585 minor 7: `pty.kill` doesn't wait for the screen to take a heavy write. rlxd
/// signals the group before it takes the PTY's lock, and the reader lets go within 64
/// bytes. ESC#8 fills the whole screen: at 1000x1000, a million cells for three bytes.
#[cfg(unix)]
#[test]
fn pty_kill_is_quick_while_the_screen_takes_a_heavy_write() {
    let home = TestHome::new();
    home.start();
    let fill = "\\033#8".repeat(16);
    let argv = json!(["sh", "-c", format!("while :; do printf '{fill}'; done")]);
    let id = spawn(&home, json!({"argv": argv, "cols": 1000, "rows": 1000}));
    // Deep in it by now: the program writes far faster than the screen takes it.
    std::thread::sleep(Duration::from_secs(2));
    let start = Instant::now();
    let run = call(&home, "pty.kill", &json!({ "pty_id": id }));
    let took = start.elapsed();
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert!(took < Duration::from_secs(5), "pty.kill took {took:?}");
}

#[cfg(unix)]
#[test]
fn rlxd_stop_ends_every_pty() {
    let home = TestHome::new();
    home.start();
    // It ignores the hangup a closing terminal sends: only rlxd's own kill ends it.
    let script = "trap '' HUP; sleep 300";
    let id = spawn(
        &home,
        json!({"argv": ["sh", "-c", script], "cols": 80, "rows": 24}),
    );
    let pid = list(&home)["ptys"][0]["pid"].as_u64().unwrap();
    eventually("the program runs", || !group(pid).is_empty());
    assert_eq!(home.rlxd(&["stop"]).code(), Some(0));
    eventually("the group is gone", || group(pid).is_empty());
    let _ = id;
}

#[test]
fn check_6_each_role_gets_what_it_may() {
    let home = TestHome::new();
    home.start_dev();
    let id = spawn(&home, json!({"argv": ready_argv(), "cols": 80, "rows": 24}));
    let spawn_params = json!({"argv": ready_argv(), "cols": 80, "rows": 24});
    let calls = [
        ("pty.list", json!({})),
        ("pty.screen", json!({ "pty_id": id })),
        ("pty.write", json!({"pty_id": id, "text": "x"})),
        ("pty.resize", json!({"pty_id": id, "cols": 81, "rows": 24})),
        ("pty.spawn", spawn_params),
    ];
    // remote lists the PTYs and reads none (hub #4574).
    let allowed = |role: Role, method: &str| match role {
        Role::Remote => method == "pty.list",
        _ => true,
    };
    for role in [Role::Tui, Role::Remote] {
        let mut connection = connect(&home, role);
        for (method, params) in &calls {
            let reply = request(&mut connection, method, params.clone());
            if allowed(role, method) {
                assert!(reply.is_ok(), "{role:?} {method}: {}", reply.line);
            } else {
                let error = reply.error().unwrap();
                assert_eq!(error.code, "role_not_allowed", "{role:?} {method}");
                let line: Value = serde_json::from_str(&reply.line).unwrap();
                assert_eq!(
                    line["error"]["detail"],
                    json!({"role": "remote", "method": method})
                );
            }
        }
        let kill = request(
            &mut connection,
            "pty.kill",
            json!({"pty_id": "0".repeat(32)}),
        );
        let expected = if role == Role::Remote {
            "role_not_allowed"
        } else {
            "unknown_pty"
        };
        assert_eq!(kill.error().unwrap().code, expected, "{role:?}");
    }

    // The app reads and nothing more.
    let pair = call(&home, "gate.pair", &json!({"device": "Sam MacBook"}));
    assert_eq!(pair.code(), Some(0), "{pair:?}");
    let credential = pair.data()["gate_credential"].as_str().unwrap().to_owned();
    std::fs::write(home.root().join("test-gate-credential"), credential).unwrap();
    for (method, params) in &calls {
        let run = home.rlxd(&["call", "--as-app", method, &params.to_string()]);
        if matches!(*method, "pty.list" | "pty.screen") {
            assert_eq!(run.code(), Some(0), "app {method}: {run:?}");
        } else {
            assert_eq!(
                run.error_code(),
                "role_not_allowed",
                "app {method}: {run:?}"
            );
            assert_eq!(
                run.json()["error"]["detail"],
                json!({"role": "app", "method": method})
            );
        }
    }
    let kill = home.rlxd(&[
        "call",
        "--as-app",
        "pty.kill",
        &json!({ "pty_id": id }).to_string(),
    ]);
    assert_eq!(kill.error_code(), "role_not_allowed");
    // And a cli connection may do everything, killing included.
    assert_eq!(
        call(&home, "pty.kill", &json!({ "pty_id": id })).code(),
        Some(0)
    );
}

/// #2574 minor 5, and the manager's ruling on it: the longest write there is, of control
/// characters, which JSON writes in six bytes each, fits a frame; one byte more, as text,
/// a paste or key names, gets `write_too_large {max, bytes}`, with the connection left
/// open for the next request.
#[cfg(unix)]
#[test]
fn the_longest_write_fits_a_frame_and_a_longer_one_is_refused_by_name() {
    let home = TestHome::new();
    home.start();
    let id = spawn(
        &home,
        json!({"argv": ["sh", "-c", "stty raw -echo; cat > /dev/null"], "cols": 80, "rows": 24}),
    );
    let mut connection = connect(&home, Role::Cli);
    let most = "\u{1}".repeat(rlxd_proto::MAX_PTY_WRITE);
    let reply = request(
        &mut connection,
        "pty.write",
        json!({"pty_id": id, "text": most}),
    );
    assert!(reply.is_ok(), "{reply:?}");
    let over = "\u{1}".repeat(rlxd_proto::MAX_PTY_WRITE + 1);
    let keys: Vec<String> = (0..=rlxd_proto::MAX_PTY_WRITE / 4)
        .map(|_| "Home".to_owned())
        .collect();
    let bytes = keys.len() * 4;
    // Each on its own, and each beside a `null` of another (#2649).
    for (input, size) in [
        (json!({ "text": over }), over.len()),
        (json!({ "paste": over }), over.len()),
        (json!({ "keys": keys }), bytes),
        (json!({"text": null, "paste": over}), over.len()),
        (json!({"paste": null, "keys": keys}), bytes),
        (json!({"keys": null, "text": over}), over.len()),
    ] {
        let mut params = input.clone();
        params["pty_id"] = json!(id);
        let reply = request(&mut connection, "pty.write", params);
        let error = reply.error().unwrap();
        assert_eq!(error.code, "write_too_large", "{input:.40}: {reply:?}");
        let line: Value = serde_json::from_str(&reply.line).unwrap();
        assert_eq!(
            line["error"]["detail"],
            json!({"max": rlxd_proto::MAX_PTY_WRITE, "bytes": size})
        );
        let reply = request(&mut connection, "pty.list", json!({}));
        assert!(reply.is_ok(), "the connection goes on: {reply:?}");
    }
}

/// #2641 major 2 and the #28 tester's round 2 (#2649): one PTY's flood of distinct long
/// characters, more than its quota, leaves a PTY spawned after it, the first one killed,
/// showing characters no PTY printed before as they are.
#[cfg(unix)]
#[test]
fn one_ptys_flood_of_characters_leaves_a_new_ptys_alone() {
    let home = TestHome::new();
    home.start();
    let flood = "import sys\n\
                 sys.stdout.write(''.join(chr(c) for c in range(0x20000, 0x20000 + 326000)))\n\
                 sys.stdout.write('\\nflooded\\n'); sys.stdout.flush()\n\
                 import time; time.sleep(60)";
    let a = spawn(
        &home,
        json!({"argv": ["python3", "-c", flood], "cols": 80, "rows": 24}),
    );
    let deadline = Instant::now() + Duration::from_secs(180);
    while !screen(&home, &a)["text"]
        .as_str()
        .unwrap()
        .contains("flooded")
    {
        assert!(Instant::now() < deadline, "the flood never ended");
        std::thread::sleep(Duration::from_millis(500));
    }
    assert_eq!(
        call(&home, "pty.kill", &json!({ "pty_id": a })).code(),
        Some(0)
    );
    // Characters of more than three bytes that nothing in these tests prints elsewhere.
    let line = "a🦩b xज्ञy ঙ্ক 🫠";
    let argv = json!(["sh", "-c", format!("printf '%s\\n' '{line}'; sleep 30")]);
    let b = spawn(&home, json!({"argv": argv, "cols": 80, "rows": 24}));
    eventually("the new pty shows its line as it is", || {
        screen(&home, &b)["text"].as_str().unwrap().contains(line)
    });
}

/// The manager's ruling on #2574 minor 5: a frame over the 1 MiB rlxd reads gets
/// `frame_too_large`, and the connection goes on, a request's and a stream's alike.
#[test]
fn a_frame_over_the_limit_is_refused_by_name_and_the_connection_goes_on() {
    let home = TestHome::new();
    home.start();
    let id = spawn(&home, json!({"argv": ready_argv(), "cols": 80, "rows": 24}));
    let huge = "x".repeat(2 << 20);
    let refused = |reply: &rlxd_client::Reply| {
        assert_eq!(
            reply.error().unwrap().code,
            "frame_too_large",
            "{}",
            reply.line
        );
        let line: Value = serde_json::from_str(&reply.line).unwrap();
        assert_eq!(line["error"]["detail"], json!({"max": 1 << 20}));
    };
    let mut connection = connect(&home, Role::Cli);
    let reply = request(
        &mut connection,
        "pty.write",
        json!({"pty_id": id, "text": huge}),
    );
    refused(&reply);
    for _ in 0..2 {
        let reply = request(&mut connection, "pty.list", json!({}));
        assert!(reply.is_ok(), "the connection goes on: {}", reply.line);
    }

    let params = PtySubscribeParams::new(&id, false).unwrap();
    let mut stream = connect(&home, Role::Cli).subscribe_pty(&params).unwrap();
    assert!(matches!(stream.next_frame().unwrap(), Next::Event(_)));
    let reply_to = |stream: &mut rlxd_client::Subscription, method: &str, params: Value| {
        stream
            .send(method, params.as_object().cloned().unwrap_or_default())
            .unwrap();
        loop {
            if let Incoming::Reply(reply) = stream.next_incoming().unwrap() {
                break reply;
            }
        }
    };
    let reply = reply_to(
        &mut stream,
        "pty.write",
        json!({"pty_id": id, "text": huge}),
    );
    refused(&reply);
    let reply = reply_to(&mut stream, "pty.write", json!({"pty_id": id, "text": "x"}));
    assert!(reply.is_ok(), "the stream goes on: {}", reply.line);
}

/// #2574 minor 6: a program that never reads its input fills rlxd's queue for it, and
/// then a write gets `pty_busy`, a code of its own, not `internal`.
#[cfg(unix)]
#[test]
fn a_program_that_reads_nothing_makes_a_write_busy() {
    let home = TestHome::new();
    home.start();
    let id = spawn(
        &home,
        json!({"argv": ["sh", "-c", "stty raw -echo; sleep 60"], "cols": 80, "rows": 24}),
    );
    let mut connection = connect(&home, Role::Cli);
    let most = "x".repeat(rlxd_proto::MAX_PTY_WRITE);
    let busy = (0..200).find_map(|_| {
        let reply = request(
            &mut connection,
            "pty.write",
            json!({"pty_id": id, "text": most}),
        );
        reply.error().cloned()
    });
    let busy = busy.expect("a write is refused once 16 MiB wait");
    assert_eq!(busy.code, "pty_busy", "{busy:?}");
}

/// #2574 minor 8: a screen with more history than a client reads in one line (16 MiB,
/// which JSON's escapes reach sooner) is refused as `screen_too_long`, and the screen
/// without its history still comes.
#[cfg(unix)]
#[test]
fn a_screen_longer_than_a_client_reads_is_refused() {
    let home = TestHome::new();
    home.start();
    // Each cell another colour pair: the capture writes both for every cell.
    let program = r#"
import sys
a = "\x1b[38;2;200;10;10;48;2;10;200;10mx"
b = "\x1b[38;2;10;10;200;48;2;200;200;10my"
line = (a + b) * 40 + "\x1b[0m\r\n"
sys.stdout.write(line * 7000)
sys.stdout.flush()
print("done")
import time; time.sleep(60)
"#;
    let id = spawn(
        &home,
        json!({"argv": ["python3", "-c", program], "cols": 80, "rows": 24}),
    );
    // 17 MB of colour for a debug build's screen to take: slow on a CI runner.
    let deadline = Instant::now() + Duration::from_secs(180);
    loop {
        let shown = screen(&home, &id);
        if shown["history"].as_u64().unwrap() >= 6900
            && shown["text"].as_str().unwrap().contains("done")
        {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "the history never filled: {}",
            shown["history"]
        );
        std::thread::sleep(Duration::from_millis(500));
    }
    let all = call(
        &home,
        "pty.screen",
        &json!({"pty_id": id, "scrollback": 50_000}),
    );
    assert_eq!(all.error_code(), "screen_too_long", "{all:?}");
    let some = call(
        &home,
        "pty.screen",
        &json!({"pty_id": id, "scrollback": 100}),
    );
    assert_eq!(some.code(), Some(0), "{some:?}");
}

/// The #28 tester's minor: `rlxd call pty.subscribe` prints the stream, a
/// `pty.snapshot` first, as `rlxd call events.subscribe` does, and ends with the PTY.
#[test]
fn rlxd_call_prints_a_pty_stream() {
    let home = TestHome::new();
    home.start();
    let id = spawn(&home, json!({"argv": ready_argv(), "cols": 80, "rows": 24}));
    let params = json!({"pty_id": id, "read_only": true}).to_string();
    let stream = home.spawn(&["call", "pty.subscribe", &params]);
    std::thread::sleep(Duration::from_secs(1));
    assert_eq!(
        call(&home, "pty.kill", &json!({ "pty_id": id })).code(),
        Some(0)
    );
    let run = common::finish(stream);
    assert_eq!(run.code(), Some(0), "{run:?}");
    let first: Value = serde_json::from_str(run.stdout.lines().next().unwrap()).unwrap();
    assert_eq!(first["type"], "pty.snapshot", "{run:?}");
    assert!(run.stdout.contains("\"pty.exited\""), "{run:?}");
}

#[test]
fn a_home_holds_at_most_its_limit_of_ptys_exited_ones_included() {
    // The limit is 64 (a unit test pins it). Here a test build's smaller one, so the
    // check never needs 64 pseudo-terminals at once on a shared runner (#2853).
    const LIMIT: usize = 4;
    let home = TestHome::new().with_env("RLXD_TEST_MAX_PTYS", &LIMIT.to_string());
    home.start();
    let argv = if cfg!(windows) {
        json!(["cmd", "/c", "exit 0"])
    } else {
        json!(["true"])
    };
    let ids: Vec<String> = (0..LIMIT)
        .map(|_| spawn(&home, json!({"argv": argv, "cols": 20, "rows": 5})))
        .collect();
    // Exited ones count.
    for id in &ids {
        eventually("it exits", || screen(&home, id)["exited"] == true);
    }
    let refused = call(
        &home,
        "pty.spawn",
        &json!({"argv": argv, "cols": 20, "rows": 5}),
    );
    assert_eq!(refused.error_code(), "too_many_ptys", "{refused:?}");
    assert_eq!(refused.json()["error"]["detail"], json!({"max": LIMIT}));
    assert_eq!(
        call(&home, "pty.kill", &json!({"pty_id": ids[0]})).code(),
        Some(0)
    );
    spawn(&home, json!({"argv": argv, "cols": 20, "rows": 5}));
}

#[test]
fn a_spawn_that_cannot_start_and_an_unknown_pty_say_why() {
    let home = TestHome::new();
    home.start();
    let missing_dir = home.root().join("no-such-dir");
    for params in [
        json!({"argv": ["rlxd-test-no-such-program"], "cols": 80, "rows": 24}),
        json!({"argv": ready_argv(), "cols": 80, "rows": 24,
               "cwd": missing_dir.to_string_lossy()}),
        json!({"argv": ready_argv(), "cols": 80, "rows": 24, "cwd": "relative"}),
    ] {
        let run = call(&home, "pty.spawn", &params);
        assert_eq!(run.error_code(), "spawn_failed", "{params}: {run:?}");
    }
    let wrong = call(
        &home,
        "pty.spawn",
        &json!({"argv": [], "cols": 80, "rows": 24}),
    );
    assert_eq!(wrong.error_code(), "invalid_params");
    let unknown = call(&home, "pty.screen", &json!({"pty_id": "0".repeat(32)}));
    assert_eq!(unknown.error_code(), "unknown_pty");
    assert_eq!(list(&home)["ptys"], json!([]));
}

#[test]
fn spawn_sets_the_terminal_and_the_environment_asked_for() {
    if cfg!(windows) {
        return;
    }
    let home = TestHome::new();
    home.start();
    let script = "echo \"T=$TERM C=$COLORTERM X=$RLXD_X H=${HOME+set}\"; pwd; sleep 30";
    let dir = std::fs::canonicalize(home.root()).unwrap();
    let id = spawn(
        &home,
        json!({"argv": ["sh", "-c", script], "cols": 80, "rows": 24,
               "cwd": dir.to_string_lossy(), "env": {"RLXD_X": "1", "HOME": null}}),
    );
    eventually("the program prints its environment", || {
        let text = screen(&home, &id)["text"].as_str().unwrap().to_owned();
        text.contains("T=xterm-256color C=truecolor X=1 H=\n")
            && text.contains(&dir.to_string_lossy().to_string())
    });
}

/// #48 (hub #4436): a PTY's process starts from nothing but the allowlist of rlxd's own
/// environment (`rlxd::child_env`), `RLX_HOME` and the terminal: not a session's secret
/// (the `CLAUDE_CODE_MESSAGING_TOKEN` canary), nor what ties rlxd's starter to a session,
/// a board, an agent or a tmux server (#2574 major 3), nor anything else. `env` can put
/// any of it back.
#[test]
fn a_ptys_process_gets_the_allowlist_of_rlxds_environment_alone() {
    if cfg!(windows) {
        return;
    }
    let mut home = TestHome::new();
    for (name, value) in [
        ("CLAUDE_CODE_MESSAGING_TOKEN", "canary-5f1e9a"),
        ("CLAUDECODE", "1"),
        ("TERM_PROGRAM", "vscode"),
        ("TMUX", "/private/tmp/tmux-501/asq,1,0"),
        ("TMUX_PANE", "%9"),
        ("AISQUARE_PERSONA", "Ava"),
        ("ANTHROPIC_CUSTOM_HEADERS", "x-run: 1"),
        ("CODEX_HOME", "/somewhere/codex"),
        ("RLXD_DROPPED", "yes"),
        ("LC_RLXD_CHECK", "kept"),
        ("NO_PROXY", "kept.invalid"),
    ] {
        home = home.with_env(name, value);
    }
    home.start();
    let names = "CLAUDE_CODE_MESSAGING_TOKEN CLAUDECODE TERM_PROGRAM TMUX TMUX_PANE \
                 AISQUARE_PERSONA ANTHROPIC_CUSTOM_HEADERS CODEX_HOME RLXD_DROPPED LC_RLXD_CHECK \
                 NO_PROXY TERM";
    let script = format!(
        "for v in {names}; do eval \"echo $v=\\${{$v-unset}}\"; done; \
         [ \"$RLX_HOME\" -ef . ] && echo RLX_HOME=here; sleep 30"
    );
    let root = std::fs::canonicalize(home.root()).unwrap();
    let id = spawn(
        &home,
        json!({"argv": ["sh", "-c", script], "cols": 80, "rows": 24,
               "cwd": root.to_string_lossy(), "env": {"TMUX_PANE": "%1"}}),
    );
    let expected = [
        "CLAUDE_CODE_MESSAGING_TOKEN=unset",
        "CLAUDECODE=unset",
        "TERM_PROGRAM=unset",
        "TMUX=unset",
        "TMUX_PANE=%1",
        "AISQUARE_PERSONA=unset",
        "ANTHROPIC_CUSTOM_HEADERS=unset",
        "CODEX_HOME=unset",
        "RLXD_DROPPED=unset",
        "LC_RLXD_CHECK=kept",
        "NO_PROXY=kept.invalid",
        "TERM=xterm-256color",
        "RLX_HOME=here",
    ];
    let shown = || screen(&home, &id)["text"].as_str().unwrap().to_owned();
    eventually("the program prints its environment", || {
        shown().contains("RLX_HOME=")
    });
    let lines: Vec<String> = shown().lines().map(str::to_owned).collect();
    assert_eq!(lines[..expected.len()], expected, "{lines:?}");
    // rlxd's log names what it left out, never a value.
    let log = home.log();
    assert!(!log.contains("canary-5f1e9a"), "{log}");
    assert!(log.contains("CLAUDE_CODE_MESSAGING_TOKEN"), "{log}");
}

/// The handoff's own check, with `cmp`: tmux and rlxd show the same frame for the same
/// screen, byte for byte.
#[cfg(unix)]
#[test]
fn check_2_the_frame_matches_tmux_byte_for_byte() {
    let required = std::env::var_os("RLXD_TMUX_REQUIRED").is_some_and(|v| v == "1");
    if Command::new("tmux").arg("-V").output().is_err() {
        assert!(!required, "RLXD_TMUX_REQUIRED=1, and tmux is not on PATH");
        eprintln!("tmux is not on PATH: the frame was not compared");
        return;
    }
    let home = TestHome::new();
    home.start();
    let socket = format!("rlxd-cmp-{}", std::process::id());
    let tmux = |args: &[&str]| {
        Command::new("tmux")
            .args(["-L", &socket, "-f", "/dev/null"])
            .args(args)
            .output()
            .unwrap()
    };
    let script = "printf '\\033[31mred\\033[0m plain'; sleep 30";
    assert!(
        tmux(&["new-session", "-d", "-x", "80", "-y", "24", script])
            .status
            .success()
    );
    let id = spawn(
        &home,
        json!({"argv": ["sh", "-c", script], "cols": 80, "rows": 24}),
    );
    let deadline = Instant::now() + Duration::from_secs(10);
    let (theirs, ours) = loop {
        let theirs = tmux(&["capture-pane", "-e", "-p"]).stdout;
        let ours = screen(&home, &id)["text"]
            .as_str()
            .unwrap()
            .as_bytes()
            .to_vec();
        if (theirs == ours && !theirs.is_empty()) || Instant::now() > deadline {
            break (theirs, ours);
        }
        std::thread::sleep(Duration::from_millis(100));
    };
    let _ = tmux(&["kill-server"]);
    assert!(!theirs.is_empty(), "test -s tmux.txt");
    assert_eq!(
        String::from_utf8_lossy(&theirs),
        String::from_utf8_lossy(&ours),
        "cmp tmux.txt rlxd.txt"
    );
    assert!(String::from_utf8_lossy(&ours).starts_with("\x1b[31mred\x1b[39m plain\n"));
}

/// rlx-app's coloured bar (#92), `rows` times: two spaces, then 48 spaces each on its
/// own truecolour background, then a reset and a newline. 50 wide, a bar reaches the
/// edge, and `capture-pane -e -p` drops its last coloured cell with the trailing spaces.
#[cfg(unix)]
fn bars(rows: u32) -> Vec<u8> {
    let mut text = String::new();
    for row in 0..rows {
        text.push_str("  ");
        for i in 0..48 {
            text.push_str(&format!("\x1b[48;2;{};{};{row}m ", i * 5, 255 - i * 5));
        }
        text.push_str("\x1b[0m\n");
    }
    text.into_bytes()
}

/// Whether any line of `text` ends in a space, as a bar's does when its last cell is kept.
#[cfg(unix)]
fn a_line_ends_in_a_space(text: &str) -> bool {
    text.lines().any(|line| line.ends_with(' '))
}

/// #92: `pty.screen` with `keep_trailing_spaces: true` is `capture-pane -e -p -N` byte for
/// byte, and without it (or false) `-e -p`, both with `-S -n` for `scrollback`. The
/// screen is rlx-app's bar, 50 wide, where `-e -p` drops each bar's last coloured cell.
/// A flag that isn't a boolean is `invalid_params`.
#[cfg(unix)]
#[test]
fn keep_trailing_spaces_prints_the_screen_as_capture_pane_n() {
    let required = std::env::var_os("RLXD_TMUX_REQUIRED").is_some_and(|v| v == "1");
    if Command::new("tmux").arg("-V").output().is_err() {
        assert!(!required, "RLXD_TMUX_REQUIRED=1, and tmux is not on PATH");
        eprintln!("tmux is not on PATH: the frame was not compared");
        return;
    }
    let home = TestHome::new();
    home.start();
    let file = home.root().join("bars.bin");
    std::fs::write(&file, bars(10)).unwrap();
    let script = format!("cat '{}'; printf end; sleep 30", file.display());
    let socket = format!("rlxd-keep-{}", std::process::id());
    let tmux = |args: &[&str]| {
        Command::new("tmux")
            .args(["-L", &socket, "-f", "/dev/null"])
            .args(args)
            .output()
            .unwrap()
    };
    assert!(
        tmux(&["new-session", "-d", "-x", "50", "-y", "6", &script])
            .status
            .success()
    );
    let id = spawn(
        &home,
        json!({"argv": ["sh", "-c", script], "cols": 50, "rows": 6}),
    );
    let mut failures = Vec::new();
    let mut frames = Vec::new();
    for (flags, params) in [
        (&[][..], json!({ "pty_id": id })),
        (
            &[][..],
            json!({"pty_id": id, "keep_trailing_spaces": false}),
        ),
        (
            &["-N"][..],
            json!({"pty_id": id, "keep_trailing_spaces": true}),
        ),
        (&["-S", "-20"][..], json!({"pty_id": id, "scrollback": 20})),
        (
            &["-N", "-S", "-20"][..],
            json!({"pty_id": id, "scrollback": 20, "keep_trailing_spaces": true}),
        ),
    ] {
        let deadline = Instant::now() + Duration::from_secs(10);
        let (theirs, ours) = loop {
            let mut args = vec!["capture-pane", "-e", "-p"];
            args.extend(flags);
            let theirs = String::from_utf8_lossy(&tmux(&args).stdout).into_owned();
            let run = call(&home, "pty.screen", &params);
            assert_eq!(run.code(), Some(0), "{run:?}");
            assert_valid("pty-screen-reply.json", &run.data());
            let ours = run.data()["text"].as_str().unwrap().to_owned();
            if (theirs == ours && theirs.contains("end")) || Instant::now() > deadline {
                break (theirs, ours);
            }
            std::thread::sleep(Duration::from_millis(100));
        };
        if theirs != ours {
            failures.push(format!(
                "{params}: tmux {flags:?}\n{theirs:?}\nrlxd\n{ours:?}"
            ));
        }
        frames.push(ours);
    }
    let _ = tmux(&["kill-server"]);
    assert!(failures.is_empty(), "{}", failures.join("\n\n"));
    // The flag is what changed the frame: the bars keep their last cell only with it.
    assert_eq!(frames[0], frames[1], "false is the default");
    assert!(!a_line_ends_in_a_space(&frames[0]), "{:?}", frames[0]);
    assert!(a_line_ends_in_a_space(&frames[2]), "{:?}", frames[2]);
    assert!(frames[4].len() > frames[2].len(), "with the history above");
    for wrong in [json!("yes"), json!(1), json!(null), json!([true])] {
        let run = call(
            &home,
            "pty.screen",
            &json!({"pty_id": id, "keep_trailing_spaces": wrong}),
        );
        assert_eq!(run.error_code(), "invalid_params", "{wrong}: {run:?}");
    }
}

/// Kills the private tmux server on the socket it names when dropped, so a failed test
/// leaves no server waiting.
#[cfg(unix)]
struct KillServer<'a>(&'a str);

#[cfg(unix)]
impl Drop for KillServer<'_> {
    fn drop(&mut self) {
        let _ = Command::new("tmux")
            .args(["-L", self.0, "kill-server"])
            .output();
    }
}

/// What the program in `include_modes_reports_what_tmuxs_formats_say` sets, for the
/// formats a tmux may not have: tmux 3.6 has no `bracket_paste_flag` nor
/// `pane_private_modes` (3.6's format.c; every other format the test reads is in 3.6, with
/// 3.8's callback). Where tmux lacks one, rlxd's value is checked against this, and the
/// failure says so. The program sets both and never clears them, so they hold after
/// `?1049l` too.
#[cfg(unix)]
const SET_WITHOUT_A_FORMAT: &[(&str, &str)] = &[
    ("bracket_paste_flag", "1"),
    ("pane_private_modes", "1004:1"),
];

/// The formats this tmux has, as `display-message -a` lists them for a fresh pane, where
/// each the test reads has a value. Formats named in `RLXD_TMUX_WITHOUT`
/// (comma-separated) are left out, so a newer tmux can run the path an older one takes.
#[cfg(unix)]
fn known_formats(listed: &[u8]) -> std::collections::BTreeSet<String> {
    let without = std::env::var("RLXD_TMUX_WITHOUT").unwrap_or_default();
    let without: Vec<&str> = without.split(',').filter(|w| !w.is_empty()).collect();
    String::from_utf8_lossy(listed)
        .lines()
        .filter_map(|line| line.split_once('=').map(|(name, _)| name.to_owned()))
        .filter(|name| !without.contains(&name.as_str()))
        .collect()
}

/// tmux's formats for what #95 reports: `#{name}` each, one per line.
#[cfg(unix)]
const TMUX_MODE_FORMATS: &[&str] = &[
    "scroll_region_upper",
    "scroll_region_lower",
    "wrap_flag",
    "insert_flag",
    "origin_flag",
    "keypad_cursor_flag",
    "keypad_flag",
    "mouse_standard_flag",
    "mouse_button_flag",
    // Any-event tracking (1003). tmux's mouse_any_flag is any tracking mode at all, which
    // the test compares on its own.
    "mouse_all_flag",
    "mouse_sgr_flag",
    "mouse_utf8_flag",
    "bracket_paste_flag",
    "pane_private_modes",
    "pane_key_mode",
    "alternate_on",
    "alternate_saved_x",
    "alternate_saved_y",
];

/// A reply's `modes` and `main_screen.cursor` as tmux's [`TMUX_MODE_FORMATS`] print
/// them, one per line, so the two compare as text. Focus events are 1004 among
/// `pane_private_modes`, whose other numbers #95 doesn't report: only 1004 is compared.
#[cfg(unix)]
fn as_tmux_formats(screen: &Value) -> Vec<String> {
    let modes = &screen["modes"];
    let flag = |value: &Value| u8::from(value.as_bool().expect("a bool")).to_string();
    let saved = |axis: &str| match &screen["main_screen"]["cursor"] {
        Value::Null => "4294967295".to_owned(),
        cursor => cursor[axis].to_string(),
    };
    vec![
        modes["scroll_region"][0].to_string(),
        modes["scroll_region"][1].to_string(),
        flag(&modes["wrap"]),
        flag(&modes["insert"]),
        flag(&modes["origin"]),
        flag(&modes["cursor_keys_app"]),
        flag(&modes["keypad_app"]),
        flag(&modes["mouse"]["standard"]),
        flag(&modes["mouse"]["button"]),
        flag(&modes["mouse"]["any"]),
        flag(&modes["mouse"]["sgr"]),
        flag(&modes["mouse"]["utf8"]),
        flag(&modes["bracketed_paste"]),
        format!("1004:{}", flag(&modes["focus_events"])),
        ["VT10x", "Ext 1", "Ext 2"][modes["extended_keys"].as_u64().unwrap() as usize].to_owned(),
        flag(&screen["alternate"]),
        saved("x"),
        saved("y"),
    ]
}

/// #95: `pty.screen` with `include_modes: true` reports the modes the program set as
/// tmux's own formats say them, field by field, and the main screen under the alternate
/// one as `capture-pane -e -p -a` prints it (`-N` too with `keep_trailing_spaces`), with
/// the cursor tmux saved. Without the flag, or false, the reply has neither key; off the
/// alternate screen, `main_screen` is null. A flag that isn't a boolean is
/// `invalid_params`.
#[cfg(unix)]
#[test]
fn include_modes_reports_what_tmuxs_formats_say() {
    let required = std::env::var_os("RLXD_TMUX_REQUIRED").is_some_and(|v| v == "1");
    if Command::new("tmux").arg("-V").output().is_err() {
        assert!(!required, "RLXD_TMUX_REQUIRED=1, and tmux is not on PATH");
        eprintln!("tmux is not on PATH: the modes were not compared");
        return;
    }
    let home = TestHome::new();
    home.start();
    let file = home.root().join("modes.bin");
    // A main screen with a coloured line and trailing spaces, the cursor moved, then the
    // alternate screen with a full-screen program's modes.
    std::fs::write(
        &file,
        "main one\r\n\x1b[31mred main\x1b[0m   \r\n\x1b[44m  \x1b[0m\x1b[5;7Hcursor\
         \x1b[?1049h\x1b[H\x1b[4;18r\x1b[?6h\x1b[4h\x1b[?1h\x1b=\x1b[?1002h\x1b[?1006h\
         \x1b[?2004h\x1b[?1004h\x1b[>4;1mdialog",
    )
    .unwrap();
    let script = format!(
        "cat '{}'; read x; printf '\\033[?1049l'; sleep 30",
        file.display()
    );
    let socket = format!("rlxd-modes-{}", std::process::id());
    let _server = KillServer(&socket);
    let tmux = |args: &[&str]| {
        Command::new("tmux")
            .args(["-L", &socket, "-f", "/dev/null"])
            .args(args)
            .output()
            .unwrap()
    };
    // The server first, set as rlxd's model has it, then the program.
    assert!(
        tmux(&["new-session", "-d", "-s", "hold", "sleep 60"])
            .status
            .success()
    );
    assert!(
        tmux(&["set-option", "-s", "extended-keys", "on"])
            .status
            .success()
    );
    let known = known_formats(&tmux(&["display-message", "-p", "-a", "-t", "hold"]).stdout);
    let version = String::from_utf8_lossy(&Command::new("tmux").arg("-V").output().unwrap().stdout)
        .trim()
        .to_owned();
    // The value the program set, for each format this tmux lacks.
    let standing_in = |name: &str| {
        (!known.contains(name)).then(|| {
            SET_WITHOUT_A_FORMAT
                .iter()
                .find(|(lacking, _)| *lacking == name)
                .map_or("(no value set for it)", |(_, set)| *set)
        })
    };
    assert!(
        tmux(&[
            "new-session",
            "-d",
            "-s",
            "p",
            "-x",
            "80",
            "-y",
            "24",
            &script
        ])
        .status
        .success()
    );
    let id = spawn(
        &home,
        json!({"argv": ["sh", "-c", script], "cols": 80, "rows": 24}),
    );
    let formats = TMUX_MODE_FORMATS
        .iter()
        .map(|name| format!("#{{{name}}}"))
        .collect::<Vec<_>>()
        .join("\n");
    let theirs = || {
        let out = tmux(&["display-message", "-p", "-t", "p", &formats]);
        String::from_utf8_lossy(&out.stdout)
            .lines()
            .enumerate()
            .map(|(n, line)| {
                let name = TMUX_MODE_FORMATS[n];
                if let Some(set) = standing_in(name) {
                    set.to_owned()
                } else if name == "pane_private_modes" {
                    // Whether 1004 is among them.
                    format!("1004:{}", u8::from(line.split(',').any(|m| m == "1004")))
                } else {
                    line.to_owned()
                }
            })
            .collect::<Vec<_>>()
    };
    let capture = |flags: &[&str]| {
        let mut args = vec!["capture-pane", "-e", "-p", "-q", "-t", "p"];
        args.extend(flags);
        String::from_utf8_lossy(&tmux(&args).stdout).into_owned()
    };
    let ours = |params: Value| {
        let run = call(&home, "pty.screen", &params);
        assert_eq!(run.code(), Some(0), "{run:?}");
        assert_valid("pty-screen-reply.json", &run.data());
        run.data()
    };
    let mut failures = Vec::new();
    for (phase, alternate) in [
        ("on the alternate screen", true),
        ("back on the main screen", false),
    ] {
        let deadline = Instant::now() + Duration::from_secs(10);
        let (mut theirs_now, mut ours_now);
        loop {
            theirs_now = theirs();
            ours_now = ours(json!({"pty_id": id, "include_modes": true}));
            let settled = ours_now["alternate"] == alternate
                && theirs_now
                    .get(15)
                    .is_some_and(|on| on == if alternate { "1" } else { "0" });
            if (settled && as_tmux_formats(&ours_now) == theirs_now) || Instant::now() > deadline {
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        let mut ours_formats = as_tmux_formats(&ours_now);
        if !alternate {
            // Off the alternate screen tmux still prints the cursor the last ?1049h saved;
            // rlxd reports none, as main_screen is null.
            assert_eq!(ours_now["main_screen"], Value::Null, "{phase}");
            ours_formats.truncate(16);
            theirs_now.truncate(16);
        }
        let tracking = ["standard", "button", "any"]
            .iter()
            .any(|mode| ours_now["modes"]["mouse"][*mode] == true);
        let any_flag = tmux(&["display-message", "-p", "-t", "p", "#{mouse_any_flag}"]);
        assert_eq!(
            String::from_utf8_lossy(&any_flag.stdout).trim(),
            if tracking { "1" } else { "0" },
            "{phase}: #{{mouse_any_flag}} is any of the three tracking modes"
        );
        for (n, name) in TMUX_MODE_FORMATS
            .iter()
            .enumerate()
            .take(ours_formats.len())
        {
            if ours_formats[n] == theirs_now[n] {
                continue;
            }
            if standing_in(name).is_some() {
                failures.push(format!(
                    "{phase}: {version} has no #{{{name}}}, so rlxd is checked against the \
                     value the program set: {:?}, and rlxd says {:?}",
                    theirs_now[n], ours_formats[n]
                ));
            } else {
                failures.push(format!(
                    "{phase}: #{{{name}}} is {:?} in tmux, {:?} in rlxd",
                    theirs_now[n], ours_formats[n]
                ));
            }
        }
        if alternate {
            for (keep, flags) in [(false, &["-a"][..]), (true, &["-a", "-N"][..])] {
                let screen = ours(json!({"pty_id": id, "include_modes": true,
                                         "keep_trailing_spaces": keep}));
                let theirs_main = capture(flags);
                if screen["main_screen"]["text"] != theirs_main.as_str() {
                    failures.push(format!(
                        "{phase}: capture-pane {flags:?}\n{theirs_main:?}\nrlxd\n{:?}",
                        screen["main_screen"]["text"]
                    ));
                }
            }
            assert_ne!(
                capture(&["-a"]),
                capture(&["-a", "-N"]),
                "the main screen has trailing spaces for -N to keep"
            );
        }
        // Without the flag, or false: neither key, and the screen is the same.
        for params in [
            json!({ "pty_id": id }),
            json!({"pty_id": id, "include_modes": false}),
        ] {
            let plain = ours(params);
            let keys: Vec<&String> = plain.as_object().unwrap().keys().collect();
            assert!(
                !keys.iter().any(|k| *k == "modes" || *k == "main_screen"),
                "{phase}: {keys:?}"
            );
            assert_eq!(plain["text"], ours_now["text"], "{phase}");
        }
        if alternate {
            assert!(tmux(&["send-keys", "-t", "p", "Enter"]).status.success());
            assert_eq!(
                call(&home, "pty.write", &json!({"pty_id": id, "text": "\r"})).code(),
                Some(0)
            );
        }
    }
    assert!(failures.is_empty(), "{}", failures.join("\n"));
    for wrong in [json!("yes"), json!(1), json!(null), json!([true])] {
        let run = call(
            &home,
            "pty.screen",
            &json!({"pty_id": id, "include_modes": wrong}),
        );
        assert_eq!(run.error_code(), "invalid_params", "{wrong}: {run:?}");
    }
}

/// #95: a frame's limit counts the main screen too. A screen and a main screen that each
/// fit a client's 16 MiB line, but not together, are refused as `screen_too_long` with
/// `include_modes`, by `pty.screen` and by `pty.subscribe`; without it the screen comes.
#[cfg(unix)]
#[test]
fn include_modes_counts_the_main_screen_against_the_frame_limit() {
    let home = TestHome::new();
    home.start();
    // Bold on and off each cell: 10 bytes of the reply's JSON a cell, so 1000 by 1000 is
    // about 10 MB and the alternate screen's 750 rows about 7.5 MB.
    let row = format!("{}\x1b[0m", "\x1b[1mx\x1b[22mx".repeat(500));
    let rows = |n: usize| vec![row.as_str(); n].join("\r\n");
    let bytes = format!("{}\x1b[?1049h\x1b[H{}\r\ndone", rows(1000), rows(750));
    let file = home.root().join("big.bin");
    std::fs::write(&file, bytes).unwrap();
    let script = format!("cat '{}'; sleep 120", file.display());
    let id = spawn(
        &home,
        json!({"argv": ["sh", "-c", script], "cols": 1000, "rows": 1000}),
    );
    let deadline = Instant::now() + Duration::from_secs(180);
    loop {
        let shown = screen(&home, &id);
        if shown["alternate"] == true && shown["text"].as_str().unwrap().contains("done") {
            break;
        }
        assert!(Instant::now() < deadline, "the screens never filled");
        std::thread::sleep(Duration::from_millis(500));
    }
    // Each fits alone: the screen, and (on its own, as it was) the main screen.
    let alone = screen(&home, &id);
    let long = alone.to_string().len();
    assert!(
        long > 6_000_000 && long < 16_000_000,
        "the screen alone: {long} bytes"
    );
    let both = call(
        &home,
        "pty.screen",
        &json!({"pty_id": id, "include_modes": true}),
    );
    assert_eq!(both.error_code(), "screen_too_long", "{both:?}");
    let params = PtySubscribeParams::new(&id, true)
        .unwrap()
        .with_include_modes(true);
    let mut stream = connect(&home, Role::Tui).subscribe_pty(&params).unwrap();
    let end = stream_until(&mut stream, |_| false);
    let last = end.last().unwrap();
    assert_eq!(last["error"]["code"], "screen_too_long", "{last}");
}

/// `pty.write`'s keys and pastes reach the program as tmux would send them, through the
/// PTY, in order: a raw-mode program that asked for application cursor keys and
/// bracketed paste prints what it reads, in hex.
#[cfg(unix)]
#[test]
fn check_3_keys_and_a_paste_reach_the_program_as_tmux_sends_them() {
    if Command::new("python3").arg("-V").output().is_err() {
        eprintln!("python3 is not on PATH: the keys were not sent");
        return;
    }
    let home = TestHome::new();
    home.start();
    let script = "import os,tty\ntty.setraw(0)\nos.write(1,b'\\x1b[?1h\\x1b[?2004hREADY\\r\\n')\n\
                  while True:\n    b=os.read(0,4096)\n    if not b: break\n    \
                  os.write(1,b.hex().encode())\n";
    let id = spawn(
        &home,
        json!({"argv": ["python3", "-c", script], "cols": 200, "rows": 40}),
    );
    eventually("the program is ready", || {
        screen(&home, &id)["text"]
            .as_str()
            .unwrap()
            .contains("READY")
    });
    let keys = ["Up", "M-x", "C-c", "Enter", "F5", "BTab", "S-Enter"];
    for params in [
        json!({"pty_id": id, "keys": keys}),
        json!({"pty_id": id, "paste": "one\ntwo"}),
        json!({"pty_id": id, "text": "é"}),
    ] {
        let run = call(&home, "pty.write", &params);
        assert_eq!(run.code(), Some(0), "{run:?}");
    }
    let modes = rlxd::vt::InputModes {
        cursor_keys: true,
        bracketed_paste: true,
        ..Default::default()
    };
    let names: Vec<String> = keys.iter().map(|k| (*k).to_owned()).collect();
    let mut expected = rlxd::pty::keys::send_keys(&names, modes);
    expected.extend(rlxd::pty::paste("one\ntwo", true));
    expected.extend("é".as_bytes());
    let expected: String = expected.iter().map(|b| format!("{b:02x}")).collect();
    eventually("every byte arrives, in order", || {
        let text = screen(&home, &id)["text"].as_str().unwrap().to_owned();
        let after: String = text
            .split_once("READY")
            .map(|(_, rest)| rest.split_whitespace().collect())
            .unwrap_or_default();
        after == expected
    });
}

/// The events of a `pty.subscribe` stream, until `stop` says so or it ends.
#[cfg(unix)]
fn stream_until(
    subscription: &mut rlxd_client::Subscription,
    mut stop: impl FnMut(&Value) -> bool,
) -> Vec<Value> {
    let mut events = Vec::new();
    loop {
        match subscription.next_frame().unwrap() {
            Next::Event(line) => {
                let event: Value = serde_json::from_str(&line.line).unwrap();
                let done = stop(&event);
                events.push(event);
                if done {
                    return events;
                }
            }
            Next::End(reply) => {
                events.push(serde_json::from_str(&reply.line).unwrap());
                return events;
            }
        }
    }
}

#[cfg(unix)]
fn output_text(events: &[Value]) -> String {
    events
        .iter()
        .filter(|e| e["type"] == "pty.output")
        .map(|e| {
            let bytes = rlxd::pty::unbase64(e["data"]["bytes_b64"].as_str().unwrap()).unwrap();
            String::from_utf8_lossy(&bytes).into_owned()
        })
        .collect()
}

#[cfg(unix)]
#[test]
fn pty_subscribe_streams_its_screen_then_its_output_and_end() {
    let home = TestHome::new();
    home.start();
    let id = spawn(
        &home,
        json!({"argv": ["sh", "-c", "echo one; read x; echo two; sleep 1; exit 4"],
               "cols": 80, "rows": 24}),
    );
    // Another PTY's output goes on meanwhile, and stays out of this stream.
    let other = spawn(
        &home,
        json!({"argv": ["sh", "-c", "while :; do echo noise; sleep 0.05; done"],
               "cols": 80, "rows": 24}),
    );
    eventually("the first line", || {
        screen(&home, &id)["text"].as_str().unwrap().contains("one")
    });
    let params = PtySubscribeParams::new(&id, true).unwrap();
    let mut stream = connect(&home, Role::Tui).subscribe_pty(&params).unwrap();
    let first = stream_until(&mut stream, |_| true);
    assert_eq!(first[0]["type"], "pty.snapshot", "{first:?}");
    assert_valid("pty-screen-reply.json", &first[0]["data"]);
    assert!(first[0]["data"]["text"].as_str().unwrap().contains("one"));
    assert_eq!(first[0]["seq"], first[0]["data"]["seq"]);
    assert_eq!(
        call(&home, "pty.write", &json!({"pty_id": id, "text": "\r"})).code(),
        Some(0)
    );
    let events = stream_until(&mut stream, |e| e["type"] == "pty.exited");
    let exited = events.last().unwrap();
    assert_eq!(exited["data"], json!({"pty_id": id, "status": 4}));
    for event in &events {
        assert_eq!(
            event["data"]["pty_id"],
            id.as_str(),
            "only this PTY's: {event}"
        );
        assert_valid("event.json", event);
    }
    assert!(output_text(&events).contains("two"), "{events:?}");
    let seqs: Vec<u64> = std::iter::once(&first[0])
        .chain(&events)
        .map(|e| e["seq"].as_u64().unwrap())
        .collect();
    assert!(seqs.windows(2).all(|w| w[0] < w[1]), "seqs rise: {seqs:?}");
    // Killed, the PTY ends the stream with its reply.
    assert_eq!(
        call(&home, "pty.kill", &json!({ "pty_id": id })).code(),
        Some(0)
    );
    let end = stream_until(&mut stream, |_| false);
    let reply = end.last().unwrap();
    assert_eq!(reply["ok"], true, "{end:?}");
    assert!(reply["data"]["seq"].as_u64().unwrap() >= *seqs.last().unwrap());
    assert_eq!(
        call(&home, "pty.kill", &json!({ "pty_id": other })).code(),
        Some(0)
    );
}

/// #51 (hub #4436): a `remote` client writes no PTY, an ordinary one nor a connector
/// sign-in's: a phone that ever messages an agent will do it through a dedicated gated
/// verb. `cli` and `tui` still write to both; `app` still only reads (1.4).
#[test]
fn a_remote_client_writes_no_pty_and_cli_and_tui_still_do() {
    let home = common::runs::home_with("mcp-login-waits", &[]);
    let ordinary = spawn(&home, json!({"argv": ready_argv(), "cols": 80, "rows": 24}));
    let login = call(&home, "connectors.login", &json!({"id": "claude.ai Slack"}));
    assert_eq!(login.code(), Some(0), "{login:?}");
    let mut sign_in = String::new();
    eventually("the sign-in's pty is up", || {
        let found = list(&home)["ptys"]
            .as_array()
            .unwrap()
            .iter()
            .find(|pty| pty["label"] == "connectors.login claude.ai Slack")
            .map(|pty| pty["pty_id"].as_str().unwrap().to_owned());
        found.map(|id| sign_in = id).is_some()
    });
    let mut remote = connect(&home, Role::Remote);
    let mut tui = connect(&home, Role::Tui);
    for (which, id) in [("ordinary", &ordinary), ("sign-in", &sign_in)] {
        let write = |text: &str| json!({"pty_id": id, "text": text});
        let refused = request(&mut remote, "pty.write", write("r"));
        let error = refused
            .error()
            .unwrap_or_else(|| panic!("remote wrote the {which} pty: {}", refused.line));
        assert_eq!(error.code, "role_not_allowed", "{which}: {}", refused.line);
        let line: Value = serde_json::from_str(&refused.line).unwrap();
        assert_eq!(
            line["error"]["detail"],
            json!({"role": "remote", "method": "pty.write"}),
            "{which}"
        );
        let by_tui = request(&mut tui, "pty.write", write("t"));
        assert!(by_tui.is_ok(), "tui, {which}: {}", by_tui.line);
        let by_cli = call(&home, "pty.write", &write("c"));
        assert_eq!(by_cli.code(), Some(0), "cli, {which}: {by_cli:?}");
        let by_app = home.rlxd(&["call", "--as-app", "pty.write", &write("a").to_string()]);
        assert_eq!(
            by_app.error_code(),
            "role_not_allowed",
            "app, {which}: {by_app:?}"
        );
    }
    // What tui and cli wrote reached the program, and remote's never did: the terminal
    // echoes what it is sent.
    if cfg!(unix) {
        eventually("tui's and cli's writes are echoed", || {
            screen(&home, &ordinary)["text"]
                .as_str()
                .unwrap()
                .contains("tc")
        });
        let text = screen(&home, &ordinary)["text"]
            .as_str()
            .unwrap()
            .to_owned();
        // remote's `r` was sent before tui's `t`, so it would be echoed just before it.
        assert!(!text.contains("rtc"), "{text}");
    }
}

#[test]
fn a_read_only_watcher_may_not_write_and_only_cli_and_tui_may_watch_to_write() {
    let home = TestHome::new();
    home.start_dev();
    let id = spawn(&home, json!({"argv": ready_argv(), "cols": 80, "rows": 24}));
    let params = PtySubscribeParams::new(&id, true).unwrap();
    let mut stream = connect(&home, Role::Tui).subscribe_pty(&params).unwrap();
    assert!(matches!(stream.next_frame().unwrap(), Next::Event(_)));
    let mut text = serde_json::Map::new();
    text.insert("pty_id".to_owned(), json!(id));
    text.insert("text".to_owned(), json!("x"));
    stream.send("pty.write", text).unwrap();
    let refused = loop {
        if let Incoming::Reply(reply) = stream.next_incoming().unwrap() {
            break reply;
        }
    };
    assert_eq!(
        refused.error().unwrap().code,
        "read_only",
        "{}",
        refused.line
    );
    // Another connection, not watching, may.
    assert_eq!(
        call(&home, "pty.write", &json!({"pty_id": id, "text": "x"})).code(),
        Some(0)
    );

    let writable = PtySubscribeParams::new(&id, false).unwrap();
    let mut refused = connect(&home, Role::Remote)
        .subscribe_pty(&writable)
        .unwrap();
    match refused.next_frame().unwrap() {
        Next::End(reply) => {
            assert_eq!(
                reply.error().unwrap().code,
                "role_not_allowed",
                "{}",
                reply.line
            );
        }
        Next::Event(event) => panic!("remote watched to write: {}", event.line),
    }
    let pair = call(&home, "gate.pair", &json!({"device": "Sam MacBook"}));
    let credential = pair.data()["gate_credential"].as_str().unwrap().to_owned();
    let app = || {
        let home = Home::at(home.root());
        let token = std::fs::read_to_string(home.token()).unwrap();
        let mut connection = Connection::open(&home).unwrap();
        let hello = HelloParams::new(token.trim(), "pty-test", "0", Role::App)
            .unwrap()
            .with_gate_credential(credential.clone())
            .unwrap();
        assert!(connection.hello(&hello).unwrap().is_ok());
        connection
    };
    // #2574's nit: the app may watch read-only, and gets the screen first.
    let mut watching = app().subscribe_pty(&params).unwrap();
    match watching.next_frame().unwrap() {
        Next::Event(event) => {
            let event: Value = serde_json::from_str(&event.line).unwrap();
            assert_eq!(event["type"], "pty.snapshot");
        }
        Next::End(reply) => panic!("the app may watch read-only: {}", reply.line),
    }
    // remote may not, read-only either (hub #4574).
    let mut refused = connect(&home, Role::Remote).subscribe_pty(&params).unwrap();
    match refused.next_frame().unwrap() {
        Next::End(reply) => assert_eq!(reply.error().unwrap().code, "role_not_allowed"),
        Next::Event(event) => panic!("remote watched read-only: {}", event.line),
    }
    let writable = PtySubscribeParams::new(&id, false).unwrap();
    let mut refused = app().subscribe_pty(&writable).unwrap();
    match refused.next_frame().unwrap() {
        Next::End(reply) => assert_eq!(reply.error().unwrap().code, "role_not_allowed"),
        Next::Event(event) => panic!("the app watched to write: {}", event.line),
    }
}

/// rlxd's resident memory, in KiB.
#[cfg(unix)]
fn rss_kib(pid: u64) -> u64 {
    let out = Command::new("ps")
        .args(["-o", "rss=", "-p", &pid.to_string()])
        .output()
        .unwrap();
    String::from_utf8_lossy(&out.stdout)
        .trim()
        .parse()
        .unwrap_or(0)
}

#[cfg(unix)]
#[test]
fn check_5_a_stalled_subscriber_holds_up_neither_the_pty_nor_memory() {
    let home = TestHome::new();
    home.start();
    let rlxd_pid = home.status()["pid"].as_u64().unwrap();
    let since = home.status()["seq"].as_u64().unwrap();
    let (first, last) = home.emit(50);
    assert_eq!(last - first + 1, 50);
    // It ends after its flood, so the stalled subscriber must learn of the end too.
    let script = "read x; yes 'the quick brown fox jumps over the lazy dog 0123456789 abcdefghij' \
                  | head -c 50000000; echo DONE; sleep 1; exit 7";
    let id = spawn(
        &home,
        json!({"argv": ["sh", "-c", script], "cols": 80, "rows": 24}),
    );
    // A subscriber that never reads, while 50 MB go by.
    let params = PtySubscribeParams::new(&id, true).unwrap();
    let mut stalled = connect(&home, Role::Tui).subscribe_pty(&params).unwrap();
    let before = rss_kib(rlxd_pid);
    assert_eq!(
        call(&home, "pty.write", &json!({"pty_id": id, "text": "\r"})).code(),
        Some(0)
    );
    let deadline = Instant::now() + Duration::from_secs(240);
    let mut slowest = Duration::ZERO;
    loop {
        let asked = Instant::now();
        let text = screen(&home, &id)["text"].as_str().unwrap().to_owned();
        slowest = slowest.max(asked.elapsed());
        if text.contains("DONE") {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "the PTY never got through its output"
        );
        std::thread::sleep(Duration::from_millis(200));
    }
    let after = rss_kib(rlxd_pid);
    assert!(
        slowest < Duration::from_secs(2),
        "pty.screen took {slowest:?}"
    );
    assert!(
        after < before + 400 * 1024,
        "rlxd grew from {before} KiB to {after} KiB for a stalled subscriber"
    );
    // The daemon topic lost nothing to the flood: its replay is whole, with no gap.
    let replay = home.rlxd(&[
        "events",
        "--topics",
        "daemon",
        "--since",
        &since.to_string(),
    ]);
    let debug: Vec<Value> = replay
        .lines()
        .into_iter()
        .filter(|e| e["type"] == "daemon.debug" || e["type"] == "daemon.gap")
        .collect();
    assert_eq!(debug.len(), 50, "{:?}", debug.first());
    assert!(debug.iter().all(|e| e["type"] == "daemon.debug"));
    // The stalled subscriber, reading again, is put back on the screen with a snapshot,
    // never a gap.
    let resumed = stream_until(&mut stalled, |e| {
        e["type"] == "pty.snapshot" && e["data"]["text"].as_str().unwrap().contains("DONE")
            || e["type"] == "daemon.gap"
    });
    assert!(resumed.iter().all(|e| e["type"] != "daemon.gap"));
    let snapshots = resumed
        .iter()
        .filter(|e| e["type"] == "pty.snapshot")
        .count();
    assert!(
        snapshots >= 2,
        "the first, and one after the output it missed"
    );
    // #2641 minor 5: and it is told the process ended, by its pty.exited or a snapshot
    // that says so, whichever the resync left it.
    let told = |e: &Value| {
        (e["type"] == "pty.exited" || e["type"] == "pty.snapshot" && e["data"]["exited"] == true)
            && e["data"]["status"] == 7
    };
    if !resumed.iter().any(told) {
        let end = stream_until(&mut stalled, |e| told(e) || e["type"] == "daemon.gap");
        assert!(
            end.last().is_some_and(told),
            "never told of the end: {:?}",
            end.last()
        );
    }
}

/// A process stopped (SIGSTOP) and continued has not ended: macOS reports a stop to
/// `waitid(WEXITED)` too, which made rlxd take it for an exit with status 17 (found by
/// the attach test below). Its real end comes after.
#[cfg(unix)]
#[test]
fn a_stopped_process_has_not_ended() {
    let home = TestHome::new();
    home.start();
    let id = spawn(
        &home,
        json!({"argv": ["sh", "-c", "echo ready; read x; exit 4"], "cols": 80, "rows": 24}),
    );
    eventually("it starts", || {
        screen(&home, &id)["text"]
            .as_str()
            .unwrap()
            .contains("ready")
    });
    let pid = list(&home)["ptys"][0]["pid"].as_u64().unwrap().to_string();
    assert!(
        Command::new("kill")
            .args(["-STOP", &pid])
            .status()
            .unwrap()
            .success()
    );
    std::thread::sleep(Duration::from_millis(500));
    assert_eq!(screen(&home, &id)["exited"], false, "a stop is no end");
    assert!(
        Command::new("kill")
            .args(["-CONT", &pid])
            .status()
            .unwrap()
            .success()
    );
    std::thread::sleep(Duration::from_millis(300));
    assert_eq!(screen(&home, &id)["exited"], false, "nor is a continue");
    assert_eq!(
        call(&home, "pty.write", &json!({"pty_id": id, "text": "\r"})).code(),
        Some(0)
    );
    eventually("it ends", || screen(&home, &id)["exited"] == true);
    assert_eq!(screen(&home, &id)["status"], 4);
}

/// #2685 (c): a stream that lags behind its PTY's flood and exit, while another PTY's
/// flood pushes the output partition's floor past that exit, still gets the PTY's own
/// `pty.exited`: it comes before the gap, and the resync keeps it.
#[cfg(unix)]
#[test]
fn a_resync_keeps_the_ptys_own_end_read_before_the_gap() {
    let home = TestHome::new();
    home.start();
    let a = spawn(
        &home,
        json!({"argv": ["sh", "-c", "read x; yes 0123456789abcdef | head -c 2000000; exit 5"],
               "cols": 80, "rows": 24}),
    );
    let params = PtySubscribeParams::new(&a, true).unwrap();
    let mut stalled = connect(&home, Role::Tui).subscribe_pty(&params).unwrap();
    assert_eq!(
        call(&home, "pty.write", &json!({"pty_id": a, "text": "\r"})).code(),
        Some(0)
    );
    let deadline = Instant::now() + Duration::from_secs(120);
    while screen(&home, &a)["exited"] != true {
        assert!(Instant::now() < deadline, "the first pty never ended");
        std::thread::sleep(Duration::from_millis(200));
    }
    let b = spawn(
        &home,
        json!({"argv": ["sh", "-c", "yes 'the quick brown fox jumps over the lazy dog 0123456789' | head -c 40000000; echo DONE; sleep 60"],
               "cols": 80, "rows": 24}),
    );
    let deadline = Instant::now() + Duration::from_secs(240);
    while !screen(&home, &b)["text"].as_str().unwrap().contains("DONE") {
        assert!(
            Instant::now() < deadline,
            "the second pty never got through its output"
        );
        std::thread::sleep(Duration::from_millis(200));
    }
    // To its own end, or to a snapshot that says it ended: without the PTY's
    // pty.exited, the resync's snapshot is what tells of the end.
    let read = stream_until(&mut stalled, |e| {
        e["type"] == "pty.exited"
            || e["type"] == "daemon.gap"
            || e["type"] == "pty.snapshot" && e["data"]["exited"] == true
    });
    let ended: Vec<&Value> = read.iter().filter(|e| e["type"] == "pty.exited").collect();
    assert_eq!(
        ended.len(),
        1,
        "the pty's own end, before the resync: {:?}",
        read.last()
    );
    assert_eq!(ended[0]["data"]["status"], 5);
}

/// #92: a stream that asked to keep trailing spaces gets them in every `pty.snapshot`, its
/// first and the one a slow reader gets after the output it missed, as `pty.screen` with
/// the flag prints the screen; another stream of the same PTY, which didn't ask, gets the
/// trimmed screen at the same moments. Both stall while 40 MB go by, so each is resynced.
#[cfg(unix)]
#[test]
fn a_stream_keeps_trailing_spaces_in_every_snapshot_and_alone() {
    let home = TestHome::new();
    home.start();
    let file = home.root().join("bars.bin");
    std::fs::write(&file, bars(2)).unwrap();
    let script = format!(
        "cat '{file}'; echo READY; read x; \
         yes 'the quick brown fox jumps over the lazy dog 0123456789' | head -c 40000000; \
         printf '\\033[2J\\033[H'; cat '{file}'; echo DONE; sleep 60",
        file = file.display()
    );
    let id = spawn(
        &home,
        json!({"argv": ["sh", "-c", script], "cols": 50, "rows": 6}),
    );
    let shown = |keep: bool| {
        let run = call(
            &home,
            "pty.screen",
            &json!({"pty_id": id, "keep_trailing_spaces": keep}),
        );
        assert_eq!(run.code(), Some(0), "{run:?}");
        run.data()["text"].as_str().unwrap().to_owned()
    };
    eventually("the bars are up", || shown(false).contains("READY"));
    let keep = PtySubscribeParams::new(&id, true)
        .unwrap()
        .with_keep_trailing_spaces(true);
    let mut kept = connect(&home, Role::Tui).subscribe_pty(&keep).unwrap();
    let plain = PtySubscribeParams::new(&id, true).unwrap();
    let mut trimmed = connect(&home, Role::Tui).subscribe_pty(&plain).unwrap();
    let snapshot = |events: &[Value]| {
        let last = events.last().unwrap();
        assert_eq!(last["type"], "pty.snapshot", "{last}");
        assert_valid("pty-screen-reply.json", &last["data"]);
        last["data"]["text"].as_str().unwrap().to_owned()
    };
    let first_kept = snapshot(&stream_until(&mut kept, |e| e["type"] == "pty.snapshot"));
    let first_trimmed = snapshot(&stream_until(&mut trimmed, |e| e["type"] == "pty.snapshot"));
    assert_eq!(first_kept, shown(true));
    assert_eq!(first_trimmed, shown(false));
    assert!(a_line_ends_in_a_space(&first_kept), "{first_kept:?}");
    assert!(
        !a_line_ends_in_a_space(&first_trimmed),
        "the stream that didn't ask: {first_trimmed:?}"
    );
    // Neither reads while the flood goes by.
    assert_eq!(
        call(&home, "pty.write", &json!({"pty_id": id, "text": "\r"})).code(),
        Some(0)
    );
    let deadline = Instant::now() + Duration::from_secs(240);
    while !shown(false).contains("DONE") {
        assert!(
            Instant::now() < deadline,
            "the PTY never got through its output"
        );
        std::thread::sleep(Duration::from_millis(200));
    }
    for (subscription, keep) in [(&mut kept, true), (&mut trimmed, false)] {
        let resumed = stream_until(subscription, |e| {
            e["type"] == "pty.snapshot" && e["data"]["text"].as_str().unwrap().contains("DONE")
                || e["type"] == "daemon.gap"
                || e["type"] == "pty.exited"
        });
        // The first snapshot came before DONE: one that shows it is a resync's.
        let text = snapshot(&resumed);
        assert_eq!(text, shown(keep), "keep_trailing_spaces {keep}");
        assert_eq!(a_line_ends_in_a_space(&text), keep, "{text:?}");
    }
}

/// #95: a stream that asked for the modes gets them in every `pty.snapshot`, its first
/// and the one a slow reader gets after the output it missed, so a mode the program set
/// between the two shows in the resync's; another stream of the same PTY, which didn't
/// ask, gets neither `modes` nor `main_screen` in any. Both stall while 40 MB go by.
#[cfg(unix)]
#[test]
fn a_stream_gets_the_modes_in_every_snapshot_and_alone() {
    let home = TestHome::new();
    home.start();
    let script = "printf 'main screen\\033[?1049h\\033[?1000h'; echo READY; read x; \
                  yes 'the quick brown fox jumps over the lazy dog 0123456789' | head -c 40000000; \
                  printf '\\033[?1006h\\033[2;5r'; echo DONE; sleep 60";
    let id = spawn(
        &home,
        json!({"argv": ["sh", "-c", script], "cols": 80, "rows": 24}),
    );
    eventually("the program is ready", || {
        screen(&home, &id)["text"]
            .as_str()
            .unwrap()
            .contains("READY")
    });
    let asked = PtySubscribeParams::new(&id, true)
        .unwrap()
        .with_include_modes(true);
    let mut with = connect(&home, Role::Tui).subscribe_pty(&asked).unwrap();
    let plain = PtySubscribeParams::new(&id, true).unwrap();
    let mut without = connect(&home, Role::Tui).subscribe_pty(&plain).unwrap();
    let snapshot = |events: &[Value]| {
        let last = events.last().unwrap().clone();
        assert_eq!(last["type"], "pty.snapshot", "{last}");
        assert_valid("pty-screen-reply.json", &last["data"]);
        last["data"].clone()
    };
    let has_modes = |data: &Value| {
        let object = data.as_object().unwrap();
        let (modes, main) = (
            object.contains_key("modes"),
            object.contains_key("main_screen"),
        );
        assert_eq!(modes, main, "both or neither: {data}");
        modes
    };
    let first = snapshot(&stream_until(&mut with, |e| e["type"] == "pty.snapshot"));
    let first_plain = snapshot(&stream_until(&mut without, |e| e["type"] == "pty.snapshot"));
    assert!(has_modes(&first), "{first}");
    assert_eq!(first["modes"]["mouse"]["standard"], true);
    assert_eq!(first["modes"]["mouse"]["sgr"], false);
    assert_eq!(first["modes"]["scroll_region"], json!([0, 23]));
    assert!(
        first["main_screen"]["text"]
            .as_str()
            .unwrap()
            .starts_with("main screen\n")
    );
    assert!(
        !has_modes(&first_plain),
        "the stream that didn't ask: {first_plain}"
    );
    assert_eq!(first_plain["text"], first["text"]);
    // Neither reads while the flood goes by.
    assert_eq!(
        call(&home, "pty.write", &json!({"pty_id": id, "text": "\r"})).code(),
        Some(0)
    );
    let deadline = Instant::now() + Duration::from_secs(240);
    while !screen(&home, &id)["text"]
        .as_str()
        .unwrap()
        .contains("DONE")
    {
        assert!(
            Instant::now() < deadline,
            "the PTY never got through its output"
        );
        std::thread::sleep(Duration::from_millis(200));
    }
    for (subscription, asked) in [(&mut with, true), (&mut without, false)] {
        // The first snapshot came before DONE: one that shows it is a resync's.
        let resumed = stream_until(subscription, |e| {
            e["type"] == "pty.snapshot" && e["data"]["text"].as_str().unwrap().contains("DONE")
                || e["type"] == "daemon.gap"
                || e["type"] == "pty.exited"
        });
        let data = snapshot(&resumed);
        assert_eq!(has_modes(&data), asked, "include_modes {asked}: {data}");
        if asked {
            // Set between the first snapshot and the resync's.
            assert_eq!(data["modes"]["mouse"]["sgr"], true, "{}", data["modes"]);
            assert_eq!(data["modes"]["scroll_region"], json!([1, 4]));
            assert_eq!(data["main_screen"]["text"], first["main_screen"]["text"]);
        }
    }
}

/// #2685 (d): `rlxd attach` ends when a resync's snapshot says the process ended, its
/// `pty.exited` having gone with what it missed: attach is stopped while its PTY floods
/// and exits, then goes on.
#[cfg(unix)]
#[test]
fn attach_ends_on_a_snapshot_that_says_the_process_ended() {
    let home = TestHome::new();
    home.start();
    let inner = spawn(
        &home,
        json!({"argv": ["sh", "-c", "echo ready; read x; yes 'the quick brown fox jumps over the lazy dog 0123456789' | head -c 40000000; exit 5"],
               "cols": 80, "rows": 24}),
    );
    let rlxd = env!("CARGO_BIN_EXE_rlxd");
    let root = home.root().to_string_lossy().to_string();
    let outer = spawn(
        &home,
        json!({"argv": [rlxd, "attach", "--read-only", inner], "cols": 80, "rows": 24,
               "env": {"RLX_HOME": root}}),
    );
    eventually("attach is drawing", || {
        screen(&home, &outer)["text"]
            .as_str()
            .unwrap()
            .contains("ready")
    });
    std::thread::sleep(Duration::from_millis(500));
    let pid = list(&home)["ptys"]
        .as_array()
        .unwrap()
        .iter()
        .find(|pty| pty["pty_id"] == outer.as_str())
        .unwrap()["pid"]
        .as_u64()
        .unwrap();
    let signal = |name: &str| {
        let ok = Command::new("kill")
            .args([name, &pid.to_string()])
            .status()
            .unwrap();
        assert!(ok.success(), "kill {name}");
    };
    signal("-STOP");
    assert_eq!(
        call(&home, "pty.write", &json!({"pty_id": inner, "text": "\r"})).code(),
        Some(0)
    );
    let deadline = Instant::now() + Duration::from_secs(240);
    while screen(&home, &inner)["exited"] != true {
        assert!(Instant::now() < deadline, "the pty never ended");
        std::thread::sleep(Duration::from_millis(200));
    }
    signal("-CONT");
    let deadline = Instant::now() + Duration::from_secs(60);
    loop {
        let shown = screen(&home, &outer);
        if shown["exited"] == true {
            assert!(
                shown["text"]
                    .as_str()
                    .unwrap()
                    .contains("[the process exited, status 5]"),
                "{shown}"
            );
            break;
        }
        assert!(
            Instant::now() < deadline,
            "attach never ended: {}",
            shown["text"]
        );
        std::thread::sleep(Duration::from_millis(200));
    }
}

/// The end of a process comes after its last output: a burst right before it exits
/// still reaches the stream, and the screen, before `pty.exited`.
#[cfg(unix)]
#[test]
fn pty_exited_comes_after_every_byte_the_process_wrote() {
    let home = TestHome::new();
    home.start();
    for round in 0..5 {
        let script = "read x; yes y | head -c 2000000; echo END; exit 7";
        let id = spawn(
            &home,
            json!({"argv": ["sh", "-c", script], "cols": 80, "rows": 24}),
        );
        let params = PtySubscribeParams::new(&id, true).unwrap();
        let mut stream = connect(&home, Role::Tui).subscribe_pty(&params).unwrap();
        assert_eq!(
            call(&home, "pty.write", &json!({"pty_id": id, "text": "\r"})).code(),
            Some(0)
        );
        let events = stream_until(&mut stream, |e| e["type"] == "pty.exited");
        assert_eq!(events.last().unwrap()["data"]["status"], 7, "round {round}");
        let text = output_text(&events);
        assert!(
            text.ends_with("END\r\n"),
            "round {round}: the output ends {:?}",
            &text[text.len().saturating_sub(20)..]
        );
        let shown = screen(&home, &id);
        assert!(
            shown["text"].as_str().unwrap().contains("END"),
            "round {round}"
        );
        assert_eq!(
            call(&home, "pty.kill", &json!({ "pty_id": id })).code(),
            Some(0)
        );
    }
}

/// `rlxd attach` in a PTY of its own, as a user's terminal: it shows the PTY it attaches
/// to, types into it, sizes it to its own terminal, and Ctrl-] detaches.
#[cfg(unix)]
#[test]
fn rlxd_attach_puts_a_pty_in_a_terminal_and_types_into_it() {
    let home = TestHome::new();
    home.start();
    let inner = spawn(
        &home,
        json!({"argv": ["sh", "-c", "echo INNER; cat"], "cols": 80, "rows": 24}),
    );
    eventually("the inner PTY starts", || {
        screen(&home, &inner)["text"]
            .as_str()
            .unwrap()
            .contains("INNER")
    });
    let rlxd = env!("CARGO_BIN_EXE_rlxd");
    let root = home.root().to_string_lossy().to_string();
    let attach = |extra: &[&str]| {
        let mut argv = vec![rlxd, "attach"];
        argv.extend(extra);
        argv.push(&inner);
        spawn(
            &home,
            json!({"argv": argv, "cols": 100, "rows": 30, "env": {"RLX_HOME": root}}),
        )
    };
    let outer = attach(&[]);
    eventually("attach shows the inner screen", || {
        screen(&home, &outer)["text"]
            .as_str()
            .unwrap()
            .contains("INNER")
    });
    eventually("the inner PTY takes attach's size", || {
        list(&home)["ptys"]
            .as_array()
            .unwrap()
            .iter()
            .any(|p| p["pty_id"] == inner.as_str() && p["cols"] == 100 && p["rows"] == 30)
    });
    for params in [
        json!({"pty_id": outer, "text": "hello"}),
        json!({"pty_id": outer, "keys": ["Enter"]}),
    ] {
        assert_eq!(call(&home, "pty.write", &params).code(), Some(0));
    }
    eventually("cat gets the line, and attach shows it", || {
        let inside = screen(&home, &inner)["text"]
            .as_str()
            .unwrap()
            .matches("hello")
            .count();
        let shown = screen(&home, &outer)["text"]
            .as_str()
            .unwrap()
            .matches("hello")
            .count();
        inside >= 2 && shown >= 2
    });
    // #2574 minor 4: a no-break space or an ideographic space, which no key name
    // holds, goes as text, and attach goes on.
    for params in [
        json!({"pty_id": outer, "text": "a\u{a0}b\u{3000}c"}),
        json!({"pty_id": outer, "keys": ["Enter"]}),
    ] {
        assert_eq!(call(&home, "pty.write", &params).code(), Some(0));
    }
    eventually("cat gets the spaces", || {
        screen(&home, &inner)["text"]
            .as_str()
            .unwrap()
            .contains("a\u{a0}b\u{3000}c")
    });
    assert_eq!(screen(&home, &outer)["exited"], false, "attach goes on");
    // #2641's check for bd4fad75: a paste longer than a frame, which attach sends on as
    // one, is refused by name; attach rings the bell and goes on, and types after it.
    let part = "p".repeat(120 << 10);
    let mut writes = vec![json!({"pty_id": outer, "text": "\u{1b}[200~"})];
    writes.extend((0..10).map(|_| json!({"pty_id": outer, "text": part})));
    writes.push(json!({"pty_id": outer, "text": "\u{1b}[201~"}));
    for params in writes {
        assert_eq!(call(&home, "pty.write", &params).code(), Some(0));
    }
    std::thread::sleep(Duration::from_secs(1));
    assert_eq!(
        screen(&home, &outer)["exited"],
        false,
        "attach lives through it"
    );
    for params in [
        json!({"pty_id": outer, "text": "after"}),
        json!({"pty_id": outer, "keys": ["Enter"]}),
    ] {
        assert_eq!(call(&home, "pty.write", &params).code(), Some(0));
    }
    eventually("typing goes on after the refused paste", || {
        screen(&home, &inner)["text"]
            .as_str()
            .unwrap()
            .contains("after")
    });
    assert!(
        !screen(&home, &inner)["text"]
            .as_str()
            .unwrap()
            .contains("ppppp")
    );
    assert_eq!(
        call(
            &home,
            "pty.write",
            &json!({"pty_id": outer, "text": "\u{1d}"})
        )
        .code(),
        Some(0)
    );
    eventually("Ctrl-] detaches", || {
        screen(&home, &outer)["exited"] == true
    });
    let ended = screen(&home, &outer);
    assert_eq!(ended["status"], 0, "{ended}");
    // #2574's nit: a PTY that ended before attach came is said to have, at once.
    let done = spawn(
        &home,
        json!({"argv": ["sh", "-c", "exit 3"], "cols": 80, "rows": 24}),
    );
    eventually("it ends", || screen(&home, &done)["exited"] == true);
    let mut argv = vec![rlxd, "attach"];
    argv.push(&done);
    let late = spawn(
        &home,
        json!({"argv": argv, "cols": 100, "rows": 30, "env": {"RLX_HOME": root}}),
    );
    eventually("attach says it ended", || {
        let shown = screen(&home, &late);
        shown["exited"] == true
            && shown["text"]
                .as_str()
                .unwrap()
                .contains("[the process exited, status 3]")
    });
    assert!(
        ended["text"].as_str().unwrap().contains("[detached]"),
        "{ended}"
    );
    assert_eq!(
        screen(&home, &inner)["exited"],
        false,
        "detaching leaves the PTY running"
    );

    // Read-only, it watches and types nothing.
    let watcher = attach(&["--read-only"]);
    eventually("the watcher shows the screen", || {
        screen(&home, &watcher)["text"]
            .as_str()
            .unwrap()
            .contains("INNER")
    });
    let before = screen(&home, &inner)["text"]
        .as_str()
        .unwrap()
        .matches("typed")
        .count();
    assert_eq!(
        call(
            &home,
            "pty.write",
            &json!({"pty_id": watcher, "text": "typed\r"})
        )
        .code(),
        Some(0)
    );
    std::thread::sleep(Duration::from_millis(500));
    assert_eq!(
        screen(&home, &inner)["text"]
            .as_str()
            .unwrap()
            .matches("typed")
            .count(),
        before
    );
    assert_eq!(
        call(
            &home,
            "pty.write",
            &json!({"pty_id": watcher, "text": "\u{1d}"})
        )
        .code(),
        Some(0)
    );
    eventually("the watcher detaches", || {
        screen(&home, &watcher)["exited"] == true
    });
}

/// On Windows, `rlxd __pty-shim` runs only in a job rlxd made.
#[cfg(windows)]
#[test]
fn windows_the_shim_refuses_to_run_without_its_job() {
    let home = TestHome::new();
    let run = home.rlxd(&[
        "__pty-shim",
        "--job",
        "Local\\rlxd-pty-nope",
        "--",
        "cmd",
        "/c",
        "exit 0",
    ]);
    assert_eq!(run.code(), Some(2), "{run:?}");
    assert!(run.stderr.contains("no job"), "{run:?}");
    let not_ours = home.rlxd(&[
        "__pty-shim",
        "--job",
        "Global\\other",
        "--",
        "cmd",
        "/c",
        "exit 0",
    ]);
    assert_eq!(not_ours.code(), Some(2), "{not_ours:?}");
}

/// On Windows, the program runs inside its PTY's Job Object: it opens the job by the name
/// the shim gave it, and asks.
#[cfg(windows)]
#[test]
fn windows_the_program_runs_inside_its_ptys_job() {
    let home = TestHome::new();
    home.start();
    let script = "Add-Type -Namespace W -Name K -MemberDefinition '\
        [DllImport(\"kernel32.dll\", CharSet=CharSet.Unicode)] public static extern IntPtr OpenJobObjectW(uint a, bool i, string n); \
        [DllImport(\"kernel32.dll\")] public static extern bool IsProcessInJob(IntPtr p, IntPtr j, out bool r); \
        [DllImport(\"kernel32.dll\")] public static extern IntPtr GetCurrentProcess();'; \
        $j = [W.K]::OpenJobObjectW(4, $false, $env:RLXD_PTY_JOB); $r = $false; \
        [void][W.K]::IsProcessInJob([W.K]::GetCurrentProcess(), $j, [ref]$r); \
        Write-Output \"INJOB=$r\"; Start-Sleep 30";
    let id = spawn(
        &home,
        json!({"argv": ["powershell", "-NoProfile", "-Command", script], "cols": 120, "rows": 24}),
    );
    let deadline = Instant::now() + Duration::from_secs(60);
    loop {
        let text = screen(&home, &id)["text"].as_str().unwrap().to_owned();
        if text.contains("INJOB=True") {
            break;
        }
        assert!(!text.contains("INJOB=False"), "{text}");
        assert!(Instant::now() < deadline, "no answer: {text}");
        std::thread::sleep(Duration::from_millis(200));
    }
}

/// On Windows, an exit code above 255 comes through whole.
#[cfg(windows)]
#[test]
fn windows_an_exit_code_above_255_comes_through() {
    let home = TestHome::new();
    home.start();
    for code in [1000u64, 70000] {
        let argv = json!(["cmd", "/c", format!("exit {code}")]);
        let id = spawn(&home, json!({"argv": argv, "cols": 80, "rows": 24}));
        eventually("the process ends", || screen(&home, &id)["exited"] == true);
        assert_eq!(screen(&home, &id)["status"], code);
    }
}

/// The pid's process, by `tasklist`: whether it still runs.
#[cfg(windows)]
fn running(pid: &str) -> bool {
    let out = Command::new("tasklist")
        .args(["/FI", &format!("PID eq {pid}"), "/NH", "/FO", "CSV"])
        .output()
        .unwrap();
    String::from_utf8_lossy(&out.stdout).contains(&format!("\"{pid}\""))
}

/// On Windows, pty.kill ends the program and what it started, by its job.
#[cfg(windows)]
#[test]
fn windows_pty_kill_ends_the_whole_tree() {
    let home = TestHome::new();
    home.start();
    let script = "$c = Start-Process -FilePath powershell -ArgumentList '-NoProfile','-Command','Start-Sleep 300' \
                  -NoNewWindow -PassThru; Write-Output \"PIDS $PID $($c.Id) END\"; Start-Sleep 300";
    let id = spawn(
        &home,
        json!({"argv": ["powershell", "-NoProfile", "-Command", script], "cols": 120, "rows": 24}),
    );
    let deadline = Instant::now() + Duration::from_secs(60);
    let pids: Vec<String> = loop {
        let text = screen(&home, &id)["text"].as_str().unwrap().to_owned();
        if let Some(line) = text
            .lines()
            .find(|l| l.starts_with("PIDS ") && l.contains(" END"))
        {
            break line
                .split_whitespace()
                .skip(1)
                .take(2)
                .map(str::to_owned)
                .collect();
        }
        assert!(Instant::now() < deadline, "no pids: {text}");
        std::thread::sleep(Duration::from_millis(200));
    };
    assert!(pids.iter().all(|pid| running(pid)), "{pids:?}");
    assert_eq!(
        call(&home, "pty.kill", &json!({ "pty_id": id })).code(),
        Some(0)
    );
    for pid in &pids {
        assert!(!running(pid), "pid {pid} survived pty.kill");
    }
}

/// On Windows, Ctrl-C reaches the program, and the shim lives on to pass its end on.
#[cfg(windows)]
#[test]
fn windows_ctrl_c_reaches_the_program() {
    let home = TestHome::new();
    home.start();
    let id = spawn(
        &home,
        json!({"argv": ["ping", "-t", "127.0.0.1"], "cols": 120, "rows": 30}),
    );
    eventually("ping pings", || {
        screen(&home, &id)["text"]
            .as_str()
            .unwrap()
            .contains("127.0.0.1")
    });
    std::thread::sleep(Duration::from_secs(2));
    assert_eq!(
        call(&home, "pty.write", &json!({"pty_id": id, "keys": ["C-c"]})).code(),
        Some(0)
    );
    eventually("ping stops", || screen(&home, &id)["exited"] == true);
    let text = screen(&home, &id)["text"].as_str().unwrap().to_owned();
    assert!(
        text.contains("statistics"),
        "ping, not the shim, took the Ctrl-C: {text}"
    );
}
