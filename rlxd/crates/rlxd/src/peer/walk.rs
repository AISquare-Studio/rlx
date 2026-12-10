//! macOS and Linux: an unsigned install's walk (#57), reading each file and folder's owner,
//! mode and ACL for `peer::policy`'s rules.
#![allow(unsafe_code)]

use std::fs;
use std::os::unix::fs::{FileTypeExt, MetadataExt};
use std::path::Path;

use super::Class;
use super::policy::{UnixEntry, judge_unix};

/// Whether the install whose executable is `exe` may be of `class`: `exe`, its folder and
/// every folder up to `walk_from`, both resolved first. The first that fails refuses, and
/// so does any that can't be read.
pub(crate) fn walk(exe: &Path, walk_from: &Path, class: Class) -> Result<(), String> {
    let exe =
        fs::canonicalize(exe).map_err(|e| format!("{} can't be resolved: {e}", exe.display()))?;
    let top = fs::canonicalize(walk_from)
        .map_err(|e| format!("{} can't be resolved: {e}", walk_from.display()))?;
    if !exe.starts_with(&top) {
        return Err(format!(
            "{} is not inside {}, where the install's walk starts",
            exe.display(),
            top.display()
        ));
    }
    // SAFETY: geteuid cannot fail.
    let me = unsafe { libc::geteuid() };
    let mut at = exe.as_path();
    loop {
        let entry = entry_of(at)?;
        judge_unix(&at.display().to_string(), &entry, class, me)?;
        if at == top {
            return Ok(());
        }
        at = at
            .parent()
            .ok_or_else(|| format!("{} has no folder above it", at.display()))?;
    }
}

/// What `lstat` and the ACL say of `path`.
fn entry_of(path: &Path) -> Result<UnixEntry, String> {
    let metadata =
        fs::symlink_metadata(path).map_err(|e| format!("{} can't be read: {e}", path.display()))?;
    let kind = metadata.file_type();
    if kind.is_block_device() || kind.is_char_device() || kind.is_fifo() || kind.is_socket() {
        return Err(format!("{} is not a file or a folder", path.display()));
    }
    Ok(UnixEntry {
        uid: metadata.uid(),
        mode: metadata.mode(),
        acl_allows: super::os::acl_allows(path)?,
        symlink: kind.is_symlink(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    /// A user install in a temporary folder: `<dir>/rlx.app/Contents/MacOS/rlxapp`.
    fn install(name: &str) -> (std::path::PathBuf, std::path::PathBuf) {
        let dir = std::env::temp_dir().join(format!("rlxd-walk-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        let bundle = dir.join("rlx.app");
        let macos = bundle.join("Contents").join("MacOS");
        fs::create_dir_all(&macos).unwrap();
        let exe = macos.join("rlxapp");
        fs::write(&exe, b"#!/bin/sh\n").unwrap();
        for path in [&bundle, &bundle.join("Contents"), &macos] {
            fs::set_permissions(path, fs::Permissions::from_mode(0o755)).unwrap();
        }
        fs::set_permissions(&exe, fs::Permissions::from_mode(0o755)).unwrap();
        (exe, bundle)
    }

    #[test]
    fn a_users_own_install_walks_as_a_user_install_and_never_as_a_protected_one() {
        let (exe, bundle) = install("own");
        let user = walk(&exe, &bundle, Class::User);
        let protected = walk(&exe, &bundle, Class::Protected);
        let _ = fs::remove_dir_all(bundle.parent().unwrap());
        assert_eq!(user, Ok(()));
        assert!(protected.unwrap_err().contains("not root"));
    }

    #[test]
    fn a_writable_folder_or_executable_refuses_and_says_which() {
        let (exe, bundle) = install("writable");
        let contents = bundle.join("Contents");
        fs::set_permissions(&contents, fs::Permissions::from_mode(0o775)).unwrap();
        let folder = walk(&exe, &bundle, Class::User);
        fs::set_permissions(&contents, fs::Permissions::from_mode(0o755)).unwrap();
        fs::set_permissions(&exe, fs::Permissions::from_mode(0o757)).unwrap();
        let file = walk(&exe, &bundle, Class::User);
        fs::set_permissions(&exe, fs::Permissions::from_mode(0o755)).unwrap();
        // The walk's top too: the bundle itself.
        fs::set_permissions(&bundle, fs::Permissions::from_mode(0o775)).unwrap();
        let top = walk(&exe, &bundle, Class::User);
        let _ = fs::remove_dir_all(bundle.parent().unwrap());
        let folder = folder.unwrap_err();
        assert!(folder.contains("Contents is writable"), "{folder}");
        assert!(file.unwrap_err().contains("rlxapp is writable"));
        assert!(top.unwrap_err().contains("rlx.app is writable"));
    }

    #[test]
    fn a_missing_executable_or_one_outside_the_install_refuses() {
        let (exe, bundle) = install("missing");
        let elsewhere = bundle.parent().unwrap().join("elsewhere");
        fs::create_dir_all(&elsewhere).unwrap();
        let outside = walk(&exe, &elsewhere, Class::User);
        let unresolved = walk(&exe, &bundle.join("no-such-folder"), Class::User);
        fs::remove_file(&exe).unwrap();
        let missing = walk(&exe, &bundle, Class::User);
        let _ = fs::remove_dir_all(bundle.parent().unwrap());
        assert!(outside.unwrap_err().contains("is not inside"));
        assert!(unresolved.unwrap_err().contains("can't be resolved"));
        assert!(missing.unwrap_err().contains("can't be resolved"));
    }
}
