//! What an unsigned install's files and folders may be (#57), as pure rules over the facts
//! each OS gives: who owns each one and who may write it. Built on every OS, so each rule
//! is tested on every OS, the Windows ones included; `peer::walk` and `peer::windows`
//! read the facts.
//!
//! A level is given only once every file and folder of the walk passes; the first that
//! fails refuses, saying why.
// Each OS reads half of these, and the tests run both halves on every OS.
#![cfg_attr(not(test), allow(dead_code))]

use super::Class;

/// One file or folder of an install on macOS or Linux, as `lstat` and its ACL describe it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct UnixEntry {
    /// Its owner.
    pub uid: u32,
    /// Its mode bits.
    pub mode: u32,
    /// Whether an access-control entry lets someone more than its mode does: on macOS any
    /// `allow` entry, on Linux a named user's or group's entry with write.
    pub acl_allows: bool,
    /// Whether it is a symbolic link, which a resolved path never holds.
    pub symlink: bool,
}

/// Whether `entry`, at `path`, may be part of an install of `class`, for rlxd running as
/// uid `me`.
///
/// - Protected: owned by root, so the user can't write it.
/// - User: owned by root or the user.
///
/// Either way neither its group nor others may write it, and no ACL entry may let anyone
/// do more than its mode says.
pub(crate) fn judge_unix(
    path: &str,
    entry: &UnixEntry,
    class: Class,
    me: u32,
) -> Result<(), String> {
    if entry.symlink {
        return Err(format!("{path} is a symbolic link"));
    }
    let owner_ok = match class {
        Class::Protected => entry.uid == 0,
        Class::User => entry.uid == 0 || entry.uid == me,
    };
    if !owner_ok {
        let allowed = match class {
            Class::Protected => "root, as a protected install must be".to_owned(),
            Class::User => format!("root or rlxd's user (uid {me})"),
        };
        return Err(format!(
            "{path} is owned by uid {}, not {allowed}",
            entry.uid
        ));
    }
    if entry.mode & 0o022 != 0 {
        return Err(format!(
            "{path} is writable by its group or by others (mode {:o})",
            entry.mode & 0o7777
        ));
    }
    if entry.acl_allows {
        return Err(format!(
            "{path} has an access-control entry that lets someone write it"
        ));
    }
    Ok(())
}

/// Who a Windows owner or access entry names, as the unsigned rules tell them apart.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) enum Who {
    /// The user rlxd runs as.
    User,
    /// `NT AUTHORITY\SYSTEM`, S-1-5-18.
    System,
    /// `BUILTIN\Administrators`, S-1-5-32-544.
    Administrators,
    /// `NT SERVICE\TrustedInstaller`.
    TrustedInstaller,
    /// Anyone else, by their SID's string form.
    Other(String),
}

impl Who {
    /// `SYSTEM`'s SID.
    pub const SYSTEM: &str = "S-1-5-18";
    /// The Administrators group's SID.
    pub const ADMINISTRATORS: &str = "S-1-5-32-544";
    /// `NT SERVICE\TrustedInstaller`'s SID.
    pub const TRUSTED_INSTALLER: &str =
        "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464";

    /// Who the SID `sid` (string form) is, for rlxd running as the user `user`.
    pub fn of(sid: &str, user: &str) -> Self {
        match sid {
            _ if sid.eq_ignore_ascii_case(user) => Self::User,
            Self::SYSTEM => Self::System,
            Self::ADMINISTRATORS => Self::Administrators,
            Self::TRUSTED_INSTALLER => Self::TrustedInstaller,
            other => Self::Other(other.to_owned()),
        }
    }

    /// Whether this one may write a file or folder of an install of `class`.
    fn may_write(&self, class: Class) -> bool {
        match class {
            Class::Protected => matches!(
                self,
                Self::System | Self::Administrators | Self::TrustedInstaller
            ),
            Class::User => matches!(self, Self::User | Self::System | Self::Administrators),
        }
    }
}

impl std::fmt::Display for Who {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::User => f.write_str("rlxd's user"),
            Self::System => f.write_str("SYSTEM"),
            Self::Administrators => f.write_str("Administrators"),
            Self::TrustedInstaller => f.write_str("TrustedInstaller"),
            Self::Other(sid) => f.write_str(sid),
        }
    }
}

/// What a Windows access entry does.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum AceKind {
    /// `ACCESS_ALLOWED_ACE_TYPE`.
    Allow,
    /// `ACCESS_DENIED_ACE_TYPE`: it can only take rights away.
    Deny,
    /// Any other type, which these rules can't read.
    Other(u8),
}

/// One entry of a Windows DACL.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct Ace {
    /// What it does.
    pub kind: AceKind,
    /// Whom it names.
    pub who: Who,
    /// The rights it grants or denies.
    pub mask: u32,
    /// `INHERIT_ONLY_ACE`: it applies to the folder's children, not to the folder.
    pub inherit_only: bool,
}

/// The rights that let someone change a file or folder, or what it holds: write data (add
/// file), append (add subfolder), write extended attributes, delete a child, write
/// attributes, delete, write the DACL, take ownership, and the generic write and all.
pub(crate) const WRITE_RIGHTS: u32 = 0x0000_0002
    | 0x0000_0004
    | 0x0000_0010
    | 0x0000_0040
    | 0x0000_0100
    | 0x0001_0000
    | 0x0004_0000
    | 0x0008_0000
    | 0x4000_0000
    | 0x1000_0000;

/// Whether a Windows file or folder at `path`, owned by `owner` with the DACL `dacl`
/// (`None`: it has none, so everyone may do anything), may be part of an install of
/// `class`.
///
/// - Protected: owned by SYSTEM, Administrators or TrustedInstaller, and only they may
///   write it: not the user, Users, Authenticated Users or Everyone.
/// - User: owned by the user, SYSTEM or Administrators, and only they may write it.
///
/// An owner can always rewrite the DACL, so the owner must be one who may write. An entry
/// of a type these rules can't read refuses.
pub(crate) fn judge_windows(
    path: &str,
    owner: &Who,
    dacl: Option<&[Ace]>,
    class: Class,
) -> Result<(), String> {
    if !owner.may_write(class) {
        return Err(format!(
            "{path} is owned by {owner}, which a {} install may not be",
            class.name()
        ));
    }
    let Some(dacl) = dacl else {
        return Err(format!("{path} has no DACL, so anyone may write it"));
    };
    for ace in dacl {
        if ace.inherit_only {
            continue;
        }
        match ace.kind {
            AceKind::Deny => continue,
            AceKind::Other(kind) => {
                return Err(format!(
                    "{path} has an access entry of type {kind}, which rlxd can't read"
                ));
            }
            AceKind::Allow => {}
        }
        if ace.mask & WRITE_RIGHTS != 0 && !ace.who.may_write(class) {
            return Err(format!(
                "{path} lets {} write it, which a {} install may not",
                ace.who,
                class.name()
            ));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    const ME: u32 = 501;

    fn entry(uid: u32, mode: u32) -> UnixEntry {
        UnixEntry {
            uid,
            mode,
            acl_allows: false,
            symlink: false,
        }
    }

    #[test]
    fn a_protected_unix_install_is_roots_and_nobody_elses_to_write() {
        let p = Class::Protected;
        assert_eq!(
            judge_unix("/usr/bin/rlxapp", &entry(0, 0o100_755), p, ME),
            Ok(())
        );
        let user = judge_unix("/usr/bin/rlxapp", &entry(ME, 0o100_755), p, ME).unwrap_err();
        assert!(user.contains("owned by uid 501, not root"), "{user}");
        // A foreign owner, which a test can't make without root.
        assert!(judge_unix("/usr/bin/rlxapp", &entry(1002, 0o100_755), p, ME).is_err());
        assert!(
            judge_unix("/usr", &entry(0, 0o40_775), p, ME).is_err(),
            "group write"
        );
        assert!(
            judge_unix("/usr", &entry(0, 0o40_757), p, ME).is_err(),
            "other write"
        );
        let acl = UnixEntry {
            acl_allows: true,
            ..entry(0, 0o100_755)
        };
        assert!(judge_unix("/usr/bin/rlxapp", &acl, p, ME).is_err());
        let link = UnixEntry {
            symlink: true,
            ..entry(0, 0o120_777)
        };
        assert!(judge_unix("/usr/bin/rlxapp", &link, p, ME).is_err());
    }

    #[test]
    fn a_user_unix_install_is_roots_or_the_users_and_nobody_elses_to_write() {
        let u = Class::User;
        assert_eq!(judge_unix("rlx.app", &entry(ME, 0o40_755), u, ME), Ok(()));
        assert_eq!(judge_unix("rlx.app", &entry(0, 0o40_755), u, ME), Ok(()));
        let foreign = judge_unix("rlx.app", &entry(1002, 0o40_755), u, ME).unwrap_err();
        assert!(foreign.contains("owned by uid 1002"), "{foreign}");
        let writable = judge_unix("rlxapp", &entry(ME, 0o100_775), u, ME).unwrap_err();
        assert!(writable.contains("mode 775"), "{writable}");
        assert!(judge_unix("rlxapp", &entry(ME, 0o100_757), u, ME).is_err());
        let acl = UnixEntry {
            acl_allows: true,
            ..entry(ME, 0o100_755)
        };
        assert!(judge_unix("rlxapp", &acl, u, ME).is_err());
    }

    fn allow(who: Who, mask: u32) -> Ace {
        Ace {
            kind: AceKind::Allow,
            who,
            mask,
            inherit_only: false,
        }
    }

    /// `FILE_GENERIC_READ | FILE_GENERIC_EXECUTE`, as Users get on Program Files.
    const READ_EXECUTE: u32 = 0x0012_00a9;
    /// `FILE_ALL_ACCESS`.
    const FULL: u32 = 0x001f_01ff;

    #[test]
    fn a_protected_windows_install_is_written_by_the_system_and_administrators_only() {
        let p = Class::Protected;
        // %ProgramFiles%\rlx as an MSI leaves it.
        let program_files = [
            allow(Who::TrustedInstaller, FULL),
            allow(Who::System, FULL),
            allow(Who::Administrators, FULL),
            allow(Who::Other("S-1-5-32-545".into()), READ_EXECUTE),
            Ace {
                inherit_only: true,
                ..allow(Who::Other("S-1-3-0".into()), FULL)
            },
        ];
        assert_eq!(
            judge_windows("rlx", &Who::Administrators, Some(&program_files), p),
            Ok(())
        );
        let users_write = [allow(Who::Other("S-1-5-32-545".into()), 0x0000_0002)];
        assert!(judge_windows("rlx", &Who::System, Some(&users_write), p).is_err());
        let user_write = [allow(Who::User, FULL)];
        let refused = judge_windows("rlx", &Who::System, Some(&user_write), p).unwrap_err();
        assert!(refused.contains("lets rlxd's user write it"), "{refused}");
        let owned = judge_windows("rlx", &Who::User, Some(&program_files), p).unwrap_err();
        assert!(owned.contains("owned by rlxd's user"), "{owned}");
        assert!(
            judge_windows("rlx", &Who::System, None, p).is_err(),
            "no DACL"
        );
    }

    #[test]
    fn a_user_windows_install_is_written_by_the_user_system_and_administrators_only() {
        let u = Class::User;
        // %LOCALAPPDATA%\rlx as the NSIS installer leaves it: inherited from the profile.
        let local = [
            allow(Who::System, FULL),
            allow(Who::Administrators, FULL),
            allow(Who::User, FULL),
        ];
        assert_eq!(judge_windows("rlx", &Who::User, Some(&local), u), Ok(()));
        let everyone = [allow(Who::Other("S-1-1-0".into()), 0x0001_0000)];
        let refused = judge_windows("rlx", &Who::User, Some(&everyone), u).unwrap_err();
        assert!(refused.contains("lets S-1-1-0 write it"), "{refused}");
        let foreign = Who::Other("S-1-5-21-1-2-3-1002".into());
        assert!(
            judge_windows("rlx", &foreign, Some(&local), u).is_err(),
            "foreign owner"
        );
        // Reading, or a denial, is anyone's.
        let read = [
            allow(Who::Other("S-1-1-0".into()), READ_EXECUTE),
            Ace {
                kind: AceKind::Deny,
                ..allow(Who::Other("S-1-1-0".into()), FULL)
            },
        ];
        assert_eq!(judge_windows("rlx", &Who::User, Some(&read), u), Ok(()));
        let odd = [Ace {
            kind: AceKind::Other(9),
            ..allow(Who::User, FULL)
        }];
        assert!(judge_windows("rlx", &Who::User, Some(&odd), u).is_err());
    }

    #[test]
    fn a_sid_is_told_apart_by_its_string_form() {
        let me = "S-1-5-21-1-2-3-1001";
        assert_eq!(Who::of(me, me), Who::User);
        assert_eq!(Who::of("S-1-5-18", me), Who::System);
        assert_eq!(Who::of("S-1-5-32-544", me), Who::Administrators);
        assert_eq!(Who::of(Who::TRUSTED_INSTALLER, me), Who::TrustedInstaller);
        assert_eq!(Who::of("S-1-1-0", me), Who::Other("S-1-1-0".into()));
    }
}
