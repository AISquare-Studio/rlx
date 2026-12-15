//! One brain process: started in a tree of its own (`crate::child`: a process group on
//! POSIX, a kill-on-close Job Object on Windows), read frame by frame, and killed with
//! everything it started.
//!
//! - **Its output.** Each line on its stdout is a frame ([`BrainOutput`]), read by a task
//!   of its own into a channel, so waiting for one is cancel safe. A line is at most
//!   `rlxd_client::MAX_LINE`, the most a reply to rlxd-hook can carry. Its stderr goes,
//!   line by line, cut at 64 KiB and stamped with the time, to
//!   `<home>/rlxd/logs/brain.log`, which rotates at 1 MiB and keeps one old log.
//! - **Its end** is [`crate::child`]'s: [`Process::exit`] says when it has ended, and how.

use std::ffi::OsString;
use std::fmt;
use std::io;
use std::path::Path;
use std::process::Command;
use std::sync::{Arc, Mutex};

use rlxd_proto::BrainOutput;
use tokio::io::{AsyncBufReadExt, AsyncRead, AsyncReadExt, BufReader};
use tokio::process::ChildStdin;
use tokio::sync::{mpsc, watch};

pub use crate::child::Exit;
use crate::child::Tree;
use crate::log::LogFile;

/// The longest line the brain may write: what one reply to rlxd-hook can carry, base64 and
/// all.
const MAX_LINE: usize = rlxd_client::MAX_LINE;

/// One frame from the brain, or a line that is not one.
pub type Frame = Result<BrainOutput, Unread>;

/// A line from the brain that is not a frame of this protocol.
#[derive(Debug)]
pub struct Unread {
    /// What it was, for the log and `status`.
    pub said: String,
    /// Whether it was JSON at all: a line that is not is no frame of any release.
    pub json: bool,
}

impl fmt::Display for Unread {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.said)
    }
}

/// What a line that is no frame of this protocol was, for the log and `status`, never what
/// it carries once the brain has said hello (`greeted`): from then on any line could be a
/// reply, cut short or not, and a `secret.get` reply carries values (#52), so only its
/// length is said. Before the hello, a line that is not JSON, a stray print as the brain
/// starts, is shown, as no reply is ever one; a JSON line, never.
pub fn unread_of(line: &[u8], greeted: bool) -> Unread {
    let json = serde_json::from_slice::<serde_json::Value>(line).is_ok();
    let said = if json || greeted {
        format!(
            "a {}line of {} bytes, which is not a frame of this protocol",
            if json { "JSON " } else { "" },
            line.len()
        )
    } else {
        let text = String::from_utf8_lossy(line);
        let shown: String = text.trim_end().chars().take(200).collect();
        format!("{shown:?}, which is not a frame of this protocol")
    };
    Unread { said, json }
}

/// A running brain.
pub struct Process {
    /// Its process id.
    pub pid: u32,
    /// Its stdin, where rlxd writes; `None` once closed.
    pub stdin: Option<ChildStdin>,
    /// Its frames, in order; closed at the end of its stdout.
    pub frames: mpsc::Receiver<Frame>,
    exit: watch::Receiver<Option<String>>,
    tree: Tree,
}

impl Process {
    /// Starts `program args…` in `cwd`, with `env` added to the allowlist of rlxd's own
    /// ([`crate::child_env`]), its stderr logged to `log`.
    pub fn spawn(
        program: &Path,
        args: &[&str],
        cwd: &Path,
        env: &[(OsString, OsString)],
        log: Arc<Mutex<LogFile>>,
    ) -> io::Result<Self> {
        let mut command = Command::new(program);
        command
            .args(args)
            .current_dir(cwd)
            // Nothing of rlxd's own but the allowlist (hub #4436).
            .env_clear()
            .envs(crate::child_env::vars(env.iter().cloned(), &[]));
        let spawned = crate::child::spawn(&mut command, log)?;
        let (frames_in, frames) = mpsc::channel(16);
        if let Some(stdout) = spawned.stdout {
            tokio::spawn(read_frames(stdout, frames_in));
        }
        let (pid, stdin, exit, tree) = (spawned.pid, spawned.stdin, spawned.exit, spawned.tree);
        Ok(Self {
            pid,
            stdin,
            frames,
            exit,
            tree,
        })
    }

    /// What says when it has ended, apart from the process, so a wait for its end and a
    /// read of its frames can go on together.
    pub fn exit_watch(&self) -> Exit {
        Exit(self.exit.clone())
    }

    /// Resolves once it has ended, with how it ended, such as `exit status: 1`.
    pub async fn exit(&self) -> String {
        self.exit_watch().wait().await
    }

    /// Asks the tree to end: SIGTERM to its group on POSIX. Windows has no such ask, and
    /// ends it as [`Process::kill`] does. Nothing once the brain is reaped.
    pub fn terminate(&self) {
        self.tree.terminate();
    }

    /// Kills the tree: SIGKILL to its group on POSIX, the job ended on Windows. Nothing
    /// once the brain is reaped: its end killed the rest of its group already.
    pub fn kill(&self) {
        self.tree.kill();
    }
}

/// Reads `stdout` line by line into `frames`, until its end.
async fn read_frames(stdout: impl AsyncRead + Unpin, frames: mpsc::Sender<Frame>) {
    let mut reader = BufReader::new(stdout);
    let mut line = Vec::new();
    // Once the brain has said hello, any line could be a reply, cut short or not.
    let mut greeted = false;
    loop {
        line.clear();
        match (&mut reader)
            .take(MAX_LINE as u64 + 1)
            .read_until(b'\n', &mut line)
            .await
        {
            Ok(0) | Err(_) => return,
            Ok(_) => {}
        }
        let frame = if line.len() > MAX_LINE {
            Err(Unread {
                said: format!("a line longer than {MAX_LINE} bytes"),
                json: true,
            })
        } else {
            serde_json::from_slice::<BrainOutput>(&line).map_err(|_| unread_of(&line, greeted))
        };
        if matches!(frame, Ok(BrainOutput::Hello { .. })) {
            greeted = true;
        }
        let too_long = line.len() > MAX_LINE;
        if frames.send(frame).await.is_err() || too_long {
            return;
        }
    }
}
