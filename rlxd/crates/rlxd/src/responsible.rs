//! macOS: a detached rlxd is its own responsible process (task #87).
//!
//! macOS holds one process responsible for each process: TCC asks about, and grants,
//! access in the responsible process's name, and RunningBoard counts a process against it.
//! A process's own children inherit it, across `fork`, `exec` and `setsid`. So an app
//! (rlx.app, a terminal, an IDE) that ran `rlxd serve --detach` stayed responsible for
//! rlxd, and for every Claude Code and PTY rlxd ran, though rlxd outlives it. A terminal app
//! starts each shell with its responsibility disclaimed instead: `posix_spawn` with
//! `responsibility_spawnattrs_setdisclaim`, so that the shell is its own.
//!
//! A detached rlxd (`serve --background`) does the same first thing, unless it is already
//! its own responsible process, as one that launchd starts is. It starts itself again in
//! place, disclaimed: `posix_spawn` with `POSIX_SPAWN_SETEXEC` runs the same binary, with the
//! same arguments and environment, in the same process. Its pid, session, descriptors and
//! standard streams stay, so the starter's wait for it (`serve::start`) is unchanged. The
//! new image finds [`WAS_VAR`], which names the pid it belonged to, so it does so once only,
//! and says in its log what it was ([`Outcome::line`]).
//!
//! Both functions are private to macOS (libquarantine's), so they are looked up with
//! `dlsym`. If either is missing, rlxd says so in one line of its log and runs as before,
//! its starter's. Nothing here makes a start fail.

use std::ffi::{CStr, CString, c_void};
use std::io;
use std::os::unix::ffi::{OsStrExt, OsStringExt};

/// libquarantine's function that reads the pid responsible for a pid.
pub const GET: &CStr = c"responsibility_get_pid_responsible_for_pid";

/// libquarantine's function that marks `posix_spawn` attributes so that the new process is
/// its own responsible process.
pub const DISCLAIM: &CStr = c"responsibility_spawnattrs_setdisclaim";

/// Set on the rlxd that starts itself again disclaimed: the pid that was responsible for
/// it. Read and removed first thing (an rlxd's children never get it either: none is on
/// `child_env`'s allowlist).
pub const WAS_VAR: &str = "RLXD_RESPONSIBLE_WAS";

/// `responsibility_get_pid_responsible_for_pid(pid)`.
type GetFn = unsafe extern "C" fn(libc::pid_t) -> libc::pid_t;

/// `responsibility_spawnattrs_setdisclaim(attrs, disclaim)`.
type DisclaimFn = unsafe extern "C" fn(*mut libc::posix_spawnattr_t, libc::c_int) -> libc::c_int;

/// The two functions, found.
#[derive(Clone, Copy)]
pub struct Functions {
    get: GetFn,
    disclaim: DisclaimFn,
}

impl Functions {
    /// Finds both through `resolve`, which gives a symbol's address, or null where it is
    /// missing (`dlsym`, or a test's stand-in). The name of the first one missing.
    #[allow(unsafe_code)]
    pub fn find(resolve: impl Fn(&CStr) -> *mut c_void) -> Result<Self, &'static CStr> {
        let get = resolve(GET);
        if get.is_null() {
            return Err(GET);
        }
        let disclaim = resolve(DISCLAIM);
        if disclaim.is_null() {
            return Err(DISCLAIM);
        }
        // SAFETY: both are the addresses of the functions of these names, whose C
        // signatures `GetFn` and `DisclaimFn` are.
        unsafe {
            Ok(Self {
                get: std::mem::transmute::<*mut c_void, GetFn>(get),
                disclaim: std::mem::transmute::<*mut c_void, DisclaimFn>(disclaim),
            })
        }
    }

    /// The pid responsible for `pid`, or -1 where it cannot be read.
    #[allow(unsafe_code)]
    pub fn responsible_for(self, pid: libc::pid_t) -> libc::pid_t {
        // SAFETY: it only reads the kernel's record of `pid`.
        unsafe { (self.get)(pid) }
    }
}

/// `dlsym(RTLD_DEFAULT, name)`: every image this process has loaded, libSystem's
/// libquarantine among them.
#[allow(unsafe_code)]
pub fn dlsym(name: &CStr) -> *mut c_void {
    // SAFETY: a lookup by a NUL-terminated name.
    unsafe { libc::dlsym(libc::RTLD_DEFAULT, name.as_ptr()) }
}

/// What became of rlxd's responsibility, for its log once that is open.
#[derive(Debug)]
pub enum Outcome {
    /// It was its own responsible process as it started: nothing was done.
    Own,
    /// It started itself again disclaimed, and is its own now: it was `was`'s.
    Disclaimed {
        /// The pid that was responsible for it.
        was: libc::pid_t,
    },
    /// This macOS lacks the named function: rlxd stays its starter's.
    Missing(&'static CStr),
    /// Starting itself again failed: rlxd stays `was`'s.
    Failed {
        /// The pid that is responsible for it.
        was: libc::pid_t,
        /// Why `posix_spawn` failed.
        error: io::Error,
    },
    /// It started itself again disclaimed, and `now` is still responsible for it.
    Still {
        /// The pid that was responsible for it before.
        was: libc::pid_t,
        /// The pid that is responsible for it now.
        now: libc::pid_t,
    },
}

impl Outcome {
    /// Its line in rlxd's log, and whether that is a warning: one line, whatever happened.
    pub fn line(&self) -> (bool, String) {
        const AS_BEFORE: &str = "so rlxd runs as before, belonging to the process that \
                                 started it (macOS may end it with that app)";
        match self {
            Self::Own => (
                false,
                "responsibility: rlxd is its own responsible process".into(),
            ),
            Self::Disclaimed { was } => (
                false,
                format!(
                    "responsibility: rlxd is its own responsible process, no longer {}",
                    named(*was)
                ),
            ),
            Self::Missing(name) => (
                true,
                format!(
                    "responsibility: this macOS has no {}, {AS_BEFORE}",
                    name.to_string_lossy()
                ),
            ),
            Self::Failed { was, error } => (
                true,
                format!(
                    "responsibility: rlxd could not start itself again disclaimed ({error}), \
                     {AS_BEFORE}: {}",
                    named(*was)
                ),
            ),
            Self::Still { was, now } => (
                true,
                format!(
                    "responsibility: rlxd started itself again disclaimed, and still belongs \
                     to {} (before: {})",
                    named(*now),
                    named(*was)
                ),
            ),
        }
    }
}

/// `pid`, with its program's name where it can be read: "pid 88101 (iTerm2)".
#[allow(unsafe_code)]
fn named(pid: libc::pid_t) -> String {
    let mut name = [0u8; 256];
    // SAFETY: proc_name writes at most the buffer's size, and says how many bytes.
    let len = unsafe { libc::proc_name(pid, name.as_mut_ptr().cast(), name.len() as u32) };
    match usize::try_from(len) {
        Ok(len) if len > 0 => format!(
            "pid {pid} ({})",
            String::from_utf8_lossy(&name[..len.min(name.len())])
        ),
        _ => format!("pid {pid}"),
    }
}

/// What a detached rlxd does about its responsibility, from what it finds.
#[derive(Debug)]
pub enum Step {
    /// Nothing more: the outcome, for the log.
    Done(Outcome),
    /// Start itself again disclaimed: `was` is responsible for it now.
    Again {
        /// The pid responsible for it now.
        was: libc::pid_t,
    },
}

/// What to do, given what is responsible for this process (`now`, -1 where it could not be
/// read), its own pid, and [`WAS_VAR`] as it found it (`was`): an rlxd that has started
/// itself again never does so twice.
pub fn step(own: libc::pid_t, now: libc::pid_t, was: Option<libc::pid_t>) -> Step {
    match (now == own, was) {
        (true, None) => Step::Done(Outcome::Own),
        (true, Some(was)) => Step::Done(Outcome::Disclaimed { was }),
        (false, Some(was)) => Step::Done(Outcome::Still { was, now }),
        (false, None) => Step::Again { was: now },
    }
}

/// `rlxd serve --background`'s first step on macOS: makes rlxd its own responsible process,
/// by starting itself again disclaimed (which does not return), unless it is already.
/// What it found, for the log.
#[allow(unsafe_code)]
pub fn take() -> Outcome {
    let was = std::env::var_os(WAS_VAR);
    if was.is_some() {
        // SAFETY: rlxd runs this first, before it starts any thread, so nothing reads the
        // environment as it changes.
        unsafe { std::env::remove_var(WAS_VAR) };
    }
    let was = was.and_then(|pid| pid.to_str()?.parse().ok());
    take_with(&resolver(), was)
}

/// [`take`], its functions found through `resolve`, and `was` what [`WAS_VAR`] said. Where
/// both are found and this process is not its own responsible process, it starts itself
/// again: only `serve --background` may call it so.
pub fn take_with(resolve: &dyn Fn(&CStr) -> *mut c_void, was: Option<libc::pid_t>) -> Outcome {
    let functions = match Functions::find(resolve) {
        Ok(functions) => functions,
        Err(missing) => return Outcome::Missing(missing),
    };
    let own = std::process::id().cast_signed();
    match step(own, functions.responsible_for(own), was) {
        Step::Done(outcome) => outcome,
        Step::Again { was } => Outcome::Failed {
            was,
            error: again(functions, was),
        },
    }
}

/// The resolver rlxd uses: `dlsym`. Test builds only (`debug-methods`): a function that
/// `RLXD_TEST_RESPONSIBILITY_MISSING` names is missing, as on a macOS without it.
fn resolver() -> impl Fn(&CStr) -> *mut c_void {
    let missing = test_missing();
    move |name: &CStr| {
        if missing.as_deref() == Some(name.to_bytes()) {
            return std::ptr::null_mut();
        }
        dlsym(name)
    }
}

/// Test builds only: the function `RLXD_TEST_RESPONSIBILITY_MISSING` names, which this rlxd
/// takes to be missing.
#[cfg(feature = "debug-methods")]
fn test_missing() -> Option<Vec<u8>> {
    std::env::var_os("RLXD_TEST_RESPONSIBILITY_MISSING").map(std::ffi::OsString::into_vec)
}

/// A release build finds what the system has.
#[cfg(not(feature = "debug-methods"))]
fn test_missing() -> Option<Vec<u8>> {
    None
}

/// Starts this process's program again in this process (`POSIX_SPAWN_SETEXEC`), with its
/// arguments and environment and [`WAS_VAR`] set to `was`, its responsibility disclaimed.
/// Returns only if that failed: why.
#[allow(unsafe_code)]
fn again(functions: Functions, was: libc::pid_t) -> io::Error {
    let program = match std::env::current_exe() {
        Ok(program) => program,
        Err(e) => return e,
    };
    let Ok(program) = CString::new(program.into_os_string().into_vec()) else {
        return io::Error::new(io::ErrorKind::InvalidInput, "a NUL in rlxd's path");
    };
    let arguments: Vec<CString> = std::env::args_os()
        .filter_map(|argument| CString::new(argument.into_vec()).ok())
        .collect();
    let mut environment: Vec<CString> = std::env::vars_os()
        .filter_map(|(name, value)| {
            let mut entry = name.into_vec();
            entry.push(b'=');
            entry.extend_from_slice(value.as_bytes());
            CString::new(entry).ok()
        })
        .collect();
    environment.extend(CString::new(format!("{WAS_VAR}={was}")).ok());
    let argv = pointers(&arguments);
    let envp = pointers(&environment);

    let mut attributes: libc::posix_spawnattr_t = std::ptr::null_mut();
    // SAFETY: initialises `attributes`, destroyed below if the spawn returns.
    let made = unsafe { libc::posix_spawnattr_init(&raw mut attributes) };
    if made != 0 {
        return io::Error::from_raw_os_error(made);
    }
    // SAFETY: `attributes` was initialised above; the flag is a c_short's.
    let mut failed = unsafe {
        libc::posix_spawnattr_setflags(
            &raw mut attributes,
            libc::POSIX_SPAWN_SETEXEC as libc::c_short,
        )
    };
    if failed == 0 {
        // SAFETY: as above; `disclaim` is the function of that name.
        failed = unsafe { (functions.disclaim)(&raw mut attributes, 1) };
    }
    if failed == 0 {
        // SAFETY: NUL-terminated strings in NULL-terminated arrays, all alive across the
        // call. With POSIX_SPAWN_SETEXEC it returns only if it failed.
        failed = unsafe {
            libc::posix_spawn(
                std::ptr::null_mut(),
                program.as_ptr(),
                std::ptr::null(),
                &raw const attributes,
                argv.as_ptr(),
                envp.as_ptr(),
            )
        };
    }
    // SAFETY: destroys what posix_spawnattr_init made.
    unsafe { libc::posix_spawnattr_destroy(&raw mut attributes) };
    io::Error::from_raw_os_error(failed)
}

/// A NULL-terminated array of the strings' pointers, for `posix_spawn`.
fn pointers(strings: &[CString]) -> Vec<*mut libc::c_char> {
    strings
        .iter()
        .map(|string| string.as_ptr().cast_mut())
        .chain(std::iter::once(std::ptr::null_mut()))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_missing_function_is_named_and_rlxd_runs_as_before() {
        for missing in [GET, DISCLAIM] {
            let resolve = |name: &CStr| {
                if name == missing {
                    std::ptr::null_mut()
                } else {
                    dlsym(name)
                }
            };
            let outcome = take_with(&resolve, None);
            assert!(
                matches!(outcome, Outcome::Missing(name) if name == missing),
                "{outcome:?}"
            );
            let (warning, line) = outcome.line();
            assert!(warning);
            assert!(line.contains(missing.to_str().unwrap()), "{line}");
            assert!(line.contains("runs as before"), "{line}");
            assert_eq!(line.lines().count(), 1, "{line}");
        }
    }

    #[test]
    fn this_macos_has_both_functions_and_reads_a_responsible_pid() {
        let functions = Functions::find(dlsym)
            .unwrap_or_else(|missing| panic!("{} is missing", missing.to_string_lossy()));
        let own = std::process::id().cast_signed();
        assert!(functions.responsible_for(own) > 0);
    }

    #[test]
    fn rlxd_starts_itself_again_once_only() {
        assert!(matches!(step(7, 7, None), Step::Done(Outcome::Own)));
        assert!(matches!(step(7, 3, None), Step::Again { was: 3 }));
        // Once started again: done, however it went.
        assert!(matches!(
            step(7, 7, Some(3)),
            Step::Done(Outcome::Disclaimed { was: 3 })
        ));
        assert!(matches!(
            step(7, 3, Some(3)),
            Step::Done(Outcome::Still { was: 3, now: 3 })
        ));
        // Unreadable (-1) is not its own: it starts itself again, once.
        assert!(matches!(step(7, -1, None), Step::Again { was: -1 }));
        assert!(matches!(
            step(7, -1, Some(-1)),
            Step::Done(Outcome::Still { .. })
        ));
    }

    #[test]
    fn each_outcome_is_one_line() {
        let outcomes = [
            Outcome::Own,
            Outcome::Disclaimed { was: 1 },
            Outcome::Missing(DISCLAIM),
            Outcome::Failed {
                was: 1,
                error: io::Error::from_raw_os_error(libc::EPERM),
            },
            Outcome::Still { was: 1, now: 1 },
        ];
        for outcome in outcomes {
            let (_, line) = outcome.line();
            assert_eq!(line.lines().count(), 1, "{line}");
            assert!(line.starts_with("responsibility: "), "{line}");
        }
    }
}
