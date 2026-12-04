//! The environment of every process rlxd starts (hub #2651, ruled #4436): never rlxd's own
//! as it was inherited, which can hold a session's secrets (rlxd started from inside a
//! Claude Code session holds its `CLAUDE_CODE_MESSAGING_TOKEN`), but nothing, then the
//! allowlist of rlxd's own variables, then rlxd's own per-run and per-account variables
//! and the app's (`env.set`), which the caller adds ([`vars`]).
//!
//! Every child goes through [`vars`], after `env_clear()`:
//!
//! - a run's Claude Code, and each read of an account's connectors (`connectors.call`,
//!   identity reads, discovery and the one-turn probe): `runner::process`, whose guard
//!   and Claude Code under it inherit what it was given;
//! - `status.claude`'s probe (`claude --version`, `claude auth status`): `claude`;
//! - the brain, `rlx brain --stdio`: `brain::process`;
//! - every PTY, a connector sign-in's and the fleet's alike: `pty`.
//!
//! Not through it: `rlxd serve --detach`'s start of rlxd itself, which is rlxd and keeps
//! its environment, and `rlxd here`, a client's command. `rlxd-hook` is Claude Code's
//! child, not rlxd's: it gets what the run's Claude Code was given.
//!
//! What a child keeps of rlxd's own, by name ([`keeps`]): [`NAMES`], and on Windows
//! [`WINDOWS_NAMES`] too, each an exact name, and the prefix families of [`PREFIXES`],
//! the only ones: `LC_*`, `XDG_*` on Linux, `ProgramFiles*` on Windows. On Windows a name
//! is one whatever its case, as Windows has it, and passes on in its own case. Claude
//! Code's sign-in and provider variables are never inherited (hub #4527): its selectors
//! come only from the app's `env.set` (`rlxd_proto::env::keys::SELECTORS`), its secrets
//! not at all until rlxd's credential store (#52).
//!
//! A user's telemetry opt-out reaches every child (#84): `DO_NOT_TRACK` and
//! `AISQUARE_NO_TELEMETRY` are on the allowlist, as rlxd has them, so the brain and every
//! rlx it runs send nothing rlx's own `forced_off_reason` stops (rlx 0.10.2's daily active
//! ping, usage sharing). `CI` is not: rlx reads it for more than telemetry (a headless
//! browser, `service_login`). A non-empty `CI` in rlxd's own environment gives every child
//! `AISQUARE_NO_TELEMETRY=1` instead, unless rlxd has its own, which passes on as it is
//! ([`in_ci`]).
//!
//! Every child also gets the home this rlxd serves, as `RLX_HOME` and as `AISQUARE_HOME`,
//! set by rlxd and never inherited ([`init`]): the brain and `rlxd-hook` find this rlxd by
//! them (rlx's Python reads `AISQUARE_HOME` on this release, `RLX_HOME` first from 0.10.2).
//!
//! The names of rlxd's variables no child gets are logged once, as rlxd starts, sorted;
//! never their values.

use std::ffi::{OsStr, OsString};
use std::sync::OnceLock;

use rlxd_client::{HOME_ENV, Home, LEGACY_HOME_ENV};

use crate::log::info;

/// rlxd's own variables every child keeps, by exact name: the system's, the proxy's in
/// both cases, the corporate CAs', the terminal's (a PTY sets its own), and a user's
/// telemetry opt-outs (#84).
pub const NAMES: &[&str] = &[
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TZ",
    "LANG",
    "TMPDIR",
    "TERM",
    "COLORTERM",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "all_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
    "REQUESTS_CA_BUNDLE",
    "DO_NOT_TRACK",
    NO_TELEMETRY,
];

/// rlx's own telemetry opt-out, which a CI run gives every child ([`in_ci`]).
pub const NO_TELEMETRY: &str = "AISQUARE_NO_TELEMETRY";

/// Windows' own, which a child keeps there too: the system's folders and shell, and (hub
/// #4688) what PowerShell, Node and other tools read of the machine and the user, so a
/// child's start is not slowed or misled by their absence. `ALLUSERSPROFILE`, `PUBLIC`
/// and `CommonProgramFiles*` are left out: no tool a child starts is known to read them.
pub const WINDOWS_NAMES: &[&str] = &[
    "SystemRoot",
    "windir",
    "ComSpec",
    "PATHEXT",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "ProgramData",
    "PSModulePath",
    "SystemDrive",
    "USERNAME",
    "USERDOMAIN",
    "COMPUTERNAME",
    "HOMEDRIVE",
    "HOMEPATH",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    "OS",
];

/// Where a prefix family is kept.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum On {
    /// macOS, Linux and Windows.
    Every,
    /// Linux alone.
    Linux,
    /// Windows alone.
    Windows,
}

/// The prefix families a child keeps, the only ones: the locale's, the XDG base
/// directories (Linux), and Windows' program folders.
pub const PREFIXES: &[(&str, On)] = &[
    ("LC_", On::Every),
    ("XDG_", On::Linux),
    ("ProgramFiles", On::Windows),
];

/// Test builds only (`debug-methods`): the prefixes of the variables the fixtures read
/// their settings from (fake-claude's scenario, delays and route), which a check sets on
/// rlxd. A release build has none ([`TEST_PREFIXES`] is empty there).
#[cfg(feature = "debug-methods")]
pub const TEST_PREFIXES: &[&str] = &["FAKE_CLAUDE_", "RLXD_TEST_"];

/// A release build passes no fixture's settings.
#[cfg(not(feature = "debug-methods"))]
pub const TEST_PREFIXES: &[&str] = &[];

/// Whether `a` and `b` are one name: on Windows whatever their case.
fn same(a: &OsStr, b: &str) -> bool {
    if cfg!(windows) {
        a.to_str().is_some_and(|a| a.eq_ignore_ascii_case(b))
    } else {
        a == b
    }
}

/// Whether `name` begins with `prefix`: on Windows whatever their case.
fn begins(name: &OsStr, prefix: &str) -> bool {
    let (name, prefix) = (name.as_encoded_bytes(), prefix.as_bytes());
    name.len() >= prefix.len()
        && if cfg!(windows) {
            name[..prefix.len()].eq_ignore_ascii_case(prefix)
        } else {
            name.starts_with(prefix)
        }
}

/// Whether a child keeps rlxd's own variable `name`.
pub fn keeps(name: &OsStr) -> bool {
    let named = |names: &[&str]| names.iter().any(|kept| same(name, kept));
    let family = PREFIXES.iter().any(|(prefix, on)| {
        let here = match on {
            On::Every => true,
            On::Linux => cfg!(target_os = "linux"),
            On::Windows => cfg!(windows),
        };
        here && begins(name, prefix)
    });
    named(NAMES)
        || (cfg!(windows) && named(WINDOWS_NAMES))
        || family
        || TEST_PREFIXES.iter().any(|prefix| begins(name, prefix))
}

/// `env` split into what a child keeps, in its order, and the names it leaves out,
/// sorted and each once.
pub fn split(
    env: impl IntoIterator<Item = (OsString, OsString)>,
) -> (Vec<(OsString, OsString)>, Vec<String>) {
    let (kept, dropped): (Vec<_>, Vec<_>) = env.into_iter().partition(|(name, _)| keeps(name));
    let mut dropped: Vec<String> = dropped
        .into_iter()
        .map(|(name, _)| name.to_string_lossy().into_owned())
        .collect();
    dropped.sort();
    dropped.dedup();
    (kept, dropped)
}

/// Variables, each a name and its value, in order.
type Vars = Vec<(OsString, OsString)>;

/// rlxd's own environment as every child keeps it, and what it leaves out: read once, as
/// rlxd never changes its own.
fn base() -> &'static (Vars, Vec<String>) {
    static BASE: OnceLock<(Vars, Vec<String>)> = OnceLock::new();
    BASE.get_or_init(|| {
        let (kept, dropped) = split(std::env::vars_os());
        (in_ci(kept, std::env::var_os("CI")), dropped)
    })
}

/// `kept`, for a CI run, `ci` being rlxd's own `CI`: when it is non-empty, every child gets
/// [`NO_TELEMETRY`]` = 1`, unless `kept` holds rlxd's own, which stays as it is (#84). `CI`
/// itself stays off the allowlist.
fn in_ci(mut kept: Vars, ci: Option<OsString>) -> Vars {
    let ci = ci.is_some_and(|value| !value.is_empty());
    if ci && !kept.iter().any(|(name, _)| same(name, NO_TELEMETRY)) {
        kept.push((NO_TELEMETRY.into(), "1".into()));
    }
    kept
}

/// The home this rlxd serves, as every child's `RLX_HOME` and `AISQUARE_HOME`.
static SERVED: OnceLock<OsString> = OnceLock::new();

/// Called once, as rlxd starts serving `home`: every child's `RLX_HOME` and
/// `AISQUARE_HOME` are its root from now on, and the names of rlxd's variables no child
/// gets are logged, never their values.
pub fn init(home: &Home) {
    let _ = SERVED.set(home.root().as_os_str().to_owned());
    let (kept, dropped) = base();
    if dropped.is_empty() {
        info!("child environment: every one of rlxd's variables is on the allowlist");
    } else {
        info!(
            "child environment: {} of rlxd's {} variables are left out of every child's: {}",
            dropped.len(),
            dropped.len() + kept.len(),
            dropped.join(", ")
        );
    }
    // Its own words, not the line above's: a reader of that line finds it by them.
    if std::env::var_os("CI").is_some_and(|value| !value.is_empty())
        && std::env::var_os(NO_TELEMETRY).is_none()
    {
        info!("telemetry: CI is set, so every child gets {NO_TELEMETRY}=1");
    }
}

/// The value of rlxd's own variable `name` a child gets: none when it is not on the
/// allowlist. rlxd's view of what Claude Code takes on rlxd's own environment (its
/// `CLAUDE_CONFIG_DIR`) reads it here, so it is what a child really has.
pub fn kept(name: &str) -> Option<OsString> {
    base()
        .0
        .iter()
        .rev()
        .find(|(each, _)| same(each, name))
        .map(|(_, value)| value.clone())
}

/// Sets `name` in `env`, in place of any variable of that name.
fn put(env: &mut Vec<(OsString, OsString)>, name: OsString, value: OsString) {
    env.retain(|(each, _)| !same(each, &name.to_string_lossy()));
    env.push((name, value));
}

/// A child's whole environment, for `env_clear()` then `envs()`: the allowlist of rlxd's
/// own, `RLX_HOME` and `AISQUARE_HOME` ([`init`]), then `added` in its order (each in place
/// of any of its name before it), less every name in `unset`.
pub fn vars(
    added: impl IntoIterator<Item = (OsString, OsString)>,
    unset: &[OsString],
) -> Vec<(OsString, OsString)> {
    let mut env = base().0.clone();
    if let Some(home) = SERVED.get() {
        put(&mut env, HOME_ENV.into(), home.clone());
        put(&mut env, LEGACY_HOME_ENV.into(), home.clone());
    }
    for (name, value) in added {
        put(&mut env, name, value);
    }
    env.retain(|(name, _)| !unset.iter().any(|gone| same(name, &gone.to_string_lossy())));
    env
}

#[cfg(test)]
mod tests {
    use super::*;

    fn env(names: &[&str]) -> Vec<(OsString, OsString)> {
        names
            .iter()
            .map(|name| ((*name).into(), "v".into()))
            .collect()
    }

    fn names(env: &[(OsString, OsString)]) -> Vec<String> {
        env.iter()
            .map(|(name, _)| name.to_string_lossy().into_owned())
            .collect()
    }

    #[test]
    fn a_child_keeps_the_allowlist_alone_and_the_rest_is_named_once_sorted() {
        let (kept, dropped) = split(env(&[
            "PATH",
            "CLAUDE_CODE_MESSAGING_TOKEN",
            "LC_ALL",
            "LANG",
            "https_proxy",
            "HTTPS_PROXY",
            "NODE_EXTRA_CA_CERTS",
            "CLAUDE_CONFIG_DIR",
            "ANTHROPIC_API_KEY",
            "AISQUARE_HOME",
            "LCX",
            "CLAUDE_CODE_MESSAGING_TOKEN",
        ]));
        // Both proxies' cases are kept, each as given (Windows would hold one of them).
        let expected = [
            "PATH",
            "LC_ALL",
            "LANG",
            "https_proxy",
            "HTTPS_PROXY",
            "NODE_EXTRA_CA_CERTS",
        ];
        assert_eq!(names(&kept), expected);
        assert_eq!(
            dropped,
            [
                "AISQUARE_HOME",
                "ANTHROPIC_API_KEY",
                "CLAUDE_CODE_MESSAGING_TOKEN",
                "CLAUDE_CONFIG_DIR",
                "LCX"
            ]
        );
    }

    #[test]
    fn the_prefix_families_and_the_windows_names_are_kept_only_where_they_belong() {
        let (kept, _) = split(env(&[
            "XDG_CONFIG_HOME",
            "SystemRoot",
            "ProgramFiles(x86)",
            "LC_CTYPE",
        ]));
        let mut expected = Vec::new();
        if cfg!(target_os = "linux") {
            expected.push("XDG_CONFIG_HOME");
        }
        if cfg!(windows) {
            expected.extend(["SystemRoot", "ProgramFiles(x86)"]);
        }
        expected.push("LC_CTYPE");
        assert_eq!(names(&kept), expected);
    }

    /// Hub #4688: ten more of Windows' own, kept there whatever their case, and nowhere
    /// else.
    #[test]
    fn windows_machine_and_user_names_are_kept_on_windows_alone() {
        let ten = [
            "PSModulePath",
            "SystemDrive",
            "USERNAME",
            "USERDOMAIN",
            "COMPUTERNAME",
            "HOMEDRIVE",
            "HOMEPATH",
            "NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE",
            "OS",
        ];
        let lower: Vec<String> = ten.iter().map(|name| name.to_lowercase()).collect();
        for given in [ten.to_vec(), lower.iter().map(String::as_str).collect()] {
            let (kept, dropped) = split(env(&given));
            if cfg!(windows) {
                assert_eq!(names(&kept), given, "kept, in their own case");
                assert!(dropped.is_empty(), "{dropped:?}");
            } else {
                assert!(kept.is_empty(), "{kept:?}");
                assert_eq!(dropped.len(), ten.len());
            }
        }
        // Left out, by the hub's rule: no tool a child starts is known to read them.
        let (kept, _) = split(env(&["ALLUSERSPROFILE", "PUBLIC", "CommonProgramFiles"]));
        assert!(kept.is_empty(), "{kept:?}");
    }

    #[test]
    fn on_windows_a_name_is_kept_whatever_its_case_and_in_its_own_case() {
        let (kept, dropped) = split(env(&["Path", "systemroot", "lc_all", "Claude_Code_X"]));
        if cfg!(windows) {
            assert_eq!(names(&kept), ["Path", "systemroot", "lc_all"]);
            assert_eq!(dropped, ["Claude_Code_X"]);
        } else {
            assert!(kept.is_empty(), "{kept:?}");
            assert_eq!(dropped.len(), 4);
        }
    }

    #[test]
    fn what_is_added_wins_and_what_is_unset_goes() {
        let added = vec![
            ("TERM".into(), "xterm-256color".into()),
            ("RLXD_RUN_ID".into(), "r1".into()),
            ("TERM".into(), "dumb".into()),
        ];
        let env = vars(added, &["RLXD_RUN_ID".into(), "PATH".into()]);
        let terms: Vec<&OsString> = env
            .iter()
            .filter(|(name, _)| same(name, "TERM"))
            .map(|(_, value)| value)
            .collect();
        assert_eq!(terms, [&OsString::from("dumb")], "{env:?}");
        assert!(
            !env.iter()
                .any(|(name, _)| same(name, "RLXD_RUN_ID") || same(name, "PATH")),
            "{env:?}"
        );
    }

    #[test]
    fn test_builds_pass_the_fixtures_settings_and_nothing_else_of_their_kind() {
        let (kept, dropped) = split(env(&["FAKE_CLAUDE_SCENARIO", "RLXD_TEST_X", "FAKE_BRAIN"]));
        if cfg!(feature = "debug-methods") {
            assert_eq!(names(&kept), ["FAKE_CLAUDE_SCENARIO", "RLXD_TEST_X"]);
            assert_eq!(dropped, ["FAKE_BRAIN"]);
        } else {
            assert!(kept.is_empty());
        }
    }

    /// #84: a user's telemetry opt-outs pass on as rlxd has them; `CI` does not.
    #[test]
    fn a_users_telemetry_opt_outs_reach_a_child_and_ci_does_not() {
        let (kept, dropped) = split(env(&["DO_NOT_TRACK", "CI", "AISQUARE_NO_TELEMETRY"]));
        assert_eq!(names(&kept), ["DO_NOT_TRACK", "AISQUARE_NO_TELEMETRY"]);
        assert_eq!(dropped, ["CI"]);
    }

    /// #84: a CI run gives every child `AISQUARE_NO_TELEMETRY=1`, unless rlxd has its own,
    /// whatever its value; an empty or absent `CI` adds nothing.
    #[test]
    fn a_ci_run_turns_a_childs_telemetry_off_unless_rlxd_has_its_own_say() {
        let telemetry = |kept: &Vars| -> Vec<String> {
            kept.iter()
                .filter(|(name, _)| same(name, NO_TELEMETRY))
                .map(|(_, value)| value.to_string_lossy().into_owned())
                .collect()
        };
        let path = || -> Vars { vec![("PATH".into(), "/bin".into())] };
        assert_eq!(telemetry(&in_ci(path(), Some("true".into()))), ["1"]);
        assert!(telemetry(&in_ci(path(), Some("".into()))).is_empty());
        assert!(telemetry(&in_ci(path(), None)).is_empty());
        let own = |name: &str| -> Vars { vec![(name.into(), "0".into())] };
        assert_eq!(
            telemetry(&in_ci(own(NO_TELEMETRY), Some("1".into()))),
            ["0"]
        );
        // On Windows a name is one whatever its case.
        if cfg!(windows) {
            let lower = in_ci(own("aisquare_no_telemetry"), Some("1".into()));
            assert_eq!(telemetry(&lower), ["0"]);
        }
    }
}
