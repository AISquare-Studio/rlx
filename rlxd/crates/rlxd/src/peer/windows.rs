//! Windows: the pipe client's process, opened the moment the pipe connected and held for
//! the whole check, its creation time, its image, and, signed, the Authenticode signer of
//! the very file that image was mapped from; unsigned (#57), that file's owner and DACL,
//! and its folders' up to the install's top (`peer::policy`).
//!
//! **The file checked is the one the process runs.** The image's path is the one the
//! process was started from, which Windows keeps, so a same-user process could run an
//! unsigned file from the expected path, rename it away (a running image can be renamed)
//! and put the signed file there before the check. So rlxd:
//!
//! 1. opens the file at that path sharing reads only, so nothing renames, replaces or
//!    deletes it while rlxd holds it;
//! 2. reads, through the held process handle, the name of the file its main image is
//!    mapped from now (`K32GetMappedFileNameW` on the image base), opens that too, sharing
//!    reads only, and requires both to be one file (volume serial and file index);
//! 3. reads the mapped name again and requires it unchanged, so the image didn't move
//!    while it was opened;
//! 4. verifies the Authenticode signature of that held file (`WinVerifyTrust` with its
//!    handle), and requires the signer's full subject and issuer to be rlx's publisher's.
//!
//! **Revocation** is checked across the chain, the root excepted, from what Windows has
//! cached only, so a check never waits on the network. It hard-fails only on a revoked
//! certificate. When the status can't be known (offline, nothing cached), it is allowed
//! and logged: a soft fail.
//!
//! **What this can't see,** on top of the same-user limits in `peer`'s doc:
//! - **Process herpaderping:** a file rewritten after its image section was made, so the
//!   process runs code that is no longer in the file checked here;
//! - **DLL planting:** a DLL put beside a per-user install, which the signed app then
//!   loads into itself.
//!
//! **An elevated app is refused:** rlxd runs as the user, so it can't open an elevated
//! process for the reads this check needs, and the check fails closed.
#![allow(unsafe_code)]

use std::fmt;
use std::mem;
use std::os::windows::ffi::{OsStrExt, OsStringExt};
use std::os::windows::io::{AsRawHandle, BorrowedHandle, FromRawHandle, OwnedHandle};
use std::path::{Path, PathBuf};
use std::ptr;

use rlxd_client::windows::Sid;
use windows_sys::Win32::Foundation::{
    FILETIME, HANDLE, HLOCAL, HMODULE, INVALID_HANDLE_VALUE, LocalFree, STILL_ACTIVE,
};
use windows_sys::Win32::Security::Authorization::{
    ConvertSidToStringSidW, GetNamedSecurityInfoW, GetSecurityInfo, SE_FILE_OBJECT,
};
use windows_sys::Win32::Security::Cryptography::{
    CERT_X500_NAME_STR, CertNameToStrW, X509_ASN_ENCODING,
};
use windows_sys::Win32::Security::WinTrust::{
    WINTRUST_ACTION_GENERIC_VERIFY_V2, WINTRUST_DATA, WINTRUST_DATA_0, WINTRUST_FILE_INFO,
    WTD_CACHE_ONLY_URL_RETRIEVAL, WTD_CHOICE_FILE, WTD_REVOCATION_CHECK_CHAIN_EXCLUDE_ROOT,
    WTD_REVOKE_NONE, WTD_REVOKE_WHOLECHAIN, WTD_STATEACTION_CLOSE, WTD_STATEACTION_VERIFY,
    WTD_UI_NONE, WTHelperGetProvSignerFromChain, WTHelperProvDataFromStateData, WinVerifyTrust,
};
use windows_sys::Win32::Security::{
    ACCESS_ALLOWED_ACE, ACL, ACL_SIZE_INFORMATION, AclSizeInformation, DACL_SECURITY_INFORMATION,
    GetAce, GetAclInformation, OWNER_SECURITY_INFORMATION, PSECURITY_DESCRIPTOR, PSID,
};
use windows_sys::Win32::Storage::FileSystem::{
    CreateFileW, FILE_ATTRIBUTE_NORMAL, FILE_GENERIC_READ, FILE_ID_INFO, FILE_READ_ATTRIBUTES,
    FILE_SHARE_READ, FileIdInfo, GetFileInformationByHandleEx, OPEN_EXISTING,
};
use windows_sys::Win32::System::JobObjects::IsProcessInJob;
use windows_sys::Win32::System::Pipes::GetNamedPipeClientProcessId;
use windows_sys::Win32::System::ProcessStatus::{K32EnumProcessModules, K32GetMappedFileNameW};
use windows_sys::Win32::System::SystemInformation::GetSystemTimeAsFileTime;
use windows_sys::Win32::System::Threading::{
    GetExitCodeProcess, GetProcessTimes, OpenProcess, PROCESS_NAME_WIN32,
    PROCESS_QUERY_INFORMATION, PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_VM_READ,
    QueryFullProcessImageNameW,
};

use super::policy::{Ace, AceKind, Who, judge_windows};
use super::{CodeHash, Expected, Resolved, Trust, Verified};

/// The client of one pipe connection, pinned when it connected.
pub struct Peer {
    pid: Option<u32>,
    pinned: Result<Pinned, String>,
}

/// The client's process, held open, and when it and the connection began.
struct Pinned {
    process: OwnedHandle,
    created: u64,
    connected: u64,
}

/// Now, as a `FILETIME` count: 100 ns since 1601.
pub fn now() -> u64 {
    let mut time = FILETIME::default();
    // SAFETY: `time` is a live FILETIME to write.
    unsafe { GetSystemTimeAsFileTime(&mut time) };
    count(time)
}

fn count(time: FILETIME) -> u64 {
    (u64::from(time.dwHighDateTime) << 32) | u64::from(time.dwLowDateTime)
}

impl Peer {
    pub fn of_pipe(pipe: BorrowedHandle<'_>, connected: u64) -> Self {
        let mut pid = 0u32;
        // SAFETY: `pipe` is an open, connected pipe instance; `pid` is a live u32.
        if unsafe { GetNamedPipeClientProcessId(pipe.as_raw_handle() as HANDLE, &mut pid) } == 0 {
            let error = std::io::Error::last_os_error();
            return Self {
                pid: None,
                pinned: Err(format!("GetNamedPipeClientProcessId: {error}")),
            };
        }
        Self {
            pid: Some(pid),
            pinned: pin(pid, connected),
        }
    }

    /// The pipe's DACL admits only the user rlxd runs as (`listener`), so every client
    /// is that user's.
    pub fn same_user(&self) -> Result<(), String> {
        Ok(())
    }

    pub fn pid(&self) -> Option<u32> {
        self.pid
    }

    /// [`super::Peer::in_job`]: through the handle pinned when the pipe connected.
    pub fn in_job(&self, job: BorrowedHandle<'_>) -> bool {
        let Ok(pinned) = self.pinned.as_ref() else {
            return false;
        };
        if !created_before(pinned.created, pinned.connected) {
            return false;
        }
        let process = pinned.process.as_raw_handle() as HANDLE;
        let mut code = 0u32;
        // SAFETY: `process` is a process handle we hold open; `code` is a live u32.
        if unsafe { GetExitCodeProcess(process, &mut code) } == 0 || code != STILL_ACTIVE as u32 {
            return false;
        }
        let mut inside = 0;
        // SAFETY: both handles are open for this call; `inside` is a live BOOL.
        let asked = unsafe { IsProcessInJob(process, job.as_raw_handle() as HANDLE, &mut inside) };
        asked != 0 && inside != 0
    }

    pub fn image(&self) -> Option<String> {
        let pinned = self.pinned.as_ref().ok()?;
        let image = image_of(pinned.process.as_raw_handle() as HANDLE).ok()?;
        Some(image.display().to_string())
    }

    pub fn verify_identity(&self, expected: &Expected) -> Result<Verified, String> {
        let pinned = self.pinned.as_ref().map_err(Clone::clone)?;
        let pid = self.pid.unwrap_or_default();
        if !created_before(pinned.created, pinned.connected) {
            return Err(format!(
                "pid {pid} was created after the pipe connected: the pid was reused"
            ));
        }
        let process = pinned.process.as_raw_handle() as HANDLE;
        let mut code = 0u32;
        // SAFETY: `process` is a process handle we hold open; `code` is a live u32.
        if unsafe { GetExitCodeProcess(process, &mut code) } == 0 {
            return Err(format!(
                "pid {pid}: GetExitCodeProcess: {}",
                std::io::Error::last_os_error()
            ));
        }
        if code != STILL_ACTIVE as u32 {
            return Err(format!("pid {pid} has exited"));
        }
        let image = image_of(process).map_err(|e| format!("pid {pid}: {e}"))?;
        let install = expected
            .installs
            .iter()
            .find(|install| install.exe.as_ref().is_ok_and(|exe| same_path(exe, &image)));
        let Some(install) = install else {
            return Err(format!(
                "pid {pid} runs {}, which is not rlx's app at {}",
                image.display(),
                expected.install_names()
            ));
        };
        let file = held_image(process, &image).map_err(|e| format!("pid {pid}: {e}"))?;
        let Some((subject, issuer)) = expected.publisher.as_ref() else {
            let trust = unsigned(&file, &image, install).map_err(|e| format!("pid {pid}: {e}"))?;
            // An unsigned_user pairing pins the image file, read through the handle held
            // since the identity check: nobody writes, renames or replaces it meanwhile.
            let code = if trust == Trust::UnsignedUser {
                Some(image_hash(&file).map_err(|e| {
                    format!("pid {pid}: {} can't be read to hash: {e}", image.display())
                })?)
            } else {
                None
            };
            return Ok(Verified {
                trust,
                code,
                how: format!(
                    "GetNamedPipeClientProcessId: pid {pid}, held open since the connection, \
                     runs {}, unsigned ({}): the install's owner and DACL let only {} write it",
                    image.display(),
                    trust.name(),
                    if trust == Trust::UnsignedProtected {
                        "SYSTEM, Administrators and TrustedInstaller"
                    } else {
                        "the user, SYSTEM and Administrators"
                    }
                ),
            });
        };
        let signer = authenticode_signer(&file, &image).map_err(|e| {
            format!(
                "pid {pid}: {}'s signature does not verify: {e}",
                image.display()
            )
        })?;
        if signer.subject != *subject || signer.issuer != *issuer {
            return Err(format!(
                "pid {pid}: {} is signed by {:?}, issued by {:?}, not rlx's publisher",
                image.display(),
                signer.subject,
                signer.issuer
            ));
        }
        Ok(Verified {
            trust: Trust::Signed,
            code: None,
            how: format!(
                "GetNamedPipeClientProcessId: pid {pid}, held open since the connection, runs \
                 {}, signed by {:?}, issued by {:?}{}",
                image.display(),
                signer.subject,
                signer.issuer,
                if signer.revocation_known {
                    ""
                } else {
                    "; its revocation status is unknown (nothing cached), allowed"
                }
            ),
        })
    }
}

/// The SHA-256 of the file `file` is open on, read from its start through that handle.
fn image_hash(file: &OwnedHandle) -> std::io::Result<CodeHash> {
    use std::io::{Seek, SeekFrom};
    let mut reader = std::fs::File::from(file.try_clone()?);
    reader.seek(SeekFrom::Start(0))?;
    CodeHash::sha256_of(reader)
}

/// The unsigned check (#57) of `install`, whose executable `image` is held as `file`: its
/// owner and DACL, then its folder's and each above up to the install's top, must let
/// only those its class allows write them. The level it passes at, or why not.
fn unsigned(file: &OwnedHandle, image: &Path, install: &Resolved) -> Result<Trust, String> {
    let walk_from = install.walk_from.as_ref().map_err(Clone::clone)?;
    let user = Sid::current_user()
        .and_then(|sid| sid.to_string_form())
        .map_err(|e| format!("rlxd's own user can't be read: {e}"))?;
    let (owner, dacl) = security_of_handle(file, &user)
        .map_err(|e| format!("{}'s security can't be read: {e}", image.display()))?;
    judge_windows(
        &image.display().to_string(),
        &owner,
        dacl.as_deref(),
        install.class,
    )?;
    let lower = |path: &Path| PathBuf::from(path.to_string_lossy().to_lowercase());
    let resolve = |path: &Path| {
        std::fs::canonicalize(path)
            .map_err(|e| format!("{} can't be resolved: {e}", path.display()))
    };
    let (exe, top) = (resolve(image)?, resolve(walk_from)?);
    if !lower(&exe).starts_with(lower(&top)) {
        return Err(format!(
            "{} is not inside {}, where the install's walk starts",
            exe.display(),
            top.display()
        ));
    }
    let mut folder = exe.parent();
    while let Some(at) = folder {
        let (owner, dacl) = security_of_path(at, &user)
            .map_err(|e| format!("{}'s security can't be read: {e}", at.display()))?;
        judge_windows(
            &at.display().to_string(),
            &owner,
            dacl.as_deref(),
            install.class,
        )?;
        if lower(at) == lower(&top) {
            return Ok(install.class.trust());
        }
        folder = at.parent();
    }
    Err(format!("{} has no folder {}", exe.display(), top.display()))
}

/// The owner and DACL of the file `file` is open on (with `READ_CONTROL`).
fn security_of_handle(file: &OwnedHandle, user: &str) -> Result<(Who, Option<Vec<Ace>>), String> {
    let (mut owner, mut dacl, mut descriptor): (PSID, *mut ACL, PSECURITY_DESCRIPTOR) =
        (ptr::null_mut(), ptr::null_mut(), ptr::null_mut());
    // SAFETY: `file` is open; the call LocalAllocs `descriptor`, into which `owner` and
    // `dacl` point, freed in `security`.
    let status = unsafe {
        GetSecurityInfo(
            file.as_raw_handle() as HANDLE,
            SE_FILE_OBJECT,
            OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
            &mut owner,
            ptr::null_mut(),
            &mut dacl,
            ptr::null_mut(),
            &mut descriptor,
        )
    };
    // SAFETY: as the call left them.
    unsafe { security(status, owner, dacl, descriptor, user) }
}

/// The owner and DACL of the file or folder at `path`.
fn security_of_path(path: &Path, user: &str) -> Result<(Who, Option<Vec<Ace>>), String> {
    let name: Vec<u16> = path.as_os_str().encode_wide().chain([0]).collect();
    let (mut owner, mut dacl, mut descriptor): (PSID, *mut ACL, PSECURITY_DESCRIPTOR) =
        (ptr::null_mut(), ptr::null_mut(), ptr::null_mut());
    // SAFETY: `name` is NUL-terminated; as for `security_of_handle`.
    let status = unsafe {
        GetNamedSecurityInfoW(
            name.as_ptr(),
            SE_FILE_OBJECT,
            OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
            &mut owner,
            ptr::null_mut(),
            &mut dacl,
            ptr::null_mut(),
            &mut descriptor,
        )
    };
    // SAFETY: as the call left them.
    unsafe { security(status, owner, dacl, descriptor, user) }
}

/// What a `Get…SecurityInfo` call that returned `status` read, freeing its descriptor.
///
/// # Safety
///
/// `owner` and `dacl` must be null or point into `descriptor`, which must be null or the
/// call's LocalAlloc'ed descriptor.
unsafe fn security(
    status: u32,
    owner: PSID,
    dacl: *mut ACL,
    descriptor: PSECURITY_DESCRIPTOR,
    user: &str,
) -> Result<(Who, Option<Vec<Ace>>), String> {
    let read = if status != 0 {
        Err(std::io::Error::from_raw_os_error(status as i32).to_string())
    } else if owner.is_null() {
        Err("it has no owner".to_owned())
    } else {
        // SAFETY: the caller's promise: both point into the live descriptor.
        unsafe { sid_string(owner) }
            .and_then(|owner| Ok((Who::of(&owner, user), unsafe { aces(dacl, user) }?)))
    };
    if !descriptor.is_null() {
        // SAFETY: the descriptor was LocalAlloc'ed by the call, and is freed once.
        unsafe { LocalFree(descriptor as HLOCAL) };
    }
    read
}

/// The entries of `dacl`, or `None` for a null DACL, which lets everyone do anything.
///
/// # Safety
///
/// `dacl` must be null or point to a valid ACL.
unsafe fn aces(dacl: *mut ACL, user: &str) -> Result<Option<Vec<Ace>>, String> {
    /// `ACCESS_ALLOWED_ACE_TYPE`, `ACCESS_DENIED_ACE_TYPE` and `INHERIT_ONLY_ACE`.
    const ALLOWED: u8 = 0;
    const DENIED: u8 = 1;
    const INHERIT_ONLY: u8 = 0x08;
    if dacl.is_null() {
        return Ok(None);
    }
    let mut size = ACL_SIZE_INFORMATION::default();
    // SAFETY: `dacl` is valid, and `size` is the struct the class asks for.
    let read = unsafe {
        GetAclInformation(
            dacl,
            (&mut size as *mut ACL_SIZE_INFORMATION).cast(),
            mem::size_of::<ACL_SIZE_INFORMATION>() as u32,
            AclSizeInformation,
        )
    };
    if read == 0 {
        return Err(format!(
            "its DACL can't be read: {}",
            std::io::Error::last_os_error()
        ));
    }
    let mut entries = Vec::new();
    for index in 0..size.AceCount {
        let mut ace: *mut core::ffi::c_void = ptr::null_mut();
        // SAFETY: entry `index` exists, as the count says.
        if unsafe { GetAce(dacl, index, &mut ace) } == 0 || ace.is_null() {
            return Err(format!("its DACL's entry {index} can't be read"));
        }
        let ace = ace.cast::<ACCESS_ALLOWED_ACE>();
        // SAFETY: every entry starts with an ACE_HEADER; an allowed or denied one is laid
        // out as an ACCESS_ALLOWED_ACE, its SID starting at `SidStart`.
        let (kind, flags) = unsafe { ((*ace).Header.AceType, (*ace).Header.AceFlags) };
        let kind = match kind {
            ALLOWED => AceKind::Allow,
            DENIED => AceKind::Deny,
            other => AceKind::Other(other),
        };
        let (who, mask) = if matches!(kind, AceKind::Other(_)) {
            (Who::Other(String::new()), 0)
        } else {
            // SAFETY: as above.
            let sid = unsafe { sid_string(ptr::addr_of!((*ace).SidStart).cast_mut().cast()) }?;
            // SAFETY: as above.
            (Who::of(&sid, user), unsafe { (*ace).Mask })
        };
        entries.push(Ace {
            kind,
            who,
            mask,
            inherit_only: flags & INHERIT_ONLY != 0,
        });
    }
    Ok(Some(entries))
}

/// The SID at `sid` in its string form, such as `S-1-5-18`.
///
/// # Safety
///
/// `sid` must point to a valid SID.
unsafe fn sid_string(sid: PSID) -> Result<String, String> {
    let mut text: *mut u16 = ptr::null_mut();
    // SAFETY: the caller's promise; `text` receives a LocalAlloc'ed string.
    if unsafe { ConvertSidToStringSidW(sid, &mut text) } == 0 || text.is_null() {
        return Err(format!(
            "a SID can't be read: {}",
            std::io::Error::last_os_error()
        ));
    }
    // SAFETY: the call returned a NUL-terminated wide string at `text`.
    let length = (0..).take_while(|&i| unsafe { *text.add(i) } != 0).count();
    // SAFETY: `length` wide chars precede the NUL.
    let string = String::from_utf16_lossy(unsafe { std::slice::from_raw_parts(text, length) });
    // SAFETY: `text` was LocalAlloc'ed by the call, and is freed once.
    unsafe { LocalFree(text as HLOCAL) };
    Ok(string)
}

impl fmt::Display for Peer {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self.pid {
            Some(pid) => write!(f, "pid {pid}"),
            None => f.write_str("an unknown pid"),
        }
    }
}

/// Whether a process created at `created` can be the one that connected at
/// `connected`. A later creation means the pid now names another process.
pub(super) fn created_before(created: u64, connected: u64) -> bool {
    created <= connected
}

fn pin(pid: u32, connected: u64) -> Result<Pinned, String> {
    // Reading the image's mapped file name needs query and read rights beyond the
    // limited ones.
    let rights = PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_QUERY_INFORMATION | PROCESS_VM_READ;
    // SAFETY: the call takes any pid, and returns a new handle we then own, or null.
    let raw = unsafe { OpenProcess(rights, 0, pid) };
    if raw.is_null() {
        return Err(format!(
            "pid {pid}: OpenProcess: {}",
            std::io::Error::last_os_error()
        ));
    }
    // SAFETY: `raw` is a handle OpenProcess just gave us; nothing else owns it.
    let process = unsafe { OwnedHandle::from_raw_handle(raw as _) };
    let (mut created, mut exited, mut kernel, mut user) = (
        FILETIME::default(),
        FILETIME::default(),
        FILETIME::default(),
        FILETIME::default(),
    );
    // SAFETY: `process` is open with query rights; the four FILETIMEs are live.
    let read = unsafe {
        GetProcessTimes(
            process.as_raw_handle() as HANDLE,
            &mut created,
            &mut exited,
            &mut kernel,
            &mut user,
        )
    };
    if read == 0 {
        return Err(format!(
            "pid {pid}: GetProcessTimes: {}",
            std::io::Error::last_os_error()
        ));
    }
    Ok(Pinned {
        process,
        created: count(created),
        connected,
    })
}

/// The full path of the image the process was started from, through its handle.
fn image_of(process: HANDLE) -> Result<PathBuf, String> {
    let mut buffer = vec![0u16; 32_768];
    let mut length = buffer.len() as u32;
    // SAFETY: `process` is open with query rights; `buffer` holds `length` u16s.
    let read = unsafe {
        QueryFullProcessImageNameW(
            process,
            PROCESS_NAME_WIN32,
            buffer.as_mut_ptr(),
            &mut length,
        )
    };
    if read == 0 {
        return Err(format!(
            "QueryFullProcessImageNameW: {}",
            std::io::Error::last_os_error()
        ));
    }
    buffer.truncate(length as usize);
    Ok(PathBuf::from(std::ffi::OsString::from_wide(&buffer)))
}

/// The NT name (`\Device\…`) of the file the process's main image is mapped from now.
fn mapped_image_name(process: HANDLE) -> Result<Vec<u16>, String> {
    let mut module: HMODULE = ptr::null_mut();
    let mut needed = 0u32;
    // SAFETY: room for one module handle, the first: the main image.
    let listed = unsafe {
        K32EnumProcessModules(
            process,
            &mut module,
            mem::size_of::<HMODULE>() as u32,
            &mut needed,
        )
    };
    if listed == 0 || module.is_null() {
        return Err(format!(
            "its main image can't be found: {}",
            std::io::Error::last_os_error()
        ));
    }
    let mut buffer = vec![0u16; 32_768];
    // SAFETY: `module` is the image's base in that process; `buffer` holds its length.
    let length = unsafe {
        K32GetMappedFileNameW(
            process,
            module.cast_const(),
            buffer.as_mut_ptr(),
            buffer.len() as u32,
        )
    };
    if length == 0 {
        return Err(format!(
            "its image's file name can't be read: {}",
            std::io::Error::last_os_error()
        ));
    }
    buffer.truncate(length as usize);
    Ok(buffer)
}

/// Opens `path` for `access`, sharing reads only, so nobody renames, replaces or deletes
/// the file while it is held.
fn open_held(path: &[u16], access: u32) -> Result<OwnedHandle, String> {
    let name: Vec<u16> = path.iter().copied().chain([0]).collect();
    // SAFETY: `name` is NUL-terminated; the handle we get is closed by OwnedHandle.
    let raw = unsafe {
        CreateFileW(
            name.as_ptr(),
            access,
            FILE_SHARE_READ,
            ptr::null(),
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL,
            ptr::null_mut(),
        )
    };
    if raw == INVALID_HANDLE_VALUE {
        return Err(format!(
            "cannot open {}: {}",
            String::from_utf16_lossy(path),
            std::io::Error::last_os_error()
        ));
    }
    // SAFETY: `raw` is a handle CreateFileW just gave us; nothing else owns it.
    Ok(unsafe { OwnedHandle::from_raw_handle(raw as _) })
}

/// The file's 64-bit volume serial number and 128-bit file id (`FileIdInfo`, which ReFS
/// needs): which file it is.
fn identity(file: &OwnedHandle) -> Result<(u64, [u8; 16]), String> {
    let mut info = FILE_ID_INFO::default();
    // SAFETY: `file` is open; `info` is a live FILE_ID_INFO of the size given.
    let read = unsafe {
        GetFileInformationByHandleEx(
            file.as_raw_handle() as HANDLE,
            FileIdInfo,
            (&mut info as *mut FILE_ID_INFO).cast(),
            mem::size_of::<FILE_ID_INFO>() as u32,
        )
    };
    if read == 0 {
        return Err(format!(
            "GetFileInformationByHandleEx: {}",
            std::io::Error::last_os_error()
        ));
    }
    Ok((info.VolumeSerialNumber, info.FileId.Identifier))
}

/// The file at `image`, held, once it is shown to be the file `process`'s main image is
/// mapped from (see the module's doc).
fn held_image(process: HANDLE, image: &Path) -> Result<OwnedHandle, String> {
    let path: Vec<u16> = image.as_os_str().encode_wide().collect();
    let file = open_held(&path, FILE_GENERIC_READ)?;
    let mapped = mapped_image_name(process)?;
    let global: Vec<u16> = r"\\?\GLOBALROOT"
        .encode_utf16()
        .chain(mapped.iter().copied())
        .collect();
    let running = open_held(&global, FILE_READ_ATTRIBUTES)?;
    let moved = mapped_image_name(process)? != mapped;
    if moved || identity(&file)? != identity(&running)? {
        return Err(format!(
            "it runs {}, not the file now at {}: its image was moved or replaced",
            String::from_utf16_lossy(&mapped),
            image.display()
        ));
    }
    Ok(file)
}

fn same_path(a: &Path, b: &Path) -> bool {
    let canonical = |p: &Path| {
        std::fs::canonicalize(p)
            .unwrap_or_else(|_| p.to_path_buf())
            .to_string_lossy()
            .to_lowercase()
    };
    canonical(a) == canonical(b)
}

/// Who signed a file: the signer certificate's full subject and issuer, and whether its
/// revocation status was known.
struct Signer {
    subject: String,
    issuer: String,
    revocation_known: bool,
}

/// `WinVerifyTrust`'s answers when a certificate's revocation status can't be known:
/// `CERT_E_REVOCATION_FAILURE`, `CRYPT_E_NO_REVOCATION_CHECK` and
/// `CRYPT_E_REVOCATION_OFFLINE`. `CRYPT_E_REVOKED` is not among them.
const REVOCATION_UNKNOWN: [u32; 3] = [0x800B_010E, 0x8009_2012, 0x8009_2013];

/// Who signed `file` (whose path is `path`), once `WinVerifyTrust` has verified its
/// Authenticode signature to a trusted root. Revocation is checked across the chain, the
/// root excepted, from the cache; an unknown status is a soft fail (see the module's
/// doc), a revoked certificate a hard one.
fn authenticode_signer(file: &OwnedHandle, path: &Path) -> Result<Signer, String> {
    match verify_trust(file, path, true) {
        Err(status) if REVOCATION_UNKNOWN.contains(&(status as u32)) => {
            verify_trust(file, path, false).map_err(trust_error)
        }
        result => result.map_err(trust_error),
    }
}

fn trust_error(status: i32) -> String {
    format!(
        "WinVerifyTrust: {}",
        std::io::Error::from_raw_os_error(status)
    )
}

/// One `WinVerifyTrust` of `file`, checking revocation or not: the signer, or its status.
fn verify_trust(file: &OwnedHandle, path: &Path, revocation: bool) -> Result<Signer, i32> {
    let name: Vec<u16> = path.as_os_str().encode_wide().chain([0]).collect();
    let mut info = WINTRUST_FILE_INFO {
        cbStruct: mem::size_of::<WINTRUST_FILE_INFO>() as u32,
        pcwszFilePath: name.as_ptr(),
        hFile: file.as_raw_handle() as HANDLE,
        pgKnownSubject: ptr::null_mut(),
    };
    let (checks, flags) = if revocation {
        (
            WTD_REVOKE_WHOLECHAIN,
            WTD_REVOCATION_CHECK_CHAIN_EXCLUDE_ROOT | WTD_CACHE_ONLY_URL_RETRIEVAL,
        )
    } else {
        (WTD_REVOKE_NONE, WTD_CACHE_ONLY_URL_RETRIEVAL)
    };
    let mut data = WINTRUST_DATA {
        cbStruct: mem::size_of::<WINTRUST_DATA>() as u32,
        dwUIChoice: WTD_UI_NONE,
        fdwRevocationChecks: checks,
        dwProvFlags: flags,
        dwUnionChoice: WTD_CHOICE_FILE,
        Anonymous: WINTRUST_DATA_0 { pFile: &mut info },
        dwStateAction: WTD_STATEACTION_VERIFY,
        ..Default::default()
    };
    let mut action = WINTRUST_ACTION_GENERIC_VERIFY_V2;
    // SAFETY: `data` and `info` are live and filled as WinVerifyTrust expects; the state
    // it opens is closed below, whatever the result.
    let status = unsafe {
        WinVerifyTrust(
            INVALID_HANDLE_VALUE as _,
            &mut action,
            (&mut data as *mut WINTRUST_DATA).cast(),
        )
    };
    let signer = if status == 0 {
        // SAFETY: the state is open after a successful verify.
        unsafe { signer_names(data.hWVTStateData) }.map(|(subject, issuer)| Signer {
            subject,
            issuer,
            revocation_known: revocation,
        })
    } else {
        Err(status)
    };
    data.dwStateAction = WTD_STATEACTION_CLOSE;
    // SAFETY: closes the state the verify opened.
    unsafe {
        WinVerifyTrust(
            INVALID_HANDLE_VALUE as _,
            &mut action,
            (&mut data as *mut WINTRUST_DATA).cast(),
        )
    };
    signer
}

/// `name`, an encoded X.500 name, as `CertNameToStrW` writes it (`CERT_X500_NAME_STR`).
fn name_string(name: &windows_sys::Win32::Security::Cryptography::CRYPT_INTEGER_BLOB) -> String {
    let mut buffer = vec![0u16; 2048];
    // SAFETY: `name` is live; `buffer` holds its length in u16s.
    let length = unsafe {
        CertNameToStrW(
            X509_ASN_ENCODING,
            name,
            CERT_X500_NAME_STR,
            buffer.as_mut_ptr(),
            buffer.len() as u32,
        )
    };
    let end = (length as usize).saturating_sub(1).min(buffer.len());
    String::from_utf16_lossy(&buffer[..end])
}

/// # Safety
///
/// `state` must be the open state of a successful `WinVerifyTrust`.
unsafe fn signer_names(state: HANDLE) -> Result<(String, String), i32> {
    /// `TRUST_E_NOSIGNATURE`, for a signer that can't be read.
    const NO_SIGNER: i32 = 0x800B_0100_u32 as i32;
    // SAFETY: the caller's promise.
    let provider = unsafe { WTHelperProvDataFromStateData(state) };
    if provider.is_null() {
        return Err(NO_SIGNER);
    }
    // SAFETY: `provider` is live while the state is open.
    let signer = unsafe { WTHelperGetProvSignerFromChain(provider, 0, 0, 0) };
    // SAFETY: `signer`, when not null, is live while the state is open.
    if signer.is_null() || unsafe { (*signer).csCertChain == 0 || (*signer).pasCertChain.is_null() }
    {
        return Err(NO_SIGNER);
    }
    // SAFETY: the chain holds at least one certificate; the first is the signer's.
    let certificate = unsafe { (*(*signer).pasCertChain).pCert };
    // SAFETY: `certificate`, when not null, is live while the state is open.
    if certificate.is_null() || unsafe { (*certificate).pCertInfo.is_null() } {
        return Err(NO_SIGNER);
    }
    // SAFETY: the certificate's info is live while the state is open.
    let info = unsafe { &*(*certificate).pCertInfo };
    Ok((name_string(&info.Subject), name_string(&info.Issuer)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_process_created_after_the_connection_is_a_reused_pid() {
        assert!(created_before(100, 100));
        assert!(created_before(99, 100));
        assert!(!created_before(101, 100));
    }

    #[test]
    fn a_file_in_a_users_own_folder_walks_as_a_user_install() {
        // In the temporary folder, which only the user, SYSTEM and Administrators may write.
        let dir = std::env::temp_dir().join(format!("rlxd-walk-{}", std::process::id()));
        let folder = dir.join("rlx");
        std::fs::create_dir_all(&folder).unwrap();
        let exe = folder.join("rlxapp.exe");
        std::fs::copy(std::env::current_exe().unwrap(), &exe).unwrap();
        let path: Vec<u16> = exe.as_os_str().encode_wide().collect();
        let file = open_held(&path, FILE_GENERIC_READ).unwrap();
        let install = |class| Resolved {
            exe: Ok(exe.clone()),
            walk_from: Ok(folder.clone()),
            class,
        };
        let user = unsigned(&file, &exe, &install(super::super::Class::User));
        let protected = unsigned(&file, &exe, &install(super::super::Class::Protected));
        drop(file);
        let _ = std::fs::remove_dir_all(&dir);
        assert_eq!(user, Ok(Trust::UnsignedUser));
        // The user (or, elevated, Administrators) owns it, and the user may write it.
        assert!(protected.is_err());
    }

    #[test]
    fn a_process_of_this_test_is_pinned_and_its_image_read() {
        let pinned = pin(std::process::id(), now()).unwrap();
        assert!(created_before(pinned.created, pinned.connected));
        let process = pinned.process.as_raw_handle() as HANDLE;
        let image = image_of(process).unwrap();
        assert!(same_path(&image, &std::env::current_exe().unwrap()));
        held_image(process, &image).expect("this test's own image is the one it runs");
    }
}
