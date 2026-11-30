//! Claude Code's auto-memory off for rlxd's runs (#68; the hub's ruling of 2026-11-30, the
//! owner may veto). Each run rlxd starts gets `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` unless
//! its space keeps Claude Code's memory (`policy.claude_memory`, gate-only); each start
//! records which, durably; and `space.erase` leaves out `memory` only when every start of
//! every run had it off, on a build the evidence proves the switch for, and no memory of
//! the space is there.
//!
//! fake-claude plays Claude Code's gated write: a turn adds to
//! `<config>/projects/<folder>/memory/MEMORY.md` unless the switch is set.

mod common;

use std::path::{Path, PathBuf};

use common::runs::{fixture_log, gated_start, home_with, proven_fake};
use common::{TestHome, assert_valid};
use serde_json::{Value, json};

/// A version fake-claude claims, which the test-only rows below prove.
const SCENARIO: &str = "persist@2_1_332";

fn call(home: &TestHome, method: &str, params: &Value) -> Value {
    let run = home.rlxd(&["call", method, &params.to_string()]);
    assert_eq!(run.code(), Some(0), "{method}: {run:?}");
    run.data()
}

fn config(home: &TestHome) -> PathBuf {
    home.root().join("claude-config")
}

/// A home whose runs run on its `claude-config`, fake-claude's binary proven as a 2.1.332
/// build for the storage backend and, with `memory_proven`, for the memory switch too
/// (test-only rows).
fn home(memory_proven: bool) -> TestHome {
    let backend = proven_fake(&["2.1.332"]);
    let mut envs = vec![("RLXD_TEST_PROVEN_BINARIES", backend.as_str())];
    if memory_proven {
        envs.push(("RLXD_TEST_MEMORY_PROVEN", backend.as_str()));
    }
    let home = home_with(SCENARIO, &envs);
    std::fs::create_dir_all(config(&home)).unwrap();
    let change = json!({"CLAUDE_CONFIG_DIR": config(&home)});
    let set = home.rlxd(&["call", "--as-app", "env.set", &change.to_string()]);
    assert_eq!(set.code(), Some(0), "{set:?}");
    home
}

/// A finished run in `space`: its id, and the space's memory folder in the config.
fn run_in(home: &TestHome, space: &str) -> (String, PathBuf) {
    let path = call(home, "space.ensure", &json!({"name": space}))["path"]
        .as_str()
        .unwrap()
        .to_owned();
    let params = json!({"kind": "task", "prompt": "hi", "mount": {"kind": "no_tools"},
        "space": space, "persist_session": true});
    let (r, _) = gated_start(home, &params, 60).wait();
    (r, memory_folder(&config(home), &path))
}

/// The space's memory folder in the config directory `c`, as Claude Code names it.
fn memory_folder(c: &Path, space: &str) -> PathBuf {
    let folder: String = space
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() { c } else { '-' })
        .collect();
    c.join("projects").join(folder).join("memory")
}

fn record_of(home: &TestHome, id: &str) -> Value {
    let path = home
        .root()
        .join("rlxd")
        .join("runs")
        .join(id)
        .join("run.json");
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

/// Sets `policy.claude_memory` as the app, a paired device.
fn keep_memory_in(home: &TestHome, spaces: &[&str]) {
    let spaces: serde_json::Map<String, Value> = spaces
        .iter()
        .map(|space| ((*space).to_owned(), json!("on")))
        .collect();
    let params = json!({"key": "policy.claude_memory", "value": {"spaces": spaces}});
    let set = home.rlxd(&["call", "--as-app", "settings.set", &params.to_string()]);
    assert_eq!(set.code(), Some(0), "{set:?}");
}

const OFF: &str = "off: CLAUDE_CODE_DISABLE_AUTO_MEMORY=1";

#[test]
fn a_run_gets_the_switch_writes_no_memory_and_records_it_off() {
    let home = home(false);
    let (r, memory) = run_in(&home, "default");
    let log = fixture_log(&home);
    let start = &log["starts"][0];
    assert_eq!(
        start["env"]["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1",
        "{log:#}"
    );
    // No other of Claude Code's memory variables reaches a run: rlxd's env is an
    // allowlist (the hosted memory server's CLAUDE_CODE_POST_TURN_MEMORY above all).
    let names: Vec<&str> = start["env_names"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(Value::as_str)
        .filter(|name| name.contains("MEMORY"))
        .collect();
    assert_eq!(names, ["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "{log:#}");
    assert!(!memory.exists(), "{} was written", memory.display());
    let record = record_of(&home, &r);
    assert_eq!(record["claude_binaries"][0]["memory"], OFF, "{record:#}");
}

#[test]
fn a_space_that_keeps_claude_codes_memory_gets_no_switch_and_erase_names_it() {
    let home = home(true);
    keep_memory_in(&home, &["kept"]);
    let (r, memory) = run_in(&home, "kept");
    let log = fixture_log(&home);
    assert!(
        log["starts"][0]["env"]
            .get("CLAUDE_CODE_DISABLE_AUTO_MEMORY")
            .is_none(),
        "{log:#}"
    );
    assert!(memory.join("MEMORY.md").exists(), "the fake's memory");
    assert_eq!(record_of(&home, &r)["claude_binaries"][0]["memory"], "on");
    let erased = call(&home, "space.erase", &json!({"name": "kept"}));
    assert_valid("space-erase-reply.json", &erased);
    assert_eq!(
        erased["extra"],
        json!({"complete": false, "storage_backend_unverified": ["memory"]}),
        "{erased:#}"
    );
    // Another space, not named, keeps its runs' memory off.
    let (_, other) = run_in(&home, "other");
    assert!(!other.exists());
}

#[test]
fn off_runs_on_builds_proven_for_the_switch_erase_completely() {
    let home = home(true);
    run_in(&home, "default");
    run_in(&home, "default");
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_valid("space-erase-reply.json", &erased);
    assert_eq!(erased["extra"], json!({"complete": true}), "{erased:#}");
}

#[test]
fn a_build_not_proven_for_the_switch_keeps_memory_named() {
    // The storage backend proven, the memory switch not: memory stays named.
    let home = home(false);
    run_in(&home, "default");
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(
        erased["extra"],
        json!({"complete": false, "storage_backend_unverified": ["memory"]}),
        "{erased:#}"
    );
}

#[test]
fn one_start_that_kept_memory_on_keeps_it_named_for_the_space() {
    // A run that started while the space kept memory, then the space turned it off.
    let home = home(true);
    keep_memory_in(&home, &["default"]);
    run_in(&home, "default");
    keep_memory_in(&home, &[]);
    let (_, memory) = run_in(&home, "default");
    // The first run's memory is there: remove it, so the record alone decides.
    std::fs::remove_dir_all(&memory).unwrap();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        json!(["memory"]),
        "{erased:#}"
    );
}

#[test]
fn memory_already_there_keeps_it_named_and_is_never_removed() {
    let home = home(true);
    let (_, memory) = run_in(&home, "default");
    // The user's own session in that folder, say.
    std::fs::create_dir_all(&memory).unwrap();
    std::fs::write(memory.join("MEMORY.md"), "mine").unwrap();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        json!(["memory"]),
        "{erased:#}"
    );
    assert_eq!(
        std::fs::read_to_string(memory.join("MEMORY.md")).unwrap(),
        "mine"
    );
}

#[test]
fn a_memory_directory_setting_keeps_it_named() {
    // autoMemoryDirectory moves memory out of the project's folder: rlxd does not follow it.
    let home = home(true);
    run_in(&home, "default");
    std::fs::write(
        config(&home).join("settings.json"),
        r#"{"autoMemoryDirectory": "~/elsewhere"}"#,
    )
    .unwrap();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        json!(["memory"]),
        "{erased:#}"
    );
}

#[test]
fn a_record_from_before_the_memory_field_keeps_it_named() {
    let home = home(true);
    let (r, _) = run_in(&home, "default");
    home.stop();
    let path = home
        .root()
        .join("rlxd")
        .join("runs")
        .join(&r)
        .join("run.json");
    let mut record: Value = serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
    record["claude_binaries"][0]
        .as_object_mut()
        .unwrap()
        .remove("memory");
    std::fs::write(&path, record.to_string()).unwrap();
    home.start_dev();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        json!(["memory"]),
        "{erased:#}"
    );
}

#[test]
fn only_a_paired_app_sets_policy_claude_memory_and_only_its_shape() {
    let home = home(false);
    let value = json!({"key": "policy.claude_memory", "value": {"spaces": {"default": "on"}}});
    let params = value.to_string();
    for role in ["cli", "tui", "remote"] {
        let run = home.rlxd(&["call", "--role", role, "settings.set", &params]);
        assert_eq!(run.error_code(), "not_gate", "{role}: {run:?}");
    }
    for wrong in [
        json!({"spaces": {"default": "yes"}}),
        json!({"spaces": {"": "on"}}),
        json!({"spaces": {"default": "on"}, "later": 1}),
        json!(["default"]),
    ] {
        let params = json!({"key": "policy.claude_memory", "value": wrong}).to_string();
        let run = home.rlxd(&["call", "--as-app", "settings.set", &params]);
        assert_eq!(run.error_code(), "invalid_params", "{wrong}: {run:?}");
    }
    let run = home.rlxd(&["call", "--as-app", "settings.set", &params]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert!(run.data()["by_device"].is_string(), "{run:?}");
}
