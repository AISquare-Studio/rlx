//! Claude Code's provider secrets (#52, hub #4532, #4593, #4647), through the real socket:
//! `env.set` from the app hands each to the brain, which keeps it in the system's
//! credential store; rlxd keeps only the names, and gives each Claude Code it starts the
//! values, had from the brain at that start, or fails `secret_unavailable` before it starts.
//!
//! The brain is fake-claude's `brain --stdio`: its store is a JSON file OUTSIDE the home
//! (`RLXD_TEST_SECRET_STORE`), the system store's stand-in, with flag files beside it for a
//! locked store (`.locked`) and a brain that cannot start (`.down`). A run's Claude Code is
//! fake-claude, whose log records each secret by a digest of its value, never the value.

mod common;

use std::path::PathBuf;

use common::runs::{fixture_log, gated_start, home_with_scenario_file_in, link, seq};
use common::{TestHome, assert_valid, eventually, kill_hard};
use serde_json::{Value, json};

const VALUE: &str = "sk-ant-api03-secret-canary-6f2d91";
const OTHER: &str = "sk-ant-api03-secret-canary-replaced-0c4e";

/// fake-claude's digest of a value (`fake_claude::digest`): FNV-1a, 64 bits.
fn digest(value: &str) -> String {
    let mut hash: u64 = 0xcbf2_9ce4_8422_2325;
    for byte in value.as_bytes() {
        hash ^= u64::from(*byte);
        hash = hash.wrapping_mul(0x0000_0100_0000_01b3);
    }
    format!("fnv1a64:{hash:016x}")
}

/// A home whose brain is the fake one, its store in `store`'s folder (outside the home),
/// and whose Claude Code plays `scenario`.
struct Homes {
    home: TestHome,
    /// The store's folder: a home of its own, never started, which goes with the test.
    store: TestHome,
}

impl Homes {
    fn new(scenario: &str, store: bool) -> Self {
        let store_dir = TestHome::new();
        let root = TestHome::new();
        let brain = link(root.root(), "fake-brain");
        let root = root.with_rlx(brain);
        let file = store_dir.root().join("store.json").display().to_string();
        let mut envs = vec![("RLXD_TEST_CONNECTOR_MAP_MS", "off")];
        if store {
            envs.push(("RLXD_TEST_SECRET_STORE", file.as_str()));
        }
        let home = home_with_scenario_file_in(root, scenario, &envs);
        Self {
            home,
            store: store_dir,
        }
    }

    fn store_file(&self) -> PathBuf {
        self.store.root().join("store.json")
    }

    fn flag(&self, which: &str) -> PathBuf {
        self.store.root().join(format!("store.{which}"))
    }

    /// The store's items, as the fake brain keeps them.
    fn stored(&self) -> Value {
        std::fs::read(self.store_file())
            .ok()
            .and_then(|bytes| serde_json::from_slice(&bytes).ok())
            .unwrap_or_else(|| json!({}))
    }

    /// `env.set` from the app.
    fn set(&self, change: &Value) -> common::Run {
        self.home
            .rlxd(&["call", "--as-app", "env.set", &change.to_string()])
    }

    fn env_get(&self) -> Value {
        let run = self.home.rlxd(&["call", "env.get"]);
        assert_eq!(run.code(), Some(0), "{run:?}");
        assert_valid("env.json", &run.data());
        run.data()
    }

    /// A task run to its end: its events, and its start's entry in the fixture log, if
    /// Claude Code started.
    fn run(&self) -> (Vec<Value>, Option<Value>) {
        let starts = self.starts().len();
        let task = json!({"kind": "task", "prompt": "x", "mount": {"kind": "no_tools"},
            "space": "default", "persist_session": false});
        let (_, events) = gated_start(&self.home, &task, 60).wait();
        let start = self.starts().get(starts).cloned();
        (events, start)
    }

    /// The fixture log's starts: none before Claude Code first starts.
    fn starts(&self) -> Vec<Value> {
        if !self.home.root().join("fake-claude.log.json").exists() {
            return Vec::new();
        }
        fixture_log(&self.home)["starts"]
            .as_array()
            .cloned()
            .unwrap_or_default()
    }

    /// Every file under the home, as text, and rlxd's and the brain's logs among them.
    fn every_file(&self) -> String {
        let mut text = String::new();
        let mut todo = vec![self.home.root().to_path_buf()];
        while let Some(dir) = todo.pop() {
            for entry in std::fs::read_dir(&dir).into_iter().flatten().flatten() {
                let path = entry.path();
                if path.is_dir() {
                    todo.push(path);
                } else if let Ok(bytes) = std::fs::read(&path) {
                    text.push_str(&String::from_utf8_lossy(&bytes));
                }
            }
        }
        text
    }

    fn events_since(&self, since: u64) -> String {
        let run = self.home.rlxd(&["events", "--since", &since.to_string()]);
        assert_eq!(run.code(), Some(0), "{run:?}");
        format!("{run:?}")
    }
}

fn last_type(events: &[Value]) -> (String, Value) {
    let last = events
        .iter()
        .rev()
        .find(|e| {
            e["type"]
                .as_str()
                .is_some_and(|t| t == "run.done" || t == "run.failed")
        })
        .unwrap_or_else(|| panic!("no end: {events:#?}"))
        .clone();
    (
        last["type"].as_str().unwrap().to_owned(),
        last["data"].clone(),
    )
}

#[test]
fn an_env_set_secret_reaches_the_run_env_get_says_set_and_its_value_is_nowhere_else() {
    let homes = Homes::new("hello", true);
    let since = seq(&homes.home);
    let set = homes.set(&json!({"ANTHROPIC_API_KEY": VALUE, "ANTHROPIC_MODEL": "claude-test"}));
    assert_eq!(set.code(), Some(0), "{set:?}");
    assert_valid("env.json", &set.data());
    assert_eq!(
        set.data(),
        json!({"ANTHROPIC_MODEL": "claude-test", "secrets": {"ANTHROPIC_API_KEY": "set"}})
    );
    assert_eq!(
        homes.env_get()["secrets"],
        json!({"ANTHROPIC_API_KEY": "set"})
    );
    // In the store, outside the home: the system store's stand-in.
    assert_eq!(homes.stored(), json!({"ANTHROPIC_API_KEY": VALUE}));

    let (events, start) = homes.run();
    assert_eq!(last_type(&events).0, "run.done", "{events:#?}");
    let start = start.expect("Claude Code started");
    assert_eq!(
        start["env_digests"],
        json!({"ANTHROPIC_API_KEY": digest(VALUE)}),
        "the run got the value the app set: {start:#}"
    );
    assert_eq!(start["env"]["ANTHROPIC_MODEL"], "claude-test");

    // The value is in no file of the home (rlxd's and the brain's logs, env.json, the
    // record of names, the fixture log), no event and no reply but none.
    let files = homes.every_file();
    assert!(!files.contains(VALUE), "the value in a file under the home");
    assert!(files.contains("ANTHROPIC_API_KEY"), "the name is recorded");
    assert!(
        !homes.events_since(since).contains(VALUE),
        "the value in an event"
    );
    assert!(!format!("{set:?}").contains(VALUE));
    assert!(!homes.env_get().to_string().contains(VALUE));
    // The fake brain's own calls, by name.
    let calls = std::fs::read_to_string(homes.flag("calls")).unwrap();
    assert!(
        calls.contains("secret.set") && calls.contains("secret.get"),
        "{calls}"
    );
    assert!(!calls.contains(VALUE), "{calls}");
}

#[test]
fn a_restarted_rlxd_gives_the_next_run_the_secret_and_a_delete_removes_it() {
    let homes = Homes::new("hello", true);
    assert_eq!(
        homes.set(&json!({"ANTHROPIC_API_KEY": VALUE})).code(),
        Some(0)
    );
    homes.home.stop();
    homes.home.start_dev();
    assert_eq!(
        homes.env_get()["secrets"],
        json!({"ANTHROPIC_API_KEY": "set"})
    );
    let (events, start) = homes.run();
    assert_eq!(last_type(&events).0, "run.done", "{events:#?}");
    assert_eq!(
        start.unwrap()["env_digests"]["ANTHROPIC_API_KEY"],
        digest(VALUE)
    );
    // Set again: the new value.
    assert_eq!(
        homes.set(&json!({"ANTHROPIC_API_KEY": OTHER})).code(),
        Some(0)
    );
    let (_, start) = homes.run();
    assert_eq!(
        start.unwrap()["env_digests"]["ANTHROPIC_API_KEY"],
        digest(OTHER)
    );
    // Removed (null, or empty): the item goes, and the next run has none.
    for gone in [json!(null), json!("")] {
        assert_eq!(
            homes.set(&json!({"ANTHROPIC_API_KEY": OTHER})).code(),
            Some(0)
        );
        let removed = homes.set(&json!({ "ANTHROPIC_API_KEY": gone }));
        assert_eq!(removed.code(), Some(0), "{removed:?}");
        assert_eq!(removed.data().get("secrets"), None, "{removed:?}");
        assert_eq!(homes.stored(), json!({}));
        assert_eq!(homes.env_get().get("secrets"), None);
        let (events, start) = homes.run();
        assert_eq!(last_type(&events).0, "run.done", "{events:#?}");
        assert_eq!(start.unwrap()["env_digests"], json!({}));
    }
}

#[test]
fn a_locked_store_or_a_brain_that_is_down_fails_the_run_before_claude_code_starts() {
    let homes = Homes::new("hello", true);
    assert_eq!(
        homes.set(&json!({"ANTHROPIC_API_KEY": VALUE})).code(),
        Some(0)
    );
    // Locked: as a locked Keychain.
    std::fs::write(homes.flag("locked"), "").unwrap();
    let (events, start) = homes.run();
    let (end, data) = last_type(&events);
    assert_eq!(end, "run.failed", "{events:#?}");
    assert_eq!(data["reason"], "secret_unavailable", "{data:#}");
    assert!(
        data["message"]
            .as_str()
            .unwrap()
            .contains("ANTHROPIC_API_KEY"),
        "{data:#}"
    );
    assert!(
        start.is_none(),
        "Claude Code started without its secret: {start:?}"
    );
    std::fs::remove_file(homes.flag("locked")).unwrap();
    // Gone from the store, behind rlx's back: the same.
    std::fs::write(homes.store_file(), "{}").unwrap();
    let (events, start) = homes.run();
    assert_eq!(last_type(&events).1["reason"], "secret_unavailable");
    assert!(start.is_none());
    // A brain that cannot start: no brain to ask.
    assert_eq!(
        homes.set(&json!({"ANTHROPIC_API_KEY": VALUE})).code(),
        Some(0)
    );
    std::fs::write(homes.flag("down"), "").unwrap();
    let pid = homes.home.status()["brain"]["pid"].as_u64().unwrap();
    kill_hard(pid);
    eventually("the brain is down", || {
        homes.home.status()["brain"]["pid"].as_u64() != Some(pid)
    });
    let (events, start) = homes.run();
    let (end, data) = last_type(&events);
    assert_eq!(end, "run.failed", "{events:#?}");
    assert_eq!(data["reason"], "secret_unavailable", "{data:#}");
    assert!(
        start.is_none(),
        "Claude Code started without its secret: {start:?}"
    );
    assert!(!homes.every_file().contains(VALUE));
}

#[test]
fn with_no_store_a_secret_is_refused_and_written_nowhere() {
    // The brain has no store: no secret service, and no plaintext fallback (hub #4593).
    let homes = Homes::new("hello", false);
    let refused = homes.set(&json!({"ANTHROPIC_API_KEY": VALUE, "ANTHROPIC_MODEL": "m"}));
    assert_eq!(refused.error_code(), "secret_unavailable", "{refused:?}");
    assert!(!format!("{refused:?}").contains(VALUE));
    // Nothing changed: not the value, not the selector beside it.
    let env = homes.env_get();
    assert_eq!(env.get("secrets"), None, "{env}");
    assert_eq!(env.get("ANTHROPIC_MODEL"), None, "{env}");
    assert!(!homes.every_file().contains(VALUE));
    assert!(!homes.store_file().exists());
    // And with nothing set, a run needs no brain trip, and runs.
    let (events, start) = homes.run();
    assert_eq!(last_type(&events).0, "run.done", "{events:#?}");
    assert_eq!(start.unwrap()["env_digests"], json!({}));
}

#[test]
fn a_remote_client_may_neither_set_nor_read_the_secrets() {
    let homes = Homes::new("hello", true);
    assert_eq!(
        homes.set(&json!({"ANTHROPIC_API_KEY": VALUE})).code(),
        Some(0)
    );
    let set = homes.home.rlxd(&[
        "call",
        "--role",
        "remote",
        "env.set",
        &json!({"ANTHROPIC_API_KEY": OTHER}).to_string(),
    ]);
    assert_eq!(set.error_code(), "role_not_allowed", "{set:?}");
    let get = homes.home.rlxd(&["call", "--role", "remote", "env.get"]);
    assert_eq!(get.error_code(), "role_not_allowed", "{get:?}");
    assert!(!format!("{get:?}").contains("ANTHROPIC_API_KEY"));
    // cli and tui read which are set, never a value.
    for (role, client) in [("cli", "rlxd"), ("tui", "rlx-tui")] {
        let get = homes
            .home
            .rlxd(&["call", "--role", role, "--client", client, "env.get"]);
        assert_eq!(
            get.data()["secrets"],
            json!({"ANTHROPIC_API_KEY": "set"}),
            "{role}"
        );
        assert!(!format!("{get:?}").contains(VALUE));
    }
    assert_eq!(
        homes.stored(),
        json!({"ANTHROPIC_API_KEY": VALUE}),
        "unchanged"
    );
}
