//! The privacy-grade `space.erase` (task #50; hub #2519, ruled in #4436, with its three
//! conditions of 2026-11-29): besides each run's transcript, the files Claude Code keeps
//! for that one session, keyed on its session id (the `run_id`), under the config
//! directory the run ran on, and only for a Claude Code version with an evidence row
//! (`erase_layouts.rs`). Every OS rlxd.yml runs.
//!
//! fake-claude claims a version by its name (`persist@2_1_332` claims 2.1.332, which has
//! a row; plain `persist` claims 2.1.314, which has none).
//!
//! Claude Code's storage-v5 backend (task #58): 2.1.332 is read on every platform and
//! builds none, so a space whose runs were all on it is a complete erase; 2.1.318 is read
//! for darwin alone.

mod common;

use std::path::{Path, PathBuf};

use common::runs::{gated_start, home_in, home_with};
use common::{TestHome, assert_valid};
use serde_json::{Value, json};

/// An evidenced version, as fake-claude's name claims it.
const EVIDENCED: &str = "persist@2_1_332";

/// What a reply names when Claude Code's storage backend is not proven for a run: its
/// storage-v5 keys, and its memory.
fn storage() -> Value {
    json!([
        "transcript",
        "fileHistory",
        "task",
        "log",
        "userConfigDir",
        "memory"
    ])
}

/// A space whose runs are all proven to build no storage backend (task #58): only Claude
/// Code's memory, which rlxd leaves, may remain (#5816).
fn memory_only() -> Value {
    json!({"complete": false, "storage_backend_unverified": ["memory"]})
}

/// The record of run `id`.
fn record_of(home: &TestHome, id: &str) -> Value {
    let path = home
        .root()
        .join("rlxd")
        .join("runs")
        .join(id)
        .join("run.json");
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn call(home: &TestHome, method: &str, params: &Value) -> Value {
    let run = home.rlxd(&["call", method, &params.to_string()]);
    assert_eq!(run.code(), Some(0), "{method}: {run:?}");
    run.data()
}

fn config(home: &TestHome) -> PathBuf {
    home.root().join("claude-config")
}

/// The space's project folder in the config directory, as Claude Code names it.
fn project_of(home: &TestHome, space: &str) -> PathBuf {
    project_in(&config(home), space)
}

/// The space's project folder in the config directory `c`.
fn project_in(c: &Path, space: &str) -> PathBuf {
    let folder: String = space
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() { c } else { '-' })
        .collect();
    c.join("projects").join(folder)
}

/// Points the app's `CLAUDE_CONFIG_DIR` at `dir` (`env.set`): the config directory the
/// next runs run on and record. With none named, a run is on the plain `~/.claude` (#48).
fn point_app_at(home: &TestHome, dir: &Path) {
    std::fs::create_dir_all(dir).unwrap();
    let change = json!({"CLAUDE_CONFIG_DIR": dir});
    let set = home.rlxd(&["call", "--as-app", "env.set", &change.to_string()]);
    assert_eq!(set.code(), Some(0), "{set:?}");
}

/// A home playing `scenario`, whose runs run on, and record, its `claude-config`.
fn erase_home(scenario: &str) -> TestHome {
    let home = home_with(scenario, &[]);
    point_app_at(&home, &config(&home));
    home
}

/// [`erase_home`], whose fake-claude binary the evidence holds as a build of 2.1.332 (a
/// test-only row): its runs' binaries are proven, as a real 2.1.332's would be.
fn proven_home(scenario: &str) -> TestHome {
    let rows = common::runs::proven_fake(&["2.1.332"]);
    let home = home_with(scenario, &[("RLXD_TEST_PROVEN_BINARIES", rows.as_str())]);
    point_app_at(&home, &config(&home));
    home
}

/// A finished run in the space `default`, its session kept: its id and the space's path.
/// Its transcript is where the config directory it recorded keeps it, so a check that
/// something is gone there checks a file that was.
fn finished_run(home: &TestHome) -> (String, String) {
    let space = call(home, "space.ensure", &json!({"name": "default"}))["path"]
        .as_str()
        .unwrap()
        .to_owned();
    let params = json!({"kind": "task", "prompt": "hi", "mount": {"kind": "no_tools"},
        "space": "default", "persist_session": true});
    let (r, _) = gated_start(home, &params, 60).wait();
    let record: Value = serde_json::from_str(
        &std::fs::read_to_string(
            home.root()
                .join("rlxd")
                .join("runs")
                .join(&r)
                .join("run.json"),
        )
        .unwrap(),
    )
    .unwrap();
    let recorded = record["home"]
        .as_str()
        .unwrap_or_else(|| panic!("no home: {record}"));
    let transcript = project_in(Path::new(recorded), &space).join(format!("{r}.jsonl"));
    assert!(transcript.exists(), "{}", transcript.display());
    (r, space)
}

/// Lays out, under the config directory, every per-session file the evidence names for
/// session `sid`, as Claude Code writes them: the paths made.
fn plant_session(home: &TestHome, space: &str, sid: &str) -> Vec<PathBuf> {
    plant_in(&config(home), space, sid)
}

/// [`plant_session`] in the config directory `c`.
fn plant_in(c: &Path, space: &str, sid: &str) -> Vec<PathBuf> {
    let project = project_in(c, space);
    let files = [
        c.join("file-history").join(sid).join("3c9f0e1a@v1"),
        c.join("tasks").join(sid).join("1.json"),
        c.join("session-env")
            .join(sid)
            .join("sessionstart-hook-0.sh"),
        c.join("debug").join(format!("{sid}.txt")),
        project.join(sid).join("subagents").join("agent-a1.jsonl"),
        project.join(sid).join("tool-results").join("toolu_1.txt"),
    ];
    for file in &files {
        std::fs::create_dir_all(file.parent().unwrap()).unwrap();
        std::fs::write(file, "x").unwrap();
    }
    files.to_vec()
}

/// What `space.erase` takes for session `sid`: its folders and its debug log.
fn session_paths(home: &TestHome, space: &str, sid: &str) -> Vec<PathBuf> {
    paths_in(&config(home), space, sid)
}

/// [`session_paths`] in the config directory `c`.
fn paths_in(c: &Path, space: &str, sid: &str) -> Vec<PathBuf> {
    vec![
        project_in(c, space).join(sid),
        c.join("file-history").join(sid),
        c.join("tasks").join(sid),
        c.join("session-env").join(sid),
        c.join("debug").join(format!("{sid}.txt")),
    ]
}

fn removed(erased: &Value) -> Vec<String> {
    erased["removed"]
        .as_array()
        .unwrap()
        .iter()
        .map(|p| p.as_str().unwrap().to_owned())
        .collect()
}

/// Whether `removed` names `path`, as rlxd names it (its config directory resolved).
fn names(removed: &[String], path: &Path) -> bool {
    let tail: PathBuf = path
        .iter()
        .rev()
        .take(2)
        .collect::<Vec<_>>()
        .into_iter()
        .rev()
        .collect();
    removed.iter().any(|r| Path::new(r).ends_with(&tail))
}

fn sibling() -> String {
    common::runs::run_id()
}

#[test]
fn an_evidenced_version_erases_its_sessions_files_and_a_siblings_stay() {
    // Acceptance, and the hub's conditions (1) and (3).
    let home = erase_home(EVIDENCED);
    let (r, space) = finished_run(&home);
    let record: Value = serde_json::from_str(
        &std::fs::read_to_string(
            home.root()
                .join("rlxd")
                .join("runs")
                .join(&r)
                .join("run.json"),
        )
        .unwrap(),
    )
    .unwrap();
    assert_eq!(
        record["claude_versions"],
        json!(["2.1.332"]),
        "kept per run"
    );
    let transcript = project_of(&home, &space).join(format!("{r}.jsonl"));
    assert!(transcript.exists(), "{}", transcript.display());
    plant_session(&home, &space, &r);
    // Another session's files, shaped the same, in the same folders: never the run's.
    let other = sibling();
    let theirs = plant_session(&home, &space, &other);
    let their_transcript = project_of(&home, &space).join(format!("{other}.jsonl"));
    std::fs::write(&their_transcript, "{}\n").unwrap();
    // A team's task list, and a todos file, which no evidence row names: they stay.
    let team = config(&home)
        .join("tasks")
        .join("team-alpha")
        .join("1.json");
    let todos = config(&home)
        .join("todos")
        .join(format!("{r}-agent-{r}.json"));
    for file in [&team, &todos] {
        std::fs::create_dir_all(file.parent().unwrap()).unwrap();
        std::fs::write(file, "x").unwrap();
    }

    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_valid("space-erase-reply.json", &erased);
    let gone = removed(&erased);
    assert!(!transcript.exists());
    for path in session_paths(&home, &space, &r) {
        assert!(!path.exists(), "{} stays", path.display());
        assert!(
            names(&gone, &path),
            "{} not in removed: {erased:#}",
            path.display()
        );
    }
    assert!(
        erased["extra"].get("skipped_unverified").is_none(),
        "{erased:#}"
    );
    for file in theirs.iter().chain([&their_transcript, &team, &todos]) {
        assert!(file.exists(), "{} was taken", file.display());
    }
    // The folders themselves stay: only the session's entries in them went.
    for folder in ["file-history", "tasks", "session-env", "debug"] {
        assert!(config(&home).join(folder).is_dir(), "{folder}");
    }
}

#[test]
fn a_version_without_a_row_erases_only_the_transcript_and_says_so() {
    let home = erase_home("persist");
    let (r, space) = finished_run(&home);
    let kept = plant_session(&home, &space, &r);
    let transcript = project_of(&home, &space).join(format!("{r}.jsonl"));
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_valid("space-erase-reply.json", &erased);
    assert!(!transcript.exists(), "the transcript always goes");
    for file in &kept {
        assert!(file.exists(), "{} was taken unverified", file.display());
    }
    assert_eq!(
        erased["extra"]["skipped_unverified"],
        json!([{"run_id": r, "claude_versions": ["2.1.314"]}]),
        "{erased:#}"
    );
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "2.1.314 was never read: {erased:#}"
    );
    assert_eq!(erased["extra"]["complete"], false, "{erased:#}");
}

#[test]
fn a_run_that_recorded_no_version_is_taken_as_on_the_installed_one() {
    // A record from before task #50: the erase asks the installed Claude Code.
    let home = erase_home(EVIDENCED);
    let (r, space) = finished_run(&home);
    plant_session(&home, &space, &r);
    home.stop();
    let path = home
        .root()
        .join("rlxd")
        .join("runs")
        .join(&r)
        .join("run.json");
    let mut record: Value = serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
    record.as_object_mut().unwrap().remove("claude_versions");
    std::fs::write(&path, record.to_string()).unwrap();
    home.start_dev();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    for path in session_paths(&home, &space, &r) {
        assert!(!path.exists(), "{} stays: {erased:#}", path.display());
    }
    assert!(
        erased["extra"].get("skipped_unverified").is_none(),
        "{erased:#}"
    );
    // The hub's third condition on #58: the storage backend is judged on the version the
    // run used, never the installed one, so a run that recorded none keeps the flag.
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "{erased:#}"
    );
    assert_eq!(erased["extra"]["complete"], false, "{erased:#}");
}

/// A link (a junction on Windows) at `link`, to the folder `target`.
fn link_folder(target: &Path, link: &Path) {
    std::fs::create_dir_all(link.parent().unwrap()).unwrap();
    #[cfg(unix)]
    std::os::unix::fs::symlink(target, link).unwrap();
    #[cfg(windows)]
    {
        let made = std::process::Command::new("cmd")
            .args(["/c", "mklink", "/J"])
            .arg(link)
            .arg(target)
            .output()
            .unwrap();
        assert!(made.status.success(), "{made:?}");
    }
}

#[test]
fn a_link_in_a_sessions_place_goes_as_a_link_and_is_never_followed() {
    let home = erase_home(EVIDENCED);
    let (r, space) = finished_run(&home);
    let elsewhere = home.root().join("elsewhere");
    std::fs::create_dir_all(&elsewhere).unwrap();
    std::fs::write(elsewhere.join("keep"), "x").unwrap();
    let link = config(&home).join("file-history").join(&r);
    link_folder(&elsewhere, &link);
    // A link inside a session's folder goes as a link too.
    let inner_target = home.root().join("elsewhere-inner");
    std::fs::create_dir_all(&inner_target).unwrap();
    std::fs::write(inner_target.join("keep"), "x").unwrap();
    let inner = config(&home).join("tasks").join(&r).join("inner");
    link_folder(&inner_target, &inner);
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_valid("space-erase-reply.json", &erased);
    assert!(
        !link.exists() && std::fs::symlink_metadata(&link).is_err(),
        "{erased:#}"
    );
    assert!(!config(&home).join("tasks").join(&r).exists(), "{erased:#}");
    assert!(elsewhere.join("keep").exists(), "the link was not followed");
    assert!(inner_target.join("keep").exists(), "nor the one inside");
    // Both are named in links, as links inside the space are.
    let links: Vec<String> = erased["links"]
        .as_array()
        .unwrap_or_else(|| panic!("no links: {erased:#}"))
        .iter()
        .map(|l| l.as_str().unwrap().to_owned())
        .collect();
    for (at, tail) in [
        (&link, ["file-history", r.as_str()]),
        (&inner, [r.as_str(), "inner"]),
    ] {
        assert!(
            links
                .iter()
                .any(|l| Path::new(l).ends_with(Path::new(tail[0]).join(tail[1]))),
            "{} not in links: {erased:#}",
            at.display()
        );
    }
    let _ = space;
}

#[test]
fn a_link_on_the_way_to_a_sessions_folder_refuses_the_erase_and_removes_nothing() {
    let home = erase_home(EVIDENCED);
    let (r, space) = finished_run(&home);
    // tasks/ itself, swapped for a link out of the config directory.
    let elsewhere = home.root().join("elsewhere-tasks");
    std::fs::create_dir_all(elsewhere.join(&r)).unwrap();
    std::fs::write(elsewhere.join(&r).join("1.json"), "x").unwrap();
    link_folder(&elsewhere, &config(&home).join("tasks"));
    let run = home.rlxd(&["call", "space.erase", r#"{"name":"default"}"#]);
    assert_eq!(run.error_code(), "link_refused", "{run:?}");
    assert!(
        run.json()["error"]["detail"]["paths"]
            .to_string()
            .contains("tasks"),
        "{run:?}"
    );
    assert!(Path::new(&space).exists(), "nothing was removed");
    assert!(
        project_of(&home, &space)
            .join(format!("{r}.jsonl"))
            .exists()
    );
    assert!(elsewhere.join(&r).join("1.json").exists());
}

/// Rewrites run `id`'s recorded Claude Code versions, with rlxd stopped.
fn record_versions(home: &TestHome, id: &str, versions: Value) {
    let path = home
        .root()
        .join("rlxd")
        .join("runs")
        .join(id)
        .join("run.json");
    let mut record: Value = serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
    record["claude_versions"] = versions;
    std::fs::write(&path, record.to_string()).unwrap();
}

#[test]
fn a_space_whose_runs_ran_only_versions_that_build_no_storage_backend_is_a_complete_erase() {
    // Task #58: 2.1.332's every build, on every platform, makes no storage-v5 backend, so
    // its data is all in the files the erase takes, and the erase can say it is complete.
    let home = proven_home(EVIDENCED);
    let (r, space) = finished_run(&home);
    plant_session(&home, &space, &r);
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_valid("space-erase-reply.json", &erased);
    for path in session_paths(&home, &space, &r) {
        assert!(!path.exists(), "{} stays", path.display());
    }
    assert_eq!(erased["extra"], memory_only(), "{erased:#}");
    // A space no run ever ran in leaves nothing of Claude Code's: complete.
    call(&home, "space.ensure", &json!({"name": "empty"}));
    let erased = call(&home, "space.erase", &json!({"name": "empty"}));
    assert_valid("space-erase-reply.json", &erased);
    assert_eq!(erased["extra"], json!({"complete": true}), "{erased:#}");
}

#[test]
fn the_erase_never_claims_to_be_complete_while_claude_codes_storage_is_unverified() {
    // The hub's ruling (b) on #50 (#4875) and its conditions on #58: a run with one attempt
    // on a version not read for every platform of this machine keeps the flag, whatever
    // the files the erase took. 2.1.318 is read for darwin alone.
    let home = proven_home(EVIDENCED);
    let (darwin, space) = finished_run(&home);
    plant_session(&home, &space, &darwin);
    home.stop();
    record_versions(&home, &darwin, json!(["2.1.318", "2.1.332"]));
    home.start_dev();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_valid("space-erase-reply.json", &erased);
    for path in session_paths(&home, &space, &darwin) {
        assert!(
            !path.exists(),
            "{} stays: the file layout is read",
            path.display()
        );
    }
    let extra = &erased["extra"];
    assert!(extra.get("skipped_unverified").is_none(), "{erased:#}");
    if cfg!(target_os = "macos") {
        assert_eq!(extra, &memory_only(), "{erased:#}");
    } else {
        assert_eq!(extra["storage_backend_unverified"], storage(), "{erased:#}");
        assert_eq!(extra["complete"], false, "never a full erase: {erased:#}");
    }

    // One attempt on a version read nowhere keeps it everywhere.
    let (unread, _) = finished_run(&home);
    home.stop();
    record_versions(&home, &unread, json!(["2.1.332", "2.1.333"]));
    home.start_dev();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_valid("space-erase-reply.json", &erased);
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "{erased:#}"
    );
    assert_eq!(erased["extra"]["complete"], false, "{erased:#}");
}

#[test]
fn an_attempt_that_started_claude_code_and_named_no_version_keeps_all_but_its_transcript() {
    // The tester's repro (#5816, blocking 1): a resumed attempt whose Claude Code exits
    // before its init. The run recorded 2.1.332 from its first attempt alone, but its
    // second started a Claude Code whose version no one knows.
    let home = common::runs::home_with_scenario_file_in(TestHome::new(), EVIDENCED, &[]);
    std::fs::write(home.root().join("scenario"), "persist").unwrap();
    point_app_at(&home, &config(&home));
    let (r, space) = finished_run(&home);
    let kept = plant_session(&home, &space, &r);
    std::fs::write(home.root().join("scenario"), "tester-no-such-scenario").unwrap();
    let events = common::runs::resumed(&home, &r, "go on", 60);
    assert!(
        events.iter().any(|e| e["type"] == "run.failed"),
        "{events:#?}"
    );
    let record = record_of(&home, &r);
    assert_eq!(record["claude_versions"], json!(["2.1.332"]), "{record:#}");
    assert_eq!(record["unversioned_starts"], 1, "{record:#}");
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_valid("space-erase-reply.json", &erased);
    for file in &kept {
        assert!(file.exists(), "{} was taken: {erased:#}", file.display());
    }
    assert_eq!(
        erased["extra"]["skipped_unverified"],
        json!([{"run_id": r, "claude_versions": ["2.1.332"]}]),
        "{erased:#}"
    );
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "{erased:#}"
    );
    assert_eq!(erased["extra"]["complete"], false, "{erased:#}");
}

#[test]
fn a_record_from_before_the_start_count_keeps_the_flag() {
    // A record without unversioned_starts can't tell whether a start named no version: its
    // recorded versions still say which files go, but the storage backend is not proven.
    let home = proven_home(EVIDENCED);
    let (r, space) = finished_run(&home);
    plant_session(&home, &space, &r);
    home.stop();
    let path = home
        .root()
        .join("rlxd")
        .join("runs")
        .join(&r)
        .join("run.json");
    let mut record: Value = serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
    assert_eq!(record["unversioned_starts"], 0, "{record:#}");
    record.as_object_mut().unwrap().remove("unversioned_starts");
    std::fs::write(&path, record.to_string()).unwrap();
    home.start_dev();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_valid("space-erase-reply.json", &erased);
    for path in session_paths(&home, &space, &r) {
        assert!(!path.exists(), "{} stays: {erased:#}", path.display());
    }
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "{erased:#}"
    );
}

#[test]
fn an_init_that_names_no_version_settles_nothing() {
    // #5838, minor 1 (B1b): a system/init with an empty claude_version leaves its start
    // unsettled, so the run is not proven and keeps its files.
    let home = erase_home("persist@none");
    let (r, space) = finished_run(&home);
    let kept = plant_session(&home, &space, &r);
    let record = record_of(&home, &r);
    assert!(record.get("claude_versions").is_none(), "{record:#}");
    assert_eq!(record["unversioned_starts"], 1, "{record:#}");
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_valid("space-erase-reply.json", &erased);
    for file in &kept {
        assert!(file.exists(), "{} was taken: {erased:#}", file.display());
    }
    assert_eq!(
        erased["extra"]["skipped_unverified"],
        json!([{"run_id": r, "claude_versions": []}]),
        "{erased:#}"
    );
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "{erased:#}"
    );
}

#[test]
fn a_start_counted_before_rlxd_is_killed_is_still_counted_after() {
    // #5838, minor 1 (B1f): the count is durable from the spawn on. rlxd is killed while
    // Claude Code is slow to send its init, and a new rlxd still knows the start.
    let home = home_in(
        TestHome::new(),
        EVIDENCED,
        &[("FAKE_CLAUDE_INIT_DELAY_MS", "60000")],
    );
    point_app_at(&home, &config(&home));
    call(&home, "space.ensure", &json!({"name": "default"}));
    let r = common::runs::run_id();
    let params = json!({"kind": "task", "prompt": "hi", "mount": {"kind": "no_tools"},
        "space": "default", "persist_session": true});
    common::runs::start(&home, &params, &r);
    let record_path = home
        .root()
        .join("rlxd")
        .join("runs")
        .join(&r)
        .join("run.json");
    let read = |path: &std::path::Path| {
        std::fs::read_to_string(path)
            .ok()
            .and_then(|text| serde_json::from_str::<Value>(&text).ok())
    };
    common::eventually_or(
        "the start is counted",
        || read(&record_path).is_some_and(|record| record["unversioned_starts"] == 1),
        || format!("{:#?}\n{}", read(&record_path), home.log()),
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
    assert_eq!(record["unversioned_starts"], 1, "{record:#}");
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_valid("space-erase-reply.json", &erased);
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "{erased:#}"
    );
    assert_eq!(erased["extra"]["complete"], false, "{erased:#}");
}

#[test]
fn the_binary_each_start_ran_is_recorded_and_only_a_build_the_evidence_read_proves_it() {
    // The manager's ruling on #5848 (the hub's condition (2)): the artifact that ran is
    // proven by its hash, whatever installed it. fake-claude's binary is no build the
    // evidence read, so its runs keep the flag; given a test-only row for it, they don't.
    let home = erase_home(EVIDENCED);
    let (r, _) = finished_run(&home);
    let record = record_of(&home, &r);
    let starts = record["claude_binaries"].as_array().unwrap();
    assert_eq!(starts.len(), 1, "{record:#}");
    assert_eq!(
        starts[0]["sha256"],
        common::runs::fake_claude_sha256(),
        "{record:#}"
    );
    assert_eq!(starts[0]["version"], "2.1.332", "{record:#}");
    assert_eq!(
        starts[0]["memory"],
        "off: CLAUDE_CODE_DISABLE_AUTO_MEMORY=1"
    );
    // And its memory as rlxd read it before and after (#68).
    assert_eq!(
        starts[0]["memory_before"], starts[0]["memory_after"],
        "{record:#}"
    );
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "{erased:#}"
    );
    let home = proven_home(EVIDENCED);
    finished_run(&home);
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(erased["extra"], memory_only(), "{erased:#}");
    // A row for another version proves nothing: the hash must be a build of the version
    // the start's init named.
    let rows = common::runs::proven_fake(&["2.1.331"]);
    let home = home_with(EVIDENCED, &[("RLXD_TEST_PROVEN_BINARIES", rows.as_str())]);
    point_app_at(&home, &config(&home));
    finished_run(&home);
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "{erased:#}"
    );
}

/// fake-claude's file for `scenario` in `home`: what its runs execute.
fn program_of(home: &TestHome, scenario: &str) -> PathBuf {
    let dir = home.root().join("bin").join("fake-claude");
    if cfg!(windows) {
        dir.join(format!("{scenario}.exe"))
    } else {
        dir.join(scenario)
    }
}

#[test]
fn a_binary_swapped_between_its_hash_and_its_spawn_records_no_hash() {
    // #5867, N6: the start's binary is hashed, then replaced (a copy renamed over it)
    // before the spawn. Its identity is read again after the spawn, so no hash is kept,
    // and the run proves nothing.
    let rows = common::runs::proven_fake(&["2.1.332"]);
    let home = home_with(
        EVIDENCED,
        &[
            ("RLXD_TEST_PROVEN_BINARIES", rows.as_str()),
            ("RLXD_TEST_HOLD_SPAWN", "default:3000"),
        ],
    );
    point_app_at(&home, &config(&home));
    call(&home, "space.ensure", &json!({"name": "default"}));
    let r = common::runs::run_id();
    let params = json!({"kind": "task", "prompt": "hi", "mount": {"kind": "no_tools"},
        "space": "default", "persist_session": true});
    common::runs::start(&home, &params, &r);
    let mark = home.root().join("rlxd").join("test-spawn-held");
    common::eventually_or(
        "the start is held after its hash",
        || mark.exists(),
        || home.log(),
    );
    let program = program_of(&home, EVIDENCED);
    let fresh = program.with_file_name("swapped");
    std::fs::copy(common::fake_claude_binary(), &fresh).unwrap();
    std::fs::rename(&fresh, &program).unwrap();
    common::eventually_or(
        "the run ends",
        || {
            let got = home.rlxd(&["call", "run.get", &json!({"run_id": r}).to_string()]);
            ["done", "failed"].contains(&got.data()["state"].as_str().unwrap_or_default())
        },
        || home.log(),
    );
    let record = record_of(&home, &r);
    let start = &record["claude_binaries"][0];
    assert!(start.get("sha256").is_none(), "{record:#}");
    assert_eq!(start["version"], "2.1.332", "{record:#}");
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "{erased:#}"
    );
}

#[test]
fn each_start_records_its_own_binary_and_version() {
    // #5867, N7: a run resumed on another Claude Code. Each start keeps the version its
    // own init named, in order.
    let rows = common::runs::proven_fake(&["2.1.332", "2.1.331"]);
    let mut home = home_with(EVIDENCED, &[("RLXD_TEST_PROVEN_BINARIES", rows.as_str())]);
    point_app_at(&home, &config(&home));
    let (r, _) = finished_run(&home);
    home.stop();
    home.set_claude(common::runs::link(home.root(), "persist@2_1_331"));
    home.start_dev();
    let events = common::runs::resumed(&home, &r, "go on", 60);
    assert!(
        events.iter().any(|e| e["type"] == "run.done"),
        "{events:#?}"
    );
    let record = record_of(&home, &r);
    let sha = common::runs::fake_claude_sha256();
    let starts: Vec<(Value, Value)> = record["claude_binaries"]
        .as_array()
        .unwrap()
        .iter()
        .map(|start| (start["version"].clone(), start["sha256"].clone()))
        .collect();
    assert_eq!(
        starts,
        [
            (json!("2.1.332"), json!(sha)),
            (json!("2.1.331"), json!(sha))
        ],
        "{record:#}"
    );
    assert_eq!(
        record["claude_versions"],
        json!(["2.1.332", "2.1.331"]),
        "{record:#}"
    );
}

#[cfg(unix)]
#[test]
fn a_binary_rewritten_in_place_with_its_time_put_back_is_hashed_again() {
    // The tester's case (#5867, blocking 1), end to end: the run's claude is a wrapper,
    // proven; it is rewritten in place, at the same size, its modification time put back.
    // The next run records the new bytes' hash, which proves nothing.
    use std::os::unix::fs::PermissionsExt;
    let base = TestHome::new();
    let target = base.root().join("bin").join("fake-claude").join(EVIDENCED);
    let wrapper = base.root().join("claude-wrapper");
    let body = |mark: char| format!("#!/bin/sh\n# {mark}\nexec '{}' \"$@\"\n", target.display());
    std::fs::write(&wrapper, body('A')).unwrap();
    std::fs::set_permissions(&wrapper, std::fs::Permissions::from_mode(0o755)).unwrap();
    let proven = format!("2.1.332={}", common::runs::sha256_of(&wrapper));
    let mut home = home_in(
        base,
        EVIDENCED,
        &[("RLXD_TEST_PROVEN_BINARIES", proven.as_str())],
    );
    home.stop();
    home.set_claude(wrapper.clone());
    home.start_dev();
    point_app_at(&home, &config(&home));
    let (first, _) = finished_run(&home);
    assert_eq!(
        record_of(&home, &first)["claude_binaries"][0]["sha256"],
        common::runs::sha256_of(&wrapper)
    );
    let modified = std::fs::metadata(&wrapper).unwrap().modified().unwrap();
    std::thread::sleep(std::time::Duration::from_millis(20));
    {
        use std::io::Write;
        let mut open = std::fs::OpenOptions::new()
            .write(true)
            .open(&wrapper)
            .unwrap();
        open.write_all(body('B').as_bytes()).unwrap();
        open.set_modified(modified).unwrap();
    }
    let (second, _) = finished_run(&home);
    assert_eq!(
        record_of(&home, &second)["claude_binaries"][0]["sha256"],
        common::runs::sha256_of(&wrapper),
        "the old bytes' hash was kept"
    );
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "{erased:#}"
    );
}

#[test]
fn a_record_without_its_binaries_keeps_the_flag() {
    // A record from before the hashes, or one whose binary could not be hashed: unproven.
    let home = proven_home(EVIDENCED);
    let (r, _) = finished_run(&home);
    home.stop();
    let path = home
        .root()
        .join("rlxd")
        .join("runs")
        .join(&r)
        .join("run.json");
    let mut record: Value = serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
    record["claude_binaries"] = json!([{"version": "2.1.332"}]);
    std::fs::write(&path, record.to_string()).unwrap();
    home.start_dev();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "no hash: {erased:#}"
    );
    let home = proven_home(EVIDENCED);
    let (r, _) = finished_run(&home);
    home.stop();
    let path = home
        .root()
        .join("rlxd")
        .join("runs")
        .join(&r)
        .join("run.json");
    let mut record: Value = serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
    record.as_object_mut().unwrap().remove("claude_binaries");
    std::fs::write(&path, record.to_string()).unwrap();
    home.start_dev();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "a record from before: {erased:#}"
    );
}

#[test]
fn a_downloads_mirror_in_the_runs_settings_or_the_machines_keeps_the_flag() {
    // The manager's ruling on #5816 (blocking 2): a FedStart mirror's builds were never
    // read, so a run whose Claude Code may have come from one is not proven.
    let mirror = r#"{"downloadsMirrorUrl": "https://claude.fedstart.com/claude-downloads"}"#;
    // Server-managed settings, as Claude Code keeps them in the run's config directory.
    let home = erase_home(EVIDENCED);
    finished_run(&home);
    std::fs::write(config(&home).join("remote-settings.json"), mirror).unwrap();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_valid("space-erase-reply.json", &erased);
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "{erased:#}"
    );
    // An organization's hybrid settings cache, in the run's config directory too (#5838).
    let home = erase_home(EVIDENCED);
    finished_run(&home);
    std::fs::create_dir_all(config(&home).join("state")).unwrap();
    std::fs::write(
        config(&home).join("state").join("hybrid-settings.json"),
        mirror,
    )
    .unwrap();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "{erased:#}"
    );
    // The machine's managed settings (a test home's own, never this machine's), here a
    // policy helper, whose output rlxd can't see.
    let home = proven_home(EVIDENCED);
    finished_run(&home);
    let managed = home.root().join("managed");
    std::fs::create_dir_all(managed.join("managed-settings.d")).unwrap();
    std::fs::write(
        managed.join("managed-settings.d").join("20-helper.json"),
        r#"{"policyHelpers": [{"command": "/usr/local/bin/policy"}]}"#,
    )
    .unwrap();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "{erased:#}"
    );
    // Settings that name neither leave it proven.
    std::fs::write(
        managed.join("managed-settings.d").join("20-helper.json"),
        r#"{"model": "x"}"#,
    )
    .unwrap();
    finished_run(&home);
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_eq!(erased["extra"], memory_only(), "{erased:#}");
}

#[test]
fn one_unproven_run_keeps_the_flag_for_a_space_that_also_holds_a_proven_one() {
    // #5816, minor 2 (R12): every run of the space must be proven, not any one.
    let home = erase_home(EVIDENCED);
    let (proven, space) = finished_run(&home);
    let (unproven, _) = finished_run(&home);
    plant_session(&home, &space, &proven);
    home.stop();
    record_versions(&home, &unproven, json!(["2.1.314"]));
    home.start_dev();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_valid("space-erase-reply.json", &erased);
    for path in session_paths(&home, &space, &proven) {
        assert!(!path.exists(), "{} stays: {erased:#}", path.display());
    }
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "{erased:#}"
    );
    assert_eq!(erased["extra"]["complete"], false, "{erased:#}");
}

#[test]
fn a_run_record_rlxd_could_not_read_keeps_the_flag() {
    // #5816, minor 7: a record rlxd did not load may be one of the space's runs.
    let home = erase_home(EVIDENCED);
    finished_run(&home);
    let unread = home.root().join("rlxd").join("runs").join("r_unreadable");
    std::fs::create_dir_all(&unread).unwrap();
    std::fs::write(unread.join("run.json"), "{ not json").unwrap();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_valid("space-erase-reply.json", &erased);
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "{erased:#}"
    );
    // Even a space with no run of its own may be that record's.
    call(&home, "space.ensure", &json!({"name": "empty"}));
    let erased = call(&home, "space.erase", &json!({"name": "empty"}));
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "{erased:#}"
    );
}

#[test]
fn two_homes_in_one_space_each_runs_files_go_from_its_own_home_only() {
    // The hub's condition (2): only inside the run's own recorded CLAUDE_CONFIG_DIR. Two
    // runs of one space, on two config directories (env.set between them); each one's
    // session files in the other's home are not its own, and stay.
    let home = erase_home(EVIDENCED);
    let (first, space) = finished_run(&home);
    let other = home.root().join("app-claude");
    point_app_at(&home, &other);
    let (second, _) = finished_run(&home);
    let own = config(&home);
    plant_in(&own, &space, &first);
    plant_in(&other, &space, &second);
    let twins: Vec<PathBuf> = plant_in(&other, &space, &first)
        .into_iter()
        .chain(plant_in(&own, &space, &second))
        .collect();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_valid("space-erase-reply.json", &erased);
    for path in paths_in(&own, &space, &first)
        .into_iter()
        .chain(paths_in(&other, &space, &second))
    {
        assert!(!path.exists(), "{} stays: {erased:#}", path.display());
    }
    for twin in &twins {
        assert!(
            twin.exists(),
            "{} is another home's: {erased:#}",
            twin.display()
        );
    }
}

#[test]
fn names_that_only_start_or_end_like_the_session_id_are_not_its_own() {
    // Each path is the session id exactly, never a prefix or a glob.
    let home = erase_home(EVIDENCED);
    let (r, space) = finished_run(&home);
    plant_session(&home, &space, &r);
    let c = config(&home);
    let short = &r[..r.len() - 1];
    let near_names = [format!("{r}-x"), format!("{r}x"), short.to_owned()];
    let mut near = Vec::new();
    for folder in ["file-history", "tasks", "session-env"] {
        for name in &near_names {
            near.push(c.join(folder).join(name).join("f"));
        }
    }
    for name in [
        format!("{r}-x.txt"),
        format!("{r}x.txt"),
        format!("{short}.txt"),
        format!("{r}.txt.bak"),
    ] {
        near.push(c.join("debug").join(name));
    }
    let project = project_of(&home, &space);
    for name in &near_names {
        near.push(project.join(name).join("f"));
    }
    near.push(project.join(format!("{r}-x.jsonl")));
    // The same id in another project's folder is not the space's.
    let elsewhere = c.join("projects").join("-other-project");
    near.push(elsewhere.join(&r).join("subagents").join("agent-a1.jsonl"));
    near.push(elsewhere.join(format!("{r}.jsonl")));
    for file in &near {
        std::fs::create_dir_all(file.parent().unwrap()).unwrap();
        std::fs::write(file, "x").unwrap();
    }
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    for path in session_paths(&home, &space, &r) {
        assert!(!path.exists(), "{} stays", path.display());
    }
    for file in &near {
        assert!(file.exists(), "{} was taken: {erased:#}", file.display());
    }
}

#[test]
fn a_task_list_id_or_debug_logs_dir_in_the_environment_moves_nothing_into_the_erase() {
    // CLAUDE_CODE_TASK_LIST_ID names a list that is not the session's, and
    // CLAUDE_CODE_DEBUG_LOGS_DIR a folder that is not the config directory's: the erase
    // reads neither, and leaves both alone.
    let base = TestHome::new();
    let logs = base.root().join("debug-logs");
    std::fs::create_dir_all(&logs).unwrap();
    let logs_text = logs.to_str().unwrap().to_owned();
    let home = home_in(
        base,
        EVIDENCED,
        &[
            ("CLAUDE_CODE_TASK_LIST_ID", "team-x"),
            ("CLAUDE_CODE_DEBUG_LOGS_DIR", &logs_text),
        ],
    );
    point_app_at(&home, &config(&home));
    let (r, space) = finished_run(&home);
    plant_session(&home, &space, &r);
    let team = config(&home).join("tasks").join("team-x").join("1.json");
    let moved = logs.join(format!("{r}.txt"));
    for file in [&team, &moved] {
        std::fs::create_dir_all(file.parent().unwrap()).unwrap();
        std::fs::write(file, "x").unwrap();
    }
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    for path in session_paths(&home, &space, &r) {
        assert!(!path.exists(), "{} stays", path.display());
    }
    assert!(team.exists(), "a team's list: {erased:#}");
    assert!(moved.exists(), "a debug log moved out: {erased:#}");
}

#[test]
fn mixed_recorded_versions_are_skipped_and_a_record_wins_over_the_probe() {
    // One attempt on a version with no row keeps them all; a recorded version, even one
    // with no row, is never replaced by the installed one (2.1.332 here, which has one).
    let home = erase_home(EVIDENCED);
    let (mixed, space) = finished_run(&home);
    let (older, _) = finished_run(&home);
    let kept: Vec<PathBuf> = plant_session(&home, &space, &mixed)
        .into_iter()
        .chain(plant_session(&home, &space, &older))
        .collect();
    home.stop();
    for (id, versions) in [
        (&mixed, json!(["2.1.332", "2.1.320"])),
        (&older, json!(["2.1.314"])),
    ] {
        let path = home
            .root()
            .join("rlxd")
            .join("runs")
            .join(id)
            .join("run.json");
        let mut record: Value =
            serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
        record["claude_versions"] = versions;
        std::fs::write(&path, record.to_string()).unwrap();
    }
    home.start_dev();
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_valid("space-erase-reply.json", &erased);
    for file in &kept {
        assert!(file.exists(), "{} was taken: {erased:#}", file.display());
    }
    let mut skipped = erased["extra"]["skipped_unverified"]
        .as_array()
        .unwrap()
        .clone();
    skipped.sort_by_key(|s| s["run_id"].as_str().unwrap().to_owned());
    let mut expected = vec![
        json!({"run_id": mixed, "claude_versions": ["2.1.332", "2.1.320"]}),
        json!({"run_id": older, "claude_versions": ["2.1.314"]}),
    ];
    expected.sort_by_key(|s| s["run_id"].as_str().unwrap().to_owned());
    assert_eq!(skipped, expected, "{erased:#}");
    assert_eq!(
        erased["extra"]["storage_backend_unverified"],
        storage(),
        "{erased:#}"
    );
    assert_eq!(erased["extra"]["complete"], false);
}
