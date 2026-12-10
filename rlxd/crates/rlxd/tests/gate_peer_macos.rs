//! The macOS gate peer check (handoff 0.11.0 rev 6, 5.1 Accept, "macOS, signed"), with
//! rlxd outside dev mode and the test identity in force:
//!
//! ```text
//! cargo test -p rlxd --features gate-test-requirement --test gate_peer_macos
//! ```
//!
//! Each helper is a copy of `rlxd`, signed before rlxd starts, whose `rlxd call` is the
//! client. The test identity is an ad-hoc signature with the identifier
//! `studio.aisquare.rlx.gatetest`, named by `RLXD_TEST_GATE_REQUIREMENT`, which only a
//! build with the `gate-test-requirement` feature reads. gate_peer_macos_release checks
//! the compiled-in requirement.
#![cfg(target_os = "macos")]
#![allow(unsafe_code)]

mod common;
mod fd_passing;
mod macos_signing;

use std::os::fd::{AsRawFd, RawFd};
use std::os::unix::net::UnixStream;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::Duration;

use common::{TestHome, eventually};
use fd_passing::{raw_hello, receive_fd, send_fd};
use macos_signing::{INJECTION_ENTITLEMENTS, Signing, TEST_IDENTIFIER, helper, test_requirement};
use rlxd_client::Home;

/// A fresh home whose rlxd, outside dev mode, takes the test identity's requirement.
fn home() -> TestHome {
    TestHome::new().with_env("RLXD_TEST_GATE_REQUIREMENT", &test_requirement())
}

fn helpers(home: &TestHome) -> PathBuf {
    home.root().join("helpers")
}

/// The passing helper: the test identifier, the hardened runtime, no entitlements.
fn good(home: &TestHome) -> PathBuf {
    helper(
        &helpers(home),
        "good",
        &Signing {
            identifier: TEST_IDENTIFIER,
            runtime: true,
            entitlements: &[],
            identity: None,
        },
    )
}

/// `helper call args…`: its exit code and error code, if any.
fn call(home: &TestHome, helper: &Path, args: &[&str]) -> common::Run {
    let mut all = vec!["call"];
    all.extend_from_slice(args);
    home.run_of(helper, &all)
}

/// Pairs the passing helper (a first pairing): its credential.
fn pair(home: &TestHome, good: &Path) -> String {
    let run = call(home, good, &["gate.pair"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    run.data()["gate_credential"].as_str().unwrap().to_owned()
}

#[test]
fn a_signed_helper_passes_on_its_audit_token_and_still_needs_the_credential() {
    let home = home();
    let good = good(&home);
    home.start();
    assert_eq!(home.status()["gate"], "signed app only");
    let credential = pair(&home, &good);
    let run = call(
        &home,
        &good,
        &["--role", "app", "--gate-credential", &credential, "status"],
    );
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.data()["clients"]["app"], 1);
    let log = home.log();
    assert!(
        log.lines()
            .filter(|l| l.contains("LOCAL_PEERTOKEN audit token of pid"))
            .count()
            >= 2,
        "the pairing and the hello were each checked on the audit token:\n{log}"
    );
    // A verified peer still needs the credential.
    for args in [&["gate.pair"][..], &["--role", "app", "status"]] {
        let run = call(&home, &good, args);
        assert_eq!(run.code(), Some(1), "{args:?}: {run:?}");
        assert_eq!(run.error_code(), "not_gate", "{args:?}");
    }
    // The unsigned test client, with the right credential, is refused.
    let run = home.rlxd(&[
        "call",
        "--role",
        "app",
        "--gate-credential",
        &credential,
        "status",
    ]);
    assert_eq!(run.error_code(), "not_gate", "{run:?}");
    assert!(
        home.log()
            .contains("does not satisfy the gate's requirement")
    );
}

#[test]
fn a_helper_with_another_identifier_is_refused() {
    let home = home();
    let other = helper(
        &helpers(&home),
        "other",
        &Signing {
            identifier: "studio.aisquare.rlx.other",
            runtime: true,
            entitlements: &[],
            identity: None,
        },
    );
    home.start();
    let run = call(&home, &other, &["gate.pair"]);
    assert_eq!(run.code(), Some(1), "{run:?}");
    assert_eq!(run.error_code(), "not_gate");
    assert!(
        !home.gate_json().exists(),
        "a first pairing it could not make"
    );
}

#[test]
fn without_the_hardened_runtime_or_with_an_injection_entitlement_a_helper_is_refused() {
    // Task acceptance 3 (vi), and the injection entitlements.
    let home = home();
    let good = good(&home);
    let mut refused = vec![(
        "no runtime",
        helper(
            &helpers(&home),
            "no-runtime",
            &Signing {
                identifier: TEST_IDENTIFIER,
                runtime: false,
                entitlements: &[],
                identity: None,
            },
        ),
    )];
    for (n, entitlement) in INJECTION_ENTITLEMENTS.iter().enumerate() {
        let path = helper(
            &helpers(&home),
            &format!("entitled-{n}"),
            &Signing {
                identifier: TEST_IDENTIFIER,
                runtime: true,
                entitlements: &[entitlement],
                identity: None,
            },
        );
        refused.push((entitlement, path));
    }
    home.start();
    // Each refused helper fails a first pairing; then, with the passing helper's valid
    // credential, its hello and a re-pairing fail too.
    for (why, path) in &refused {
        let run = call(&home, path, &["gate.pair"]);
        assert_eq!(run.error_code(), "not_gate", "{why}: {run:?}");
    }
    let credential = pair(&home, &good);
    for (why, path) in &refused {
        let pair_again = format!(r#"{{"gate_credential":"{credential}"}}"#);
        for args in [
            &["--role", "app", "--gate-credential", &credential, "status"][..],
            &["gate.pair", &pair_again],
        ] {
            let run = call(&home, path, args);
            assert_eq!(run.code(), Some(1), "{why} {args:?}: {run:?}");
            assert_eq!(run.error_code(), "not_gate", "{why} {args:?}");
        }
    }
    let log = home.log();
    assert!(
        log.contains("does not run with the hardened runtime"),
        "{log}"
    );
    for entitlement in INJECTION_ENTITLEMENTS {
        assert!(
            log.contains(&format!("holds the entitlement {entitlement}")),
            "{entitlement}:\n{log}"
        );
    }
    let run = call(
        &home,
        &good,
        &["--role", "app", "--gate-credential", &credential, "status"],
    );
    assert_eq!(
        run.code(),
        Some(0),
        "the passing helper still passes: {run:?}"
    );
}

#[test]
fn nothing_executes_codesign() {
    // The execve probe: rlxd runs in a sandbox that denies executing any `codesign`, and
    // with a `codesign` first on its PATH that records being run. The passing helper
    // must still pass, so the check never needed it.
    let shim_dir = std::env::temp_dir().join(format!("rlxd-codesign-shim-{}", std::process::id()));
    std::fs::create_dir_all(&shim_dir).unwrap();
    let marker = shim_dir.join("ran");
    let shim = shim_dir.join("codesign");
    std::fs::write(
        &shim,
        format!("#!/bin/sh\necho \"$@\" >> '{}'\nexit 1\n", marker.display()),
    )
    .unwrap();
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&shim, std::fs::Permissions::from_mode(0o755)).unwrap();
    }
    let path = format!(
        "{}:{}",
        shim_dir.display(),
        std::env::var("PATH").unwrap_or_default()
    );
    let home = home().with_env("PATH", &path);
    let good = good(&home);
    let profile = "(version 1)(allow default)(deny process-exec (regex #\"/codesign$\"))";
    let rlxd = env!("CARGO_BIN_EXE_rlxd");
    let run = home.run_of(
        Path::new("/usr/bin/sandbox-exec"),
        &["-p", profile, rlxd, "serve", "--detach"],
    );
    assert_eq!(run.code(), Some(0), "{run:?}");
    let credential = pair(&home, &good);
    let run = call(
        &home,
        &good,
        &["--role", "app", "--gate-credential", &credential, "status"],
    );
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert!(
        !marker.exists(),
        "rlxd ran codesign: {:?}",
        std::fs::read_to_string(&marker)
    );
    let binary = std::fs::read(rlxd).unwrap();
    assert!(
        !binary.windows(b"codesign".len()).any(|w| w == b"codesign"),
        "rlxd's binary names codesign"
    );
    let _ = std::fs::remove_dir_all(&shim_dir);
}

/// Set in the helper process: the descriptor to hand its connection on over.
const HELPER_FD: &str = "RLXD_GATE_HELPER_FD";
/// Set in the helper process: the signed binary it then becomes.
const HELPER_EXEC: &str = "RLXD_GATE_HELPER_EXEC";

/// The binary `pid` runs now.
fn pid_path(pid: u32) -> Option<PathBuf> {
    let mut buffer = vec![0u8; libc::PROC_PIDPATHINFO_MAXSIZE as usize];
    // SAFETY: `buffer` holds as many bytes as the call is told.
    let length = unsafe {
        libc::proc_pidpath(
            i32::try_from(pid).ok()?,
            buffer.as_mut_ptr().cast(),
            buffer.len() as u32,
        )
    };
    let length = usize::try_from(length).ok().filter(|n| *n > 0)?;
    Some(PathBuf::from(
        String::from_utf8_lossy(&buffer[..length]).into_owned(),
    ))
}

#[test]
fn a_connection_handed_on_by_a_process_that_then_execs_the_app_is_refused() {
    // Review #1991, item 3: an unsigned process connects, hands its connection to its
    // parent, and execs the signed app in the same pid. The parent's hello on that
    // connection, with a valid credential, must not pass as the app.
    let home = home();
    let good = good(&home);
    home.start();
    let credential = pair(&home, &good);
    let (mine, theirs) = UnixStream::pair().unwrap();
    // SAFETY: clears FD_CLOEXEC on a descriptor this test owns, for the helper.
    assert_eq!(
        unsafe { libc::fcntl(theirs.as_raw_fd(), libc::F_SETFD, 0) },
        0
    );
    let me = std::env::current_exe().unwrap();
    let mut helper = home
        .command_of(
            &me,
            &[
                "--exact",
                "helper_connects_hands_on_and_execs",
                "--nocapture",
                "--test-threads=1",
            ],
        )
        .env(HELPER_FD, theirs.as_raw_fd().to_string())
        .env(HELPER_EXEC, &good)
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    drop(theirs);
    let passed = UnixStream::from(receive_fd(mine.as_raw_fd()));
    let good_path = std::fs::canonicalize(&good).unwrap();
    eventually("the helper runs the signed app", || {
        pid_path(helper.id()).is_some_and(|p| p == good_path)
    });
    let reply = raw_hello(&passed, &home.token(), &credential);
    assert_eq!(reply["error"]["code"], "not_gate", "{reply}");
    // The signed app, now in the helper's pid, reads its stdin to the end and exits.
    drop(helper.stdin.take());
    let _ = helper.wait();
    let log = home.log();
    let refusal = log
        .lines()
        .find(|l| l.contains("hello refused: role app") && l.contains("LOCAL_PEERTOKEN"))
        .unwrap_or_else(|| panic!("refused on the audit token taken at connect:\n{log}"));
    eprintln!("{refusal}");
}

/// Not a test of its own: the helper of the test above, in a process of its own. It
/// connects, hands that connection to its parent over `SCM_RIGHTS`, and execs the signed
/// app, which keeps its pid.
#[test]
fn helper_connects_hands_on_and_execs() {
    let Ok(fd) = std::env::var(HELPER_FD) else {
        return;
    };
    let fd: RawFd = fd.parse().unwrap();
    let exec = std::env::var(HELPER_EXEC).unwrap();
    let home = Home::from_env().unwrap();
    let stream = UnixStream::connect(home.socket()).unwrap();
    // Long enough for rlxd to accept the connection and pin this process.
    std::thread::sleep(Duration::from_millis(300));
    send_fd(fd, stream.as_raw_fd());
    let error = Command::new(exec).args(["call", "--raw"]).exec();
    panic!("exec: {error}");
}

// Unsigned (#57): a build with no Apple Team ID, as rlx's app ships today. Its install is
// the table's, `/Applications/rlx.app/Contents/MacOS/rlxapp`, which the test points at a
// bundle in its home (`RLXD_TEST_GATE_INSTALL`); no `RLXD_TEST_GATE_REQUIREMENT`, so no
// signer. The app is a copy of a cargo-built binary, which the linker signed ad hoc: the
// shipped app's signature (flags 0x20002, identifier not the bundle id, Info.plist not
// bound).

/// The bundle the unsigned tests install, in `home`.
fn bundle(home: &TestHome) -> PathBuf {
    home.root().join("Applications").join("rlx.app")
}

/// The bundle's executable, the table's.
fn bundle_exe(home: &TestHome) -> PathBuf {
    bundle(home).join("Contents").join("MacOS").join("rlxapp")
}

/// A fresh home whose rlxd, outside dev mode and with no signer, takes the bundle as the
/// app's only install.
fn unsigned_home() -> TestHome {
    let home = TestHome::new();
    let install = format!(
        "user|{}|{}",
        bundle_exe(&home).display(),
        bundle(&home).display()
    );
    home.with_env("RLXD_TEST_GATE_INSTALL", &install)
}

/// Copies `binary` to `to`, mode 0755, its folders 0755, with the linker's signature; an
/// x86_64 build, which the linker doesn't sign, is signed ad hoc as it would ship.
fn install_copy(binary: &Path, to: &Path) {
    use std::os::unix::fs::PermissionsExt;
    let folder = to.parent().unwrap();
    std::fs::create_dir_all(folder).unwrap();
    let _ = std::fs::remove_file(to);
    std::fs::copy(binary, to).unwrap();
    std::fs::set_permissions(to, std::fs::Permissions::from_mode(0o755)).unwrap();
    if cfg!(target_arch = "x86_64") {
        let signed = Command::new("codesign")
            .args(["--force", "--sign", "-", "--identifier", "rlxapp"])
            .arg(to)
            .status()
            .unwrap();
        assert!(signed.success());
    }
}

/// Installs the app, a copy of `rlxd` whose `rlxd call` is the client, in the bundle, with
/// an Info.plist as the shipped bundle's.
fn install_app(home: &TestHome) -> PathBuf {
    let exe = bundle_exe(home);
    install_copy(Path::new(env!("CARGO_BIN_EXE_rlxd")), &exe);
    std::fs::write(
        bundle(home).join("Contents").join("Info.plist"),
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<plist version=\"1.0\"><dict>\
         <key>CFBundleIdentifier</key><string>studio.aisquare.rlx</string>\
         <key>CFBundleExecutable</key><string>rlxapp</string></dict></plist>\n",
    )
    .unwrap();
    exe
}

/// The first pairing `app` makes, which must pass: its reply.
fn pair_unsigned(home: &TestHome, app: &Path) -> serde_json::Value {
    // An unsigned_user app's first pairing waits for a confirm from outside it, which the
    // user on the host gives with the code the app shows (#57 part 3).
    let run = home.pair_confirmed(app, &["call", "gate.pair"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    run.data()
}

/// `app`'s first pairing, refused: the log's reason.
fn refused_pairing(home: &TestHome, app: &Path) -> String {
    let run = call(home, app, &["gate.pair"]);
    assert_eq!(run.code(), Some(1), "{run:?}");
    assert_eq!(run.error_code(), "not_gate", "{run:?}");
    assert!(!home.gate_json().exists(), "nothing was paired");
    run.json()["error"]["message"]
        .as_str()
        .unwrap_or_default()
        .to_owned()
}

#[test]
fn an_unsigned_app_at_its_install_pairs_as_a_user_install_and_still_needs_the_credential() {
    let home = unsigned_home();
    let app = install_app(&home);
    home.start();
    let status = home.status();
    assert_eq!(
        status["gate"], "unsigned app at its install path",
        "{status}"
    );
    assert_eq!(status["gate_trust"], "unsigned", "{status}");
    let paired = pair_unsigned(&home, &app);
    assert_eq!(paired["trust"], "unsigned_user", "{paired}");
    let credential = paired["gate_credential"].as_str().unwrap();
    let run = call(
        &home,
        &app,
        &["--role", "app", "--gate-credential", credential, "status"],
    );
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.data()["gate_holder_trust"], "unsigned_user", "{run:?}");
    let without = call(&home, &app, &["--role", "app", "status"]);
    assert_eq!(
        without.error_code(),
        "not_gate",
        "the credential is still needed"
    );
    // The pairing's level is in the audit, and in the device listing.
    let audit = std::fs::read_to_string(home.root().join("rlxd").join("gate-audit.jsonl")).unwrap();
    let record: serde_json::Value = serde_json::from_str(audit.lines().last().unwrap()).unwrap();
    assert_eq!(record["data"]["trust"], "unsigned_user", "{record}");
    let devices = home.rlxd(&["gate", "devices"]);
    assert_eq!(
        devices.data()["devices"][0]["trust"],
        "unsigned_user",
        "{devices:?}"
    );
    let log = home.log();
    assert!(
        log.contains("unsigned (unsigned_user)") && log.contains("code-directory hash"),
        "{log}"
    );
    assert!(
        log.contains("debug gate: pid ")
            && log.contains("SecCodeCheckValidity(guest, no requirement)"),
        "the second signal is recorded: {log}"
    );
}

#[test]
fn the_same_app_anywhere_else_is_refused() {
    let home = unsigned_home();
    install_app(&home);
    let elsewhere = home.root().join("Downloads").join("rlx.app").join("rlxapp");
    install_copy(Path::new(env!("CARGO_BIN_EXE_rlxd")), &elsewhere);
    home.start();
    let why = refused_pairing(&home, &elsewhere);
    assert!(why.contains("which is not rlx's app at"), "{why}");
}

#[test]
fn a_missing_install_refuses_every_peer() {
    let home = unsigned_home();
    let app = install_app(&home);
    let elsewhere = home.root().join("elsewhere").join("rlxapp");
    install_copy(&app, &elsewhere);
    std::fs::remove_file(&app).unwrap();
    home.start();
    let why = refused_pairing(&home, &elsewhere);
    assert!(why.contains("not rlx's app"), "{why}");
}

#[test]
fn a_bundle_anyone_else_may_write_is_refused() {
    use std::os::unix::fs::PermissionsExt;
    for (what, writable) in [
        ("a group-writable bundle, the walk's top", ""),
        ("a group-writable folder", "Contents"),
        ("an other-writable executable", "Contents/MacOS/rlxapp"),
    ] {
        let home = unsigned_home();
        let app = install_app(&home);
        let path = bundle(&home).join(writable);
        let mode = if writable.ends_with("rlxapp") {
            0o757
        } else {
            0o775
        };
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(mode)).unwrap();
        home.start();
        let why = refused_pairing(&home, &app);
        assert!(
            why.contains("is writable by its group or by others"),
            "{what}: {why}"
        );
    }
    // An ACL entry that lets everyone write, though the mode lets nobody.
    let home = unsigned_home();
    let app = install_app(&home);
    let acl = Command::new("/bin/chmod")
        .args(["+a", "everyone allow write"])
        .arg(&app)
        .status()
        .unwrap();
    assert!(acl.success());
    home.start();
    let why = refused_pairing(&home, &app);
    assert!(why.contains("access-control entry"), "{why}");
}

#[test]
fn an_unsigned_app_with_an_injection_entitlement_is_refused() {
    let home = unsigned_home();
    let signed = helper(
        &helpers(&home),
        "debuggable",
        &Signing {
            identifier: "rlxapp",
            runtime: false,
            entitlements: &["com.apple.security.get-task-allow"],
            identity: None,
        },
    );
    install_copy(&signed, &bundle_exe(&home));
    home.start();
    let why = refused_pairing(&home, &bundle_exe(&home));
    assert!(
        why.contains("holds the entitlement com.apple.security.get-task-allow"),
        "{why}"
    );
}

#[test]
fn on_a_macos_without_csops_audittoken_unsigned_pairing_is_refused_saying_why() {
    // csops_audittoken is looked up at run time; where it is missing, nothing passes
    // unsigned, and the refusal says why. RLXD_TEST_NO_CSOPS stands in for that macOS.
    let home = unsigned_home().with_env("RLXD_TEST_NO_CSOPS", "1");
    let app = install_app(&home);
    home.start();
    let why = refused_pairing(&home, &app);
    assert!(
        why.contains("this macOS lacks csops_audittoken; unsigned pairing unavailable"),
        "{why}"
    );
}

#[test]
fn with_a_signer_set_an_unsigned_app_at_its_install_is_refused() {
    // A set signer means the signature is required: nothing falls back to unsigned.
    let home = unsigned_home().with_env("RLXD_TEST_GATE_REQUIREMENT", &test_requirement());
    let app = install_app(&home);
    home.start();
    let status = home.status();
    assert_eq!(status["gate"], "signed app only", "{status}");
    assert_eq!(status["gate_trust"], "signed", "{status}");
    let why = refused_pairing(&home, &app);
    assert!(
        why.contains("does not satisfy the gate's requirement"),
        "{why}"
    );
}

/// Set in the helper process: say `hello` as the app with this credential once a line
/// comes on stdin.
const HELPER_WAIT: &str = "RLXD_GATE_HELPER_WAIT";
/// What the helper prints, each on a line of its own, before what it says: libtest prints
/// the test's name on the line its output starts on.
const HELPER_CONNECTED: &str = "RLXD_GATE_HELPER connected";
const HELPER_REPLY: &str = "RLXD_GATE_HELPER reply ";

#[test]
fn an_app_whose_file_was_replaced_after_it_started_is_refused() {
    // The binding: the process must run the code of the file at the install path NOW.
    // The helper, a copy of this test binary at the install path, connects, and waits;
    // the file there is then replaced, and its hello must fail. Its control, with the
    // file left alone, passes.
    let home = unsigned_home();
    let app = install_app(&home);
    home.start();
    // The helper pairs itself, so its device's pin is its own code (#57 part 3).
    let credential = pair_helper(&home, &app);
    let hello = |replace: bool| {
        helper_says_hello(&home, &app, &credential, false, || {
            if replace {
                let other = app.with_extension("new");
                install_copy(Path::new(env!("CARGO_BIN_EXE_rlxd")), &other);
                std::fs::rename(&other, &app).unwrap();
            }
        })
    };
    let control = hello(false);
    assert!(
        control.get("error").is_none(),
        "the control passes: {control}"
    );
    let replaced = hello(true);
    assert_eq!(replaced["error"]["code"], "not_gate", "{replaced}");
    let log = home.log();
    assert!(
        log.contains("doesn't run the code at") && log.contains("replaced or changed"),
        "{log}"
    );
}

/// Set in the helper process: before its `hello`, hold the connection on its standard
/// input, as code lending the app its connection would.
const HELPER_ON_STDIN: &str = "RLXD_GATE_HELPER_ON_STDIN";
/// Set in the helper: it pairs on its own connection instead of saying hello as the app
/// (#57 part 3), so its device's pin is its own code.
const HELPER_PAIR: &str = "RLXD_GATE_HELPER_PAIR";
/// What the pairing helper prints before it waits: `gate.pair`'s pending reply.
const HELPER_PENDING: &str = "RLXD_GATE_HELPER pending ";

/// Pairs a helper, a copy of this test binary at `app`, on its own connection: its first
/// pairing waits for a confirm from outside it, which the user on the host gives with
/// the code it shows (#57 part 3). The credential.
fn pair_helper(home: &TestHome, app: &Path) -> String {
    install_copy(&std::env::current_exe().unwrap(), app);
    let mut command = home.command_of(
        app,
        &[
            "--exact",
            "helper_connects_waits_and_says_hello",
            "--nocapture",
            "--test-threads=1",
        ],
    );
    command.env(HELPER_WAIT, "").env(HELPER_PAIR, "1");
    let mut helper = command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    let out = helper.stdout.take().unwrap();
    let (lines, said) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        for line in std::io::BufRead::lines(std::io::BufReader::new(out)).map_while(Result::ok) {
            if lines.send(line).is_err() {
                break;
            }
        }
    });
    let next = |marker: &str| loop {
        let line = said
            .recv_timeout(Duration::from_secs(60))
            .unwrap_or_else(|e| panic!("the helper said no {marker:?}: {e}"));
        if let Some(at) = line.find(marker) {
            break serde_json::from_str::<serde_json::Value>(&line[at + marker.len()..]).unwrap();
        }
    };
    let pending = next(HELPER_PENDING);
    assert_eq!(pending["data"]["status"], "pending", "{pending}");
    let answer = serde_json::json!({
        "request_id": pending["data"]["request_id"],
        "approve": true,
        "code": pending["data"]["code"],
    });
    let confirmed = home.rlxd(&["call", "gate.pair_answer", &answer.to_string()]);
    assert_eq!(confirmed.code(), Some(0), "{confirmed:?}");
    let paired = next(HELPER_REPLY);
    let _ = helper.wait();
    assert_eq!(paired["data"]["trust"], "unsigned_user", "{paired}");
    paired["data"]["gate_credential"]
        .as_str()
        .unwrap()
        .to_owned()
}

/// Runs a copy of this test binary, installed at `app`, as the helper below: it connects,
/// then `meanwhile` runs, then it says `hello` as the app with `credential` (holding the
/// connection on its stdin first, when `on_stdin`). The reply.
fn helper_says_hello(
    home: &TestHome,
    app: &Path,
    credential: &str,
    on_stdin: bool,
    meanwhile: impl FnOnce(),
) -> serde_json::Value {
    install_copy(&std::env::current_exe().unwrap(), app);
    let mut command = home.command_of(
        app,
        &[
            "--exact",
            "helper_connects_waits_and_says_hello",
            "--nocapture",
            "--test-threads=1",
        ],
    );
    command.env(HELPER_WAIT, credential);
    if on_stdin {
        command.env(HELPER_ON_STDIN, "1");
    }
    let mut helper = command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    // The helper's lines, read on a thread of their own so a helper that says nothing fails
    // the test rather than hang it.
    let out = helper.stdout.take().unwrap();
    let (lines, said) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        for line in std::io::BufRead::lines(std::io::BufReader::new(out)).map_while(Result::ok) {
            if lines.send(line).is_err() {
                break;
            }
        }
    });
    let next = |marker: &str| loop {
        let line = said
            .recv_timeout(Duration::from_secs(60))
            .unwrap_or_else(|e| panic!("the helper said no {marker:?}: {e}"));
        if let Some(at) = line.find(marker) {
            break line[at + marker.len()..].to_owned();
        }
    };
    next(HELPER_CONNECTED);
    meanwhile();
    std::io::Write::write_all(helper.stdin.as_mut().unwrap(), b"go\n").unwrap();
    let reply = next(HELPER_REPLY);
    let _ = helper.kill();
    let _ = helper.wait();
    serde_json::from_str(&reply).unwrap()
}

#[test]
fn an_app_holding_its_connection_on_a_standard_stream_is_refused() {
    // 5.1: rlxd refuses the cheap case of a borrowed connection, a peer holding it on its
    // fd 0 to 2, even when that peer is the app at its install path.
    let home = unsigned_home();
    let app = install_app(&home);
    home.start();
    let credential = pair_unsigned(&home, &app)["gate_credential"]
        .as_str()
        .unwrap()
        .to_owned();
    let reply = helper_says_hello(&home, &app, &credential, true, || {});
    assert_eq!(reply["error"]["code"], "not_gate", "{reply}");
    let log = home.log();
    assert!(
        log.contains("it holds this connection on its fd 0, a standard stream"),
        "{log}"
    );
}

/// Not a test of its own: the helper of the tests above, in a process of its own, run
/// from the install path. It connects, says so, waits for a line on stdin, then says
/// `hello` as the app and prints the reply. With `HELPER_ON_STDIN`, the connection is
/// its stdin by then.
#[test]
fn helper_connects_waits_and_says_hello() {
    let Ok(credential) = std::env::var(HELPER_WAIT) else {
        return;
    };
    let home = Home::from_env().unwrap();
    let stream = UnixStream::connect(home.socket()).unwrap();
    if std::env::var_os(HELPER_PAIR).is_some() {
        use std::io::{BufRead, BufReader, Write};
        let token = std::fs::read_to_string(home.token()).unwrap();
        let mut writer = stream.try_clone().unwrap();
        let mut reader = BufReader::new(stream);
        let mut ask = |id: u64, method: &str, params: serde_json::Value| {
            let request = serde_json::json!({"id": id, "method": method, "params": params});
            writer.write_all(format!("{request}\n").as_bytes()).unwrap();
            let mut line = String::new();
            reader.read_line(&mut line).unwrap();
            line.trim().to_owned()
        };
        let hello = serde_json::json!({"token": token.trim(), "protocol_version": 1,
            "client": "gate-peer-test", "client_version": "0", "role": "cli",
            "capabilities": []});
        ask(1, "hello", hello);
        println!(
            "\n{HELPER_PENDING}{}",
            ask(2, "gate.pair", serde_json::json!({}))
        );
        println!(
            "\n{HELPER_REPLY}{}",
            ask(3, "gate.pair_wait", serde_json::json!({}))
        );
        return;
    }
    println!("\n{HELPER_CONNECTED}");
    let mut line = String::new();
    std::io::stdin().read_line(&mut line).unwrap();
    if std::env::var_os(HELPER_ON_STDIN).is_some() {
        // SAFETY: duplicates a descriptor this process owns onto its standard input.
        assert_eq!(unsafe { libc::dup2(stream.as_raw_fd(), 0) }, 0);
    }
    let token = std::fs::read_to_string(home.token()).unwrap();
    let reply = raw_hello(&stream, token.trim(), &credential);
    println!("\n{HELPER_REPLY}{reply}");
}

// --- #57 part 3: the unsigned_user executable-hash pin, end to end ----------------------

/// `path`'s code-directory hash, in full, as `codesign` reads it.
fn cdhash_of(path: &Path) -> String {
    let out = Command::new("codesign")
        .arg("-dvvv")
        .arg(path)
        .output()
        .unwrap();
    let text = String::from_utf8_lossy(&out.stderr);
    text.lines()
        .find_map(|line| line.strip_prefix("CDHash="))
        .unwrap_or_else(|| panic!("no CDHash for {}: {text}", path.display()))
        .to_lowercase()
}

/// `rlxd args…` in `home` with a terminal on its stdin, `line` typed at it once it asks
/// (its stderr says `asked`): as the user runs `rlxd gate approve`, which reads the code
/// from a terminal alone. Its run, and what the terminal echoed back (#5632 M3: nothing).
fn at_a_terminal(home: &TestHome, args: &[&str], asked: &str, line: &str) -> (common::Run, String) {
    use std::io::{BufRead, Read, Write};
    use std::os::fd::{AsRawFd, FromRawFd};
    let (mut master, mut slave) = (0, 0);
    // SAFETY: openpty fills both descriptors, which the Files below then own.
    let made = unsafe {
        libc::openpty(
            &mut master,
            &mut slave,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
        )
    };
    assert_eq!(made, 0, "openpty: {}", std::io::Error::last_os_error());
    // SAFETY: both are open, and owned by nothing else.
    let (master, slave) = unsafe {
        (
            std::fs::File::from_raw_fd(master),
            std::fs::File::from_raw_fd(slave),
        )
    };
    let mut command = home.command(args);
    command
        .stdin(Stdio::from(slave))
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let mut child = common::launch(&mut command).unwrap();
    drop(command);
    let stdout = child.stdout.take().unwrap();
    let mut stderr = std::io::BufReader::new(child.stderr.take().unwrap());
    // Type only once it asks, so its echo is off by then, as a person types.
    let mut said = String::new();
    while !said.contains(asked) {
        let mut chunk = Vec::new();
        let read = stderr.read_until(b' ', &mut chunk).unwrap();
        assert!(read > 0, "it never asked {asked:?}: {said}");
        said.push_str(&String::from_utf8_lossy(&chunk));
    }
    (&master).write_all(format!("{line}\n").as_bytes()).unwrap();
    // A terminal echoes what is typed as it arrives: read what it sent back now, while
    // the child still holds the terminal open, for up to half a second. (After the last
    // slave closes, macOS drops what the master held.)
    // SAFETY: a plain flag change on a descriptor this test owns.
    unsafe {
        let flags = libc::fcntl(master.as_raw_fd(), libc::F_GETFL);
        libc::fcntl(master.as_raw_fd(), libc::F_SETFL, flags | libc::O_NONBLOCK);
    }
    let mut echoed = Vec::new();
    let until = std::time::Instant::now() + Duration::from_millis(500);
    while std::time::Instant::now() < until {
        let mut chunk = [0u8; 256];
        match (&master).read(&mut chunk) {
            Ok(read) if read > 0 => echoed.extend_from_slice(&chunk[..read]),
            _ => std::thread::sleep(Duration::from_millis(20)),
        }
    }
    let mut rest = String::new();
    stderr.read_to_string(&mut rest).unwrap();
    let mut out = String::new();
    std::io::BufReader::new(stdout)
        .read_to_string(&mut out)
        .unwrap();
    let status = child.wait().unwrap();
    let run = common::Run {
        status,
        stdout: out,
        stderr: said + &rest,
    };
    (run, String::from_utf8_lossy(&echoed).into_owned())
}

#[test]
fn an_unsigned_user_app_is_pinned_and_a_changed_one_pairs_again_only_by_a_confirm_from_outside_it()
{
    let home = unsigned_home();
    let app = install_app(&home);
    home.start();
    // Its first pairing waits for a confirm from outside it.
    let first = home.start_pairing(&app, &["call", "gate.pair"]);
    let (request_id, code) = first.pending.clone().expect("it waits for a confirm");
    // `rlxd gate approve` takes the code at a terminal alone.
    let mut no_terminal = home.command(&["gate", "approve", &request_id]);
    no_terminal.stdin(Stdio::null());
    let refused = common::run(no_terminal, None);
    assert_eq!(refused.error_code(), "not_gate", "{refused:?}");
    let (approved, echoed) = at_a_terminal(
        &home,
        &["gate", "approve", &request_id],
        "Type the code rlx's app shows:",
        &code,
    );
    assert_eq!(approved.code(), Some(0), "{approved:?}");
    // Typed with the terminal's echo off (#5632 M3): the code never showed on it.
    assert!(!echoed.contains(&code), "the code was echoed: {echoed:?}");
    assert_eq!(approved.data()["approved_by"], "cli-code", "{approved:?}");
    assert!(
        approved.stderr.contains("unsigned (weaker), pin cdhash "),
        "the confirm shows the level and the pin: {approved:?}"
    );
    let paired = first.finish();
    assert_eq!(paired.code(), Some(0), "{paired:?}");
    let pin = paired.data()["pin"].clone();
    assert_eq!(pin["kind"], "cdhash", "{paired:?}");
    let full = cdhash_of(&app);
    assert!(
        full.starts_with(pin["short"].as_str().unwrap()),
        "the pin is the kernel's cdhash of the app: {full} {pin}"
    );
    let credential = paired.data()["gate_credential"]
        .as_str()
        .unwrap()
        .to_owned();
    let app_status = |credential: &str| {
        call(
            &home,
            &app,
            &["--role", "app", "--gate-credential", credential, "status"],
        )
    };
    // The same app holds the gate, labelled as the weaker guarantee.
    let status = app_status(&credential);
    assert_eq!(status.code(), Some(0), "{status:?}");
    assert_eq!(
        status.data()["gate"],
        "unsigned app at its install path, held now by an unsigned (weaker) app"
    );
    let devices = home.rlxd(&["gate", "devices"]).data();
    assert_eq!(
        devices["devices"][0]["label"], "unsigned (weaker)",
        "{devices}"
    );
    assert_eq!(devices["devices"][0]["pin"], pin, "{devices}");
    // A changed app at the same path, another code directory, is refused at its hello.
    let resigned = Command::new("codesign")
        .args([
            "--force",
            "--sign",
            "-",
            "--identifier",
            "studio.aisquare.other",
        ])
        .arg(&app)
        .status()
        .unwrap();
    assert!(resigned.success());
    let changed_full = cdhash_of(&app);
    assert_ne!(changed_full, full, "the code directory changed");
    let changed = app_status(&credential);
    assert_eq!(changed.error_code(), "not_gate", "{changed:?}");
    let detail = changed.json()["error"]["detail"].clone();
    assert_eq!(detail["reason"], "app_changed", "{changed:?}");
    assert_eq!(detail["pinned"], pin, "{changed:?}");
    assert!(
        changed_full.starts_with(detail["now"]["short"].as_str().unwrap()),
        "{changed:?}"
    );
    // Its old credential never moves the pin: it asks again, and waits for a confirm.
    let params = serde_json::json!({"gate_credential": credential}).to_string();
    let again = home.start_pairing(&app, &["call", "gate.pair", &params]);
    let (request_id, code) = again.pending.clone().expect("a re-pairing waits");
    let answer = serde_json::json!({"request_id": request_id, "approve": true, "code": code});
    let confirmed = home.rlxd(&["call", "gate.pair_answer", &answer.to_string()]);
    assert_eq!(confirmed.code(), Some(0), "{confirmed:?}");
    let repaired = again.finish();
    assert_eq!(repaired.code(), Some(0), "{repaired:?}");
    assert_ne!(repaired.data()["pin"], pin, "pinned anew: {repaired:?}");
    let renewed = repaired.data()["gate_credential"]
        .as_str()
        .unwrap()
        .to_owned();
    assert_eq!(app_status(&renewed).code(), Some(0));
    assert_eq!(
        app_status(&credential).error_code(),
        "not_gate",
        "the old one"
    );
    // gate.json alone holds a whole hash: never the log, nor the audit.
    let log = home.log();
    let audit = std::fs::read_to_string(home.root().join("rlxd").join("gate-audit.jsonl")).unwrap();
    for whole in [&full, &changed_full] {
        assert!(!log.contains(whole.as_str()), "{whole} logged");
        assert!(!audit.contains(whole.as_str()), "{whole} audited");
    }
    let gate_json = std::fs::read_to_string(home.gate_json()).unwrap();
    assert!(gate_json.contains(&changed_full), "{gate_json}");
    // Nor the code: the app said it once, on its own stderr.
    assert!(!log.contains(&code) && !audit.contains(&code));
}

/// The macOS twin of `gate_peer_linux.rs`'s `a_pairing_collected_after_its_app_changed_is_refused`
/// (#82): gate.pair_wait checks the peer again before it mints, and it must pass as it did
/// when it asked, at the same level and running the same code.
///
/// On macOS the code can't change under a live connection. rlxd pins the audit token at
/// accept, so after an exec the socket names another pid version. A replaced file isn't the
/// code the kernel runs. The peer check refuses both before it compares. What can change is
/// the install the same process is matched at, and with it the level and the pin. The app
/// here is root's `/usr/bin/ruby`, holding the connection and relaying its standard input
/// and output to it. Ruby, because its only arm64 slice is `arm64e`: rlxd compares the
/// running code with the file's default code directory, and a binary with an `arm64e.x1`
/// slice as well, such as `nc` or `perl`, may run the other one (`nc` did, on macOS 27).
/// The table names two installs of it: a user one, a link the test makes and then removes,
/// and a protected one, `/usr/bin/ruby` itself. Through the link it asks as
/// `unsigned_user`, pinned by its cdhash, and waits for a confirm. The link goes, the user
/// confirms, and it collects as `unsigned_protected` with no pin: `app_changed`, and
/// nothing is paired.
#[test]
fn a_pairing_collected_after_its_apps_install_changed_is_refused() {
    use std::io::{BufRead, BufReader, Write};
    let ruby = Path::new("/usr/bin/ruby");
    let home = TestHome::new();
    let link = home.root().join("rlxapp");
    std::os::unix::fs::symlink(ruby, &link).unwrap();
    let install = format!(
        "user|{}|/usr/bin\nprotected|{}|/usr/bin",
        link.display(),
        ruby.display()
    );
    let home = home.with_env("RLXD_TEST_GATE_INSTALL", &install);
    home.start();
    // The relay: lines from its standard input to rlxd, and rlxd's to its output.
    let relay = "require 'socket'; s = UNIXSocket.new(ARGV[0]); $stdout.sync = true; \
                 Thread.new { while (l = s.gets); $stdout.write(l); end }; \
                 while (l = $stdin.gets); s.write(l); end";
    let mut app = Command::new(ruby)
        .args(["-e", relay])
        .arg(Home::at(home.root()).socket())
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    let mut to_rlxd = app.stdin.take().unwrap();
    let out = app.stdout.take().unwrap();
    let (lines, said) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        for line in BufReader::new(out).lines().map_while(Result::ok) {
            if lines.send(line).is_err() {
                break;
            }
        }
    });
    // One request on the app's connection, and its reply.
    let mut ask = |id: u64, method: &str, params: serde_json::Value| {
        let request = serde_json::json!({"id": id, "method": method, "params": params});
        writeln!(to_rlxd, "{request}").unwrap();
        loop {
            let line = said
                .recv_timeout(Duration::from_secs(60))
                .unwrap_or_else(|e| panic!("no reply to {method}: {e}"));
            let reply: serde_json::Value = serde_json::from_str(&line).unwrap();
            if reply["id"] == id {
                break reply;
            }
        }
    };
    let hello = ask(
        1,
        "hello",
        serde_json::json!({"token": home.token(), "protocol_version": 1,
            "client": "gate-peer-macos", "client_version": "0", "role": "cli",
            "capabilities": []}),
    );
    assert_eq!(hello["ok"], true, "{hello}");
    let pending = ask(2, "gate.pair", serde_json::json!({}));
    assert_eq!(pending["data"]["status"], "pending", "{pending}");
    assert_eq!(pending["data"]["trust"], "unsigned_user", "{pending}");
    assert_eq!(pending["data"]["pin"]["kind"], "cdhash", "{pending}");
    // The same process, now matched at the protected install only.
    std::fs::remove_file(&link).unwrap();
    let answer = serde_json::json!({"request_id": pending["data"]["request_id"],
        "approve": true, "code": pending["data"]["code"]});
    let confirmed = home.rlxd(&["call", "gate.pair_answer", &answer.to_string()]);
    assert_eq!(confirmed.code(), Some(0), "{confirmed:?}");
    let waited = ask(3, "gate.pair_wait", serde_json::json!({}));
    let _ = app.kill();
    let _ = app.wait();
    assert_eq!(waited["error"]["code"], "not_gate", "{waited}");
    let detail = &waited["error"]["detail"];
    assert_eq!(detail["reason"], "app_changed", "{waited}");
    assert_eq!(detail["pinned"], pending["data"]["pin"], "{waited}");
    assert!(!home.gate_json().exists(), "nothing was paired");
    assert!(
        home.log().contains("changed while its pairing waited"),
        "{}",
        home.log()
    );
}

// --- #57 part 3: never the asking app's own confirm (the security review, #5632) --------

/// Set in the helper: which of its own requests it confirms itself, `connection` (from
/// the requesting connection, with its own code) or `device:<credential>` (as the paired
/// device the credential is, from another connection of the same process).
const HELPER_SELF: &str = "RLXD_GATE_HELPER_SELF";
/// What the self-confirming helper prints: `<what> <reply>`.
const HELPER_SAID: &str = "RLXD_GATE_HELPER said ";

/// A raw connection of this process, after a `hello` as `role`: its hello's reply too.
struct Raw {
    writer: UnixStream,
    reader: std::io::BufReader<UnixStream>,
    id: u64,
}

impl Raw {
    fn open(home: &Home, role: &str, credential: Option<&str>) -> (Self, serde_json::Value) {
        let stream = UnixStream::connect(home.socket()).unwrap();
        stream
            .set_read_timeout(Some(Duration::from_secs(90)))
            .unwrap();
        let mut raw = Self {
            writer: stream.try_clone().unwrap(),
            reader: std::io::BufReader::new(stream),
            id: 0,
        };
        let token = std::fs::read_to_string(home.token()).unwrap();
        let mut hello = serde_json::json!({"token": token.trim(), "protocol_version": 1,
            "client": "gate-peer-test", "client_version": "0", "role": role,
            "capabilities": []});
        if let Some(credential) = credential {
            hello["gate_credential"] = serde_json::json!(credential);
        }
        let reply = raw.ask("hello", hello);
        (raw, reply)
    }

    fn ask(&mut self, method: &str, params: serde_json::Value) -> serde_json::Value {
        use std::io::{BufRead, Write};
        self.id += 1;
        let request = serde_json::json!({"id": self.id, "method": method, "params": params});
        self.writer
            .write_all(format!("{request}\n").as_bytes())
            .unwrap();
        let mut line = String::new();
        self.reader.read_line(&mut line).unwrap();
        serde_json::from_str(line.trim()).unwrap_or_else(|e| panic!("{e}: {line:?}"))
    }
}

/// Not a test of its own: the helper of the two tests below, run from the install path.
#[test]
fn helper_confirms_its_own_request() {
    let Ok(mode) = std::env::var(HELPER_SELF) else {
        return;
    };
    let home = Home::from_env().unwrap();
    let say = |what: &str, reply: &serde_json::Value| println!("\n{HELPER_SAID}{what} {reply}");
    if let Some(credential) = mode.strip_prefix("device:") {
        // Connection 1 holds the gate as the paired device; connection 2, the same
        // process, asks for another device, which connection 1 then confirms.
        let (mut app, hello) = Raw::open(&home, "app", Some(credential));
        say("hello", &hello);
        let (mut asker, _) = Raw::open(&home, "cli", None);
        let pending = asker.ask("gate.pair", serde_json::json!({"device": "zed"}));
        say("pending", &pending);
        let answer = serde_json::json!({"request_id": pending["data"]["request_id"],
            "approve": true});
        say("answer", &app.ask("gate.pair_answer", answer));
        say(
            "waited",
            &asker.ask("gate.pair_wait", serde_json::json!({})),
        );
    } else {
        // The requesting connection confirms itself, with the code it was given.
        let (mut asker, _) = Raw::open(&home, "cli", None);
        let pending = asker.ask("gate.pair", serde_json::json!({}));
        say("pending", &pending);
        let answer = serde_json::json!({"request_id": pending["data"]["request_id"],
            "approve": true, "code": pending["data"]["code"]});
        say("answer", &asker.ask("gate.pair_answer", answer));
        say(
            "waited",
            &asker.ask("gate.pair_wait", serde_json::json!({})),
        );
    }
}

/// Runs the self-confirming helper, a copy of this test binary at `app`, in `mode`: what
/// it said, by what.
fn self_confirming(
    home: &TestHome,
    app: &Path,
    mode: &str,
) -> std::collections::BTreeMap<String, serde_json::Value> {
    install_copy(&std::env::current_exe().unwrap(), app);
    let out = home
        .command_of(
            app,
            &[
                "--exact",
                "helper_confirms_its_own_request",
                "--nocapture",
                "--test-threads=1",
            ],
        )
        .env(HELPER_SELF, mode)
        .stdin(Stdio::null())
        .output()
        .unwrap();
    let out = String::from_utf8_lossy(&out.stdout).into_owned();
    out.lines()
        .filter_map(|line| line.split_once(HELPER_SAID).map(|(_, said)| said))
        .map(|said| {
            let (what, reply) = said.split_once(' ').unwrap();
            (what.to_owned(), serde_json::from_str(reply).unwrap())
        })
        .collect()
}

#[test]
fn the_requesting_connection_never_confirms_its_own_request() {
    // The tester's M04: the server passes the answering connection to the gate.
    let home = unsigned_home().with_env("RLXD_TEST_PAIR_WAIT_MS", "3000");
    let app = bundle_exe(&home);
    home.start();
    let said = self_confirming(&home, &app, "connection");
    assert_eq!(said["pending"]["data"]["status"], "pending", "{said:?}");
    assert_eq!(said["answer"]["error"]["code"], "not_gate", "{said:?}");
    assert_eq!(
        said["answer"]["error"]["detail"]["reason"], "self_confirm",
        "{said:?}"
    );
    assert_eq!(
        said["waited"]["error"]["detail"]["reason"], "expired",
        "{said:?}"
    );
    assert!(!home.gate_json().exists(), "nothing was paired");
}

#[test]
fn the_pinned_app_never_confirms_its_own_pin_request_as_its_other_device() {
    // The tester's B1 (#5632): the helper, paired as "default" and pinned to its own
    // code, asks for "zed" on one connection and confirms it, as "default", on another.
    let home = unsigned_home().with_env("RLXD_TEST_PAIR_WAIT_MS", "3000");
    let app = bundle_exe(&home);
    home.start();
    let credential = pair_helper(&home, &app);
    let said = self_confirming(&home, &app, &format!("device:{credential}"));
    assert_eq!(said["hello"]["ok"], true, "{said:?}");
    assert_eq!(said["pending"]["data"]["status"], "pending", "{said:?}");
    assert_eq!(said["answer"]["error"]["code"], "not_gate", "{said:?}");
    assert_eq!(
        said["answer"]["error"]["detail"]["reason"], "self_confirm",
        "{said:?}"
    );
    assert_eq!(
        said["waited"]["error"]["detail"]["reason"], "expired",
        "{said:?}"
    );
    let devices = home.rlxd(&["gate", "devices"]).data();
    let names: Vec<&str> = devices["devices"]
        .as_array()
        .unwrap()
        .iter()
        .map(|d| d["device"].as_str().unwrap())
        .collect();
    assert_eq!(names, ["default"], "zed was never minted: {devices}");
}

/// Set in the exec helper: `hold:<credential>` holds the gate as that device, then execs
/// the file at its own path keeping the connection; `after:<fd>` is the new image (#5657).
const HELPER_HOLD: &str = "RLXD_GATE_HELPER_EXEC_HOLD";

/// Not a test of its own: the helper of the test below, run from the install path.
#[test]
fn helper_holds_the_gate_execs_and_confirms_through_it() {
    use std::io::{BufRead, Write};
    use std::os::fd::FromRawFd;
    let Ok(mode) = std::env::var(HELPER_HOLD) else {
        return;
    };
    let home = Home::from_env().unwrap();
    let say = |what: &str, reply: &serde_json::Value| println!("\n{HELPER_SAID}{what} {reply}");
    if let Some(credential) = mode.strip_prefix("hold:") {
        // The pinned image: holds the gate, and keeps that connection across its exec.
        let (app, hello) = Raw::open(&home, "app", Some(credential));
        say("hello", &hello);
        let fd = app.writer.as_raw_fd();
        // SAFETY: clears FD_CLOEXEC on a descriptor this process owns.
        assert_eq!(unsafe { libc::fcntl(fd, libc::F_SETFD, 0) }, 0);
        say("held", &serde_json::json!({ "fd": fd }));
        let mut go = String::new();
        std::io::stdin().read_line(&mut go).unwrap();
        let exe = std::env::current_exe().unwrap();
        std::mem::forget(app);
        let error = Command::new(exe)
            .args([
                "--exact",
                "helper_holds_the_gate_execs_and_confirms_through_it",
                "--nocapture",
                "--test-threads=1",
            ])
            .env(HELPER_HOLD, format!("after:{fd}"))
            .exec();
        panic!("exec: {error}");
    }
    // The new image, other code at the install path, the same process: asks for another
    // device, then confirms it on the connection it inherited, as the held device.
    let fd: RawFd = mode.strip_prefix("after:").unwrap().parse().unwrap();
    let (mut asker, _) = Raw::open(&home, "cli", None);
    let pending = asker.ask("gate.pair", serde_json::json!({"device": "zed"}));
    say("pending", &pending);
    // SAFETY: the descriptor inherited across the exec, owned by nothing else here.
    let held = unsafe { UnixStream::from_raw_fd(fd) };
    let answer = serde_json::json!({"id": 100, "method": "gate.pair_answer", "params": {
        "request_id": pending["data"]["request_id"], "approve": true}});
    (&held).write_all(format!("{answer}\n").as_bytes()).unwrap();
    let mut line = String::new();
    std::io::BufReader::new(&held).read_line(&mut line).unwrap();
    say("answer", &serde_json::from_str(line.trim()).unwrap());
    say(
        "waited",
        &asker.ask("gate.pair_wait", serde_json::json!({})),
    );
}

#[test]
fn a_process_that_execs_other_code_never_confirms_its_request_through_its_held_device() {
    // The tester's m1 (#5657): (a)'s wiring, end to end. The pinned app holds the gate
    // as "default" and execs another code at its install path, keeping that connection;
    // the new image's request is pinned to other code, so (b) can't fire, and its confirm
    // as "default" is refused for the asking process alone.
    let home = unsigned_home().with_env("RLXD_TEST_PAIR_WAIT_MS", "3000");
    let app = bundle_exe(&home);
    home.start();
    let credential = pair_helper(&home, &app);
    let pinned = cdhash_of(&app);
    let mut helper = home
        .command_of(
            &app,
            &[
                "--exact",
                "helper_holds_the_gate_execs_and_confirms_through_it",
                "--nocapture",
                "--test-threads=1",
            ],
        )
        .env(HELPER_HOLD, format!("hold:{credential}"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    let out = helper.stdout.take().unwrap();
    let (lines, said) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        for line in std::io::BufRead::lines(std::io::BufReader::new(out)).map_while(Result::ok) {
            if lines.send(line).is_err() {
                break;
            }
        }
    });
    let next = |what: &str| loop {
        let line = said
            .recv_timeout(Duration::from_secs(60))
            .unwrap_or_else(|e| panic!("the helper said no {what}: {e}"));
        if let Some(reply) = line
            .split_once(HELPER_SAID)
            .and_then(|(_, said)| said.strip_prefix(what))
        {
            break serde_json::from_str::<serde_json::Value>(reply.trim()).unwrap();
        }
    };
    assert_eq!(next("hello ")["ok"], true);
    next("held ");
    // Other code at the install path: a copy re-signed with another identifier.
    let fresh = app.with_file_name("rlxapp.new");
    install_copy(&std::env::current_exe().unwrap(), &fresh);
    let resigned = Command::new("codesign")
        .args([
            "--force",
            "--sign",
            "-",
            "--identifier",
            "studio.aisquare.other",
        ])
        .arg(&fresh)
        .status()
        .unwrap();
    assert!(resigned.success());
    std::fs::rename(&fresh, &app).unwrap();
    assert_ne!(cdhash_of(&app), pinned);
    std::io::Write::write_all(helper.stdin.as_mut().unwrap(), b"go\n").unwrap();
    let pending = next("pending ");
    let answer = next("answer ");
    let waited = next("waited ");
    let _ = helper.wait();
    assert_eq!(pending["data"]["status"], "pending", "{pending}");
    assert_ne!(
        pending["data"]["pin"]["short"],
        serde_json::json!(&pinned[..12]),
        "pinned to other code than default's, so (b) can't fire"
    );
    assert_eq!(
        answer["error"]["detail"]["reason"], "self_confirm",
        "{answer}"
    );
    assert_eq!(waited["error"]["detail"]["reason"], "expired", "{waited}");
    let devices = home.rlxd(&["gate", "devices"]).data();
    assert_eq!(devices["devices"].as_array().unwrap().len(), 1, "{devices}");
}

#[test]
fn a_ctrl_c_at_the_code_prompt_puts_the_echo_back() {
    // The tester's nit (#5657): `rlxd gate approve` turns the echo off for the code; a
    // SIGINT at the prompt must not leave the terminal that way.
    use std::io::BufRead;
    use std::os::fd::{AsRawFd, FromRawFd};
    use std::os::unix::process::ExitStatusExt;
    let home = unsigned_home().with_env("RLXD_TEST_PAIR_WAIT_MS", "3000");
    let app = install_app(&home);
    home.start();
    let pairing = home.start_pairing(&app, &["call", "gate.pair"]);
    let (request_id, _) = pairing.pending.clone().expect("it waits for a confirm");
    let (mut master, mut slave) = (0, 0);
    // SAFETY: openpty fills both descriptors, which the Files below then own.
    let made = unsafe {
        libc::openpty(
            &mut master,
            &mut slave,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
        )
    };
    assert_eq!(made, 0, "openpty: {}", std::io::Error::last_os_error());
    // SAFETY: both are open, and owned by nothing else.
    let (_master, slave) = unsafe {
        (
            std::fs::File::from_raw_fd(master),
            std::fs::File::from_raw_fd(slave),
        )
    };
    let probe = slave.try_clone().unwrap();
    let echoing = || {
        // SAFETY: tcgetattr fills the termios before it is read.
        let mut settings: libc::termios = unsafe { std::mem::zeroed() };
        // SAFETY: `probe` is the terminal's slave, open.
        assert_eq!(
            unsafe { libc::tcgetattr(probe.as_raw_fd(), &mut settings) },
            0
        );
        settings.c_lflag & libc::ECHO != 0
    };
    assert!(echoing(), "a terminal echoes to begin with");
    let mut command = home.command(&["gate", "approve", &request_id]);
    command
        .stdin(Stdio::from(slave))
        .stdout(Stdio::null())
        .stderr(Stdio::piped());
    let mut child = common::launch(&mut command).unwrap();
    drop(command);
    let mut stderr = std::io::BufReader::new(child.stderr.take().unwrap());
    let mut said = String::new();
    while !said.contains("Type the code rlx's app shows:") {
        let mut chunk = Vec::new();
        let read = stderr.read_until(b' ', &mut chunk).unwrap();
        assert!(read > 0, "it never asked for the code: {said}");
        said.push_str(&String::from_utf8_lossy(&chunk));
    }
    assert!(!echoing(), "the echo is off at the prompt");
    // A Ctrl-C at the prompt.
    let pid = libc::pid_t::try_from(child.id()).unwrap();
    // SAFETY: a signal to the child this test started.
    assert_eq!(unsafe { libc::kill(pid, libc::SIGINT) }, 0);
    let status = child.wait().unwrap();
    assert_eq!(
        status.signal(),
        Some(libc::SIGINT),
        "it ends by the signal: {status:?}"
    );
    assert!(echoing(), "the echo is back on after the Ctrl-C");
    let _ = pairing.finish();
}
