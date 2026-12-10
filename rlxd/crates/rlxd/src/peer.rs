//! Who is on the other end of a connection, and whether it is rlx's app (handoff 0.11.0
//! rev 6, 5.1: "the peer's identity, where the OS allows it"; #57).
//!
//! rlxd pins the connecting process the moment it accepts a connection ([`Peer`]), and
//! checks its identity later, when the connection asks for the gate: a `hello {role:
//! "app"}` or a `gate.pair`. The gate credential is required as well, always; this is the
//! second proof. What rlx's app is lives in ONE table, [`APP`], filled from what its
//! installers measurably ship (rlx.app's identity table, #4866).
//!
//! **Signed or unsigned is decided when rlxd is built.** rlx's app ships unsigned until it
//! has an Apple Team ID and a Windows code-signing certificate. Each is a build-time value
//! ([`MACOS_TEAM_ID`], [`WINDOWS_SIGNER_SUBJECT`] and [`WINDOWS_SIGNER_ISSUER`], from the
//! environment of `cargo build`), never read from rlxd's home, its config or its
//! environment at run time, where anyone who can write the home could name their own
//! signer. With the OS's value set, the signature is REQUIRED, and nothing falls back to
//! the unsigned checks. With it empty, a peer passes on the unsigned checks, the weaker
//! guarantee, and the level it passed at ([`Trust`]) goes with each pairing and each app
//! connection: `gate.paired`, the gate's audit, `gate.devices` and `status`.
//!
//! **Signed:**
//! - **macOS:** the socket's `LOCAL_PEERTOKEN` audit token (never `LOCAL_PEERPID`, which a
//!   reused pid could spoof), handed to `SecCodeCopyGuestWithAttributes`, then
//!   `SecCodeCheckValidity` against the requirement ([`macos_requirement`]), which pins
//!   Apple's anchor, the app's identifier and its team. The peer must also run with the
//!   hardened runtime and hold none of [`MACOS_REFUSED_ENTITLEMENTS`].
//! - **Windows:** the pipe client's process, held from the connection, must run one of the
//!   table's executables, and the Authenticode signature of the very file its image is
//!   mapped from must verify with the signer's full subject and issuer (`peer::windows`).
//! - **Linux** has no signer: it is always unsigned.
//!
//! **Unsigned:** every check below must pass, and anything that can't be made (a path that
//! can't be resolved, an owner that can't be read) refuses. The table names each install
//! with the best level it can reach ([`Class`]): a protected install whose walk fails is
//! refused, never taken as a user install.
//! - **macOS** (`/Applications/rlx.app` only; unsigned user). The check rests on the path,
//!   the owner and the bundle's permissions, never on the signing identifier (`rlxapp`,
//!   the linker's ad-hoc signature) or the Info.plist (not bound): the audit-token guest's
//!   main executable must be the table's file, the kernel's code-directory hash of the
//!   running code (`csops_audittoken`, looked up at run time: a macOS without it refuses
//!   unsigned pairing, saying so) must equal that file's now, the code must still be
//!   valid, and the executable and each folder up to `rlx.app` must be owned by root or
//!   the user, with no group or other write and no ACL entry that allows anything.
//! - **Windows** (`%LOCALAPPDATA%\rlx`: unsigned user; `%ProgramFiles%\rlx`: unsigned
//!   protected). The held image must be the table's file, and its owner and DACL, and its
//!   folder's, may let only the user, SYSTEM and Administrators write (a user install) or
//!   only SYSTEM, Administrators and TrustedInstaller (a protected one).
//! - **Linux** (`/usr/bin/rlxapp`: unsigned protected). Where the package is installed the
//!   peer must be that file, and it and every folder up to `/` must be root's, with no
//!   group or other write and no ACL entry granting write. Without it, an AppImage passes
//!   on its user id and its binary's name, [`AppIdentity::linux_exe_name`] (unsigned user):
//!   the name keeps out other clients that hold the credential by mistake, such as rlx's
//!   TUI, and not same-user code that means to pass.
//!
//! **On every OS the peer check is best-effort against code running as the same user,
//! and the gate credential, which only the app's OS secure store holds, is the real
//! boundary.** An unsigned user install is writable by the user, so a process of the user
//! that replaces the app's binary passes as the app: its guarantee is the user id plus the
//! credential, at the app's path. Signing is the real fix.
//!
//! - **macOS:** `LOCAL_PEERTOKEN` names the last process to act on the client's socket,
//!   not the one that connected. So same-user code can connect, then let rlx's app act on
//!   its socket last, and pass as it. rlxd refuses the cheap case, a peer holding the
//!   connection on its fd 0 to 2 (its stdio, how such code would lend a binary its
//!   socket), but can't see every borrowing.
//! - **Linux and Windows:** same-user code can connect, hand the connection on and exec
//!   rlx's app, or inject into it (on Windows, process herpaderping or a planted DLL
//!   too: `peer::windows`). Linux pins the process that connected (`SO_PEERPIDFD`, or
//!   `pidfd_open` at accept below 6.5, a weaker pin) and Windows the pipe's client
//!   process, so a borrowed write doesn't move the peer there.
//! - **Linux below 5.3** has neither: local pairing is refused there ([`OLD_KERNEL`]). The
//!   command line, the TUI and devices paired over SSH need no pin, and a run's hooks are
//!   bound by the pid and its start time, a weaker pin (`peer::linux`).
//!
//! **The exposure window is the first pairing.** Before any device is paired, trust on
//! first use mints a credential for whichever peer passes this check first. After that,
//! every hello and every re-pairing needs a credential that same-user code doesn't
//! have, and a new device needs an approval from a paired app (`gate`).
//!
//! **A device paired over SSH** would be checked by its credential alone: its
//! connection's peer is sshd, not the app. SSH pairing isn't built yet (hub q1), so rlxd
//! mints no ssh-route credential, and an ssh-route device in gate.json is refused before
//! any peer check (`gate::ssh_refused`).
//!
//! **Tests only.** With the cargo feature `gate-test-requirement`, environment variables
//! replace parts of the table: `RLXD_TEST_GATE_REQUIREMENT` sets a signer (the macOS
//! requirement, or the Windows publisher's subject, issuer and binary as
//! `<subject>|<issuer>|<path>`), `RLXD_TEST_GATE_INSTALL` the installs
//! (`<user|protected>|<exe>|<walk_from>`, one a line), on Linux `RLXD_TEST_FORCE_PIN`
//! (`old-kernel`, `pidfd-open`) the pin an older kernel would give, and on macOS
//! `RLXD_TEST_NO_CSOPS` a macOS without `csops_audittoken`.
//! Release builds never enable the feature, and in them no config key, variable or flag
//! changes any of it.

use std::fmt;
use std::path::PathBuf;

pub use rlxd_proto::{GateBuildTrust, GateTrust as Trust};

#[cfg(target_os = "linux")]
mod linux;
#[cfg(target_os = "macos")]
mod macos;
pub(crate) mod policy;
#[cfg(unix)]
mod walk;
#[cfg(windows)]
mod windows;

#[cfg(target_os = "linux")]
use linux as os;
#[cfg(target_os = "macos")]
use macos as os;
#[cfg(windows)]
use windows as os;

#[cfg(target_os = "macos")]
pub use macos::static_code_satisfies;

/// A value given when rlxd is BUILT, from the environment of `cargo build`, or `""` when it
/// was unset there. Never read at run time.
const fn build_time(value: Option<&'static str>) -> &'static str {
    match value {
        Some(value) => value,
        None => "",
    }
}

/// rlx's app's Apple Team ID, its Developer ID certificate's OU: `RLXD_MACOS_TEAM_ID` when
/// rlxd was built. Empty until rlx's app is signed, and then macOS peers pass unsigned.
pub const MACOS_TEAM_ID: &str = build_time(option_env!("RLXD_MACOS_TEAM_ID"));

/// The subject of rlx's app's Windows signer certificate, as `CertNameToStrW` writes it
/// with `CERT_X500_NAME_STR` (such as `CN=…, O=…, C=…`): `RLXD_WINDOWS_SIGNER_SUBJECT`
/// when rlxd was built. Empty until rlx's app is signed.
pub const WINDOWS_SIGNER_SUBJECT: &str = build_time(option_env!("RLXD_WINDOWS_SIGNER_SUBJECT"));

/// That certificate's issuer, as the subject: `RLXD_WINDOWS_SIGNER_ISSUER` when rlxd was
/// built. Set with the subject, or not at all.
pub const WINDOWS_SIGNER_ISSUER: &str = build_time(option_env!("RLXD_WINDOWS_SIGNER_ISSUER"));

/// Whether `id` is empty or an Apple Team ID: ten characters, `A` to `Z` and `0` to `9`.
const fn team_id_is_valid(id: &str) -> bool {
    let bytes = id.as_bytes();
    if bytes.is_empty() {
        return true;
    }
    if bytes.len() != 10 {
        return false;
    }
    let mut at = 0;
    while at < bytes.len() {
        if !(bytes[at].is_ascii_uppercase() || bytes[at].is_ascii_digit()) {
            return false;
        }
        at += 1;
    }
    true
}

const _: () = assert!(
    team_id_is_valid(MACOS_TEAM_ID),
    "RLXD_MACOS_TEAM_ID must be empty or an Apple Team ID: 10 characters, A-Z and 0-9"
);
const _: () = assert!(
    WINDOWS_SIGNER_SUBJECT.is_empty() == WINDOWS_SIGNER_ISSUER.is_empty(),
    "set both RLXD_WINDOWS_SIGNER_SUBJECT and RLXD_WINDOWS_SIGNER_ISSUER, or neither"
);

/// The best level an install can reach, unsigned: what its path's owner and permissions
/// can show.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Class {
    /// Only root or the administrators can write it: [`Trust::UnsignedProtected`] once its
    /// walk shows that, refused when it doesn't.
    Protected,
    /// The user can write it: [`Trust::UnsignedUser`].
    User,
}

impl Class {
    /// The level a peer at an install of this class passes at, unsigned.
    pub fn trust(self) -> Trust {
        match self {
            Self::Protected => Trust::UnsignedProtected,
            Self::User => Trust::UnsignedUser,
        }
    }

    #[cfg_attr(all(not(windows), not(test)), allow(dead_code))]
    fn name(self) -> &'static str {
        match self {
            Self::Protected => "protected",
            Self::User => "user",
        }
    }
}

/// One place rlx's app is installed.
#[derive(Clone, Copy, Debug)]
pub struct Install {
    /// Its executable. On Windows `%NAME%` is that variable of rlxd's environment.
    pub exe: &'static str,
    /// The highest folder of the install whose owner and permissions are checked, the
    /// executable's own folder and each between included.
    pub walk_from: &'static str,
    /// The best level it can reach.
    pub class: Class,
}

/// Who signs rlx's app's Windows executable: its signer certificate's full subject and its
/// issuer, each as `CertNameToStrW` writes it with `CERT_X500_NAME_STR`.
#[derive(Clone, Copy, Debug)]
pub struct Publisher {
    /// The signer certificate's subject.
    pub subject: &'static str,
    /// The signer certificate's issuer.
    pub issuer: &'static str,
}

/// What rlx's app is, on each OS: THE identity table. Every executable, path, name and
/// signer the peer check knows is here, so signing is added by setting its build-time
/// values, with no code to hunt.
#[derive(Clone, Copy, Debug)]
pub struct AppIdentity {
    /// macOS: the bundle's `CFBundleIdentifier`, which a signed peer's requirement names.
    /// Unsigned it proves nothing: the Info.plist is not bound to the linker's signature.
    pub bundle_id: &'static str,
    /// macOS: the Apple Team ID ([`MACOS_TEAM_ID`]); empty, unsigned.
    pub macos_team_id: &'static str,
    /// macOS: where the app runs from.
    pub macos_installs: &'static [Install],
    /// Windows: where its installers put it.
    pub windows_installs: &'static [Install],
    /// Windows: who signs it; `None`, unsigned.
    pub windows_signer: Option<Publisher>,
    /// Linux: where its packages put it.
    pub linux_installs: &'static [Install],
    /// Linux: its binary's file name, inside an AppImage too.
    pub linux_exe_name: &'static str,
}

/// rlx's app, as its installers measurably ship it (rlx.app's identity table, #4866: rlxapp
/// CI run 46314702946, rc/0.1.0 8ce26a3). Its binary is the Cargo package's name, `rlxapp`,
/// on every OS; its install folder is the product's, `rlx`.
///
/// - macOS: `rlx_0.1.0_aarch64.dmg`'s `rlx.app`, `CFBundleIdentifier`
///   `studio.aisquare.rlx`, `CFBundleExecutable` `rlxapp`, signed ad-hoc by the linker
///   (no Team ID), dragged to `/Applications`.
/// - Windows: the NSIS installer, per user (`asInvoker`), to `$LOCALAPPDATA\rlx`; the MSI,
///   per machine (`ALLUSERS=1`), to `ProgramFiles64Folder\rlx`. Neither is signed.
/// - Linux: the `.deb` and `.rpm` put `/usr/bin/rlxapp`, `root:root` `0755`; the AppImage
///   runs `usr/bin/rlxapp` from its mount, `/tmp/.mount_<random>/`. No Flatpak.
pub const APP: AppIdentity = AppIdentity {
    bundle_id: "studio.aisquare.rlx",
    macos_team_id: MACOS_TEAM_ID,
    macos_installs: &[Install {
        exe: "/Applications/rlx.app/Contents/MacOS/rlxapp",
        walk_from: "/Applications/rlx.app",
        class: Class::User,
    }],
    windows_installs: &[
        Install {
            exe: r"%LOCALAPPDATA%\rlx\rlxapp.exe",
            walk_from: r"%LOCALAPPDATA%\rlx",
            class: Class::User,
        },
        Install {
            exe: r"%ProgramFiles%\rlx\rlxapp.exe",
            walk_from: r"%ProgramFiles%\rlx",
            class: Class::Protected,
        },
    ],
    windows_signer: if WINDOWS_SIGNER_SUBJECT.is_empty() {
        None
    } else {
        Some(Publisher {
            subject: WINDOWS_SIGNER_SUBJECT,
            issuer: WINDOWS_SIGNER_ISSUER,
        })
    },
    linux_installs: &[Install {
        exe: "/usr/bin/rlxapp",
        walk_from: "/",
        class: Class::Protected,
    }],
    linux_exe_name: "rlxapp",
};

/// The code requirement a signed macOS gate peer must satisfy, for the team `team_id`.
/// Without `anchor apple generic`, a self-signed certificate with this identifier and OU
/// would pass.
pub fn macos_requirement(team_id: &str) -> String {
    format!(
        "anchor apple generic and identifier \"{}\" and certificate leaf[subject.OU] = \
         \"{team_id}\"",
        APP.bundle_id
    )
}

/// The entitlements a macOS gate peer must not hold, signed or not: each lets a debugger
/// or an injected library run inside a process that passes the check.
pub const MACOS_REFUSED_ENTITLEMENTS: &[&str] = &[
    "com.apple.security.get-task-allow",
    "com.apple.security.cs.disable-library-validation",
    "com.apple.security.cs.allow-dyld-environment-variables",
];

/// What a Linux peer is told when the kernel can pin no process: the hub's ruling 1
/// (2026-11-30), condition B.
pub const OLD_KERNEL: &str = "local pairing needs Linux 5.3 or later; connect over SSH instead";

/// How a peer passed the identity check: the level, how, for the log, and for
/// `unsigned_user` the hash of the code it runs, which its pairing pins (#57 part 3).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Verified {
    /// What the pass rests on.
    pub trust: Trust,
    /// How it passed, for the log.
    pub how: String,
    /// For `unsigned_user` alone: the hash of the code the peer runs, read through the pin
    /// (macOS: the kernel's cdhash; Windows: the SHA-256 of the held image file; Linux:
    /// the SHA-256 of `/proc/<pid>/exe` while the pidfd says it is still the peer).
    pub code: Option<CodeHash>,
}

/// The hash of the code a peer runs, which an `unsigned_user` pairing pins (#57 part 3).
/// Its `Debug` and `Display` show the kind and the short form alone: the full hash is
/// gate.json's, never the log's.
#[derive(Clone, PartialEq, Eq)]
pub struct CodeHash {
    kind: rlxd_proto::GatePinKind,
    bytes: Vec<u8>,
}

impl CodeHash {
    /// A hash of `kind`.
    pub fn new(kind: rlxd_proto::GatePinKind, bytes: Vec<u8>) -> Self {
        Self { kind, bytes }
    }

    /// The SHA-256 of everything `reader` holds.
    pub fn sha256_of(mut reader: impl std::io::Read) -> std::io::Result<Self> {
        use sha2::{Digest, Sha256};
        let mut hasher = Sha256::new();
        let mut buffer = vec![0u8; 1 << 16];
        loop {
            let read = reader.read(&mut buffer)?;
            if read == 0 {
                break;
            }
            hasher.update(&buffer[..read]);
        }
        Ok(Self::new(
            rlxd_proto::GatePinKind::Sha256,
            hasher.finalize().to_vec(),
        ))
    }

    /// What the hash is.
    pub fn kind(&self) -> rlxd_proto::GatePinKind {
        self.kind
    }

    /// The whole hash in lowercase hex: for gate.json alone.
    pub fn hex(&self) -> String {
        self.bytes.iter().map(|b| format!("{b:02x}")).collect()
    }

    /// The hash as the wire shows it: its kind and first 12 hex digits.
    pub fn pin(&self) -> rlxd_proto::GatePin {
        let short: String = self
            .hex()
            .chars()
            .take(rlxd_proto::GatePin::SHORT)
            .collect();
        rlxd_proto::GatePin::new(self.kind, short)
            .expect("a hash's first 12 hex digits are a pin's short form")
    }
}

impl fmt::Debug for CodeHash {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        fmt::Display::fmt(self, f)
    }
}

impl fmt::Display for CodeHash {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let pin = self.pin();
        write!(f, "{} {}", pin.kind.name(), pin.short)
    }
}

/// The process at the other end of one connection, pinned when rlxd accepted it.
pub struct Peer {
    inner: os::Peer,
}

impl Peer {
    /// The peer of a Unix socket connection, pinned now.
    #[cfg(unix)]
    pub fn of_socket(fd: std::os::fd::BorrowedFd<'_>) -> Self {
        Self {
            inner: os::Peer::of_socket(fd),
        }
    }

    /// The client of a named pipe instance that just connected, pinned now.
    /// `connected_at` is when the connection completed, as a `FILETIME` count.
    #[cfg(windows)]
    pub fn of_pipe(pipe: std::os::windows::io::BorrowedHandle<'_>, connected_at: u64) -> Self {
        Self {
            inner: os::Peer::of_pipe(pipe, connected_at),
        }
    }

    /// Whether the peer runs as the user rlxd runs as. Checked for every gate request,
    /// in dev mode too.
    pub fn same_user(&self) -> Result<(), String> {
        self.inner.same_user()
    }

    /// Whether the peer is rlx's app, as this OS can tell (see the module's doc). `Ok`
    /// says at which level and how it passed; `Err` says why not. It can take a few
    /// milliseconds: call it off the async runtime. Each call checks afresh, so a check
    /// made again after a wait sees the peer, and its install, as they are then.
    pub fn verify_identity(&self) -> Result<Verified, String> {
        self.inner.verify_identity(&expected())
    }

    /// The peer's pid, as pinned, when the OS gave one. For people to read: the identity
    /// check never trusts a bare pid.
    pub fn pid(&self) -> Option<u32> {
        self.inner.pid()
    }

    /// The binary the peer runs, as the OS names it now, when it can. For people to
    /// read, as [`Peer::pid`].
    pub fn image(&self) -> Option<String> {
        self.inner.image()
    }

    /// Runs `check` on the pid of the process that connected, only while that very
    /// process runs: the pin is checked before `check` and again after it, so a pid that
    /// names another process meanwhile fails. `false` when the OS gave no pin or the
    /// process has gone. For the tool-call gate's binding (5.1): Linux holds a pidfd, or
    /// below 5.3 a pid and its start time; macOS, which has no public handle on a process,
    /// requires the process at the pid to have started before the connection was
    /// accepted, a weaker pin with a connect-to-accept window and the wall clock's steps
    /// open (`peer::macos`).
    #[cfg(unix)]
    pub fn while_pinned(&self, check: impl FnOnce(u32) -> bool) -> bool {
        self.inner.while_pinned(check)
    }

    /// Whether the process that connected, through the handle held since it connected,
    /// still runs and is in `job`: the tool-call gate's binding on Windows (5.1).
    #[cfg(windows)]
    pub fn in_job(&self, job: std::os::windows::io::BorrowedHandle<'_>) -> bool {
        self.inner.in_job(job)
    }
}

/// Now, as a `FILETIME` count, for [`Peer::of_pipe`]'s `connected_at`.
#[cfg(windows)]
pub fn connected_now() -> u64 {
    os::now()
}

impl fmt::Display for Peer {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.inner.fmt(f)
    }
}

/// Which build this rlxd is (`status`'s `gate_trust`): signed when this OS's signer was
/// set at build (or, in a test build, by its override).
pub fn build_trust() -> GateBuildTrust {
    if expected().signed() {
        GateBuildTrust::Signed
    } else {
        GateBuildTrust::Unsigned
    }
}

/// Logs, at start, what this build requires of the gate's app (unless rlxd runs in gate
/// dev mode, which says so itself), and on Linux what the kernel can pin. For a test
/// build, what its overrides replace.
pub fn log_start(dev_mode: bool) {
    match build_trust() {
        _ if dev_mode => {}
        GateBuildTrust::Signed => crate::log::info!("gate: signed app only"),
        GateBuildTrust::Unsigned => crate::log::info!(
            "gate: unsigned app at its install path (no signer was set when rlxd was built): \
             the weaker guarantee, resting on the install's permissions and the credential"
        ),
    }
    #[cfg(target_os = "linux")]
    linux::log_kernel();
    #[cfg(feature = "gate-test-requirement")]
    for (name, value) in test_overrides() {
        match value {
            Some(value) => crate::log::warning!(
                "a test build: {name} replaces part of the gate peer's identity with {value:?}"
            ),
            None => crate::log::warning!("a test build: {name} is unset"),
        }
    }
}

/// One install of the table, its `%NAME%`s expanded.
#[derive(Clone, Debug)]
pub(crate) struct Resolved {
    /// The executable, or why it can't be resolved: a variable is unset.
    pub exe: Result<PathBuf, String>,
    /// The highest folder checked, or why it can't be resolved.
    pub walk_from: Result<PathBuf, String>,
    /// Its class.
    pub class: Class,
}

impl Resolved {
    fn of(install: &Install) -> Self {
        let resolve = |path: &str| {
            expand(path)
                .ok_or_else(|| format!("{path} names an environment variable that is unset"))
        };
        Self {
            exe: resolve(install.exe),
            walk_from: resolve(install.walk_from),
            class: install.class,
        }
    }

    /// The executable as the log names it: its path, or the table's text.
    pub fn exe_name(&self) -> String {
        match &self.exe {
            Ok(path) => path.display().to_string(),
            Err(why) => why.clone(),
        }
    }
}

/// What a gate peer must match on this OS: the table, or in a test build, its overrides.
pub(crate) struct Expected {
    /// macOS, signed: the requirement's text. `None`, unsigned.
    #[cfg_attr(not(target_os = "macos"), allow(dead_code))]
    pub requirement: Option<String>,
    /// Windows, signed: the signer's full subject and issuer. `None`, unsigned.
    #[cfg_attr(not(windows), allow(dead_code))]
    pub publisher: Option<(String, String)>,
    /// Where the app may run from.
    #[allow(dead_code)]
    pub installs: Vec<Resolved>,
    /// Linux: the binary's file name, for an AppImage.
    #[cfg_attr(not(target_os = "linux"), allow(dead_code))]
    pub exe_name: &'static str,
}

impl Expected {
    /// Whether this OS's signer is set: a peer must then be signed.
    pub fn signed(&self) -> bool {
        self.requirement.is_some() || self.publisher.is_some()
    }

    /// The installs, as the log lists them.
    #[allow(dead_code)]
    pub fn install_names(&self) -> String {
        self.installs
            .iter()
            .map(Resolved::exe_name)
            .collect::<Vec<_>>()
            .join(", ")
    }
}

#[cfg(feature = "gate-test-requirement")]
const TEST_REQUIREMENT: &str = "RLXD_TEST_GATE_REQUIREMENT";
#[cfg(feature = "gate-test-requirement")]
const TEST_INSTALL: &str = "RLXD_TEST_GATE_INSTALL";
#[cfg(all(feature = "gate-test-requirement", target_os = "linux"))]
pub(crate) const TEST_FORCE_PIN: &str = "RLXD_TEST_FORCE_PIN";
#[cfg(all(feature = "gate-test-requirement", target_os = "macos"))]
pub(crate) const TEST_NO_CSOPS: &str = "RLXD_TEST_NO_CSOPS";

/// A test override, in a test build when it is set.
#[cfg(feature = "gate-test-requirement")]
pub(crate) fn test_override(name: &str) -> Option<String> {
    std::env::var(name).ok().filter(|v| !v.is_empty())
}

/// `RLXD_TEST_GATE_REQUIREMENT`, in a test build when it is set: a test signer.
fn requirement_override() -> Option<String> {
    #[cfg(feature = "gate-test-requirement")]
    {
        test_override(TEST_REQUIREMENT)
    }
    #[cfg(not(feature = "gate-test-requirement"))]
    {
        None
    }
}

/// Every test override this OS reads, and its value.
#[cfg(feature = "gate-test-requirement")]
fn test_overrides() -> Vec<(&'static str, Option<String>)> {
    #[cfg_attr(windows, allow(unused_mut))]
    let mut names = vec![TEST_REQUIREMENT, TEST_INSTALL];
    #[cfg(target_os = "linux")]
    names.push(TEST_FORCE_PIN);
    #[cfg(target_os = "macos")]
    names.push(TEST_NO_CSOPS);
    names
        .into_iter()
        .map(|name| (name, test_override(name)))
        .collect()
}

/// `RLXD_TEST_GATE_INSTALL`'s installs: `<user|protected>|<exe>|<walk_from>`, one a line.
#[cfg(feature = "gate-test-requirement")]
fn test_installs() -> Option<Vec<Resolved>> {
    let value = test_override(TEST_INSTALL)?;
    let installs = value
        .lines()
        .filter(|line| !line.trim().is_empty())
        .map(|line| {
            let parts: Vec<&str> = line.splitn(3, '|').collect();
            let class = match parts.first().copied() {
                Some("protected") => Class::Protected,
                _ => Class::User,
            };
            let path = |at: usize| {
                parts
                    .get(at)
                    .map(PathBuf::from)
                    .ok_or_else(|| format!("{TEST_INSTALL} has no part {at}: {line:?}"))
            };
            Resolved {
                exe: path(1),
                walk_from: path(2),
                class,
            }
        })
        .collect();
    Some(installs)
}

fn expected() -> Expected {
    let os_installs = if cfg!(target_os = "macos") {
        APP.macos_installs
    } else if cfg!(windows) {
        APP.windows_installs
    } else {
        APP.linux_installs
    };
    #[cfg_attr(not(feature = "gate-test-requirement"), allow(unused_mut))]
    let mut installs: Vec<Resolved> = os_installs.iter().map(Resolved::of).collect();
    #[cfg(feature = "gate-test-requirement")]
    if let Some(test) = test_installs() {
        installs = test;
    }
    let requirement = if cfg!(target_os = "macos") {
        match requirement_override() {
            Some(text) => Some(text),
            None => (!APP.macos_team_id.is_empty()).then(|| macos_requirement(APP.macos_team_id)),
        }
    } else {
        None
    };
    let publisher = if cfg!(windows) {
        let test = requirement_override();
        let parts: Option<Vec<String>> =
            test.map(|v| v.splitn(3, '|').map(str::to_owned).collect());
        match parts.as_deref() {
            Some([subject, issuer, path]) => {
                installs = vec![Resolved {
                    exe: Ok(path.into()),
                    walk_from: Ok(PathBuf::from(path)
                        .parent()
                        .map(PathBuf::from)
                        .unwrap_or_default()),
                    class: Class::User,
                }];
                Some((subject.clone(), issuer.clone()))
            }
            _ => APP
                .windows_signer
                .map(|p| (p.subject.to_owned(), p.issuer.to_owned())),
        }
    } else {
        None
    };
    Expected {
        requirement,
        publisher,
        installs,
        exe_name: APP.linux_exe_name,
    }
}

/// `path` with each `%NAME%` replaced by that variable, or `None` when one is unset.
fn expand(path: &str) -> Option<PathBuf> {
    let mut out = String::new();
    let mut rest = path;
    while let Some(start) = rest.find('%') {
        out.push_str(&rest[..start]);
        let after = &rest[start + 1..];
        let end = after.find('%')?;
        let value = std::env::var(&after[..end])
            .ok()
            .filter(|v| !v.is_empty())?;
        out.push_str(&value);
        rest = &after[end + 1..];
    }
    out.push_str(rest);
    Some(out.into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_table_is_what_rlx_apps_installers_ship() {
        // rlx.app's identity table (#4866), verbatim.
        assert_eq!(APP.bundle_id, "studio.aisquare.rlx");
        let macos: Vec<_> = APP
            .macos_installs
            .iter()
            .map(|i| (i.exe, i.walk_from, i.class))
            .collect();
        assert_eq!(
            macos,
            [(
                "/Applications/rlx.app/Contents/MacOS/rlxapp",
                "/Applications/rlx.app",
                Class::User
            )],
            "/Applications only, never ~/Applications"
        );
        let windows: Vec<_> = APP
            .windows_installs
            .iter()
            .map(|i| (i.exe, i.walk_from, i.class))
            .collect();
        assert_eq!(
            windows,
            [
                (
                    r"%LOCALAPPDATA%\rlx\rlxapp.exe",
                    r"%LOCALAPPDATA%\rlx",
                    Class::User
                ),
                (
                    r"%ProgramFiles%\rlx\rlxapp.exe",
                    r"%ProgramFiles%\rlx",
                    Class::Protected
                ),
            ]
        );
        let linux: Vec<_> = APP
            .linux_installs
            .iter()
            .map(|i| (i.exe, i.walk_from, i.class))
            .collect();
        assert_eq!(linux, [("/usr/bin/rlxapp", "/", Class::Protected)]);
        assert_eq!(APP.linux_exe_name, "rlxapp");
    }

    #[test]
    fn a_signer_is_a_build_time_value_and_empty_until_set() {
        // These tests are built without the variables, as CI and release builds are today.
        assert_eq!(MACOS_TEAM_ID, build_time(option_env!("RLXD_MACOS_TEAM_ID")));
        if option_env!("RLXD_MACOS_TEAM_ID").is_none() {
            assert!(APP.macos_team_id.is_empty());
        }
        if option_env!("RLXD_WINDOWS_SIGNER_SUBJECT").is_none() {
            assert!(APP.windows_signer.is_none());
        }
        assert!(team_id_is_valid(""));
        assert!(team_id_is_valid("ABCDE12345"));
        assert!(!team_id_is_valid("abcde12345"), "lower case");
        assert!(!team_id_is_valid("ABCDE1234"), "nine");
        assert!(!team_id_is_valid("ABCDE-1234"));
    }

    #[test]
    fn the_macos_requirement_pins_apples_anchor_the_identifier_and_the_team() {
        let requirement = macos_requirement("ABCDE12345");
        assert!(requirement.starts_with("anchor apple generic and "));
        assert!(requirement.contains("identifier \"studio.aisquare.rlx\""));
        assert!(requirement.ends_with("certificate leaf[subject.OU] = \"ABCDE12345\""));
    }

    #[test]
    fn each_class_passes_at_its_level() {
        assert_eq!(Class::Protected.trust(), Trust::UnsignedProtected);
        assert_eq!(Class::User.trust(), Trust::UnsignedUser);
        assert!(Trust::Signed > Trust::UnsignedProtected);
        assert!(Trust::UnsignedProtected > Trust::UnsignedUser);
        assert!(Trust::UnsignedUser > Trust::Dev);
    }

    #[test]
    fn a_path_expands_its_variables_or_is_none() {
        // SAFETY of the test: PATH is set in every environment that runs it.
        let path = std::env::var("PATH").unwrap();
        assert_eq!(expand("%PATH%/x"), Some(format!("{path}/x").into()));
        assert_eq!(expand("plain"), Some("plain".into()));
        assert_eq!(expand("%RLXD_NO_SUCH_VARIABLE%/x"), None);
        assert_eq!(expand("%unclosed"), None);
        let unresolved = Resolved::of(&Install {
            exe: r"%RLXD_NO_SUCH_VARIABLE%\rlx\rlxapp.exe",
            walk_from: r"%RLXD_NO_SUCH_VARIABLE%\rlx",
            class: Class::User,
        });
        assert!(unresolved.exe.unwrap_err().contains("unset"));
    }
}
