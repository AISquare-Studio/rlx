//! Routing preferences (#62, the hub's ruling 2): which account a run that routes by its
//! connectors goes on, as the user chose it once, kept in the settings store under two
//! keys, each one object:
//!
//! - **`routing.connectors`** ([`ConnectorChoices`]), by connector id: `{"claude.ai
//!   Slack": {"account": 1, "identity": {"workspace": "Acme"}}}`, "for Acme's Slack use
//!   account 1", or either half alone;
//! - **`routing.spaces`** ([`SpaceChoices`]), by space: `{"acme": {"account": 2,
//!   "connectors": {"claude.ai Slack": {"account": 1}}}}`, each run of the space on
//!   account 2 but for Slack, on 1 there.
//!
//! The ids and names are the values' keys, not the settings keys': a settings key's
//! segments are snake_case, which neither a connector's id nor a space's name need be.
//!
//! A connector's choice has an `account`, an rlx slot from 1, or an `identity`, who the
//! account is to be on that connector, or both. A route matches the identity first, then
//! the slot, as rlx.app does (rlxapp PR #18): the account rlxd knows as that identity
//! there takes the run, whatever `account` says. Whether either names an account that
//! exists, or holds the connector, is a route's to say when a run starts: accounts come
//! and go, the choice stays.
//!
//! As `send_safety_mode`'s: a writer sends no field rlxd doesn't know (`settings.set`
//! refuses one), and a reader ignores one, which a later rlxd may add. A field whose
//! meaning can't be ignored takes a new key.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};

use crate::connector::{ConnectorIdentity, MAX_ID, check_id};
use crate::space::{MAX_SPACE_NAME, SPACE_NAME_PATTERN, check_name};

/// The settings keys, each holding one object.
pub mod keys {
    /// The choices by connector ([`super::ConnectorChoices`]).
    pub const CONNECTORS: &str = "routing.connectors";
    /// The choices by space ([`super::SpaceChoices`]).
    pub const SPACES: &str = "routing.spaces";
    /// Every key above.
    pub const ALL: &[&str] = &[CONNECTORS, SPACES];
    /// The namespace, rlxd's: a key under it that rlxd doesn't know is refused, as a key
    /// without a `.` is, since a later rlxd may know it.
    pub const PREFIX: &str = "routing.";
}

/// An account chosen for one connector: by its slot, by who it is there, or both. At
/// least one.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[non_exhaustive]
pub struct ConnectorChoice {
    /// The account's rlx slot, as `connectors.list` names it: the choice when no account
    /// is known as `identity`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub account: Option<u32>,
    /// Who the account is to be on the connector, matched first.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub identity: Option<ConnectorIdentity>,
}

impl ConnectorChoice {
    /// Account `account`, who it is there `identity`.
    pub fn new(account: Option<u32>, identity: Option<ConnectorIdentity>) -> Self {
        Self { account, identity }
    }
}

/// `routing.connectors`' value: each connector's account, by connector id.
pub type ConnectorChoices = BTreeMap<String, ConnectorChoice>;

/// One space's choices.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[non_exhaustive]
pub struct SpaceChoice {
    /// The account every run of the space goes on, but for a connector of `connectors`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub account: Option<u32>,
    /// The space's own account for a connector, over `routing.connectors`' and
    /// `account`.
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub connectors: ConnectorChoices,
}

/// `routing.spaces`' value: each space's choices, by space name.
pub type SpaceChoices = BTreeMap<String, SpaceChoice>;

/// `routing.connectors`' value, read: with `strict`, a writer's, with no field rlxd
/// doesn't know. Why not, naming where.
pub fn connectors_of(value: &Value, strict: bool) -> Result<ConnectorChoices, String> {
    let Value::Object(by_id) = value else {
        return Err("an object of connector ids".to_owned());
    };
    by_id
        .iter()
        .map(|(id, choice)| {
            check_id("connector", id).map_err(|e| format!("{id:?}: {}", e.problem()))?;
            Ok((id.clone(), choice_of(id, choice, strict)?))
        })
        .collect()
}

/// `routing.spaces`' value, read: with `strict`, a writer's. Why not, naming where.
pub fn spaces_of(value: &Value, strict: bool) -> Result<SpaceChoices, String> {
    let Value::Object(by_name) = value else {
        return Err("an object of space names".to_owned());
    };
    by_name
        .iter()
        .map(|(name, space)| {
            check_name("space", name).map_err(|e| e.problem().to_owned())?;
            let Value::Object(fields) = space else {
                return Err(format!("{name:?} is not an object"));
            };
            only(name, fields, &["account", "connectors"], strict)?;
            let account = match fields.get("account") {
                Some(slot) => Some(slot_of(&format!("{name:?}.account"), slot)?),
                None => None,
            };
            let connectors = match fields.get("connectors") {
                Some(choices) => connectors_of(choices, strict)
                    .map_err(|why| format!("{name:?}.connectors: {why}"))?,
                None => ConnectorChoices::new(),
            };
            if account.is_none() && connectors.is_empty() {
                return Err(format!(
                    "{name:?} chooses nothing: it needs an account or a connector's"
                ));
            }
            Ok((
                name.clone(),
                SpaceChoice {
                    account,
                    connectors,
                },
            ))
        })
        .collect()
}

/// One connector's choice, at `at`.
fn choice_of(at: &str, value: &Value, strict: bool) -> Result<ConnectorChoice, String> {
    let Value::Object(fields) = value else {
        return Err(format!("{at:?} is not an object"));
    };
    only(at, fields, &["account", "identity"], strict)?;
    let account = match fields.get("account") {
        Some(slot) => Some(slot_of(&format!("{at:?}.account"), slot)?),
        None => None,
    };
    let identity = match fields.get("identity") {
        Some(identity) => Some(identity_of(at, identity, strict)?),
        None => None,
    };
    if account.is_none() && identity.is_none() {
        return Err(format!(
            "{at:?} chooses no account: it needs an account, an identity or both"
        ));
    }
    Ok(ConnectorChoice { account, identity })
}

/// A choice's identity: an object of at least one field, each of `workspace`, `user` and
/// `email` a string that isn't empty.
fn identity_of(at: &str, value: &Value, strict: bool) -> Result<ConnectorIdentity, String> {
    let Value::Object(fields) = value else {
        return Err(format!("{at:?}.identity is not an object"));
    };
    if fields.is_empty() {
        return Err(format!("{at:?}.identity names no one"));
    }
    only(
        &format!("{at}.identity"),
        fields,
        &["workspace", "user", "email"],
        strict,
    )?;
    let field = |name: &str| match fields.get(name) {
        None => Ok(None),
        Some(Value::String(text)) if !text.is_empty() => Ok(Some(text.clone())),
        Some(_) => Err(format!(
            "{at:?}.identity.{name} is not a string with something in it"
        )),
    };
    Ok(ConnectorIdentity {
        workspace: field("workspace")?,
        user: field("user")?,
        email: field("email")?,
    })
}

/// An rlx slot, from 1.
fn slot_of(at: &str, value: &Value) -> Result<u32, String> {
    value
        .as_u64()
        .filter(|slot| *slot >= 1)
        .and_then(|slot| u32::try_from(slot).ok())
        .ok_or_else(|| format!("{at} is not an account's slot, an integer from 1"))
}

/// With `strict`, refuses a field of `fields` that isn't one of `known`.
fn only(at: &str, fields: &Map<String, Value>, known: &[&str], strict: bool) -> Result<(), String> {
    match fields.keys().find(|field| !known.contains(&field.as_str())) {
        Some(field) if strict => Err(format!("{at:?} has {field:?}, a field rlxd doesn't know")),
        _ => Ok(()),
    }
}

/// The JSON Schema of `key`'s value, one of [`keys::ALL`]; with `strict`, a writer's.
/// `None` for any other key.
pub(crate) fn schema_of(key: &str, strict: bool) -> Option<Value> {
    let closed = |mut schema: Value| {
        if strict {
            schema["additionalProperties"] = json!(false);
        }
        schema
    };
    let slot = json!({"type": "integer", "minimum": 1, "maximum": u32::MAX});
    let named = json!({"type": "string", "minLength": 1});
    let identity = closed(json!({
        "type": "object",
        "properties": {"workspace": named, "user": named, "email": named},
        "minProperties": 1,
    }));
    let choice = closed(json!({
        "type": "object",
        "properties": {"account": slot, "identity": identity},
        "anyOf": [{"required": ["account"]}, {"required": ["identity"]}],
    }));
    let by_connector = json!({
        "type": "object",
        "propertyNames": {"minLength": 1, "maxLength": MAX_ID},
        "additionalProperties": choice,
    });
    match key {
        keys::CONNECTORS => Some(by_connector),
        keys::SPACES => {
            let space = closed(json!({
                "type": "object",
                "properties": {"account": slot, "connectors": by_connector},
                "anyOf": [
                    {"required": ["account"]},
                    {"required": ["connectors"],
                     "properties": {"connectors": {"minProperties": 1}}},
                ],
            }));
            Some(json!({
                "type": "object",
                "propertyNames": {
                    "pattern": SPACE_NAME_PATTERN,
                    "maxLength": MAX_SPACE_NAME,
                },
                "additionalProperties": space,
            }))
        }
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const SLACK: &str = "claude.ai Slack";

    #[test]
    fn a_connectors_choice_reads_its_account_and_identity() {
        let read = connectors_of(
            &json!({SLACK: {"account": 2, "identity": {"workspace": "Acme"}},
                    "claude.ai Gmail": {"account": 1}}),
            true,
        )
        .unwrap();
        assert_eq!(read[SLACK].account, Some(2));
        assert_eq!(
            read[SLACK].identity.as_ref().unwrap().workspace.as_deref(),
            Some("Acme")
        );
        assert_eq!(read["claude.ai Gmail"], ConnectorChoice::new(Some(1), None));
        assert!(connectors_of(&json!({}), true).unwrap().is_empty());
        // Who it is alone: matched by identity, with no slot to fall back on.
        let by_who =
            connectors_of(&json!({SLACK: {"identity": {"workspace": "Acme"}}}), true).unwrap();
        assert_eq!(by_who[SLACK].account, None);
        assert!(by_who[SLACK].identity.is_some());
    }

    #[test]
    fn a_spaces_choice_reads_its_account_and_its_connectors() {
        let read = spaces_of(
            &json!({"acme": {"account": 2, "connectors": {SLACK: {"account": 1}}},
                    "side-1.x": {"account": 3}}),
            true,
        )
        .unwrap();
        assert_eq!(read["acme"].account, Some(2));
        assert_eq!(read["acme"].connectors[SLACK].account, Some(1));
        assert_eq!(read["side-1.x"].account, Some(3));
        assert!(read["side-1.x"].connectors.is_empty());
    }

    #[test]
    fn wrong_shapes_are_refused_for_a_writer_and_a_reader_alike() {
        for wrong in [
            json!([]),
            json!({SLACK: 1}),
            json!({SLACK: {}}),
            json!({SLACK: {"account": 0}}),
            json!({SLACK: {"account": -1}}),
            json!({SLACK: {"account": "1"}}),
            json!({SLACK: {"account": 4_294_967_296_u64}}),
            json!({SLACK: {"account": 1, "identity": {}}}),
            json!({SLACK: {"account": 1, "identity": null}}),
            json!({SLACK: {"account": 1, "identity": {"workspace": ""}}}),
            json!({SLACK: {"account": 1, "identity": {"workspace": 7}}}),
            json!({"": {"account": 1}}),
            json!({"a\nb": {"account": 1}}),
            json!({ "x".repeat(MAX_ID + 1): {"account": 1} }),
        ] {
            for strict in [true, false] {
                assert!(connectors_of(&wrong, strict).is_err(), "{wrong} {strict}");
            }
        }
        for wrong in [
            json!([]),
            json!({"acme": 2}),
            json!({"acme": {}}),
            json!({"acme": {"connectors": {}}}),
            json!({"acme": {"account": 0}}),
            json!({"acme": {"connectors": {SLACK: {"account": 0}}}}),
            json!({"Acme": {"account": 1}}),
            json!({"a b": {"account": 1}}),
            json!({"nul": {"account": 1}}),
            json!({"a..b": {"account": 1}}),
            json!({ "a".repeat(MAX_SPACE_NAME + 1): {"account": 1} }),
        ] {
            for strict in [true, false] {
                assert!(spaces_of(&wrong, strict).is_err(), "{wrong} {strict}");
            }
        }
    }

    #[test]
    fn a_field_rlxd_does_not_know_is_refused_to_a_writer_and_ignored_by_a_reader() {
        for (value, spaces) in [
            (json!({SLACK: {"account": 1, "later": true}}), false),
            (
                json!({SLACK: {"account": 1, "identity": {"workspace": "A", "team": "T"}}}),
                false,
            ),
            (json!({"acme": {"account": 1, "later": true}}), true),
        ] {
            let read = |strict| {
                if spaces {
                    spaces_of(&value, strict).map(|_| ())
                } else {
                    connectors_of(&value, strict).map(|_| ())
                }
            };
            let why = read(true).unwrap_err();
            assert!(why.contains("a field rlxd doesn't know"), "{why}");
            assert!(read(false).is_ok(), "{value}");
        }
    }
}
