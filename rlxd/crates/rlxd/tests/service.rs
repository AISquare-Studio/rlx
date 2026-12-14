//! The rlx service under rlxd (#19, SP1): rlxd runs `rlx service run --under-rlxd` and the
//! tray it asks for, only when asked, keeps the child running with the brain's backoff,
//! registers it as kind `service`, and stops the tray, then the child, then the brain.
//!
//! The child here is `tests/fixtures/fake-service`'s (its README), which also answers as the
//! brain. Native Windows runs no rlx service in this release: its one check asks and finds
//! `service_unsupported`.

mod common;

use common::TestHome;

#[cfg(unix)]
mod posix {
    use std::path::{Path, PathBuf};
    use std::time::{Duration, Instant};

    use rlxd_client::proto::{HelloParams, Role};
    use rlxd_client::{Connection, Home};
    use serde_json::{Value, json};

    use super::common::{TestHome, alive, eventually, eventually_or, kill_hard, workspace};

    /// `rlxd/tests/fixtures/fake-service/<scenario>`.
    fn fake_service(scenario: &str) -> PathBuf {
        workspace()
            .join("tests")
            .join("fixtures")
            .join("fake-service")
            .join(scenario)
    }

    fn lines(path: &Path) -> Vec<String> {
        std::fs::read_to_string(path)
            .unwrap_or_default()
            .lines()
            .map(str::to_owned)
            .collect()
    }

    /// The child starts the fake noted: each its pid and the parent rlxd named to it.
    fn starts(home: &TestHome) -> Vec<(u64, String)> {
        lines(&home.root().join("fake-service.starts"))
            .iter()
            .filter_map(|line| {
                let (pid, parent) = line.split_once(' ')?;
                Some((pid.parse().ok()?, parent.to_owned()))
            })
            .collect()
    }

    fn service(home: &TestHome) -> Value {
        home.status()["service"].clone()
    }

    /// The live records of `kind` in the home's registry, as files say them.
    fn records(home: &TestHome, kind: &str) -> Vec<Value> {
        let Ok(entries) = std::fs::read_dir(home.root().join("daemons")) else {
            return Vec::new();
        };
        entries
            .filter_map(Result::ok)
            .filter(|entry| entry.path().extension().is_some_and(|ext| ext == "json"))
            .filter_map(|entry| std::fs::read_to_string(entry.path()).ok())
            .filter_map(|text| serde_json::from_str::<Value>(&text).ok())
            .filter(|record| record["kind"] == kind)
            .collect()
    }

    fn pid_of(value: &Value) -> u64 {
        value.as_u64().unwrap_or_else(|| panic!("no pid: {value}"))
    }

    #[test]
    fn rlxd_runs_the_service_only_when_asked_and_registers_it_as_kind_service() {
        let home = TestHome::new().with_rlx(fake_service("runs"));
        let started = home.start();
        let rlxd_pid = pid_of(&started["pid"]);
        std::thread::sleep(Duration::from_millis(500));
        assert_eq!(service(&home)["wanted"], false, "{}", service(&home));
        assert!(
            starts(&home).is_empty(),
            "started unasked: {:?}",
            starts(&home)
        );

        let asked = home.rlxd(&["call", "service.start"]);
        assert_eq!(asked.code(), Some(0), "{asked:?}");
        assert_eq!(asked.data()["wanted"], true, "{asked:?}");
        eventually("the child runs", || service(&home)["pid"].is_u64());
        let child = pid_of(&service(&home)["pid"]);
        let seen = starts(&home);
        assert_eq!(seen.len(), 1, "{seen:?}");
        assert_eq!(
            seen[0],
            (child, rlxd_pid.to_string()),
            "its parent named to it"
        );
        eventually("its record", || {
            records(&home, "service")
                .iter()
                .any(|record| record["pid"] == child)
        });
        let record = records(&home, "service").remove(0);
        assert_eq!(record["restartable"], false, "{record}");
        assert_eq!(record["argv"][1], "service", "{record}");
        assert_eq!(record["argv"][3], "--under-rlxd", "{record}");

        // A second ask starts nothing more.
        let again = home.rlxd(&["call", "service.start"]);
        assert_eq!(again.data()["pid"], child, "{again:?}");
        std::thread::sleep(Duration::from_millis(500));
        assert_eq!(starts(&home).len(), 1, "{:?}", starts(&home));

        home.stop();
        assert!(!alive(child), "the child outlived rlxd's stop");
        assert_eq!(
            lines(&home.root().join("fake-service.order")),
            [format!("service {child}")],
            "its stdin closed: the quit it ends on"
        );
        assert!(records(&home, "service").is_empty(), "its record stayed");
    }

    #[test]
    fn serve_service_runs_it_and_on_a_running_rlxd_asks_it_and_exits_0() {
        let home = TestHome::new().with_rlx(fake_service("runs"));
        let started = home.start_with(&["--service"]);
        eventually("the child runs", || service(&home)["pid"].is_u64());
        let child = pid_of(&service(&home)["pid"]);

        for flags in [
            &["serve", "--detach", "--service"][..],
            &["serve", "--at-login"],
        ] {
            let run = home.rlxd(flags);
            assert_eq!(run.code(), Some(0), "{flags:?}: {run:?}");
            assert_eq!(run.data()["pid"], child, "{flags:?}: {run:?}");
        }
        assert_eq!(home.status()["pid"], started["pid"], "the same rlxd");
        assert_eq!(starts(&home).len(), 1, "{:?}", starts(&home));
    }

    /// #88: an rlxd that runs the service isn't idle, so a fleet that has left it never
    /// stops the service with it.
    #[test]
    fn stop_if_idle_leaves_an_rlxd_that_runs_the_service() {
        let home = TestHome::new().with_rlx(fake_service("runs"));
        home.start_with(&["--service"]);
        eventually("the child runs", || service(&home)["pid"].is_u64());
        let run = home.rlxd(&["call", "stop_if_idle"]);
        assert_eq!(run.error_code(), "not_idle", "{run:?}");
        assert!(service(&home)["pid"].is_u64(), "the service runs on");
    }

    /// Taking the login item away (#19, SP3): the service is to end with rlxd, so it keeps
    /// nothing, but whatever else rlxd holds still does.
    #[test]
    fn stop_if_idle_with_the_service_ends_both_and_never_a_live_pty() {
        let home = TestHome::new().with_rlx(fake_service("runs"));
        home.start_with(&["--service"]);
        eventually("the service runs", || {
            home.status()["service"]["pid"].is_u64()
        });
        let with_service = json!({"with_service": true}).to_string();
        let pty = json!({"argv": ["sleep", "60"], "cols": 80, "rows": 24}).to_string();
        let pty = home.rlxd(&["call", "pty.spawn", &pty]).data()["pty_id"].clone();

        let held = home.rlxd(&["call", "stop_if_idle", &with_service]);
        assert_eq!(held.error_code(), "not_idle", "{held:?}");
        assert_eq!(
            held.json()["error"]["message"],
            "rlxd holds 1 live PTY",
            "the service is not why"
        );
        assert!(home.status()["service"]["pid"].is_u64(), "both run on");

        home.rlxd(&["call", "pty.kill", &json!({"pty_id": pty}).to_string()]);
        let stopped = home.rlxd(&["call", "stop_if_idle", &with_service]);
        assert_eq!(stopped.code(), Some(0), "{stopped:?}");
        home.wait_until_gone();
    }

    /// A person's quit (#101) ends a service still wanted with rlxd: only a PTY keeps it.
    #[test]
    fn stop_if_idle_for_the_ptys_only_ends_the_service_too() {
        let home = TestHome::new().with_rlx(fake_service("runs"));
        home.start_with(&["--service"]);
        eventually("the service runs", || {
            home.status()["service"]["pid"].is_u64()
        });
        let child = service(&home)["pid"].as_u64().unwrap();
        let ptys_only = json!({"ptys_only": true}).to_string();
        let stopped = home.rlxd(&["call", "stop_if_idle", &ptys_only]);
        assert_eq!(stopped.code(), Some(0), "{stopped:?}");
        home.wait_until_gone();
        assert!(!alive(child), "the service's child ended with it");
    }

    /// A PTY as an agent of the fleet is, and its id.
    fn agent(home: &TestHome) -> String {
        let params = json!({"argv": ["sleep", "60"], "cols": 80, "rows": 24}).to_string();
        let spawned = home.rlxd(&["call", "pty.spawn", &params]);
        spawned.data()["pty_id"].as_str().unwrap().to_owned()
    }

    fn lives(home: &TestHome, pty: &str) -> bool {
        let listed = home.rlxd(&["call", "pty.list"]).data();
        listed["ptys"]
            .as_array()
            .unwrap()
            .iter()
            .any(|one| one["pty_id"] == pty && one["exited"] == false)
    }

    /// #101: `rlx service stop` ends the service and no agent: its tray and its child go, and
    /// neither comes back until it is asked for.
    #[test]
    fn service_stop_ends_the_service_alone_until_it_is_asked_for_again() {
        let home = TestHome::new().with_rlx(fake_service("runs"));
        std::fs::write(home.root().join("fake-service-wants-tray"), "").unwrap();
        home.start_with(&["--service"]);
        eventually("the child and its tray run", || {
            service(&home)["tray_pid"].is_u64()
        });
        let before = service(&home);
        let (rlxd, pty) = (home.status()["pid"].clone(), agent(&home));

        let stopped = home.rlxd(&["call", "service.stop"]);

        assert_eq!(stopped.code(), Some(0), "{stopped:?}");
        assert_eq!(stopped.data()["wanted"], false, "{stopped:?}");
        for pid in [&before["pid"], &before["tray_pid"]] {
            let pid = pid.as_u64().unwrap();
            assert!(!alive(pid), "{pid} still runs once the reply is made");
        }
        std::thread::sleep(Duration::from_millis(700)); // past the first backoff
        assert!(service(&home)["pid"].is_null(), "it was started again");
        assert_eq!(home.status()["pid"], rlxd, "rlxd runs on");
        assert!(lives(&home, &pty), "the agent was ended");

        assert_eq!(home.rlxd(&["call", "service.start"]).code(), Some(0));
        eventually("it runs again", || service(&home)["pid"].is_u64());
    }

    /// #101: `rlx service restart` starts the new release's service, and ends no agent.
    #[test]
    fn service_restart_starts_another_child_at_once_in_the_same_rlxd() {
        let home = TestHome::new().with_rlx(fake_service("runs"));
        home.start_with(&["--service"]);
        eventually("the child runs", || service(&home)["pid"].is_u64());
        let before = service(&home)["pid"].clone();
        let (rlxd, pty) = (home.status()["pid"].clone(), agent(&home));

        let again = home.rlxd(&["call", "service.restart"]);

        assert_eq!(again.code(), Some(0), "{again:?}");
        assert_eq!(again.data()["wanted"], true, "{again:?}");
        eventually("another child runs", || {
            let now = service(&home)["pid"].clone();
            now.is_u64() && now != before
        });
        assert!(
            service(&home)["error"].is_null(),
            "asked for, so no failure"
        );
        assert_eq!(home.status()["pid"], rlxd);
        assert!(lives(&home, &pty), "the agent was ended");
    }

    #[test]
    fn service_restart_starts_a_service_nobody_wanted() {
        let home = TestHome::new().with_rlx(fake_service("runs"));
        home.start();
        assert_eq!(home.rlxd(&["call", "service.restart"]).code(), Some(0));
        eventually("it runs", || service(&home)["pid"].is_u64());
    }

    /// A child that keeps dying is waited for, up to 30 s: a stop in that wait holds, and a
    /// restart does not sit it out.
    #[test]
    fn a_stop_or_a_restart_between_two_children_takes_effect() {
        let home = TestHome::new().with_rlx(fake_service("dies"));
        home.start_with(&["--service"]);
        eventually("it waits a second or more", || {
            service(&home)["backoff_ms"]
                .as_u64()
                .is_some_and(|ms| ms >= 1000)
        });
        let starts = service(&home)["restarts"].as_u64().unwrap();
        assert_eq!(home.rlxd(&["call", "service.restart"]).code(), Some(0));
        eventually("started at once, and its backoff over again", || {
            let now = service(&home);
            now["restarts"].as_u64().unwrap() > starts
                && now["backoff_ms"].as_u64().is_some_and(|ms| ms < 1000)
        });

        assert_eq!(home.rlxd(&["call", "service.stop"]).code(), Some(0));
        let starts = service(&home)["restarts"].clone();
        std::thread::sleep(Duration::from_secs(2));
        let now = service(&home);
        assert_eq!(now["restarts"], starts, "started again: {now}");
        assert!(now["pid"].is_null() && now["wanted"] == false, "{now}");
    }

    /// Wherever a stop finds the supervisor, about to start a child or just after, none is
    /// left: the stop comes right behind the start, a little later each round.
    #[test]
    fn a_stop_right_behind_a_start_leaves_no_child() {
        let home = TestHome::new().with_rlx(fake_service("runs"));
        home.start();
        let mut starter = connect(&home);
        let mut stopper = connect(&home);
        for round in 0..20u64 {
            let nothing = serde_json::Map::new;
            assert!(starter.request("service.start", nothing()).unwrap().is_ok());
            std::thread::sleep(Duration::from_micros(round * 150));
            assert!(stopper.request("service.stop", nothing()).unwrap().is_ok());
            eventually("no child", || service(&home)["pid"].is_null());
            std::thread::sleep(Duration::from_millis(30));
            let now = service(&home);
            assert!(
                now["pid"].is_null() && now["wanted"] == false,
                "{round}: {now}"
            );
        }
    }

    fn connect(home: &TestHome) -> Connection {
        let mut connection = Connection::open(&Home::at(home.root())).unwrap();
        let hello = HelloParams::new(home.token(), "service-test", "0", Role::Cli).unwrap();
        assert!(connection.hello(&hello).unwrap().is_ok());
        connection
    }

    /// Nothing of the service is left to hold rlxd: an idle one stops, a busy one does not.
    #[test]
    fn once_the_service_is_stopped_rlxd_is_idle_but_for_what_else_it_holds() {
        let home = TestHome::new().with_rlx(fake_service("runs"));
        home.start_with(&["--service"]);
        eventually("the child runs", || service(&home)["pid"].is_u64());
        let pty = agent(&home);
        home.rlxd(&["call", "service.stop"]);
        let held = home.rlxd(&["call", "stop_if_idle"]);
        assert_eq!(held.error_code(), "not_idle", "{held:?}");
        assert!(lives(&home, &pty));
        home.rlxd(&["call", "pty.kill", &json!({"pty_id": pty}).to_string()]);
        assert_eq!(home.rlxd(&["call", "stop_if_idle"]).code(), Some(0));
        home.wait_until_gone();
    }

    #[test]
    fn a_child_that_dies_is_started_again_with_a_growing_backoff() {
        let home = TestHome::new().with_rlx(fake_service("dies"));
        home.start_with(&["--service"]);
        let mut waits = Vec::new();
        let deadline = Instant::now() + Duration::from_secs(10);
        while waits.len() < 3 && Instant::now() < deadline {
            let now = service(&home);
            if let Some(wait) = now["backoff_ms"].as_u64()
                && waits.last() != Some(&wait)
            {
                assert_eq!(now["error"]["code"], "service_exited", "{now}");
                waits.push(wait);
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        assert_eq!(waits, [250, 500, 1000], "{}", service(&home));
        assert!(
            service(&home)["restarts"].as_u64() >= Some(2),
            "{}",
            service(&home)
        );
        assert!(starts(&home).len() >= 3, "{:?}", starts(&home));
    }

    #[test]
    fn a_child_that_ends_on_purpose_is_not_started_again_until_asked() {
        // Its why, read as it comes (ends-slowly), or after its exit was seen (ends).
        for scenario in ["ends", "ends-slowly"] {
            ends_on_purpose(scenario);
        }
    }

    fn ends_on_purpose(scenario: &str) {
        let home = TestHome::new().with_rlx(fake_service(scenario));
        home.start_with(&["--service"]);
        eventually_or(
            "it ended on purpose",
            || service(&home)["error"]["code"] == "service_ended",
            || service(&home).to_string(),
        );
        let now = service(&home);
        assert_eq!(now["wanted"], false, "{now}");
        assert_eq!(now["error"]["message"], "asked to quit", "{now}");
        std::thread::sleep(Duration::from_millis(1500));
        assert_eq!(starts(&home).len(), 1, "started again unasked");

        home.rlxd(&["call", "service.start"]);
        eventually("asked, it starts again", || starts(&home).len() == 2);
    }

    #[test]
    fn the_tray_the_child_asks_for_runs_and_stops_before_the_child() {
        let home = TestHome::new().with_rlx(fake_service("runs"));
        std::fs::write(home.root().join("fake-service-wants-tray"), "").unwrap();
        home.start_with(&["--service"]);
        eventually("the tray runs", || service(&home)["tray_pid"].is_u64());
        let now = service(&home);
        let (child, tray) = (pid_of(&now["pid"]), pid_of(&now["tray_pid"]));
        let heard = home.root().join("fake-service.heard");
        eventually("the child heard it started", || {
            lines(&heard)
                .iter()
                .any(|line| line == &format!("{{\"tray_started\":{{\"pid\":{tray}}}}}"))
        });
        let noted = home.root().join("fake-tray.pid");
        eventually("the tray noted its pid", || noted.exists());
        assert_eq!(lines(&noted), [tray.to_string()], "one tray");

        home.stop();
        assert!(!alive(tray) && !alive(child), "something outlived the stop");
        assert_eq!(
            lines(&home.root().join("fake-service.order")),
            [format!("tray {tray}"), format!("service {child}")],
            "the tray ends first, then the child"
        );
    }

    #[test]
    fn a_tray_that_ends_is_said_to_the_child() {
        let home = TestHome::new().with_rlx(fake_service("runs"));
        std::fs::write(home.root().join("fake-service-wants-tray"), "").unwrap();
        home.start_with(&["--service"]);
        eventually("the tray runs", || service(&home)["tray_pid"].is_u64());
        let tray = pid_of(&service(&home)["tray_pid"]);
        kill_hard(tray);
        let heard = home.root().join("fake-service.heard");
        eventually("the child heard it ended", || {
            lines(&heard)
                .iter()
                .any(|line| line.starts_with("{\"tray_ended\":{\"code\":null,\"said\":\"signal: 9"))
        });
        assert!(service(&home)["tray_pid"].is_null(), "{}", service(&home));
    }

    #[test]
    fn killing_rlxd_leaves_no_service_child_or_tray_behind() {
        let home = TestHome::new().with_rlx(fake_service("runs"));
        std::fs::write(home.root().join("fake-service-wants-tray"), "").unwrap();
        let started = home.start_with(&["--service"]);
        eventually("the tray runs", || service(&home)["tray_pid"].is_u64());
        let now = service(&home);
        let (child, tray) = (pid_of(&now["pid"]), pid_of(&now["tray_pid"]));

        kill_hard(pid_of(&started["pid"]));
        eventually("the child and the tray end with rlxd", || {
            !alive(child) && !alive(tray)
        });
        home.wait_until_gone();
    }
}

#[cfg(windows)]
#[test]
fn on_native_windows_the_service_is_unsupported_and_nothing_starts() {
    let home = TestHome::new();
    home.start();
    let asked = home.rlxd(&["call", "service.start"]);
    let data = asked.data();
    assert_eq!(data["wanted"], false, "{asked:?}");
    assert_eq!(data["error"]["code"], "service_unsupported", "{asked:?}");
    assert!(data["pid"].is_null(), "{asked:?}");
    assert_eq!(
        home.status()["service"],
        data,
        "status.service says the same"
    );
}

/// On every OS: an rlxd not asked runs no service, and says so.
#[test]
fn an_rlxd_not_asked_says_the_service_is_not_wanted() {
    let home = TestHome::new();
    home.start();
    let service = home.status()["service"].clone();
    assert_eq!(service["wanted"], false, "{service}");
    assert!(service["pid"].is_null(), "{service}");
}
