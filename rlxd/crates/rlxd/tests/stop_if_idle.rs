//! `stop_if_idle` (#88, review 1): rlxd stops only when it holds nothing, and its look and
//! its stop are one step, so an agent that starts meanwhile is never ended by it.

mod common;

use std::sync::Barrier;

use common::{TestHome, eventually};
use rlxd_client::proto::{HelloParams, Role};
use rlxd_client::{Connection, Home};
use serde_json::{Value, json};

/// A program that runs for a minute, by its own path on Windows: `cmd /c timeout /t 60` is
/// GNU's `timeout` where Git's folder comes first on PATH, as in a runner's bash, and that one
/// refuses `/t` and ends at once.
fn waits() -> Value {
    if cfg!(windows) {
        let root = std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".to_owned());
        let ping = format!(r"{root}\System32\PING.EXE");
        json!({"argv": [ping, "-n", "61", "127.0.0.1"], "cols": 80, "rows": 24})
    } else {
        json!({"argv": ["sleep", "60"], "cols": 80, "rows": 24})
    }
}

fn call(home: &TestHome, method: &str, params: &Value) -> common::Run {
    home.rlxd(&["call", method, &params.to_string()])
}

/// What [`waits`] starts still runs after `ms`. A program that ends by itself leaves rlxd
/// holding nothing, and the stop it then agrees to is right: no test of a stop that must be
/// refused says anything without this.
fn outlives(home: &TestHome, ms: u64) {
    let spawned = call(home, "pty.spawn", &waits());
    let id = spawned.data()["pty_id"].clone();
    std::thread::sleep(std::time::Duration::from_millis(ms));
    let listed = home.rlxd(&["call", "pty.list"]).data();
    assert_eq!(
        listed["ptys"][0]["exited"], false,
        "the program ended by itself: {listed}"
    );
    let killed = call(home, "pty.kill", &json!({"pty_id": id}));
    assert_eq!(killed.code(), Some(0), "{killed:?}");
}

/// What keeps rlxd up, as `stop_if_idle` says it. It must go on running.
fn kept(home: &TestHome) -> String {
    let run = home.rlxd(&["call", "stop_if_idle"]);
    assert_eq!(run.code(), Some(1), "{run:?}");
    assert_eq!(run.error_code(), "not_idle", "{run:?}");
    assert_eq!(home.rlxd(&["call", "status"]).code(), Some(0), "it stopped");
    run.json()["error"]["message"].as_str().unwrap().to_owned()
}

/// Asks, finds nothing held, and waits for rlxd to be gone.
fn stops(home: &TestHome) {
    let pid = home.status()["pid"].clone();
    let run = home.rlxd(&["call", "stop_if_idle"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.data()["pid"], pid);
    home.wait_until_gone();
}

fn connect(home: &TestHome, role: Role) -> Connection {
    let home = Home::at(home.root());
    let token = std::fs::read_to_string(home.token()).unwrap();
    let mut connection = Connection::open(&home).unwrap();
    let hello = HelloParams::new(token.trim(), "idle-test", "0", role).unwrap();
    assert!(connection.hello(&hello).unwrap().is_ok());
    connection
}

#[test]
fn a_live_pty_keeps_it_and_an_ended_one_does_not() {
    let home = TestHome::new();
    home.start();
    let spawned = call(&home, "pty.spawn", &waits());
    assert_eq!(spawned.code(), Some(0), "{spawned:?}");
    let id = spawned.data()["pty_id"].as_str().unwrap().to_owned();
    assert_eq!(kept(&home), "rlxd holds 1 live PTY");
    let listed = home.rlxd(&["call", "pty.list"]).data();
    assert_eq!(listed["ptys"][0]["exited"], false, "its process runs on");

    let ended = json!({"argv": if cfg!(windows) { json!(["cmd", "/c", "exit"]) }
                       else { json!(["true"]) }, "cols": 80, "rows": 24});
    assert_eq!(call(&home, "pty.spawn", &ended).code(), Some(0));
    assert_eq!(
        call(&home, "pty.kill", &json!({"pty_id": id})).code(),
        Some(0)
    );
    eventually("the other's process ended", || {
        home.rlxd(&["call", "pty.list"]).data()["ptys"][0]["exited"] == true
    });
    stops(&home);
}

#[test]
fn an_enabled_job_keeps_it_and_a_paused_or_disabled_one_does_not() {
    let home = TestHome::new();
    home.start();
    let mut job = json!({"job_id": "t1", "type": "run", "schedule": {"every_minutes": 600},
        "run": {"kind": "task", "prompt": "hi", "mount": {"kind": "no_tools"},
                "space": "default"},
        "catch_up": "skip", "enabled": true});
    assert_eq!(call(&home, "job.put", &job).code(), Some(0));
    assert_eq!(kept(&home), "rlxd has 1 enabled job");
    job["job_id"] = json!("t2");
    job["enabled"] = json!(false);
    assert_eq!(call(&home, "job.put", &job).code(), Some(0));
    assert_eq!(kept(&home), "rlxd has 1 enabled job", "t2 is off");
    let paused = call(&home, "job.pause", &json!({"job_id": "t1"}));
    assert_eq!(paused.code(), Some(0), "{paused:?}");
    stops(&home);
}

/// A connector's sign-in is answered before its PTY is there, which a thread of its own
/// starts: in that gap rlxd holds no PTY, and a stop would end the sign-in.
#[test]
fn a_sign_in_whose_pty_is_not_there_yet_keeps_it() {
    let home = TestHome::new().with_env("RLXD_TEST_LOGIN_MS", "2000");
    home.start();
    let login = call(&home, "connectors.login", &json!({"id": "claude.ai Slack"}));
    assert_eq!(login.code(), Some(0), "{login:?}");
    assert_eq!(
        home.rlxd(&["call", "pty.list"]).data()["ptys"],
        json!([]),
        "the gap this asks in"
    );
    assert_eq!(kept(&home), "rlxd has 1 connector sign-in going");
    eventually("the sign-in ended, and rlxd holds nothing", || {
        home.rlxd(&["call", "stop_if_idle"]).code() == Some(0)
    });
    home.wait_until_gone();
}

#[test]
fn a_connected_tui_or_remote_keeps_it_and_the_asker_does_not() {
    let home = TestHome::new();
    home.start();
    let tui = connect(&home, Role::Tui);
    let remote = connect(&home, Role::Remote);
    assert_eq!(kept(&home), "rlxd has a connected tui and remote client");
    drop(tui);
    eventually("the tui is gone", || home.status()["clients"]["tui"] == 0);
    assert_eq!(kept(&home), "rlxd has a connected remote client");
    drop(remote);
    eventually("the remote is gone", || {
        home.status()["clients"]["remote"] == 0
    });
    stops(&home);
}

#[test]
fn only_a_cli_client_may_ask() {
    let home = TestHome::new();
    home.start();
    let run = home.rlxd(&["call", "--role", "remote", "stop_if_idle"]);
    assert_eq!(run.error_code(), "role_not_allowed", "{run:?}");
    stops(&home);
}

/// The two gaps a look-then-stop leaves, each held open for 600 ms. A PTY started between the
/// look and the door's shutting is seen by the second look, and rlxd goes on; one asked for
/// once the door is shut is refused, with nothing started.
#[test]
fn the_look_and_the_stop_are_one_step() {
    let home = TestHome::new().with_env("RLXD_TEST_STOP_IF_IDLE_MS", "600");
    home.start();
    outlives(&home, 1500);
    let asked_during = |wait_ms: u64| {
        let mut agent = connect(&home, Role::Cli);
        let mut cleanup = connect(&home, Role::Cli);
        std::thread::scope(|scope| {
            let stop = scope.spawn(move || cleanup.request("stop_if_idle", serde_json::Map::new()));
            std::thread::sleep(std::time::Duration::from_millis(wait_ms));
            let spawned = agent
                .request("pty.spawn", waits().as_object().cloned().unwrap())
                .unwrap();
            (spawned, stop.join().unwrap().unwrap())
        })
    };

    let (spawned, stop) = asked_during(300);
    assert!(spawned.is_ok(), "{spawned:?}");
    let refused = stop.error().unwrap_or_else(|| panic!("{stop:?}"));
    assert_eq!(
        (refused.code.as_str(), refused.message.as_str()),
        ("not_idle", "rlxd holds 1 live PTY")
    );
    let id = spawned.data().unwrap()["pty_id"].clone();
    let listed = home.rlxd(&["call", "pty.list"]).data();
    assert_eq!(listed["ptys"][0]["exited"], false, "it runs on");

    let killed = call(&home, "pty.kill", &json!({"pty_id": id}));
    assert_eq!(killed.code(), Some(0), "the door is open again: {killed:?}");
    let (spawned, stop) = asked_during(900);
    assert_eq!(spawned.error().unwrap().code, "stopping", "{spawned:?}");
    assert!(stop.is_ok(), "{stop:?}");
    home.wait_until_gone();
}

/// The review's race, as it happens: an agent's PTY and the idle stop, sent at once on connections already
/// open. Whichever is first, a PTY that was started is never ended by the stop, and a PTY
/// the stop came before is refused, never started.
#[test]
fn a_pty_that_starts_as_the_stop_is_asked_is_never_ended_by_it() {
    let (mut started, mut stopped) = (0, 0);
    for round in 0..12u64 {
        let home = TestHome::new();
        home.start();
        let mut agent = connect(&home, Role::Cli);
        let mut cleanup = connect(&home, Role::Cli);
        let go = Barrier::new(2);
        let (spawned, stop) = std::thread::scope(|scope| {
            let spawn = scope.spawn(|| {
                go.wait();
                // In the even rounds the spawn is the later, by a little more each time; in
                // the odd ones the stop is: each lands before, in and after the other.
                if round % 2 == 0 {
                    std::thread::sleep(std::time::Duration::from_micros(round * 50));
                }
                agent.request("pty.spawn", waits().as_object().cloned().unwrap())
            });
            go.wait();
            if round % 2 == 1 {
                std::thread::sleep(std::time::Duration::from_micros(round * 200));
            }
            let stop = cleanup.request("stop_if_idle", serde_json::Map::new());
            (spawn.join().unwrap(), stop)
        });
        let spawned_ok = spawned.as_ref().is_ok_and(rlxd_client::Reply::is_ok);
        if stop.as_ref().is_ok_and(rlxd_client::Reply::is_ok) {
            stopped += 1;
            assert!(!spawned_ok, "round {round}: a started PTY was ended");
            if let Ok(reply) = &spawned {
                assert_eq!(reply.error().unwrap().code, "stopping", "{reply:?}");
            }
            home.wait_until_gone();
        } else {
            started += 1;
            assert!(spawned_ok, "round {round}: {spawned:?}, {stop:?}");
            let listed = home.rlxd(&["call", "pty.list"]).data();
            assert_eq!(listed["ptys"][0]["exited"], false, "round {round}");
        }
    }
    eprintln!("the PTY first {started} times, the stop first {stopped}");
}

/// Typed text and an agent's environment go on stdin: a command line is visible to other
/// users, and Linux bounds one argument at 128 KiB.
#[test]
fn call_reads_its_params_from_stdin() {
    let home = TestHome::new();
    home.start();
    let spawned = home.rlxd_with_stdin(&["call", "pty.spawn", "-"], Some(&waits().to_string()));
    assert_eq!(spawned.code(), Some(0), "{spawned:?}");
    let bad = home.rlxd_with_stdin(&["call", "pty.spawn", "-"], Some("[1]"));
    assert_eq!(bad.code(), Some(2), "{bad:?}");
}

#[test]
fn it_takes_its_two_params_and_nothing_else() {
    let home = TestHome::new();
    home.start();
    for (params, why) in [
        (json!({"with_service": "yes"}), "not a boolean"),
        (json!({"ptys_only": "yes"}), "not a boolean"),
        (json!({"force": true}), "not one of its params"),
    ] {
        let refused = call(&home, "stop_if_idle", &params);
        assert_eq!(refused.error_code(), "invalid_params", "{why}: {refused:?}");
    }
    let stopped = call(&home, "stop_if_idle", &json!({"with_service": true}));
    assert_eq!(stopped.code(), Some(0), "{stopped:?}");
    home.wait_until_gone();
}

/// Taking the login item away (#19, SP3) lets go of the service and of nothing else: a client
/// that is open keeps rlxd, as it does without the param.
#[test]
fn with_service_is_kept_by_all_that_is_not_the_service() {
    let home = TestHome::new();
    home.start();
    let open = connect(&home, Role::Tui);
    let with_service = json!({"with_service": true});
    let held = call(&home, "stop_if_idle", &with_service);
    assert_eq!(held.error_code(), "not_idle", "{held:?}");
    assert_eq!(
        held.json()["error"]["message"],
        "rlxd has a connected tui client"
    );
    drop(open);
    eventually("the client is gone, and rlxd stops", || {
        call(&home, "stop_if_idle", &with_service).code() == Some(0)
    });
    home.wait_until_gone();
}

/// A person's quit (#101): a job or an open client does not keep rlxd then, and a PTY still
/// does, as an agent may have started since they were told which run.
#[test]
fn ptys_only_is_kept_by_a_pty_and_by_nothing_else() {
    let home = TestHome::new();
    home.start();
    let _open = connect(&home, Role::Tui);
    assert_eq!(kept(&home), "rlxd has a connected tui client");
    let spawned = call(&home, "pty.spawn", &waits());
    let ptys_only = json!({"ptys_only": true});
    let held = call(&home, "stop_if_idle", &ptys_only);
    assert_eq!(held.error_code(), "not_idle", "{held:?}");
    assert_eq!(held.json()["error"]["message"], "rlxd holds 1 live PTY");

    let id = spawned.data()["pty_id"].clone();
    call(&home, "pty.kill", &json!({"pty_id": id}));
    let wrong = call(&home, "stop_if_idle", &json!({"force": true}));
    assert_eq!(wrong.error_code(), "invalid_params", "{wrong:?}");
    let stopped = call(&home, "stop_if_idle", &ptys_only);
    assert_eq!(stopped.code(), Some(0), "{stopped:?}");
    home.wait_until_gone();
}
