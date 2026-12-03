//! macOS: the peer's audit token. Signed, it is checked by Security.framework against the
//! requirement, plus the hardened runtime and no injection entitlements. Unsigned (#57),
//! it must run the code of the file at the table's path now, by the kernel's
//! code-directory hash, and that bundle must be owned by root or the user with nobody else
//! able to write it (`peer`'s doc says what that rests on).
//!
//! `LOCAL_PEERTOKEN` names the last process to act on the client's end of the socket, not
//! the one that connected. So same-user code can connect, then let a signed, hardened
//! binary act on its socket last, and pass as that binary: the check is best-effort
//! against same-user code here too (`peer`'s doc). The cheap case is refused: a peer that
//! holds the connection on its standard input, output or error (fds 0 to 2), which is how
//! such code would lend a binary its socket without the binary's help.
#![allow(unsafe_code)]

use std::ffi::{CString, c_char, c_int, c_void};
use std::fmt;
use std::mem;
use std::os::fd::{AsRawFd, BorrowedFd, OwnedFd, RawFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::ptr;

use super::{CodeHash, Expected, MACOS_REFUSED_ENTITLEMENTS, Trust, Verified, walk};

type CFTypeRef = *const c_void;
type CFIndex = isize;
type OSStatus = i32;
type SecCSFlags = u32;

/// `kCFStringEncodingUTF8`.
const UTF8: u32 = 0x0800_0100;
/// `kCFNumberSInt64Type`.
const SINT64: CFIndex = 4;
/// `kSecCSDefaultFlags`.
const DEFAULT_FLAGS: SecCSFlags = 0;
/// `kSecCSSigningInformation | kSecCSRequirementInformation`: the signature's flags and
/// the entitlements.
const SIGNING_AND_REQUIREMENTS: SecCSFlags = (1 << 1) | (1 << 2);
/// `kSecCSSigningInformation`: the signature's code-directory hash among it.
const SIGNING: SecCSFlags = 1 << 1;
/// `kSecCSSigningInformation | kSecCSDynamicInformation`: for a running guest, its main
/// executable as the kernel knows it.
const SIGNING_AND_DYNAMIC: SecCSFlags = (1 << 1) | (1 << 3);
/// `csops`'s `CS_OPS_STATUS` and `CS_OPS_CDHASH` (`<sys/codesign.h>`).
const CS_OPS_STATUS: u32 = 0;
const CS_OPS_CDHASH: u32 = 5;
/// `CS_VALID`: the running code is still valid, no page of it changed since it was mapped.
const CS_VALID: u32 = 0x0000_0001;
/// A code-directory hash's length, SHA-1 or the first 20 bytes of SHA-256.
const CDHASH_LEN: usize = 20;
/// `kSecCodeSignatureRuntime`: the code runs with the hardened runtime.
const RUNTIME: u64 = 0x0001_0000;
/// `errSecSuccess`.
const OK: OSStatus = 0;

/// `CFDictionaryKeyCallBacks`, opaque: only its address is passed.
#[repr(C)]
struct KeyCallBacks {
    _fields: [usize; 6],
}

/// `CFDictionaryValueCallBacks`, opaque: only its address is passed.
#[repr(C)]
struct ValueCallBacks {
    _fields: [usize; 5],
}

#[link(name = "CoreFoundation", kind = "framework")]
unsafe extern "C" {
    static kCFTypeDictionaryKeyCallBacks: KeyCallBacks;
    static kCFTypeDictionaryValueCallBacks: ValueCallBacks;
    fn CFRelease(cf: CFTypeRef);
    fn CFGetTypeID(cf: CFTypeRef) -> usize;
    fn CFBooleanGetTypeID() -> usize;
    fn CFBooleanGetValue(boolean: CFTypeRef) -> u8;
    fn CFNumberGetTypeID() -> usize;
    fn CFNumberGetValue(number: CFTypeRef, kind: CFIndex, value: *mut c_void) -> u8;
    fn CFDictionaryGetTypeID() -> usize;
    fn CFDataCreate(allocator: CFTypeRef, bytes: *const u8, length: CFIndex) -> CFTypeRef;
    fn CFStringCreateWithBytes(
        allocator: CFTypeRef,
        bytes: *const u8,
        length: CFIndex,
        encoding: u32,
        external: u8,
    ) -> CFTypeRef;
    fn CFStringGetLength(string: CFTypeRef) -> CFIndex;
    fn CFStringGetMaximumSizeForEncoding(length: CFIndex, encoding: u32) -> CFIndex;
    fn CFStringGetCString(
        string: CFTypeRef,
        buffer: *mut c_char,
        size: CFIndex,
        encoding: u32,
    ) -> u8;
    fn CFDictionaryCreate(
        allocator: CFTypeRef,
        keys: *const CFTypeRef,
        values: *const CFTypeRef,
        count: CFIndex,
        key_callbacks: *const KeyCallBacks,
        value_callbacks: *const ValueCallBacks,
    ) -> CFTypeRef;
    fn CFDictionaryGetValue(dictionary: CFTypeRef, key: CFTypeRef) -> CFTypeRef;
    fn CFURLCreateFromFileSystemRepresentation(
        allocator: CFTypeRef,
        path: *const u8,
        length: CFIndex,
        is_directory: u8,
    ) -> CFTypeRef;
    fn CFURLGetTypeID() -> usize;
    fn CFURLGetFileSystemRepresentation(
        url: CFTypeRef,
        resolve_against_base: u8,
        buffer: *mut u8,
        length: CFIndex,
    ) -> u8;
    fn CFDataGetTypeID() -> usize;
    fn CFDataGetLength(data: CFTypeRef) -> CFIndex;
    fn CFDataGetBytePtr(data: CFTypeRef) -> *const u8;
}

/// `csops_audittoken`: libSystem exports it, though no public SDK header declares it, and
/// Apple's own tools and Santa read a process's code with it. It answers for the process
/// the token names, its pid version checked by the kernel. Looked up when first needed
/// ([`csops`]), never linked, so a macOS without it still loads rlxd.
type Csops = unsafe extern "C" fn(
    pid: libc::pid_t,
    ops: u32,
    useraddr: *mut c_void,
    usersize: libc::size_t,
    token: *mut AuditToken,
) -> c_int;

/// What the unsigned check says on a macOS without [`Csops`].
const NO_CSOPS: &str = "this macOS lacks csops_audittoken; unsigned pairing unavailable";

/// The `Csops` named `name` in the processes' loaded images, or `None`.
fn resolve(name: &std::ffi::CStr) -> Option<Csops> {
    // SAFETY: `name` is NUL-terminated; RTLD_DEFAULT searches every loaded image.
    let found = unsafe { libc::dlsym(libc::RTLD_DEFAULT, name.as_ptr()) };
    // SAFETY: a non-null `csops_audittoken` has `Csops`'s signature (`<sys/codesign.h>`).
    (!found.is_null()).then(|| unsafe { mem::transmute::<*mut c_void, Csops>(found) })
}

/// libSystem's `csops_audittoken`, looked up once; `None` where this macOS has none, or a
/// test build is told so (`RLXD_TEST_NO_CSOPS`).
fn csops() -> Option<Csops> {
    #[cfg(feature = "gate-test-requirement")]
    if super::test_override(super::TEST_NO_CSOPS).is_some() {
        return None;
    }
    static CSOPS: std::sync::OnceLock<Option<Csops>> = std::sync::OnceLock::new();
    *CSOPS.get_or_init(|| resolve(c"csops_audittoken"))
}

// libSystem's ACL calls, linked into every program.
unsafe extern "C" {
    fn acl_get_link_np(path: *const c_char, kind: c_int) -> *mut c_void;
    fn acl_get_entry(acl: *mut c_void, entry_id: c_int, entry: *mut *mut c_void) -> c_int;
    fn acl_get_tag_type(entry: *mut c_void, tag: *mut c_int) -> c_int;
    fn acl_free(object: *mut c_void) -> c_int;
}

/// `ACL_TYPE_EXTENDED`, `ACL_FIRST_ENTRY`, `ACL_NEXT_ENTRY` and `ACL_EXTENDED_ALLOW`
/// (`<sys/acl.h>`).
const ACL_TYPE_EXTENDED: c_int = 0x0000_0100;
const ACL_FIRST_ENTRY: c_int = 0;
const ACL_NEXT_ENTRY: c_int = -1;
const ACL_EXTENDED_ALLOW: c_int = 1;

#[link(name = "Security", kind = "framework")]
unsafe extern "C" {
    static kSecGuestAttributeAudit: CFTypeRef;
    static kSecCodeInfoFlags: CFTypeRef;
    static kSecCodeInfoEntitlementsDict: CFTypeRef;
    static kSecCodeInfoUnique: CFTypeRef;
    static kSecCodeInfoMainExecutable: CFTypeRef;
    fn SecCodeCopyGuestWithAttributes(
        host: CFTypeRef,
        attributes: CFTypeRef,
        flags: SecCSFlags,
        guest: *mut CFTypeRef,
    ) -> OSStatus;
    fn SecRequirementCreateWithString(
        text: CFTypeRef,
        flags: SecCSFlags,
        requirement: *mut CFTypeRef,
    ) -> OSStatus;
    fn SecCodeCheckValidity(code: CFTypeRef, flags: SecCSFlags, requirement: CFTypeRef)
    -> OSStatus;
    fn SecCodeCopySigningInformation(
        code: CFTypeRef,
        flags: SecCSFlags,
        information: *mut CFTypeRef,
    ) -> OSStatus;
    fn SecStaticCodeCreateWithPath(
        path: CFTypeRef,
        flags: SecCSFlags,
        code: *mut CFTypeRef,
    ) -> OSStatus;
    fn SecStaticCodeCheckValidity(
        code: CFTypeRef,
        flags: SecCSFlags,
        requirement: CFTypeRef,
    ) -> OSStatus;
    fn SecCopyErrorMessageString(status: OSStatus, reserved: *mut c_void) -> CFTypeRef;
}

/// A Core Foundation object this code owns, released on drop.
struct Owned(CFTypeRef);

impl Owned {
    /// `object`, owned, or `None` when it is null.
    fn new(object: CFTypeRef) -> Option<Self> {
        (!object.is_null()).then_some(Self(object))
    }
}

impl Drop for Owned {
    fn drop(&mut self) {
        // SAFETY: `self.0` is a non-null object this code got from a Create or Copy call,
        // released once, here.
        unsafe { CFRelease(self.0) }
    }
}

/// An `audit_token_t`: eight 32-bit words, the pid at index 5 and the pid version at 7.
type AuditToken = [u32; 8];

/// The audit token's pid word.
const PID: usize = 5;
/// The audit token's pid version word, which changes when the pid names a new process
/// (and on exec).
const PID_VERSION: usize = 7;

/// The peer of one Unix socket connection.
pub struct Peer {
    token: Result<AuditToken, String>,
    uid: Result<u32, String>,
    /// The socket, kept open to read its peer token again at each check.
    socket: Option<OwnedFd>,
    /// When rlxd accepted the connection, as seconds and microseconds since the epoch:
    /// a process at the token's pid that started later is not the peer.
    accepted: (u64, u64),
}

/// Now, as seconds and microseconds since the epoch.
fn now() -> (u64, u64) {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default();
    (now.as_secs(), u64::from(now.subsec_micros()))
}

/// When process `pid` started, as seconds and microseconds since the epoch.
fn started(pid: u32) -> Option<(u64, u64)> {
    let pid = libc::c_int::try_from(pid).ok()?;
    // SAFETY: proc_bsdinfo is plain integers and byte arrays, for which zero is valid.
    let mut info: libc::proc_bsdinfo = unsafe { mem::zeroed() };
    let size = libc::c_int::try_from(mem::size_of::<libc::proc_bsdinfo>()).ok()?;
    // SAFETY: `info` is a writable proc_bsdinfo of `size` bytes, as PROC_PIDTBSDINFO
    // fills.
    let written =
        unsafe { libc::proc_pidinfo(pid, libc::PROC_PIDTBSDINFO, 0, (&raw mut info).cast(), size) };
    (written == size).then_some((info.pbi_start_tvsec, info.pbi_start_tvusec))
}

/// The socket's `LOCAL_PEERTOKEN`.
fn peer_token(fd: RawFd) -> Result<AuditToken, String> {
    let mut token: AuditToken = [0; 8];
    let mut length = mem::size_of::<AuditToken>() as libc::socklen_t;
    // SAFETY: `fd` is an open socket, and `token` is as large as `length` says.
    let read = unsafe {
        libc::getsockopt(
            fd,
            libc::SOL_LOCAL,
            libc::LOCAL_PEERTOKEN,
            token.as_mut_ptr().cast(),
            &mut length,
        )
    };
    if read == 0 && length as usize == mem::size_of::<AuditToken>() {
        Ok(token)
    } else {
        Err(format!(
            "LOCAL_PEERTOKEN: {}",
            std::io::Error::last_os_error()
        ))
    }
}

impl Peer {
    pub fn of_socket(fd: BorrowedFd<'_>) -> Self {
        let socket = fd.try_clone_to_owned().ok();
        let fd = fd.as_raw_fd();
        let token = peer_token(fd);
        let (mut uid, mut gid) = (0, 0);
        // SAFETY: `fd` is an open socket, and both pointers are to live integers.
        let uid = if unsafe { libc::getpeereid(fd, &mut uid, &mut gid) } == 0 {
            Ok(uid)
        } else {
            Err(format!("getpeereid: {}", std::io::Error::last_os_error()))
        };
        Self {
            token,
            uid,
            socket,
            accepted: now(),
        }
    }

    /// [`super::Peer::while_pinned`]: the process at the token's pid must have started
    /// before rlxd accepted the connection, before `check` and after it.
    ///
    /// A pid and a start time, not a held handle: macOS's live pid version is in no public
    /// API. Two windows stay open. A peer that exits between its `connect` and rlxd's
    /// `accept`, its pid reused within that instant, passes as the new process; and both
    /// times are the wall clock, so a process started after the clock was stepped back
    /// past the accept passes too. Neither is in reach: macOS hands out pids in order up to
    /// 99,999, so no one can aim a reused pid at a backlog window of under a millisecond,
    /// and a pid that passes the gate must also lie inside the run, whose processes hold
    /// the key already.
    pub fn while_pinned(&self, check: impl FnOnce(u32) -> bool) -> bool {
        let Some(pid) = self.pid() else {
            return false;
        };
        let the_peer = || started(pid).is_some_and(|start| start <= self.accepted);
        the_peer() && check(pid) && the_peer()
    }

    pub fn pid(&self) -> Option<u32> {
        self.token.as_ref().ok().map(|token| token[PID])
    }

    pub fn image(&self) -> Option<String> {
        let pid = i32::try_from(self.pid()?).ok()?;
        let mut buffer = vec![0u8; libc::PROC_PIDPATHINFO_MAXSIZE as usize];
        // SAFETY: `buffer` holds as many bytes as the call is told.
        let length =
            unsafe { libc::proc_pidpath(pid, buffer.as_mut_ptr().cast(), buffer.len() as u32) };
        let length = usize::try_from(length).ok().filter(|n| *n > 0)?;
        Some(String::from_utf8_lossy(&buffer[..length]).into_owned())
    }

    /// The token pinned at accept, after checking the socket still names that very
    /// process: the same pid and pid version.
    fn pinned_token(&self) -> Result<AuditToken, String> {
        let pinned = self.token.clone()?;
        let socket = self
            .socket
            .as_ref()
            .ok_or("LOCAL_PEERTOKEN: the socket could not be kept to check again")?;
        let now = peer_token(socket.as_raw_fd())?;
        if now[PID] != pinned[PID] || now[PID_VERSION] != pinned[PID_VERSION] {
            return Err(format!(
                "LOCAL_PEERTOKEN: the socket's peer changed since it connected (pid {} \
                 version {}, now pid {} version {})",
                pinned[PID], pinned[PID_VERSION], now[PID], now[PID_VERSION]
            ));
        }
        Ok(pinned)
    }

    pub fn same_user(&self) -> Result<(), String> {
        let uid = self.uid.clone()?;
        // SAFETY: geteuid cannot fail.
        let mine = unsafe { libc::geteuid() };
        if uid == mine {
            Ok(())
        } else {
            Err(format!("the peer runs as uid {uid}, not rlxd's {mine}"))
        }
    }

    pub fn verify_identity(&self, expected: &Expected) -> Result<Verified, String> {
        let token = self.pinned_token()?;
        let pid = token[PID];
        let socket = self
            .socket
            .as_ref()
            .ok_or("LOCAL_PEERTOKEN: the socket could not be kept to check again")?;
        if let Some(fd) = stdio_end(pid, socket.as_raw_fd())? {
            return Err(format!(
                "LOCAL_PEERTOKEN of pid {pid}: it holds this connection on its fd {fd}, a \
                 standard stream: a process that was only lent the connection is not the \
                 app"
            ));
        }
        let guest = guest_of(&token)
            .map_err(|e| format!("LOCAL_PEERTOKEN of pid {pid}: no code for it: {e}"))?;
        let Some(requirement) = expected.requirement.as_deref() else {
            return unsigned(&token, &guest, expected)
                .map_err(|e| format!("LOCAL_PEERTOKEN of pid {pid}: {e}"));
        };
        let requirement = self::requirement(requirement)?;
        // SAFETY: both are live objects of the types the call takes.
        let status = unsafe { SecCodeCheckValidity(guest.0, DEFAULT_FLAGS, requirement.0) };
        if status != OK {
            return Err(format!(
                "LOCAL_PEERTOKEN of pid {pid}: its code does not satisfy the gate's \
                 requirement: {}",
                message(status)
            ));
        }
        signing_checks(&guest, true).map_err(|e| format!("LOCAL_PEERTOKEN of pid {pid}: {e}"))?;
        Ok(Verified {
            trust: Trust::Signed,
            how: format!(
                "LOCAL_PEERTOKEN audit token of pid {pid}: signed to the gate's requirement, \
                 hardened runtime, no injection entitlements"
            ),
            code: None,
        })
    }
}

/// The unsigned check (#57) of the process `token` names, whose code is `guest`: it runs
/// the code of a table install's executable as that file is now, and the install passes
/// its walk. The signing identifier and the Info.plist are never read as proof.
fn unsigned(token: &AuditToken, guest: &Owned, expected: &Expected) -> Result<Verified, String> {
    let main = main_executable(guest)?;
    let running = kernel_cdhash(csops(), token)?;
    // A second signal, recorded and not required: Security's own validation of the running
    // code against its file, which a linker-signed bundle may or may not pass.
    // SAFETY: `guest` is a live SecCode; a null requirement asks validity alone.
    let validity = unsafe { SecCodeCheckValidity(guest.0, DEFAULT_FLAGS, ptr::null()) };
    crate::log::debug!(
        "gate: pid {}: SecCodeCheckValidity(guest, no requirement): {} (a second signal, \
         not required)",
        token[PID],
        if validity == OK {
            "valid".to_owned()
        } else {
            message(validity)
        }
    );
    let main_file = std::fs::metadata(&main)
        .map_err(|e| format!("its executable, {}, can't be read: {e}", main.display()))?;
    for install in &expected.installs {
        let Ok(exe) = &install.exe else {
            continue;
        };
        let Ok(file) = std::fs::metadata(exe) else {
            continue;
        };
        if (file.dev(), file.ino()) != (main_file.dev(), main_file.ino()) {
            continue;
        }
        let on_disk = static_cdhash(exe)
            .map_err(|e| format!("{} can't be read as code: {e}", exe.display()))?;
        if on_disk != running {
            return Err(format!(
                "it doesn't run the code at {} now: that file was replaced or changed since \
                 it started",
                exe.display()
            ));
        }
        let walk_from = install.walk_from.as_ref().map_err(Clone::clone)?;
        walk::walk(exe, walk_from, install.class)?;
        signing_checks(guest, false)?;
        let trust = install.class.trust();
        // An unsigned_user pairing pins the code the kernel runs (#57 part 3).
        let code = (trust == Trust::UnsignedUser)
            .then(|| CodeHash::new(rlxd_proto::GatePinKind::Cdhash, running.clone()));
        return Ok(Verified {
            trust,
            code,
            how: format!(
                "LOCAL_PEERTOKEN audit token of pid {}: unsigned ({}), runs {} as that file is \
                 now (code-directory hash), the install owned by root or the user with \
                 nobody else able to write it, no injection entitlements",
                token[PID],
                trust.name(),
                exe.display()
            ),
        });
    }
    Err(format!(
        "it runs {}, which is not rlx's app at {}",
        main.display(),
        expected.install_names()
    ))
}

/// The code-directory hash of the code the process `token` names runs, as the kernel keeps
/// it, read with `csops` ([`csops`]), after checking that code is still valid.
fn kernel_cdhash(csops: Option<Csops>, token: &AuditToken) -> Result<Vec<u8>, String> {
    let csops_audittoken = csops.ok_or(NO_CSOPS)?;
    let pid = libc::pid_t::try_from(token[PID]).map_err(|_| "its pid is out of range")?;
    let mut copy = *token;
    let mut status = 0u32;
    // SAFETY: `status` is a live u32 of the size given; `copy` is an audit token.
    let read = unsafe {
        csops_audittoken(
            pid,
            CS_OPS_STATUS,
            (&raw mut status).cast(),
            mem::size_of::<u32>(),
            &mut copy,
        )
    };
    if read != 0 {
        return Err(format!(
            "the kernel won't say whether its code is valid: {}",
            std::io::Error::last_os_error()
        ));
    }
    if status & CS_VALID == 0 {
        return Err("its running code is no longer valid".to_owned());
    }
    let mut hash = [0u8; CDHASH_LEN];
    // SAFETY: `hash` holds CDHASH_LEN bytes, as the call is told.
    let read = unsafe {
        csops_audittoken(
            pid,
            CS_OPS_CDHASH,
            hash.as_mut_ptr().cast(),
            CDHASH_LEN,
            &mut copy,
        )
    };
    if read != 0 {
        return Err(format!(
            "the kernel has no code-directory hash for its code (no signature, not even the \
             linker's): {}",
            std::io::Error::last_os_error()
        ));
    }
    Ok(hash.to_vec())
}

/// The running `guest`'s main executable, as the kernel knows it.
fn main_executable(guest: &Owned) -> Result<PathBuf, String> {
    let mut information: CFTypeRef = ptr::null();
    // SAFETY: `guest` is a live SecCode; `information` receives a dictionary we then own.
    let status =
        unsafe { SecCodeCopySigningInformation(guest.0, SIGNING_AND_DYNAMIC, &mut information) };
    if status != OK {
        return Err(format!(
            "its signing information is unreadable: {}",
            message(status)
        ));
    }
    let information = Owned::new(information).ok_or("no signing information")?;
    // SAFETY: the key is Security.framework's constant; the value is borrowed from
    // `information`, which outlives it here.
    let url = unsafe { CFDictionaryGetValue(information.0, kSecCodeInfoMainExecutable) };
    // SAFETY: `url` is checked to be a CFURL before it is read.
    if url.is_null() || unsafe { CFGetTypeID(url) != CFURLGetTypeID() } {
        return Err("its main executable is unknown".to_owned());
    }
    let mut buffer = vec![0u8; libc::PATH_MAX as usize + 1];
    // SAFETY: `buffer` holds as many bytes as the call is told.
    let read = unsafe {
        CFURLGetFileSystemRepresentation(url, 1, buffer.as_mut_ptr(), buffer.len() as CFIndex)
    };
    if read == 0 {
        return Err("its main executable's path is unreadable".to_owned());
    }
    let end = buffer.iter().position(|&b| b == 0).unwrap_or(buffer.len());
    Ok(PathBuf::from(std::ffi::OsStr::from_bytes(&buffer[..end])))
}

/// The code-directory hash of the code in the file at `path`, as it is now. No validity is
/// asked for: the linker's ad-hoc signature fails `codesign --verify --strict`.
fn static_cdhash(path: &Path) -> Result<Vec<u8>, String> {
    let bytes = path.as_os_str().as_bytes();
    // SAFETY: `bytes` is valid for its length; the URL is released by `Owned`.
    let url = Owned::new(unsafe {
        CFURLCreateFromFileSystemRepresentation(
            ptr::null(),
            bytes.as_ptr(),
            bytes.len() as CFIndex,
            0,
        )
    })
    .ok_or("no URL for the path")?;
    let mut code: CFTypeRef = ptr::null();
    // SAFETY: `url` is a live CFURL, and `code` receives an object we then own.
    let status = unsafe { SecStaticCodeCreateWithPath(url.0, DEFAULT_FLAGS, &mut code) };
    if status != OK {
        return Err(message(status));
    }
    let code = Owned::new(code).ok_or("no code object")?;
    let mut information: CFTypeRef = ptr::null();
    // SAFETY: `code` is a live SecStaticCode; `information` receives a dictionary we own.
    let status = unsafe { SecCodeCopySigningInformation(code.0, SIGNING, &mut information) };
    if status != OK {
        return Err(message(status));
    }
    let information = Owned::new(information).ok_or("no signing information")?;
    // SAFETY: as for the main executable.
    let unique = unsafe { CFDictionaryGetValue(information.0, kSecCodeInfoUnique) };
    // SAFETY: `unique` is checked to be a CFData before it is read.
    if unique.is_null() || unsafe { CFGetTypeID(unique) != CFDataGetTypeID() } {
        return Err("it has no code signature, not even the linker's".to_owned());
    }
    // SAFETY: `unique` is a live CFData; its bytes are valid for its length while it lives.
    let hash = unsafe {
        let length = usize::try_from(CFDataGetLength(unique)).unwrap_or(0);
        std::slice::from_raw_parts(CFDataGetBytePtr(unique), length).to_vec()
    };
    Ok(hash.into_iter().take(CDHASH_LEN).collect())
}

/// Whether an extended ACL entry on `path` (not following a link) allows anything: an
/// install's walk refuses it, so nobody is let in past its mode bits.
pub(super) fn acl_allows(path: &Path) -> Result<bool, String> {
    let name = CString::new(path.as_os_str().as_bytes())
        .map_err(|_| format!("{} holds a NUL", path.display()))?;
    // SAFETY: `name` is NUL-terminated; the ACL we get is freed below.
    let acl = unsafe { acl_get_link_np(name.as_ptr(), ACL_TYPE_EXTENDED) };
    if acl.is_null() {
        let error = std::io::Error::last_os_error();
        return match error.raw_os_error() {
            Some(libc::ENOENT) => Ok(false),
            _ => Err(format!("{}'s ACL can't be read: {error}", path.display())),
        };
    }
    let mut allows = false;
    let mut entry: *mut c_void = ptr::null_mut();
    let mut which = ACL_FIRST_ENTRY;
    // SAFETY: `acl` is live until freed below; each entry is valid while it is.
    while unsafe { acl_get_entry(acl, which, &mut entry) } == 0 {
        which = ACL_NEXT_ENTRY;
        let mut tag: c_int = 0;
        // SAFETY: `entry` is the live entry just read.
        if unsafe { acl_get_tag_type(entry, &mut tag) } != 0 || tag == ACL_EXTENDED_ALLOW {
            allows = true;
            break;
        }
    }
    // SAFETY: `acl` came from acl_get_link_np and is freed once.
    unsafe { acl_free(acl) };
    Ok(allows)
}

impl fmt::Display for Peer {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match &self.token {
            Ok(token) => write!(f, "pid {}", token[PID]),
            Err(_) => f.write_str("an unknown pid"),
        }
    }
}

/// `proc_pidfdinfo`'s `PROC_PIDFDSOCKETINFO`, and its `struct socket_fdinfo`: its size,
/// and the offsets of the fields read here (`<sys/proc_info.h>`, the same on arm64 and
/// x86_64).
const PROC_PIDFDSOCKETINFO: i32 = 3;
const SOCKET_FDINFO_SIZE: usize = 792;
/// `psi.soi_so` and `psi.soi_pcb`: the socket, and its protocol block.
const SOI_SO: usize = 160;
const SOI_PCB: usize = 168;
/// `psi.soi_kind`, `SOCKINFO_UN` for a Unix socket.
const SOI_KIND: usize = 256;
const SOCKINFO_UN: i32 = 3;
/// `psi.soi_proto.pri_un.unsi_conn_so` and `unsi_conn_pcb`: the socket it is connected to.
const UNSI_CONN_SO: usize = 264;
const UNSI_CONN_PCB: usize = 272;

/// `fd` of process `pid`, as `PROC_PIDFDSOCKETINFO` describes it, when it is a socket.
fn socket_info(pid: i32, fd: i32) -> Option<Vec<u8>> {
    let mut info = vec![0u8; SOCKET_FDINFO_SIZE];
    // SAFETY: `info` holds SOCKET_FDINFO_SIZE bytes, as the call is told.
    let size = unsafe {
        libc::proc_pidfdinfo(
            pid,
            fd,
            PROC_PIDFDSOCKETINFO,
            info.as_mut_ptr().cast(),
            SOCKET_FDINFO_SIZE as i32,
        )
    };
    (usize::try_from(size).ok() == Some(SOCKET_FDINFO_SIZE)).then_some(info)
}

fn read_u64(info: &[u8], at: usize) -> u64 {
    let mut bytes = [0u8; 8];
    bytes.copy_from_slice(&info[at..at + 8]);
    u64::from_ne_bytes(bytes)
}

fn read_i32(info: &[u8], at: usize) -> i32 {
    let mut bytes = [0u8; 4];
    bytes.copy_from_slice(&info[at..at + 4]);
    i32::from_ne_bytes(bytes)
}

/// The fd, 0 to 2, on which process `pid` holds the other end of `socket`, rlxd's end of
/// a connection: whether the connection is that process's standard stream.
fn stdio_end(pid: u32, socket: RawFd) -> Result<Option<i32>, String> {
    // SAFETY: getpid cannot fail.
    let me = unsafe { libc::getpid() };
    let ours = socket_info(me, socket).ok_or("rlxd's own socket can't be described")?;
    let (so, pcb) = (read_u64(&ours, SOI_SO), read_u64(&ours, SOI_PCB));
    let pid = i32::try_from(pid).map_err(|_| format!("pid {pid} is out of range"))?;
    for fd in 0..3 {
        let Some(theirs) = socket_info(pid, fd) else {
            continue;
        };
        let connected = read_i32(&theirs, SOI_KIND) == SOCKINFO_UN
            && (read_u64(&theirs, UNSI_CONN_SO) == so || read_u64(&theirs, UNSI_CONN_PCB) == pcb);
        if connected {
            return Ok(Some(fd));
        }
    }
    Ok(None)
}

/// Whether the code at `path`, on disk, satisfies `requirement`
/// (`SecStaticCodeCheckValidity`). rlxd's tests use it as a control.
pub fn static_code_satisfies(path: &std::path::Path, requirement: &str) -> Result<(), String> {
    use std::os::unix::ffi::OsStrExt;
    let bytes = path.as_os_str().as_bytes();
    // SAFETY: `bytes` is valid for its length; the URL is released by `Owned`.
    let url = Owned::new(unsafe {
        CFURLCreateFromFileSystemRepresentation(
            ptr::null(),
            bytes.as_ptr(),
            bytes.len() as CFIndex,
            0,
        )
    })
    .ok_or("no URL for the path")?;
    let requirement = self::requirement(requirement)?;
    let mut code: CFTypeRef = ptr::null();
    // SAFETY: `url` is a live CFURL, and `code` receives an object we then own.
    let status = unsafe { SecStaticCodeCreateWithPath(url.0, DEFAULT_FLAGS, &mut code) };
    if status != OK {
        return Err(message(status));
    }
    let code = Owned::new(code).ok_or("no code object")?;
    // SAFETY: both are live objects of the types the call takes.
    match unsafe { SecStaticCodeCheckValidity(code.0, DEFAULT_FLAGS, requirement.0) } {
        OK => Ok(()),
        status => Err(message(status)),
    }
}

fn cf_string(text: &str) -> Result<Owned, String> {
    // SAFETY: `text` is valid UTF-8 for its length.
    Owned::new(unsafe {
        CFStringCreateWithBytes(ptr::null(), text.as_ptr(), text.len() as CFIndex, UTF8, 0)
    })
    .ok_or_else(|| "cannot make a CFString".to_owned())
}

fn requirement(text: &str) -> Result<Owned, String> {
    let text = cf_string(text)?;
    let mut requirement: CFTypeRef = ptr::null();
    // SAFETY: `text` is a live CFString; `requirement` receives an object we then own.
    let status = unsafe { SecRequirementCreateWithString(text.0, DEFAULT_FLAGS, &mut requirement) };
    if status != OK {
        return Err(format!(
            "the gate's requirement does not compile: {}",
            message(status)
        ));
    }
    Owned::new(requirement).ok_or_else(|| "no requirement object".to_owned())
}

/// The running code `token` names, as a guest of the kernel.
fn guest_of(token: &AuditToken) -> Result<Owned, String> {
    // SAFETY: `token` is 32 readable bytes.
    let data = Owned::new(unsafe {
        CFDataCreate(
            ptr::null(),
            token.as_ptr().cast(),
            mem::size_of::<AuditToken>() as CFIndex,
        )
    })
    .ok_or("cannot make a CFData")?;
    // SAFETY: the key is Security.framework's constant, and `data` is live.
    let (key, value) = unsafe { (kSecGuestAttributeAudit, data.0) };
    // SAFETY: one key and one value, both live; the callbacks are CF's own.
    let attributes = Owned::new(unsafe {
        CFDictionaryCreate(
            ptr::null(),
            &key,
            &value,
            1,
            &kCFTypeDictionaryKeyCallBacks,
            &kCFTypeDictionaryValueCallBacks,
        )
    })
    .ok_or("cannot make a CFDictionary")?;
    let mut guest: CFTypeRef = ptr::null();
    // SAFETY: a null host means the kernel; `guest` receives an object we then own.
    let status = unsafe {
        SecCodeCopyGuestWithAttributes(ptr::null(), attributes.0, DEFAULT_FLAGS, &mut guest)
    };
    if status != OK {
        return Err(message(status));
    }
    Owned::new(guest).ok_or_else(|| "no code object".to_owned())
}

/// Whether `code` holds none of the refused entitlements and, when `runtime`, runs with the
/// hardened runtime. Unsigned, the runtime isn't asked for: the linker's ad-hoc signature
/// rlx's app ships with has none (`0x20002`, adhoc and linker-signed).
fn signing_checks(code: &Owned, runtime: bool) -> Result<(), String> {
    let mut information: CFTypeRef = ptr::null();
    // SAFETY: `code` is a live SecCode; `information` receives a dictionary we then own.
    let status = unsafe {
        SecCodeCopySigningInformation(code.0, SIGNING_AND_REQUIREMENTS, &mut information)
    };
    if status != OK {
        return Err(format!(
            "its signing information is unreadable: {}",
            message(status)
        ));
    }
    let information = Owned::new(information).ok_or("no signing information")?;
    // SAFETY: the key is Security.framework's constant; the value, if any, is borrowed
    // from `information`, which outlives it here.
    let flags = unsafe { CFDictionaryGetValue(information.0, kSecCodeInfoFlags) };
    let mut value: i64 = 0;
    // SAFETY: `flags` is checked to be a CFNumber before it is read into an i64.
    let read = !flags.is_null()
        && unsafe { CFGetTypeID(flags) == CFNumberGetTypeID() }
        && unsafe { CFNumberGetValue(flags, SINT64, (&mut value as *mut i64).cast()) } != 0;
    if !read {
        return Err("its signature's flags are unreadable".to_owned());
    }
    if runtime && (value as u64) & RUNTIME == 0 {
        return Err("it does not run with the hardened runtime".to_owned());
    }
    // SAFETY: as for the flags.
    let entitlements = unsafe { CFDictionaryGetValue(information.0, kSecCodeInfoEntitlementsDict) };
    if entitlements.is_null() {
        return Ok(());
    }
    // SAFETY: `entitlements` is a live object borrowed from `information`.
    if unsafe { CFGetTypeID(entitlements) != CFDictionaryGetTypeID() } {
        return Err("its entitlements are unreadable".to_owned());
    }
    for name in MACOS_REFUSED_ENTITLEMENTS {
        let key = cf_string(name)?;
        // SAFETY: `entitlements` is a live dictionary and `key` a live CFString.
        let granted = unsafe { CFDictionaryGetValue(entitlements, key.0) };
        if granted.is_null() {
            continue;
        }
        // SAFETY: `granted` is a live object borrowed from the dictionary.
        let is_false = unsafe {
            CFGetTypeID(granted) == CFBooleanGetTypeID() && CFBooleanGetValue(granted) == 0
        };
        if !is_false {
            return Err(format!("it holds the entitlement {name}"));
        }
    }
    Ok(())
}

/// What Security.framework says `status` means.
fn message(status: OSStatus) -> String {
    // SAFETY: the call takes any status, and returns a CFString we own, or null.
    let Some(text) = Owned::new(unsafe { SecCopyErrorMessageString(status, ptr::null_mut()) })
    else {
        return format!("OSStatus {status}");
    };
    // SAFETY: `text` is a live CFString.
    let length = unsafe { CFStringGetLength(text.0) };
    // SAFETY: a pure computation.
    let size = unsafe { CFStringGetMaximumSizeForEncoding(length, UTF8) } + 1;
    let mut buffer = vec![0u8; usize::try_from(size).unwrap_or(1).max(1)];
    // SAFETY: `buffer` holds `size` bytes, room for the string and its NUL.
    let copied = unsafe { CFStringGetCString(text.0, buffer.as_mut_ptr().cast(), size, UTF8) } != 0;
    if !copied {
        return format!("OSStatus {status}");
    }
    let end = buffer.iter().position(|&b| b == 0).unwrap_or(buffer.len());
    format!("{} ({status})", String::from_utf8_lossy(&buffer[..end]))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_signed_builds_requirement_compiles() {
        requirement(&super::super::macos_requirement("ABCDE12345")).unwrap();
        assert!(requirement("not a requirement (").is_err());
    }

    #[test]
    fn this_test_binary_does_not_satisfy_a_signed_builds_requirement() {
        let me = std::env::current_exe().unwrap();
        let requirement = super::super::macos_requirement("ABCDE12345");
        assert!(static_code_satisfies(&me, &requirement).is_err());
    }

    #[test]
    fn this_test_binarys_running_code_is_its_file_by_the_kernels_hash() {
        if cfg!(target_arch = "x86_64") {
            // The linker signs arm64 code only: an x86_64 test binary has no hash at all.
            return;
        }
        let me = std::env::current_exe().unwrap();
        let mut token: AuditToken = [0; 8];
        // A connected pair's peer token names this very process.
        let (a, _b) = std::os::unix::net::UnixStream::pair().unwrap();
        token.copy_from_slice(&peer_token(a.as_raw_fd()).unwrap());
        assert_eq!(token[PID], std::process::id());
        let running = kernel_cdhash(csops(), &token).expect("cargo's linker signs the test binary");
        assert_eq!(running.len(), CDHASH_LEN);
        assert_eq!(static_cdhash(&me).unwrap(), running);
        let guest = guest_of(&token).unwrap();
        let main = main_executable(&guest).unwrap();
        assert_eq!(
            std::fs::canonicalize(main).unwrap(),
            std::fs::canonicalize(&me).unwrap()
        );
    }

    /// A stand-in for `csops_audittoken` whose answer is that the code is no longer valid:
    /// its status lacks `CS_VALID`.
    unsafe extern "C" fn no_longer_valid(
        _pid: libc::pid_t,
        ops: u32,
        out: *mut c_void,
        _size: libc::size_t,
        _token: *mut AuditToken,
    ) -> c_int {
        if ops == CS_OPS_STATUS {
            // SAFETY: `kernel_cdhash` hands a u32 for the status.
            unsafe { out.cast::<u32>().write(0x0000_0002) };
        }
        0
    }

    /// One whose code is valid but has no hash, as an unsigned x86_64 build's.
    unsafe extern "C" fn no_hash(
        _pid: libc::pid_t,
        ops: u32,
        out: *mut c_void,
        _size: libc::size_t,
        _token: *mut AuditToken,
    ) -> c_int {
        if ops != CS_OPS_STATUS {
            return -1;
        }
        // SAFETY: as above.
        unsafe { out.cast::<u32>().write(CS_VALID) };
        0
    }

    #[test]
    fn code_the_kernel_no_longer_holds_valid_or_has_no_hash_for_is_refused() {
        let (a, _b) = std::os::unix::net::UnixStream::pair().unwrap();
        let token = peer_token(a.as_raw_fd()).unwrap();
        assert_eq!(
            kernel_cdhash(Some(no_longer_valid as Csops), &token),
            Err("its running code is no longer valid".to_owned())
        );
        let none = kernel_cdhash(Some(no_hash as Csops), &token).unwrap_err();
        assert!(none.contains("no code-directory hash"), "{none}");
    }

    #[test]
    fn without_csops_audittoken_the_unsigned_check_refuses_saying_why() {
        assert!(csops().is_some(), "this macOS has it");
        assert!(resolve(c"rlxd_no_such_symbol").is_none());
        let (a, _b) = std::os::unix::net::UnixStream::pair().unwrap();
        let token = peer_token(a.as_raw_fd()).unwrap();
        assert_eq!(kernel_cdhash(None, &token), Err(NO_CSOPS.to_owned()));
    }

    #[test]
    fn a_file_without_an_acl_allows_nothing_past_its_mode() {
        let me = std::env::current_exe().unwrap();
        assert_eq!(acl_allows(&me), Ok(false));
    }

    #[test]
    fn a_process_holding_the_connection_on_its_stdin_is_found() {
        use std::os::fd::OwnedFd;
        use std::os::unix::net::{UnixListener, UnixStream};
        use std::process::{Command, Stdio};

        let dir = std::env::temp_dir().join(format!("rlxd-stdio-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("s");
        let listener = UnixListener::bind(&path).unwrap();
        let client = UnixStream::connect(&path).unwrap();
        let (server, _) = listener.accept().unwrap();
        let mut lent = Command::new("/bin/sleep")
            .arg("10")
            .stdin(Stdio::from(OwnedFd::from(client.try_clone().unwrap())))
            .spawn()
            .unwrap();
        let mut other = Command::new("/bin/sleep")
            .arg("10")
            .stdin(Stdio::null())
            .spawn()
            .unwrap();
        let found = stdio_end(lent.id(), server.as_raw_fd());
        let not = stdio_end(other.id(), server.as_raw_fd());
        let _ = lent.kill();
        let _ = other.kill();
        let _ = lent.wait();
        let _ = other.wait();
        let _ = std::fs::remove_dir_all(&dir);
        assert_eq!(found, Ok(Some(0)));
        assert_eq!(not, Ok(None));
        assert_eq!(stdio_end(std::process::id(), server.as_raw_fd()), Ok(None));
    }

    #[test]
    fn an_unknown_status_still_reads() {
        assert!(!message(-67050).is_empty());
    }
}
