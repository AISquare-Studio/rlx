//! What the checks that run fake-claude share (handoff 0.11.0, "How to read the checks"):
//! a home whose rlxd runs a scenario, a run id, the handoff's `gated_start`, and the
//! fixture log. `runner.rs` keeps its own copies until the scheduler's branch, which edits
//! it, has merged; then it moves onto these.

use std::path::{Path, PathBuf};
use std::process::Child;

use serde_json::Value;

use super::{TestHome, eventually, finish};

/// fake-claude, linked (or copied) to `<home>/bin/fake-claude/<scenario>`, `.exe` on
/// Windows: the program `RLXD_CLAUDE_BIN` names, so its command line names its scenario.
pub fn link(root: &Path, scenario: &str) -> PathBuf {
    let dir = root.join("bin").join("fake-claude");
    std::fs::create_dir_all(&dir).unwrap();
    let name = if cfg!(windows) {
        format!("{scenario}.exe")
    } else {
        scenario.to_owned()
    };
    let path = dir.join(name);
    // A copy, not a hard link (super::place_fake_claude): a link to the one fake-claude
    // every home shares would move its change time each time another home links it, so
    // rlxd's binary identity (#58) would see a changed file, and Gatekeeper may kill it.
    super::place_fake_claude(&path);
    dir.join(scenario)
}

/// fake-claude [`link`]ed as `fake-brain`, by its whole file name (`.exe` on Windows):
/// the `rlx` a home's rlxd runs as its brain ([`TestHome::with_rlx`]), whose
/// `brain --stdio` keeps the secrets the app set. `RLXD_RLX_BIN` must name a file as it
/// is, so a name without its suffix names no program on Windows.
pub fn fake_brain_rlx(root: &Path) -> PathBuf {
    let mut path = link(root, "fake-brain").into_os_string();
    path.push(std::env::consts::EXE_SUFFIX);
    PathBuf::from(path)
}

/// A home whose rlxd runs fake-claude `scenario`, with `envs` set too, in gate dev mode,
/// with the test client paired as the app. `HOME`, `USERPROFILE` and `CLAUDE_CONFIG_DIR`
/// are folders of the home's own, so nothing reads or writes a real `~/.claude`.
pub fn home_with(scenario: &str, envs: &[(&str, &str)]) -> TestHome {
    home_in(TestHome::new(), scenario, envs)
}

/// [`home_with`] `first`, whose fake-claude plays the scenario `<home>/scenario` names at
/// each start (`FAKE_CLAUDE_SCENARIO_FILE`): write another name there to switch.
pub fn home_with_scenario_file(first: &str) -> TestHome {
    home_with_scenario_file_and(first, &[])
}

/// [`home_with_scenario_file`], with `envs` set too.
pub fn home_with_scenario_file_and(first: &str, envs: &[(&str, &str)]) -> TestHome {
    home_with_scenario_file_in(TestHome::new(), first, envs)
}

/// [`home_with_scenario_file_and`], in `home`, which may hold files its rlxd reads at
/// its start.
pub fn home_with_scenario_file_in(home: TestHome, first: &str, envs: &[(&str, &str)]) -> TestHome {
    let file = home.root().join("scenario");
    std::fs::write(&file, first).unwrap();
    let file = file.to_str().unwrap().to_owned();
    let mut all = vec![("FAKE_CLAUDE_SCENARIO_FILE", file.as_str())];
    all.extend_from_slice(envs);
    home_in(home, first, &all)
}

/// `run.resume {run_id: id, reply}` as the app, captured as [`gated_start`] captures a
/// start: the events from the resume to the run's next end.
pub fn resumed(home: &TestHome, id: &str, reply: &str, seconds: u64) -> Vec<Value> {
    let since = seq(home);
    let capture = home.spawn(&[
        "events",
        "--as-app",
        "--topics",
        "run,needs_you",
        "--since",
        &since.to_string(),
        "--follow",
        "--until",
        "run.done,run.failed,run.needs_you",
        "--timeout",
        &seconds.to_string(),
    ]);
    eventually("the capture holds the app role", || home.app_clients() >= 1);
    let params = serde_json::json!({"run_id": id, "reply": reply});
    let run = home.rlxd(&["call", "--as-app", "run.resume", &params.to_string()]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    let run = finish(capture);
    assert_eq!(run.code(), Some(0), "the capture: {run:?}");
    run.lines()
}

/// Run `id`'s session file, where Claude Code keeps it under the home's
/// `CLAUDE_CONFIG_DIR`: `None` when there is none.
pub fn session_file(home: &TestHome, id: &str) -> Option<PathBuf> {
    let projects = home
        .root()
        .join("user-home")
        .join(".claude")
        .join("projects");
    let found: Vec<PathBuf> = std::fs::read_dir(projects)
        .into_iter()
        .flatten()
        .filter_map(|entry| Some(entry.ok()?.path().join(format!("{id}.jsonl"))))
        .filter(|path| path.is_file())
        .collect();
    assert!(found.len() <= 1, "{found:?}");
    found.into_iter().next()
}

/// Plays `scenario` in `home`, as [`home_with`] says.
pub fn home_in(home: TestHome, scenario: &str, envs: &[(&str, &str)]) -> TestHome {
    let claude = link(home.root(), scenario);
    let config = home.root().join("user-home").join(".claude");
    std::fs::create_dir_all(&config).unwrap();
    let user = home.root().join("user-home");
    std::fs::create_dir_all(&user).unwrap();
    let mut home = home
        .with_claude(claude)
        .with_env("HOME", user.to_str().unwrap())
        .with_env("USERPROFILE", user.to_str().unwrap());
    for (name, value) in envs {
        home = home.with_env(name, value);
    }
    home.start_dev();
    let paired = home.rlxd(&["call", "--as-app", "status"]);
    assert_eq!(paired.code(), Some(0), "{paired:?}");
    home
}

/// The SHA-256 of fake-claude's binary, which every [`link`] is (a hard link or a copy):
/// what rlxd records as the binary a test's run executed (task #58).
pub fn fake_claude_sha256() -> String {
    static SHA: std::sync::OnceLock<String> = std::sync::OnceLock::new();
    SHA.get_or_init(|| sha256_of(&super::fake_claude_binary()))
        .clone()
}

/// The SHA-256 of the file at `path`, lowercase hex.
pub fn sha256_of(path: &Path) -> String {
    use sha2::{Digest, Sha256};
    let bytes = std::fs::read(path).unwrap();
    Sha256::digest(&bytes)
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

/// `RLXD_TEST_PROVEN_BINARIES` naming fake-claude's binary as a build of each of
/// `versions` the evidence read: a test-only row, honoured by test builds alone.
pub fn proven_fake(versions: &[&str]) -> String {
    let sha = fake_claude_sha256();
    versions
        .iter()
        .map(|version| format!("{version}={sha}"))
        .collect::<Vec<_>>()
        .join(",")
}

/// A new run id, as `uuidgen | tr A-Z a-z` makes one.
pub fn run_id() -> String {
    use std::sync::atomic::{AtomicU64, Ordering};
    static NEXT: AtomicU64 = AtomicU64::new(1);
    let n = NEXT.fetch_add(1, Ordering::Relaxed);
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let mixed = nanos ^ (u128::from(std::process::id()) << 80) ^ (u128::from(n) << 64);
    let hex = format!("{mixed:032x}");
    format!(
        "{}-{}-4{}-8{}-{}",
        &hex[0..8],
        &hex[8..12],
        &hex[13..16],
        &hex[17..20],
        &hex[20..32]
    )
}

/// `status`'s seq: where a capture starts.
pub fn seq(home: &TestHome) -> u64 {
    home.status()["seq"].as_u64().unwrap()
}

/// `rlxd call run.start params` with `run_id` `id`, which must succeed.
pub fn start(home: &TestHome, params: &Value, id: &str) {
    let mut params = params.clone();
    params["run_id"] = Value::String(id.to_owned());
    let run = home.rlxd(&["call", "run.start", &params.to_string()]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.data()["run_id"], id, "{run:?}");
}

/// The handoff's `gated_start`: an app-role capture of the run and needs_you topics from
/// the current seq, until the first run.done, run.failed or run.needs_you, then the run.
pub struct Gated {
    pub id: String,
    pub since: u64,
    capture: Child,
}

/// `T=<seconds> gated_start params`.
pub fn gated_start(home: &TestHome, params: &Value, seconds: u64) -> Gated {
    let since = seq(home);
    let id = run_id();
    let capture = home.spawn(&[
        "events",
        "--as-app",
        "--topics",
        "run,needs_you",
        "--since",
        &since.to_string(),
        "--follow",
        "--until",
        "run.done,run.failed,run.needs_you",
        "--timeout",
        &seconds.to_string(),
    ]);
    eventually("the capture holds the app role", || home.app_clients() >= 1);
    start(home, params, &id);
    Gated { id, since, capture }
}

impl Gated {
    /// `wait "$cap"`: the run's id and the capture's events, `ev.jsonl`.
    pub fn wait(self) -> (String, Vec<Value>) {
        let run = finish(self.capture);
        assert_eq!(run.code(), Some(0), "the capture: {run:?}");
        (self.id, run.lines())
    }
}

/// `$AISQUARE_HOME/fake-claude.log.json`.
pub fn fixture_log(home: &TestHome) -> Value {
    let path = home.root().join("fake-claude.log.json");
    let text = std::fs::read_to_string(&path).unwrap_or_else(|e| panic!("{}: {e}", path.display()));
    serde_json::from_str(&text).unwrap()
}

/// #4118's canary (hub #4436): a session's secret, as a Claude Code session would leave
/// in the environment it starts rlxd from. rlxd must pass it to no child.
pub const CANARY: (&str, &str) = ("CLAUDE_CODE_MESSAGING_TOKEN", "canary-7c41d09e5b");

/// That no start in `home`'s fixture log had [`CANARY`] (by its `env_names`), that its
/// value is in neither that log nor rlxd's, and that rlxd's log names it as left out.
/// The number of starts checked, which a caller may want above 0.
pub fn assert_canary_reached_no_start(home: &TestHome) -> usize {
    let (name, value) = CANARY;
    let log = fixture_log(home);
    let starts = log["starts"].as_array().cloned().unwrap_or_default();
    for start in &starts {
        let names = start["env_names"]
            .as_array()
            .unwrap_or_else(|| panic!("a start with no env_names: {start:#}"));
        assert!(
            !names.iter().any(|each| each == name),
            "{name} reached {}",
            start["argv"]
        );
        assert!(names.iter().any(|each| each == "RLX_HOME"), "{start:#}");
    }
    assert!(!log.to_string().contains(value), "{log:#}");
    let rlxd = home.log();
    assert!(!rlxd.contains(value), "the canary's value in rlxd's log");
    assert!(
        rlxd.lines()
            .any(|line| line.contains("are left out of every child's:") && line.contains(name)),
        "rlxd's log names {name} as left out"
    );
    starts.len()
}
