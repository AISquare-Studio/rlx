//! Whether Claude Code may have been installed from a downloads mirror (task #58, the
//! manager's ruling on #5816, B2): the one install source [`super::erase_layouts`]'s
//! evidence does not cover. A FedStart mirror's builds were never read, so a run whose
//! Claude Code may have come from one is not proven to build no storage backend, and
//! `space.erase` keeps `storage_backend_unverified` for it. Since #5848 this is the second
//! line: each start's binary is proven by its own hash first ([`super::binary`]), which no
//! mirror, nor an updater under another config directory, can get past.
//!
//! **Where Claude Code reads the setting** (2.1.332, chunk-t6vcmx11.js, quoted exactly):
//! `function e(){return he("policySettings")?.downloadsMirrorUrl??cy()?.downloadsMirrorUrl}`,
//! the managed (policy) tier and its admin sources alone; its schema says "Only read from
//! managed (policy) settings", never user, project, local or `--settings`, and no
//! environment variable names it. Those sources (chunk-w5bjrt72.js, chunk-ybcm27m2.js,
//! chunk-hbrwk192.js), each looked at here:
//!
//! - server-managed settings, kept by Claude Code in the run's own config directory as
//!   `remote-settings.json`, and under an organization's sign-in its hybrid cache,
//!   `state/hybrid-settings<suffix>.json` there (chunk-hbrwk192.js: `function CVr(){{let
//!   e=Ua();if(e!==null)return Un(e,"state",`hybrid-settings${xH()}.json`)}return null}`,
//!   `Ua()` the config directory), whose filter keeps keys by the settings schema, so may
//!   keep this one: every `state/hybrid-settings*` file is read;
//! - `managed-settings.json` and the files of `managed-settings.d/` in
//!   `/Library/Application Support/ClaudeCode` (macOS), `/etc/claude-code` (Linux) or
//!   `C:\Program Files\ClaudeCode` (Windows), and under WSL the Windows one through
//!   `/mnt/c/Program Files/ClaudeCode`;
//! - MDM: the macOS managed preferences `com.anthropic.claudecode.plist`, device-level in
//!   `/Library/Managed Preferences/` and each user's below it; on Windows the `Settings`
//!   value of `HKLM\SOFTWARE\Policies\ClaudeCode` and `HKCU\SOFTWARE\Policies\ClaudeCode`.
//!
//! **The rule, failing closed.** The flag stays when any of them names `downloadsMirrorUrl`,
//! or a policy helper (`policyHelper`, `policyHelpers`: a command whose output rlxd can't
//! see), or is there but can't be read. A source is read as bytes, the names looked for in
//! ASCII and UTF-16 either way round; one holding a JSON `\u` escape, an XML `&#` entity or a CDATA section,
//! which could spell a name another way, counts as unreadable, as 2.1.332 itself refuses a
//! `\u` in a key it guards. Under WSL, where Claude Code may also read the
//! Windows registry through `reg.exe`, which rlxd does not run, it stays too. The sources
//! are read when the space is erased: a mirror setting removed since an install from it is
//! not seen.

use std::path::{Path, PathBuf};

/// What keeps the flag: a key name, in any source, as bytes. `policyHelper` also finds
/// `policyHelpers`.
const NAMES: [&str; 2] = ["downloadsMirrorUrl", "policyHelper"];

/// Claude Code's managed preferences domain, on macOS.
const PLIST: &str = "com.anthropic.claudecode.plist";

/// The sources a machine's managed tier is read from, as paths.
#[derive(Clone, Debug, Default)]
pub struct Sources {
    /// Files read whole: `managed-settings.json`s and MDM plists.
    pub files: Vec<PathBuf>,
    /// Folders whose every file is read: `managed-settings.d`.
    pub dirs: Vec<PathBuf>,
    /// Folders whose every subfolder may hold a per-user [`PLIST`].
    pub per_user: Vec<PathBuf>,
    /// Whether the Windows registry's policy keys are read too.
    pub registry: bool,
    /// A sign that Claude Code may read a source rlxd can't, such as WSL's `reg.exe`.
    pub unreadable: Option<PathBuf>,
}

impl Sources {
    /// This machine's. A test build reads only the managed files under
    /// `RLXD_TEST_MANAGED_ROOT` when it is set, never the machine's own.
    pub fn machine() -> Self {
        #[cfg(feature = "debug-methods")]
        if let Some(root) = std::env::var_os("RLXD_TEST_MANAGED_ROOT") {
            return Self::under(Path::new(&root));
        }
        Self::system()
    }

    /// A managed folder's files under `root`, as a machine's would be, and nothing else.
    #[cfg(any(test, feature = "debug-methods"))]
    pub fn under(root: &Path) -> Self {
        Self {
            files: vec![root.join("managed-settings.json")],
            dirs: vec![root.join("managed-settings.d")],
            ..Self::default()
        }
    }

    /// The system's own paths, as Claude Code reads them.
    fn system() -> Self {
        let mut sources = Self::default();
        let managed = |dir: &Path, sources: &mut Self| {
            sources.files.push(dir.join("managed-settings.json"));
            sources.dirs.push(dir.join("managed-settings.d"));
        };
        if cfg!(target_os = "macos") {
            managed(
                Path::new("/Library/Application Support/ClaudeCode"),
                &mut sources,
            );
            let preferences = Path::new("/Library/Managed Preferences");
            sources.files.push(preferences.join(PLIST));
            sources.per_user.push(preferences.to_owned());
        } else if cfg!(windows) {
            managed(Path::new(r"C:\Program Files\ClaudeCode"), &mut sources);
            sources.registry = true;
        } else {
            managed(Path::new("/etc/claude-code"), &mut sources);
            managed(Path::new("/mnt/c/Program Files/ClaudeCode"), &mut sources);
            let reg = Path::new("/mnt/c/Windows/System32/reg.exe");
            if reg.exists() {
                sources.unreadable = Some(reg.to_owned());
            }
        }
        sources
    }
}

/// Why the runs whose config directories are `homes` may have run a Claude Code installed
/// from a downloads mirror, or `None` when no source says so.
pub fn why(homes: &[PathBuf], sources: &Sources) -> Option<String> {
    if let Some(path) = &sources.unreadable {
        return Some(format!(
            "Claude Code may read managed settings through {}, which rlxd does not run",
            path.display()
        ));
    }
    let files = homes
        .iter()
        .map(|home| home.join("remote-settings.json"))
        .chain(sources.files.iter().cloned());
    for file in files {
        if let Some(why) = file_says(&file) {
            return Some(why);
        }
    }
    // An organization's hybrid settings cache, each suffix of it.
    for home in homes {
        if let Some(why) = each_file(&home.join("state"), |path| {
            let hybrid = path
                .file_name()
                .is_some_and(|name| name.to_string_lossy().starts_with("hybrid-settings"));
            hybrid.then(|| file_says(path)).flatten()
        }) {
            return Some(why);
        }
    }
    for dir in &sources.dirs {
        if let Some(why) = each_file(dir, file_says) {
            return Some(why);
        }
    }
    for dir in &sources.per_user {
        if let Some(why) = each_file(dir, |path| {
            path.is_dir()
                .then(|| file_says(&path.join(PLIST)))
                .flatten()
        }) {
            return Some(why);
        }
    }
    if sources.registry {
        return registry::why(&NAMES);
    }
    None
}

/// The forms a name may take in a source's bytes: ASCII, and UTF-16 either way round (a
/// registry string, a binary plist's non-ASCII strings).
fn forms(text: &str) -> [Vec<u8>; 3] {
    [
        text.as_bytes().to_vec(),
        text.encode_utf16().flat_map(u16::to_le_bytes).collect(),
        text.encode_utf16().flat_map(u16::to_be_bytes).collect(),
    ]
}

/// What `bytes` say: which of [`NAMES`] they name, or that they hold an escape that could
/// spell one another way (a JSON `\u`, an XML `&#` or `<![CDATA[`), so can't be read as
/// bytes.
#[cfg(test)]
fn names_one(bytes: &[u8]) -> Option<&'static str> {
    names_in(bytes, &NAMES)
}

/// [`names_one`] for the names `names`.
fn names_in<'a>(bytes: &[u8], names: &[&'a str]) -> Option<&'a str> {
    if let Some(name) = names
        .iter()
        .copied()
        .find(|name| forms(name).iter().any(|form| contains(bytes, form)))
    {
        return Some(name);
    }
    ["\\u", "&#", "<![CDATA["]
        .into_iter()
        .find(|escape| forms(escape).iter().any(|form| contains(bytes, form)))
        .map(|_| "an escape, so the names in it can't be read as written")
}

fn contains(haystack: &[u8], needle: &[u8]) -> bool {
    haystack
        .windows(needle.len())
        .any(|window| window == needle)
}

/// What the file at `path` says: `None` when it is absent or names none of [`NAMES`].
fn file_says(path: &Path) -> Option<String> {
    file_names(path, &NAMES)
}

/// What the file at `path` says of `names`: `None` when it is absent or names none.
fn file_names(path: &Path, names: &[&str]) -> Option<String> {
    match std::fs::read(path) {
        Ok(bytes) => names_in(&bytes, names).map(|name| format!("{} names {name}", path.display())),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
        Err(e) => Some(format!("{} could not be read: {e}", path.display())),
    }
}

/// The key that moves Claude Code's auto-memory out of the project's folder.
const MEMORY_DIRECTORY: &str = "autoMemoryDirectory";

/// What, in a settings source, may turn Claude Code's memory back on or move it (#68; the
/// tester's B1 and B2 on #718), looked for in any case: every memory variable of 2.1.332
/// holds it (`CLAUDE_CODE_DISABLE_AUTO_MEMORY`, `CLAUDE_MEMORY_STORES`,
/// `CLAUDE_CODE_POST_TURN_MEMORY*`, `CLAUDE_CODE_REMOTE_MEMORY_DIR`,
/// `CLAUDE_COWORK_MEMORY_PATH_OVERRIDE`, `CLAUDE_CODE_MEMORY_API_*`, and the rest), as do
/// the settings `autoMemoryDirectory` and `autoMemoryEnabled`. A source that mentions
/// memory at all, any other way included, is taken as naming it.
const MEMORY: &str = "memory";

/// A policy helper (`policyHelper`, `policyHelpers`), lower-cased: a command whose output
/// is policy settings, its `env` among them, which rlxd can't see (the tester's n2 on
/// #718). A source naming one vouches for nothing either.
const POLICY_HELPER: &str = "policyhelper";

/// Why Claude Code's memory of the space may hold the runs' data, which rlxd neither
/// erases nor can rule out (#68, the manager's rulings on it): the space's memory folder,
/// `projects/<folder>/memory/`, in any run's config directory `homes`, for any of its
/// project folder names `folders`; the space in a git work tree ([`git_why`]); or a
/// settings source that may turn memory on or move it ([`memory_settings_why`]). `None`
/// when none says so.
pub fn memory_why(
    homes: &[PathBuf],
    folders: &[String],
    space: &Path,
    sources: &Sources,
) -> Option<String> {
    for home in homes {
        for folder in folders {
            let memory = home.join("projects").join(folder).join("memory");
            match std::fs::symlink_metadata(&memory) {
                Ok(_) => return Some(format!("{} is there", memory.display())),
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
                Err(e) => return Some(format!("{} could not be read: {e}", memory.display())),
            }
        }
    }
    git_why(space).or_else(|| memory_settings_why(homes, space, sources))
}

/// Why rlxd can't tell where Claude Code keeps its memory of `space` (#68; the tester's B3
/// on #718): the space, or a folder above it, as given or resolved, holds `.git` (a folder
/// or a file). 2.1.332 keys its memory folder on the repository's canonical root
/// (worktrees resolved), the name capped at 200 characters and a hash, not on the space:
/// rlxd does not compute that key (a later item), so a space in a git work tree is never
/// vouched for. `None` when none holds one.
pub fn git_why(space: &Path) -> Option<String> {
    let resolved = std::fs::canonicalize(space).ok();
    for start in std::iter::once(space.to_path_buf()).chain(resolved) {
        for folder in start.ancestors() {
            let git = folder.join(".git");
            match std::fs::symlink_metadata(&git) {
                Ok(_) => {
                    return Some(format!(
                        "{} is there: Claude Code keeps the space's memory under its \
                         repository's root",
                        git.display()
                    ));
                }
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
                Err(e) => return Some(format!("{} could not be read: {e}", git.display())),
            }
        }
    }
    None
}

/// Why Claude Code's memory may be on, or somewhere rlxd does not look, for a run in
/// `space` whose config directories are `homes`, whatever rlxd set (#68; the tester's B1
/// and B2 on #718). 2.1.332 applies the legacy global config's env first (`.config.json`
/// when it is not empty, else `.claude.json`), then each enabled
/// source's env in order (project settings, rlxd's own `--settings`, policy), and reads
/// `autoMemoryDirectory` from policy, `--settings`, project, local and user settings. So:
///
/// - the legacy global config's `env` ([`global_configs`]) names a memory variable;
/// - the space's settings, `<space>/.claude/settings.json` (loaded for `-p` runs) or
///   `settings.local.json`, mention [`MEMORY`] or a [`POLICY_HELPER`];
/// - a policy source does: server-managed settings (`remote-settings.json` and the hybrid
///   cache `state/hybrid-settings*` in the config directory), or this machine's managed
///   sources, the Windows policy registry's value read in any case too;
/// - the user settings, `<config>/settings.json`, name `autoMemoryDirectory`;
/// - or one of them can't be read (an escape included, as for the mirror).
pub fn memory_settings_why(homes: &[PathBuf], space: &Path, sources: &Sources) -> Option<String> {
    if let Some(path) = &sources.unreadable {
        return Some(format!(
            "Claude Code may read managed settings through {}, which rlxd does not run",
            path.display()
        ));
    }
    for home in homes {
        for file in global_configs(home) {
            if let Some(why) = legacy_env_why(&file) {
                return Some(why);
            }
        }
        if let Some(why) = file_names(&home.join("settings.json"), &[MEMORY_DIRECTORY]) {
            return Some(why);
        }
        if let Some(why) = file_memory(&home.join("remote-settings.json")) {
            return Some(why);
        }
        if let Some(why) = each_file(&home.join("state"), |path| {
            let hybrid = path
                .file_name()
                .is_some_and(|name| name.to_string_lossy().starts_with("hybrid-settings"));
            hybrid.then(|| file_memory(path)).flatten()
        }) {
            return Some(why);
        }
    }
    let local = space.join(".claude");
    for file in [
        local.join("settings.json"),
        local.join("settings.local.json"),
    ]
    .iter()
    .chain(&sources.files)
    {
        if let Some(why) = file_memory(file) {
            return Some(why);
        }
    }
    for dir in &sources.dirs {
        if let Some(why) = each_file(dir, file_memory) {
            return Some(why);
        }
    }
    for dir in &sources.per_user {
        if let Some(why) = each_file(dir, |path| {
            path.is_dir()
                .then(|| file_memory(&path.join(PLIST)))
                .flatten()
        }) {
            return Some(why);
        }
    }
    // Windows' environment names know no case, nor does Claude Code's reading of them
    // there: the value's bytes are read lower-cased, as a file's are (the tester's n1).
    if sources.registry {
        return registry::says(|bytes| memory_in(bytes).map(|said| format!("names {said}")));
    }
    None
}

/// The legacy global config Claude Code may read for the config directory `home`, whose
/// `env` it applies first: `<home>/.claude.json`; `<home>/.config.json`, which 2.1.332's
/// `rE()` takes over it whenever it is not empty (the tester's N8 on #718); and
/// `~/.claude.json` when `home` is the default `~/.claude` (no `CLAUDE_CONFIG_DIR`). Each
/// is read, whichever Claude Code takes.
fn global_configs(home: &Path) -> Vec<PathBuf> {
    let mut files = vec![home.join(".claude.json"), home.join(".config.json")];
    if let Some(user) = std::env::home_dir()
        && home == user.join(".claude")
    {
        files.push(user.join(".claude.json"));
    }
    files
}

/// Why the legacy global config at `path` may set a memory variable: a key of its `env`
/// holds [`MEMORY`], in any case, or it can't be read as JSON. `None` when it is absent, or
/// its `env` names none.
fn legacy_env_why(path: &Path) -> Option<String> {
    let bytes = match std::fs::read(path) {
        Ok(bytes) => bytes,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return None,
        Err(e) => return Some(format!("{} could not be read: {e}", path.display())),
    };
    let config: serde_json::Value = match serde_json::from_slice(&bytes) {
        Ok(config) => config,
        Err(e) => return Some(format!("{} could not be read as JSON: {e}", path.display())),
    };
    match config.get("env") {
        None | Some(serde_json::Value::Null) => None,
        Some(serde_json::Value::Object(env)) => env
            .keys()
            .find(|key| key.to_ascii_lowercase().contains(MEMORY))
            .map(|key| format!("{}'s env names {key}", path.display())),
        Some(_) => Some(format!("{}'s env is not an object", path.display())),
    }
}

/// What `bytes` say of Claude Code's memory: that they mention [`MEMORY`] or a
/// [`POLICY_HELPER`], in any case and in any of [`forms`], or hold an escape that could
/// spell one another way.
fn memory_in(bytes: &[u8]) -> Option<&'static str> {
    names_in(bytes, &[]).or_else(|| names_in(&bytes.to_ascii_lowercase(), &[MEMORY, POLICY_HELPER]))
}

/// What the file at `path` says of Claude Code's memory ([`memory_in`]): `None` when it is
/// absent or mentions none.
fn file_memory(path: &Path) -> Option<String> {
    match std::fs::read(path) {
        Ok(bytes) => memory_in(&bytes).map(|said| format!("{} names {said}", path.display())),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
        Err(e) => Some(format!("{} could not be read: {e}", path.display())),
    }
}

/// The first thing `look` says of an entry of the folder `dir`: `None` when the folder is
/// absent or says nothing; that it couldn't be listed, when it couldn't.
fn each_file(dir: &Path, look: impl Fn(&Path) -> Option<String>) -> Option<String> {
    let entries = match std::fs::read_dir(dir) {
        Ok(entries) => entries,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return None,
        Err(e) => return Some(format!("{} could not be listed: {e}", dir.display())),
    };
    for entry in entries {
        match entry {
            Ok(entry) => {
                if let Some(why) = look(&entry.path()) {
                    return Some(why);
                }
            }
            Err(e) => return Some(format!("{} could not be listed: {e}", dir.display())),
        }
    }
    None
}

#[cfg(windows)]
mod registry {
    //! Reads two registry values: the FFI calls are the module's only unsafe code.
    #![allow(unsafe_code)]

    use windows_sys::Win32::Foundation::{ERROR_FILE_NOT_FOUND, ERROR_SUCCESS};
    use windows_sys::Win32::System::Registry::{
        HKEY, HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, RRF_RT_ANY, RegGetValueW,
    };

    fn wide(text: &str) -> Vec<u16> {
        text.encode_utf16().chain(std::iter::once(0)).collect()
    }

    /// What the `Settings` value of each policy key says of `names`.
    pub fn why(names: &[&str]) -> Option<String> {
        says(|bytes| super::names_in(bytes, names).map(|key| format!("names {key}")))
    }

    /// What the `Settings` value of each policy key says, as `look` reads its bytes.
    pub fn says(look: impl Fn(&[u8]) -> Option<String>) -> Option<String> {
        for (root, name) in [
            (HKEY_LOCAL_MACHINE, r"HKLM\SOFTWARE\Policies\ClaudeCode"),
            (HKEY_CURRENT_USER, r"HKCU\SOFTWARE\Policies\ClaudeCode"),
        ] {
            match read(root) {
                Ok(None) => {}
                Ok(Some(bytes)) => {
                    if let Some(said) = look(&bytes) {
                        return Some(format!("{name}'s Settings {said}"));
                    }
                }
                Err(code) => {
                    return Some(format!(
                        "{name}'s Settings could not be read (error {code})"
                    ));
                }
            }
        }
        None
    }

    /// The `Settings` value under `root`'s policy key, as bytes: `None` when the key or the
    /// value is absent.
    fn read(root: HKEY) -> Result<Option<Vec<u8>>, u32> {
        let key = wide(r"SOFTWARE\Policies\ClaudeCode");
        let value = wide("Settings");
        let mut size = 0u32;
        // SAFETY: the key and value names are NUL-terminated and live through the call; a
        // null data pointer asks only for the size.
        let status = unsafe {
            RegGetValueW(
                root,
                key.as_ptr(),
                value.as_ptr(),
                RRF_RT_ANY,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                &mut size,
            )
        };
        if status == ERROR_FILE_NOT_FOUND {
            return Ok(None);
        }
        if status != ERROR_SUCCESS {
            return Err(status);
        }
        let mut data = vec![0u8; size as usize];
        // SAFETY: `data` holds `size` bytes, which the call writes at most.
        let status = unsafe {
            RegGetValueW(
                root,
                key.as_ptr(),
                value.as_ptr(),
                RRF_RT_ANY,
                std::ptr::null_mut(),
                data.as_mut_ptr().cast(),
                &mut size,
            )
        };
        match status {
            ERROR_SUCCESS => {
                data.truncate(size as usize);
                Ok(Some(data))
            }
            ERROR_FILE_NOT_FOUND => Ok(None),
            other => Err(other),
        }
    }
}

#[cfg(not(windows))]
mod registry {
    pub fn why(_names: &[&str]) -> Option<String> {
        None
    }

    pub fn says(_look: impl Fn(&[u8]) -> Option<String>) -> Option<String> {
        None
    }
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
                "rlxd-mirror-{}-{}",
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

    fn sources(root: &Path) -> Sources {
        Sources {
            files: vec![
                root.join("managed/managed-settings.json"),
                root.join("prefs").join(PLIST),
            ],
            dirs: vec![root.join("managed/managed-settings.d")],
            per_user: vec![root.join("prefs")],
            registry: false,
            unreadable: None,
        }
    }

    const MIRROR: &str =
        r#"{"downloadsMirrorUrl": "https://claude.fedstart.com/claude-downloads"}"#;

    #[test]
    fn nothing_there_or_nothing_named_keeps_nothing() {
        let dir = Dir::new();
        let home = dir.0.join("claude");
        assert_eq!(why(std::slice::from_ref(&home), &sources(&dir.0)), None);
        std::fs::create_dir_all(dir.0.join("managed/managed-settings.d")).unwrap();
        std::fs::create_dir_all(&home).unwrap();
        std::fs::write(home.join("remote-settings.json"), r#"{"model": "x"}"#).unwrap();
        std::fs::write(dir.0.join("managed/managed-settings.json"), "{}").unwrap();
        std::fs::write(dir.0.join("managed/managed-settings.d/10.json"), "{}").unwrap();
        assert_eq!(why(&[home], &sources(&dir.0)), None);
    }

    #[test]
    fn every_source_that_names_the_mirror_or_a_helper_keeps_the_flag() {
        let cases: [(&str, &[u8]); 6] = [
            ("claude/remote-settings.json", MIRROR.as_bytes()),
            ("managed/managed-settings.json", MIRROR.as_bytes()),
            ("managed/managed-settings.d/20-gov.json", MIRROR.as_bytes()),
            (
                "managed/managed-settings.json",
                br#"{"policyHelpers": [{"command": "x"}]}"#,
            ),
            (
                "prefs/com.anthropic.claudecode.plist",
                b"bplist00\xd1\x01\x02_\x12downloadsMirrorUrl",
            ),
            (
                "prefs/sam/com.anthropic.claudecode.plist",
                MIRROR.as_bytes(),
            ),
        ];
        for (file, bytes) in cases {
            let dir = Dir::new();
            let path = dir.0.join(file);
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            std::fs::write(&path, bytes).unwrap();
            let said = why(&[dir.0.join("claude")], &sources(&dir.0));
            assert!(said.is_some(), "{file}");
        }
        let utf16: Vec<u8> = MIRROR.encode_utf16().flat_map(u16::to_le_bytes).collect();
        assert_eq!(names_one(&utf16), Some("downloadsMirrorUrl"));
    }

    #[test]
    fn an_organizations_hybrid_settings_cache_is_read_every_suffix() {
        let dir = Dir::new();
        let home = dir.0.join("claude");
        std::fs::create_dir_all(home.join("state")).unwrap();
        std::fs::write(home.join("state/hybrid-organization-lock.json"), MIRROR).unwrap();
        assert_eq!(
            why(std::slice::from_ref(&home), &sources(&dir.0)),
            None,
            "the lock is not a settings cache"
        );
        for name in ["hybrid-settings.json", "hybrid-settings-staging.json"] {
            std::fs::write(home.join("state").join(name), MIRROR).unwrap();
            let said = why(std::slice::from_ref(&home), &sources(&dir.0)).unwrap();
            assert!(said.contains(name), "{said}");
            std::fs::remove_file(home.join("state").join(name)).unwrap();
        }
    }

    #[test]
    fn memory_and_a_policy_helper_are_read_in_any_case_in_ascii_and_utf16() {
        // A registry value is UTF-16, and Windows' environment names know no case (the
        // tester's n1 on #718); a policy helper's output is policy env (n2).
        let le =
            |text: &str| -> Vec<u8> { text.encode_utf16().flat_map(u16::to_le_bytes).collect() };
        let be =
            |text: &str| -> Vec<u8> { text.encode_utf16().flat_map(u16::to_be_bytes).collect() };
        for text in [
            r#"{"env": {"CLAUDE_CODE_DISABLE_AUTO_MeMORY": "0"}}"#,
            r#"{"env": {"claude_memory_stores": "x"}}"#,
            r#"{"policyHelper": {"command": "/opt/h"}}"#,
            r#"{"POLICYHELPERS": []}"#,
        ] {
            assert!(memory_in(text.as_bytes()).is_some(), "{text}");
            assert!(memory_in(&le(text)).is_some(), "le {text}");
            assert!(memory_in(&be(text)).is_some(), "be {text}");
        }
        let none = r#"{"env": {"OTHER": "1"}}"#;
        assert!(memory_in(none.as_bytes()).is_none());
        assert!(memory_in(&le(none)).is_none());
    }

    #[test]
    fn an_escape_that_could_spell_a_name_counts_as_unreadable() {
        // The key written with JSON escapes; an XML plist's character reference; UTF-16BE.
        let escaped =
            br#"{"downloads\u004DirrorUrl": "https://claude.fedstart.com/claude-downloads"}"#;
        assert!(!escaped.windows(18).any(|w| w == b"downloadsMirrorUrl"));
        assert!(names_one(escaped).is_some());
        assert!(names_one(b"<key>downloads&#77;irrorUrl</key>").is_some());
        // A CDATA split, which plutil reads as the one key (#5848).
        assert!(names_one(b"<key>downloads<![CDATA[Mirror]]>Url</key>").is_some());
        let be: Vec<u8> = "downloadsMirrorUrl"
            .encode_utf16()
            .flat_map(u16::to_be_bytes)
            .collect();
        assert_eq!(names_one(&be), Some("downloadsMirrorUrl"));
        assert_eq!(names_one(br#"{"model": "opus", "env": {"A": "b"}}"#), None);
    }

    #[test]
    fn a_source_rlxd_cannot_read_keeps_the_flag() {
        let dir = Dir::new();
        let mut unreadable = sources(&dir.0);
        unreadable.unreadable = Some(dir.0.join("reg.exe"));
        assert!(why(&[], &unreadable).is_some(), "WSL's reg.exe");
        // A file that is there but is a folder can't be read as one.
        std::fs::create_dir_all(dir.0.join("managed/managed-settings.json")).unwrap();
        let said = why(&[], &sources(&dir.0)).unwrap();
        assert!(said.contains("could not be read"), "{said}");
    }

    #[test]
    fn the_machines_sources_are_the_evidenced_ones() {
        let machine = Sources::system();
        let files: Vec<String> = machine
            .files
            .iter()
            .map(|p| p.display().to_string())
            .collect();
        if cfg!(target_os = "macos") {
            assert_eq!(
                files,
                [
                    "/Library/Application Support/ClaudeCode/managed-settings.json",
                    "/Library/Managed Preferences/com.anthropic.claudecode.plist"
                ]
            );
            assert!(!machine.registry);
        } else if cfg!(windows) {
            assert_eq!(
                files,
                [r"C:\Program Files\ClaudeCode\managed-settings.json"]
            );
            assert!(machine.registry);
        } else {
            assert_eq!(
                files,
                [
                    "/etc/claude-code/managed-settings.json",
                    "/mnt/c/Program Files/ClaudeCode/managed-settings.json"
                ]
            );
        }
    }
}
