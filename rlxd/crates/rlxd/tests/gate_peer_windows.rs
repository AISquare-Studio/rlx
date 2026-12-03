//! The Windows gate peer check (handoff 0.11.0 rev 6, 5.1 Accept, "Windows"; task
//! acceptance 4), with rlxd outside dev mode:
//!
//! ```text
//! cargo test -p rlxd --features gate-test-requirement --test gate_peer_windows
//! ```
//!
//! A test signer, a self-signed code-signing certificate whose root is put in
//! `Cert:\LocalMachine\Root`, signs each helper. There is one for the whole binary, made
//! by the first test that needs it, with a subject no other run's signer has, and it is
//! removed when the binary exits. `RLXD_TEST_GATE_REQUIREMENT` names that signer and the
//! helper's path as the expected publisher and binary. Trusting a root needs an
//! administrator, as CI's runner is: elsewhere these tests are skipped, with a note,
//! unless `RLXD_GATE_PEER_REQUIRED` is set, as in CI, where they fail instead.
//!
//! A pid reused under a connection, with a later creation time, is refused by the
//! comparison `peer::windows` unit-tests: a test can't make Windows reuse a pid on
//! demand. The held-handle test is the live form of it: its helper has exited.
#![cfg(windows)]
#![allow(unsafe_code)]

mod common;

use std::io::{BufRead, BufReader, Write};
use std::os::windows::io::{AsRawHandle, FromRawHandle};
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::{Mutex, OnceLock, PoisonError};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use common::TestHome;
use rlxd_client::proto::{HelloParams, Role};
use rlxd_client::{Connection, Home};
use serde_json::{Value, json};

/// Every test signer's subject starts with this.
const SUBJECT_PREFIX: &str = "CN=rlxd gate test";

/// Set in the helper process: the parent's pid, to hand the pipe to.
const HELPER_PARENT: &str = "RLXD_GATE_HELPER_PARENT";
/// Set in the helper process: the credential its control hello presents.
const HELPER_CREDENTIAL: &str = "RLXD_GATE_HELPER_CREDENTIAL";

/// Makes a test signer whose subject is `{subject}` and trusts its root, with `{extra}`
/// appended to New-SelfSignedCertificate's parameters (where a test injects a failure).
/// Its last line is `THUMBPRINT <thumbprint>`. Any error, or no certificate made, stops it,
/// and it exits 1 with the error on stderr, on one line. (In run 45852371615 attempt 1 its
/// predecessor exited 0 with nothing on stdout, and nothing said why.) First it removes
/// test signers that have expired, left by runs whose cleanup never ran
/// ([`TestSigner::remove_at_exit`]). Statements end in `;`, and there are no comments,
/// so that it means the same on one line.
const CREATE: &str = r"$ErrorActionPreference = 'Stop';
$ProgressPreference = 'SilentlyContinue';
try {
    try {
        Get-ChildItem Cert:\CurrentUser\My, Cert:\LocalMachine\Root |
            Where-Object { $_.Subject -like '{prefix}*' -and $_.NotAfter -lt (Get-Date) } |
            Remove-Item -ErrorAction SilentlyContinue;
    } catch {};
    $c = New-SelfSignedCertificate -Type CodeSigningCert -Subject '{subject}' -CertStoreLocation Cert:\CurrentUser\My -NotAfter (Get-Date).AddDays(1) {extra};
    if (-not $c -or -not $c.Thumbprint) { throw 'New-SelfSignedCertificate made no certificate' };
    $f = Join-Path ([IO.Path]::GetTempPath()) ('rlxd-gate-' + $c.Thumbprint + '.cer');
    try {
        Export-Certificate -Cert $c -FilePath $f | Out-Null;
        Import-Certificate -FilePath $f -CertStoreLocation Cert:\LocalMachine\Root | Out-Null;
    } catch {
        Remove-Item -LiteralPath ('Cert:\CurrentUser\My\' + $c.Thumbprint) -ErrorAction SilentlyContinue;
        throw;
    } finally {
        Remove-Item -LiteralPath $f -ErrorAction SilentlyContinue;
    };
    'THUMBPRINT ' + $c.Thumbprint;
} catch {
    [Console]::Error.WriteLine('rlxd-gate-signer: ' + $_.Exception.Message + ' (' + $_.FullyQualifiedErrorId + ')');
    exit 1;
}";

/// Signs `{path}` with Authenticode as the test signer `{thumbprint}`. It exits 1, with
/// the error on stderr, unless the signature is valid.
const SIGN: &str = r"$ErrorActionPreference = 'Stop';
$ProgressPreference = 'SilentlyContinue';
try {
    $c = Get-Item -LiteralPath 'Cert:\CurrentUser\My\{thumbprint}';
    $r = Set-AuthenticodeSignature -FilePath '{path}' -Certificate $c -HashAlgorithm SHA256;
    if ($r.Status -ne 'Valid') { throw ('the signature is ' + $r.Status + ': ' + $r.StatusMessage) };
} catch {
    [Console]::Error.WriteLine('rlxd-gate-signer: ' + $_.Exception.Message + ' (' + $_.FullyQualifiedErrorId + ')');
    exit 1;
}";

/// Held while a PowerShell script runs, so that this binary's tests make, sign with and
/// remove certificates one at a time.
static POWERSHELL: Mutex<()> = Mutex::new(());

/// The test signer: a self-signed code-signing certificate in the user's store, whose
/// root the machine trusts. There is one for the binary ([`TestSigner::shared`]), removed
/// when it exits ([`TestSigner::remove_at_exit`]).
struct TestSigner {
    /// Its full subject and, self-signed, its issuer: this run's alone.
    subject: String,
    /// Its SHA-1 thumbprint: 40 hex digits.
    thumbprint: String,
}

/// The binary's test signer, or why it has none: made once, by the first test to ask.
static SHARED: OnceLock<Result<TestSigner, String>> = OnceLock::new();

impl TestSigner {
    /// The binary's test signer, or `None` (with a note) where no root can be trusted.
    ///
    /// One for every test: run 45852371615 attempt 1 failed while three tests each made
    /// one, with the same subject, at the same moment on a cold runner. CertEnroll refuses
    /// a key made while another is made ("CX509Enrollment::_CreateRequest: Access is
    /// denied", rc's 9be6cfb7), so a refused one is tried once more, in case another
    /// process held it.
    fn shared() -> Option<&'static Self> {
        let made = SHARED.get_or_init(|| {
            let mut made = Self::create(&unique_subject("signer"), "");
            if let Err(why) = &made
                && why.contains("Access is denied")
            {
                let _ = writeln!(std::io::stderr(), "gate_peer_windows: once more: {why}");
                std::thread::sleep(Duration::from_secs(2));
                made = Self::create(&unique_subject("signer"), "");
            }
            // Past the harness's capture, so that every run's log shows the one signer.
            let _ = match &made {
                Ok(signer) => writeln!(
                    std::io::stderr(),
                    "gate_peer_windows: made the test signer {:?} ({}), for all of this \
                     binary's tests; it is removed when the binary exits",
                    signer.subject,
                    signer.thumbprint
                ),
                Err(why) => writeln!(std::io::stderr(), "gate_peer_windows: {why}"),
            };
            made
        });
        match made {
            Ok(signer) => Some(signer),
            Err(why) => {
                assert!(
                    std::env::var_os("RLXD_GATE_PEER_REQUIRED").is_none(),
                    "a test signer is required here: {why}"
                );
                eprintln!("skipped: no test signer's root can be trusted here: {why}");
                None
            }
        }
    }

    /// Makes a signer whose subject is `subject`, and trusts its root, with `extra`
    /// appended to New-SelfSignedCertificate's parameters ([`CREATE`]). Its error carries
    /// PowerShell's exit status, stderr and stdout.
    fn create(subject: &str, extra: &str) -> Result<Self, String> {
        let ran = powershell(
            &CREATE
                .replace("{prefix}", SUBJECT_PREFIX)
                .replace("{subject}", subject)
                .replace("{extra}", extra),
        )
        .map_err(|why| format!("making the test signer {subject:?}: {why}"))?;
        let thumbprint = ran
            .stdout
            .lines()
            .find_map(|line| line.trim().strip_prefix("THUMBPRINT "))
            .map(str::trim)
            .filter(|t| t.len() == 40 && t.bytes().all(|b| b.is_ascii_hexdigit()));
        let (true, Some(thumbprint)) = (ran.status.success(), thumbprint) else {
            return Err(format!("making the test signer {subject:?}: {ran}"));
        };
        let signer = Self {
            subject: subject.to_owned(),
            thumbprint: thumbprint.to_owned(),
        };
        signer.remove_at_exit()?;
        Ok(signer)
    }

    /// Removes the signer, and its trusted root, once this process has exited, however it
    /// exits: a static ([`SHARED`]) is never dropped, and a failed run ends with
    /// `process::exit`. A PowerShell of its own waits for this process, then removes them;
    /// where it can't start, they are removed now, and this is an error.
    fn remove_at_exit(&self) -> Result<(), String> {
        use windows_sys::Win32::System::Threading::CREATE_NO_WINDOW;

        let script = format!(
            "Wait-Process -Id {} -ErrorAction SilentlyContinue; {}",
            std::process::id(),
            self.removal()
        );
        let mut command = Command::new("powershell");
        command
            .args(["-NoProfile", "-NonInteractive", "-Command", &script])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            // A console of its own, so that a Ctrl+C that ends the tests doesn't end it.
            .creation_flags(CREATE_NO_WINDOW);
        match common::launch(&mut command) {
            // It outlives this process; dropping it leaves it running.
            Ok(_waiting) => Ok(()),
            Err(e) => {
                let removed = match powershell(&self.removal()) {
                    Ok(ran) => ran.to_string(),
                    Err(why) => why,
                };
                Err(format!(
                    "cannot start the test signer's removal ({e}), so it was removed now: \
                     {removed}"
                ))
            }
        }
    }

    /// A script that removes the signer and its trusted root.
    fn removal(&self) -> String {
        format!(
            "Remove-Item -LiteralPath 'Cert:\\LocalMachine\\Root\\{0}' -ErrorAction SilentlyContinue; \
             Remove-Item -LiteralPath 'Cert:\\CurrentUser\\My\\{0}' -ErrorAction SilentlyContinue",
            self.thumbprint
        )
    }

    /// Signs `path` with Authenticode.
    fn sign(&self, path: &Path) {
        let script = SIGN
            .replace("{thumbprint}", &self.thumbprint)
            .replace("{path}", &path.display().to_string());
        match powershell(&script) {
            Ok(ran) if ran.status.success() => {}
            Ok(ran) => panic!("signing {}: {ran}", path.display()),
            Err(why) => panic!("signing {}: {why}", path.display()),
        }
    }
}

/// A subject no other run's test signer has: [`SUBJECT_PREFIX`], then `what`, this
/// process and the time.
fn unique_subject(what: &str) -> String {
    let millis = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |since| since.as_millis());
    format!("{SUBJECT_PREFIX} {what} {} {millis}", std::process::id())
}

/// What a PowerShell script did.
struct Ran {
    status: ExitStatus,
    stdout: String,
    stderr: String,
}

impl std::fmt::Display for Ran {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(
            f,
            "PowerShell's {}, stderr {:?}, stdout {:?}",
            self.status,
            self.stderr.trim(),
            self.stdout.trim()
        )
    }
}

/// Runs `script` in Windows PowerShell, as no other test runs one ([`POWERSHELL`]): what it
/// did, or why it couldn't run.
fn powershell(script: &str) -> Result<Ran, String> {
    let _alone = POWERSHELL.lock().unwrap_or_else(PoisonError::into_inner);
    let mut command = Command::new("powershell");
    command
        .args(["-NoProfile", "-NonInteractive", "-Command", script])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let out = common::launch(&mut command)
        .and_then(Child::wait_with_output)
        .map_err(|e| format!("cannot run PowerShell: {e}"))?;
    Ok(Ran {
        status: out.status,
        stdout: String::from_utf8_lossy(&out.stdout).into_owned(),
        stderr: String::from_utf8_lossy(&out.stderr).into_owned(),
    })
}

/// A fresh home whose rlxd, outside dev mode, expects `binary` signed by `signer`.
fn home_expecting(signer: &TestSigner, binary: &Path) -> TestHome {
    TestHome::new().with_env(
        "RLXD_TEST_GATE_REQUIREMENT",
        &format!("{0}|{0}|{1}", signer.subject, binary.display()),
    )
}

/// `binary`, copied to `dir/name`.
fn copy(binary: &Path, dir: &Path, name: &str) -> PathBuf {
    std::fs::create_dir_all(dir).unwrap();
    let path = dir.join(name);
    std::fs::copy(binary, &path).unwrap();
    path
}

/// A test signer that can't be made is an error carrying PowerShell's exit status and
/// stderr. Run 45852371615 attempt 1 panicked with `not a thumbprint: ""` instead, its
/// stderr thrown away. Neither failure here makes a certificate, so this runs anywhere,
/// administrator or not.
#[test]
fn a_test_signer_that_cannot_be_made_is_an_error_with_powershells_stderr() {
    // An invalid parameter: New-SelfSignedCertificate refuses to run.
    let Err(why) = TestSigner::create(&unique_subject("invalid"), "-NoSuchParameter") else {
        panic!("made a test signer with an invalid parameter");
    };
    assert!(why.contains("exit code: 1"), "{why}");
    assert!(why.contains("rlxd-gate-signer: "), "{why}");
    assert!(why.contains("NoSuchParameter"), "{why}");
    // -WhatIf: no error, and no certificate. The script must not go on without one.
    let Err(why) = TestSigner::create(&unique_subject("what-if"), "-WhatIf") else {
        panic!("made a test signer with -WhatIf");
    };
    assert!(why.contains("exit code: 1"), "{why}");
    assert!(
        why.contains("rlxd-gate-signer: New-SelfSignedCertificate made no certificate"),
        "{why}"
    );
}

#[test]
fn a_signed_helper_at_the_expected_path_passes_and_still_needs_the_credential() {
    let Some(signer) = TestSigner::shared() else {
        return;
    };
    let dir = std::env::temp_dir().join(format!("rlxd-gate-win-{}", std::process::id()));
    let rlxd = Path::new(env!("CARGO_BIN_EXE_rlxd"));
    let helper = copy(rlxd, &dir, "rlx.exe");
    signer.sign(&helper);
    let home = home_expecting(signer, &helper);
    home.start();
    assert_eq!(home.status()["gate_trust"], "signed");
    let run = home.run_of(&helper, &["call", "gate.pair"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.data()["trust"], "signed", "{run:?}");
    let credential = run.data()["gate_credential"].as_str().unwrap().to_owned();
    let app = [
        "call",
        "--role",
        "app",
        "--gate-credential",
        &credential,
        "status",
    ];
    let run = home.run_of(&helper, &app);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.data()["clients"]["app"], 1);
    assert!(
        home.log().contains("GetNamedPipeClientProcessId: pid"),
        "{}",
        home.log()
    );
    // A passing peer still needs the credential.
    let run = home.run_of(&helper, &["call", "gate.pair"]);
    assert_eq!(run.error_code(), "not_gate", "{run:?}");
    // Another binary, with the credential, is refused.
    let run = home.rlxd(&app);
    assert_eq!(run.error_code(), "not_gate", "{run:?}");
    // The path isn't enough: an unsigned copy at that same path is refused.
    std::fs::copy(rlxd, &helper).unwrap();
    let run = home.run_of(&helper, &app);
    assert_eq!(run.code(), Some(1), "{run:?}");
    assert_eq!(run.error_code(), "not_gate");
    assert!(
        home.log().contains("signature does not verify"),
        "{}",
        home.log()
    );
    drop(home);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn an_image_renamed_away_while_it_runs_is_refused() {
    // Review #1991, item 4: an unsigned image runs from the expected path, is renamed
    // away, and the signed file is put back there before the check. The check reads the
    // file the process runs, not the one now at its path.
    let Some(signer) = TestSigner::shared() else {
        return;
    };
    let dir = std::env::temp_dir().join(format!("rlxd-gate-win-swap-{}", std::process::id()));
    let rlxd = Path::new(env!("CARGO_BIN_EXE_rlxd"));
    let helper = copy(rlxd, &dir, "rlx.exe");
    signer.sign(&helper);
    let home = home_expecting(signer, &helper);
    home.start();
    let run = home.run_of(&helper, &["call", "gate.pair"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    let credential = run.data()["gate_credential"].as_str().unwrap().to_owned();

    let signed = dir.join("rlx-signed.exe");
    std::fs::rename(&helper, &signed).unwrap();
    std::fs::copy(rlxd, &helper).unwrap();
    let mut unsigned = home
        .command_of(&helper, &["call", "--raw"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    std::thread::sleep(Duration::from_millis(300));
    std::fs::rename(&helper, dir.join("rlx-unsigned-running.exe")).unwrap();
    std::fs::rename(&signed, &helper).unwrap();
    let hello = json!({"id": 1, "method": "hello", "params": {
        "token": home.token(), "protocol_version": 1, "client": "gate-peer-windows",
        "client_version": "0", "role": "app", "gate_credential": credential,
        "capabilities": [],
    }});
    let mut stdin = unsigned.stdin.take().unwrap();
    stdin.write_all(format!("{hello}\n").as_bytes()).unwrap();
    drop(stdin);
    let out = unsigned.wait_with_output().unwrap();
    let stdout = String::from_utf8_lossy(&out.stdout);
    let reply: Value = serde_json::from_str(stdout.trim())
        .unwrap_or_else(|e| panic!("{e}: {stdout}{}", String::from_utf8_lossy(&out.stderr)));
    assert_eq!(reply["error"]["code"], "not_gate", "{reply}");
    // Refused for the file it runs, wherever that now is: the image's name follows the
    // rename on current Windows, so the path check refuses it, and the file binding is
    // the check behind that one.
    let log = home.log();
    let refusal = log
        .lines()
        .find(|l| l.contains("hello refused: role app"))
        .unwrap_or_else(|| panic!("{log}"));
    assert!(
        refusal.contains("rlx-unsigned-running.exe")
            || refusal.contains("its image was moved or replaced"),
        "{refusal}"
    );
    // The control: the signed file, now back at the path, still passes when it runs.
    let app = [
        "call",
        "--role",
        "app",
        "--gate-credential",
        &credential,
        "status",
    ];
    let run = home.run_of(&helper, &app);
    assert_eq!(run.code(), Some(0), "{run:?}");
    drop(home);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn a_pipe_whose_client_has_exited_is_refused() {
    // "A held handle": the helper connects, hands the pipe to this process with
    // DuplicateHandle, and exits; a hello on that pipe is then refused.
    let Some(signer) = TestSigner::shared() else {
        return;
    };
    let dir = std::env::temp_dir().join(format!("rlxd-gate-win-held-{}", std::process::id()));
    let helper = copy(&std::env::current_exe().unwrap(), &dir, "gate-helper.exe");
    signer.sign(&helper);
    let home = home_expecting(signer, &helper);
    home.start_dev();
    let run = home.rlxd(&["call", "gate.pair"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    let credential = run.data()["gate_credential"].as_str().unwrap().to_owned();
    home.stop();
    home.start();
    let out = home
        .command_of(
            &helper,
            &[
                "--exact",
                "helper_hands_its_pipe_to_its_parent",
                "--nocapture",
                "--test-threads=1",
            ],
        )
        .env(HELPER_PARENT, std::process::id().to_string())
        .env(HELPER_CREDENTIAL, &credential)
        .stdin(Stdio::null())
        .output()
        .unwrap();
    let stdout = String::from_utf8_lossy(&out.stdout);
    assert!(
        out.status.success(),
        "the helper: {stdout}{}",
        String::from_utf8_lossy(&out.stderr)
    );
    // The test harness may print on the same line first.
    let handle: usize = stdout
        .lines()
        .find_map(|line| line.split_once("PIPE ").map(|(_, handle)| handle))
        .unwrap_or_else(|| panic!("the helper handed no pipe: {stdout}"))
        .trim()
        .parse()
        .unwrap();
    // SAFETY: the helper duplicated this handle into this process, for this test alone.
    let pipe = unsafe { std::fs::File::from_raw_handle(handle as _) };
    let hello = json!({"id": 1, "method": "hello", "params": {
        "token": home.token(), "protocol_version": 1, "client": "gate-peer-windows",
        "client_version": "0", "role": "app", "gate_credential": credential,
        "capabilities": [],
    }});
    (&pipe).write_all(format!("{hello}\n").as_bytes()).unwrap();
    let mut line = String::new();
    BufReader::new(&pipe).read_line(&mut line).unwrap();
    let reply: Value = serde_json::from_str(&line).unwrap_or_else(|e| panic!("{e}: {line:?}"));
    assert_eq!(reply["error"]["code"], "not_gate", "{reply}");
    assert!(home.log().contains("has exited"), "{}", home.log());
    drop(pipe);
    drop(home);
    let _ = std::fs::remove_dir_all(&dir);
}

/// Not a test of its own: the helper `a_pipe_whose_client_has_exited_is_refused` runs,
/// signed, in a process of its own. It proves it passes the peer check, connects, hands
/// that pipe to its parent with `DuplicateHandle`, prints the handle, and exits.
#[test]
fn helper_hands_its_pipe_to_its_parent() {
    use windows_sys::Win32::Foundation::{DUPLICATE_SAME_ACCESS, DuplicateHandle, HANDLE};
    use windows_sys::Win32::System::Threading::{
        GetCurrentProcess, OpenProcess, PROCESS_DUP_HANDLE,
    };

    let Ok(parent) = std::env::var(HELPER_PARENT) else {
        return;
    };
    let parent: u32 = parent.parse().unwrap();
    let home = Home::from_env().unwrap();
    let token = std::fs::read_to_string(home.token()).unwrap();
    let credential = std::env::var(HELPER_CREDENTIAL).unwrap();
    let hello = HelloParams::new(token.trim(), "gate-helper", "0", Role::App)
        .unwrap()
        .with_gate_credential(credential)
        .unwrap();
    let reply = Connection::open(&home).unwrap().hello(&hello).unwrap();
    assert!(
        reply.is_ok(),
        "the helper passes while it runs: {}",
        reply.line
    );

    // Every instance can be busy for a moment, between rlxd's accept and its next one.
    let pipe = (0..500)
        .find_map(|_| {
            match std::fs::OpenOptions::new()
                .read(true)
                .write(true)
                .open(home.pipe_name())
            {
                Ok(pipe) => Some(pipe),
                Err(e) if e.raw_os_error() == Some(231) => {
                    std::thread::sleep(Duration::from_millis(10));
                    None
                }
                Err(e) => panic!("cannot open {}: {e}", home.pipe_name()),
            }
        })
        .expect("a pipe instance came free");
    // Long enough for rlxd to accept the connection and pin this process.
    std::thread::sleep(Duration::from_millis(300));
    // SAFETY: opens the parent for handle duplication; checked below.
    let target = unsafe { OpenProcess(PROCESS_DUP_HANDLE, 0, parent) };
    assert!(
        !target.is_null(),
        "OpenProcess: {}",
        std::io::Error::last_os_error()
    );
    let mut duplicate: HANDLE = std::ptr::null_mut();
    // SAFETY: `pipe` is open in this process, `target` is the parent, and `duplicate`
    // receives the parent's new handle.
    let made = unsafe {
        DuplicateHandle(
            GetCurrentProcess(),
            pipe.as_raw_handle() as HANDLE,
            target,
            &mut duplicate,
            0,
            0,
            DUPLICATE_SAME_ACCESS,
        )
    };
    assert_ne!(
        made,
        0,
        "DuplicateHandle: {}",
        std::io::Error::last_os_error()
    );
    println!("\nPIPE {}", duplicate as usize);
}

// Unsigned (#57): a build with no Windows signer, as rlx's app ships today. The install is
// a copy of rlxd at `<home>\LocalAppData\rlx\rlxapp.exe`, as the NSIS installer puts
// rlxapp.exe in `%LOCALAPPDATA%\rlx` (`RLXD_TEST_GATE_INSTALL`; no
// `RLXD_TEST_GATE_REQUIREMENT`, so no signer). The test's temporary folder, like a
// profile's, lets only the user, SYSTEM and Administrators write.

/// A fresh home whose rlxd, outside dev mode and with no signer, takes a copy of rlxd in
/// it as a `class` install: the home, and that copy.
fn unsigned_install(class: &str) -> (TestHome, PathBuf) {
    let home = TestHome::new();
    let top = home.root().join("LocalAppData").join("rlx");
    let exe = copy(Path::new(env!("CARGO_BIN_EXE_rlxd")), &top, "rlxapp.exe");
    let install = format!("{class}|{}|{}", exe.display(), top.display());
    (home.with_env("RLXD_TEST_GATE_INSTALL", &install), exe)
}

/// `exe`'s first pairing, refused: its reason.
fn refused_pairing(home: &TestHome, exe: &Path) -> String {
    let run = home.run_of(exe, &["call", "gate.pair"]);
    assert_eq!(run.code(), Some(1), "{run:?}");
    assert_eq!(run.error_code(), "not_gate", "{run:?}");
    run.json()["error"]["message"]
        .as_str()
        .unwrap_or_default()
        .to_owned()
}

/// Lets Everyone (S-1-1-0) write `path`, with `icacls`.
fn everyone_may_write(path: &Path) {
    let granted = Command::new("icacls")
        .arg(path)
        .args(["/grant", "*S-1-1-0:(W)"])
        .stdout(Stdio::null())
        .status()
        .unwrap();
    assert!(granted.success(), "icacls {}", path.display());
}

#[test]
fn an_unsigned_app_at_a_user_install_pairs_as_one_and_still_needs_the_credential() {
    let (home, exe) = unsigned_install("user");
    home.start();
    let status = home.status();
    assert_eq!(
        status["gate"], "unsigned app at its install path",
        "{status}"
    );
    assert_eq!(status["gate_trust"], "unsigned", "{status}");
    // An unsigned_user app's first pairing waits for a confirm from outside it: the user on
    // the host's, with the code it shows (#57 part 3).
    let run = home.pair_confirmed(&exe, &["call", "gate.pair"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.data()["trust"], "unsigned_user", "{run:?}");
    let credential = run.data()["gate_credential"].as_str().unwrap().to_owned();
    let app = [
        "call",
        "--role",
        "app",
        "--gate-credential",
        &credential,
        "status",
    ];
    let run = home.run_of(&exe, &app);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.data()["gate_holder_trust"], "unsigned_user", "{run:?}");
    // Another binary, with the credential, is refused; so is the app without one.
    assert_eq!(home.rlxd(&app).error_code(), "not_gate");
    let without = home.run_of(&exe, &["call", "--role", "app", "status"]);
    assert_eq!(without.error_code(), "not_gate", "{without:?}");
    let devices = home.rlxd(&["gate", "devices"]);
    assert_eq!(
        devices.data()["devices"][0]["trust"],
        "unsigned_user",
        "{devices:?}"
    );
    assert_eq!(
        devices.data()["devices"][0]["label"],
        "unsigned (weaker)",
        "{devices:?}"
    );
    // #57 part 3: the pin is the SHA-256 of the image file; a byte more is another app,
    // refused at its hello until it pairs again.
    assert_eq!(devices.data()["devices"][0]["pin"]["kind"], "sha256");
    common::append_a_byte(&exe);
    let changed = home.run_of(&exe, &app);
    assert_eq!(changed.error_code(), "not_gate", "{changed:?}");
    assert_eq!(
        changed.json()["error"]["detail"]["reason"],
        "app_changed",
        "{changed:?}"
    );
}

#[test]
fn an_install_others_may_write_is_refused_and_says_who() {
    for target in ["exe", "folder"] {
        let (home, exe) = unsigned_install("user");
        let path = if target == "exe" {
            exe.clone()
        } else {
            exe.parent().unwrap().to_path_buf()
        };
        everyone_may_write(&path);
        home.start();
        let why = refused_pairing(&home, &exe);
        assert!(why.contains("lets S-1-1-0 write it"), "{target}: {why}");
    }
}

#[test]
fn a_protected_install_the_user_may_write_is_refused_not_taken_as_a_user_install() {
    let (home, exe) = unsigned_install("protected");
    home.start();
    let why = refused_pairing(&home, &exe);
    assert!(why.contains("which a protected install may not"), "{why}");
}

#[test]
fn a_missing_install_refuses_a_copy_anywhere_else() {
    let (home, exe) = unsigned_install("user");
    let elsewhere = copy(&exe, &home.root().join("Downloads"), "rlxapp.exe");
    std::fs::remove_file(&exe).unwrap();
    home.start();
    let why = refused_pairing(&home, &elsewhere);
    assert!(why.contains("which is not rlx's app at"), "{why}");
}

/// The MSI's %ProgramFiles%\rlx folder, as SDDL: owned by Administrators, written by
/// SYSTEM and Administrators only, read and run by Users, nothing inherited.
const PROTECTED_FOLDER: &str = "O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)";
/// Its rlxapp.exe, the same.
const PROTECTED_EXE: &str = "O:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;0x1200a9;;;BU)";

/// `path` as a NUL-terminated wide string.
fn wide(path: &Path) -> Vec<u16> {
    use std::os::windows::ffi::OsStrExt;
    path.as_os_str().encode_wide().chain([0]).collect()
}

/// Gives `path` the whole owner and DACL of `sddl`, its DACL protected so nothing is
/// inherited. Setting an owner other than the user needs an administrator.
fn set_security(path: &Path, sddl: &str) -> Result<(), String> {
    use windows_sys::Win32::Foundation::{HLOCAL, LocalFree};
    use windows_sys::Win32::Security::Authorization::{
        ConvertStringSecurityDescriptorToSecurityDescriptorW, SDDL_REVISION_1, SE_FILE_OBJECT,
        SetNamedSecurityInfoW,
    };
    use windows_sys::Win32::Security::{
        DACL_SECURITY_INFORMATION, GetSecurityDescriptorDacl, GetSecurityDescriptorOwner,
        OWNER_SECURITY_INFORMATION, PROTECTED_DACL_SECURITY_INFORMATION, PSECURITY_DESCRIPTOR,
    };
    let text: Vec<u16> = sddl.encode_utf16().chain([0]).collect();
    let mut descriptor: PSECURITY_DESCRIPTOR = std::ptr::null_mut();
    // SAFETY: `text` is NUL-terminated, and `descriptor` receives a LocalAlloc'ed
    // descriptor, freed below.
    let made = unsafe {
        ConvertStringSecurityDescriptorToSecurityDescriptorW(
            text.as_ptr(),
            SDDL_REVISION_1,
            &mut descriptor,
            std::ptr::null_mut(),
        )
    };
    if made == 0 {
        return Err(format!("{sddl}: {}", std::io::Error::last_os_error()));
    }
    let (mut owner, mut dacl) = (std::ptr::null_mut(), std::ptr::null_mut());
    let (mut present, mut defaulted) = (0, 0);
    // SAFETY: `descriptor` is valid until it is freed below, and `owner` and `dacl` are
    // left pointing into it.
    let read = unsafe {
        GetSecurityDescriptorOwner(descriptor, &mut owner, &mut defaulted) != 0
            && GetSecurityDescriptorDacl(descriptor, &mut present, &mut dacl, &mut defaulted) != 0
    };
    let set = if !read || present == 0 || owner.is_null() || dacl.is_null() {
        Err(format!("{sddl} has no owner or DACL"))
    } else {
        let name = wide(path);
        // SAFETY: `name` is NUL-terminated, and `owner` and `dacl` point into the live
        // descriptor.
        let status = unsafe {
            SetNamedSecurityInfoW(
                name.as_ptr(),
                SE_FILE_OBJECT,
                OWNER_SECURITY_INFORMATION
                    | DACL_SECURITY_INFORMATION
                    | PROTECTED_DACL_SECURITY_INFORMATION,
                owner,
                std::ptr::null_mut(),
                dacl,
                std::ptr::null(),
            )
        };
        match status {
            0 => Ok(()),
            error => Err(format!(
                "{}: {}",
                path.display(),
                std::io::Error::from_raw_os_error(error as i32)
            )),
        }
    };
    // SAFETY: LocalAlloc'ed by the conversion, and freed once.
    unsafe { LocalFree(descriptor as HLOCAL) };
    set
}

/// `path`'s owner and DACL as SDDL, read back: what a failure shows.
fn security_of(path: &Path) -> String {
    use windows_sys::Win32::Foundation::{HLOCAL, LocalFree};
    use windows_sys::Win32::Security::Authorization::{
        ConvertSecurityDescriptorToStringSecurityDescriptorW, GetNamedSecurityInfoW,
        SDDL_REVISION_1, SE_FILE_OBJECT,
    };
    use windows_sys::Win32::Security::{
        DACL_SECURITY_INFORMATION, OWNER_SECURITY_INFORMATION, PSECURITY_DESCRIPTOR,
    };
    let which = OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION;
    let name = wide(path);
    let mut descriptor: PSECURITY_DESCRIPTOR = std::ptr::null_mut();
    // SAFETY: `name` is NUL-terminated, and `descriptor` receives a LocalAlloc'ed
    // descriptor, freed below.
    let status = unsafe {
        GetNamedSecurityInfoW(
            name.as_ptr(),
            SE_FILE_OBJECT,
            which,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            &mut descriptor,
        )
    };
    if status != 0 {
        return format!(
            "{}: unread, {}",
            path.display(),
            std::io::Error::from_raw_os_error(status as i32)
        );
    }
    let mut text: *mut u16 = std::ptr::null_mut();
    // SAFETY: `descriptor` is the call's, and `text` receives a LocalAlloc'ed string.
    let made = unsafe {
        ConvertSecurityDescriptorToStringSecurityDescriptorW(
            descriptor,
            SDDL_REVISION_1,
            which,
            &mut text,
            std::ptr::null_mut(),
        )
    };
    let sddl = if made == 0 || text.is_null() {
        format!("unconverted, {}", std::io::Error::last_os_error())
    } else {
        // SAFETY: the call returned a NUL-terminated wide string at `text`.
        let len = (0..).take_while(|&i| unsafe { *text.add(i) } != 0).count();
        // SAFETY: `len` wide chars precede the NUL.
        let sddl = String::from_utf16_lossy(unsafe { std::slice::from_raw_parts(text, len) });
        // SAFETY: LocalAlloc'ed by the call, and freed once.
        unsafe { LocalFree(text as HLOCAL) };
        sddl
    };
    // SAFETY: LocalAlloc'ed by the call, and freed once.
    unsafe { LocalFree(descriptor as HLOCAL) };
    format!("{}: {sddl}", path.display())
}

/// The trustees of `sddl`'s DACL entries, as SDDL names them: `SY`, or a SID's string.
fn trustees(sddl: &str) -> Vec<String> {
    let dacl = sddl.split_once("D:").map_or("", |(_, dacl)| dacl);
    dacl.split('(')
        .skip(1)
        .filter_map(|ace| ace.split(')').next()?.rsplit(';').next())
        .map(str::to_owned)
        .collect()
}

#[test]
fn an_unsigned_app_at_a_protected_install_pairs_as_one_when_an_administrator_makes_it() {
    // The MSI's %ProgramFiles%\rlx, end to end. Making it needs an administrator, as CI's
    // runner is; elsewhere it is skipped, with a note, unless RLXD_GATE_PEER_REQUIRED says
    // it must run. Each path's whole owner and DACL is set, then read back before rlxd
    // starts: in run 46406234201 icacls (/setowner, /inheritance:r with /grant:r on the
    // folder, /reset on the exe) left the exe writable by the runner's user, and nothing
    // in the log said how (#5468).
    let (home, exe) = unsigned_install("protected");
    let top = exe.parent().unwrap().to_path_buf();
    let made =
        set_security(&top, PROTECTED_FOLDER).and_then(|()| set_security(&exe, PROTECTED_EXE));
    if let Err(why) = made {
        assert!(
            std::env::var_os("RLXD_GATE_PEER_REQUIRED").is_none(),
            "an administrator is required here, to make an install only administrators \
             write: {why}"
        );
        eprintln!(
            "skipped: only an administrator can make an install only administrators write \
             ({why})"
        );
        return;
    }
    let user = rlxd_client::windows::Sid::current_user()
        .and_then(|sid| sid.to_string_form())
        .unwrap();
    let dump = || {
        format!(
            "{}\n{}\nrlxd's user: {user}",
            security_of(&exe),
            security_of(&top)
        )
    };
    for path in [&exe, &top] {
        let read = security_of(path);
        assert!(
            read.contains(": O:BAD:P"),
            "the setup's owner or protection: {}",
            dump()
        );
        let mut who = trustees(&read);
        who.sort();
        assert_eq!(who, ["BA", "BU", "SY"], "the setup's entries: {}", dump());
    }
    home.start();
    let run = home.run_of(&exe, &["call", "gate.pair"]);
    assert_eq!(run.code(), Some(0), "{run:?}\n{}\n{}", dump(), home.log());
    assert_eq!(run.data()["trust"], "unsigned_protected", "{run:?}");
    let credential = run.data()["gate_credential"].as_str().unwrap().to_owned();
    let app = [
        "call",
        "--role",
        "app",
        "--gate-credential",
        &credential,
        "status",
    ];
    let run = home.run_of(&exe, &app);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(
        run.data()["gate_holder_trust"],
        "unsigned_protected",
        "{run:?}"
    );
    assert_eq!(home.rlxd(&app).error_code(), "not_gate", "another binary");
}
