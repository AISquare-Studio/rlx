//! macOS: `rlxd serve --detach` leaves the app that ran it (task #87). macOS holds a process
//! responsible for each process (TCC asks in its name, RunningBoard counts against it), and
//! a child inherits its parent's across fork, exec and `setsid`. So the app that started a
//! detached rlxd stayed responsible for it, though rlxd outlives it. Now the detached rlxd
//! is its own responsible process.
//!
//! The starter here is a test parent, a plain process that is its own responsible process
//! (started disclaimed, as a terminal starts its shells), and is not one of Apple's
//! binaries, so that it passes its responsibility on as an app does: a self-responsible
//! *platform* binary (Apple's `sh` or `python3`) does not pass it to a binary that isn't
//! one. The parent is this test binary ([`helper_parent`]). It starts a control child as
//! before ([`helper_control`]), which shows it does pass it on here, then `rlxd serve
//! --detach`. The disclaimed spawn and the read of a responsible pid are this file's own,
//! not rlxd's (`src/responsible.rs`), so a change there can't hide here.

#![cfg(target_os = "macos")]
#![allow(unsafe_code)]

mod common;

use std::collections::BTreeMap;
use std::ffi::{CString, OsString};
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

use common::TestHome;
use serde_json::{Value, json};

/// Set on the test parent ([`helper_parent`]): the rlxd it starts.
const PARENT: &str = "RLXD_RESPONSIBLE_HELPER_PARENT";

/// Set on the parent's control child ([`helper_control`]).
const CONTROL: &str = "RLXD_RESPONSIBLE_HELPER_CONTROL";

/// Where the parent writes its control child's pid, in the home.
const CONTROL_PID: &str = "control.pid";

/// The pid macOS holds responsible for `pid`, through libquarantine's
/// `responsibility_get_pid_responsible_for_pid`, which needs no root.
fn responsible(pid: libc::pid_t) -> libc::pid_t {
    type GetFn = unsafe extern "C" fn(libc::pid_t) -> libc::pid_t;
    // SAFETY: a lookup by a NUL-terminated name.
    let get = unsafe {
        libc::dlsym(
            libc::RTLD_DEFAULT,
            c"responsibility_get_pid_responsible_for_pid".as_ptr(),
        )
    };
    assert!(
        !get.is_null(),
        "this macOS has no responsibility_get_pid_responsible_for_pid"
    );
    // SAFETY: the function of that name, whose C signature GetFn is; it reads only.
    unsafe { std::mem::transmute::<*mut libc::c_void, GetFn>(get)(pid) }
}

/// The test parent, started disclaimed, and its control child.
struct Parent {
    pid: libc::pid_t,
    control: libc::pid_t,
    log: PathBuf,
}

impl Parent {
    /// Starts the test parent in `home`'s environment (as [`TestHome::command_of`] gives
    /// it), disclaimed, and waits until it has started its control child and its rlxd
    /// answers.
    fn start(home: &TestHome) -> Self {
        let rlxd = common::rlxd_binary();
        let mut command = home.command_of(
            &std::env::current_exe().unwrap(),
            &[
                "--exact",
                "helper_parent",
                "--nocapture",
                "--test-threads=1",
            ],
        );
        command.env(PARENT, &rlxd);
        let log = home.root().join("parent.log");
        let pid = spawn_disclaimed(&command, &log);
        let mut parent = Self {
            pid,
            control: 0,
            log,
        };
        let control = home.root().join(CONTROL_PID);
        parent.control = parent.wait_for("its control child", || {
            std::fs::read_to_string(&control)
                .ok()
                .and_then(|pid| pid.trim().parse().ok())
        });
        parent
    }

    /// Waits up to 30 s for `seen`, or fails with the parent's output.
    fn wait_for<T>(&self, what: &str, mut seen: impl FnMut() -> Option<T>) -> T {
        let deadline = Instant::now() + Duration::from_secs(30);
        loop {
            if let Some(found) = seen() {
                return found;
            }
            assert!(
                Instant::now() < deadline,
                "the test parent never had {what}: {}",
                std::fs::read_to_string(&self.log).unwrap_or_default()
            );
            thread::sleep(Duration::from_millis(50));
        }
    }

    /// Ends the parent with SIGKILL, and reaps it.
    fn kill(&mut self) {
        if self.pid > 0 {
            // SAFETY: a signal to, then a wait for, this test's own child.
            unsafe {
                libc::kill(self.pid, libc::SIGKILL);
                libc::waitpid(self.pid, std::ptr::null_mut(), 0);
            }
            self.pid = 0;
        }
    }
}

impl Drop for Parent {
    fn drop(&mut self) {
        self.kill();
        if self.control > 0 {
            // SAFETY: a signal to the control child this test's parent started.
            unsafe { libc::kill(self.control, libc::SIGKILL) };
        }
    }
}

/// Starts `command` with `posix_spawn`, its responsibility disclaimed, as a terminal app
/// starts a shell: it is its own responsible process. Its environment is this process's
/// with `command`'s changes ([`TestHome::command_of`] clears none), its stdin is
/// `/dev/null` and its output goes to `log`, and it inherits no other descriptor. Its pid.
fn spawn_disclaimed(command: &Command, log: &Path) -> libc::pid_t {
    type DisclaimFn =
        unsafe extern "C" fn(*mut libc::posix_spawnattr_t, libc::c_int) -> libc::c_int;
    let cstring = |bytes: Vec<u8>| CString::new(bytes).unwrap();
    let program = cstring(command.get_program().as_bytes().to_vec());
    let mut arguments = vec![program.clone()];
    arguments.extend(
        command
            .get_args()
            .map(|arg| cstring(arg.as_bytes().to_vec())),
    );
    let mut environment: BTreeMap<OsString, OsString> = std::env::vars_os().collect();
    for (name, value) in command.get_envs() {
        match value {
            Some(value) => environment.insert(name.to_owned(), value.to_owned()),
            None => environment.remove(name),
        };
    }
    let environment: Vec<CString> = environment
        .into_iter()
        .map(|(name, value)| {
            let mut entry = name.into_vec();
            entry.push(b'=');
            entry.extend(value.into_vec());
            cstring(entry)
        })
        .collect();
    let pointers = |strings: &[CString]| -> Vec<*mut libc::c_char> {
        strings
            .iter()
            .map(|string| string.as_ptr().cast_mut())
            .chain(std::iter::once(std::ptr::null_mut()))
            .collect()
    };
    let (argv, envp) = (pointers(&arguments), pointers(&environment));
    let null = c"/dev/null";
    let log = cstring(log.as_os_str().as_bytes().to_vec());

    // SAFETY: a lookup by a NUL-terminated name.
    let disclaim = unsafe {
        libc::dlsym(
            libc::RTLD_DEFAULT,
            c"responsibility_spawnattrs_setdisclaim".as_ptr(),
        )
    };
    assert!(
        !disclaim.is_null(),
        "this macOS has no responsibility_spawnattrs_setdisclaim"
    );
    let mut attributes: libc::posix_spawnattr_t = std::ptr::null_mut();
    let mut actions: libc::posix_spawn_file_actions_t = std::ptr::null_mut();
    let mut pid: libc::pid_t = 0;
    // SAFETY: the attributes and actions are initialised before use and destroyed after;
    // every string is NUL-terminated, in NULL-terminated arrays alive across the spawn;
    // `disclaim` is the function of that name, whose C signature DisclaimFn is.
    unsafe {
        assert_eq!(libc::posix_spawnattr_init(&raw mut attributes), 0);
        // Only what the actions open is inherited: no other test's pipe.
        let flags = libc::POSIX_SPAWN_CLOEXEC_DEFAULT as libc::c_short;
        assert_eq!(
            libc::posix_spawnattr_setflags(&raw mut attributes, flags),
            0
        );
        let disclaim = std::mem::transmute::<*mut libc::c_void, DisclaimFn>(disclaim);
        assert_eq!(disclaim(&raw mut attributes, 1), 0);
        assert_eq!(libc::posix_spawn_file_actions_init(&raw mut actions), 0);
        let opens = [
            (0, null.as_ptr(), libc::O_RDONLY),
            (
                1,
                log.as_ptr(),
                libc::O_WRONLY | libc::O_CREAT | libc::O_APPEND,
            ),
            (
                2,
                log.as_ptr(),
                libc::O_WRONLY | libc::O_CREAT | libc::O_APPEND,
            ),
        ];
        for (fd, path, flags) in opens {
            let opened =
                libc::posix_spawn_file_actions_addopen(&raw mut actions, fd, path, flags, 0o600);
            assert_eq!(opened, 0);
        }
        let spawned = libc::posix_spawn(
            &raw mut pid,
            program.as_ptr(),
            &raw const actions,
            &raw const attributes,
            argv.as_ptr(),
            envp.as_ptr(),
        );
        libc::posix_spawn_file_actions_destroy(&raw mut actions);
        libc::posix_spawnattr_destroy(&raw mut attributes);
        assert_eq!(spawned, 0, "{}", std::io::Error::from_raw_os_error(spawned));
    }
    pid
}

/// Not a test of its own: the test parent. It starts its control child, then `rlxd serve
/// --detach` (each as any program starts a child), and stays until it is killed.
#[test]
fn helper_parent() {
    let Some(rlxd) = std::env::var_os(PARENT) else {
        return;
    };
    let home = PathBuf::from(std::env::var_os("AISQUARE_HOME").expect("its home"));
    let mut control = Command::new(std::env::current_exe().unwrap())
        .args([
            "--exact",
            "helper_control",
            "--nocapture",
            "--test-threads=1",
        ])
        .env(CONTROL, "1")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .expect("the control child starts");
    std::fs::write(home.join(CONTROL_PID), control.id().to_string()).unwrap();
    let started = Command::new(rlxd)
        .args(["serve", "--detach"])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .status()
        .expect("rlxd serve --detach runs");
    eprintln!("rlxd serve --detach: {started}");
    thread::sleep(Duration::from_secs(300));
    // Killed long before, as a rule: else it ends its control child itself.
    let _ = control.kill();
    let _ = control.wait();
}

/// Not a test of its own: the test parent's control child, which stays until it is killed.
#[test]
fn helper_control() {
    if std::env::var_os(CONTROL).is_some() {
        thread::sleep(Duration::from_secs(300));
    }
}

/// Waits until `home`'s rlxd answers `status`: its pid.
fn answering(home: &TestHome, parent: &Parent) -> libc::pid_t {
    parent.wait_for("an rlxd that answers", || {
        let run = home.rlxd(&["status", "--json"]);
        (run.code() == Some(0)).then(|| {
            let pid = run.data()["pid"].as_u64().expect("status says its pid");
            libc::pid_t::try_from(pid).expect("a pid")
        })
    })
}

#[test]
fn a_detached_rlxd_is_its_own_responsible_process_not_its_starters() {
    let home = TestHome::new();
    let parent = Parent::start(&home);
    let rlxd = answering(&home, &parent);
    assert_eq!(
        responsible(parent.pid),
        parent.pid,
        "the test parent is its own responsible process, as an app is"
    );
    assert_eq!(
        responsible(parent.control),
        parent.pid,
        "a child the parent starts as before is the parent's: so it passes it on here"
    );
    assert_eq!(
        responsible(rlxd),
        rlxd,
        "the detached rlxd is its own responsible process, not its starter's ({}): {}",
        parent.pid,
        home.log()
    );
    let said = format!(
        "responsibility: rlxd is its own responsible process, no longer pid {} (",
        parent.pid
    );
    assert!(home.log().contains(&said), "{said}: {}", home.log());
}

/// `pty.list`, which must succeed.
fn list(home: &TestHome) -> Value {
    let run = home.rlxd(&["call", "pty.list"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    run.data()
}

#[test]
fn a_detached_rlxd_and_its_pty_outlive_their_starter_killed() {
    let home = TestHome::new();
    let mut parent = Parent::start(&home);
    let rlxd = answering(&home, &parent);
    let params = json!({"argv": ["sh", "-c", "sleep 300"], "cols": 80, "rows": 24});
    let spawned = home.rlxd(&["call", "pty.spawn", &params.to_string()]);
    assert_eq!(spawned.code(), Some(0), "{spawned:?}");
    let before = list(&home);
    let ptys = before["ptys"].as_array().expect("a list");
    assert_eq!(ptys.len(), 1, "{before:#}");
    assert_eq!(ptys[0]["exited"], false, "{before:#}");
    let pty = libc::pid_t::try_from(ptys[0]["pid"].as_u64().unwrap()).unwrap();

    parent.kill();
    thread::sleep(Duration::from_secs(1));

    let run = home.rlxd(&["status", "--json"]);
    assert_eq!(run.code(), Some(0), "rlxd ended with its starter: {run:?}");
    assert_eq!(run.data()["pid"], rlxd, "the same rlxd, not another");
    assert_eq!(list(&home), before, "the same PTY, still running");
    // SAFETY: signal 0 only asks whether the process is there.
    assert_eq!(
        unsafe { libc::kill(pty, 0) },
        0,
        "the PTY's sleep still runs"
    );
}

#[test]
fn without_a_responsibility_function_rlxd_says_so_once_and_runs_as_before() {
    for missing in [
        "responsibility_spawnattrs_setdisclaim",
        "responsibility_get_pid_responsible_for_pid",
    ] {
        let home = TestHome::new().with_env("RLXD_TEST_RESPONSIBILITY_MISSING", missing);
        let parent = Parent::start(&home);
        let rlxd = answering(&home, &parent);
        assert_eq!(
            responsible(rlxd),
            parent.pid,
            "{missing}: as before, the starter's"
        );
        let log = home.log();
        let said: Vec<&str> = log
            .lines()
            .filter(|line| line.contains("responsibility: "))
            .collect();
        assert_eq!(said.len(), 1, "{missing}: one line: {log}");
        assert!(
            said[0].contains(&format!(
                "this macOS has no {missing}, so rlxd runs as before"
            )),
            "{}",
            said[0]
        );
        assert!(said[0].contains(" warn "), "a warning: {}", said[0]);
    }
}
