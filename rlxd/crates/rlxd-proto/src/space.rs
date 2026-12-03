//! Spaces (handoff 0.11.0, 2.5): a home for runs that is not a project folder.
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
/// links, and how far the erase can vouch for itself (`extra`). It refuses with
/// `runs_live` while a run in the space is queued or running (or being started), with
/// `erase_in_progress` while another erase of it runs, and with `link_refused` when a
/// link is on the way to what it removes (`<home>/spaces`, the space, a Claude Code config
/// directory, its `projects` or the space's folder there, its `file-history`, `tasks`,
/// `session-env` or `debug`), and removes nothing then.
///
/// Besides each run's transcript, `projects/<folder>/<run_id>.jsonl`, it removes the
/// files Claude Code keeps for that one session, keyed on its session id (the run's
/// `run_id`), under the config directory the run ran on: its `projects/<folder>/<run_id>/`
/// (subagent transcripts, tool results), `file-history/<run_id>/`, `tasks/<run_id>/`,
/// `session-env/<run_id>/` and `debug/<run_id>.txt`. It does so only where rlxd has read,
/// in that Claude Code version's own code, that it keeps them there: for a run whose
/// Claude Code version it has no such evidence for, only the transcript goes, and the run
/// is named in `extra.skipped_unverified`.
///
/// **Some data may remain in Claude Code's own storage.** Claude Code can also keep a
/// session's data through a storage backend of its own, whose place on disk rlxd has not
/// verified (`extra.storage_backend_unverified`). rlxd has read, for some Claude Code
/// versions on some platforms, that every build of them makes no such backend, so their
/// data is all in the files above. Unless every run of the space ran only such versions,
/// by each attempt's own record, on this machine's platforms, those keys are named. And
/// Claude Code's memory, which rlxd leaves since a user's own project memory may share its
/// folder, is named (`memory`) whenever the space had a run. So `extra.complete` is `false`
/// for any space that had a run, and a client never shows a bare "Erased": it says what was
/// removed, and that some data may remain in Claude Code's storage or its memory.
///
/// ```json
/// {"removed": ["/Users/u/.aisquare/spaces/default",
///              "/Users/u/.claude/projects/-Users-u--aisquare-spaces-default/<run_id>.jsonl",
///              "/Users/u/.claude/file-history/<run_id>"],
///  "extra": {"complete": false,
///            "skipped_unverified": [{"run_id": "<another run_id>",
///                                    "claude_versions": ["2.1.299"]}],
///            "storage_backend_unverified": ["transcript", "fileHistory", "task", "log",
///                                           "userConfigDir", "memory"]}}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[schemars(title = "SpaceEraseData")]
#[non_exhaustive]
pub struct SpaceEraseData {
    /// The paths removed: the space's folder, its runs' session files, and rlxd's records
    /// of its runs.
    pub removed: Vec<String>,
    /// Every link removed as a link, what it named left as it was: each inside the space,
    /// named under the space's resolved path, as `removed` names the space; and each at or
    /// inside a run's session folder or file in its config directory (such as
    /// `file-history/<run_id>`), named under that directory as `removed` names it.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub links: Vec<String>,
    /// How far the erase can vouch for itself: never a full erase while anything of the
    /// space's runs may remain.
    pub extra: EraseExtra,
}

impl SpaceEraseData {
    /// The reply that names `removed`, and the `links` that went as links, for a space
    /// whose runs left nothing unverified: `extra.complete` is `true`.
    pub fn new(removed: Vec<String>, links: Vec<String>) -> Self {
        Self {
            removed,
            links,
            extra: EraseExtra::new(Vec::new(), Vec::new()),
        }
    }

    /// This reply, saying what may remain: `extra.complete` is `false` once either is set.
    #[must_use]
    pub fn with_unverified(
        mut self,
        skipped_unverified: Vec<EraseSkipped>,
        storage_backend_unverified: Vec<String>,
    ) -> Self {
        self.extra = EraseExtra::new(skipped_unverified, storage_backend_unverified);
        self
    }
}

/// What `space.erase` can vouch for: whether the erase was complete, and what may remain.
/// `complete` is `false` whenever either list is set, so the reply never claims a full
/// erase while something may remain.
///
/// ```json
/// {"complete": false,
///  "storage_backend_unverified": ["memory"]}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, JsonSchema)]
#[schemars(title = "EraseExtra", transform = extra_rules)]
#[non_exhaustive]
pub struct EraseExtra {
    /// Whether rlxd can say nothing of the space's runs remains: `false` whenever
    /// `skipped_unverified` or `storage_backend_unverified` is set. A client shows a full
    /// erase only when it is `true`.
    pub complete: bool,
    /// The runs whose session files beyond the transcript were left, because rlxd has no
    /// evidence of where the Claude Code version they ran on keeps them.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub skipped_unverified: Vec<EraseSkipped>,
    /// The keys of Claude Code's own storage backend that may still hold the runs' data,
    /// whose place on disk rlxd has not verified, so did not erase: Claude Code's names
    /// for them (`transcript`, `fileHistory`, `task`, `log`, `userConfigDir`) unless every
    /// run of the space ran only Claude Code versions rlxd has read to make no storage
    /// backend on this machine's platforms, and `memory`, Claude Code's memory, whenever the
    /// space had a run.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    #[schemars(inner(length(min = 1)))]
    pub storage_backend_unverified: Vec<String>,
}

/// The serde code of `EraseExtra`'s fields, unchecked: see `UncheckedRunStart`.
#[derive(Serialize, Deserialize)]
#[serde(remote = "EraseExtra")]
struct UncheckedExtra {
    complete: bool,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    skipped_unverified: Vec<EraseSkipped>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    storage_backend_unverified: Vec<String>,
}

impl EraseExtra {
    /// What may remain: `complete` only when neither is set.
    pub fn new(
        skipped_unverified: Vec<EraseSkipped>,
        storage_backend_unverified: Vec<String>,
    ) -> Self {
        Self {
            complete: skipped_unverified.is_empty() && storage_backend_unverified.is_empty(),
            skipped_unverified,
            storage_backend_unverified,
        }
    }

    /// Whether `complete` says exactly that nothing is unverified: never a full erase
    /// while something may remain, nor an incomplete one with nothing named.
    pub fn validate(&self) -> Result<(), Invalid> {
        let nothing_left =
            self.skipped_unverified.is_empty() && self.storage_backend_unverified.is_empty();
        if self.complete != nothing_left {
            return Err(Invalid::new(
                "complete",
                if self.complete {
                    "is true while skipped_unverified or storage_backend_unverified names \
                     something that may remain"
                } else {
                    "is false while nothing is named as remaining"
                },
            ));
        }
        if let Some(empty) = self
            .storage_backend_unverified
            .iter()
            .find(|k| k.is_empty())
        {
            return Err(Invalid::new(
                "storage_backend_unverified",
                format!("names an empty key {empty:?}"),
            ));
        }
        Ok(())
    }
}

impl Serialize for EraseExtra {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        self.validate().map_err(serde::ser::Error::custom)?;
        UncheckedExtra::serialize(self, serializer)
    }
}

impl<'de> Deserialize<'de> for EraseExtra {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let object = Data::deserialize(deserializer)?;
        let extra =
            UncheckedExtra::deserialize(Value::Object(object)).map_err(de::Error::custom)?;
        extra.validate().map_err(de::Error::custom)?;
        Ok(extra)
    }
}

/// The schema's half of [`EraseExtra::validate`]: `complete` is `true` exactly when
/// neither list names anything.
fn extra_rules(schema: &mut schemars::Schema) {
    let named = |field: &str| serde_json::json!({"properties": {field: {"minItems": 1}}, "required": [field]});
    schema.insert(
        "if".to_owned(),
        serde_json::json!({"anyOf": [named("skipped_unverified"), named("storage_backend_unverified")]}),
    );
    schema.insert(
        "then".to_owned(),
        serde_json::json!({"properties": {"complete": {"const": false}}}),
    );
    schema.insert(
        "else".to_owned(),
        serde_json::json!({"properties": {"complete": {"const": true}}}),
    );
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
