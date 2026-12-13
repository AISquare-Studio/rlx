//! Windows: what a process that starts a detached rlxd must do first, the console an rlxd
//! started at login lets go of, and a rename that is on disk when it returns.
#![allow(unsafe_code)]

use std::io;
use std::os::windows::ffi::OsStrExt;
use std::os::windows::io::AsRawHandle;
use std::path::Path;

use windows_sys::Win32::Foundation::{HANDLE, HANDLE_FLAG_INHERIT, SetHandleInformation};
use windows_sys::Win32::Storage::FileSystem::{
    MOVEFILE_REPLACE_EXISTING, MOVEFILE_WRITE_THROUGH, MoveFileExW,
};
use windows_sys::Win32::System::Console::{FreeConsole, GetConsoleProcessList};

/// Stops this process's stdin, stdout and stderr from being inherited by the processes it
/// starts. `CreateProcess` passes every inheritable handle on, whatever the child's own
/// stdio is, so a detached rlxd would otherwise hold the pipe a caller reads this
/// process's output from, and `rlxd serve --detach | jq` would wait for rlxd to exit.
pub fn keep_std_handles_from_children() {
    let handles = [
        io::stdin().as_raw_handle(),
        io::stdout().as_raw_handle(),
        io::stderr().as_raw_handle(),
    ];
    for handle in handles {
        if !handle.is_null() {
            // SAFETY: the handle is this process's own std handle; a stale or invalid one
            // makes the call fail, which changes nothing.
            unsafe { SetHandleInformation(handle as HANDLE, HANDLE_FLAG_INHERIT, 0) };
        }
    }
}

/// Lets go of the console this process is alone on, which closes its window, and whether it
/// did: the one Task Scheduler opens for an rlxd started at login, a console program. One
/// shared with a shell, as a person's `rlxd serve --at-login` is, stays.
pub fn leave_own_console() -> bool {
    let mut attached = [0u32; 2];
    // SAFETY: the buffer holds the two ids the call is told it may write.
    let count = unsafe { GetConsoleProcessList(attached.as_mut_ptr(), 2) };
    // SAFETY: it takes nothing, and fails where there is no console.
    count == 1 && unsafe { FreeConsole() } != 0
}

/// Renames `from` over `to`, and returns once the rename is on disk
/// (`MOVEFILE_WRITE_THROUGH`), as POSIX's rename and an fsync of the folder would.
pub fn replace_durably(from: &Path, to: &Path) -> io::Result<()> {
    let wide = |path: &Path| -> Vec<u16> { path.as_os_str().encode_wide().chain([0]).collect() };
    let (from, to) = (wide(from), wide(to));
    // SAFETY: both are NUL-terminated UTF-16 paths that outlive the call.
    let moved = unsafe {
        MoveFileExW(
            from.as_ptr(),
            to.as_ptr(),
            MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH,
        )
    };
    if moved == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}
