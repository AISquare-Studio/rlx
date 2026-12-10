//! Linux: the peer's uid from `SO_PEERCRED`, the process pinned with `SO_PEERPIDFD`
//! (Linux 6.5 and later) or `pidfd_open` at accept (5.3 to 6.4, a weaker pin), and its
//! binary from `/proc/<pid>/exe`: where rlx's app is installed from a package, that file,
//! root's from it up to `/` (#57).
//!
//! **Below 5.3** there is no pidfd at all. Local pairing, and an app's `hello`, are refused
//! there, saying why ([`OLD_KERNEL`], the hub's ruling 1). Nothing else needs the pin: the
//! uid comes from `SO_PEERCRED`, the command line and the TUI never ask for the gate, and a
//! device paired over SSH would be checked by its credential. A run's hook connection is
//! still bound to its run ([`Peer::while_pinned`]), by its pid and the start time the
//! kernel gives in `/proc/<pid>/stat`, which must not be later than the accept: a weaker
//! pin, as macOS's, logged once at start.
#![allow(unsafe_code)]

use std::ffi::CString;
use std::fmt;
use std::fs;
use std::io;
use std::mem;
use std::os::fd::{AsRawFd, BorrowedFd, FromRawFd, OwnedFd, RawFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;
use std::path::Path;

use super::{CodeHash, Expected, OLD_KERNEL, Trust, Verified, walk};
use crate::log::warning;

/// `SO_PEERPIDFD`, Linux 6.5 and later: a pidfd for the process that connected.
const SO_PEERPIDFD: libc::c_int = 77;

/// How the process is pinned.
enum Pin {
    /// `SO_PEERPIDFD`: the kernel's own handle on the process that connected.
    PeerPidfd(OwnedFd),
    /// `pidfd_open` on `SO_PEERCRED`'s pid at accept, on a kernel without `SO_PEERPIDFD`:
    /// weaker, as the pid could have been reused before the accept.
    PidfdOpen(OwnedFd),
    /// Below Linux 5.3, which has no pidfd: `SO_PEERCRED`'s pid and its start time, in
    /// clock ticks since boot, no later than the accept. Only a run's hook binding uses
    /// it ([`Peer::while_pinned`]); the identity check refuses it ([`OLD_KERNEL`]).
    PidStart {
        /// The pid.
        pid: libc::pid_t,
        /// Its start time.
        start: u64,
    },
    /// None could be had.
    None(String),
}

/// What a test build's `RLXD_TEST_FORCE_PIN` makes `of_socket` do, as an older kernel
/// would: `old-kernel`, no `SO_PEERPIDFD` and no `pidfd_open`; `pidfd-open`, no
/// `SO_PEERPIDFD`. Always nothing in a build without the test feature.
#[derive(Clone, Copy, PartialEq, Eq)]
#[cfg_attr(not(feature = "gate-test-requirement"), allow(dead_code))]
enum Forced {
    Nothing,
    PidfdOpen,
    OldKernel,
}

fn forced() -> Forced {
    #[cfg(feature = "gate-test-requirement")]
    match super::test_override(super::TEST_FORCE_PIN).as_deref() {
        Some("old-kernel") => return Forced::OldKernel,
        Some("pidfd-open") => return Forced::PidfdOpen,
        _ => {}
    }
    Forced::Nothing
}

/// `SO_PEERPIDFD` on `fd`, unless a test build forces an older kernel.
fn pinned_pidfd(fd: RawFd, forced: Forced) -> io::Result<OwnedFd> {
    if forced == Forced::Nothing {
        peer_pidfd(fd)
    } else {
        Err(io::Error::from_raw_os_error(libc::ENOPROTOOPT))
    }
}

/// `pidfd_open` of `pid`, unless a test build forces a kernel without it.
fn opened_pidfd(pid: libc::pid_t, forced: Forced) -> io::Result<OwnedFd> {
    if forced == Forced::OldKernel {
        Err(io::Error::from_raw_os_error(libc::ENOSYS))
    } else {
        pidfd_open(pid)
    }
}

/// Logs, at start, what this kernel can pin an app's process with: nothing on Linux 6.5 and
/// later, which has `SO_PEERPIDFD`.
pub(super) fn log_kernel() {
    let forced = forced();
    let Ok((one, _other)) = std::os::unix::net::UnixStream::pair() else {
        return;
    };
    if pinned_pidfd(one.as_raw_fd(), forced).is_ok() {
        return;
    }
    // SAFETY: getpid cannot fail.
    let me = unsafe { libc::getpid() };
    match opened_pidfd(me, forced) {
        Ok(_) => warning!(
            "no SO_PEERPIDFD (Linux below 6.5): an app's process is pinned with pidfd_open \
             at accept, a weaker pin"
        ),
        Err(error) if error.raw_os_error() == Some(libc::ENOSYS) => warning!(
            "Linux below 5.3, which has no pidfd_open: {OLD_KERNEL}. The command line, the \
             TUI and SSH work; a run's hooks are bound by their pid and its start time, a \
             weaker pin"
        ),
        Err(error) => warning!(
            "pidfd_open fails ({error}): an app's process can't be pinned, so local pairing \
             is refused"
        ),
    }
}

/// The start time of `pid`, in clock ticks since boot: `/proc/<pid>/stat`'s 22nd field.
fn start_of(pid: libc::pid_t) -> Option<u64> {
    let stat = fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
    // The command name, field 2, is in parentheses and may hold spaces or parentheses:
    // the fields after its last `)` start at field 3.
    let after = &stat[stat.rfind(')')? + 1..];
    after.split_whitespace().nth(22 - 3)?.parse().ok()
}

/// Now, in clock ticks since boot, as `/proc/<pid>/stat` counts a start time.
fn boot_ticks() -> Option<u64> {
    let mut now = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    // SAFETY: `now` is a live timespec to write.
    if unsafe { libc::clock_gettime(libc::CLOCK_BOOTTIME, &mut now) } != 0 {
        return None;
    }
    // SAFETY: sysconf takes any name.
    let hz = u64::try_from(unsafe { libc::sysconf(libc::_SC_CLK_TCK) }).ok()?;
    let seconds = u64::try_from(now.tv_sec).ok()?;
    let nanos = u64::try_from(now.tv_nsec).ok()?;
    Some(seconds * hz + nanos * hz / 1_000_000_000)
}

/// The pin below Linux 5.3: `pid`, if it started no later than now (the accept).
fn pid_start(pid: libc::pid_t) -> Pin {
    match (start_of(pid), boot_ticks()) {
        (Some(start), Some(now)) if start <= now => Pin::PidStart { pid, start },
        (Some(_), Some(_)) => Pin::None(format!(
            "{OLD_KERNEL} (and pid {pid} started after the connection: the pid was reused)"
        )),
        _ => Pin::None(format!(
            "{OLD_KERNEL} (and pid {pid}'s start time is unreadable)"
        )),
    }
}

/// The peer of one Unix socket connection.
pub struct Peer {
    credentials: Result<libc::ucred, String>,
    pin: Pin,
}

impl Peer {
    pub fn of_socket(fd: BorrowedFd<'_>) -> Self {
        let fd = fd.as_raw_fd();
        let credentials = peer_credentials(fd).map_err(|e| format!("SO_PEERCRED: {e}"));
        let forced = forced();
        let pin = match pinned_pidfd(fd, forced) {
            Ok(pidfd) => Pin::PeerPidfd(pidfd),
            Err(error) => match &credentials {
                Ok(credentials) => match opened_pidfd(credentials.pid, forced) {
                    Ok(pidfd) => Pin::PidfdOpen(pidfd),
                    Err(open) if open.raw_os_error() == Some(libc::ENOSYS) => {
                        pid_start(credentials.pid)
                    }
                    Err(open) => Pin::None(format!(
                        "no SO_PEERPIDFD ({error}), and pidfd_open failed ({open})"
                    )),
                },
                Err(_) => Pin::None(format!("no SO_PEERPIDFD ({error}) and no SO_PEERCRED")),
            },
        };
        Self { credentials, pin }
    }

    pub fn pid(&self) -> Option<u32> {
        let pid = match &self.pin {
            Pin::PeerPidfd(pidfd) | Pin::PidfdOpen(pidfd) => pid_of(pidfd.as_raw_fd()),
            Pin::PidStart { pid, .. } => Some(*pid),
            Pin::None(_) => None,
        };
        pid.or_else(|| self.credentials.as_ref().ok().map(|c| c.pid))
            .and_then(|pid| u32::try_from(pid).ok())
    }

    /// [`super::Peer::while_pinned`]: through the pidfd, never a bare pid; below Linux
    /// 5.3, the pid whose start time is still the one read at accept, before `check` and
    /// after it, a weaker pin.
    pub fn while_pinned(&self, check: impl FnOnce(u32) -> bool) -> bool {
        let pidfd = match &self.pin {
            Pin::PeerPidfd(pidfd) | Pin::PidfdOpen(pidfd) => pidfd.as_raw_fd(),
            Pin::PidStart { pid, start } => {
                let Ok(id) = u32::try_from(*pid) else {
                    return false;
                };
                let the_peer = || start_of(*pid) == Some(*start);
                return the_peer() && check(id) && the_peer();
            }
            Pin::None(_) => return false,
        };
        let Some(pid) = pid_of(pidfd).and_then(|pid| u32::try_from(pid).ok()) else {
            return false;
        };
        alive(pidfd).is_ok() && check(pid) && alive(pidfd).is_ok()
    }

    pub fn image(&self) -> Option<String> {
        let exe = fs::read_link(format!("/proc/{}/exe", self.pid()?)).ok()?;
        Some(exe.display().to_string())
    }

    pub fn same_user(&self) -> Result<(), String> {
        let credentials = self.credentials.as_ref().map_err(Clone::clone)?;
        // SAFETY: geteuid cannot fail.
        let mine = unsafe { libc::geteuid() };
        if credentials.uid == mine {
            Ok(())
        } else {
            Err(format!(
                "SO_PEERCRED: the peer runs as uid {}, not rlxd's {mine}",
                credentials.uid
            ))
        }
    }

    pub fn verify_identity(&self, expected: &Expected) -> Result<Verified, String> {
        self.same_user()?;
        let (pidfd, how) = match &self.pin {
            Pin::PeerPidfd(pidfd) => (pidfd, "SO_PEERPIDFD"),
            Pin::PidfdOpen(pidfd) => (
                pidfd,
                "pidfd_open at accept (no SO_PEERPIDFD: a weaker pin)",
            ),
            Pin::PidStart { .. } => return Err(OLD_KERNEL.to_owned()),
            Pin::None(why) => return Err(why.clone()),
        };
        let pid = pid_of(pidfd.as_raw_fd()).ok_or_else(|| format!("{how}: the peer has exited"))?;
        let proc_exe = format!("/proc/{pid}/exe");
        let exe = fs::read_link(&proc_exe)
            .map_err(|e| format!("{how}: pid {pid}'s binary is unreadable: {e}"))?;
        // The file it runs, even if renamed or deleted since.
        let running = fs::metadata(&proc_exe)
            .map(|m| (m.dev(), m.ino()))
            .map_err(|e| format!("{how}: pid {pid}'s binary is unreadable: {e}"))?;
        // Both were read through the pid; the pidfd says that pid is still the process
        // that connected.
        alive(pidfd.as_raw_fd())
            .map_err(|e| format!("{how}: pid {pid} is no longer the peer that connected: {e}"))?;
        // An unsigned_user pairing pins the code the peer runs (#57 part 3): the SHA-256 of
        // /proc/<pid>/exe, opened while the pidfd says pid is the peer, its file the one it
        // runs, and read through that open file.
        let pinned_code = || -> Result<CodeHash, String> {
            let file = fs::File::open(&proc_exe)
                .map_err(|e| format!("{how}: pid {pid}'s binary can't be opened to hash: {e}"))?;
            let opened = file
                .metadata()
                .map(|m| (m.dev(), m.ino()))
                .map_err(|e| format!("{how}: pid {pid}'s binary can't be read: {e}"))?;
            alive(pidfd.as_raw_fd()).map_err(|e| {
                format!("{how}: pid {pid} is no longer the peer that connected: {e}")
            })?;
            if opened != running {
                return Err(format!(
                    "{how}: pid {pid}'s binary changed while rlxd read it"
                ));
            }
            CodeHash::sha256_of(&file)
                .map_err(|e| format!("{how}: pid {pid}'s binary can't be read to hash: {e}"))
        };
        // Which packaged installs are there. Only ENOENT means one isn't: any other answer
        // (EACCES, ENOTDIR, an I/O error) about a protected install refuses, rather than
        // let the AppImage's name-only check stand in for a package it can't see.
        let mut installed = Vec::new();
        for install in &expected.installs {
            let path = install
                .exe
                .as_ref()
                .map_err(|why| format!("{how}: {why}"))?;
            match fs::symlink_metadata(path) {
                Ok(_) => installed.push((install, path)),
                Err(e) if e.raw_os_error() == Some(libc::ENOENT) => {}
                Err(e) => {
                    return Err(format!(
                        "{how}: whether rlx's app is installed at {} can't be told: {e}",
                        path.display()
                    ));
                }
            }
        }
        if installed.is_empty() {
            // No package: an AppImage, which has no fixed path.
            if exe
                .file_name()
                .is_some_and(|name| name == expected.exe_name)
            {
                return Ok(Verified {
                    trust: Trust::UnsignedUser,
                    code: Some(pinned_code()?),
                    how: format!(
                        "{how}: pid {pid} runs {}; no packaged rlx app on this host, so only \
                         its uid and its binary's name are checked (an AppImage, Linux's \
                         weaker guarantee)",
                        exe.display()
                    ),
                });
            }
            return Err(format!(
                "{how}: pid {pid} runs {}, which is not rlx's app",
                exe.display()
            ));
        }
        for (install, path) in &installed {
            let Ok(file) = fs::metadata(path) else {
                continue;
            };
            if (file.dev(), file.ino()) != running {
                continue;
            }
            let walk_from = install.walk_from.as_ref().map_err(Clone::clone)?;
            walk::walk(path, walk_from, install.class)
                .map_err(|e| format!("{how}: pid {pid} runs {}: {e}", path.display()))?;
            let trust = install.class.trust();
            let code = if trust == Trust::UnsignedUser {
                Some(pinned_code()?)
            } else {
                None
            };
            return Ok(Verified {
                trust,
                code,
                how: format!(
                    "{how}: pid {pid} runs {}, rlx's app, unsigned ({})",
                    path.display(),
                    trust.name()
                ),
            });
        }
        Err(format!(
            "{how}: pid {pid} runs {}, which is not rlx's app: it is installed at {}",
            exe.display(),
            expected.install_names()
        ))
    }
}

/// Whether a named user's or group's POSIX ACL entry on `path` (not following a link)
/// grants write: an install's walk refuses it.
pub(super) fn acl_allows(path: &Path) -> Result<bool, String> {
    /// `ACL_USER`, `ACL_GROUP` and the write permission, as the xattr's entries hold them.
    const ACL_USER: u16 = 0x02;
    const ACL_GROUP: u16 = 0x08;
    const WRITE: u16 = 0x02;
    let name = CString::new(path.as_os_str().as_bytes())
        .map_err(|_| format!("{} holds a NUL", path.display()))?;
    let mut value = vec![0u8; 4096];
    // SAFETY: both names are NUL-terminated; `value` holds as many bytes as told.
    let length = unsafe {
        libc::lgetxattr(
            name.as_ptr(),
            c"system.posix_acl_access".as_ptr(),
            value.as_mut_ptr().cast(),
            value.len(),
        )
    };
    let Ok(length) = usize::try_from(length) else {
        let error = io::Error::last_os_error();
        return match error.raw_os_error() {
            Some(libc::ENODATA | libc::EOPNOTSUPP) => Ok(false),
            _ => Err(format!("{}'s ACL can't be read: {error}", path.display())),
        };
    };
    // A 4-byte version, then 8-byte entries: the tag, the permissions, the id.
    let entries = value.get(4..length).unwrap_or_default();
    Ok(entries.as_chunks::<8>().0.iter().any(|entry| {
        let tag = u16::from_le_bytes([entry[0], entry[1]]);
        let permissions = u16::from_le_bytes([entry[2], entry[3]]);
        (tag == ACL_USER || tag == ACL_GROUP) && permissions & WRITE != 0
    }))
}

impl fmt::Display for Peer {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match &self.credentials {
            Ok(credentials) => write!(f, "pid {}", credentials.pid),
            Err(_) => f.write_str("an unknown pid"),
        }
    }
}

fn peer_credentials(fd: RawFd) -> io::Result<libc::ucred> {
    let mut credentials = libc::ucred {
        pid: 0,
        uid: 0,
        gid: 0,
    };
    let mut length = mem::size_of::<libc::ucred>() as libc::socklen_t;
    // SAFETY: `fd` is an open socket, and `credentials` is as large as `length` says.
    let read = unsafe {
        libc::getsockopt(
            fd,
            libc::SOL_SOCKET,
            libc::SO_PEERCRED,
            (&mut credentials as *mut libc::ucred).cast(),
            &mut length,
        )
    };
    if read == 0 {
        Ok(credentials)
    } else {
        Err(io::Error::last_os_error())
    }
}

fn peer_pidfd(fd: RawFd) -> io::Result<OwnedFd> {
    let mut pidfd: libc::c_int = -1;
    let mut length = mem::size_of::<libc::c_int>() as libc::socklen_t;
    // SAFETY: `fd` is an open socket, and `pidfd` is as large as `length` says.
    let read = unsafe {
        libc::getsockopt(
            fd,
            libc::SOL_SOCKET,
            SO_PEERPIDFD,
            (&mut pidfd as *mut libc::c_int).cast(),
            &mut length,
        )
    };
    if read != 0 {
        return Err(io::Error::last_os_error());
    }
    if pidfd < 0 {
        return Err(io::Error::other("the kernel gave no pidfd"));
    }
    // SAFETY: the kernel just made this descriptor for us; nothing else owns it.
    Ok(unsafe { OwnedFd::from_raw_fd(pidfd) })
}

fn pidfd_open(pid: libc::pid_t) -> io::Result<OwnedFd> {
    // SAFETY: the syscall takes a pid and flags, and returns a new descriptor or -1.
    let fd = unsafe { libc::syscall(libc::SYS_pidfd_open, pid, 0) };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: the kernel just made this descriptor for us; nothing else owns it.
    Ok(unsafe { OwnedFd::from_raw_fd(fd as RawFd) })
}

/// Signal 0 through the pidfd: succeeds only while that very process lives.
fn alive(pidfd: RawFd) -> io::Result<()> {
    // SAFETY: signal 0 to a pidfd we own, with no siginfo and no flags.
    let sent = unsafe {
        libc::syscall(
            libc::SYS_pidfd_send_signal,
            pidfd,
            0,
            std::ptr::null::<libc::siginfo_t>(),
            0,
        )
    };
    if sent == 0 {
        Ok(())
    } else {
        Err(io::Error::last_os_error())
    }
}

/// The pid a pidfd refers to, from `/proc/self/fdinfo`, or `None` once it has exited and
/// been reaped (the kernel then says `-1`).
fn pid_of(pidfd: RawFd) -> Option<libc::pid_t> {
    let info = fs::read_to_string(format!("/proc/self/fdinfo/{pidfd}")).ok()?;
    let pid = info
        .lines()
        .find_map(|line| line.strip_prefix("Pid:"))?
        .trim()
        .parse::<libc::pid_t>()
        .ok()?;
    (pid > 0).then_some(pid)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn this_process_started_before_now_and_is_pinned_by_its_start_below_5_3() {
        // SAFETY: getpid cannot fail.
        let me = unsafe { libc::getpid() };
        let start = start_of(me).expect("this process's start time");
        assert!(start <= boot_ticks().unwrap());
        match pid_start(me) {
            Pin::PidStart { pid, start: pinned } => assert_eq!((pid, pinned), (me, start)),
            _ => panic!("this process started before now"),
        }
        assert_eq!(start_of(i32::MAX), None, "no such process");
    }

    #[test]
    fn below_5_3_a_runs_hook_is_bound_by_its_pid_and_start_time_while_it_lives() {
        // SAFETY: getpid cannot fail.
        let me = unsafe { libc::getpid() };
        let credentials = Ok(libc::ucred {
            pid: me,
            // SAFETY: geteuid and getegid cannot fail.
            uid: unsafe { libc::geteuid() },
            // SAFETY: as above.
            gid: unsafe { libc::getegid() },
        });
        let peer = Peer {
            credentials,
            pin: pid_start(me),
        };
        let mut seen = None;
        assert!(peer.while_pinned(|pid| {
            seen = Some(pid);
            true
        }));
        assert_eq!(seen, u32::try_from(me).ok());
        assert_eq!(
            peer.verify_identity(&super::super::expected()),
            Err(OLD_KERNEL.to_owned())
        );
        // A child that has exited and been reaped is no longer the pinned process.
        let mut child = std::process::Command::new("true").spawn().unwrap();
        let pid = libc::pid_t::try_from(child.id()).unwrap();
        let gone = Peer {
            credentials: Err("none".to_owned()),
            pin: pid_start(pid),
        };
        child.wait().unwrap();
        assert!(
            !gone.while_pinned(|_| true),
            "its start time can't be read again"
        );
    }

    #[test]
    fn a_file_without_an_acl_grants_nothing_past_its_mode() {
        let me = std::env::current_exe().unwrap();
        assert_eq!(acl_allows(&me), Ok(false));
    }
}
