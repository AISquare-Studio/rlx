//! Spaces (handoff 0.10.3, 2.5): a home for runs that is not a project folder.
//! `space.ensure {name}` makes `<home>/spaces/<name>/`; `space.erase {name}` deletes it,
//! the Claude Code sessions of its runs, and rlxd's records of them.

use schemars::JsonSchema;
use serde::{Deserialize, Deserializer, Serialize, Serializer, de};
use serde_json::Value;

use crate::Data;
use crate::check::Invalid;

/// The space a run works in when it names none.
pub const DEFAULT_SPACE: &str = "default";

/// The longest space name.
pub const MAX_SPACE_NAME: usize = 64;

/// The pattern a space name matches, besides being at most [`MAX_SPACE_NAME`] bytes and
/// not one of Windows' device names.
pub const SPACE_NAME_PATTERN: &str = r"^[a-z0-9][a-z0-9_-]*(\.[a-z0-9_-]+)*$";

/// Whether `name` may name a space: 1 to 64 of lower-case ASCII letters, digits, `-`, `_`
/// and `.`, starting with a letter or digit, with no `..` and no `.` at the end, and not a
/// name Windows keeps for a device (`con`, `nul`, `com1`, …, also with an extension). It
/// names a folder, so it holds no separator and no way up, and two names never name one
/// folder on a file system that ignores case.
pub fn check_name(field: &str, name: &str) -> Result<(), Invalid> {
    let rule = "a space name is 1 to 64 lower-case letters, digits, '-', '_' and '.', \
                starting with a letter or digit, with no '..', no '.' at the end, and not \
                a Windows device name";
    let shaped = !name.is_empty()
        && name.len() <= MAX_SPACE_NAME
        && name.as_bytes()[0].is_ascii_alphanumeric()
        && name
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b"-_.".contains(&b))
        && !name.contains("..")
        && !name.ends_with('.');
    if !shaped {
        return Err(Invalid::new(field, format!("{rule}, not {name:?}")));
    }
    let stem = name.split('.').next().unwrap_or(name);
    let device = matches!(stem, "con" | "prn" | "aux" | "nul")
        || ((stem.starts_with("com") || stem.starts_with("lpt"))
            && stem.len() == 4
            && stem.as_bytes()[3].is_ascii_digit());
    if device {
        return Err(Invalid::new(field, format!("{rule}: {name:?} is one")));
    }
    Ok(())
}

/// `space.ensure`'s and `space.erase`'s params: the space, by name.
///
/// ```json
/// {"name": "default"}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, JsonSchema)]
#[schemars(title = "SpaceParams")]
#[non_exhaustive]
pub struct SpaceParams {
    /// The space: 1 to 64 lower-case letters, digits, `-`, `_` and `.`, starting with a
    /// letter or digit, with no `..`, no `.` at the end, and not a Windows device name
    /// such as `con` or `nul`.
    #[schemars(
        regex(pattern = r"^[a-z0-9][a-z0-9_-]*(\.[a-z0-9_-]+)*$"),
        length(max = 64)
    )]
    pub name: String,
}

/// The serde code of `SpaceParams`'s fields, unchecked: see `UncheckedRunStart`.
#[derive(Serialize, Deserialize)]
#[serde(remote = "SpaceParams")]
struct UncheckedSpace {
    name: String,
}

impl SpaceParams {
    /// The space `name`, or why that can't name one.
    pub fn new(name: impl Into<String>) -> Result<Self, Invalid> {
        let params = Self { name: name.into() };
        params.validate()?;
        Ok(params)
    }

    /// Whether the name keeps the rule of [`check_name`].
    pub fn validate(&self) -> Result<(), Invalid> {
        check_name("name", &self.name)
    }
}

impl Serialize for SpaceParams {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        self.validate().map_err(serde::ser::Error::custom)?;
        UncheckedSpace::serialize(self, serializer)
    }
}

impl<'de> Deserialize<'de> for SpaceParams {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let object = Data::deserialize(deserializer)?;
        let params =
            UncheckedSpace::deserialize(Value::Object(object)).map_err(de::Error::custom)?;
        params.validate().map_err(de::Error::custom)?;
        Ok(params)
    }
}

/// `space.ensure`'s reply: the space's folder, made if it was not there.
///
/// ```json
/// {"name": "default", "path": "/Users/u/.aisquare/spaces/default"}
/// ```
///
/// The folder is the runs' working directory. It holds an empty project
/// `.claude/settings.json`, so that `--setting-sources project` has a project, and
/// nothing else of rlxd's: it is not a git repository and not an onboarded project.
/// `path` is absolute and resolved, as the runs' Claude Code reports its `cwd`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[schemars(title = "SpaceEnsureData")]
#[non_exhaustive]
pub struct SpaceEnsureData {
    /// The space.
    pub name: String,
    /// Its folder.
    pub path: String,
}

impl SpaceEnsureData {
    /// The space `name`, at `path`.
    pub fn new(name: impl Into<String>, path: impl Into<String>) -> Self {
        Self {
            name: name.into(),
            path: path.into(),
        }
    }
}

/// `space.erase`'s reply: every path it removed, the links inside the space that went as
/// links, and the runs whose session files beyond the transcript it left, unverified. It
/// refuses with `runs_live` while a run in the space is queued or running (or being
/// started), with `erase_in_progress` while another erase of it runs, and with
/// `link_refused` when a link is on the way to what it removes (`<home>/spaces`, the
/// space, a Claude Code config directory, its `projects` or the space's folder there,
/// its `file-history`, `tasks`, `session-env` or `debug`), and removes nothing then.
///
/// Besides each run's transcript, `projects/<folder>/<run_id>.jsonl`, it removes the
/// files Claude Code keeps for that one session, keyed on its session id (the run's
/// `run_id`), under the config directory the run ran on: its `projects/<folder>/<run_id>/`
/// (subagent transcripts, tool results), `file-history/<run_id>/`, `tasks/<run_id>/`,
/// `session-env/<run_id>/` and `debug/<run_id>.txt`. It does so only where rlxd has read,
/// in that Claude Code version's own code, that it keeps them there: for a run whose
/// Claude Code version it has no such evidence for, only the transcript goes, and the run
/// is named in `skipped_unverified`.
///
/// ```json
/// {"removed": ["/Users/u/.aisquare/spaces/default",
///              "/Users/u/.claude/projects/-Users-u--aisquare-spaces-default/<run_id>.jsonl",
///              "/Users/u/.claude/file-history/<run_id>"],
///  "skipped_unverified": [{"run_id": "<another run_id>", "claude_versions": ["2.1.299"]}]}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[schemars(title = "SpaceEraseData")]
#[non_exhaustive]
pub struct SpaceEraseData {
    /// The paths removed: the space's folder, its runs' session files, and rlxd's records
    /// of its runs.
    pub removed: Vec<String>,
    /// Every link that was inside the space, removed as a link: what it named is left as
    /// it was. Named under the space's resolved path, as `removed` names the space.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub links: Vec<String>,
    /// The runs whose session files beyond the transcript were left, because rlxd has no
    /// evidence of where the Claude Code version they ran on keeps them.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub skipped_unverified: Vec<EraseSkipped>,
}

impl SpaceEraseData {
    /// The reply that names `removed`, and the `links` that went as links.
    pub fn new(removed: Vec<String>, links: Vec<String>) -> Self {
        Self {
            removed,
            links,
            skipped_unverified: Vec::new(),
        }
    }

    /// This reply, naming the runs whose session files beyond the transcript were left.
    #[must_use]
    pub fn with_skipped(mut self, skipped_unverified: Vec<EraseSkipped>) -> Self {
        self.skipped_unverified = skipped_unverified;
        self
    }
}

/// A run whose session files beyond its transcript `space.erase` left unverified: the
/// Claude Code versions it ran on, none of which, or not all of which, rlxd has evidence
/// for. No version means none is known: the run recorded none, and none was found
/// installed.
///
/// ```json
/// {"run_id": "1b4e28ba-2fa1-11d2-883f-0016d3cca427", "claude_versions": ["2.1.299"]}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[schemars(title = "EraseSkipped")]
#[non_exhaustive]
pub struct EraseSkipped {
    /// The run.
    pub run_id: String,
    /// The Claude Code versions its attempts ran on, or the one installed when it
    /// recorded none.
    pub claude_versions: Vec<String>,
}

impl EraseSkipped {
    /// Run `run_id`, on `claude_versions`.
    pub fn new(run_id: impl Into<String>, claude_versions: Vec<String>) -> Self {
        Self {
            run_id: run_id.into(),
            claude_versions,
        }
    }
}
