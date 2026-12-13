//! Start at login (#19, SP2; handoff addendum 7.2): `rlxd autostart on|off` runs rlx's own
//! `service install --no-linger` and `uninstall`, then says `status.autostart`, `{choice,
//! registered}`, as `rlx --json service reconcile` reads it; a failure is `autostart_failed`,
//! in rlx's words. rlxd's settings hold no start-at-login key of any spelling. `rlxd serve
//! --at-login` says so in `status.service.at_login`.
//!
//! rlx here is `tests/fixtures/fake-service/autostart` (and `runs`, for the service's child),
//! POSIX scripts: native Windows runs no rlx service in this release.

#![cfg(unix)]

mod common;

use std::path::{Path, PathBuf};
use std::process::Stdio;

use common::{TestHome, eventually, workspace};
use serde_json::{Value, json};

fn fake_service(scenario: &str) -> PathBuf {
    workspace()
        .join("tests")
        .join("fixtures")
        .join("fake-service")
        .join(scenario)
}

fn calls(home: &TestHome) -> Vec<String> {
    std::fs::read_to_string(home.root().join("fake-autostart.calls"))
        .unwrap_or_default()
        .lines()
        .map(str::to_owned)
        .collect()
}

fn read(path: &Path) -> String {
    std::fs::read_to_string(path).unwrap_or_default()
}

#[test]
fn autostart_runs_rlxs_install_and_uninstall_and_says_start_at_login_with_no_rlxd() {
    let home = TestHome::new().with_rlx(fake_service("autostart"));

    let on = home.rlxd(&["autostart", "on"]);
    assert_eq!(on.code(), Some(0), "{on:?}");
    assert_eq!(on.data(), json!({"choice": true, "registered": true}));
    let off = home.rlxd(&["autostart", "off"]);
    assert_eq!(off.code(), Some(0), "{off:?}");
    assert_eq!(off.data(), json!({"choice": false, "registered": false}));

    assert_eq!(
        calls(&home),
        [
            "--json service install --no-linger",
            "--json service reconcile",
            "--json service uninstall",
            "--json service reconcile",
        ],
        "linger never asked for: the person's call"
    );
}

#[test]
fn with_rlxd_running_autostart_is_what_its_status_says_and_no_setting_is_written() {
    let home = TestHome::new().with_rlx(fake_service("autostart"));
    home.start();
    assert!(home.status()["autostart"].is_null(), "unread until asked");

    let off = home.rlxd(&["autostart", "off"]);
    assert_eq!(
        off.data(),
        json!({"choice": false, "registered": false}),
        "{off:?}"
    );
    assert_eq!(
        home.status()["autostart"],
        json!({"choice": false, "registered": false})
    );
    home.rlxd(&["autostart", "on"]);
    let refreshed = home.rlxd(&["call", "autostart.refresh"]);
    assert_eq!(
        refreshed.data(),
        json!({"choice": true, "registered": true})
    );
    assert_eq!(
        home.status()["autostart"],
        json!({"choice": true, "registered": true})
    );

    let listed = home.rlxd(&["call", "settings.list"]).data();
    assert_eq!(
        listed["settings"],
        json!([]),
        "rlxd's settings stay out of it: {listed}"
    );
}

/// The app shows it: start at login is off, and rlxd runs on, as an agent may be in it.
#[test]
fn turning_it_off_says_what_keeps_rlxd_with_one_running_and_with_none() {
    let home = TestHome::new().with_rlx(fake_service("autostart"));
    std::fs::write(home.root().join("fake-autostart-busy"), "").unwrap();
    let want = json!({
        "choice": false, "registered": false,
        "said": "rlxd holds 1 live PTY, so it runs on",
    });
    assert_eq!(home.rlxd(&["autostart", "off"]).data(), want);
    home.start();
    assert_eq!(home.rlxd(&["autostart", "off"]).data(), want);
}

#[test]
fn a_failed_install_is_autostart_failed_in_rlxs_own_words() {
    let home = TestHome::new().with_rlx(fake_service("autostart"));
    std::fs::write(home.root().join("fake-autostart-fails"), "").unwrap();
    let run = home.rlxd(&["autostart", "on"]);
    assert_eq!(run.code(), Some(1), "{run:?}");
    assert_eq!(run.error_code(), "autostart_failed");
    assert_eq!(
        run.json()["error"]["message"],
        "no installed rlx to run: install rlx"
    );
    assert_eq!(
        calls(&home),
        ["--json service install --no-linger"],
        "nothing read after"
    );
}

#[test]
fn rlxds_settings_hold_no_start_at_login_key_of_any_spelling() {
    let home = TestHome::new().with_rlx(fake_service("autostart"));
    home.start();
    for key in [
        "start_at_login",
        "autostart",
        "service.start_at_login",
        "service.autostart",
        "app.autostart.on",
        "routing.start_at_login",
    ] {
        let params = json!({"key": key, "value": true}).to_string();
        let set = home.rlxd(&["call", "settings.set", &params]);
        assert_eq!(set.error_code(), "unknown_setting", "{key}: {set:?}");
    }
    // A first set writes settings.json; it names none of them.
    let theme = json!({"key": "theme", "value": "dusk"}).to_string();
    home.rlxd(&["call", "settings.set", &theme]);
    home.rlxd(&["autostart", "on"]);
    let file = read(&home.root().join("rlxd").join("settings.json"));
    assert!(file.contains("dusk"), "{file}");
    assert!(
        !file.contains("start_at_login") && !file.contains("autostart"),
        "{file}"
    );
}

#[test]
fn the_service_tells_rlxd_start_at_login_as_it_starts() {
    let home = TestHome::new().with_rlx(fake_service("runs"));
    home.start_with(&["--service"]);
    eventually("status.autostart, from the service's child", || {
        home.status()["autostart"] == json!({"choice": true, "registered": true})
    });
    assert!(
        home.status()["service"].get("at_login").is_none(),
        "not started at login"
    );
}

/// Native Windows' rlxd has no child to read it, so it reads it as it starts, by itself
/// (#19, SP3): the OS's removal of the task is then written off with nobody asking.
#[test]
fn an_rlxd_with_no_service_child_reads_start_at_login_itself_as_it_starts() {
    let home = TestHome::new()
        .with_rlx(fake_service("autostart"))
        .with_env("RLXD_TEST_READS_AUTOSTART", "1");
    home.start();
    eventually("status.autostart, read by rlxd", || {
        !home.status()["autostart"].is_null()
    });
    assert_eq!(
        calls(&home),
        ["--json service reconcile"],
        "read once, as it starts"
    );
}

#[test]
fn an_rlxd_the_os_started_at_login_says_so() {
    let home = TestHome::new().with_rlx(fake_service("runs"));
    let mut serving = home
        .command(&["serve", "--at-login"])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    eventually("it serves, the service with it", || {
        let status = home.rlxd(&["status", "--json"]);
        status.code() == Some(0) && status.json()["data"]["service"]["pid"].is_u64()
    });
    let service: Value = home.status()["service"].clone();
    assert_eq!(service["at_login"], true, "{service}");
    assert_eq!(service["wanted"], true, "{service}");

    // A second start at login, as the OS might make, is no failure.
    let again = home.rlxd(&["serve", "--at-login"]);
    assert_eq!(again.code(), Some(0), "{again:?}");

    home.stop();
    let ended = serving.wait().unwrap();
    assert!(ended.success(), "{ended}");
}
