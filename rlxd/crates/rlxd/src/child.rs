//! A process rlxd starts and keeps, in a tree of its own, and kills with everything it
//! started: the brain (`crate::brain`), the rlx service and its tray (`crate::service`).
//!
//! - **The tree.** On POSIX the child leads a process group of its own, so a stop signals
//!   the group: the child and every process it has not moved out (a detached worker starts
//!   a session of its own, as it does under `rlx hook`, and outlives the hook on purpose).
//!   On Windows a Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` is made first, and
//!   the child is started suspended, put in it, then let run, so nothing it starts escapes
//!   the job unless it asks to: the job allows breakaway (`JOB_OBJECT_LIMIT_BREAKAWAY_OK`),
//!   and the brain asks it (`CREATE_BREAKAWAY_FROM_JOB`) for the workers a hook detaches,
//!   which outlive the hook under `rlx hook` too. The job's end, or rlxd's, ends the rest.
//! - **Its stdin** is a pipe from rlxd: when rlxd stops, or dies, it closes, and each child
//!   rlxd starts ends when its stdin does.
//! - **Its stderr** goes, line by line, cut at 64 KiB and stamped with the time, to a log of
//!   its own in `<home>/rlxd/logs/`.
//! - **Its end.** A thread waits for it. On POSIX it waits without reaping it
//!   (`waitid(WNOWAIT)`), so its pid and its group stay its own while what is left of the
//!   group is killed, then reaps it; nothing signals the group after that, as its id may
//!   be another's by then. [`Exit`] says when it has ended, and how.

use std::io;
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex, PoisonError};

use tokio::io::{AsyncBufReadExt, AsyncRead, AsyncReadExt, BufReader};
use tokio::process::{ChildStdin, ChildStdout};
use tokio::sync::watch;

use crate::clock;
use crate::log::LogFile;

/// The longest stderr line kept in a child's log; the rest of a longer one is dropped,
/// as it is read.
const MAX_LOG_LINE: usize = 64 << 10;

/// A child, just started.
pub struct Spawned {
    /// Its process id.
    pub pid: u32,
    /// Its stdin, where rlxd writes.
    pub stdin: Option<ChildStdin>,
    /// Its stdout, for the caller to read.
    pub stdout: Option<ChildStdout>,
    /// When it has ended, and how.
    pub exit: watch::Receiver<Option<String>>,
    /// Its process group, or its job.
    pub tree: Tree,
}

/// Starts `command` in a tree of its own, its stdin and stdout piped to rlxd and its
/// stderr logged to `log`. The caller sets its program, arguments, directory and
/// environment.
pub fn spawn(command: &mut Command, log: Arc<Mutex<LogFile>>) -> io::Result<Spawned> {
    command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let (mut child, tree) = {
        let _alone = crate::spawn::alone();
        os::spawn(command)?
    };
    let pid = child.id();
    let stdin = child.stdin.take().map(ChildStdin::from_std).transpose()?;
    let stdout = child.stdout.take().map(ChildStdout::from_std).transpose()?;
    let stderr = child
        .stderr
        .take()
        .map(tokio::process::ChildStderr::from_std)
        .transpose()?;
    if let Some(stderr) = stderr {
        tokio::spawn(log_lines(stderr, log));
    }
    let (exited, exit) = watch::channel(None);
    let waiting = tree.clone();
    std::thread::spawn(move || {
        let said = os::wait(child, &waiting);
        exited.send_replace(Some(said));
    });
    Ok(Spawned {
        pid,
        stdin,
        stdout,
        exit,
        tree,
    })
}

/// When a child ends, and how.
pub struct Exit(pub watch::Receiver<Option<String>>);

impl Exit {
    /// Resolves once the child has ended, with how it ended, such as `exit status: 1`.
    pub async fn wait(&mut self) -> String {
        match self.0.wait_for(Option::is_some).await {
            Ok(said) => said.clone().unwrap_or_default(),
            Err(_) => "its end was not seen".to_owned(),
        }
    }
}

/// Writes each line of `stream` to `log`, stamped with the time.
pub async fn log_lines(stream: impl AsyncRead + Unpin, log: Arc<Mutex<LogFile>>) {
    let mut reader = BufReader::new(stream);
    let mut line = Vec::new();
    let mut cut = false;
    loop {
        line.clear();
        match (&mut reader)
            .take(MAX_LOG_LINE as u64)
            .read_until(b'\n', &mut line)
            .await
        {
            Ok(0) | Err(_) => return,
            Ok(_) => {}
        }
        let whole = line.last() == Some(&b'\n');
        // The rest of a line already cut is dropped as it comes.
        if !std::mem::replace(&mut cut, !whole) {
            let text = String::from_utf8_lossy(&line);
            let entry = format!("{} {}\n", clock::now(), text.trim_end());
            log.lock()
                .unwrap_or_else(PoisonError::into_inner)
                .write_line(&entry);
        }
    }
}

#[cfg(unix)]
mod os {
    //! A process group of the child's own.
    #![allow(unsafe_code)]

    use std::io;
    use std::os::unix::process::CommandExt;
    use std::process::{Child, Command};
    use std::sync::{Arc, Mutex, PoisonError};

    /// The child's process group, and whether the child is reaped: once it is, its group
    /// id may be another's, and nothing signals it.
    #[derive(Clone)]
    pub struct Tree {
        group: i32,
        reaped: Arc<Mutex<bool>>,
    }

    pub fn spawn(command: &mut Command) -> io::Result<(Child, Tree)> {
        command.process_group(0);
        let child = command.spawn()?;
        let group = i32::try_from(child.id()).map_err(|e| io::Error::other(e.to_string()))?;
        let reaped = Arc::new(Mutex::new(false));
        Ok((child, Tree { group, reaped }))
    }

    /// Waits for the child's end without reaping it, kills what is left of its group
    /// while the group's id is still its own, then reaps it: how it ended.
    pub fn wait(mut child: Child, tree: &Tree) -> String {
        wait_unreaped(tree.group);
        let mut reaped = tree.reaped.lock().unwrap_or_else(PoisonError::into_inner);
        signal(tree.group, libc::SIGKILL);
        let said = match child.wait() {
            Ok(status) => status.to_string(),
            Err(e) => format!("its end could not be read: {e}"),
        };
        *reaped = true;
        said
    }

    /// Returns once process `pid` has ended, leaving it to be reaped.
    fn wait_unreaped(pid: i32) {
        loop {
            // SAFETY: an all-zero siginfo_t is valid, and `info` outlives the call.
            let mut info: libc::siginfo_t = unsafe { std::mem::zeroed() };
            // SAFETY: `pid` is this process's own child, not yet reaped.
            let waited = unsafe {
                libc::waitid(
                    libc::P_PID,
                    pid as libc::id_t,
                    &mut info,
                    libc::WEXITED | libc::WNOWAIT,
                )
            };
            if waited == 0 || io::Error::last_os_error().kind() != io::ErrorKind::Interrupted {
                return;
            }
        }
    }

    impl Tree {
        pub fn terminate(&self) {
            self.signal_unreaped(libc::SIGTERM);
        }

        pub fn kill(&self) {
            self.signal_unreaped(libc::SIGKILL);
        }

        fn signal_unreaped(&self, signal_number: i32) {
            let reaped = self.reaped.lock().unwrap_or_else(PoisonError::into_inner);
            if !*reaped {
                signal(self.group, signal_number);
            }
        }
    }

    fn signal(group: i32, signal: i32) {
        if group > 1 {
            // SAFETY: a negative pid names a process group: the child's own, whose leader
            // is not reaped yet (the callers hold `reaped`), so the id is still its.
            unsafe { libc::kill(-group, signal) };
        }
    }
}

#[cfg(windows)]
mod os {
    //! A Job Object made before the child runs.
    #![allow(unsafe_code)]

    use std::io;
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
    use std::os::windows::process::{ChildExt, CommandExt};
    use std::process::{Child, Command};
    use std::sync::Arc;

    use windows_sys::Win32::Foundation::HANDLE;
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_BREAKAWAY_OK,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JobObjectExtendedLimitInformation, SetInformationJobObject, TerminateJobObject,
    };
    use windows_sys::Win32::System::Threading::{CREATE_NO_WINDOW, CREATE_SUSPENDED, ResumeThread};

    /// The child's job. Closing its last handle ends every process in it. A job's handle
    /// is rlxd's own, so ending it after the child's end reaches no one else.
    #[derive(Clone)]
    pub struct Tree {
        job: Arc<OwnedHandle>,
    }

    /// Waits for the child's end, then ends what is left in its job: how it ended.
    pub fn wait(mut child: Child, tree: &Tree) -> String {
        let said = match child.wait() {
            Ok(status) => status.to_string(),
            Err(e) => format!("its end could not be read: {e}"),
        };
        tree.kill();
        said
    }

    pub fn spawn(command: &mut Command) -> io::Result<(Child, Tree)> {
        let job = job()?;
        // CREATE_NO_WINDOW: a detached rlxd has no console, and a console program it
        // starts would open a window of its own.
        command.creation_flags(CREATE_SUSPENDED | CREATE_NO_WINDOW);
        let mut child = command.spawn()?;
        let process = child.as_raw_handle() as HANDLE;
        // SAFETY: both handles are open; the job's is ours, the process's is the child's.
        if unsafe { AssignProcessToJobObject(job.as_raw_handle() as HANDLE, process) } == 0 {
            let error = io::Error::last_os_error();
            let _ = child.kill();
            let _ = child.wait();
            return Err(error);
        }
        let thread = child.main_thread_handle().as_raw_handle() as HANDLE;
        // SAFETY: the child's main thread handle, open while `child` is.
        if unsafe { ResumeThread(thread) } == u32::MAX {
            let error = io::Error::last_os_error();
            let _ = child.kill();
            let _ = child.wait();
            return Err(error);
        }
        Ok((child, Tree { job: Arc::new(job) }))
    }

    /// A job that ends its processes when its last handle closes.
    fn job() -> io::Result<OwnedHandle> {
        // SAFETY: no name and no security attributes: an anonymous job of this process's.
        let raw = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
        if raw.is_null() {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: `raw` is a handle this process just opened, and owns from here on.
        let job = unsafe { OwnedHandle::from_raw_handle(raw as _) };
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        // A process started with CREATE_BREAKAWAY_FROM_JOB leaves the job: the brain asks it
        // for the workers a hook detaches, and for nothing else.
        limits.BasicLimitInformation.LimitFlags =
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK;
        // SAFETY: `limits` is the structure the class names, and outlives the call.
        let set = unsafe {
            SetInformationJobObject(
                job.as_raw_handle() as HANDLE,
                JobObjectExtendedLimitInformation,
                (&raw const limits).cast(),
                size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            )
        };
        if set == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(job)
    }

    impl Tree {
        pub fn terminate(&self) {
            self.kill();
        }

        /// Ends every process in the job.
        pub fn kill(&self) {
            // SAFETY: the job's handle is open while `self` holds it.
            unsafe { TerminateJobObject(self.job.as_raw_handle() as HANDLE, 1) };
        }
    }
}

pub use os::Tree;
