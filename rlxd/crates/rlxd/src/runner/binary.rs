//! The exact Claude Code binary a run executed (task #58; the hub's condition (2), "cover
//! the build that actually ran"; the manager's ruling on #5848). At each spawn rlxd records
//! the SHA-256 of the file it runs, and `space.erase` counts a start as proven only when that
//! hash is a build [`super::erase_layouts`]'s evidence read for the version the start's
//! init named. It closes every way a build can arrive (npm, the native installer, its app
//! bundle, a mirror an updater used under another config directory): only the bytes count.
//!
//! The file is the program the start resolves to, its links followed. Hashing a ~400 MB
//! build is paid once per file: the hash is kept, keyed by the file's identity (its path,
//! device, inode, size and modification time), and a start whose file has not changed
//! since reuses it. It is hashed off the async runtime, and the identity is read again once
//! the process is spawned: a file replaced meanwhile records no hash, so proves nothing.

use std::collections::HashMap;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::SystemTime;

use sha2::{Digest, Sha256};

/// A file's identity: what, unchanged, means its bytes are too. Its change time is in it,
/// which no owner can set and every write or `utimes` moves (#5867): a rewrite in place,
/// at the same size, with its modification time put back, is another identity.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct Identity {
    path: PathBuf,
    device: u64,
    file: u128,
    len: u64,
    modified: Option<SystemTime>,
    changed: i128,
}

/// The identity of the file `program` resolves to, or `None` when it can't be read, or
/// on a system where its change time can't be: no hash is kept then.
pub fn identity(program: &Path) -> Option<Identity> {
    let path = std::fs::canonicalize(program).ok()?;
    let metadata = std::fs::metadata(&path).ok()?;
    if !metadata.is_file() {
        return None;
    }
    let (device, file, changed) = system_identity(&path, &metadata)?;
    Some(Identity {
        path,
        device,
        file,
        len: metadata.len(),
        modified: metadata.modified().ok(),
        changed,
    })
}

/// The device, file number and change time (`st_ctime`, to the nanosecond).
#[cfg(unix)]
fn system_identity(_path: &Path, metadata: &std::fs::Metadata) -> Option<(u64, u128, i128)> {
    use std::os::unix::fs::MetadataExt;
    let changed = i128::from(metadata.ctime()) * 1_000_000_000 + i128::from(metadata.ctime_nsec());
    Some((metadata.dev(), u128::from(metadata.ino()), changed))
}

/// The volume's serial number, the file's 128-bit id and its `ChangeTime`, from the file
/// opened.
#[cfg(windows)]
fn system_identity(path: &Path, _metadata: &std::fs::Metadata) -> Option<(u64, u128, i128)> {
    windows::identity(path)
}

#[cfg(not(any(unix, windows)))]
fn system_identity(_path: &Path, _metadata: &std::fs::Metadata) -> Option<(u64, u128, i128)> {
    None
}

#[cfg(windows)]
mod windows {
    //! Reads a file's id and change time: the FFI calls are the module's only unsafe code.
    #![allow(unsafe_code)]

    use std::os::windows::io::AsRawHandle;
    use std::path::Path;

    use windows_sys::Win32::Storage::FileSystem::{
        FILE_BASIC_INFO, FILE_ID_INFO, FileBasicInfo, FileIdInfo, GetFileInformationByHandleEx,
    };

    pub fn identity(path: &Path) -> Option<(u64, u128, i128)> {
        let file = std::fs::File::open(path).ok()?;
        let handle = file.as_raw_handle();
        // SAFETY: both structs are plain data, zeroed then filled by the calls, which write
        // at most the sizes given; the handle is the open file's, alive through both.
        let (basic, id) = unsafe {
            let mut basic: FILE_BASIC_INFO = std::mem::zeroed();
            let mut id: FILE_ID_INFO = std::mem::zeroed();
            let got_basic = GetFileInformationByHandleEx(
                handle,
                FileBasicInfo,
                (&raw mut basic).cast(),
                u32::try_from(std::mem::size_of::<FILE_BASIC_INFO>()).ok()?,
            );
            let got_id = GetFileInformationByHandleEx(
                handle,
                FileIdInfo,
                (&raw mut id).cast(),
                u32::try_from(std::mem::size_of::<FILE_ID_INFO>()).ok()?,
            );
            if got_basic == 0 || got_id == 0 {
                return None;
            }
            (basic, id)
        };
        Some((
            id.VolumeSerialNumber,
            u128::from_le_bytes(id.FileId.Identifier),
            i128::from(basic.ChangeTime),
        ))
    }
}

/// The hashes of the binaries runs have executed, by identity.
#[derive(Debug, Default)]
pub struct Hashes {
    known: Mutex<HashMap<Identity, String>>,
}

impl Hashes {
    /// The identity and SHA-256 of the file `program` resolves to: from the cache when that
    /// file is unchanged, else read whole now. `None` when it can't be read, or changed
    /// while it was. Blocking: call it off the async runtime.
    pub fn of(&self, program: &Path) -> Option<(Identity, String)> {
        let before = identity(program)?;
        if let Some(hash) = self.known().get(&before) {
            return Some((before, hash.clone()));
        }
        let hash = sha256_file(&before.path).ok()?;
        if identity(program).as_ref() != Some(&before) {
            return None;
        }
        self.known().insert(before.clone(), hash.clone());
        Some((before, hash))
    }

    fn known(&self) -> std::sync::MutexGuard<'_, HashMap<Identity, String>> {
        self.known
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
    }
}

/// The SHA-256 of the file at `path`, lowercase hex.
pub fn sha256_file(path: &Path) -> std::io::Result<String> {
    let mut file = std::fs::File::open(path)?;
    let mut hasher = Sha256::new();
    let mut buffer = vec![0u8; 1 << 20];
    loop {
        let read = file.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
    }
    Ok(hasher
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Dir(PathBuf);

    impl Dir {
        /// A folder of its own: a count, not the clock, tells two apart (#5867).
        fn new() -> Self {
            use std::sync::atomic::{AtomicU64, Ordering};
            static NEXT: AtomicU64 = AtomicU64::new(0);
            let dir = std::env::temp_dir().join(format!(
                "rlxd-binary-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            let _ = std::fs::remove_dir_all(&dir);
            std::fs::create_dir_all(&dir).unwrap();
            Self(dir)
        }
    }

    impl Drop for Dir {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn a_files_hash_is_its_sha256_and_a_changed_file_is_hashed_again() {
        let dir = Dir::new();
        let file = dir.0.join("claude");
        std::fs::write(&file, b"abc").unwrap();
        let hashes = Hashes::default();
        let (first, hash) = hashes.of(&file).unwrap();
        assert_eq!(
            hash,
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        assert_eq!(hashes.of(&file).unwrap().1, hash, "the cache");
        // Another build in its place: another identity, another hash.
        std::fs::remove_file(&file).unwrap();
        std::fs::write(&file, b"abcd").unwrap();
        let (second, again) = hashes.of(&file).unwrap();
        assert_ne!(first, second);
        assert_eq!(
            again,
            "88d4266fd4e6338d13b845fcf289579d209c897823b9217da3e161936f031589"
        );
    }

    #[test]
    fn a_rewrite_in_place_with_its_time_put_back_is_hashed_again() {
        // The tester's case (#5867): the same file, the same size, its modification time
        // set back; only the change time tells.
        let dir = Dir::new();
        let file = dir.0.join("claude");
        std::fs::write(&file, b"abc").unwrap();
        let hashes = Hashes::default();
        let (_, first) = hashes.of(&file).unwrap();
        let modified = std::fs::metadata(&file).unwrap().modified().unwrap();
        std::thread::sleep(std::time::Duration::from_millis(20));
        {
            use std::io::Write;
            let mut open = std::fs::OpenOptions::new().write(true).open(&file).unwrap();
            open.write_all(b"abd").unwrap();
            open.set_modified(modified).unwrap();
        }
        assert_eq!(
            std::fs::metadata(&file).unwrap().modified().unwrap(),
            modified
        );
        let (_, second) = hashes.of(&file).unwrap();
        assert_ne!(second, first, "the cache served the old bytes' hash");
        assert_eq!(second, sha256_file(&file).unwrap());
    }

    #[test]
    fn a_link_is_followed_to_the_file_it_names() {
        let dir = Dir::new();
        let file = dir.0.join("claude-2.1.332");
        std::fs::write(&file, b"abc").unwrap();
        let link = dir.0.join("claude");
        #[cfg(unix)]
        std::os::unix::fs::symlink(&file, &link).unwrap();
        #[cfg(not(unix))]
        std::fs::hard_link(&file, &link).unwrap();
        let hashes = Hashes::default();
        assert_eq!(hashes.of(&link).unwrap().1, hashes.of(&file).unwrap().1);
    }

    #[test]
    fn a_missing_file_or_a_folder_has_no_hash() {
        let dir = Dir::new();
        let hashes = Hashes::default();
        assert!(hashes.of(&dir.0.join("gone")).is_none());
        assert!(hashes.of(&dir.0).is_none());
    }
}
