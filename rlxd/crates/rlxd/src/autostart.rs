//! Start at login (handoff addendum 7.2, #19 SP2): `rlxd autostart on|off`, and the
//! reconcile behind `status.autostart`.
//!
//! - **One implementation, rlx's.** The login item (its names, its plist or unit, linger,
//!   the OS's removal respected) is `services/service_login.py`'s. `rlxd autostart on` runs
//!   `rlx --json service install --no-linger` (linger stays the person's call), `off` runs
//!   `rlx --json service uninstall`, the `rlx` the brain runs (`install::rlx_to_run`), told
//!   this home (`RLX_HOME`, `AISQUARE_HOME`), as rlx's `core.spawn.rlxd_env` tells rlxd. A
//!   failure is `autostart_failed`, with rlx's own message.
//! - **One store, `config.toml`'s `[service] start_at_login`**, which rlx writes. rlxd's
//!   settings refuse any key that names it (`rlxd_proto::setting_keys::NEVER`).
//! - **`status.autostart`** is what `rlx --json service reconcile` says: `{choice,
//!   registered}`, the choice written off first when the OS took the item away. The service's
//!   child reads it in its own process as it starts and every ten minutes, and tells rlxd
//!   (`crate::service`); `autostart.refresh` and `rlxd autostart` run it as a process.

use std::ffi::OsString;
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Output, Stdio};
use std::thread;
use std::time::{Duration, Instant};

use rlxd_client::{Home, install};
use rlxd_proto::{Autostart, Data, methods, service_codes};
use serde_json::Value;

use crate::cli::{self, AskError};
use crate::out;

/// How long one `rlx` command of these may take.
pub const RLX_WAIT: Duration = Duration::from_secs(60);

/// What `rlxd autostart on` and `off` run, after `rlx --json`.
const ON: [&str; 3] = ["service", "install", "--no-linger"];
const OFF: [&str; 2] = ["service", "uninstall"];
/// What reads start at login, after `rlx --json`.
pub const RECONCILE: [&str; 2] = ["service", "reconcile"];

/// `rlxd autostart on|off`: rlx adds or takes away this home's login item, and writes the
/// choice; then `status.autostart`, from the running rlxd (`autostart.refresh`), or read
/// here when none runs, with what rlx added in `said`, such as that rlxd runs on.
pub fn autostart(on: bool) -> ExitCode {
    let home = match Home::from_env() {
        Ok(home) => home,
        Err(e) => return out::fail(service_codes::AUTOSTART_FAILED, &e.to_string(), None),
    };
    let Some(rlx) = rlx() else {
        return out::fail(
            service_codes::AUTOSTART_FAILED,
            "no rlx was found beside rlxd, in the install folders or on PATH: reinstall rlx",
            None,
        );
    };
    let args: &[&str] = if on { &ON } else { &OFF };
    let said = match run_rlx(&rlx, args, &home, Told::Inherited) {
        Ok(stdout) => added(&stdout),
        Err(message) => return out::fail(service_codes::AUTOSTART_FAILED, &message, None),
    };
    let with_said = |mut data: Data| {
        if let Some(said) = said {
            data.insert("said".to_owned(), Value::String(said));
        }
        out::succeed(data)
    };
    match cli::ask(&home, methods::AUTOSTART_REFRESH) {
        Ok(reply) => match reply.data() {
            Some(data) => with_said(data.clone()),
            None => out::print_reply(&reply),
        },
        Err(AskError::NotRunning(_)) => match reconcile(&rlx, &home, Told::Inherited) {
            Ok(autostart) => with_said(data_of(autostart)),
            Err(message) => out::fail(service_codes::AUTOSTART_FAILED, &message, None),
        },
        Err(e) => cli::report(e),
    }
}

/// What rlx had to add to a change it made, for a person: that rlxd runs on, and what it
/// holds (`said`, `service uninstall`'s), or an install's `notes`.
fn added(stdout: &[u8]) -> Option<String> {
    let said: Value = serde_json::from_slice(stdout).ok()?;
    if let Some(text) = said["said"].as_str() {
        return Some(text.to_owned());
    }
    let notes: Vec<&str> = said["notes"]
        .as_array()?
        .iter()
        .filter_map(Value::as_str)
        .collect();
    (!notes.is_empty()).then(|| notes.join("; "))
}

/// The `rlx` to run: the brain's (`install::rlx_to_run`).
pub fn rlx() -> Option<PathBuf> {
    let beside = std::env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(PathBuf::from));
    install::rlx_to_run(beside.as_deref())
}

/// The environment an `rlx` of these runs in.
pub enum Told {
    /// This process's, with the home named: the `rlxd autostart` a person or the app runs.
    Inherited,
    /// Exactly these, a child of the daemon's (`crate::child_env::vars`).
    Exactly(Vec<(OsString, OsString)>),
}

/// `rlx --json service reconcile`: start at login as it stands, the choice written off first
/// when the OS took the item away. Why not, as rlx said it.
pub fn reconcile(rlx: &Path, home: &Home, told: Told) -> Result<Autostart, String> {
    let stdout = run_rlx(rlx, &RECONCILE, home, told)?;
    autostart_of(&stdout)
}

/// `{"autostart": {"choice", "registered"}}`'s autostart.
pub fn autostart_of(stdout: &[u8]) -> Result<Autostart, String> {
    let said: Value = serde_json::from_slice(stdout)
        .map_err(|_| format!("rlx said no start at login: {}", text_of(stdout)))?;
    serde_json::from_value(said["autostart"].clone())
        .map_err(|_| format!("rlx said no start at login: {}", text_of(stdout)))
}

/// `status.autostart` as data.
pub fn data_of(autostart: Autostart) -> Data {
    match serde_json::to_value(autostart) {
        Ok(Value::Object(data)) => data,
        _ => Data::new(),
    }
}

/// Runs `rlx --json args…` for `home`, within [`RLX_WAIT`]: its stdout, or why it failed in
/// rlx's own words (its JSON `detail`, else its error code, else what it wrote on stderr).
fn run_rlx(rlx: &Path, args: &[&str], home: &Home, told: Told) -> Result<Vec<u8>, String> {
    let mut command = Command::new(rlx);
    command
        .arg("--json")
        .args(args)
        .current_dir(home.root())
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    match told {
        Told::Inherited => {
            command
                .env("RLX_HOME", home.root())
                .env("AISQUARE_HOME", home.root());
        }
        Told::Exactly(env) => {
            command.env_clear().envs(env);
        }
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        // CREATE_NO_WINDOW: rlxd has no console, and rlx, a console program, would open one,
        // its window with it, each time start at login is read.
        command.creation_flags(0x0800_0000);
    }
    let done = run_within(&mut command, RLX_WAIT)
        .map_err(|e| format!("{} could not run: {e}", rlx.display()))?;
    if done.status.success() {
        return Ok(done.stdout);
    }
    Err(said_by(&done))
}

/// What a failed rlx said: its JSON's `detail` or `message`, else its `error`, else its
/// stderr, else how it ended.
pub fn said_by(done: &Output) -> String {
    if let Ok(said) = serde_json::from_slice::<Value>(&done.stdout) {
        for key in ["detail", "message", "error"] {
            if let Some(text) = said[key].as_str().filter(|text| !text.is_empty()) {
                return text.to_owned();
            }
        }
    }
    let stderr = text_of(&done.stderr);
    if !stderr.is_empty() {
        return stderr;
    }
    format!("rlx ended ({})", done.status)
}

fn text_of(bytes: &[u8]) -> String {
    let text = String::from_utf8_lossy(bytes);
    let shown: String = text.trim().chars().take(500).collect();
    shown
}

/// `command`'s output, killed past `timeout`.
fn run_within(command: &mut Command, timeout: Duration) -> io::Result<Output> {
    let mut child = command.spawn()?;
    let mut stdout = child.stdout.take();
    let mut stderr = child.stderr.take();
    let reading = thread::spawn(move || {
        let mut out = Vec::new();
        if let Some(stream) = stdout.as_mut() {
            let _ = stream.read_to_end(&mut out);
        }
        out
    });
    let erring = thread::spawn(move || {
        let mut err = Vec::new();
        if let Some(stream) = stderr.as_mut() {
            let _ = stream.read_to_end(&mut err);
        }
        err
    });
    let deadline = Instant::now() + timeout;
    let status = loop {
        if let Some(status) = child.try_wait()? {
            break status;
        }
        if Instant::now() >= deadline {
            let _ = child.kill();
            let _ = child.wait();
            return Err(io::Error::new(
                io::ErrorKind::TimedOut,
                format!("it did not end within {} s", timeout.as_secs()),
            ));
        }
        thread::sleep(Duration::from_millis(20));
    };
    Ok(Output {
        status,
        stdout: reading.join().unwrap_or_default(),
        stderr: erring.join().unwrap_or_default(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn what_rlx_adds_to_a_change_is_passed_on() {
        let off = br#"{"at_login": {}, "said": "rlxd holds 1 live PTY, so it runs on"}"#;
        assert_eq!(added(off).unwrap(), "rlxd holds 1 live PTY, so it runs on");
        let on = br#"{"at_login": {}, "notes": ["one", "two"], "service": null}"#;
        assert_eq!(added(on).unwrap(), "one; two");
        for nothing in [
            &br#"{"notes": []}"#[..],
            br#"{"at_login": {}}"#,
            b"not json",
        ] {
            assert_eq!(added(nothing), None);
        }
    }

    #[test]
    fn start_at_login_is_read_from_what_reconcile_prints() {
        let said = br#"{"autostart": {"choice": null, "registered": false}, "reconciled": false}"#;
        assert_eq!(autostart_of(said), Ok(Autostart::new(None, false)));
        let off = br#"{"autostart": {"choice": false, "registered": false}, "reconciled": true}"#;
        assert_eq!(autostart_of(off), Ok(Autostart::new(Some(false), false)));
        assert!(autostart_of(b"not json").is_err());
    }
}
