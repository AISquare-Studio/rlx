//! Claude Code's auto-memory off for rlxd's runs (#68; the hub's ruling of 2026-11-30, the
//! owner may veto). Each run rlxd starts gets `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` unless
//! its space keeps Claude Code's memory (`policy.claude_memory`, gate-only); each start
//! records which, durably; and `space.erase` leaves out `memory` only when every start of
//! every run had it off, on a build the evidence proves the switch for, and no memory of
//! the space is there.
//!
//! fake-claude plays Claude Code's gated write: a turn adds to
//! `<config>/projects/<folder>/memory/MEMORY.md` unless the switch is set
//! (`FAKE_CLAUDE_WRITE_MEMORY_ANYWAY`: a writer the gate misses).
//!
//! And the hub's per-run observation: each start's memory folder, read before its spawn and
//! once it ended, must vouch for it and read the same, with no other Claude Code writing in
//! the space's project folder meanwhile.

mod common;

use std::path::{Path, PathBuf};

use common::runs::{fixture_log, gated_start, home_with, proven_fake, run_id, start};
use common::{TestHome, assert_valid};
use serde_json::{Value, json};

/// A version fake-claude claims, which the test-only rows below prove.
const SCENARIO: &str = "persist@2_1_332";

/// `erase`'s reply when only Claude Code's memory is not vouched for.
fn memory_named() -> Value {
    json!({"complete": false, "storage_backend_unverified": ["memory"]})
}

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
    home_and(memory_proven, &[])
}

/// [`home`], and fake-claude's or rlxd's test variables `more`.
fn home_and(memory_proven: bool, more: &[(&str, &str)]) -> TestHome {
    let backend = proven_fake(&["2.1.332"]);
    let mut envs = vec![("RLXD_TEST_PROVEN_BINARIES", backend.as_str())];
    if memory_proven {
        envs.push(("RLXD_TEST_MEMORY_PROVEN", backend.as_str()));
    }
    envs.extend_from_slice(more);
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
    let record = record_of(&home, &r);
    let start = &record["claude_binaries"][0];
    assert_eq!(start["memory"], "on");
    // Its readings: none before, its own after.
    assert_eq!(start["memory_before"]["state"], "absent", "{record:#}");
    assert_eq!(start["memory_after"]["state"], "listed", "{record:#}");
    assert_eq!(start["memory_after"]["entries"], 1, "{record:#}");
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

/// The space `space`'s memory folder in `home`'s config, for `space.ensure`'s path.
fn memory_of(home: &TestHome, space: &str) -> PathBuf {
    let path = call(home, "space.ensure", &json!({"name": space}))["path"]
        .as_str()
        .unwrap()
        .to_owned();
    memory_folder(&config(home), &path)
}

#[test]
fn an_off_run_reads_the_spaces_memory_the_same_before_and_after() {
    let home = home(true);
    let (first, memory) = run_in(&home, "default");
    let record = record_of(&home, &first);
    let start = &record["claude_binaries"][0];
    assert_eq!(start["memory_before"]["state"], "absent", "{record:#}");
    assert_eq!(start["memory_before"], start["memory_after"], "{record:#}");
    assert_eq!(start["other_session"], false, "{record:#}");
    // Memory already there, which the run leaves as it is: listed, and the same. The first
    // run's transcript, written just before, is a run rlxd saw end: no other session.
    std::fs::create_dir_all(memory.join("topics")).unwrap();
    std::fs::write(memory.join("MEMORY.md"), "mine").unwrap();
    std::fs::write(memory.join("topics").join("a.md"), "a").unwrap();
    let (second, _) = run_in(&home, "default");
    let record = record_of(&home, &second);
    let start = &record["claude_binaries"][0];
    assert_eq!(start["memory_before"]["state"], "listed", "{record:#}");
    assert_eq!(start["memory_before"]["entries"], 3, "{record:#}");
    assert_eq!(start["memory_before"]["bytes"], 5, "{record:#}");
    assert_eq!(start["memory_before"], start["memory_after"], "{record:#}");
    assert_eq!(start["other_session"], false, "{record:#}");
    // The user's memory goes, by the user: the erase is complete.
    std::fs::remove_dir_all(&memory).unwrap();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(erased["extra"], json!({"complete": true}), "{erased:#}");
}

#[test]
fn a_write_the_switch_misses_is_seen_and_keeps_memory_named() {
    // A build whose gate misses a writer, on a row that says it doesn't: the readings
    // catch it, and the folder gone by erase time changes nothing.
    let home = home_and(true, &[("FAKE_CLAUDE_WRITE_MEMORY_ANYWAY", "1")]);
    let (r, memory) = run_in(&home, "default");
    assert!(
        memory.join("MEMORY.md").exists(),
        "the writer the gate missed"
    );
    let record = record_of(&home, &r);
    let start = &record["claude_binaries"][0];
    assert_eq!(start["memory"], OFF, "{record:#}");
    assert_eq!(start["memory_before"]["state"], "absent", "{record:#}");
    assert_eq!(start["memory_after"]["state"], "listed", "{record:#}");
    std::fs::remove_dir_all(&memory).unwrap();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(erased["extra"], memory_named(), "{erased:#}");
}

#[test]
fn another_session_writing_in_the_project_folder_while_a_start_ran_keeps_memory_named() {
    let home = home_and(true, &[("RLXD_TEST_HOLD_SPAWN", "default:3000")]);
    let memory = memory_of(&home, "default");
    let r = run_id();
    let params = json!({"kind": "task", "prompt": "hi", "mount": {"kind": "no_tools"},
        "space": "default", "persist_session": true});
    start(&home, &params, &r);
    let mark = home.root().join("rlxd").join("test-spawn-held");
    common::eventually_or("the start is held", || mark.exists(), || home.log());
    // An interactive Claude Code in the space, say, writes its transcript.
    let project = memory.parent().unwrap();
    std::fs::create_dir_all(project).unwrap();
    std::fs::write(project.join("another-session.jsonl"), "{}\n").unwrap();
    let ended = || {
        let got = home.rlxd(&["call", "run.get", &json!({"run_id": r}).to_string()]);
        ["done", "failed"].contains(&got.data()["state"].as_str().unwrap_or_default())
    };
    common::eventually_or("the run ends", ended, || home.log());
    let record = record_of(&home, &r);
    let start = &record["claude_binaries"][0];
    assert_eq!(start["memory_before"], start["memory_after"], "{record:#}");
    assert_eq!(start["other_session"], true, "{record:#}");
    std::fs::remove_file(project.join("another-session.jsonl")).unwrap();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(erased["extra"], memory_named(), "{erased:#}");
}

#[test]
fn a_memory_folder_over_the_cap_vouches_for_nothing() {
    let home = home(true);
    let memory = memory_of(&home, "default");
    std::fs::create_dir_all(&memory).unwrap();
    for n in 0..=256 {
        std::fs::write(memory.join(format!("{n}.md")), "").unwrap();
    }
    let (r, _) = run_in(&home, "default");
    let record = record_of(&home, &r);
    let start = &record["claude_binaries"][0];
    assert_eq!(start["memory_before"]["state"], "over_cap", "{record:#}");
    assert_eq!(start["memory_before"], start["memory_after"], "{record:#}");
    std::fs::remove_dir_all(&memory).unwrap();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(erased["extra"], memory_named(), "{erased:#}");
}

#[test]
fn a_start_rlxd_never_saw_end_keeps_memory_named() {
    // rlxd is killed while Claude Code is slow to start: the start has its reading
    // before, durably, and none after.
    let home = home_and(true, &[("FAKE_CLAUDE_INIT_DELAY_MS", "60000")]);
    memory_of(&home, "default");
    let r = run_id();
    let params = json!({"kind": "task", "prompt": "hi", "mount": {"kind": "no_tools"},
        "space": "default", "persist_session": true});
    start(&home, &params, &r);
    let path = home
        .root()
        .join("rlxd")
        .join("runs")
        .join(&r)
        .join("run.json");
    let read = || {
        std::fs::read_to_string(&path)
            .ok()
            .and_then(|text| serde_json::from_str::<Value>(&text).ok())
    };
    common::eventually_or(
        "the start's reading before is kept",
        || read().is_some_and(|record| record["claude_binaries"][0]["memory_before"].is_object()),
        || format!("{:#?}\n{}", read(), home.log()),
    );
    let pid = home.status()["pid"].as_u64().unwrap();
    common::kill_hard(pid);
    common::eventually("rlxd is gone", || {
        home.rlxd(&["call", "status"]).code() == Some(3)
    });
    home.start_dev();
    let state = || {
        let got = home.rlxd(&["call", "run.get", &json!({"run_id": r}).to_string()]);
        got.data()["state"].as_str().unwrap_or_default().to_owned()
    };
    common::eventually_or(
        "the run is no longer live",
        || !["queued", "running"].contains(&state().as_str()),
        || format!("state {:?}\n{}", state(), home.log()),
    );
    let record = record_of(&home, &r);
    let start = &record["claude_binaries"][0];
    assert!(start["memory_before"].is_object(), "{record:#}");
    assert!(start.get("memory_after").is_none(), "{record:#}");
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    let named = erased["extra"]["storage_backend_unverified"]
        .as_array()
        .unwrap();
    assert!(named.contains(&json!("memory")), "{erased:#}");
}

/// The settings file rlxd gave start `n` of the fixture log: its `--settings`, as JSON.
fn settings_of(home: &TestHome, n: usize) -> Value {
    let log = fixture_log(home);
    let argv: Vec<String> = log["starts"][n]["argv"]
        .as_array()
        .unwrap()
        .iter()
        .map(|a| a.as_str().unwrap().to_owned())
        .collect();
    let at = argv
        .iter()
        .position(|a| a == "--settings")
        .expect("--settings");
    serde_json::from_str(&std::fs::read_to_string(&argv[at + 1]).unwrap()).unwrap()
}

#[test]
fn rlxds_own_settings_carry_the_switch_and_a_kept_space_gets_none() {
    // The tester's B1 on #718: the --settings layer is applied after the space's project
    // settings and the legacy .claude.json env, so the switch is there too.
    let home = home(true);
    keep_memory_in(&home, &["kept"]);
    run_in(&home, "default");
    run_in(&home, "kept");
    let off = settings_of(&home, 0);
    assert_eq!(
        off["env"],
        json!({"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}),
        "{off:#}"
    );
    assert!(
        off["hooks"]["PreToolUse"].is_array(),
        "its hook stays: {off:#}"
    );
    let kept = settings_of(&home, 1);
    assert!(kept.get("env").is_none(), "{kept:#}");
}

/// The space `space`'s folder, made.
fn space_path(home: &TestHome, space: &str) -> PathBuf {
    PathBuf::from(
        call(home, "space.ensure", &json!({"name": space}))["path"]
            .as_str()
            .unwrap(),
    )
}

/// What a case writes into a home and its space before a run.
type Write = dyn Fn(&TestHome, &Path);

#[test]
fn a_settings_source_naming_memory_vouches_for_nothing() {
    // B1 and B2: the space's project settings (which -p loads) set a memory variable or
    // move memory, or the legacy .claude.json env names one: whatever rlxd set, nothing
    // is vouched for, and the erase names memory.
    let cases: [(&str, &Write); 5] = [
        (
            "an env memory variable in the project settings",
            &|_, space| {
                let dir = space.join(".claude");
                std::fs::create_dir_all(&dir).unwrap();
                std::fs::write(
                    dir.join("settings.json"),
                    r#"{"env": {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "0"}}"#,
                )
                .unwrap();
            },
        ),
        (
            "autoMemoryDirectory in the project settings",
            &|_, space| {
                let dir = space.join(".claude");
                std::fs::create_dir_all(&dir).unwrap();
                std::fs::write(
                    dir.join("settings.json"),
                    r#"{"autoMemoryDirectory": "/m"}"#,
                )
                .unwrap();
            },
        ),
        ("the legacy .claude.json env", &|home, _| {
            std::fs::write(
                config(home).join(".claude.json"),
                r#"{"env": {"CLAUDE_MEMORY_STORES": "team"}}"#,
            )
            .unwrap();
        }),
        (
            "the legacy .config.json env, which 2.1.332 takes first (N8)",
            &|home, _| {
                std::fs::write(
                    config(home).join(".config.json"),
                    r#"{"env": {"CLAUDE_COWORK_MEMORY_PATH_OVERRIDE": "/tmp/x"}}"#,
                )
                .unwrap();
            },
        ),
        ("a managed source", &|home, _| {
            let managed = home.root().join("managed");
            std::fs::create_dir_all(&managed).unwrap();
            std::fs::write(
                managed.join("managed-settings.json"),
                r#"{"env": {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "0"}}"#,
            )
            .unwrap();
        }),
    ];
    for (what, write) in cases {
        let home = home(true);
        let space = space_path(&home, "default");
        write(&home, &space);
        let (r, _) = run_in(&home, "default");
        let record = record_of(&home, &r);
        let start = &record["claude_binaries"][0];
        assert_eq!(
            start["memory_before"]["state"], "settings",
            "{what}: {record:#}"
        );
        let erased = call(&home, "space.erase", &json!({"name": "default"}));
        assert_eq!(erased["extra"], memory_named(), "{what}: {erased:#}");
    }
}

#[test]
fn a_space_in_a_git_work_tree_vouches_for_nothing() {
    // B3: Claude Code keys its memory on the repository's root, which rlxd does not compute.
    let home = home(true);
    let space = space_path(&home, "default");
    std::fs::create_dir_all(space.join(".git")).unwrap();
    let (r, _) = run_in(&home, "default");
    let record = record_of(&home, &r);
    assert_eq!(
        record["claude_binaries"][0]["memory_before"]["state"], "git",
        "{record:#}"
    );
    std::fs::remove_dir_all(space.join(".git")).unwrap();
    std::fs::write(space.join(".git"), "gitdir: /elsewhere").unwrap();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(erased["extra"], memory_named(), "{erased:#}");
}

#[test]
fn another_sessions_subagent_transcript_written_while_a_start_ran_keeps_memory_named() {
    // The tester's m1 on #718: below the project folder too.
    let home = home_and(true, &[("RLXD_TEST_HOLD_SPAWN", "default:3000")]);
    let memory = memory_of(&home, "default");
    let subagents = memory.parent().unwrap().join("another").join("subagents");
    std::fs::create_dir_all(&subagents).unwrap();
    std::fs::write(subagents.join("agent-1.jsonl"), "{}\n").unwrap();
    // Older than the start's 2 s slack, so only the listing below the project folder can
    // see the write that follows: the session's folder itself does not change.
    std::thread::sleep(std::time::Duration::from_millis(2500));
    let r = run_id();
    let params = json!({"kind": "task", "prompt": "hi", "mount": {"kind": "no_tools"},
        "space": "default", "persist_session": true});
    start(&home, &params, &r);
    let mark = home.root().join("rlxd").join("test-spawn-held");
    common::eventually_or("the start is held", || mark.exists(), || home.log());
    let mut file = std::fs::OpenOptions::new()
        .append(true)
        .open(subagents.join("agent-1.jsonl"))
        .unwrap();
    std::io::Write::write_all(&mut file, b"{}\n").unwrap();
    drop(file);
    let ended = || {
        let got = home.rlxd(&["call", "run.get", &json!({"run_id": r}).to_string()]);
        ["done", "failed"].contains(&got.data()["state"].as_str().unwrap_or_default())
    };
    common::eventually_or("the run ends", ended, || home.log());
    let record = record_of(&home, &r);
    assert_eq!(
        record["claude_binaries"][0]["other_session"], true,
        "{record:#}"
    );
}

#[test]
fn a_run_in_flight_in_the_space_is_another_session_however_still_its_files() {
    // The tester's m2 on #718 (their mutant J): a run that is live as another starts is
    // never taken for one rlxd saw end, so its fresh transcript counts though it does not
    // change while the other runs.
    let home = home_and(true, &[("RLXD_TEST_HOLD_SPAWN", "default:3000")]);
    let memory = memory_of(&home, "default");
    let project = memory.parent().unwrap().to_path_buf();
    let mark = home.root().join("rlxd").join("test-spawn-held");
    let first = run_id();
    // Its session is not persisted, so fake-claude writes nothing there: the test does.
    let quiet = json!({"kind": "task", "prompt": "hi", "mount": {"kind": "no_tools"},
        "space": "default", "persist_session": false});
    start(&home, &quiet, &first);
    common::eventually_or("the first start is held", || mark.exists(), || home.log());
    std::fs::create_dir_all(&project).unwrap();
    std::fs::write(project.join(format!("{first}.jsonl")), "{}\n").unwrap();
    let second = run_id();
    start(&home, &quiet, &second);
    for r in [&first, &second] {
        let ended = || {
            let got = home.rlxd(&["call", "run.get", &json!({"run_id": r}).to_string()]);
            ["done", "failed"].contains(&got.data()["state"].as_str().unwrap_or_default())
        };
        common::eventually_or("the run ends", ended, || home.log());
    }
    let record = record_of(&home, &second);
    assert_eq!(
        record["claude_binaries"][0]["other_session"], true,
        "{record:#}"
    );
}
