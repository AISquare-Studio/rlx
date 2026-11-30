//! The Linux gate peer check (handoff 0.10.3 rev 6, 5.1 Accept, "Linux"; task acceptance
//! 4), with rlxd outside dev mode:
//!
//! ```text
//! cargo test -p rlxd --features gate-test-requirement --test gate_peer_linux
//! ```
//!
//! The expected binary is this test binary, which `RLXD_TEST_GATE_INSTALL` names as a user
//! install (#57: rlx's app is unsigned, and Linux has no signer), so a connection the test
//! opens itself is the control. It fails, and doesn't skip, on a kernel older than 6.5,
//! where rlxd has no `SO_PEERPIDFD` to log. `RLXD_TEST_FORCE_PIN` makes rlxd pin as an
//! older kernel would.
//!
//! The other-uid check runs its client as root through `sudo -n`, and the packaged
//! install's check installs a root-owned copy the same way. Where that needs a password
//! they are skipped, with a note, unless `RLXD_GATE_PEER_REQUIRED` is set, as in CI,
//! where they fail instead.
#![cfg(target_os = "linux")]
#![allow(unsafe_code)]

mod common;
mod fd_passing;

use std::os::fd::{AsRawFd, RawFd};
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::time::Duration;

use common::TestHome;
use fd_passing::{raw_hello, receive_fd, send_fd};
use rlxd_client::proto::{HelloParams, Role};
use rlxd_client::{Connection, Home};
use serde_json::{Value, json};

/// Set in the helper process: the descriptor to pass its connection over.
const HELPER_FD: &str = "RLXD_GATE_HELPER_FD";
/// Set in the helper process: the credential its control hello presents.
const HELPER_CREDENTIAL: &str = "RLXD_GATE_HELPER_CREDENTIAL";

/// A fresh home whose rlxd, outside dev mode, expects this test binary as the app, a user
/// install of one file: the binary itself, made 0755 so no umask leaves it writable.
fn home() -> TestHome {
    install_of("user")
}

/// [`home`], this test binary installed as a `class` install.
fn install_of(class: &str) -> TestHome {
    use std::os::unix::fs::PermissionsExt;
    let me = std::env::current_exe().unwrap();
    std::fs::set_permissions(&me, std::fs::Permissions::from_mode(0o755)).unwrap();
    let install = format!("{class}|{}|{}", me.display(), me.display());
    TestHome::new().with_env("RLXD_TEST_GATE_INSTALL", &install)
}

/// Whether `sudo -n` runs here; when it doesn't, why the test is skipped, or a failure
/// where `RLXD_GATE_PEER_REQUIRED` says it must.
fn sudo(why: &str) -> bool {
    let required = std::env::var_os("RLXD_GATE_PEER_REQUIRED").is_some();
    let sudo = std::process::Command::new("sudo")
        .args(["-n", "true"])
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .is_ok_and(|s| s.success());
    if !sudo {
        assert!(!required, "sudo -n is required here, {why}");
        eprintln!("skipped: sudo -n needs a password here, so nothing can run {why}");
    }
    sudo
}

/// A connection from this process, after a `hello` as `role`: its reply envelope too.
fn connect(root: &Path, role: Role, credential: Option<&str>) -> (Connection, Value) {
    let home = Home::at(root);
    let token = std::fs::read_to_string(home.token()).unwrap();
    let mut connection = Connection::open(&home).unwrap();
    let mut hello = HelloParams::new(token.trim(), "gate-peer-linux", "0", role).unwrap();
    if let Some(credential) = credential {
        hello = hello.with_gate_credential(credential).unwrap();
    }
    let reply = connection.hello(&hello).unwrap();
    (connection, serde_json::from_str(&reply.line).unwrap())
}

fn call(connection: &mut Connection, method: &str, params: Value) -> Value {
    let Value::Object(params) = params else {
        panic!("params must be an object")
    };
    let reply = connection.request(method, params).unwrap();
    serde_json::from_str(&reply.line).unwrap()
}

/// `reply`, `gate.pair`'s on `connection`, or, when it waits for a confirm (an
/// unsigned_user app's first pairing, #57 part 3), what `gate.pair_wait` there gives once
/// the user on the host confirms it, on a connection of its own, with its code.
fn confirmed(root: &Path, connection: &mut Connection, reply: Value) -> Value {
    if reply["data"]["status"] != "pending" {
        return reply;
    }
    let (mut host, hello) = connect(root, Role::Cli, None);
    assert_eq!(hello["ok"], true, "{hello}");
    let answer = json!({"request_id": reply["data"]["request_id"], "approve": true,
        "code": reply["data"]["code"]});
    let answered = call(&mut host, "gate.pair_answer", answer);
    assert_eq!(answered["ok"], true, "{answered}");
    call(connection, "gate.pair_wait", json!({}))
}

/// Pairs this process (the expected binary): its credential.
fn pair(root: &Path) -> String {
    let (mut connection, hello) = connect(root, Role::Cli, None);
    assert_eq!(hello["ok"], true, "{hello}");
    let reply = call(&mut connection, "gate.pair", json!({}));
    let reply = confirmed(root, &mut connection, reply);
    assert_eq!(reply["ok"], true, "{reply}");
    reply["data"]["gate_credential"]
        .as_str()
        .unwrap()
        .to_owned()
}

#[test]
fn the_expected_binary_passes_on_so_peerpidfd_and_still_needs_the_credential() {
    let home = home();
    home.start();
    let credential = pair(home.root());
    let (mut app, hello) = connect(home.root(), Role::App, Some(&credential));
    assert_eq!(hello["ok"], true, "{hello}");
    assert_eq!(
        call(&mut app, "status", json!({}))["data"]["clients"]["app"],
        1
    );
    let devices = home.rlxd(&["gate", "devices"]);
    assert_eq!(
        devices.data()["devices"][0]["trust"],
        "unsigned_user",
        "{devices:?}"
    );
    let log = home.log();
    let pinned = format!("SO_PEERPIDFD: pid {} runs", std::process::id());
    assert!(
        log.lines().filter(|l| l.contains(&pinned)).count() >= 2,
        "the pairing and the hello were each checked through SO_PEERPIDFD \
         (Linux 6.5 or later):\n{log}"
    );
    // A passing peer still needs the credential.
    let (_, hello) = connect(home.root(), Role::App, None);
    assert_eq!(hello["error"]["code"], "not_gate", "{hello}");
    let (mut cli, _) = connect(home.root(), Role::Cli, None);
    let reply = call(&mut cli, "gate.pair", json!({}));
    assert_eq!(reply["error"]["code"], "not_gate", "{reply}");
}

#[test]
fn another_binary_is_refused() {
    let home = home();
    home.start();
    let credential = pair(home.root());
    // rlxd's own `call` is not the expected binary.
    let run = home.rlxd(&[
        "call",
        "--role",
        "app",
        "--gate-credential",
        &credential,
        "status",
    ]);
    assert_eq!(run.code(), Some(1), "{run:?}");
    assert_eq!(run.error_code(), "not_gate");
    assert!(
        home.log().contains("which is not rlx's app"),
        "{}",
        home.log()
    );
    assert_eq!(home.rlxd(&["gate", "unpair"]).code(), Some(0));
    let run = home.rlxd(&["call", "gate.pair"]);
    assert_eq!(
        run.error_code(),
        "not_gate",
        "no first pairing either: {run:?}"
    );
}

#[test]
fn without_a_packaged_install_the_uid_and_the_binarys_name_are_checked() {
    // The hub's rule for an AppImage: Linux's weaker guarantee, not dev mode, unsigned
    // user (#57). No RLXD_TEST_GATE_INSTALL here, so the table holds, and this host has no
    // packaged rlx app.
    for install in rlxd::peer::APP.linux_installs {
        assert!(
            !Path::new(install.exe).exists(),
            "{} is installed here",
            install.exe
        );
    }
    let home = TestHome::new();
    let dir = home.root().join("helpers");
    std::fs::create_dir_all(&dir).unwrap();
    let app = dir.join(rlxd::peer::APP.linux_exe_name);
    assert!(
        app.ends_with("rlxapp"),
        "rlx.app's binary, as it ships (#4866)"
    );
    common::copy_executable(Path::new(env!("CARGO_BIN_EXE_rlxd")), &app);
    home.start();
    let run = home.rlxd(&["call", "gate.pair"]);
    assert_eq!(run.error_code(), "not_gate", "rlxd's own client: {run:?}");
    let run = home.pair_confirmed(&app, &["call", "gate.pair"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.data()["trust"], "unsigned_user", "{run:?}");
    let credential = run.data()["gate_credential"].as_str().unwrap().to_owned();
    let app_hello = [
        "call",
        "--role",
        "app",
        "--gate-credential",
        &credential,
        "status",
    ];
    assert_eq!(home.run_of(&app, &app_hello).code(), Some(0));
    assert_eq!(home.rlxd(&app_hello).error_code(), "not_gate");
    // #57 part 3: the pin is the SHA-256 of the binary it runs; a byte more is another
    // app, refused at its hello until it pairs again.
    assert_eq!(run.data()["pin"]["kind"], "sha256", "{run:?}");
    common::append_a_byte(&app);
    let changed = home.run_of(&app, &app_hello);
    assert_eq!(changed.error_code(), "not_gate", "{changed:?}");
    assert_eq!(
        changed.json()["error"]["detail"]["reason"],
        "app_changed",
        "{changed:?}"
    );
    assert!(
        home.log().contains("Linux's weaker guarantee"),
        "{}",
        home.log()
    );
}

#[test]
fn a_dead_peer_is_refused() {
    let home = home();
    home.start();
    let credential = pair(home.root());
    let (mine, theirs) = UnixStream::pair().unwrap();
    // The helper inherits its end.
    // SAFETY: clears FD_CLOEXEC on a descriptor this test owns.
    assert_eq!(
        unsafe { libc::fcntl(theirs.as_raw_fd(), libc::F_SETFD, 0) },
        0
    );
    let me = std::env::current_exe().unwrap();
    let out = home
        .command_of(
            &me,
            &[
                "--exact",
                "helper_connects_and_passes_its_socket",
                "--nocapture",
                "--test-threads=1",
            ],
        )
        .env(HELPER_FD, theirs.as_raw_fd().to_string())
        .env(HELPER_CREDENTIAL, &credential)
        .stdin(Stdio::null())
        .output()
        .unwrap();
    // `output` waited for the helper, so it has exited and been reaped.
    assert!(
        out.status.success(),
        "the helper: {}{}",
        String::from_utf8_lossy(&out.stdout),
        String::from_utf8_lossy(&out.stderr)
    );
    drop(theirs);
    let passed = UnixStream::from(receive_fd(mine.as_raw_fd()));
    let reply = raw_hello(&passed, &home.token(), &credential);
    assert_eq!(reply["error"]["code"], "not_gate", "{reply}");
    let log = home.log();
    assert!(
        log.contains("the peer has exited") || log.contains("no longer the peer that connected"),
        "{log}"
    );
}

/// Not a test of its own: the helper `a_dead_peer_is_refused` runs, in a process of its
/// own. It proves it passes the peer check, connects, hands that connection to its
/// parent over `SCM_RIGHTS`, and exits.
#[test]
fn helper_connects_and_passes_its_socket() {
    let Ok(fd) = std::env::var(HELPER_FD) else {
        return;
    };
    let fd: RawFd = fd.parse().unwrap();
    let home = Home::from_env().unwrap();
    let credential = std::env::var(HELPER_CREDENTIAL).unwrap();
    let (_, hello) = connect(home.root(), Role::App, Some(&credential));
    assert_eq!(
        hello["ok"], true,
        "the helper passes while it runs: {hello}"
    );
    let stream = UnixStream::connect(home.socket()).unwrap();
    // Long enough for rlxd to accept the connection and pin this process.
    std::thread::sleep(Duration::from_millis(300));
    send_fd(fd, stream.as_raw_fd());
}

#[test]
fn a_client_of_another_uid_is_refused() {
    if !sudo("to run a client as root") {
        return;
    }
    let home = home();
    home.start();
    let credential = pair(home.root());
    let rlxd = env!("CARGO_BIN_EXE_rlxd");
    let aisquare_home = format!("AISQUARE_HOME={}", home.root().display());
    let mut command = std::process::Command::new("sudo");
    command.args([
        "-n",
        "env",
        &aisquare_home,
        "RLX_HOME=",
        rlxd,
        "call",
        "--role",
        "app",
        "--gate-credential",
        &credential,
        "status",
    ]);
    let run = common::run(command, None);
    assert_eq!(run.code(), Some(1), "{run:?}");
    assert_eq!(run.error_code(), "not_gate");
    let log = home.log();
    assert!(log.contains("runs as uid 0, not rlxd's"), "{log}");
}

#[test]
fn a_packaged_install_the_user_owns_is_refused_and_never_taken_as_an_appimage() {
    // A protected install whose walk fails is a tampered one: refused, not a user install.
    let home = install_of("protected");
    home.start();
    let (mut cli, _) = connect(home.root(), Role::Cli, None);
    let reply = call(&mut cli, "gate.pair", json!({}));
    assert_eq!(reply["error"]["code"], "not_gate", "{reply}");
    let message = reply["error"]["message"].as_str().unwrap_or_default();
    assert!(
        message.contains("not root, as a protected install must be"),
        "{message}"
    );
}

#[test]
fn a_root_owned_packaged_install_passes_as_protected() {
    if !sudo("to install a root-owned copy") {
        return;
    }
    // A package's install: a root-owned folder and binary, 0755, as /usr/bin/rlxapp is.
    let folder = PathBuf::from(format!("/tmp/rlxd-package-{}", std::process::id()));
    assert!(folder.starts_with("/tmp") && folder.file_name().is_some());
    let app = folder.join("rlxapp");
    let root = |args: &[&str]| {
        let done = std::process::Command::new("sudo")
            .arg("-n")
            .args(args)
            .stdin(Stdio::null())
            .status()
            .unwrap();
        assert!(done.success(), "sudo -n {args:?}");
    };
    let folder_text = folder.display().to_string();
    let app_text = app.display().to_string();
    root(&[
        "install",
        "-d",
        "-o",
        "root",
        "-g",
        "root",
        "-m",
        "0755",
        &folder_text,
    ]);
    root(&[
        "install",
        "-o",
        "root",
        "-g",
        "root",
        "-m",
        "0755",
        env!("CARGO_BIN_EXE_rlxd"),
        &app_text,
    ]);
    let install = format!("protected|{app_text}|{folder_text}");
    let home = TestHome::new().with_env("RLXD_TEST_GATE_INSTALL", &install);
    home.start();
    let run = home.run_of(&app, &["call", "gate.pair"]);
    let credential = run.json()["data"]["gate_credential"]
        .as_str()
        .unwrap_or_default()
        .to_owned();
    let app_hello = [
        "call",
        "--role",
        "app",
        "--gate-credential",
        &credential,
        "status",
    ];
    let from_app = home.run_of(&app, &app_hello);
    let rlxd_own = home.rlxd(&app_hello);
    root(&["rm", "-rf", "--", &folder_text]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.data()["trust"], "unsigned_protected", "{run:?}");
    assert_eq!(
        from_app.data()["gate_holder_trust"],
        "unsigned_protected",
        "{from_app:?}"
    );
    assert_eq!(
        rlxd_own.error_code(),
        "not_gate",
        "another binary: {rlxd_own:?}"
    );
}

#[test]
fn below_linux_5_3_local_pairing_is_refused_saying_why_and_the_cli_and_tui_still_work() {
    // The hub's ruling 1: with no pidfd, only the local app's pin is refused.
    let home = home().with_env("RLXD_TEST_FORCE_PIN", "old-kernel");
    home.start();
    let (mut cli, hello) = connect(home.root(), Role::Cli, None);
    assert_eq!(hello["ok"], true, "a cli client needs no pin: {hello}");
    assert_eq!(call(&mut cli, "status", json!({}))["ok"], true);
    let reply = call(&mut cli, "gate.pair", json!({}));
    assert_eq!(reply["error"]["code"], "not_gate", "{reply}");
    assert_eq!(
        reply["error"]["message"],
        "local pairing needs Linux 5.3 or later; connect over SSH instead"
    );
    let (_, tui) = connect(home.root(), Role::Tui, None);
    assert_eq!(tui["ok"], true, "a tui client needs no pin: {tui}");
    let (_, remote) = connect(home.root(), Role::Remote, None);
    assert_eq!(remote["ok"], true, "a remote client needs no pin: {remote}");
    let log = home.log();
    assert!(
        log.contains("Linux below 5.3, which has no pidfd_open"),
        "{log}"
    );
    assert!(log.contains("a weaker pin"), "{log}");
}

#[test]
fn between_linux_5_3_and_6_4_the_pin_is_pidfd_open_at_accept_a_weaker_pin() {
    let home = home().with_env("RLXD_TEST_FORCE_PIN", "pidfd-open");
    home.start();
    let credential = pair(home.root());
    let (_, hello) = connect(home.root(), Role::App, Some(&credential));
    assert_eq!(hello["ok"], true, "{hello}");
    let log = home.log();
    assert!(
        log.contains(
            "no SO_PEERPIDFD (Linux below 6.5): an app's process is pinned with \
                      pidfd_open at accept, a weaker pin"
        ),
        "{log}"
    );
    let pinned = format!(
        "pidfd_open at accept (no SO_PEERPIDFD: a weaker pin): pid {} runs",
        std::process::id()
    );
    assert!(log.contains(&pinned), "{log}");
}

#[test]
fn a_package_path_that_cant_be_read_refuses_rather_than_fall_back_to_the_appimage() {
    // Only ENOENT says a package isn't there. Here lstat says ENOTDIR (the path runs
    // through a file), and a helper named as the AppImage's binary must not pass on its
    // name for a package rlxd can't see.
    let home = TestHome::new();
    let dir = home.root().join("helpers");
    std::fs::create_dir_all(&dir).unwrap();
    let app = dir.join("rlxapp");
    common::copy_executable(Path::new(env!("CARGO_BIN_EXE_rlxd")), &app);
    let file = home.root().join("not-a-folder");
    std::fs::write(&file, b"").unwrap();
    let install = format!("protected|{}|/", file.join("rlxapp").display());
    let home = home.with_env("RLXD_TEST_GATE_INSTALL", &install);
    home.start();
    let run = home.run_of(&app, &["call", "gate.pair"]);
    assert_eq!(run.error_code(), "not_gate", "{run:?}");
    let message = run.json()["error"]["message"]
        .as_str()
        .unwrap_or_default()
        .to_owned();
    assert!(message.contains("can't be told"), "{message}");
    assert!(!home.gate_json().exists(), "nothing was paired");
}

/// fake-claude's first call, as hook_gate's tests make it.
const CALL_ID: &str = "toolu_01FakeGateCall000000000001";

#[test]
fn below_linux_5_3_a_runs_hook_is_still_bound_to_its_run_through_its_pid_and_start_time() {
    // The hub's ruling 1: the command line keeps working below 5.3, and a run's hook is a
    // command-line connection. Its binding to the run (5.1) holds it by pid and start
    // time (Pin::PidStart), so the run's tool call reaches the app and the app's allow
    // runs it. The app is the test client in gate dev mode, which needs no pin.
    let hook = common::rlxd_hook();
    assert!(hook.is_file(), "{}", hook.display());
    let home = TestHome::new();
    let fakes = home.root().join("bin").join("fake-claude");
    std::fs::create_dir_all(&fakes).unwrap();
    common::copy_executable(
        Path::new(env!("CARGO_BIN_EXE_fake-claude")),
        &fakes.join("gate"),
    );
    let user = home.root().join("user-home");
    std::fs::create_dir_all(user.join(".claude")).unwrap();
    let home = home
        .with_claude(fakes.join("gate"))
        .with_env("HOME", user.to_str().unwrap())
        .with_env("USERPROFILE", user.to_str().unwrap())
        .with_env("RLXD_TEST_FORCE_PIN", "old-kernel");
    home.start_dev();
    assert_eq!(home.rlxd(&["call", "--as-app", "status"]).code(), Some(0));
    common::eventually("the pairing call is gone", || home.app_clients() == 0);
    let mut app = home.spawn(&[
        "events",
        "--as-app",
        "--topics",
        "daemon",
        "--follow",
        "--timeout",
        "300",
    ]);
    common::eventually("the app is connected", || home.app_clients() > 0);
    let since = home.status()["seq"].as_u64().unwrap();
    let run_id = common::runs::run_id();
    let task = json!({"kind": "task", "prompt": "slack-send", "space": "default",
        "mount": {"kind": "connectors", "connectors": ["claude.ai Slack"]}, "run_id": run_id});
    let started = home.rlxd(&["call", "run.start", &task.to_string()]);
    assert_eq!(started.code(), Some(0), "{started:?}");
    let events = |kind: &str| {
        let run = home.rlxd(&["events", "--topics", "run", "--since", &since.to_string()]);
        run.lines()
            .into_iter()
            .filter(|e| e["data"]["run_id"] == run_id.as_str() && e["type"] == kind)
            .count()
    };
    // A run takes longer than `eventually`'s ten seconds: up to a minute, as hook_gate's.
    let within_a_minute = |what: &str, done: &dyn Fn() -> bool| {
        let deadline = std::time::Instant::now() + Duration::from_secs(60);
        while !done() {
            assert!(
                std::time::Instant::now() < deadline,
                "never: {what}\n{}",
                home.log()
            );
            std::thread::sleep(Duration::from_millis(100));
        }
    };
    within_a_minute("the run's hook reaches the app", &|| {
        events("run.tool_call") >= 1
    });
    let decide = json!({"run_id": run_id, "call_id": CALL_ID, "decision": "allow",
        "reason": "go ahead"});
    let decided = home.rlxd(&["call", "--as-app", "run.decide", &decide.to_string()]);
    assert_eq!(decided.code(), Some(0), "{decided:?}");
    within_a_minute("the run ends", &|| {
        events("run.done") + events("run.failed") >= 1
    });
    assert_eq!(
        events("run.done"),
        1,
        "the allowed call ran and the run finished"
    );
    let _ = app.kill();
    let _ = app.wait();
    let log = home.log();
    assert!(log.contains("Linux below 5.3"), "{log}");
    assert!(
        !log.contains("the process that asked is not inside the run"),
        "the hook was bound to its run: {log}"
    );
}
