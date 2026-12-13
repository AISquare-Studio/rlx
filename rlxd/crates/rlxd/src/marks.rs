//! The marks of an agent rlxd starts (#97). rlx 0.10.3's board rule, "an agent's board
//! commands read files only in its own tree, and act only as itself", tells a process that
//! an agent's launch started by two variables, which everything below it inherits (rlx's
//! `core.spawn.AGENT_TREE_ENV`, `services.agent_launch.name_tree`,
//! `services.store_broker.agent_tree`, `services.team.scope_to_launch`):
//!
//! - [`LAUNCH_ID_ENV`], the launch's own id, fresh for each launch. A board command run
//!   under it acts only as a session that launch's first hook bound to it, and with none
//!   bound, as no session at all: every `--as` is refused, and it names no task.
//! - [`AGENT_TREE_ENV`], the directories a board command run under it reads a file it is
//!   named in (`task add --detail-file`), and nowhere else.
//!
//! rlx's MCP server binds its tools by the same marks (`services.mcp_server._launch_board`),
//! so a local MCP server a run mounts serves it as an agent, never as a person.
//!
//! Every Claude Code session rlxd starts gets both ([`mark`]), set last, over anything
//! before them: a run's (`runs.start`), a `connectors.call`'s (an identity read's too), the
//! connectors' one-turn probe's (`crate::runner::probe`) and a no-turn read's
//! (`crate::runner::discover`). Its tree is its working folder, resolved: a run's space, a
//! call's own empty folder, the probe's `<home>/rlxd/connectors-probe/`, a read's
//! `<home>/rlxd/connectors-read/<slot>/`. rlx names the same for an agent launched there,
//! as a space has no `.git` and no project marker (`crate::spaces`), and rlxd's is never
//! wider; on Windows its spelling as given follows it when that differs, an 8.3 short name
//! ([`tree_of`]). A folder that can't be resolved names none, as rlx's own launch does: the agent's
//! board commands then read no file. A run's launch id is its run's, the same for each of
//! its attempts in this rlxd; a probe's and a read's is fresh for each start. No rlx hook
//! runs under rlxd (each has `--setting-sources project` and rlxd's own settings), so
//! nothing binds it to a session. [`MANAGER_DIR_ENV`] is taken away, as rlx's launch takes
//! it from every agent but a manager's.
//!
//! What a person starts through rlxd is a person's: a PTY (`pty.spawn`) gets neither mark,
//! and no child gets rlxd's own, as it passes on only its allowlist (`crate::child_env`).
//! The app can't set them either: `env.set` takes its own keys alone (`rlxd_proto::env`).

use std::ffi::OsString;
use std::path::Path;

/// The launch's own id (rlx's `AISQUARE_LAUNCH_ID`).
pub const LAUNCH_ID_ENV: &str = "AISQUARE_LAUNCH_ID";

/// The agent's tree, its directories joined as the OS joins a path list (rlx's
/// `core.spawn.AGENT_TREE_ENV`). rlxd names one.
pub const AGENT_TREE_ENV: &str = "AISQUARE_AGENT_TREE";

/// A manager's own state folder (rlx's `core.spawn.MANAGER_DIR_ENV`): no agent rlxd starts
/// has one.
pub const MANAGER_DIR_ENV: &str = "AISQUARE_MANAGER_DIR";

/// A fresh launch id: a random UUID (version 4), as rlx's own launches make. `None` when
/// the OS gives no randomness.
pub fn new_launch_id() -> Option<String> {
    let mut bytes = [0_u8; 16];
    getrandom::fill(&mut bytes).ok()?;
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    let hex: String = bytes.iter().map(|b| format!("{b:02x}")).collect();
    Some(format!(
        "{}-{}-{}-{}-{}",
        &hex[..8],
        &hex[8..12],
        &hex[12..16],
        &hex[16..20],
        &hex[20..]
    ))
}

/// The tree of an agent that works in `cwd`: `cwd` resolved, without Windows' verbatim
/// prefix ([`crate::spaces::resolved`]); empty, so no file is read, when it can't be.
///
/// On Windows, `cwd` as given too, after it, when it is another spelling of that folder: an
/// 8.3 short name (`C:\Users\RUNNER~1\…`, resolved `C:\Users\runneradmin\…`), in which
/// the child's working folder, and every path it makes from it, are spelled. One folder, so
/// never a wider tree: the variable is a path list. On macOS and Linux a spelling differs
/// from the resolved one only through a link (macOS's `/var`, `/private/var`), and rlx takes
/// a tree's roots resolved and follows a link on the way into them
/// (`services.store_broker._resolve`), so the resolved one alone is named there.
pub fn tree_of(cwd: &Path) -> OsString {
    crate::spaces::resolved(cwd)
        .map(|resolved| tree_from(&resolved, cwd, cfg!(windows)))
        .unwrap_or_default()
}

/// `resolved`, and with `spellings` `given` after it when it is another absolute spelling
/// of that folder, as the OS joins a path list ([`tree_of`]).
fn tree_from(resolved: &Path, given: &Path, spellings: bool) -> OsString {
    if spellings
        && given.is_absolute()
        && given != resolved
        && let Ok(both) = std::env::join_paths([resolved, given])
    {
        return both;
    }
    resolved.as_os_str().to_owned()
}

/// Marks `env`, a child's variables in order (later ones win, [`crate::child_env::vars`]),
/// as an agent's that works in `cwd`: its launch id `launch_id` and its tree, set last, and
/// none of them in `unset`, which takes [`MANAGER_DIR_ENV`] away.
pub fn mark(
    env: &mut Vec<(OsString, OsString)>,
    unset: &mut Vec<OsString>,
    launch_id: &str,
    cwd: &Path,
) {
    let marks = [
        (OsString::from(LAUNCH_ID_ENV), OsString::from(launch_id)),
        (OsString::from(AGENT_TREE_ENV), tree_of(cwd)),
    ];
    env.retain(|(name, _)| !marks.iter().any(|(mark, _)| mark == name));
    env.extend(marks);
    unset.retain(|name| name != LAUNCH_ID_ENV && name != AGENT_TREE_ENV);
    if !unset.iter().any(|name| name == MANAGER_DIR_ENV) {
        unset.push(MANAGER_DIR_ENV.into());
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_launch_id_is_a_fresh_version_4_uuid() {
        let one = new_launch_id().unwrap();
        let other = new_launch_id().unwrap();
        assert_ne!(one, other);
        let parts: Vec<&str> = one.split('-').collect();
        assert_eq!(
            parts.iter().map(|part| part.len()).collect::<Vec<_>>(),
            [8, 4, 4, 4, 12],
            "{one}"
        );
        assert!(one.chars().all(|c| c == '-' || c.is_ascii_hexdigit()));
        assert!(parts[2].starts_with('4'), "{one}");
        assert!(
            matches!(parts[3].as_bytes()[0], b'8' | b'9' | b'a' | b'b'),
            "{one}"
        );
    }

    #[test]
    fn the_marks_are_set_last_over_any_before_and_no_manager_folder_stays() {
        let dir = std::env::temp_dir();
        let mut env: Vec<(OsString, OsString)> = vec![
            (LAUNCH_ID_ENV.into(), "planted".into()),
            ("PATH".into(), "/bin".into()),
            (AGENT_TREE_ENV.into(), "/".into()),
        ];
        let mut unset: Vec<OsString> = vec![LAUNCH_ID_ENV.into(), "CLAUDE_CONFIG_DIR".into()];
        mark(&mut env, &mut unset, "the-launch", &dir);
        // The temp folder resolved first; on Windows its 8.3 spelling may follow it.
        let resolved = crate::spaces::resolved(&dir).unwrap();
        let tree = tree_of(&dir);
        assert_eq!(std::env::split_paths(&tree).next(), Some(resolved));
        assert_eq!(
            env,
            [
                ("PATH".into(), "/bin".into()),
                (LAUNCH_ID_ENV.into(), "the-launch".into()),
                (AGENT_TREE_ENV.into(), tree),
            ]
        );
        assert_eq!(
            unset,
            [OsString::from("CLAUDE_CONFIG_DIR"), MANAGER_DIR_ENV.into()]
        );
    }

    #[test]
    fn another_spelling_of_the_folder_is_named_after_it_where_spellings_differ() {
        let resolved = std::env::temp_dir().join("runneradmin");
        let short = std::env::temp_dir().join("RUNNER~1");
        let named = |tree: OsString| std::env::split_paths(&tree).collect::<Vec<_>>();
        let both = named(tree_from(&resolved, &short, true));
        assert_eq!(both, vec![resolved.clone(), short.clone()]);
        // Off Windows, the resolved one alone; the same spelling, or a relative one, once.
        let alone = vec![resolved.clone()];
        assert_eq!(named(tree_from(&resolved, &short, false)), alone);
        assert_eq!(named(tree_from(&resolved, &resolved, true)), alone);
        assert_eq!(
            named(tree_from(&resolved, Path::new("RUNNER~1"), true)),
            alone
        );
    }

    #[test]
    fn a_folder_that_cannot_be_resolved_names_no_tree() {
        let gone = std::env::temp_dir().join("rlxd-marks-no-such-folder-0f8e2d6c");
        assert_eq!(tree_of(&gone), OsString::new());
    }
}
