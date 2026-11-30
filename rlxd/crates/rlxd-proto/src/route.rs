//! A run's route by its connectors (#15): the `detail` of each refusal `run.start` gives
//! when no account can take a run by its `connectors` (or its pinned `account` lacks one).
//!
//! - `ambiguous_account`: [`AmbiguousAccount`];
//! - `connector_account_limited`: [`ConnectorAccountLimited`];
//! - `connector_unavailable`: [`ConnectorUnavailable`];
//! - `no_such_account` and `account_unknown`, for an account a routing preference chose
//!   (#62): [`PreferredAccount`]. For a pinned account they carry no detail.
//!
//! Each names accounts by their rlx slot, as `connectors.list` does, and never by a home.
//! When a routing preference chose the run's account (#62), each says which one, in
//! `preference` ([`RoutePreference`]), and never the identity it holds.

use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

use crate::check::drop_null;
use crate::connector::{ConnectorIdentity, ConnectorState, all_required};
use crate::envelope::Data;

/// `ambiguous_account`'s detail: two or more accounts hold `connector` connected, and
/// their identities on it aren't all known and the same, so rlxd won't pick one. The
/// client asks the user once and pins `account`.
///
/// ```json
/// {"connector": "claude.ai Slack",
///  "candidates": [{"account": 1, "identity": {"workspace": "Acme"}},
///                 {"account": 3, "identity": null}]}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[schemars(title = "AmbiguousAccount")]
#[non_exhaustive]
pub struct AmbiguousAccount {
    /// The connector, by its id.
    pub connector: String,
    /// Every account that holds it connected, by slot; for preferences that disagree,
    /// the accounts they chose.
    pub candidates: Vec<Candidate>,
    /// The routing preference that no longer holds: its account is someone else on the
    /// connector now than it says, or it chooses another account than the run's other
    /// preferences (#62).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null)]
    pub preference: Option<RoutePreference>,
}

/// One account `ambiguous_account` lists. `identity` is always there, `null` when
/// unknown.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[schemars(transform = all_required)]
#[non_exhaustive]
pub struct Candidate {
    /// The account's rlx slot.
    #[schemars(range(min = 1))]
    pub account: u32,
    /// Who the account is on the connector, or `null` when rlxd hasn't read it.
    pub identity: Option<ConnectorIdentity>,
}

impl Candidate {
    /// Account `account`, who it is there `identity`.
    pub fn new(account: u32, identity: Option<ConnectorIdentity>) -> Self {
        Self { account, identity }
    }
}

impl AmbiguousAccount {
    /// `connector`, held by `candidates`.
    pub fn new(connector: impl Into<String>, candidates: Vec<Candidate>) -> Self {
        Self {
            connector: connector.into(),
            candidates,
            preference: None,
        }
    }

    /// This refusal, of `preference`'s choice.
    #[must_use]
    pub fn of_preference(mut self, preference: RoutePreference) -> Self {
        self.preference = Some(preference);
        self
    }
}

/// `connector_account_limited`'s detail: every account that holds `connector` (with the
/// run's other connectors) connected is usage-limited. rlxd starts the run on no other
/// account: the client says to wait, or to connect it on another account.
///
/// ```json
/// {"connector": "claude.ai Slack", "account": 1, "resets_at": "2026-11-28T17:00:00Z"}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[schemars(title = "ConnectorAccountLimited")]
#[non_exhaustive]
pub struct ConnectorAccountLimited {
    /// The connector, by its id: the run's first.
    pub connector: String,
    /// The account that holds it, limited: the one whose limit resets soonest, when
    /// several do.
    #[schemars(range(min = 1))]
    pub account: u32,
    /// When that account's limit resets, if rlx knows (RFC 3339).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null, extend("format" = "date-time"))]
    pub resets_at: Option<String>,
    /// The routing preference that chose `account`, when one did (#62): the run waits
    /// for it, and never moves to another.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null)]
    pub preference: Option<RoutePreference>,
}

impl ConnectorAccountLimited {
    /// `connector`, held by `account` alone, limited until `resets_at`.
    pub fn new(connector: impl Into<String>, account: u32, resets_at: Option<String>) -> Self {
        Self {
            connector: connector.into(),
            account,
            resets_at,
            preference: None,
        }
    }

    /// This refusal, of `preference`'s choice.
    #[must_use]
    pub fn of_preference(mut self, preference: RoutePreference) -> Self {
        self.preference = Some(preference);
        self
    }
}

/// `connector_unavailable`'s detail: no account rlxd may start the run on holds
/// `connector` connected (with the run's connectors before it), or the pinned account
/// doesn't.
///
/// `accounts` gives its status: for a pinned run, on each account rlx knows; else on each
/// account that holds every connector the run names before it (each account rlx knows,
/// for its first), so connecting it on any of them is what the run needs, and none of
/// them is ever `connected`. An account dropped for lacking an earlier connector isn't
/// listed: its status for this one would mislead.
///
/// ```json
/// {"connector": "claude.ai Slack",
///  "accounts": [{"account": 1, "status": "needs-auth"}, {"account": 2, "status": "absent"}]}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[schemars(title = "ConnectorUnavailable")]
#[non_exhaustive]
pub struct ConnectorUnavailable {
    /// The connector, by its id.
    pub connector: String,
    /// Its status on each account the run could start on once it is connected there (each
    /// account rlx knows, for a pin or a preference), by slot.
    pub accounts: Vec<AccountStatus>,
    /// The routing preference that chose the account lacking it, when one did (#62).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null)]
    pub preference: Option<RoutePreference>,
}

impl ConnectorUnavailable {
    /// `connector`, as `accounts` hold it.
    pub fn new(connector: impl Into<String>, accounts: Vec<AccountStatus>) -> Self {
        Self {
            connector: connector.into(),
            accounts,
            preference: None,
        }
    }

    /// This refusal, of `preference`'s choice.
    #[must_use]
    pub fn of_preference(mut self, preference: RoutePreference) -> Self {
        self.preference = Some(preference);
        self
    }
}

/// Which routing preference (#62) chose a run's account: the settings key, and in it the
/// space and the connector whose choice it was. Never the identity it holds.
///
/// ```json
/// {"key": "routing.spaces", "space": "acme", "connector": "claude.ai Slack"}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[non_exhaustive]
pub struct RoutePreference {
    /// The settings key that holds it.
    pub key: PreferenceKey,
    /// For `routing.spaces`: the space whose choice it is.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(
        transform = drop_null,
        regex(pattern = r"^[a-z0-9][a-z0-9_-]*(\.[a-z0-9_-]+)*$"),
        length(min = 1, max = 64)
    )]
    pub space: Option<String>,
    /// The connector whose choice it is: absent for a space's `account`, which is the
    /// choice for every connector the space names none for.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null, length(min = 1, max = 256))]
    pub connector: Option<String>,
}

impl RoutePreference {
    /// `routing.connectors`' choice for `connector`.
    pub fn connector(connector: impl Into<String>) -> Self {
        Self {
            key: PreferenceKey::Connectors,
            space: None,
            connector: Some(connector.into()),
        }
    }

    /// `routing.spaces`' choice in `space`: for `connector`, or the space's `account`
    /// with `None`.
    pub fn space(space: impl Into<String>, connector: Option<String>) -> Self {
        Self {
            key: PreferenceKey::Spaces,
            space: Some(space.into()),
            connector,
        }
    }
}

/// The settings key a routing preference is in.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize, JsonSchema)]
pub enum PreferenceKey {
    /// `routing.connectors`.
    #[serde(rename = "routing.connectors")]
    Connectors,
    /// `routing.spaces`.
    #[serde(rename = "routing.spaces")]
    Spaces,
}

impl PreferenceKey {
    /// The key's name.
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Connectors => crate::routing::keys::CONNECTORS,
            Self::Spaces => crate::routing::keys::SPACES,
        }
    }
}

/// `no_such_account`'s and `account_unknown`'s detail when a routing preference chose
/// the account (#62): rlx knows no such account, or not both of its homes.
///
/// ```json
/// {"account": 4, "preference": {"key": "routing.connectors", "connector": "claude.ai Slack"}}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[schemars(title = "PreferredAccount")]
#[non_exhaustive]
pub struct PreferredAccount {
    /// The account it chose, by slot.
    #[schemars(range(min = 1))]
    pub account: u32,
    /// The preference.
    pub preference: RoutePreference,
}

impl PreferredAccount {
    /// `account`, as `preference` chose it.
    pub fn new(account: u32, preference: RoutePreference) -> Self {
        Self {
            account,
            preference,
        }
    }
}

/// One account's status for a connector, in `connector_unavailable`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[non_exhaustive]
pub struct AccountStatus {
    /// The account's rlx slot.
    #[schemars(range(min = 1))]
    pub account: u32,
    /// The connector's status there.
    pub status: RouteStatus,
}

impl AccountStatus {
    /// `status` on `account`.
    pub fn new(account: u32, status: RouteStatus) -> Self {
        Self { account, status }
    }
}

/// A connector's status on one account, as a route reads it.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "kebab-case")]
pub enum RouteStatus {
    /// Connected now.
    Connected,
    /// Its sign-in has lapsed: `connectors.login` signs in again.
    NeedsAuth,
    /// Still connecting when it was read.
    Pending,
    /// It could not connect.
    Failed,
    /// The account's connectors were read, and it isn't among them.
    Absent,
    /// rlxd hasn't read the account's connectors (`connectors.list {refresh: true}`
    /// does), or rlxd doesn't know both of its homes, so none would be read.
    Unread,
}

impl From<ConnectorState> for RouteStatus {
    fn from(state: ConnectorState) -> Self {
        match state {
            ConnectorState::Connected => Self::Connected,
            ConnectorState::NeedsAuth => Self::NeedsAuth,
            ConnectorState::Pending => Self::Pending,
            ConnectorState::Failed => Self::Failed,
        }
    }
}

/// `detail` as the error envelope carries it: an object.
fn object(value: &impl Serialize) -> Data {
    match serde_json::to_value(value) {
        Ok(serde_json::Value::Object(fields)) => fields,
        _ => Data::new(),
    }
}

impl From<AmbiguousAccount> for crate::envelope::Detail {
    fn from(detail: AmbiguousAccount) -> Self {
        Self::Object(object(&detail))
    }
}

impl From<ConnectorAccountLimited> for crate::envelope::Detail {
    fn from(detail: ConnectorAccountLimited) -> Self {
        Self::Object(object(&detail))
    }
}

impl From<ConnectorUnavailable> for crate::envelope::Detail {
    fn from(detail: ConnectorUnavailable) -> Self {
        Self::Object(object(&detail))
    }
}

impl From<PreferredAccount> for crate::envelope::Detail {
    fn from(detail: PreferredAccount) -> Self {
        Self::Object(object(&detail))
    }
}
