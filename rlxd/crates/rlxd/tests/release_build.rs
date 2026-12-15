//! What a release build leaves out. This builds rlxd as a release does (`cargo build
//! --release`, [`release_rlxd`]), without the features only rlxd's dev-dependency on
//! itself turns on, and checks against the test build the other tests run:
//!
//! - check 7 of task #22 (handoff 0.11.0, 7.3): no test-only methods, so `debug.emit` is
//!   `unknown_method`, and so is `debug.pty_panic` (#2479);
//! - handoff 0.11.0 rev 7, 5.1, "No dev mode in a release build": no `--gate-dev-mode`
//!   flag, `gate.dev_mode` in the config ignored, no marker in `rlxd --version` or in
//!   status, and not even the feature's name in the binary;
//! - no `fake-claude`: the runner tests' stand-in for Claude Code is a binary only the
//!   test-only `fake-claude` feature builds;
//! - no scheduler test clock: no `debug.clock_advance` or `debug.clock_set`, and
//!   `RLXD_TEST_CLOCK` is not read, so its jobs run on the system's clock;
//! - no fixtures' settings through to a child (#48): `RLXD_TEST_*` and `FAKE_CLAUDE_*`
//!   reach a test build's children alone, never a release build's;
//! - an unsigned rlx.app at its measured path pairs with a release build that was given no
//!   signer (#57), as an unsigned user install, and a build given a signer at build time
//!   refuses it;
//! - no test seam's variable at all (#80): no `RLXD_TEST_*` name found anywhere under
//!   `rlxd/crates`, read from the tree as the test runs, and not even the prefixes, in rlxd
//!   or rlxd-hook.

mod common;

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use common::{TestHome, eventually, release_rlxd};

#[test]
fn check_7_a_release_build_has_no_debug_methods() {
    let release = TestHome::new().with_binary(release_rlxd());
    release.start();
    let run = release.rlxd(&["call", "debug.emit", r#"{"count":1}"#]);
    assert_eq!(run.code(), Some(1), "{run:?}");
    assert_eq!(run.error_code(), "unknown_method");
    // Nor the method that makes a PTY's screen model panic.
    let panic = release.rlxd(&["call", "debug.pty_panic", r#"{"pty_id":"0","at":"output"}"#]);
    assert_eq!(panic.error_code(), "unknown_method", "{panic:?}");
    let hint = run.json()["error"]["hint"].as_str().unwrap().to_owned();
    assert!(
        hint.contains("events.subscribe") && !hint.contains("debug"),
        "the methods it serves: {hint}"
    );
    assert_eq!(
        release.status()["seq"],
        1,
        "it published daemon.started only"
    );

    // Nor the runner's test-only start with a scheduler job_id, nor the scheduler's
    // test clock.
    let run = release.rlxd(&["call", "debug.run_start", r#"{"job_id":"j"}"#]);
    assert_eq!(run.error_code(), "unknown_method", "{run:?}");
    for (method, params) in [
        ("debug.clock_advance", r#"{"seconds":60}"#),
        ("debug.clock_set", r#"{"at":"2030-01-01T00:00:00Z"}"#),
    ] {
        let run = release.rlxd(&["call", method, params]);
        assert_eq!(run.error_code(), "unknown_method", "{method}: {run:?}");
    }

    // Nor the tool-call gate's test-only hook route: its methods and the hidden hook
    // subcommand (5.1). Not even their names. (No test variable is in it either:
    // `a_release_build_names_no_test_variable`.)
    for (method, params) in [
        (
            "debug.pre_tool_use",
            r#"{"run_id":"r","attempt":1,"key":"k","stdin":{}}"#,
        ),
        ("debug.drop_hook_connections", "{}"),
    ] {
        let run = release.rlxd(&["call", method, params]);
        assert_eq!(run.error_code(), "unknown_method", "{method}: {run:?}");
    }
    let hook = release.rlxd(&[
        "__test-hook",
        "pre-tool-use",
        "--run",
        "r",
        "--attempt",
        "1",
    ]);
    assert_eq!(hook.code(), Some(2), "no such subcommand: {hook:?}");
    let bytes = std::fs::read(release_rlxd()).unwrap();
    for needle in [
        "debug.pre_tool_use",
        "debug.drop_hook_connections",
        "__test-hook",
        // The identity table's test entry (task #14, step 2): a release table holds none.
        "claude.ai Fixture",
        "mcp__claude_ai_Fixture__whoami",
    ] {
        assert_eq!(count(&bytes, needle), 0, "{needle} is in the release build");
    }

    // connectors.call is served, but has no route until the probe confirms it (5.3): no
    // capability, and no_route, even with the test build's switch set.
    let release = TestHome::new()
        .with_binary(release_rlxd())
        .with_env("RLXD_TEST_CONNECTORS_CALL", "1");
    release.start();
    let capabilities = release.status()["capabilities"].clone();
    assert!(
        !capabilities
            .as_array()
            .unwrap()
            .iter()
            .any(|c| c == "connectors.call"),
        "{capabilities}"
    );
    let call = release.rlxd(&[
        "call",
        "connectors.call",
        r#"{"run_id":"0f8e2d6c-3b1a-4c5d-9e7f-1a2b3c4d5e6f","connector":"claude.ai GitHub","tool":"mcp__claude_ai_GitHub__get_check_runs","input":{}}"#,
    ]);
    assert_eq!(call.error_code(), "no_route", "{call:?}");

    // Nor does the connectors' read with no turn (task #14): no capability, and a refresh
    // without allow_turn is no_route, even with the test build's switch set.
    let release = TestHome::new()
        .with_binary(release_rlxd())
        .with_env("RLXD_TEST_CONNECTORS_NO_TURN", "1");
    release.start();
    let capabilities = release.status()["capabilities"].clone();
    assert!(
        !capabilities
            .as_array()
            .unwrap()
            .iter()
            .any(|c| c == "connectors.no_turn"),
        "{capabilities}"
    );
    let refresh = release.rlxd(&["call", "connectors.list", r#"{"refresh":true}"#]);
    assert_eq!(refresh.error_code(), "no_route", "{refresh:?}");

    let test_build = TestHome::new();
    test_build.start();
    let run = test_build.rlxd(&["call", "debug.emit", r#"{"count":1}"#]);
    assert_eq!(run.code(), Some(0), "the test build has it: {run:?}");
    let run = test_build.rlxd(&["call", "debug.pty_panic", r#"{"pty_id":"0","at":"output"}"#]);
    assert_eq!(
        run.error_code(),
        "unknown_pty",
        "the test build has it: {run:?}"
    );
}

/// The manager's decision on #2641's licence note: every rlxd binary carries tmux's ISC
/// notice for each file ported from it, and `rlxd licenses` prints it, a release
/// build's as a test build's. Each file that says it is ported from tmux is named in it.
#[test]
fn a_release_build_carries_tmuxs_notice_for_every_ported_file() {
    let notices = std::fs::read_to_string(common::workspace().join("THIRD_PARTY_NOTICES")).unwrap();
    for binary in [
        release_rlxd(),
        std::path::PathBuf::from(env!("CARGO_BIN_EXE_rlxd")),
    ] {
        let run = TestHome::new()
            .with_binary(binary.clone())
            .rlxd(&["licenses"]);
        assert_eq!(run.code(), Some(0), "{binary:?}: {run:?}");
        assert_eq!(
            run.stdout, notices,
            "{binary:?} prints THIRD_PARTY_NOTICES as it is"
        );
    }
    let src = common::workspace().join("crates/rlxd/src");
    let mut ported = Vec::new();
    let mut dirs = vec![src.clone()];
    while let Some(dir) = dirs.pop() {
        for entry in std::fs::read_dir(&dir).unwrap() {
            let path = entry.unwrap().path();
            if path.is_dir() {
                dirs.push(path);
            } else if std::fs::read_to_string(&path).is_ok_and(|text| {
                text.lines().take(3).any(|line| {
                    line.contains("from tmux 3.8")
                        || line.contains("ported from the capture loop of tmux")
                })
            }) {
                ported.push(path);
            }
        }
    }
    assert!(ported.len() >= 6, "{ported:?}");
    for path in ported {
        let name = path
            .strip_prefix(common::workspace())
            .unwrap()
            .to_string_lossy()
            .replace('\\', "/");
        assert!(
            notices.contains(&format!("- rlxd/{name}:")),
            "{name} is not in THIRD_PARTY_NOTICES"
        );
    }
    for holder in [
        "Copyright (c) 2007 Nicholas Marriott",
        "Copyright (c) 2021 Will",
        "Copyright (c) 2022 Jeff Chiang",
        "Copyright (c) 2009 Jonathan Alvarado",
        "Copyright (c) 2023 Nicholas Marriott",
    ] {
        assert!(notices.contains(holder), "{holder}");
    }
    assert_eq!(
        notices.matches("Permission to use, copy, modify").count(),
        13
    );
}

#[test]
fn a_release_builds_scheduler_ignores_a_test_clock() {
    let release = TestHome::new()
        .with_binary(release_rlxd())
        .with_env("RLXD_TEST_CLOCK", "2030-01-01T00:00:00Z");
    release.start();
    let job = r#"{"job_id":"t1","type":"run","schedule":{"every_minutes":1},
        "run":{"kind":"task","prompt":"hi","mount":{"kind":"no_tools"}},"catch_up":"skip"}"#;
    let put = release.rlxd(&["call", "job.put", job]);
    assert_eq!(put.code(), Some(0), "{put:?}");
    let list = release.rlxd(&["call", "job.list", "{}"]);
    let next = list.data()["jobs"][0]["next_fire_at"]
        .as_str()
        .unwrap()
        .to_owned();
    assert!(!next.starts_with("2030"), "the system's clock: {next}");
}

#[test]
fn a_release_build_has_no_gate_dev_mode() {
    let version = env!("CARGO_PKG_VERSION");
    let binary = release_rlxd();
    let release = TestHome::new().with_binary(binary.clone());
    let run = release.rlxd(&["--version"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.stdout.trim_end(), format!("rlxd {version}"));

    // The flag is unknown: a usage error, and no rlxd was left running.
    let run = release.rlxd(&["serve", "--detach", "--gate-dev-mode"]);
    assert_eq!(run.code(), Some(2), "{run:?}");
    assert_eq!(release.rlxd(&["call", "status"]).code(), Some(3));

    // The config's key is ignored: the gate takes rlx's app at its install path only, so
    // this client, rlxd itself, can't make even the first pairing.
    std::fs::create_dir_all(release.root().join("rlxd")).unwrap();
    std::fs::write(
        release.root().join("rlxd").join("config.toml"),
        "[gate]\ndev_mode = true\n",
    )
    .unwrap();
    release.start();
    let status = release.status();
    assert_eq!(
        status["gate"], "unsigned app at its install path",
        "{status}"
    );
    assert_eq!(status["gate_trust"], "unsigned", "{status}");
    assert!(status.get("dev_features").is_none(), "{status}");
    assert!(release.log().contains("ignoring gate.dev_mode"));
    let run = release.rlxd(&["call", "gate.pair"]);
    assert_eq!(run.code(), Some(1), "{run:?}");
    assert_eq!(run.error_code(), "not_gate");
    assert!(!release.gate_json().exists(), "nothing was paired");

    // No test client either (rev 7, #2284): --as-app is no flag of call or events, a
    // usage error, and --help names neither it nor --gate-credential-file.
    for args in [
        &["call", "--as-app", "status"][..],
        &["events", "--as-app"][..],
    ] {
        let run = release.rlxd(args);
        assert_eq!(run.code(), Some(2), "{args:?}: {run:?}");
    }
    for args in [
        &["--help"][..],
        &["call", "--help"][..],
        &["events", "--help"][..],
    ] {
        let help = release.rlxd(args);
        assert_eq!(help.code(), Some(0), "{args:?}: {help:?}");
        for flag in ["--as-app", "--gate-credential-file"] {
            assert!(
                !help.stdout.contains(flag),
                "{args:?} names {flag}: {help:?}"
            );
        }
    }

    // Not even the feature's name, nor the test credential's file, is in the binary
    // (`strings rlxd | grep -cF ...`).
    let bytes = std::fs::read(&binary).unwrap();
    for needle in [
        &b"gate-dev-mode"[..],
        &b"test-gate-credential"[..],
        &b"--as-app"[..],
        // Nor the signer's build-time variables: `option_env!` reads them at build only,
        // and a name here would be a run-time read (#57).
        &b"RLXD_MACOS_TEAM_ID"[..],
        &b"RLXD_WINDOWS_SIGNER_SUBJECT"[..],
        &b"RLXD_WINDOWS_SIGNER_ISSUER"[..],
    ] {
        assert_eq!(
            bytes.windows(needle.len()).filter(|w| *w == needle).count(),
            0,
            "{}",
            String::from_utf8_lossy(needle)
        );
    }

    // The test build has it all, and says so.
    let test_build = TestHome::new();
    let help = test_build.rlxd(&["call", "--help"]);
    assert!(help.stdout.contains("--as-app"), "{help:?}");
    let run = test_build.rlxd(&["--version"]);
    assert_eq!(
        run.stdout.trim_end(),
        format!("rlxd {version} (dev: gate-dev-mode)")
    );
    test_build.start_dev();
    let status = test_build.status();
    assert_eq!(status["gate"], "dev mode (unsigned app accepted)");
    assert_eq!(status["dev_features"], serde_json::json!(["gate-dev-mode"]));
}

#[test]
fn a_release_build_has_no_fake_claude() {
    // Every binary of the package that a release build makes, as `cargo build --release
    // -p rlxd --bins` makes them: fake-claude and the PTY tests' ticker need the test-only
    // feature, so neither is one.
    let built = &common::release_build().binaries;
    assert!(built.iter().any(|name| name == "rlxd"), "{built:?}");
    for test_only in ["fake-claude", "ticker"] {
        assert!(!built.iter().any(|name| name == test_only), "{built:?}");
    }
}

/// #80: no test seam's variable is in a release build, in rlxd or in rlxd-hook. Not one
/// of the `RLXD_TEST_*` names under `rlxd/crates`, read from the tree as this runs, so a
/// seam is checked as soon as it is written. Nor the prefixes, rlxd's and fake-claude's
/// (`child_env.rs`'s `TEST_PREFIXES`), so a name a test build put together as it ran
/// would be found too. Every one is read behind `debug-methods`, `gate-test-requirement`
/// or `cfg(test)`; this checks that what a release ships holds none of them.
#[test]
fn a_release_build_names_no_test_variable() {
    let names = test_variables();
    // The walk read the tree: rlxd's own seams, a seam of another feature, a test's, and
    // fake-claude's.
    for name in [
        "RLXD_TEST_HOOK",
        "RLXD_TEST_GATE_REQUIREMENT",
        "RLXD_TEST_X",
        "RLXD_TEST_SECRET_STORE",
        "RLXD_TEST_WATCH_LINGER_MS",
    ] {
        assert!(names.contains_key(name), "{name} not found: {names:?}");
    }
    let executables = &common::release_build().executables;
    assert_eq!(executables.len(), 2, "rlxd and rlxd-hook: {executables:?}");
    for executable in executables {
        let bytes = std::fs::read(executable).unwrap();
        let found: Vec<String> = names
            .iter()
            .filter(|(name, _)| count(&bytes, name) > 0)
            .map(|(name, file)| format!("{name} (named in {})", file.display()))
            .collect();
        assert!(found.is_empty(), "{}: {found:#?}", executable.display());
        for prefix in ["RLXD_TEST_", "FAKE_CLAUDE_"] {
            assert_eq!(
                count(&bytes, prefix),
                0,
                "{prefix} is in {}",
                executable.display()
            );
        }
    }
}

/// Every `RLXD_TEST_*` name in a file under `rlxd/crates` (sources, tests, fixtures, every
/// crate), each with the first file found to name it.
fn test_variables() -> BTreeMap<String, PathBuf> {
    let crates = Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .expect("rlxd/crates");
    let mut names = BTreeMap::new();
    let mut dirs = vec![crates.to_path_buf()];
    while let Some(dir) = dirs.pop() {
        let mut entries: Vec<_> = std::fs::read_dir(&dir)
            .unwrap()
            .map(|entry| entry.unwrap())
            .collect();
        entries.sort_by_key(std::fs::DirEntry::path);
        for entry in entries {
            let kind = entry.file_type().unwrap();
            if kind.is_dir() {
                dirs.push(entry.path());
            } else if kind.is_file() {
                for name in names_in(&std::fs::read(entry.path()).unwrap()) {
                    names.entry(name).or_insert_with(|| entry.path());
                }
            }
        }
    }
    names
}

/// The `RLXD_TEST_*` names in `bytes`: the prefix and the capitals, digits and `_` that
/// follow it, less any `_` they end with. The bare prefix names nothing.
fn names_in(bytes: &[u8]) -> Vec<String> {
    const PREFIX: &[u8] = b"RLXD_TEST_";
    let mut names = Vec::new();
    let mut at = 0;
    while let Some(found) = bytes[at..].windows(PREFIX.len()).position(|w| w == PREFIX) {
        let start = at + found;
        let mut end = start + PREFIX.len();
        while bytes
            .get(end)
            .is_some_and(|b| b.is_ascii_uppercase() || b.is_ascii_digit() || *b == b'_')
        {
            end += 1;
        }
        at = end;
        let name = std::str::from_utf8(&bytes[start..end])
            .expect("ASCII")
            .trim_end_matches('_');
        if name.len() > PREFIX.len() {
            names.push(name.to_owned());
        }
    }
    names
}

#[test]
fn a_test_variables_name_is_read_whole() {
    assert_eq!(
        names_in(b"x RLXD_TEST_SLOW_INIT=a:1, \"RLXD_TEST_\" RLXD_TEST_HOOK_ RLXD_TEST_X"),
        ["RLXD_TEST_SLOW_INIT", "RLXD_TEST_HOOK", "RLXD_TEST_X"]
    );
    assert!(names_in(b"RLXD_TEST_").is_empty());
    assert!(names_in(b"RLXD_TEST_lower").is_empty());
}

/// How many times `needle` is in `bytes`.
fn count(bytes: &[u8], needle: &str) -> usize {
    bytes
        .windows(needle.len())
        .filter(|w| *w == needle.as_bytes())
        .count()
}

/// What a PTY of `home`'s rlxd says it got of the fixtures' two settings, planted in
/// rlxd's own environment: `R=` and `F=`, `set` or `unset`.
fn fixture_settings_a_pty_gets(home: &TestHome) -> String {
    let argv = if cfg!(windows) {
        serde_json::json!([
            "cmd",
            "/c",
            "(if defined RLXD_TEST_X (echo R=set) else (echo R=unset)) & \
             (if defined FAKE_CLAUDE_X (echo F=set) else (echo F=unset))"
        ])
    } else {
        serde_json::json!([
            "sh",
            "-c",
            "if [ -n \"${RLXD_TEST_X+x}\" ]; then echo R=set; else echo R=unset; fi; \
             if [ -n \"${FAKE_CLAUDE_X+x}\" ]; then echo F=set; else echo F=unset; fi"
        ])
    };
    let spawned = home.rlxd(&[
        "call",
        "pty.spawn",
        &serde_json::json!({"argv": argv, "cols": 80, "rows": 24}).to_string(),
    ]);
    assert_eq!(spawned.code(), Some(0), "{spawned:?}");
    let id = spawned.data()["pty_id"].as_str().unwrap().to_owned();
    let screen = || {
        home.rlxd(&[
            "call",
            "pty.screen",
            &serde_json::json!({ "pty_id": id }).to_string(),
        ])
        .data()["text"]
            .as_str()
            .unwrap_or_default()
            .to_owned()
    };
    eventually("the program says what it got", || screen().contains("F="));
    screen()
}

/// #48: a test build passes the fixtures' settings (`RLXD_TEST_*`, `FAKE_CLAUDE_*`) to a
/// child, so the tests can set fake-claude up; a release build never does, and its log
/// names them among what it left out. Its rlxd runs as on a CI runner, `CI` set, so the
/// log's other line about children (#84) is there too, as it is on CI.
#[test]
fn a_release_build_passes_no_fixtures_settings_to_a_child() {
    let planted = |home: TestHome| {
        home.with_env("RLXD_TEST_X", "planted")
            .with_env("FAKE_CLAUDE_X", "planted")
    };
    let release = planted(TestHome::new().with_binary(release_rlxd())).with_env("CI", "true");
    release.start();
    let text = fixture_settings_a_pty_gets(&release);
    assert!(text.contains("R=unset"), "{text}");
    assert!(text.contains("F=unset"), "{text}");
    let log = release.log();
    assert!(log.contains("telemetry: CI is set"), "{log}");
    // The line that names what was left out, by what it says, wherever it is.
    let left_out = log
        .lines()
        .find(|line| line.contains("are left out of every child's:"))
        .unwrap_or_else(|| panic!("no line naming what was left out: {log}"));
    for name in ["RLXD_TEST_X", "FAKE_CLAUDE_X"] {
        assert!(left_out.contains(name), "{name} not named: {left_out}");
    }
    assert!(!log.contains("planted"), "a value in the log");
    // The test build, which the other tests run, passes them: so the check can tell.
    let test = planted(TestHome::new());
    test.start();
    let text = fixture_settings_a_pty_gets(&test);
    assert!(text.contains("R=set"), "{text}");
    assert!(text.contains("F=set"), "{text}");
}

#[test]
fn a_signer_named_in_rlxds_environment_changes_nothing() {
    // The signer is a build-time value (#57): a release rlxd whose environment names one at
    // run time is the unsigned build it was built as, and says so.
    let release = TestHome::new()
        .with_binary(release_rlxd())
        .with_env("RLXD_MACOS_TEAM_ID", "RLXDTEST01")
        .with_env("RLXD_WINDOWS_SIGNER_SUBJECT", "CN=rlxd signer-set test")
        .with_env("RLXD_WINDOWS_SIGNER_ISSUER", "CN=rlxd signer-set test");
    release.start();
    let status = release.status();
    assert_eq!(status["gate_trust"], "unsigned", "{status}");
    assert_eq!(
        status["gate"], "unsigned app at its install path",
        "{status}"
    );
}

/// Copies `binary` to `to` as rlx's app's executable: made 0755, and each folder made for
/// it 0755, so no umask leaves them writable to others. An x86_64 macOS build, which the
/// linker doesn't sign, is signed ad hoc as rlx's app ships.
fn install_app(binary: &Path, to: &Path) {
    let folder = to.parent().unwrap();
    std::fs::create_dir_all(folder).unwrap();
    // `copy_executable` keeps a Linux program from being started while it is written
    // (ETXTBSY); Windows has no such race, and no such helper.
    #[cfg(unix)]
    common::copy_executable(binary, to);
    #[cfg(windows)]
    std::fs::copy(binary, to).unwrap();
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode =
            |path: &Path| std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o755));
        mode(to).unwrap();
        // Its folder, and in a bundle each folder up to `rlx.app`.
        let bundle = folder.ancestors().find(|dir| dir.ends_with("rlx.app"));
        for dir in folder.ancestors() {
            if bundle.is_none() && dir != folder {
                break;
            }
            mode(dir).unwrap();
            if Some(dir) == bundle {
                break;
            }
        }
    }
    if cfg!(all(target_os = "macos", target_arch = "x86_64")) {
        let signed = std::process::Command::new("codesign")
            .args(["--force", "--sign", "-", "--identifier", "rlxapp"])
            .arg(to)
            .status()
            .unwrap();
        assert!(signed.success());
    }
}

/// `app`'s first pairing with `home`'s rlxd, which must pass as an unsigned user install,
/// and its hello as the app with the credential.
fn pairs_as_a_user_install(home: &TestHome, app: &Path) {
    let status = home.status();
    assert_eq!(
        status["gate"], "unsigned app at its install path",
        "{status}"
    );
    assert_eq!(status["gate_trust"], "unsigned", "{status}");
    // A first unsigned_user pairing waits for a confirm from outside the app: the user on
    // the host's, with the code it shows. It is pinned by the hash of the code the app runs
    // (#57 part 3, handoff 5.1): on macOS the kernel's cdhash, elsewhere its file's SHA-256.
    let run = home.pair_confirmed(app, &["call", "gate.pair"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.data()["trust"], "unsigned_user", "{run:?}");
    let pinned_by = if cfg!(target_os = "macos") {
        "cdhash"
    } else {
        "sha256"
    };
    assert_eq!(run.data()["pin"]["kind"], pinned_by, "{run:?}");
    let credential = run.data()["gate_credential"].as_str().unwrap().to_owned();
    let hello = [
        "call",
        "--role",
        "app",
        "--gate-credential",
        &credential,
        "status",
    ];
    let run = home.run_of(app, &hello);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.data()["gate_holder_trust"], "unsigned_user", "{run:?}");
    assert_eq!(
        home.rlxd(&hello).error_code(),
        "not_gate",
        "rlxd's own client"
    );
}

#[cfg(windows)]
#[test]
fn a_release_build_pairs_an_unsigned_app_at_its_per_user_install() {
    // The NSIS installer's %LOCALAPPDATA%\rlx\rlxapp.exe, %LOCALAPPDATA% being the
    // release rlxd's own: here, a folder in the test's home.
    let binary = release_rlxd();
    let home = TestHome::new().with_binary(binary.clone());
    let local = home.root().join("LocalAppData");
    let app = local.join("rlx").join("rlxapp.exe");
    install_app(&binary, &app);
    let home = home.with_env("LOCALAPPDATA", &local.display().to_string());
    home.start();
    pairs_as_a_user_install(&home, &app);
    // With %LOCALAPPDATA% unset, the install can't be resolved, and nothing passes.
    let unset = TestHome::new()
        .with_binary(binary)
        .with_env("LOCALAPPDATA", "");
    unset.start();
    let run = unset.run_of(&app, &["call", "gate.pair"]);
    assert_eq!(run.error_code(), "not_gate", "{run:?}");
    assert!(
        unset
            .log()
            .contains("names an environment variable that is unset")
    );
}

#[cfg(target_os = "linux")]
#[test]
fn a_release_build_pairs_an_unsigned_appimage_by_its_name() {
    // The AppImage runs usr/bin/rlxapp from its mount; with no package installed, Linux's
    // weaker guarantee: the uid and the binary's name.
    if Path::new("/usr/bin/rlxapp").exists() {
        eprintln!("skipped: rlx's app is installed from a package here, so no AppImage passes");
        return;
    }
    let binary = release_rlxd();
    let home = TestHome::new().with_binary(binary.clone());
    let app = home
        .root()
        .join("mount")
        .join("usr")
        .join("bin")
        .join("rlxapp");
    install_app(&binary, &app);
    home.start();
    pairs_as_a_user_install(&home, &app);
}

#[cfg(target_os = "macos")]
#[test]
fn a_release_build_pairs_an_unsigned_app_in_applications() {
    // /Applications/rlx.app, the only macOS install. Only in CI, and only when there is
    // none: the owner's /Applications is never touched, and only what this test makes is
    // removed, a panic included.
    let bundle = Path::new("/Applications/rlx.app");
    if std::env::var_os("CI").is_none() {
        eprintln!("skipped: it installs /Applications/rlx.app, so it runs in CI only");
        return;
    }
    if bundle.exists() {
        eprintln!("skipped: /Applications/rlx.app exists, and this test removes only its own");
        return;
    }
    struct Made<'a>(&'a Path);
    impl Drop for Made<'_> {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(self.0);
        }
    }
    std::fs::create_dir(bundle).unwrap();
    let _made = Made(bundle);
    let app = bundle.join("Contents").join("MacOS").join("rlxapp");
    let binary = release_rlxd();
    install_app(&binary, &app);
    let home = TestHome::new().with_binary(binary);
    home.start();
    pairs_as_a_user_install(&home, &app);
}

#[cfg(any(target_os = "macos", windows))]
#[test]
fn a_build_given_a_signer_refuses_an_unsigned_app() {
    // A signer set at build time (test values) requires the signature: an unsigned app
    // passes no more, wherever it is, and nothing falls back to unsigned.
    let envs: &[(&str, &str)] = if cfg!(windows) {
        &[
            ("RLXD_WINDOWS_SIGNER_SUBJECT", "CN=rlxd signer-set test"),
            ("RLXD_WINDOWS_SIGNER_ISSUER", "CN=rlxd signer-set test"),
        ]
    } else {
        &[("RLXD_MACOS_TEAM_ID", "RLXDTEST01")]
    };
    let signed = common::signer_set_rlxd(envs);
    let home = TestHome::new().with_binary(signed.clone());
    let local = home.root().join("LocalAppData");
    let app = if cfg!(windows) {
        local.join("rlx").join("rlxapp.exe")
    } else {
        home.root()
            .join("Applications")
            .join("rlx.app")
            .join("Contents")
            .join("MacOS")
            .join("rlxapp")
    };
    install_app(&signed, &app);
    let home = home.with_env("LOCALAPPDATA", &local.display().to_string());
    home.start();
    let status = home.status();
    assert_eq!(status["gate"], "signed app only", "{status}");
    assert_eq!(status["gate_trust"], "signed", "{status}");
    let run = home.run_of(&app, &["call", "gate.pair"]);
    assert_eq!(run.error_code(), "not_gate", "{run:?}");
    // No hash pin in such a build (#57 part 3): the refusal says a signature is required,
    // and nothing was left pending for a confirm.
    assert_eq!(
        run.json()["error"]["detail"]["reason"],
        "signature_required",
        "{run:?}"
    );
    assert!(!run.stderr.contains("pending request"), "{run:?}");
    let log = home.log();
    let why = if cfg!(windows) {
        "signature does not verify"
    } else {
        "does not satisfy the gate's requirement"
    };
    assert!(log.contains(why), "{log}");
    assert!(!home.gate_json().exists(), "nothing was paired");
}
