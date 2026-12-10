//! The home, and every path rlxd and its clients derive from it. This module is the one
//! place those paths are made, so a change to the home's layout is a change here.
//!
//! ```text
//! <home>/
//!   run/rlxd.sock     the socket clients connect to (macOS, Linux); 0700 dir, 0600 socket
//!   run/rlxd.lock     held while rlxd runs: one rlxd per home
//!   rlxd/token        the shared client token (0600)
//!   rlxd/gate.json    the paired gate devices, each credential's SHA-256 only (0600)
//!   rlxd/config.toml  rlxd's config, such as `gate.dev_mode` (optional)
//!   rlxd/logs/        rlxd's logs, rotated
//!   daemons/          the registry of non-UI rlx processes (4.1)
//! ```
//!
//! On Windows, clients connect to the named pipe `\\.\pipe\rlxd-<hash of home>` instead
//! ([`Home::pipe_name`]). The socket and the lock sit under `run/`, where rlx 0.10.2's
//! layout keeps sockets and locks. The rest of rlxd's state stays under `rlxd/`.
//!
//! A socket's path must fit the OS's `sockaddr_un` ([`SOCKET_PATH_MAX`]). When a home is
//! nested too deep for `run/rlxd.sock` to fit, the socket is
//! `/tmp/rlxd-<uid>/<hash of home>.sock` instead ([`Home::short_socket`]), in a folder
//! only its user may enter. [`Home::socket`] says which one a home uses, so rlxd and every
//! client agree, and `status` and `rlxd here` report it.
//!
//! Where the home is follows rlx's own rule, `aisquare.core.paths.home_of` since 0.10.2,
//! step for step ([`Home::from_env`]), so rlx, rlxd and the app name one home, and on
//! Windows one pipe. `rlxd/tests/fixtures/home-rule.json` is the cases both are held to:
//! `tests/test_home_rule.py` runs it on Python's rule, and `crates/rlxd/tests/home_rule.rs`
//! on this one and on the real `rlxd here`.

use std::env;
use std::ffi::{OsStr, OsString};
use std::fmt;
use std::path::{Component, Path, PathBuf};

use sha2::{Digest, Sha256};

/// The variable that names the home. It wins over [`LEGACY_HOME_ENV`].
pub const HOME_ENV: &str = "RLX_HOME";

/// The variable that named the home before rlx 0.10.2, still honoured. Tests and the
/// 0.11.0 sandbox set it.
pub const LEGACY_HOME_ENV: &str = "AISQUARE_HOME";

/// The home's folder under the user's home directory since rlx 0.10.2: the default home
/// when it exists, or when [`OLD_HOME_DIR`] doesn't ([`Home::from_env`]), as
/// `aisquare.core.paths.HOME_NAME` names it.
pub const DEFAULT_HOME_DIR: &str = ".rlx";

/// The home's folder before rlx 0.10.2: the default home while it exists and
/// [`DEFAULT_HOME_DIR`] doesn't, until rlx moves it (`aisquare.core.paths.OLD_HOME_NAME`).
pub const OLD_HOME_DIR: &str = ".aisquare";

/// The longest socket path the OS takes, in bytes: `sockaddr_un`'s `sun_path` holds 108
/// on Linux and 104 on macOS and the BSDs, its terminating NUL included.
pub const SOCKET_PATH_MAX: usize = if cfg!(any(target_os = "linux", target_os = "android")) {
    107
} else {
    103
};

/// An rlx home: the folder holding a user's rlx config and state, and one rlxd's files.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Home {
    root: PathBuf,
}

/// No home could be named: neither variable is set, and the OS names no home directory
/// for the user.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct NoHome;

impl fmt::Display for NoHome {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "no rlx home: set {HOME_ENV}, or give the user a home directory"
        )
    }
}

impl std::error::Error for NoHome {}

impl Home {
    /// The home this process's environment names, resolved as rlx 0.10.2's
    /// `aisquare.core.paths.home_of` resolves it:
    ///
    /// - `RLX_HOME`, when it is set and not empty;
    /// - else `AISQUARE_HOME`, likewise;
    /// - but a variable naming `~/.aisquare` itself, by any spelling, is read as no
    ///   variable: the same folder when both are there (a link to it, a trailing slash,
    ///   `..`), else the same path once each link that is there is followed;
    /// - with no variable, `~/.rlx` if it exists, else `~/.aisquare` if it exists, else
    ///   `~/.rlx` (a new user), in the user's home directory (`$HOME`, or `%USERPROFILE%`
    ///   on Windows).
    ///
    /// A variable's value is read as `pathlib.Path` reads it (`.` parts and a trailing
    /// separator dropped), and a leading `~` or `~name` is expanded as `Path.expanduser`
    /// expands it: `~` is the user's home directory, and `~name` the home of the user
    /// `name` (the password database's on macOS and Linux; on Windows, the folder beside
    /// the user's own profile). A `~name` of no such user is left as written. A relative
    /// home is read from this process's working directory. Nothing is created.
    pub fn from_env() -> Result<Self, NoHome> {
        Self::from_vars(
            env::var_os(HOME_ENV),
            env::var_os(LEGACY_HOME_ENV),
            env::home_dir(),
            None,
        )
    }

    /// The home another process's environment names, by [`Home::from_env`]'s rules:
    /// `rlx_home` and `legacy_home` are its `RLX_HOME` and `AISQUARE_HOME`, `user_home` its
    /// user's home directory, and `cwd` its working directory, which a relative home is
    /// read from, as that process reads it (`None`: this process's). rlxd checks a hook's
    /// with it (1.5), from the hook's own folder: whether a relative home names
    /// `~/.aisquare` depends on where it is read from.
    pub fn from_values(
        rlx_home: Option<OsString>,
        legacy_home: Option<OsString>,
        user_home: Option<PathBuf>,
        cwd: Option<&Path>,
    ) -> Result<Self, NoHome> {
        Self::from_vars(rlx_home, legacy_home, user_home, cwd)
    }

    /// The home a variable's `value` names, read as [`Home::from_env`] reads it (rlx's
    /// `Path(value).expanduser()`): `.` parts and a trailing separator dropped, a leading
    /// `~` or `~name` expanded, `~` being `user_home`. Relative when `value` is and its `~`,
    /// if any, names no user: then it must be read from a folder.
    pub fn named_path(value: &OsStr, user_home: Option<&Path>) -> Result<PathBuf, NoHome> {
        expand_user(as_pathlib_reads(Path::new(value)), user_home)
    }

    /// [`Home::from_env`], given what the environment holds.
    fn from_vars(
        rlx_home: Option<OsString>,
        legacy_home: Option<OsString>,
        user_home: Option<PathBuf>,
        cwd: Option<&Path>,
    ) -> Result<Self, NoHome> {
        let user_home = user_home.filter(|dir| !dir.as_os_str().is_empty());
        let named = [rlx_home, legacy_home]
            .into_iter()
            .flatten()
            .find(|value| !value.is_empty());
        if let Some(value) = named {
            let mut named = Self::named_path(&value, user_home.as_deref())?;
            if let Some(cwd) = cwd.filter(|_| named.is_relative()) {
                named = cwd.join(named);
            }
            // With no user's home there is no ~/.aisquare for it to name.
            let default = user_home
                .as_deref()
                .filter(|base| names_the_old_default(&named, base));
            if default.is_none() {
                return Ok(Self { root: named });
            }
        }
        let base = user_home.ok_or(NoHome)?;
        let new = base.join(DEFAULT_HOME_DIR);
        if new.exists() {
            return Ok(Self { root: new });
        }
        let old = base.join(OLD_HOME_DIR);
        let root = if old.exists() { old } else { new };
        Ok(Self { root })
    }

    /// The home at `root`.
    pub fn at(root: impl Into<PathBuf>) -> Self {
        Self { root: root.into() }
    }

    /// The home's folder.
    pub fn root(&self) -> &Path {
        &self.root
    }

    /// `<home>/run/`: sockets and locks (0700).
    pub fn run_dir(&self) -> PathBuf {
        self.root.join("run")
    }

    /// `<home>/rlxd/`: rlxd's own state (0700).
    pub fn rlxd_dir(&self) -> PathBuf {
        self.root.join("rlxd")
    }

    /// Where clients connect on macOS and Linux: [`Home::socket_in_home`] when its path
    /// fits the OS's limit, else [`Home::short_socket`] ([`Home::uses_short_socket`]).
    pub fn socket(&self) -> PathBuf {
        #[cfg(unix)]
        if self.uses_short_socket() {
            return self.short_socket();
        }
        self.socket_in_home()
    }

    /// `<home>/run/rlxd.sock`: the socket's place in the home, which [`Home::socket`] is
    /// unless its path is too long.
    ///
    /// On macOS and Linux it is spelled as every spelling of the home resolves it, so
    /// rlxd binds and every client connects to one path, and they measure the same length:
    /// under the canonical path of `run/` (links, `.` and `..` resolved), else of the home
    /// while `run/` isn't there, else the path made absolute while neither is. On Windows,
    /// as written.
    pub fn socket_in_home(&self) -> PathBuf {
        let run = self.run_dir();
        if cfg!(windows) {
            return run.join("rlxd.sock");
        }
        let dir = std::fs::canonicalize(&run)
            .or_else(|_| std::fs::canonicalize(&self.root).map(|root| root.join("run")))
            .unwrap_or_else(|_| std::path::absolute(&run).unwrap_or(run));
        dir.join("rlxd.sock")
    }

    /// Whether the socket in the home is too long for the OS, so clients connect to
    /// [`Home::short_socket`]: [`Home::socket_in_home`] is longer than
    /// [`SOCKET_PATH_MAX`] bytes. It is resolved first, so every spelling of a home
    /// decides alike. Never on Windows, where clients connect to a named pipe.
    pub fn uses_short_socket(&self) -> bool {
        !cfg!(windows) && self.socket_in_home().as_os_str().len() > SOCKET_PATH_MAX
    }

    /// `/tmp/rlxd-<uid>/<hash>.sock`: where clients connect when the home's own socket
    /// path is too long ([`Home::uses_short_socket`]). The hash is the first 16 hex digits
    /// of the SHA-256 of the home's canonical path, its bytes as they are, so two
    /// spellings of one home share it and two homes never do, UTF-8 or not. About 40
    /// bytes, well inside every OS's limit.
    #[cfg(unix)]
    pub fn short_socket(&self) -> PathBuf {
        use std::os::unix::ffi::OsStrExt;
        let path = canonical(&self.root);
        let name = hex16(&Sha256::digest(path.as_os_str().as_bytes()));
        Self::short_socket_dir().join(format!("{name}.sock"))
    }

    /// `/tmp/rlxd-<uid>/`: the short sockets' folder, one per user, 0700. It is `/tmp`
    /// and not `$TMPDIR` or `$XDG_RUNTIME_DIR` because every process of the user must
    /// name the same folder, whatever its environment holds: a desktop session, a
    /// non-login SSH session and `env -i` alike. And logind removes
    /// `$XDG_RUNTIME_DIR` at the user's last logout, which an rlxd started over SSH
    /// outlives.
    #[cfg(unix)]
    pub fn short_socket_dir() -> PathBuf {
        PathBuf::from(format!("/tmp/rlxd-{}", crate::unix::uid()))
    }

    /// `\\.\pipe\rlxd-<hash>`: where clients connect on Windows.
    ///
    /// The hash is the first 16 hex digits of the SHA-256 of the home's path, as UTF-8.
    /// The path is the home's as Python's `str(Path(home).resolve())` spells it
    /// (`real_path`): its final path, without Windows' `\\?\` prefix, or, while it is
    /// not there, its longest part that is there resolved and the rest normalized. So
    /// every spelling of one home names one pipe, there or not (`C:\h/x` and `C:\h\x`
    /// alike). rlxd makes its home before it names its pipe, so the pipe it serves is the
    /// one its final path names.
    pub fn pipe_name(&self) -> String {
        format!(r"\\.\pipe\rlxd-{}", self.hash())
    }

    /// The first 16 hex digits of the SHA-256 of the home's resolved path, as UTF-8, as
    /// Python hashes it: the pipe's name carries it.
    fn hash(&self) -> String {
        let path = real_path(&self.root);
        hex16(&Sha256::digest(path.to_string_lossy().as_bytes()))
    }

    /// Where clients connect on this OS, as `status` reports it: the socket's path, or
    /// the pipe's name on Windows.
    pub fn endpoint(&self) -> String {
        if cfg!(windows) {
            self.pipe_name()
        } else {
            self.socket().display().to_string()
        }
    }

    /// `<home>/run/rlxd.lock`: held while rlxd runs.
    pub fn lock(&self) -> PathBuf {
        self.run_dir().join("rlxd.lock")
    }

    /// `<home>/rlxd/token`: the shared client token (0600).
    pub fn token(&self) -> PathBuf {
        self.rlxd_dir().join("token")
    }

    /// `<home>/rlxd/gate.json`: the devices paired as the app gate, with the SHA-256 of
    /// each one's gate credential, never the credential itself (0600, handoff 0.11.0, 1.3
    /// and 5.1).
    pub fn gate(&self) -> PathBuf {
        self.rlxd_dir().join("gate.json")
    }

    /// `<home>/rlxd/config.toml`: rlxd's config. It is optional, and read when rlxd starts.
    pub fn config(&self) -> PathBuf {
        self.rlxd_dir().join("config.toml")
    }

    /// `<home>/rlxd/logs/`.
    pub fn logs(&self) -> PathBuf {
        self.rlxd_dir().join("logs")
    }

    /// `<home>/rlxd/logs/rlxd.log`: the current log. Older ones are `rlxd.log.1` and up.
    pub fn log_file(&self) -> PathBuf {
        self.logs().join("rlxd.log")
    }

    /// `<home>/daemons/`: the registry of non-UI rlx processes (handoff 0.11.0, 4.1).
    pub fn daemons(&self) -> PathBuf {
        self.root.join("daemons")
    }

    /// `<home>/test-gate-credential`: where a test client keeps the gate credential its
    /// first `--as-app` call paired (handoff 0.11.0, "How to read the checks"). Only
    /// tests use it, and only a `gate-dev-mode` build has it (rev 7, #2284).
    #[cfg(feature = "gate-dev-mode")]
    pub fn test_gate_credential(&self) -> PathBuf {
        self.root.join("test-gate-credential")
    }
}

/// The first 8 bytes of `digest`, as 16 hex digits.
fn hex16(digest: &[u8]) -> String {
    digest[..8].iter().map(|b| format!("{b:02x}")).collect()
}

/// `path` with a leading `~` or `~name` expanded, as Python's `Path.expanduser` expands
/// it: `~` is `user_home` (none: [`NoHome`]), and `~name` the home of the user `name`
/// ([`other_users_home`]). A `~name` of no such user, and every other path, is left as
/// written. The result is spelled as `pathlib.Path` spells it, so `~` and `~/` are one.
fn expand_user(path: PathBuf, user_home: Option<&Path>) -> Result<PathBuf, NoHome> {
    let mut components = path.components();
    let Some(Component::Normal(first)) = components.next() else {
        return Ok(path);
    };
    let Some(user) = first.to_str().and_then(|first| first.strip_prefix('~')) else {
        return Ok(path);
    };
    let home = if user.is_empty() {
        user_home.ok_or(NoHome)?.to_path_buf()
    } else {
        match other_users_home(user, user_home) {
            Some(home) => home,
            None => return Ok(path),
        }
    };
    Ok(as_pathlib_reads(&home.join(components.as_path())))
}

/// The home of the user `name`, as POSIX Python's `expanduser` finds it for `~name`: the
/// password database's (`pwd.getpwnam(name).pw_dir`), or `None` when it has no such user.
#[cfg(unix)]
fn other_users_home(name: &str, _: Option<&Path>) -> Option<PathBuf> {
    crate::unix::home_dir_of(name)
}

/// The home of the user `name`, as Windows Python's `expanduser` guesses it for `~name`
/// ([`guessed_profile`]), this process's `USERNAME` being the user's.
#[cfg(windows)]
fn other_users_home(name: &str, user_home: Option<&Path>) -> Option<PathBuf> {
    guessed_profile(name, user_home?, env::var("USERNAME").ok().as_deref())
}

/// Windows Python's guess at the home of the user `name` (`ntpath.expanduser`): the
/// user's own, `user_home`, when `name` is the user (`current`); else the folder `name`
/// beside it, when the user's own is a profile folder named for them; else `None`, as
/// it can't tell.
#[cfg_attr(not(windows), allow(dead_code))]
fn guessed_profile(name: &str, user_home: &Path, current: Option<&str>) -> Option<PathBuf> {
    if current == Some(name) {
        return Some(user_home.to_path_buf());
    }
    if current != user_home.file_name().and_then(|own| own.to_str()) {
        return None;
    }
    Some(user_home.parent()?.join(name))
}

/// `path` as `pathlib.Path` spells it: its parts again, without `.` parts, repeated
/// separators or a trailing one (`..` is kept). An empty path is `.`.
fn as_pathlib_reads(path: &Path) -> PathBuf {
    let parts: PathBuf = path
        .components()
        .filter(|part| !matches!(part, Component::CurDir))
        .collect();
    if parts.as_os_str().is_empty() {
        PathBuf::from(".")
    } else {
        parts
    }
}

/// Whether `named` is `base`'s `~/.aisquare`, as `aisquare.core.paths._names_the_old_default`
/// decides it: the same folder when both are there (links followed, so a link to it, an
/// alias or a trailing slash is it, and so is `~/.rlx` once `~/.aisquare` links to it),
/// else the same path, each link that is there followed ([`real_path`]).
fn names_the_old_default(named: &Path, base: &Path) -> bool {
    let old = base.join(OLD_HOME_DIR);
    match (std::fs::metadata(named), std::fs::metadata(&old)) {
        (Ok(one), Ok(other)) => same_folder(named, &one, &old, &other),
        _ => real_path(named).as_os_str() == real_path(&old).as_os_str(),
    }
}

/// Whether two paths that are both there are one folder: one device and inode, as
/// Python's two `os.stat`s compare them.
#[cfg(unix)]
fn same_folder(_: &Path, one: &std::fs::Metadata, _: &Path, other: &std::fs::Metadata) -> bool {
    use std::os::unix::fs::MetadataExt;
    (one.dev(), one.ino()) == (other.dev(), other.ino())
}

/// Whether two paths that are both there are one folder. Python compares the volume and
/// file index `os.stat` reads; stable Rust has no file index, and a folder has one final
/// path (no folder is hard-linked on Windows), so its final path is compared instead.
#[cfg(windows)]
fn same_folder(one: &Path, _: &std::fs::Metadata, other: &Path, _: &std::fs::Metadata) -> bool {
    canonical(one) == canonical(other)
}

/// `os.path.realpath(path)`, not strict, as POSIX Python 3.13 reads it (rlx installs on
/// 3.13): from the root, or from the working directory for a relative path, each part in
/// turn, a link that is there followed (a link to nothing too: its target is read), `..`
/// the parent of what is resolved so far. A part that is not there or can't be read is
/// taken as written, and so is the link that closes a loop, after which the rest is
/// still read. Python 3.11 and 3.12 follow no link after a loop, reading the rest by its
/// spelling: only a link after a loop of links tells them apart.
#[cfg(unix)]
fn real_path(path: &Path) -> PathBuf {
    use std::os::unix::ffi::{OsStrExt, OsStringExt};

    /// One entry of the parts still to read: a part, or the mark that the link it names
    /// is now resolved, to what is resolved when it is reached.
    enum Part {
        Name(Vec<u8>),
        Resolved(Vec<u8>),
    }
    let parts = |text: &[u8]| -> Vec<Part> {
        text.split(|&b| b == b'/')
            .rev()
            .map(|part| Part::Name(part.to_vec()))
            .collect()
    };
    let at = |bytes: &[u8]| PathBuf::from(OsStr::from_bytes(bytes));
    let text = path.as_os_str().as_bytes();
    let mut resolved = if text.starts_with(b"/") {
        b"/".to_vec()
    } else {
        match env::current_dir() {
            Ok(cwd) => cwd.into_os_string().into_vec(),
            Err(_) => return path.to_path_buf(),
        }
    };
    let mut rest = parts(text);
    let mut count = rest.len();
    let mut seen: std::collections::HashMap<Vec<u8>, Option<Vec<u8>>> =
        std::collections::HashMap::new();
    while count > 0 {
        let name = match rest.pop() {
            Some(Part::Resolved(link)) => {
                seen.insert(link, Some(resolved.clone()));
                continue;
            }
            Some(Part::Name(name)) => name,
            None => break,
        };
        count -= 1;
        if name.is_empty() || name == b"." {
            continue;
        }
        if name == b".." {
            let cut = resolved.iter().rposition(|&b| b == b'/').unwrap_or(0);
            resolved.truncate(cut);
            if resolved.is_empty() {
                resolved.push(b'/');
            }
            continue;
        }
        let mut next = resolved.clone();
        if next != b"/" {
            next.push(b'/');
        }
        next.extend_from_slice(&name);
        let target = match std::fs::symlink_metadata(at(&next)) {
            Ok(meta) if !meta.file_type().is_symlink() => {
                resolved = next;
                continue;
            }
            Ok(_) => match seen.get(&next) {
                Some(Some(done)) => {
                    resolved = done.clone();
                    continue;
                }
                // The link that closes a loop: as written, and on.
                Some(None) => {
                    resolved = next;
                    continue;
                }
                None => std::fs::read_link(at(&next)),
            },
            Err(error) => Err(error),
        };
        let Ok(target) = target else {
            resolved = next;
            continue;
        };
        let target = target.into_os_string().into_vec();
        if target.starts_with(b"/") {
            resolved = b"/".to_vec();
        }
        seen.insert(next.clone(), None);
        rest.push(Part::Resolved(next));
        let target_parts = parts(&target);
        count += target_parts.len();
        rest.extend(target_parts);
    }
    at(&resolved)
}

/// `os.path.realpath(path)`, not strict, as Windows Python 3.13 reads it: the path made
/// absolute (`.` and `..` by their spelling), then its final path. While it is not
/// there, the final path of its longest part that is, the rest as written, except that
/// a link or junction to something not there is read and followed as far as links go
/// ([`read_links`]), as `_getfinalpathname_nonstrict` does. Without the `\\?\` prefix.
#[cfg(windows)]
fn real_path(path: &Path) -> PathBuf {
    let mut there = std::path::absolute(path).unwrap_or_else(|_| path.to_path_buf());
    let mut rest = Vec::new();
    let found = loop {
        if let Ok(final_path) = std::fs::canonicalize(&there) {
            break final_path;
        }
        let followed = read_links(&there);
        if followed != there {
            break followed;
        }
        match (there.parent(), there.file_name()) {
            (Some(parent), Some(name)) => {
                rest.push(name.to_owned());
                there = parent.to_path_buf();
            }
            _ => break there,
        }
    };
    let mut resolved = plain(found);
    resolved.extend(rest.iter().rev());
    resolved
}

/// Windows Python's `ntpath._readlink_deep`: `path`'s link or junction read, then its
/// target's, until one is no link or one comes again. A relative target is read from its
/// link's folder. `path` itself when it is no link.
#[cfg(windows)]
fn read_links(path: &Path) -> PathBuf {
    let mut seen = std::collections::HashSet::new();
    let mut path = path.to_path_buf();
    while seen.insert(path.to_string_lossy().to_lowercase()) {
        let Ok(target) = std::fs::read_link(&path) else {
            break;
        };
        if target.is_absolute() {
            path = target;
            continue;
        }
        let is_link = std::fs::symlink_metadata(&path).is_ok_and(|m| m.file_type().is_symlink());
        if !is_link {
            break;
        }
        let joined = path
            .parent()
            .map_or_else(|| target.clone(), |dir| dir.join(&target));
        path = std::path::absolute(&joined).unwrap_or(joined);
    }
    path
}

/// `path`'s canonical form when it exists, without Windows' verbatim prefix
/// ([`plain`]). As written otherwise.
fn canonical(path: &Path) -> PathBuf {
    std::fs::canonicalize(path).map_or_else(|_| path.to_path_buf(), plain)
}

/// `path` without Windows' verbatim prefix where Python's `realpath` drops it: `\\?\C:\x`
/// is `C:\x`, and `\\?\UNC\server\share` is `\\server\share`. Any other path, a volume's
/// GUID path among them, as it is.
fn plain(path: PathBuf) -> PathBuf {
    match without_verbatim_prefix(&path.to_string_lossy()) {
        Some(plain) => PathBuf::from(plain),
        None => path,
    }
}

/// `text` without Windows' verbatim prefix, or `None` when it has none that Python drops.
fn without_verbatim_prefix(text: &str) -> Option<String> {
    if let Some(unc) = text.strip_prefix(r"\\?\UNC\") {
        return Some(format!(r"\\{unc}"));
    }
    let rest = text.strip_prefix(r"\\?\")?;
    let drive = rest.as_bytes();
    let is_drive = drive.len() >= 3 && drive[0].is_ascii_alphabetic() && &drive[1..3] == br":\";
    is_drive.then(|| rest.to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn os(value: &str) -> Option<OsString> {
        Some(OsString::from(value))
    }

    /// [`Home::from_env`]'s rule on these values, read from this process's folder.
    fn resolve(
        rlx_home: Option<OsString>,
        legacy_home: Option<OsString>,
        user_home: Option<PathBuf>,
    ) -> Result<Home, NoHome> {
        Home::from_vars(rlx_home, legacy_home, user_home, None)
    }

    /// A fresh folder under the system's temporary one, removed when dropped.
    struct Scratch(PathBuf);

    impl Scratch {
        fn new(name: &str) -> Self {
            let dir = env::temp_dir().join(format!("rlxd-home-{name}-{}", std::process::id()));
            let _ = std::fs::remove_dir_all(&dir);
            std::fs::create_dir_all(&dir).unwrap();
            Self(dir)
        }
    }

    impl Drop for Scratch {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn a_relative_home_is_read_from_the_folder_it_is_given() {
        // The tester's cases A and B (#762): AISQUARE_HOME=.aisquare, with ~/.rlx and
        // ~/.aisquare there. Read from ~ it is ~/.aisquare, the default, so ~/.rlx; read
        // from another folder it is that folder's .aisquare, a home of its own. Never from
        // this process's folder.
        let scratch = Scratch::new("relative");
        let user = scratch.0.join("user");
        let proj = scratch.0.join("proj");
        for dir in [user.join(".rlx"), user.join(".aisquare"), proj.clone()] {
            std::fs::create_dir_all(dir).unwrap();
        }
        let from = |cwd: &Path| {
            Home::from_values(None, os(".aisquare"), Some(user.clone()), Some(cwd)).unwrap()
        };
        assert_eq!(from(&user).root(), user.join(".rlx"));
        assert_eq!(from(&proj).root(), proj.join(".aisquare"));
        let elsewhere = scratch.0.join("h");
        let named = Some(elsewhere.clone().into_os_string());
        let absolute = Home::from_values(named, None, Some(user.clone()), Some(&proj));
        assert_eq!(
            absolute.unwrap().root(),
            elsewhere,
            "an absolute home is as named"
        );
    }

    #[test]
    fn tilde_and_tilde_slash_are_the_users_home_as_written() {
        let user = Some(PathBuf::from("/u"));
        for spelling in ["~", "~/", "~/."] {
            let home = resolve(os(spelling), None, user.clone()).unwrap();
            assert_eq!(home.root(), Path::new("/u"), "{spelling}");
            let text = home.root().to_string_lossy().into_owned();
            assert!(!text.ends_with(['/', '\\']), "{spelling}: {text}");
        }
    }

    #[cfg(unix)]
    #[test]
    fn tilde_name_is_that_users_home_as_the_password_database_says() {
        let root = crate::unix::home_dir_of("root").expect("root has a home");
        assert!(root.is_absolute(), "{}", root.display());
        let user = Some(PathBuf::from("/u"));
        let home = resolve(os("~root/h"), None, user.clone()).unwrap();
        assert_eq!(home.root(), root.join("h"));
        let unknown = "~no-such-user-rlxd/h";
        let home = resolve(os(unknown), None, user).unwrap();
        assert_eq!(home.root(), Path::new(unknown), "no such user: as written");
    }

    #[test]
    fn windows_guesses_another_users_profile_beside_its_own() {
        let own = Path::new("C:/Users/me");
        assert_eq!(
            guessed_profile("me", own, Some("me")),
            Some(own.to_path_buf())
        );
        assert_eq!(
            guessed_profile("you", own, Some("me")),
            Some(Path::new("C:/Users").join("you"))
        );
        assert_eq!(
            guessed_profile("you", Path::new("D:/home"), Some("me")),
            None
        );
        assert_eq!(guessed_profile("you", own, None), None);
    }

    #[test]
    fn rlx_home_wins_then_aisquare_home_then_the_default() {
        let user = Some(PathBuf::from("/u"));
        let both = resolve(os("/a"), os("/b"), user.clone()).unwrap();
        assert_eq!(both.root(), Path::new("/a"));
        let legacy = resolve(None, os("/b"), user.clone()).unwrap();
        assert_eq!(legacy.root(), Path::new("/b"));
        let default = resolve(None, None, user.clone()).unwrap();
        assert_eq!(
            default.root(),
            Path::new("/u").join(".rlx"),
            "a new user: ~/.rlx"
        );
    }

    #[test]
    fn an_empty_variable_counts_as_unset() {
        let user = Some(PathBuf::from("/u"));
        let home = resolve(os(""), os("/b"), user.clone()).unwrap();
        assert_eq!(home.root(), Path::new("/b"));
        let home = resolve(os(""), os(""), user).unwrap();
        assert_eq!(home.root(), Path::new("/u").join(".rlx"));
    }

    #[test]
    fn a_leading_tilde_is_the_users_home_and_nothing_else_is_expanded() {
        let user = Some(PathBuf::from("/u"));
        let home = resolve(os("~/h"), None, user.clone()).unwrap();
        assert_eq!(home.root(), Path::new("/u").join("h"));
        let home = resolve(os("~"), None, user.clone()).unwrap();
        assert_eq!(home.root(), Path::new("/u"));
        for verbatim in ["~no-such-user-rlxd/h", "rel/h", "/x/~/h"] {
            let home = resolve(os(verbatim), None, user.clone()).unwrap();
            assert_eq!(home.root(), Path::new(verbatim));
        }
    }

    #[test]
    fn with_no_users_home_only_a_named_home_resolves() {
        assert_eq!(resolve(None, None, None), Err(NoHome));
        assert_eq!(resolve(os("~/h"), None, None), Err(NoHome));
        assert_eq!(resolve(None, None, Some(PathBuf::new())), Err(NoHome));
        let home = resolve(None, os("/b"), None).unwrap();
        assert_eq!(home.root(), Path::new("/b"));
    }

    #[test]
    fn every_path_sits_where_the_layout_says() {
        let home = Home::at("/h");
        let at = |parts: &[&str]| parts.iter().fold(PathBuf::from("/h"), |p, x| p.join(x));
        assert_eq!(home.socket(), at(&["run", "rlxd.sock"]));
        assert_eq!(home.socket_in_home(), at(&["run", "rlxd.sock"]));
        assert_eq!(home.lock(), at(&["run", "rlxd.lock"]));
        assert_eq!(home.token(), at(&["rlxd", "token"]));
        assert_eq!(home.gate(), at(&["rlxd", "gate.json"]));
        assert_eq!(home.config(), at(&["rlxd", "config.toml"]));
        assert_eq!(home.logs(), at(&["rlxd", "logs"]));
        assert_eq!(home.log_file(), at(&["rlxd", "logs", "rlxd.log"]));
        assert_eq!(home.daemons(), at(&["daemons"]));
        #[cfg(feature = "gate-dev-mode")]
        assert_eq!(home.test_gate_credential(), at(&["test-gate-credential"]));
    }

    /// A home whose `run/rlxd.sock` is `len` bytes long.
    fn home_whose_socket_is(len: usize) -> Home {
        let suffix = "/run/rlxd.sock".len();
        Home::at(format!("/{}", "h".repeat(len - 1 - suffix)))
    }

    #[cfg(unix)]
    #[test]
    fn the_socket_moves_to_tmp_only_when_the_homes_is_too_long() {
        let fits = home_whose_socket_is(SOCKET_PATH_MAX);
        assert_eq!(fits.socket_in_home().as_os_str().len(), SOCKET_PATH_MAX);
        assert!(!fits.uses_short_socket());
        assert_eq!(fits.socket(), fits.socket_in_home());
        assert_eq!(fits.endpoint(), fits.socket_in_home().display().to_string());

        let over = home_whose_socket_is(SOCKET_PATH_MAX + 1);
        assert!(over.uses_short_socket());
        let short = over.socket();
        assert_eq!(short, over.short_socket());
        assert_eq!(over.endpoint(), short.display().to_string());
        let dir = PathBuf::from(format!("/tmp/rlxd-{}", crate::unix::uid()));
        assert_eq!(Home::short_socket_dir(), dir);
        assert_eq!(short.parent(), Some(dir.as_path()));
        let hash = &over.pipe_name()[r"\\.\pipe\rlxd-".len()..];
        assert_eq!(short.file_name().unwrap(), format!("{hash}.sock").as_str());
        assert!(
            short.as_os_str().len() <= SOCKET_PATH_MAX,
            "{}",
            short.display()
        );
        let other = home_whose_socket_is(SOCKET_PATH_MAX + 2);
        assert_ne!(other.socket(), short, "one short socket per home");
    }

    #[cfg(unix)]
    #[test]
    fn two_spellings_of_one_deep_home_share_its_short_socket() {
        let dir = env::temp_dir().join(format!("rlxd-home-{}", std::process::id()));
        let deep = dir.join("d".repeat(SOCKET_PATH_MAX));
        std::fs::create_dir_all(&deep).unwrap();
        let home = Home::at(&deep);
        let spelled = Home::at(deep.join("."));
        assert!(home.uses_short_socket() && spelled.uses_short_socket());
        assert_eq!(home.socket(), spelled.socket());
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn every_spelling_of_a_home_decides_and_names_its_socket_alike() {
        use std::os::unix::fs::symlink;
        let base = std::fs::canonicalize(env::temp_dir())
            .unwrap()
            .join(format!("rlxd-spell-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        // A home whose own socket fits, reached through a link too long for it: both
        // spellings name the resolved run/rlxd.sock.
        let near = base.join("h");
        std::fs::create_dir_all(near.join("run")).unwrap();
        let long_link = base.join("l".repeat(SOCKET_PATH_MAX));
        symlink(&near, &long_link).unwrap();
        let spelled = long_link.join("run").join("rlxd.sock");
        assert!(spelled.as_os_str().len() > SOCKET_PATH_MAX);
        for home in [
            Home::at(&near),
            Home::at(&long_link),
            Home::at(near.join(".")),
        ] {
            assert!(!home.uses_short_socket(), "{:?}", home.root());
            assert_eq!(home.socket(), near.join("run").join("rlxd.sock"));
        }
        // A home too deep for its socket, reached through a short link: both spellings
        // name one short socket.
        let deep = base.join("d".repeat(SOCKET_PATH_MAX));
        std::fs::create_dir_all(&deep).unwrap();
        let short_link = base.join("s");
        symlink(&deep, &short_link).unwrap();
        assert!(short_link.join("run/rlxd.sock").as_os_str().len() <= SOCKET_PATH_MAX);
        let (real, linked) = (Home::at(&deep), Home::at(&short_link));
        assert!(real.uses_short_socket() && linked.uses_short_socket());
        assert_eq!(real.socket(), linked.socket());
        std::fs::remove_dir_all(&base).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn the_short_socket_hashes_the_paths_bytes_as_they_are() {
        use std::os::unix::ffi::OsStrExt;
        // Two paths that differ only in bytes that aren't UTF-8 read alike lossily.
        let a = Home::at(std::ffi::OsStr::from_bytes(b"/x/\xff"));
        let b = Home::at(std::ffi::OsStr::from_bytes(b"/x/\xfe"));
        assert_eq!(
            a.pipe_name(),
            b.pipe_name(),
            "the pipe's name is the UTF-8 form's"
        );
        assert_ne!(a.short_socket(), b.short_socket());
    }

    #[cfg(windows)]
    #[test]
    fn windows_never_uses_a_short_socket() {
        let deep = home_whose_socket_is(SOCKET_PATH_MAX + 50);
        assert!(!deep.uses_short_socket());
        assert_eq!(deep.socket(), deep.socket_in_home());
    }

    #[test]
    fn a_pipe_name_is_per_home_and_the_same_for_two_spellings_of_one() {
        let dir = env::temp_dir();
        let a = Home::at(&dir).pipe_name();
        assert!(a.starts_with(r"\\.\pipe\rlxd-"), "{a}");
        assert_eq!(a.len(), r"\\.\pipe\rlxd-".len() + 16, "{a}");
        assert_eq!(Home::at(dir.join(".")).pipe_name(), a);
        assert_ne!(Home::at(dir.join("another")).pipe_name(), a);
        // A home that is not there: every spelling of it, `/` or `\` (#762's Windows run).
        let gone = Home::at(dir.join("rlxd-no-such-home").join("h")).pipe_name();
        assert_eq!(Home::at(dir.join("rlxd-no-such-home/h")).pipe_name(), gone);
        assert_eq!(
            Home::at(dir.join("rlxd-no-such-home/./h/")).pipe_name(),
            gone
        );
        assert_ne!(gone, a);
    }

    #[test]
    fn a_verbatim_prefix_is_not_part_of_the_hashed_path() {
        // What canonicalize returns on Windows, as Python's resolve() writes it.
        let plain = |text| without_verbatim_prefix(text);
        assert_eq!(
            plain(r"\\?\C:\Users\u\.aisquare").unwrap(),
            r"C:\Users\u\.aisquare"
        );
        assert_eq!(plain(r"\\?\UNC\srv\share\h").unwrap(), r"\\srv\share\h");
        assert_eq!(plain(r"C:\Users\u"), None);
        assert_eq!(plain("/tmp/h"), None);
    }
}
