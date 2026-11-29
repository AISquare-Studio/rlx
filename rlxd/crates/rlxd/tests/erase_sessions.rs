//! The privacy-grade `space.erase` (task #50; hub #2519, ruled in #4436, with its three
//! conditions of 2026-11-29): besides each run's transcript, the files Claude Code keeps
//! for that one session, keyed on its session id (the `run_id`), under the config
//! directory the run ran on, and only for a Claude Code version with an evidence row
//! (`erase_layouts.rs`). Every OS rlxd.yml runs.
//!
//! fake-claude claims a version by its name (`persist@2_1_332` claims 2.1.332, which has
//! a row; plain `persist` claims 2.1.314, which has none).

mod common;

use std::path::{Path, PathBuf};

use common::runs::{gated_start, home_with};
use common::{TestHome, assert_valid};
use serde_json::{Value, json};

/// An evidenced version, as fake-claude's name claims it.
const EVIDENCED: &str = "persist@2_1_332";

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
    let folder: String = space
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() { c } else { '-' })
        .collect();
    config(home).join("projects").join(folder)
}

/// A finished run in the space `default`, its session kept: its id and the space's path.
fn finished_run(home: &TestHome) -> (String, String) {
    let space = call(home, "space.ensure", &json!({"name": "default"}))["path"]
        .as_str()
        .unwrap()
        .to_owned();
    let params = json!({"kind": "task", "prompt": "hi", "mount": {"kind": "no_tools"},
        "space": "default", "persist_session": true});
    let (r, _) = gated_start(home, &params, 60).wait();
    (r, space)
}

/// Lays out, under the config directory, every per-session file the evidence names for
/// session `sid`, as Claude Code writes them: the paths made.
fn plant_session(home: &TestHome, space: &str, sid: &str) -> Vec<PathBuf> {
    let c = config(home);
    let project = project_of(home, space);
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
    let c = config(home);
    vec![
        project_of(home, space).join(sid),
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
    let home = home_with(EVIDENCED, &[]);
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
    let home = home_with("persist", &[]);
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
    assert_eq!(erased["extra"]["complete"], false, "{erased:#}");
}

#[test]
fn a_run_that_recorded_no_version_is_taken_as_on_the_installed_one() {
    // A record from before task #50: the erase asks the installed Claude Code.
    let home = home_with(EVIDENCED, &[]);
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
    let home = home_with(EVIDENCED, &[]);
    let (r, space) = finished_run(&home);
    let elsewhere = home.root().join("elsewhere");
    std::fs::create_dir_all(&elsewhere).unwrap();
    std::fs::write(elsewhere.join("keep"), "x").unwrap();
    let link = config(&home).join("file-history").join(&r);
    link_folder(&elsewhere, &link);
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert!(
        !link.exists() && std::fs::symlink_metadata(&link).is_err(),
        "{erased:#}"
    );
    assert!(elsewhere.join("keep").exists(), "the link was not followed");
    let _ = space;
}

#[test]
fn a_link_on_the_way_to_a_sessions_folder_refuses_the_erase_and_removes_nothing() {
    let home = home_with(EVIDENCED, &[]);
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

#[test]
fn the_erase_never_claims_to_be_complete_while_claude_codes_storage_is_unverified() {
    // The hub's ruling (b) on #50 (#4875): even when every evidenced file went, Claude
    // Code's own storage backend may still hold the runs' data, so complete is false and
    // the keys not checked are named.
    let home = home_with(EVIDENCED, &[]);
    let (r, space) = finished_run(&home);
    plant_session(&home, &space, &r);
    let erased = call(&home, "space.erase", &json!({"name": "default"}));
    assert_valid("space-erase-reply.json", &erased);
    for path in session_paths(&home, &space, &r) {
        assert!(!path.exists(), "{} stays", path.display());
    }
    let extra = &erased["extra"];
    assert!(extra.get("skipped_unverified").is_none(), "{erased:#}");
    assert_eq!(
        extra["storage_backend_unverified"],
        json!(["transcript", "fileHistory", "task", "log", "userConfigDir"]),
        "{erased:#}"
    );
    assert_eq!(extra["complete"], false, "never a full erase: {erased:#}");
    // A space no run ever ran in leaves nothing of Claude Code's: complete.
    call(&home, "space.ensure", &json!({"name": "empty"}));
    let erased = call(&home, "space.erase", &json!({"name": "empty"}));
    assert_valid("space-erase-reply.json", &erased);
    assert_eq!(erased["extra"], json!({"complete": true}), "{erased:#}");
}
