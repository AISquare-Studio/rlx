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

/// A file's identity: what, unchanged, means its bytes are too.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct Identity {
    path: PathBuf,
    device: u64,
    inode: u64,
    len: u64,
    modified: Option<SystemTime>,
}

/// The identity of the file `program` resolves to, or `None` when it can't be read.
pub fn identity(program: &Path) -> Option<Identity> {
    let path = std::fs::canonicalize(program).ok()?;
    let metadata = std::fs::metadata(&path).ok()?;
    if !metadata.is_file() {
        return None;
    }
    #[cfg(unix)]
    let (device, inode) = {
        use std::os::unix::fs::MetadataExt;
        (metadata.dev(), metadata.ino())
    };
    #[cfg(not(unix))]
    let (device, inode) = (0, 0);
    Some(Identity {
        path,
        device,
        inode,
        len: metadata.len(),
        modified: metadata.modified().ok(),
    })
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
        fn new() -> Self {
            let dir = std::env::temp_dir().join(format!(
                "rlxd-binary-{}-{}",
                std::process::id(),
                SystemTime::now()
                    .duration_since(SystemTime::UNIX_EPOCH)
                    .unwrap()
                    .as_nanos()
            ));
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
