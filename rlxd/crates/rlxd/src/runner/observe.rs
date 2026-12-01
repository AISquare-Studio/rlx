//! What a start of Claude Code did to its memory of the space, seen from outside (#68, the
//! hub's ruling of 2026-11-30): the dynamic half of the proof that its auto-memory was off,
//! beside the evidence's static one ([`super::erase_layouts::NoBackend::memory_switch`]).
//!
//! Before rlxd spawns a start, and once it has ended, rlxd reads the space's memory folder
//! in that start's config directory ([`memory`]); `space.erase` leaves `memory` out only
//! where every start's two readings vouch for it and are the same. rlxd also lists the
//! space's project folder before and after ([`list`]), for another Claude Code that wrote
//! there meanwhile ([`other_session`]), which could have written memory of its own.
//!
//! Bounded: at most [`MAX_ENTRIES`] entries, and [`MAX_BYTES`] hashed, per reading; a
//! folder over either is `over_cap`, which vouches for nothing. Nothing follows a link: a
//! link is listed as one, by what it points to, and the memory folder itself a link is
//! `unreadable`. A settings source that may turn memory on or move it is `settings`
//! ([`super::mirror::memory_settings_why`]), and a space in a git work tree, whose memory
//! Claude Code keys on the repository, is `git` ([`super::mirror::git_why`]), as at erase
//! time.
//! Readings run off the async runtime.

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

use sha2::{Digest, Sha256};

use super::mirror;
use super::store::{BinaryStart, MemorySeen};

/// The most entries one reading lists, across the space's memory folders.
pub const MAX_ENTRIES: u64 = 256;

/// The most bytes one reading hashes, across the space's memory folders.
pub const MAX_BYTES: u64 = 32 * 1024 * 1024;

/// How far before a start's first reading [`other_session`] looks: a file's time may lag
/// its write.
pub const SLACK: Duration = Duration::from_secs(2);

/// No memory folder of the space is there.
pub const ABSENT: &str = "absent";
/// Every entry of the space's memory folders, listed and hashed.
pub const LISTED: &str = "listed";
/// More than [`MAX_ENTRIES`] entries, or [`MAX_BYTES`] bytes.
pub const OVER_CAP: &str = "over_cap";
/// A folder or entry that could not be read, or is not what Claude Code makes.
pub const UNREADABLE: &str = "unreadable";
/// A settings source may turn memory on, or move it ([`super::mirror::memory_settings_why`]).
pub const SETTINGS: &str = "settings";
/// The space is in a git work tree ([`super::mirror::git_why`]).
pub const GIT: &str = "git";

/// Where a start's Claude Code keeps its memory of the space: its config directory, the
/// space's project folder names there (as resolved and as given, as `space.erase` takes
/// them), and the space, whose local settings may move it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Place {
    pub config: PathBuf,
    pub folders: Vec<String>,
    pub space: PathBuf,
}

/// What Claude Code's memory of the space at `place` is now: [`ABSENT`] or [`LISTED`]
/// with a digest of every entry's name, kind, size and SHA-256, else why it can't be told.
pub fn memory(place: &Place, sources: &mirror::Sources) -> MemorySeen {
    if let Some(why) = mirror::git_why(&place.space) {
        return MemorySeen::not(GIT, why);
    }
    if let Some(why) =
        mirror::memory_settings_why(std::slice::from_ref(&place.config), &place.space, sources)
    {
        return MemorySeen::not(SETTINGS, why);
    }
    let mut reading = Reading::default();
    for folder in &place.folders {
        let root = place.config.join("projects").join(folder).join("memory");
        if let Err(seen) = reading.folder(&root) {
            return seen;
        }
    }
    reading.seen()
}

/// The space's project folders at `place`, but for the memory folder ([`memory`] reads
/// that) and the run's own session (`own`: its transcript and its folder): each entry's
/// size and time, by its folder and name; or why they could not all be listed, over
/// [`MAX_ENTRIES`] included.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Listing {
    entries: BTreeMap<PathBuf, (u64, SystemTime)>,
    why: Option<String>,
}

/// Lists the space's project folders at `place` ([`Listing`]); entries are not followed.
pub fn list(place: &Place, own: &str) -> Listing {
    let transcript = OsString::from(format!("{own}.jsonl"));
    let mut listing = Listing::default();
    for folder in &place.folders {
        let top = place.config.join("projects").join(folder);
        // Every entry below it, a session's subagent transcripts included (the tester's
        // m1 on #718), within the one cap.
        let mut folders = vec![PathBuf::new()];
        while let Some(below) = folders.pop() {
            let dir = top.join(&below);
            let entries = match std::fs::read_dir(&dir) {
                Ok(entries) => entries,
                Err(e)
                    if e.kind() == std::io::ErrorKind::NotFound && below.as_os_str().is_empty() =>
                {
                    break;
                }
                Err(e) => {
                    return listing.not(format!("{} could not be listed: {e}", dir.display()));
                }
            };
            for entry in entries {
                let entry = match entry {
                    Ok(entry) => entry,
                    Err(e) => {
                        return listing.not(format!("{} could not be listed: {e}", dir.display()));
                    }
                };
                let name = entry.file_name();
                if below.as_os_str().is_empty()
                    && (name == "memory" || name == own || name == transcript)
                {
                    continue;
                }
                if listing.entries.len() as u64 >= MAX_ENTRIES {
                    return listing.not(format!(
                        "{} holds over {MAX_ENTRIES} entries",
                        top.display()
                    ));
                }
                let relative = below.join(&name);
                // The entry itself, a link as a link, never followed.
                match entry
                    .metadata()
                    .and_then(|meta| Ok((meta.is_dir(), meta.len(), meta.modified()?)))
                {
                    Ok((a_folder, len, modified)) => {
                        if a_folder {
                            folders.push(relative.clone());
                        }
                        listing
                            .entries
                            .insert(Path::new(folder).join(relative), (len, modified));
                    }
                    Err(e) => return listing.not(format!("{}: {e}", entry.path().display())),
                }
            }
        }
    }
    listing
}

impl Listing {
    fn not(mut self, why: String) -> Self {
        self.why = Some(why);
        self
    }
}

/// Why another Claude Code may have written in the space's project folders while a start
/// ran, from their listings `before` it and `after` it ended ([`list`]): an entry came,
/// went, or changed its size or time between them; or one's time is `since` (the start,
/// less [`SLACK`]) or later, a session live as it started; or a listing is not whole.
/// The sessions of the space's other runs rlxd had seen end before it started (`quiet`,
/// their run ids) are judged by the first alone: their last writes may fall just before
/// it, and whatever wrote them again since changed them. `None` when nothing says so.
pub fn other_session(
    before: &Listing,
    after: &Listing,
    since: SystemTime,
    quiet: &[String],
) -> Option<String> {
    if let Some(why) = before.why.as_ref().or(after.why.as_ref()) {
        return Some(why.clone());
    }
    // What came, went or changed, the deepest named: a folder's own time may change with
    // what is written in it (NTFS does), and the entry written is the one to name, on every
    // OS alike.
    let mut deepest: Option<(usize, String)> = None;
    let mut note = |name: &Path, what: &str| {
        let depth = name.components().count();
        if deepest.as_ref().is_none_or(|(was, _)| depth > *was) {
            deepest = Some((
                depth,
                format!("{} {what} while the run ran", name.display()),
            ));
        }
    };
    for (name, seen) in &before.entries {
        match after.entries.get(name) {
            None => note(name, "went"),
            Some(now) if now != seen => note(name, "changed"),
            Some(_) => {}
        }
    }
    for name in after.entries.keys() {
        if !before.entries.contains_key(name) {
            note(name, "came");
        }
    }
    if let Some((_, why)) = deepest {
        return Some(why);
    }
    // A quiet session's transcript, or anything in its folder: by the entry's name just
    // below the project folder.
    let ended = |name: &Path| {
        name.components().nth(1).is_some_and(|entry| {
            let entry = entry.as_os_str();
            quiet
                .iter()
                .any(|id| entry == id.as_str() || *entry == *OsString::from(format!("{id}.jsonl")))
        })
    };
    for (name, (_, modified)) in &after.entries {
        if *modified >= since && !ended(name) {
            return Some(format!(
                "{} was written as the run started, or since",
                name.display()
            ));
        }
    }
    None
}

/// Whether a start's two readings vouch that it left Claude Code's memory of the space as
/// it was, and no other Claude Code wrote there meanwhile: both there, each [`ABSENT`] or
/// [`LISTED`], the same, and [`other_session`] said none. A start rlxd never saw end (rlxd
/// stopped first), or from a record from before, has none.
pub fn unchanged(start: &BinaryStart) -> bool {
    match (&start.memory_before, &start.memory_after) {
        (Some(before), Some(after)) => {
            matches!(before.state.as_str(), ABSENT | LISTED)
                && before == after
                && start.other_session == Some(false)
        }
        _ => false,
    }
}

/// One reading, folder by folder.
#[derive(Default)]
struct Reading {
    digest: Sha256,
    entries: u64,
    bytes: u64,
    present: bool,
}

impl Reading {
    /// Adds the memory folder `root`, every entry in it by name, or says why it can't.
    fn folder(&mut self, root: &Path) -> Result<(), MemorySeen> {
        let unreadable = |at: &Path, e: std::io::Error| {
            MemorySeen::not(UNREADABLE, format!("{}: {e}", at.display()))
        };
        self.digest.update(root.as_os_str().as_encoded_bytes());
        self.digest.update([0]);
        match std::fs::symlink_metadata(root) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                self.digest.update(b"absent\n");
                return Ok(());
            }
            Err(e) => return Err(unreadable(root, e)),
            Ok(meta) if meta.is_dir() => self.present = true,
            Ok(_) => {
                return Err(MemorySeen::not(
                    UNREADABLE,
                    format!("{} is not a folder", root.display()),
                ));
            }
        }
        // Each entry: its name below `root`, and what it is.
        let mut lines: Vec<(Vec<u8>, String)> = Vec::new();
        let mut folders = vec![PathBuf::new()];
        while let Some(below) = folders.pop() {
            let dir = root.join(&below);
            for entry in std::fs::read_dir(&dir).map_err(|e| unreadable(&dir, e))? {
                let entry = entry.map_err(|e| unreadable(&dir, e))?;
                self.entries += 1;
                if self.entries > MAX_ENTRIES {
                    return Err(self.over(format!("over {MAX_ENTRIES} entries")));
                }
                let name = below.join(entry.file_name());
                let path = entry.path();
                let meta = std::fs::symlink_metadata(&path).map_err(|e| unreadable(&path, e))?;
                let kind = if meta.is_symlink() {
                    let target = std::fs::read_link(&path).map_err(|e| unreadable(&path, e))?;
                    format!("link {}", target.display())
                } else if meta.is_dir() {
                    folders.push(name.clone());
                    "folder".to_owned()
                } else if meta.is_file() {
                    let budget = MAX_BYTES - self.bytes;
                    match hash(&path, budget).map_err(|e| unreadable(&path, e))? {
                        Some((sha256, len)) => {
                            self.bytes += len;
                            format!("file {len} {sha256}")
                        }
                        None => return Err(self.over(format!("over {MAX_BYTES} bytes"))),
                    }
                } else {
                    return Err(MemorySeen::not(
                        UNREADABLE,
                        format!("{} is not a file, a folder or a link", path.display()),
                    ));
                };
                lines.push((name.as_os_str().as_encoded_bytes().to_vec(), kind));
            }
        }
        lines.sort();
        for (name, kind) in lines {
            self.digest.update(&name);
            self.digest.update([0]);
            self.digest.update(kind.as_bytes());
            self.digest.update(b"\n");
        }
        Ok(())
    }

    fn over(&self, why: String) -> MemorySeen {
        MemorySeen::not(OVER_CAP, why)
    }

    fn seen(self) -> MemorySeen {
        MemorySeen {
            state: if self.present { LISTED } else { ABSENT }.to_owned(),
            entries: self.entries,
            bytes: self.bytes,
            digest: Some(hex(&self.digest.finalize())),
            why: None,
        }
    }
}

/// The SHA-256 of the file at `path` and its length, reading at most `budget` bytes:
/// `None` when it holds more.
fn hash(path: &Path, budget: u64) -> std::io::Result<Option<(String, u64)>> {
    let mut file = std::fs::File::open(path)?.take(budget + 1);
    let mut sha = Sha256::new();
    let mut buffer = vec![0u8; 1 << 16];
    let mut len = 0u64;
    loop {
        let read = file.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        len += read as u64;
        sha.update(&buffer[..read]);
    }
    Ok((len <= budget).then(|| (hex(&sha.finalize()), len)))
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    /// A fresh folder of its own, removed at the end.
    struct Dir(PathBuf);

    impl Dir {
        fn new() -> Self {
            static NEXT: AtomicU64 = AtomicU64::new(0);
            let n = NEXT.fetch_add(1, Ordering::Relaxed);
            let dir = std::env::temp_dir().join(format!("rlxd-observe-{}-{n}", std::process::id()));
            let _ = std::fs::remove_dir_all(&dir);
            std::fs::create_dir_all(&dir).unwrap();
            Dir(dir)
        }
    }

    impl Drop for Dir {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    fn place_of(dir: &Dir) -> Place {
        Place {
            config: dir.0.join("config"),
            folders: vec!["-space".to_owned()],
            space: dir.0.join("space"),
        }
    }

    fn memory_of(place: &Place) -> PathBuf {
        place.config.join("projects").join("-space").join("memory")
    }

    fn none() -> mirror::Sources {
        mirror::Sources::default()
    }

    #[test]
    fn an_absent_folder_reads_the_same_until_one_is_made() {
        let dir = Dir::new();
        let place = place_of(&dir);
        let before = memory(&place, &none());
        assert_eq!(before.state, ABSENT);
        assert_eq!(memory(&place, &none()), before);
        std::fs::create_dir_all(memory_of(&place)).unwrap();
        let after = memory(&place, &none());
        assert_eq!(after.state, LISTED);
        assert_ne!(after, before);
    }

    #[test]
    fn any_change_of_a_name_a_byte_or_a_link_reads_differently() {
        let dir = Dir::new();
        let place = place_of(&dir);
        let folder = memory_of(&place);
        std::fs::create_dir_all(folder.join("topics")).unwrap();
        std::fs::write(folder.join("MEMORY.md"), "one").unwrap();
        std::fs::write(folder.join("topics").join("a.md"), "a").unwrap();
        let first = memory(&place, &none());
        assert_eq!(
            (first.state.as_str(), first.entries, first.bytes),
            (LISTED, 3, 4)
        );
        assert_eq!(memory(&place, &none()), first, "read twice, the same");
        // The same length, another byte.
        std::fs::write(folder.join("MEMORY.md"), "two").unwrap();
        let second = memory(&place, &none());
        assert_ne!(second, first);
        // Another name, the same bytes.
        std::fs::rename(
            folder.join("topics").join("a.md"),
            folder.join("topics").join("b.md"),
        )
        .unwrap();
        let third = memory(&place, &none());
        assert_ne!(third, second);
        // An empty folder more.
        std::fs::create_dir(folder.join("empty")).unwrap();
        assert_ne!(memory(&place, &none()), third);
        #[cfg(unix)]
        {
            let fourth = memory(&place, &none());
            std::os::unix::fs::symlink("/elsewhere", folder.join("link")).unwrap();
            let linked = memory(&place, &none());
            assert_ne!(linked, fourth);
            std::fs::remove_file(folder.join("link")).unwrap();
            std::os::unix::fs::symlink("/another", folder.join("link")).unwrap();
            assert_ne!(
                memory(&place, &none()),
                linked,
                "a link by what it points to"
            );
        }
    }

    #[test]
    fn over_the_caps_vouches_for_nothing() {
        let dir = Dir::new();
        let place = place_of(&dir);
        let folder = memory_of(&place);
        std::fs::create_dir_all(&folder).unwrap();
        for n in 0..MAX_ENTRIES {
            std::fs::write(folder.join(format!("{n}.md")), "").unwrap();
        }
        assert_eq!(memory(&place, &none()).state, LISTED, "at the cap");
        std::fs::write(folder.join("one-more.md"), "").unwrap();
        let over = memory(&place, &none());
        assert_eq!(over.state, OVER_CAP, "{over:?}");
        assert_eq!(over.digest, None);
        // Bytes: one file over the cap, read no further than it.
        let dir = Dir::new();
        let place = Place {
            config: dir.0.join("c"),
            ..place
        };
        let folder = memory_of(&place);
        std::fs::create_dir_all(&folder).unwrap();
        let file = std::fs::File::create(folder.join("big")).unwrap();
        file.set_len(MAX_BYTES).unwrap();
        assert_eq!(memory(&place, &none()).state, LISTED, "at the cap");
        file.set_len(MAX_BYTES + 1).unwrap();
        assert_eq!(memory(&place, &none()).state, OVER_CAP);
    }

    #[cfg(unix)]
    #[test]
    fn a_memory_folder_that_is_a_link_or_a_file_is_unreadable() {
        let dir = Dir::new();
        let place = place_of(&dir);
        let folder = memory_of(&place);
        std::fs::create_dir_all(folder.parent().unwrap()).unwrap();
        std::fs::create_dir_all(dir.0.join("real")).unwrap();
        std::os::unix::fs::symlink(dir.0.join("real"), &folder).unwrap();
        assert_eq!(memory(&place, &none()).state, UNREADABLE);
        std::fs::remove_file(&folder).unwrap();
        std::fs::write(&folder, "").unwrap();
        assert_eq!(memory(&place, &none()).state, UNREADABLE);
    }

    /// The state of a reading of a fresh place once `write` has written into it.
    fn state_after(write: impl Fn(&Place)) -> String {
        let dir = Dir::new();
        let place = place_of(&dir);
        std::fs::create_dir_all(&place.config).unwrap();
        std::fs::create_dir_all(place.space.join(".claude")).unwrap();
        write(&place);
        memory(&place, &none()).state
    }

    #[test]
    fn a_settings_source_that_may_turn_memory_on_or_move_it_vouches_for_nothing() {
        assert_eq!(state_after(|_| {}), ABSENT, "nothing");
        // The user settings: autoMemoryDirectory moves it.
        let user = |p: &Place| {
            std::fs::write(
                p.config.join("settings.json"),
                r#"{"autoMemoryDirectory": "/m"}"#,
            )
            .unwrap();
        };
        assert_eq!(state_after(user), SETTINGS);
        // The space's project settings, which -p loads (B1, B2), and its local ones: a memory
        // variable in any case, autoMemoryDirectory, or an escape.
        for text in [
            r#"{"env": {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "0"}}"#,
            r#"{"env": {"claude_memory_stores": "x"}}"#,
            r#"{"autoMemoryDirectory": "/m"}"#,
            r#"{"env": {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "0"}}"#,
        ] {
            for file in ["settings.json", "settings.local.json"] {
                let got = state_after(|p| {
                    std::fs::write(p.space.join(".claude").join(file), text).unwrap();
                });
                assert_eq!(got, SETTINGS, "{file}: {text}");
            }
        }
        // The legacy .claude.json: its env alone, read as JSON.
        let legacy = |text: &'static str| {
            state_after(move |p| std::fs::write(p.config.join(".claude.json"), text).unwrap())
        };
        assert_eq!(
            legacy(r#"{"env": {"CLAUDE_CODE_POST_TURN_MEMORY": "1"}}"#),
            SETTINGS
        );
        assert_eq!(
            legacy(r#"{"env": {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "0"}}"#),
            SETTINGS,
            "an escape, read as JSON"
        );
        assert_eq!(legacy("not json"), SETTINGS);
        // An env that is not an object can't be read as one (the tester's n3).
        assert_eq!(
            legacy(r#"{"env": "CLAUDE_CODE_DISABLE_AUTO_MEMORY=0"}"#),
            SETTINGS
        );
        assert_eq!(legacy(r#"{"env": ["CLAUDE_MEMORY_STORES"]}"#), SETTINGS);
        // The legacy .config.json, which 2.1.332 takes over .claude.json whenever it is not
        // empty (the tester's N8): the same reading.
        let config = |text: &'static str| {
            state_after(move |p| std::fs::write(p.config.join(".config.json"), text).unwrap())
        };
        assert_eq!(
            config(r#"{"env": {"CLAUDE_COWORK_MEMORY_PATH_OVERRIDE": "/tmp/x"}}"#),
            SETTINGS
        );
        assert_eq!(
            config(r#"{"env": {"claude_code_remote_memory_dir": "/x"}}"#),
            SETTINGS
        );
        assert_eq!(config(r#"{"env": "x"}"#), SETTINGS);
        assert_eq!(config("{"), SETTINGS);
        assert_eq!(config(r#"{"env": {"OTHER": "1"}}"#), ABSENT);
        assert_eq!(
            legacy(r#"{"env": {"OTHER": "1"}, "tips": "memory"}"#),
            ABSENT,
            "memory outside its env"
        );
        // Server-managed settings in the config directory.
        let remote = |p: &Place| {
            std::fs::write(
                p.config.join("remote-settings.json"),
                r#"{"env": {"CLAUDE_MEMORY_STORES": "x"}}"#,
            )
            .unwrap();
        };
        assert_eq!(state_after(remote), SETTINGS);
        let hybrid = |p: &Place| {
            std::fs::create_dir_all(p.config.join("state")).unwrap();
            std::fs::write(
                p.config.join("state").join("hybrid-settings-org.json"),
                r#"{"autoMemoryEnabled": true}"#,
            )
            .unwrap();
        };
        assert_eq!(state_after(hybrid), SETTINGS);
        // This machine's managed sources.
        let dir = Dir::new();
        let place = place_of(&dir);
        let managed = dir.0.join("managed");
        std::fs::create_dir_all(&managed).unwrap();
        std::fs::write(
            managed.join("managed-settings.json"),
            r#"{"env": {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "0"}}"#,
        )
        .unwrap();
        let sources = mirror::Sources::under(&managed);
        assert_eq!(memory(&place, &sources).state, SETTINGS);
        // A policy helper, whose output is policy env rlxd can't see (the tester's n2).
        std::fs::write(
            managed.join("managed-settings.json"),
            r#"{"policyHelpers": [{"command": "/opt/h"}]}"#,
        )
        .unwrap();
        assert_eq!(memory(&place, &sources).state, SETTINGS);
        // Any case: a Windows policy env name knows none (the tester's n1, as bytes).
        std::fs::write(
            managed.join("managed-settings.json"),
            r#"{"env": {"CLAUDE_CODE_DISABLE_AUTO_MeMORY": "0"}}"#,
        )
        .unwrap();
        assert_eq!(memory(&place, &sources).state, SETTINGS);
        std::fs::write(
            managed.join("managed-settings.json"),
            r#"{"env": {"A": "1"}}"#,
        )
        .unwrap();
        assert_eq!(memory(&place, &sources).state, ABSENT);
    }

    #[test]
    fn a_space_in_a_git_work_tree_vouches_for_nothing() {
        let dir = Dir::new();
        let place = place_of(&dir);
        let deep = Place {
            space: place.space.join("deep"),
            ..place.clone()
        };
        std::fs::create_dir_all(&deep.space).unwrap();
        assert_eq!(memory(&deep, &none()).state, ABSENT);
        // A worktree's .git is a file, here above the space, as a home kept in git is.
        std::fs::write(place.space.join(".git"), "gitdir: /elsewhere").unwrap();
        let seen = memory(&deep, &none());
        assert_eq!(seen.state, GIT, "{seen:?}");
        std::fs::remove_file(place.space.join(".git")).unwrap();
        std::fs::create_dir_all(deep.space.join(".git")).unwrap();
        assert_eq!(memory(&deep, &none()).state, GIT);
    }

    #[test]
    fn an_entry_that_came_went_or_changed_is_another_session_and_the_runs_own_are_not() {
        let dir = Dir::new();
        let place = place_of(&dir);
        let project = place.config.join("projects").join("-space");
        std::fs::create_dir_all(project.join("memory")).unwrap();
        std::fs::create_dir_all(project.join("run-1")).unwrap();
        std::fs::write(project.join("run-1.jsonl"), "").unwrap();
        std::fs::write(project.join("old.jsonl"), "one").unwrap();
        let long_ago = SystemTime::now() + Duration::from_secs(3600);
        let before = list(&place, "run-1");
        assert_eq!(before.entries.len(), 1, "{before:?}");
        // Its own session, and memory, written: nothing to say.
        std::fs::write(project.join("run-1.jsonl"), "more").unwrap();
        std::fs::write(project.join("run-1").join("x"), "").unwrap();
        std::fs::write(project.join("memory").join("MEMORY.md"), "").unwrap();
        let after = list(&place, "run-1");
        assert_eq!(other_session(&before, &after, long_ago, &[]), None);
        // Another's written: its size.
        std::fs::write(project.join("old.jsonl"), "one more").unwrap();
        let after = list(&place, "run-1");
        let why = other_session(&before, &after, long_ago, &[]).unwrap();
        assert!(
            why.contains("old.jsonl") && why.contains("changed"),
            "{why}"
        );
        // Gone.
        std::fs::remove_file(project.join("old.jsonl")).unwrap();
        let after = list(&place, "run-1");
        assert!(
            other_session(&before, &after, long_ago, &[])
                .unwrap()
                .contains("went")
        );
        // A new one.
        let before = list(&place, "run-1");
        std::fs::write(project.join("new.jsonl"), "").unwrap();
        let after = list(&place, "run-1");
        assert!(
            other_session(&before, &after, long_ago, &[])
                .unwrap()
                .contains("came")
        );
        // No project folder: nothing wrote there.
        let dir = Dir::new();
        let empty = list(&place_of(&dir), "run-1");
        assert_eq!(other_session(&empty, &empty, long_ago, &[]), None);
    }

    #[test]
    fn an_entry_written_as_the_run_started_is_another_session_unless_rlxd_saw_it_end() {
        let dir = Dir::new();
        let place = place_of(&dir);
        let project = place.config.join("projects").join("-space");
        std::fs::create_dir_all(project.join("run-0")).unwrap();
        std::fs::write(project.join("run-0.jsonl"), "").unwrap();
        std::fs::write(project.join("live.jsonl"), "").unwrap();
        let listing = list(&place, "run-1");
        let just_now = SystemTime::now() - Duration::from_secs(3600);
        let why = other_session(&listing, &listing, just_now, &["run-0".to_owned()]).unwrap();
        assert!(why.contains("live.jsonl"), "{why}");
        std::fs::remove_file(project.join("live.jsonl")).unwrap();
        let listing = list(&place, "run-1");
        assert!(
            other_session(&listing, &listing, just_now, &[]).is_some(),
            "run-0, not ended"
        );
        assert_eq!(
            other_session(&listing, &listing, just_now, &["run-0".to_owned()]),
            None,
            "run-0, its transcript and its folder, ended before the start"
        );
        // Written again since: whatever wrote it.
        std::fs::write(project.join("run-0.jsonl"), "resumed").unwrap();
        let after = list(&place, "run-1");
        assert!(other_session(&listing, &after, just_now, &["run-0".to_owned()]).is_some());
    }

    #[test]
    fn of_a_folder_and_a_file_in_it_both_changed_the_file_is_named() {
        // NTFS moves a folder's time when a file in it is rewritten; other systems don't.
        // Either way the file is the one named, whatever the order of the listing.
        let t0 = SystemTime::UNIX_EPOCH + Duration::from_secs(1_000);
        let t1 = t0 + Duration::from_secs(1);
        let folder = Path::new("-space").join("other").join("subagents");
        let file = folder.join("agent-1.jsonl");
        let listing = |entries: &[(&PathBuf, (u64, SystemTime))]| Listing {
            entries: entries
                .iter()
                .map(|(p, seen)| ((*p).clone(), *seen))
                .collect(),
            why: None,
        };
        let before = listing(&[(&folder, (0, t0)), (&file, (3, t0))]);
        let after = listing(&[(&folder, (0, t1)), (&file, (8, t1))]);
        let long_ago = t1 + Duration::from_secs(3600);
        let why = other_session(&before, &after, long_ago, &[]).unwrap();
        assert!(why.starts_with(&file.display().to_string()), "{why}");
        assert!(why.ends_with("changed while the run ran"), "{why}");
        // A new file in a folder that changed with it: the file came.
        let new = folder.join("agent-2.jsonl");
        let after = listing(&[(&folder, (0, t1)), (&file, (3, t0)), (&new, (1, t1))]);
        let why = other_session(&before, &after, long_ago, &[]).unwrap();
        assert!(why.starts_with(&new.display().to_string()), "{why}");
        assert!(why.ends_with("came while the run ran"), "{why}");
    }

    #[test]
    fn a_subagent_transcript_below_the_project_folder_is_listed_too() {
        // The tester's m1 on #718: another session's subagents write in its own folder.
        let dir = Dir::new();
        let place = place_of(&dir);
        let project = place.config.join("projects").join("-space");
        let subagents = project.join("other").join("subagents");
        std::fs::create_dir_all(&subagents).unwrap();
        std::fs::write(subagents.join("agent-1.jsonl"), "one").unwrap();
        let long_ago = SystemTime::now() + Duration::from_secs(3600);
        let before = list(&place, "run-1");
        let file = Path::new("-space")
            .join("other")
            .join("subagents")
            .join("agent-1.jsonl");
        assert!(before.entries.contains_key(&file), "{before:?}");
        std::fs::write(subagents.join("agent-1.jsonl"), "one more").unwrap();
        let after = list(&place, "run-1");
        let why = other_session(&before, &after, long_ago, &[]).unwrap();
        assert!(why.contains("agent-1.jsonl"), "{why}");
        // A quiet run's folder is judged by change alone, all the way down.
        let quiet = ["other".to_owned()];
        let just_now = SystemTime::now() - Duration::from_secs(3600);
        assert_eq!(other_session(&after, &after, just_now, &quiet), None);
        assert!(other_session(&after, &after, just_now, &[]).is_some());
        // The run's own folder, and memory, are not listed at all.
        std::fs::create_dir_all(project.join("run-1").join("subagents")).unwrap();
        std::fs::write(project.join("run-1").join("subagents").join("a.jsonl"), "").unwrap();
        std::fs::create_dir_all(project.join("memory")).unwrap();
        std::fs::write(project.join("memory").join("MEMORY.md"), "").unwrap();
        assert_eq!(list(&place, "run-1").entries.len(), after.entries.len());
    }

    #[test]
    fn a_project_folder_over_the_cap_or_unlisted_is_taken_as_another_session() {
        let dir = Dir::new();
        let place = place_of(&dir);
        let project = place.config.join("projects").join("-space");
        std::fs::create_dir_all(&project).unwrap();
        for n in 0..MAX_ENTRIES {
            std::fs::write(project.join(format!("{n}.jsonl")), "").unwrap();
        }
        let long_ago = SystemTime::now() + Duration::from_secs(3600);
        let whole = list(&place, "run-1");
        assert_eq!(
            other_session(&whole, &whole, long_ago, &[]),
            None,
            "at the cap"
        );
        std::fs::write(project.join("one-more.jsonl"), "").unwrap();
        let over = list(&place, "run-1");
        assert!(
            other_session(&whole, &over, long_ago, &[])
                .unwrap()
                .contains("over")
        );
        assert!(other_session(&over, &whole, long_ago, &[]).is_some());
    }

    #[test]
    fn only_two_equal_vouching_readings_and_no_other_session_are_unchanged() {
        let seen = |state: &str| MemorySeen {
            state: state.to_owned(),
            entries: 0,
            bytes: 0,
            digest: Some("d".to_owned()),
            why: None,
        };
        let start = |before: Option<MemorySeen>, after: Option<MemorySeen>, other: Option<bool>| {
            BinaryStart {
                memory_before: before,
                memory_after: after,
                other_session: other,
                ..BinaryStart::default()
            }
        };
        assert!(unchanged(&start(
            Some(seen(ABSENT)),
            Some(seen(ABSENT)),
            Some(false)
        )));
        assert!(unchanged(&start(
            Some(seen(LISTED)),
            Some(seen(LISTED)),
            Some(false)
        )));
        assert!(!unchanged(&start(
            Some(seen(ABSENT)),
            Some(seen(LISTED)),
            Some(false)
        )));
        assert!(!unchanged(&start(
            Some(seen(LISTED)),
            Some(seen(LISTED)),
            Some(true)
        )));
        assert!(!unchanged(&start(
            Some(seen(LISTED)),
            Some(seen(LISTED)),
            None
        )));
        assert!(
            !unchanged(&start(Some(seen(LISTED)), None, Some(false))),
            "never seen end"
        );
        assert!(!unchanged(&start(None, Some(seen(LISTED)), Some(false))));
        for state in [OVER_CAP, UNREADABLE, SETTINGS, GIT] {
            assert!(
                !unchanged(&start(Some(seen(state)), Some(seen(state)), Some(false))),
                "{state}"
            );
        }
        let mut other = seen(LISTED);
        other.digest = Some("e".to_owned());
        assert!(!unchanged(&start(
            Some(seen(LISTED)),
            Some(other),
            Some(false)
        )));
    }
}
