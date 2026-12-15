//! The fleet watcher (#105; handoff 3.3 and 7.3): what rlxd and `rlx fleet watch --under-rlxd`
//! say to each other over the watcher's stdin and stdout, the `fleet` and `board` events it
//! tells, and `status.watcher`.
//!
//! rlxd starts the watcher while a client follows the `fleet` or `board` topic, named, and
//! ends it 30 s after the last one stops. Nothing else publishes on those topics: no method
//! lets a client, and rlxd publishes only what the watcher's lines decode to, for `app`, `cli`
//! and `tui`, never `remote`.
//!
//! 1. The watcher writes [`WatchOutput::Hello`], with the [`WATCH_PROTOCOL`] it speaks. A
//!    watcher whose hello names another is `watcher_incompatible`, and nothing it says is
//!    published.
//! 2. rlxd writes [`WatchInput::Topics`]: the topics wanted now, at once and whenever that
//!    changes.
//! 3. The watcher writes one event a line, `{type, data}`: [`WatchOutput`]'s other variants.
//!
//! **Unlike the rest of this crate, these lines refuse fields they don't know**, at every
//! level: rlxd publishes what they carry, so nothing it did not check may reach a client. A
//! line that does not decode ([`WatchOutput::read`]), or that is longer than
//! [`WATCH_LINE_MAX`], is dropped. Only the five types below decode, so the watcher can't
//! speak on any other topic (`needs_you`, `gate`, `run`...).
//!
//! **An event is a hint to read again**, never the state. A `fleet` follower reads `rlx
//! --json fleet ls --all --project=<id>` (or follows `--every-project --follow`); a `board`
//! follower reads `rlx --json board --project=<id>`. Whenever the watcher starts, the first
//! time included, and after a flood rlxd would not publish, rlxd publishes `daemon.gap {from,
//! to, topics: ["fleet"]}` and the same for `board`, each to that topic's followers alone:
//! what those topics said between `from` and `to` is missing, and a follower reads again.

use std::borrow::Cow;

use schemars::{JsonSchema, Schema, SchemaGenerator};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::check::{drop_null, present};
use crate::envelope::ErrorBody;
use crate::event::topics;
use crate::{Data, Event};

/// The watcher protocol this crate speaks.
pub const WATCH_PROTOCOL: u32 = 1;

/// The longest line the watcher may write, its newline aside: a longer one is dropped.
pub const WATCH_LINE_MAX: usize = 64 * 1024;

/// The topics the watcher speaks for: the only ones a client's subscription starts it for.
pub const WATCH_TOPICS: &[&str] = &[topics::FLEET, topics::BOARD];

/// The longest id or name in an event: a project's id, an agent's, a task's, a PTY's.
const ID_MAX: usize = 128;

/// The longest word in an event: a role, a state, a task's status.
const WORD_MAX: usize = 64;

/// The event types of the `fleet` and `board` topics (7.3).
pub mod types {
    /// [`FleetAgentSpawned`](super::FleetAgentSpawned).
    pub const FLEET_AGENT_SPAWNED: &str = "fleet.agent_spawned";
    /// [`FleetAgentState`](super::FleetAgentState).
    pub const FLEET_AGENT_STATE: &str = "fleet.agent_state";
    /// [`FleetAgentEnded`](super::FleetAgentEnded).
    pub const FLEET_AGENT_ENDED: &str = "fleet.agent_ended";
    /// [`BoardTaskChanged`](super::BoardTaskChanged).
    pub const BOARD_TASK_CHANGED: &str = "board.task_changed";
    /// [`BoardNoteAdded`](super::BoardNoteAdded).
    pub const BOARD_NOTE_ADDED: &str = "board.note_added";
}

/// The error codes of `status.watcher.error`. A client ignores codes it does not know.
pub mod codes {
    /// No `rlx` to run the watcher with was found (or `RLXD_RLX_BIN` names no program).
    pub const WATCHER_NOT_FOUND: &str = "watcher_not_found";
    /// The watcher could not be started at all.
    pub const WATCHER_START_FAILED: &str = "watcher_start_failed";
    /// The watcher exited, or was killed, and rlxd starts it again after `backoff_ms`.
    pub const WATCHER_EXITED: &str = "watcher_exited";
    /// The watcher's hello named another watcher protocol: nothing it says is published.
    pub const WATCHER_INCOMPATIBLE: &str = "watcher_incompatible";
}

/// `fleet.agent_spawned`: an agent is in the fleet that was not.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
#[non_exhaustive]
pub struct FleetAgentSpawned {
    /// The agent's row, `agt_…`.
    #[schemars(length(min = 1, max = 128))]
    pub agent_id: String,
    /// The project it works in, by id.
    #[schemars(length(min = 1, max = 128))]
    pub project: String,
    /// Its role, such as `coder`.
    #[schemars(length(min = 1, max = 64))]
    pub role: String,
    /// Its PTY, as `pty.list` names it, for an agent on rlxd; `null` for one on tmux.
    #[serde(default)]
    #[schemars(length(min = 1, max = 128))]
    pub pty_id: Option<String>,
}

/// `fleet.agent_state`: an agent's state is not what it was, such as `working` to `waiting`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
#[non_exhaustive]
pub struct FleetAgentState {
    /// The agent's row.
    #[schemars(length(min = 1, max = 128))]
    pub agent_id: String,
    /// Its state now, as `fleet ls` says it.
    #[schemars(length(min = 1, max = 64))]
    pub state: String,
}

/// `fleet.agent_ended`: an agent the fleet ran has ended.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
#[non_exhaustive]
pub struct FleetAgentEnded {
    /// The agent's row.
    #[schemars(length(min = 1, max = 128))]
    pub agent_id: String,
    /// Its exit status, when one is known; `null` when not.
    #[serde(default)]
    pub status: Option<i64>,
}

/// `board.task_changed`: a task was added, or its status is not what it was.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
#[non_exhaustive]
pub struct BoardTaskChanged {
    /// The board's project, by id.
    #[schemars(length(min = 1, max = 128))]
    pub project: String,
    /// The task, `tsk_…`.
    #[schemars(length(min = 1, max = 128))]
    pub task_id: String,
    /// Its status now, such as `todo` or `done`.
    #[schemars(length(min = 1, max = 64))]
    pub status: String,
}

/// `board.note_added`: a line is on the board that was not, of any kind.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
#[non_exhaustive]
pub struct BoardNoteAdded {
    /// The board's project, by id.
    #[schemars(length(min = 1, max = 128))]
    pub project: String,
    /// The line's place on the board, as `rlx board` numbers it.
    #[schemars(range(min = 1))]
    pub seq: u64,
}

/// A line the watcher writes on its stdout.
///
/// ```json
/// {"type": "hello", "protocol": 1, "pid": 4243, "rlx_version": "0.11.0"}
/// {"type": "fleet.agent_spawned", "data": {"agent_id": "agt_1", "project": "prj_1", "role": "coder", "pty_id": "pty_1"}}
/// {"type": "board.note_added", "data": {"project": "prj_1", "seq": 41}}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[schemars(title = "WatchOutput")]
#[serde(tag = "type", deny_unknown_fields)]
#[non_exhaustive]
pub enum WatchOutput {
    /// The watcher's first line: the protocol it speaks, and who it is.
    #[serde(rename = "hello")]
    Hello {
        /// The watcher protocol it speaks.
        #[schemars(range(min = 1))]
        protocol: u32,
        /// Its process id, from 1 to 2147483647.
        #[schemars(range(min = 1, max = 2147483647))]
        pid: u32,
        /// The version of the rlx it runs.
        #[schemars(length(min = 1, max = 64))]
        rlx_version: String,
    },
    /// `fleet.agent_spawned`.
    #[serde(rename = "fleet.agent_spawned")]
    FleetAgentSpawned {
        /// Its fields.
        data: FleetAgentSpawned,
    },
    /// `fleet.agent_state`.
    #[serde(rename = "fleet.agent_state")]
    FleetAgentState {
        /// Its fields.
        data: FleetAgentState,
    },
    /// `fleet.agent_ended`.
    #[serde(rename = "fleet.agent_ended")]
    FleetAgentEnded {
        /// Its fields.
        data: FleetAgentEnded,
    },
    /// `board.task_changed`.
    #[serde(rename = "board.task_changed")]
    BoardTaskChanged {
        /// Its fields.
        data: BoardTaskChanged,
    },
    /// `board.note_added`.
    #[serde(rename = "board.note_added")]
    BoardNoteAdded {
        /// Its fields.
        data: BoardNoteAdded,
    },
}

impl WatchOutput {
    /// One line, decoded and checked: every field known, every id and word of a length an
    /// event may carry, a seq from 1. Why not, for the log.
    pub fn read(line: &[u8]) -> Result<Self, String> {
        if line.len() > WATCH_LINE_MAX {
            return Err(format!("{} bytes, over {WATCH_LINE_MAX}", line.len()));
        }
        let output: Self = serde_json::from_slice(line).map_err(|e| e.to_string())?;
        output.check()?;
        Ok(output)
    }

    /// The event this line tells: its topic, its type and its data. `None` for the hello.
    pub fn event(&self) -> Option<(&'static str, &'static str, Data)> {
        let (topic, r#type, data) = match self {
            Self::Hello { .. } => return None,
            Self::FleetAgentSpawned { data } => {
                (topics::FLEET, types::FLEET_AGENT_SPAWNED, to_data(data))
            }
            Self::FleetAgentState { data } => {
                (topics::FLEET, types::FLEET_AGENT_STATE, to_data(data))
            }
            Self::FleetAgentEnded { data } => {
                (topics::FLEET, types::FLEET_AGENT_ENDED, to_data(data))
            }
            Self::BoardTaskChanged { data } => {
                (topics::BOARD, types::BOARD_TASK_CHANGED, to_data(data))
            }
            Self::BoardNoteAdded { data } => {
                (topics::BOARD, types::BOARD_NOTE_ADDED, to_data(data))
            }
        };
        Some((topic, r#type, data))
    }

    fn check(&self) -> Result<(), String> {
        match self {
            Self::Hello {
                protocol,
                pid,
                rlx_version,
            } => {
                if *protocol == 0 || *pid == 0 || *pid > 2_147_483_647 {
                    return Err("a hello's protocol and pid are from 1".to_owned());
                }
                text("rlx_version", rlx_version, WORD_MAX)
            }
            Self::FleetAgentSpawned { data } => {
                text("agent_id", &data.agent_id, ID_MAX)?;
                text("project", &data.project, ID_MAX)?;
                text("role", &data.role, WORD_MAX)?;
                data.pty_id
                    .as_deref()
                    .map_or(Ok(()), |pty| text("pty_id", pty, ID_MAX))
            }
            Self::FleetAgentState { data } => {
                text("agent_id", &data.agent_id, ID_MAX)?;
                text("state", &data.state, WORD_MAX)
            }
            Self::FleetAgentEnded { data } => text("agent_id", &data.agent_id, ID_MAX),
            Self::BoardTaskChanged { data } => {
                text("project", &data.project, ID_MAX)?;
                text("task_id", &data.task_id, ID_MAX)?;
                text("status", &data.status, WORD_MAX)
            }
            Self::BoardNoteAdded { data } => {
                text("project", &data.project, ID_MAX)?;
                if data.seq == 0 {
                    return Err("a board line's seq is from 1".to_owned());
                }
                Ok(())
            }
        }
    }
}

/// A field of `max` characters at most, and one at least.
fn text(name: &str, value: &str, max: usize) -> Result<(), String> {
    let length = value.chars().count();
    if length == 0 || length > max {
        return Err(format!("{name} is {length} characters, not 1 to {max}"));
    }
    Ok(())
}

fn to_data(data: &impl Serialize) -> Data {
    match serde_json::to_value(data) {
        Ok(Value::Object(data)) => data,
        _ => Data::new(),
    }
}

/// A line rlxd writes on the watcher's stdin.
///
/// ```json
/// {"type": "topics", "topics": ["fleet", "board"]}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[schemars(title = "WatchInput")]
#[serde(tag = "type", rename_all = "snake_case")]
#[non_exhaustive]
pub enum WatchInput {
    /// The topics clients follow now, from [`WATCH_TOPICS`]: what the watcher reads for. Sent
    /// at once, and whenever it changes.
    Topics {
        /// The topics, in [`WATCH_TOPICS`]'s order.
        topics: Vec<String>,
    },
}

/// `status.watcher`: the fleet watcher, while clients follow `fleet` or `board`.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[non_exhaustive]
pub struct Watcher {
    /// Whether a watcher runs and said its hello.
    pub running: bool,
    /// Its process id, `rlx fleet watch --under-rlxd`, while one runs: from 1 to 2147483647.
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    #[schemars(transform = drop_null, range(min = 1, max = 2147483647))]
    pub pid: Option<u32>,
    /// The topics clients follow now, which it reads for; empty when none does.
    #[serde(default)]
    pub topics: Vec<String>,
    /// The seq from which its topics are told: that of the `daemon.gap`s its start
    /// published. A client reads the state after it. Absent while none runs.
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    #[schemars(transform = drop_null, range(min = 1))]
    pub since: Option<u64>,
    /// How many times rlxd started it again after it ended while clients followed.
    #[serde(default)]
    pub restarts: u64,
    /// Why none runs while clients follow, or why the last one ended:
    /// `watcher_not_found`, `watcher_start_failed`, `watcher_exited` or
    /// `watcher_incompatible`. A client ignores codes it does not know.
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    #[schemars(transform = drop_null)]
    pub error: Option<ErrorBody>,
    /// While rlxd waits to start it again: how long, in milliseconds, which doubles with
    /// each start that fails, up to 30 s.
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    #[schemars(transform = drop_null)]
    pub backoff_ms: Option<u64>,
}

/// One event of the `fleet` topic: an event (event.json) whose data, for each type 7.3
/// gives the topic, carries that type's fields.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct FleetEvent(pub Value);

impl JsonSchema for FleetEvent {
    fn schema_name() -> Cow<'static, str> {
        Cow::Borrowed("FleetEvent")
    }

    fn json_schema(generator: &mut SchemaGenerator) -> Schema {
        let typed = [
            (
                types::FLEET_AGENT_SPAWNED,
                Value::from(generator.subschema_for::<FleetAgentSpawned>()),
            ),
            (
                types::FLEET_AGENT_STATE,
                Value::from(generator.subschema_for::<FleetAgentState>()),
            ),
            (
                types::FLEET_AGENT_ENDED,
                Value::from(generator.subschema_for::<FleetAgentEnded>()),
            ),
        ];
        topic_schema(generator, "FleetEvent", topics::FLEET, &typed)
    }
}

/// One event of the `board` topic: an event (event.json) whose data, for each type 7.3
/// gives the topic, carries that type's fields.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct BoardEvent(pub Value);

impl JsonSchema for BoardEvent {
    fn schema_name() -> Cow<'static, str> {
        Cow::Borrowed("BoardEvent")
    }

    fn json_schema(generator: &mut SchemaGenerator) -> Schema {
        let typed = [
            (
                types::BOARD_TASK_CHANGED,
                Value::from(generator.subschema_for::<BoardTaskChanged>()),
            ),
            (
                types::BOARD_NOTE_ADDED,
                Value::from(generator.subschema_for::<BoardNoteAdded>()),
            ),
        ];
        topic_schema(generator, "BoardEvent", topics::BOARD, &typed)
    }
}

/// An event of `topic`, its data each type's when its type is one of `typed`.
fn topic_schema(
    generator: &mut SchemaGenerator,
    title: &str,
    topic: &str,
    typed: &[(&str, Value)],
) -> Schema {
    let mut rules = vec![
        Value::from(generator.subschema_for::<Event>()),
        json!({"properties": {"topic": {"const": topic}}}),
    ];
    rules.extend(typed.iter().map(|(r#type, data)| {
        json!({
            "if": {"properties": {"type": {"const": r#type}}, "required": ["type"]},
            "then": {"properties": {"data": data}},
        })
    }));
    let description = format!(
        "One event of the `{topic}` topic (7.3), which rlxd publishes from its fleet \
         watcher: a hint to read again, never the state."
    );
    Schema::try_from(json!({"title": title, "description": description, "allOf": rules}))
        .expect("an object is a schema")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn read(line: Value) -> Result<WatchOutput, String> {
        WatchOutput::read(line.to_string().as_bytes())
    }

    #[test]
    fn each_type_decodes_to_its_topic_and_data() {
        let spawned = read(json!({"type": "fleet.agent_spawned", "data": {
            "agent_id": "agt_1", "project": "prj_1", "role": "coder", "pty_id": null}}))
        .unwrap();
        let (topic, r#type, data) = spawned.event().unwrap();
        assert_eq!((topic, r#type), (topics::FLEET, types::FLEET_AGENT_SPAWNED));
        assert_eq!(Value::Object(data)["pty_id"], Value::Null);
        let note = read(json!({"type": "board.note_added", "data": {"project": "p", "seq": 4}}));
        assert_eq!(note.unwrap().event().unwrap().0, topics::BOARD);
        let hello = read(json!({"type": "hello", "protocol": 1, "pid": 9, "rlx_version": "1"}));
        assert!(hello.unwrap().event().is_none());
    }

    #[test]
    fn a_field_it_does_not_know_is_refused_at_every_level() {
        let data = json!({"agent_id": "agt_1", "state": "working"});
        assert!(read(json!({"type": "fleet.agent_state", "data": data.clone()})).is_ok());
        let mut more = data.clone();
        more["text"] = json!("an agent's own words");
        assert!(read(json!({"type": "fleet.agent_state", "data": more})).is_err());
        assert!(read(json!({"type": "fleet.agent_state", "data": data, "topic": "gate"})).is_err());
    }

    #[test]
    fn no_other_topic_decodes() {
        for r#type in [
            "needs_you.raised",
            "gate.paired",
            "run.done",
            "daemon.gap",
            "fleet.x",
        ] {
            let line = json!({"type": r#type, "data": {"id": "x"}});
            assert!(read(line).is_err(), "{type}");
        }
    }

    #[test]
    fn an_empty_or_long_id_a_zero_seq_and_a_long_line_are_refused() {
        let state = |agent: &str| {
            json!({"type": "fleet.agent_state", "data": {
            "agent_id": agent, "state": "working"}})
        };
        assert!(read(state("")).is_err());
        assert!(read(state(&"a".repeat(ID_MAX))).is_ok());
        assert!(read(state(&"a".repeat(ID_MAX + 1))).is_err());
        let zero = json!({"type": "board.note_added", "data": {"project": "p", "seq": 0}});
        assert!(read(zero).is_err());
        let long = vec![b' '; WATCH_LINE_MAX + 1];
        assert!(WatchOutput::read(&long).unwrap_err().contains("over"));
    }
}
