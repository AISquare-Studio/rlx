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

use common::runs::{fake_brain_rlx, fixture_log, gated_start, home_with_scenario_file_in, seq};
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
        Self::with(scenario, store, &[])
    }

    /// [`Homes::new`], with `more` set on rlxd too.
    fn with(scenario: &str, store: bool, more: &[(&str, &str)]) -> Self {
        let store_dir = TestHome::new();
        let root = TestHome::new();
        let brain = fake_brain_rlx(root.root());
        let root = root.with_rlx(brain);
        let file = store_dir.root().join("store.json").display().to_string();
        let mut envs = vec![("RLXD_TEST_CONNECTOR_MAP_MS", "off")];
        if store {
            envs.push(("RLXD_TEST_SECRET_STORE", file.as_str()));
        }
        envs.extend_from_slice(more);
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

/// The record of names, in the home.
fn record(homes: &Homes) -> PathBuf {
    homes.home.root().join("rlxd").join("secrets-set.json")
}

/// #4969 (B2): the record of which secrets are set fails closed. One that cannot be
/// written fails `env.set`, and nothing is kept; one that cannot be read never reads as
/// "none set": the brain says which are, or every start and `env.get` fails.
#[test]
fn the_record_of_names_fails_closed_when_it_cannot_be_written_or_read() {
    let homes = Homes::new("hello", true);
    // Cannot be written (a folder in its place): env.set fails, and the store has nothing.
    std::fs::create_dir_all(record(&homes)).unwrap();
    let refused = homes.set(&json!({"ANTHROPIC_API_KEY": VALUE}));
    assert_eq!(refused.error_code(), "internal", "{refused:?}");
    assert!(!format!("{refused:?}").contains(VALUE));
    assert!(
        !format!("{refused:?}").contains("\"set\""),
        "never said set: {refused:?}"
    );
    assert_eq!(
        homes.stored(),
        json!({}),
        "nothing kept that the record misses"
    );
    std::fs::remove_dir(record(&homes)).unwrap();
    assert_eq!(
        homes.set(&json!({"ANTHROPIC_API_KEY": VALUE})).code(),
        Some(0)
    );

    // Cannot be read: the brain says which are set, and the record is written again.
    homes.home.stop();
    std::fs::write(record(&homes), "not a record").unwrap();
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
    let rewritten = std::fs::read_to_string(record(&homes)).unwrap();
    assert!(rewritten.contains("ANTHROPIC_API_KEY"), "{rewritten}");

    // A folder again, and no brain: nothing reads as "none set".
    homes.home.stop();
    std::fs::remove_file(record(&homes)).unwrap();
    std::fs::create_dir_all(record(&homes)).unwrap();
    std::fs::write(homes.flag("down"), "").unwrap();
    homes.home.start_dev();
    let get = homes.home.rlxd(&["call", "env.get"]);
    assert_eq!(get.error_code(), "secret_unavailable", "{get:?}");
    // A values-only env.set then is refused whole, before it changes anything (#4991's c).
    let refused = homes.set(&json!({"ANTHROPIC_MODEL": "claude-test"}));
    assert_eq!(refused.error_code(), "secret_unavailable", "{refused:?}");
    let env_json = std::fs::read_to_string(homes.home.root().join("rlxd").join("env.json"))
        .unwrap_or_default();
    assert!(!env_json.contains("ANTHROPIC_MODEL"), "applied: {env_json}");
    let (events, start) = homes.run();
    let (end, data) = last_type(&events);
    assert_eq!(end, "run.failed", "{events:#?}");
    assert_eq!(data["reason"], "secret_unavailable", "{data:#}");
    assert!(
        start.is_none(),
        "a run started without knowing its secrets: {start:?}"
    );
}

/// #4969 (N1): `status`'s probe, a connector's login and a connectors' read never start
/// Claude Code without a secret the app set: each fails `secret_unavailable`.
#[test]
fn the_probe_a_login_and_a_read_never_start_without_their_secret() {
    let accounts = TestHome::new();
    let listed = accounts.root().join("accounts.json");
    std::fs::write(&listed, json!([{"slot": 1, "login": "mark-1"}]).to_string()).unwrap();
    let listed = listed.display().to_string();
    let homes = Homes::with(
        "hello",
        true,
        &[
            ("RLXD_TEST_ACCOUNTS", listed.as_str()),
            ("RLXD_TEST_CONNECTORS_NO_TURN", "1"),
            // rlx run beside it, as on native Windows: no start of Claude Code's.
            ("RLXD_TEST_READS_AUTOSTART", "1"),
        ],
    );
    assert_eq!(
        homes.set(&json!({"ANTHROPIC_API_KEY": VALUE})).code(),
        Some(0)
    );
    std::fs::write(homes.flag("locked"), "").unwrap();
    let starts = homes.starts().len();
    // status's probe, after a restart: not probed, and says why.
    homes.home.stop();
    homes.home.start_dev();
    eventually("the probe says why it did not run", || {
        homes.home.status()["claude"]["error"]
            .as_str()
            .is_some_and(|error| {
                error.contains("not probed") && error.contains("ANTHROPIC_API_KEY")
            })
    });
    // A connector's login.
    std::fs::write(homes.home.root().join("scenario"), "mcp-login").unwrap();
    let since = seq(&homes.home);
    let login = homes
        .home
        .rlxd(&["call", "connectors.login", r#"{"id":"claude.ai Slack"}"#]);
    assert_eq!(login.code(), Some(0), "{login:?}");
    let ended = homes.home.rlxd(&[
        "events",
        "--topics",
        "connector",
        "--since",
        &since.to_string(),
        "--until",
        "connector.login.done,connector.login.error",
        "--timeout",
        "30",
    ]);
    let error = ended
        .lines()
        .into_iter()
        .find(|e| e["type"] == "connector.login.error")
        .unwrap_or_else(|| panic!("{ended:?}"));
    assert_eq!(error["data"]["code"], "secret_unavailable", "{error}");
    // A connectors' read (discovery, no turn).
    std::fs::write(homes.home.root().join("scenario"), "mcp-accounts").unwrap();
    let read = homes
        .home
        .rlxd(&["call", "connectors.list", r#"{"refresh":true,"account":1}"#]);
    assert_eq!(read.error_code(), "secret_unavailable", "{read:?}");
    assert_eq!(homes.starts().len(), starts, "no Claude Code started");
}

/// #4969 (N1): a brain of protocol 1, which has no secret methods, is refused by name.
#[test]
fn a_brain_of_protocol_1_is_refused_and_keeps_no_secret() {
    let homes = Homes::new("hello", true);
    std::fs::write(homes.flag("protocol1"), "").unwrap();
    let pid = homes.home.status()["brain"]["pid"].as_u64().unwrap();
    kill_hard(pid);
    eventually("the protocol-1 brain is refused", || {
        homes.home.status()["brain"]["error"]["code"] == "brain_incompatible"
    });
    let brain = homes.home.status()["brain"].clone();
    assert_eq!(brain["error"]["detail"]["rlxd"], json!([2]), "{brain}");
    let refused = homes.set(&json!({"ANTHROPIC_API_KEY": VALUE}));
    assert_eq!(refused.error_code(), "secret_unavailable", "{refused:?}");
    assert_eq!(homes.stored(), json!({}));
}

/// #4969 (N1): an ordinary PTY never gets a secret the app set: only Claude Code does.
#[test]
fn an_ordinary_pty_never_gets_a_secret() {
    let homes = Homes::new("hello", true);
    assert_eq!(
        homes.set(&json!({"ANTHROPIC_API_KEY": VALUE})).code(),
        Some(0)
    );
    let argv = if cfg!(windows) {
        json!([
            "cmd",
            "/c",
            "if defined ANTHROPIC_API_KEY (echo K=set) else (echo K=unset)"
        ])
    } else {
        json!([
            "sh",
            "-c",
            "if [ -n \"${ANTHROPIC_API_KEY+x}\" ]; then echo K=set; else echo K=unset; fi"
        ])
    };
    let spawned = homes.home.rlxd(&[
        "call",
        "pty.spawn",
        &json!({"argv": argv, "cols": 80, "rows": 24}).to_string(),
    ]);
    assert_eq!(spawned.code(), Some(0), "{spawned:?}");
    let id = spawned.data()["pty_id"].as_str().unwrap().to_owned();
    let screen = || {
        homes
            .home
            .rlxd(&["call", "pty.screen", &json!({ "pty_id": id }).to_string()])
            .data()["text"]
            .as_str()
            .unwrap_or_default()
            .to_owned()
    };
    eventually("the program says what it got", || screen().contains("K="));
    assert!(screen().contains("K=unset"), "{}", screen());
}

/// #4991 (RM5): a secret removed from the store whose record cannot be written fails the
/// env.set (`internal`), and the record still names it: every start then fails
/// `secret_unavailable`, never runs as if it were never set.
#[test]
fn a_remove_whose_record_cannot_be_written_fails_and_starts_fail_closed() {
    let homes = Homes::new("hello", true);
    assert_eq!(
        homes.set(&json!({"ANTHROPIC_API_KEY": VALUE})).code(),
        Some(0)
    );
    std::fs::remove_file(record(&homes)).unwrap();
    std::fs::create_dir_all(record(&homes)).unwrap();
    let refused = homes.set(&json!({"ANTHROPIC_API_KEY": null}));
    assert_eq!(refused.error_code(), "internal", "{refused:?}");
    assert_eq!(homes.stored(), json!({}), "the store let it go");
    assert_eq!(
        homes.env_get()["secrets"],
        json!({"ANTHROPIC_API_KEY": "set"})
    );
    let (events, start) = homes.run();
    let (end, data) = last_type(&events);
    assert_eq!(end, "run.failed", "{events:#?}");
    assert_eq!(data["reason"], "secret_unavailable", "{data:#}");
    assert!(start.is_none(), "{start:?}");
}
