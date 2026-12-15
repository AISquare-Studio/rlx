//! #48 (hub #2651, ruled #4436): every child rlxd starts gets nothing of rlxd's own
//! environment but the allowlist (`rlxd::child_env`), then `RLX_HOME` and what rlxd adds:
//! the app's values (`env.set`), the account's, the run's own. #4118's canary, a
//! `CLAUDE_CODE_MESSAGING_TOKEN` in rlxd's environment, reaches none of them, and rlxd's
//! log names it as left out, never its value.
//!
//! Here: a run's Claude Code, a connector sign-in's (its PTY), and an ordinary PTY, on
//! every OS. The connectors' reads (discovery, the one-turn probe, an identity read,
//! `connectors.call`) and the brain carry the same canary in their own suites
//! (connector_map.rs, connector_identity.rs, connectors_call.rs, brain.rs).

mod common;

use common::runs::{
    CANARY, assert_canary_reached_no_start, fixture_log, gated_start, home_with_scenario_file_in,
    seq,
};
use common::{TestHome, eventually};
use serde_json::{Value, json};

/// Windows' machine and user names on the allowlist there alone (hub #4688).
const WINDOWS_TEN: [&str; 10] = [
    "PSModulePath",
    "SystemDrive",
    "USERNAME",
    "USERDOMAIN",
    "COMPUTERNAME",
    "HOMEDRIVE",
    "HOMEPATH",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    "OS",
];

/// A Claude Code secret in rlxd's own environment (hub #4527): never inherited.
const API_KEY: (&str, &str) = ("ANTHROPIC_API_KEY", "sk-ant-inherited-canary-81c2");

/// Variables on the allowlist that a check sets on rlxd, beside what the test's own
/// environment gives it: each must reach the run.
fn allowlisted(root: &std::path::Path) -> Vec<(&'static str, String)> {
    let nowhere = root.join("no-ca").display().to_string();
    let mut set = vec![
        ("LC_RLXD_CHECK", "1".to_owned()),
        ("NO_PROXY", "kept.invalid".to_owned()),
        ("TZ", "UTC".to_owned()),
        ("SSL_CERT_DIR", nowhere.clone()),
        ("NODE_EXTRA_CA_CERTS", nowhere.clone()),
        ("REQUESTS_CA_BUNDLE", nowhere),
        // A user's telemetry opt-outs (#84).
        ("DO_NOT_TRACK", "1".to_owned()),
        ("AISQUARE_NO_TELEMETRY", "1".to_owned()),
    ];
    if cfg!(target_os = "linux") {
        set.push(("XDG_RLXD_CHECK", "1".to_owned()));
    }
    set
}

/// Whether `names` holds `name`: on Windows whatever its case.
fn holds(names: &[Value], name: &str) -> bool {
    names.iter().filter_map(Value::as_str).any(|each| {
        if cfg!(windows) {
            each.eq_ignore_ascii_case(name)
        } else {
            each == name
        }
    })
}

fn task() -> Value {
    json!({"kind": "task", "prompt": "x", "mount": {"kind": "no_tools"},
        "space": "default", "persist_session": false})
}

/// The start in the fixture log whose command line `is`.
fn start_where(home: &TestHome, is: impl Fn(&[Value]) -> bool) -> Value {
    let log = fixture_log(home);
    log["starts"]
        .as_array()
        .unwrap()
        .iter()
        .find(|start| is(start["argv"].as_array().unwrap()))
        .cloned()
        .unwrap_or_else(|| panic!("no such start: {log:#}"))
}

#[test]
fn a_run_and_a_sign_in_get_the_allowlist_and_the_apps_values_never_the_canary() {
    let root = TestHome::new();
    let own_config = root.root().join("rlxd-own-config").display().to_string();
    let probes = allowlisted(root.root());
    // rlxd's own: the canary, a Claude Code secret and a selector (never inherited, hub
    // #4527), and a CLAUDE_CONFIG_DIR, none of which may reach a child.
    let mut envs: Vec<(&str, &str)> = vec![
        CANARY,
        API_KEY,
        ("ANTHROPIC_BASE_URL", "https://inherited.invalid"),
        ("CLAUDE_CONFIG_DIR", own_config.as_str()),
    ];
    // Windows' machine and user names (hub #4688): on macOS and Linux, set here and never
    // passed on; on Windows the test's own environment has them, and each must arrive.
    if !cfg!(windows) {
        envs.extend(WINDOWS_TEN.iter().map(|name| (*name, "rlxd-check")));
    }
    envs.extend(probes.iter().map(|(name, value)| (*name, value.as_str())));
    let home = home_with_scenario_file_in(root, "hello", &envs);
    // The app's CLAUDE_CONFIG_DIR, which wins: rlxd's own reaches no child.
    let app_config = home.root().join("app-config").display().to_string();
    // And Claude Code's selectors, which come only from the app (hub #4527).
    let set = home.rlxd(&[
        "call",
        "--as-app",
        "env.set",
        &json!({ "CLAUDE_CONFIG_DIR": app_config, "ANTHROPIC_MODEL": "claude-test-model",
            "CLAUDE_CODE_USE_BEDROCK": "1" })
        .to_string(),
    ]);
    assert_eq!(set.code(), Some(0), "{set:?}");

    let (_, events) = gated_start(&home, &task(), 60).wait();
    assert!(
        events.iter().any(|e| e["type"] == "run.done"),
        "{events:#?}"
    );
    // A connector's sign-in, in its PTY.
    std::fs::write(home.root().join("scenario"), "mcp-login").unwrap();
    let since = seq(&home);
    let login = home.rlxd(&["call", "connectors.login", r#"{"id":"claude.ai Slack"}"#]);
    assert_eq!(login.code(), Some(0), "{login:?}");
    let ended = home.rlxd(&[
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
    assert_eq!(ended.code(), Some(0), "{ended:?}");

    assert!(assert_canary_reached_no_start(&home) >= 2);
    let run = start_where(&home, |argv| argv.iter().any(|arg| arg == "-p"));
    let names = run["env_names"].as_array().unwrap().clone();
    // Every allowlisted name rlxd has reaches the run: those set here, and the test's own.
    let mut expected: Vec<String> = probes.iter().map(|(name, _)| (*name).to_owned()).collect();
    let listed = rlxd::child_env::NAMES.iter().chain(if cfg!(windows) {
        rlxd::child_env::WINDOWS_NAMES
    } else {
        &[]
    });
    for name in listed {
        // What the test's environment gives rlxd (TestHome passes it on, HOME and PATH
        // included, but none of its own `AISQUARE_*`: an agent's identity).
        if !name.starts_with("AISQUARE_") && std::env::var_os(name).is_some_and(|v| !v.is_empty()) {
            expected.push((*name).to_owned());
        }
    }
    for name in &expected {
        assert!(
            holds(&names, name),
            "{name} did not reach the run: {names:?}"
        );
    }
    assert!(holds(&names, "RLX_HOME"), "{names:?}");
    for name in WINDOWS_TEN {
        let has = std::env::var_os(name).is_some_and(|v| !v.is_empty());
        if cfg!(windows) {
            assert!(
                !has || holds(&names, name),
                "{name} did not reach the run: {names:?}"
            );
        } else {
            assert!(
                !holds(&names, name),
                "{name} reached the run off Windows: {names:?}"
            );
        }
    }
    if cfg!(windows) {
        // A Windows runner has them: the check above is no empty one.
        assert!(
            WINDOWS_TEN
                .iter()
                .any(|name| std::env::var_os(name).is_some()),
            "none of the ten in the test's environment"
        );
    }
    assert_eq!(
        run["env"]["CLAUDE_CONFIG_DIR"],
        app_config.as_str(),
        "the app's value wins, rlxd's own never comes: {run:#}"
    );
    assert_eq!(
        run["env"]["ANTHROPIC_MODEL"], "claude-test-model",
        "{run:#}"
    );
    assert_eq!(run["env"]["CLAUDE_CODE_USE_BEDROCK"], "1", "{run:#}");
    for inherited in [API_KEY.0, "ANTHROPIC_BASE_URL"] {
        assert!(!holds(&names, inherited), "{inherited} reached the run");
    }
    let fixture = fixture_log(&home).to_string();
    assert!(
        !fixture.contains(API_KEY.1),
        "the inherited secret reached a child"
    );
    // The sign-in, as a run: the app's values, never the canary.
    let login = start_where(&home, |argv| argv.iter().any(|arg| arg == "login"));
    assert!(!holds(login["env_names"].as_array().unwrap(), CANARY.0));
    assert_eq!(
        login["env"]["CLAUDE_CONFIG_DIR"],
        app_config.as_str(),
        "{login:#}"
    );
}

#[test]
fn an_ordinary_ptys_process_never_gets_the_canary_on_any_os() {
    let home = TestHome::new().with_env(CANARY.0, CANARY.1);
    home.start();
    let argv = if cfg!(windows) {
        json!([
            "cmd",
            "/c",
            "(if defined CLAUDE_CODE_MESSAGING_TOKEN (echo T=set) else (echo T=unset)) & \
             (if defined RLX_HOME (echo H=set) else (echo H=unset))"
        ])
    } else {
        json!([
            "sh",
            "-c",
            "echo T=${CLAUDE_CODE_MESSAGING_TOKEN-unset}; echo H=${RLX_HOME:+set}"
        ])
    };
    let spawned = home.rlxd(&[
        "call",
        "pty.spawn",
        &json!({"argv": argv, "cols": 80, "rows": 24}).to_string(),
    ]);
    assert_eq!(spawned.code(), Some(0), "{spawned:?}");
    let id = spawned.data()["pty_id"].as_str().unwrap().to_owned();
    let screen = || {
        home.rlxd(&["call", "pty.screen", &json!({ "pty_id": id }).to_string()])
            .data()["text"]
            .as_str()
            .unwrap_or_default()
            .to_owned()
    };
    eventually("the program says what it got", || screen().contains("H="));
    let text = screen();
    assert!(text.contains("T=unset"), "{text}");
    assert!(text.contains("H=set"), "{text}");
    let log = home.log();
    assert!(!log.contains(CANARY.1), "the canary's value in rlxd's log");
}
