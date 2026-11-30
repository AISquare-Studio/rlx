//! A run's account, picked by its connectors (#15): `run.start {connectors, account}`,
//! and a job's run template, which is `run.start`'s params.
//!
//! - **Pinned** (`account`): the run goes there, once rlx knows that account and both its
//!   homes, and each of `connectors` is `connected` there now; else `no_such_account`,
//!   `account_unknown` or `connector_unavailable`. A pin is never refused as usage-limited:
//!   the run may end `rate_limited`. No routing preference is read.
//! - **By preference** (no `account`; #62, the hub's ruling 2): the routing preferences in
//!   the settings store, `routing.connectors` and `routing.spaces`
//!   ([`rlxd_proto::routing`]), never free text. For each of `connectors`, its choice is
//!   the run's space's own for it, else the space's `account`, else `routing.connectors`'
//!   for it; with no connectors, the space's `account`. One applies whenever it exists,
//!   not only on ambiguity. A connector's choice names its accounts by identity first,
//!   then by slot, as rlx.app's `route()` does (rlxapp PR #18, its board task 41; the
//!   rlx handoff addendum's 5.4; [`resolve`]), judged on that connector alone:
//!   - the accounts where the connector is `connected` now and rlxd knows that identity
//!     on every field the choice names, whatever its `account` says (logged), whether or
//!     not they hold the run's other connectors. Two or more narrow to those, D2's own
//!     exception (each one's identity known and the same), and the most headroom takes the
//!     run;
//!   - none, but one rlxd last read as that identity holds it not connected:
//!     `connector_unavailable` on it;
//!   - none, and the choice's `account` is known as nobody there now (its identity unread,
//!     as a release build's always is, whatever other accounts' rlxd has read): that slot;
//!   - else it waits: the choice's `account` known as another workspace, or no `account`.
//!     Two or more holders known as workspaces are `ambiguous_account`, for the person to
//!     choose again ([`unsettled`]); otherwise `connector_unavailable`, until the workspace
//!     is read or the choice changes.
//!
//!   Every choice that applies must name the same accounts, and of those, the ones that
//!   hold every one of `connectors` connected now take the run, as a pin's does: rlx knows
//!   them with both homes. None does: the first is refused with what it lacks,
//!   `connector_unavailable` naming it (so a run whose Slack is Acme's on an account
//!   without its Gmail waits, and never falls back to the choice's slot, which may be
//!   another workspace), or `no_such_account` or `account_unknown`. A choice that doesn't
//!   hold now refuses the run, naming it in `detail.preference`, and is never skipped:
//!   skipping would send the run to whichever account the rules below find, such as
//!   another company's Slack. Choices that name no account in common are
//!   `ambiguous_account`. A run with connectors is refused as limited
//!   (`connector_account_limited`) when every account its choice names is, and is never
//!   moved to another: it is Auto's run, and the choice is its only accounts.
//! - **By connectors** (no `account`, no preference that applies): the accounts that hold every one of `connectors`
//!   `connected` now, with both homes known, are the run's to start on. None:
//!   `connector_unavailable`, for the first connector that leaves none, with its status on
//!   each account that held every connector before it (every account, for the first): so
//!   it is never `connected` there. Two or more:
//!   `ambiguous_account`, unless each one's identity on every connector is known and they
//!   are all the same (the STRICT rule, manager #4188: a release build reads no identity,
//!   so a send never picks an account by its headroom alone). Then the brain's usage
//!   ranks them: those not limited, least used first; one with no usage on record last but
//!   still eligible; the lowest slot on a tie. All limited: `connector_account_limited`,
//!   naming the one whose limit resets soonest. Ambiguity is decided before limits, so a
//!   limited account's workspace is never traded for another's.
//! - **Default** (none of these): the app's environment, as every run before routing.
//!
//! The route reads the connector map as it is (no read at start: the reply stays fast),
//! and the preferences as the settings hold them, in memory; it is decided once, at
//! `run.start`: a queued run, every try (5.5) and `run.resume` keep it, whatever the
//! preferences say later. [`route`], [`preferred`], [`eligible`] and [`pick`] are pure;
//! [`Router`] gives them the map, the preferences and the brain's usage. Python owns
//! usage: rlxd only orders what the brain says.
//!
//! A routing key the settings set aside at start, as rlxd couldn't read it, fails closed
//! (#5498): until a set or a delete of it, [`Router`] refuses each unpinned run it could
//! decide, as it does when it can't read the preferences, rather than route as if they
//! said nothing. rlxd's log names a preference's key and version, never a connector id or
//! a space name of its value.

use std::cmp::Ordering;
use std::collections::BTreeMap;
use std::sync::Arc;
use std::time::Duration;

use rlxd_proto::routing::{self, ConnectorChoices, SpaceChoices};
use rlxd_proto::{
    AccountStatus, AmbiguousAccount, Candidate, ConnectorAccountLimited, ConnectorIdentity,
    ConnectorState, ConnectorUnavailable, Data, ErrorBody, PreferenceKey, PreferredAccount,
    RouteBy, RoutePreference, RouteStatus, RunAccount, RunStartParams, codes,
};
use serde::Deserialize;

use crate::brain::{Brain, CallError};
use crate::connectors::Connectors;
use crate::log::{error, info};
use crate::settings::Settings;

/// How long the brain may take to accept a `usage` ask: a run's start waits on it.
const USAGE_ACCEPT: Duration = Duration::from_secs(1);

/// How long the brain may take to answer it, once accepted.
const USAGE_RUN: Duration = Duration::from_secs(2);

/// One account, as a route sees it: whether a run can start there, and what the
/// connector map last read of it.
#[derive(Clone, Debug, PartialEq)]
pub struct Seen {
    /// Its rlx slot.
    pub slot: u32,
    /// Whether rlxd knows both its homes, as a run there needs
    /// ([`crate::connectors::Account::homes_known`]).
    pub homes_known: bool,
    /// Its connectors, as the map last read them: `None` when it never has.
    pub connectors: Option<Vec<Held>>,
}

/// One connector on one account, as the map last read it.
#[derive(Clone, Debug, PartialEq)]
pub struct Held {
    /// Its id.
    pub id: String,
    /// Its status then.
    pub state: ConnectorState,
    /// Who the account is on it, when rlxd has read that.
    pub identity: Option<ConnectorIdentity>,
}

impl Seen {
    /// `connector`'s row here, when the map lists it.
    fn row(&self, connector: &str) -> Option<&Held> {
        self.connectors.as_ref()?.iter().find(|c| c.id == connector)
    }

    /// Whether a run may start here with `connector`: both homes known, and it is
    /// `connected` now.
    fn holds(&self, connector: &str) -> bool {
        self.homes_known
            && self
                .row(connector)
                .is_some_and(|row| row.state == ConnectorState::Connected)
    }

    /// `connector`'s status here, as `connector_unavailable` lists it.
    fn status(&self, connector: &str) -> RouteStatus {
        if !self.homes_known {
            return RouteStatus::Unread;
        }
        match &self.connectors {
            None => RouteStatus::Unread,
            Some(rows) => rows
                .iter()
                .find(|c| c.id == connector)
                .map_or(RouteStatus::Absent, |row| row.state.into()),
        }
    }

    /// Who the account is on `connector`: only from a row connected now (#4064).
    fn identity(&self, connector: &str) -> Option<&ConnectorIdentity> {
        self.row(connector)
            .filter(|row| row.state == ConnectorState::Connected)
            .and_then(|row| row.identity.as_ref())
    }
}

/// The routing preferences (#62), as the settings store holds them: `routing.connectors`
/// and `routing.spaces`.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Preferences {
    /// Each connector's account.
    pub connectors: ConnectorChoices,
    /// Each space's choices.
    pub spaces: SpaceChoices,
}

/// One preference that applies to a run: the account it names, by slot and by who that
/// account is to be there (at least one, but for an identity of no field this rlxd
/// knows), for which of the run's connectors (`None` for the space's account, for a run
/// that names none).
#[derive(Clone, Debug, PartialEq)]
struct Applied<'a> {
    slot: Option<u32>,
    connector: Option<&'a str>,
    identity: Option<&'a ConnectorIdentity>,
    preference: RoutePreference,
}

/// The preferences of `prefs` that apply to a run of `space` naming `connectors`, in the
/// order of `connectors` (the [module](self)'s rule).
fn applied<'a>(space: &str, connectors: &'a [String], prefs: &'a Preferences) -> Vec<Applied<'a>> {
    let here = prefs.spaces.get(space);
    let of_space = |connector: Option<&'a str>| {
        here.and_then(|choices| choices.account)
            .map(|slot| Applied {
                slot: Some(slot),
                connector,
                identity: None,
                preference: RoutePreference::space(space, None),
            })
    };
    if connectors.is_empty() {
        return of_space(None).into_iter().collect();
    }
    connectors
        .iter()
        .filter_map(|connector| {
            let own = here
                .and_then(|choices| choices.connectors.get(connector))
                .map(|choice| Applied {
                    slot: choice.account,
                    connector: Some(connector),
                    identity: choice.identity.as_ref().filter(|who| names_any(who)),
                    preference: RoutePreference::space(space, Some(connector.clone())),
                });
            own.or_else(|| of_space(Some(connector))).or_else(|| {
                prefs.connectors.get(connector).map(|choice| Applied {
                    slot: choice.account,
                    connector: Some(connector),
                    identity: choice.identity.as_ref().filter(|who| names_any(who)),
                    preference: RoutePreference::connector(connector.clone()),
                })
            })
        })
        .collect()
}

/// Whether `who` names anyone: one of its fields this rlxd knows, at least.
fn names_any(who: &ConnectorIdentity) -> bool {
    who.workspace.is_some() || who.user.is_some() || who.email.is_some()
}

/// Whether `known`, who an account is on a connector, is `wanted`: known and equal on
/// every field `wanted` names.
fn is_named(wanted: &ConnectorIdentity, known: &ConnectorIdentity) -> bool {
    let same =
        |w: &Option<String>, k: &Option<String>| w.as_ref().is_none_or(|w| k.as_ref() == Some(w));
    same(&wanted.workspace, &known.workspace)
        && same(&wanted.user, &known.user)
        && same(&wanted.email, &known.email)
}

/// What one choice names: the accounts it allows, lowest slot first, and the slot it
/// names by `account` (logged when an identity takes the run elsewhere).
#[derive(Clone, Debug, PartialEq, Eq)]
struct Named {
    slots: Vec<u32>,
    chosen: Option<u32>,
}

/// The accounts `choice` names among `accounts`: by identity first, then by slot, judged
/// on its connector alone (rlx.app's rule, rlxapp PR #18 and its board task 41; the
/// [module](self)'s, in its order). Or why it names none now.
fn resolve(choice: &Applied<'_>, accounts: &[Seen]) -> Result<Named, Refused> {
    let preference = || choice.preference.clone();
    let (Some(connector), Some(wanted)) = (choice.connector, choice.identity) else {
        return match (choice.slot, choice.connector) {
            (Some(slot), _) => Ok(Named {
                slots: vec![slot],
                chosen: Some(slot),
            }),
            (None, connector) => Err(unsettled(
                connector.unwrap_or_default(),
                accounts,
                preference(),
                None,
            )),
        };
    };
    let mut sorted: Vec<&Seen> = accounts.iter().collect();
    sorted.sort_by_key(|seen| seen.slot);
    // Connected now on this connector, and known to be that one, whatever else they hold.
    let matching: Vec<u32> = sorted
        .iter()
        .filter(|seen| {
            seen.holds(connector)
                && seen
                    .identity(connector)
                    .is_some_and(|k| is_named(wanted, k))
        })
        .map(|seen| seen.slot)
        .collect();
    if !matching.is_empty() {
        return Ok(Named {
            slots: matching,
            chosen: choice.slot,
        });
    }
    // Last read as that one, and not connected now: that is the account to connect.
    let last_read: Vec<u32> = sorted
        .iter()
        .filter(|seen| {
            !seen.holds(connector)
                && seen
                    .row(connector)
                    .and_then(|row| row.identity.as_ref())
                    .is_some_and(|k| is_named(wanted, k))
        })
        .map(|seen| seen.slot)
        .collect();
    if let Some(first) = last_read.first() {
        let slot = choice
            .slot
            .filter(|s| last_read.contains(s))
            .unwrap_or(*first);
        return Err(Refused::Unavailable {
            detail: statuses(connector, accounts).of_preference(preference()),
            pinned: Some(slot),
        });
    }
    // Its slot, while rlxd knows nobody there on this connector, whoever it has read on
    // the others; known as another workspace, or no slot at all, it waits.
    let known_there = |slot: u32| {
        accounts
            .iter()
            .find(|seen| seen.slot == slot)
            .is_some_and(|seen| seen.identity(connector).is_some())
    };
    match choice.slot {
        Some(slot) if !known_there(slot) => Ok(Named {
            slots: vec![slot],
            chosen: Some(slot),
        }),
        chosen => Err(unsettled(connector, accounts, preference(), chosen)),
    }
}

/// `connector`'s status on each of `accounts`, as `connector_unavailable` gives it for a
/// pin or a preference.
fn statuses(connector: &str, accounts: &[Seen]) -> ConnectorUnavailable {
    ConnectorUnavailable::new(
        connector,
        accounts
            .iter()
            .map(|seen| AccountStatus::new(seen.slot, seen.status(connector)))
            .collect(),
    )
}

/// A choice of `preference` that names no account for `connector` now: the workspace it
/// wants isn't known on any account connected now, and its slot `chosen`, when it has
/// one, is known as another. It waits, and never moves (the rlx handoff addendum's 5.4):
/// with two or more accounts connected now and known as workspaces, `ambiguous_account`
/// over those that hold it, for the person to choose again; otherwise
/// `connector_unavailable`, on `chosen`, until the workspace is read somewhere or the
/// choice changes.
fn unsettled(
    connector: &str,
    accounts: &[Seen],
    preference: RoutePreference,
    chosen: Option<u32>,
) -> Refused {
    let mut holders: Vec<&Seen> = accounts.iter().filter(|s| s.holds(connector)).collect();
    let known = holders
        .iter()
        .filter(|seen| seen.identity(connector).is_some())
        .count();
    if known < 2 {
        return Refused::Unavailable {
            detail: statuses(connector, accounts).of_preference(preference),
            pinned: chosen,
        };
    }
    holders.sort_by_key(|seen| seen.slot);
    let candidates = holders
        .into_iter()
        .map(|seen| Candidate::new(seen.slot, seen.identity(connector).cloned()))
        .collect();
    Refused::Ambiguous(AmbiguousAccount::new(connector, candidates).of_preference(preference))
}

/// One account's usage, as the brain's `usage` says it (Python's figures and rule).
#[derive(Clone, Debug, Default, PartialEq, Deserialize)]
pub struct Room {
    /// Its slot.
    pub slot: u32,
    /// Its fullest window, percent used, from its last reading on record; `None` with no
    /// reading.
    #[serde(default)]
    pub used_percent: Option<f64>,
    /// Whether it refuses requests now.
    #[serde(default)]
    pub limited: bool,
    /// When its limit resets, when it is limited and rlx knows (RFC 3339).
    #[serde(default)]
    pub resets_at: Option<String>,
}

/// Every account's usage the brain gave, by slot; empty when it gave none.
pub type Usage = BTreeMap<u32, Room>;

/// What [`eligible`] decided.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Step {
    /// Neither `account` nor `connectors`: the app's environment.
    Default,
    /// The pinned account, which holds every connector.
    Pinned(u32),
    /// The accounts the routing preferences chose (#62), lowest slot first, each holding
    /// every connector: [`pick`] takes the one with the most headroom, or refuses them
    /// all as limited, naming `preference`, the run's first connector's choice. `chosen`
    /// is the slot a choice named by `account`, which the log names when an identity
    /// takes the run elsewhere.
    Preferred {
        candidates: Vec<u32>,
        preference: RoutePreference,
        chosen: Option<u32>,
    },
    /// The accounts the run may start on, by slot, lowest first: [`pick`] takes one.
    Candidates(Vec<u32>),
}

/// Why no account takes the run.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Refused {
    /// The pinned slot is no account rlx knows; or the one a preference chose, which it
    /// names.
    NoSuchAccount(u32, Option<RoutePreference>),
    /// rlxd doesn't know both homes of the pinned account, or of the one a preference
    /// chose.
    AccountUnknown(u32, Option<RoutePreference>),
    /// No account the run may start on holds `connector` connected; `pinned` when it was
    /// the run's pinned account that lacks it, or the one a preference chose (the
    /// detail's `preference` names it).
    Unavailable {
        detail: ConnectorUnavailable,
        pinned: Option<u32>,
    },
    /// Two or more accounts hold it, and aren't known to be the same one there.
    Ambiguous(AmbiguousAccount),
    /// Every account that holds them is limited.
    Limited(ConnectorAccountLimited),
}

/// The route of a run of `space` naming `connectors` (and the pin `pinned`), among
/// `accounts`, the accounts rlx knows, by `prefs`: the pin, else the preferences that
/// apply ([`preferred`]), else [`eligible`]'s rules.
pub fn route(
    pinned: Option<u32>,
    space: &str,
    connectors: &[String],
    prefs: &Preferences,
    accounts: &[Seen],
) -> Result<Step, Refused> {
    if pinned.is_none()
        && let Some(step) = preferred(space, connectors, prefs, accounts)?
    {
        return Ok(step);
    }
    eligible(pinned, connectors, accounts)
}

/// The account `prefs` choose for an unpinned run of `space` naming `connectors`, among
/// `accounts`: `None` when no preference applies, else [`Step::Preferred`] or why the
/// choice doesn't hold now (the [module](self)'s rules).
pub fn preferred(
    space: &str,
    connectors: &[String],
    prefs: &Preferences,
    accounts: &[Seen],
) -> Result<Option<Step>, Refused> {
    let applied = applied(space, connectors, prefs);
    let Some(first) = applied.first() else {
        return Ok(None);
    };
    let named = applied
        .iter()
        .map(|choice| resolve(choice, accounts))
        .collect::<Result<Vec<_>, _>>()?;
    let identity_on = |slot: u32, connector: &str| {
        accounts
            .iter()
            .find(|seen| seen.slot == slot)
            .and_then(|seen| seen.identity(connector).cloned())
    };
    // Every choice names the same accounts, or rlxd can't tell which the run is for.
    let mut common = named[0].slots.clone();
    for (at, choice) in named.iter().enumerate().skip(1) {
        let both: Vec<u32> = common
            .iter()
            .copied()
            .filter(|slot| choice.slots.contains(slot))
            .collect();
        if both.is_empty() {
            let other = &applied[at];
            let connector = other.connector.unwrap_or_default();
            let mut slots: Vec<u32> = named.iter().flat_map(|n| n.slots.iter().copied()).collect();
            slots.sort_unstable();
            slots.dedup();
            let candidates = slots
                .into_iter()
                .map(|slot| Candidate::new(slot, identity_on(slot, connector)))
                .collect();
            return Err(Refused::Ambiguous(
                AmbiguousAccount::new(connector, candidates)
                    .of_preference(other.preference.clone()),
            ));
        }
        common = both;
    }
    let of = |connector: &str| {
        applied
            .iter()
            .find(|a| a.connector == Some(connector))
            .unwrap_or(first)
            .preference
            .clone()
    };
    // Of those, the ones a run can start on with every connector, as a pin is taken.
    let serving: Vec<u32> = common
        .iter()
        .copied()
        .filter(|slot| {
            accounts
                .iter()
                .find(|seen| seen.slot == *slot)
                .is_some_and(|seen| seen.homes_known && connectors.iter().all(|c| seen.holds(c)))
        })
        .collect();
    if serving.is_empty() {
        // The first says why: an account rlx doesn't know, one without both homes, or the
        // connector it lacks. It is never another account's to take.
        let slot = common[0];
        let seen = accounts
            .iter()
            .find(|seen| seen.slot == slot)
            .ok_or_else(|| Refused::NoSuchAccount(slot, Some(first.preference.clone())))?;
        if !seen.homes_known {
            return Err(Refused::AccountUnknown(
                slot,
                Some(first.preference.clone()),
            ));
        }
        let missing = connectors
            .iter()
            .find(|c| !seen.holds(c))
            .map_or("", String::as_str);
        return Err(Refused::Unavailable {
            detail: statuses(missing, accounts).of_preference(of(missing)),
            pinned: Some(slot),
        });
    }
    let preference = connectors
        .first()
        .map_or_else(|| first.preference.clone(), |c| of(c));
    let chosen = named.iter().find_map(|n| n.chosen);
    Ok(Some(Step::Preferred {
        candidates: serving,
        preference,
        chosen,
    }))
}

/// Which accounts `connectors` (and the pin `pinned`) allow among `accounts`, the
/// accounts rlx knows, with no preference (the [module](self)'s rules, in their order).
pub fn eligible(
    pinned: Option<u32>,
    connectors: &[String],
    accounts: &[Seen],
) -> Result<Step, Refused> {
    let statuses = |connector: &str| {
        ConnectorUnavailable::new(
            connector,
            accounts
                .iter()
                .map(|seen| AccountStatus::new(seen.slot, seen.status(connector)))
                .collect(),
        )
    };
    if let Some(slot) = pinned {
        let seen = accounts
            .iter()
            .find(|seen| seen.slot == slot)
            .ok_or(Refused::NoSuchAccount(slot, None))?;
        if !seen.homes_known {
            return Err(Refused::AccountUnknown(slot, None));
        }
        if let Some(missing) = connectors.iter().find(|c| !seen.holds(c)) {
            return Err(Refused::Unavailable {
                detail: statuses(missing),
                pinned: Some(slot),
            });
        }
        return Ok(Step::Pinned(slot));
    }
    if connectors.is_empty() {
        return Ok(Step::Default);
    }
    // Narrowed connector by connector. The first that leaves none is named, with its
    // status on each account that held every one before it (every account, for the
    // first): connecting it on any of those is what the run needs, and none holds it
    // connected, so the refusal never says `connected` for it.
    let mut holders: Vec<&Seen> = accounts.iter().collect();
    for connector in connectors {
        let next: Vec<&Seen> = holders
            .iter()
            .copied()
            .filter(|seen| seen.holds(connector))
            .collect();
        if next.is_empty() {
            let detail = ConnectorUnavailable::new(
                connector,
                holders
                    .iter()
                    .map(|seen| AccountStatus::new(seen.slot, seen.status(connector)))
                    .collect(),
            );
            return Err(Refused::Unavailable {
                detail,
                pinned: None,
            });
        }
        holders = next;
    }
    holders.sort_by_key(|seen| seen.slot);
    if holders.len() > 1 {
        for connector in connectors {
            let first = holders[0].identity(connector);
            let same =
                first.is_some() && holders.iter().all(|seen| seen.identity(connector) == first);
            if !same {
                return Err(Refused::Ambiguous(AmbiguousAccount::new(
                    connector.clone(),
                    holders
                        .iter()
                        .map(|seen| Candidate::new(seen.slot, seen.identity(connector).cloned()))
                        .collect(),
                )));
            }
        }
    }
    Ok(Step::Candidates(
        holders.into_iter().map(|seen| seen.slot).collect(),
    ))
}

/// The account `candidates` (from [`eligible`]) start the run on, by `usage`: the one not
/// limited with the most room (least used; one with no reading after every one with
/// some; the lowest slot on a tie); or, when every one is limited,
/// `connector_account_limited` for `connector`, naming the one whose limit resets
/// soonest (one with no reset time after every one with some; the lowest slot on a tie).
pub fn pick(connector: &str, candidates: &[u32], usage: &Usage) -> Result<u32, Refused> {
    let room = |slot: &u32| usage.get(slot);
    let limited = |slot: &u32| room(slot).is_some_and(|room| room.limited);
    let free = candidates.iter().filter(|slot| !limited(slot));
    let used = |slot: &u32| {
        room(slot)
            .and_then(|room| room.used_percent)
            .filter(|percent| !percent.is_nan())
    };
    let best = free.min_by(|a, b| match (used(a), used(b)) {
        (Some(x), Some(y)) => x.partial_cmp(&y).unwrap_or(Ordering::Equal).then(a.cmp(b)),
        (Some(_), None) => Ordering::Less,
        (None, Some(_)) => Ordering::Greater,
        (None, None) => a.cmp(b),
    });
    if let Some(slot) = best {
        return Ok(*slot);
    }
    let resets = |slot: &u32| {
        room(slot)
            .and_then(|room| room.resets_at.as_deref())
            .and_then(|at| at.parse::<jiff::Timestamp>().ok())
    };
    let soonest = candidates
        .iter()
        .min_by(|a, b| match (resets(a), resets(b)) {
            (Some(x), Some(y)) => x.cmp(&y).then(a.cmp(b)),
            (Some(_), None) => Ordering::Less,
            (None, Some(_)) => Ordering::Greater,
            (None, None) => a.cmp(b),
        });
    let Some(slot) = soonest else {
        // `eligible` never gives no candidates; were it to, nothing holds the connector.
        return Err(Refused::Unavailable {
            detail: ConnectorUnavailable::new(connector, Vec::new()),
            pinned: None,
        });
    };
    let resets_at = resets(slot).map(|at| at.to_string());
    Err(Refused::Limited(ConnectorAccountLimited::new(
        connector, *slot, resets_at,
    )))
}

impl Refused {
    /// The refusal as `run.start` gives it: its code, a message for a person, and its
    /// detail. No message names a home or an identity: they are on the wire alone, in
    /// `ambiguous_account`'s detail.
    pub fn error(&self) -> ErrorBody {
        let body = |code: &str, message: String, hint: &str| {
            ErrorBody::new(code, message)
                .expect("a route's refusal has a code and a message")
                .with_hint(hint)
        };
        let with = |error: ErrorBody, detail: rlxd_proto::Detail| {
            error.clone().with_detail(detail).unwrap_or(error)
        };
        let chosen = |preference: &RoutePreference| {
            format!(
                "which the routing preference in {} chooses",
                preference.key.as_str()
            )
        };
        let again = |preference: &RoutePreference| {
            format!(
                "pin the run's account, or settings.set {} to change the choice",
                preference.key.as_str()
            )
        };
        match self {
            Self::NoSuchAccount(slot, None) => body(
                codes::NO_SUCH_ACCOUNT,
                format!("rlx knows no Claude Code account {slot}"),
                "connectors.list names the accounts rlx knows",
            ),
            Self::NoSuchAccount(slot, Some(preference)) => with(
                body(
                    codes::NO_SUCH_ACCOUNT,
                    format!(
                        "rlx knows no Claude Code account {slot}, {}",
                        chosen(preference)
                    ),
                    &format!(
                        "connectors.list names the accounts rlx knows; {}",
                        again(preference)
                    ),
                ),
                PreferredAccount::new(*slot, preference.clone()).into(),
            ),
            Self::AccountUnknown(slot, preference) => {
                let of = preference
                    .as_ref()
                    .map_or_else(String::new, |p| format!(", {}", chosen(p)));
                let error = body(
                    codes::ACCOUNT_UNKNOWN,
                    format!(
                        "rlxd doesn't know both homes of account {slot}{of}, so it starts no \
                         run there rather than one on another account's"
                    ),
                    "rlxd learns them from rlx: connectors.list {\"refresh\": true} asks again",
                );
                match preference {
                    Some(preference) => with(
                        error,
                        PreferredAccount::new(*slot, preference.clone()).into(),
                    ),
                    None => error,
                }
            }
            Self::Unavailable { detail, pinned } => {
                let connected_on = |slot: u32| {
                    detail
                        .accounts
                        .iter()
                        .any(|a| a.account == slot && a.status == RouteStatus::Connected)
                };
                let message = match (pinned, &detail.preference) {
                    // Connected there, but known as another workspace than the choice's.
                    (Some(slot), Some(preference)) if connected_on(*slot) => format!(
                        "{} on account {slot} is another workspace than the routing \
                         preference in {} chooses",
                        detail.connector,
                        preference.key.as_str()
                    ),
                    (Some(slot), Some(preference)) => format!(
                        "{} is not connected on account {slot}, {}",
                        detail.connector,
                        chosen(preference)
                    ),
                    (None, Some(preference)) => format!(
                        "no account rlxd can start the run on is known to hold {} as the \
                         routing preference in {} chooses",
                        detail.connector,
                        preference.key.as_str()
                    ),
                    (Some(slot), None) => format!(
                        "{} is not connected on account {slot}, which the run pins",
                        detail.connector
                    ),
                    (None, _) => format!(
                        "{} is connected on no account rlxd can start the run on",
                        detail.connector
                    ),
                };
                // A preference's names the fix first, as the handoff quotes it: "Connect
                // <connector> on slot N" (the rlx handoff addendum's 5.4, 7.5); or, connected
                // there as another workspace, that it is (#5498 MINOR 5).
                let hint = match (&detail.preference, pinned) {
                    (Some(preference), Some(slot)) if connected_on(*slot) => format!(
                        "{} on slot {slot} is another workspace; {}",
                        detail.connector,
                        again(preference)
                    ),
                    (Some(preference), Some(slot)) => format!(
                        "Connect {} on slot {slot}; or {}",
                        detail.connector,
                        again(preference)
                    ),
                    (Some(preference), None) => format!(
                        "Connect {} where the chosen workspace is, or connectors.list \
                         {{\"refresh\": true}} reads who each account is; or {}",
                        detail.connector,
                        again(preference)
                    ),
                    (None, _) => "connectors.login signs a connector in again, and \
                                  connectors.list {\"refresh\": true} reads each account's again"
                        .to_owned(),
                };
                with(
                    body(codes::CONNECTOR_UNAVAILABLE, message, &hint),
                    detail.clone().into(),
                )
            }
            Self::Ambiguous(detail) => {
                let slots: Vec<String> = detail
                    .candidates
                    .iter()
                    .map(|c| c.account.to_string())
                    .collect();
                let error = match &detail.preference {
                    Some(preference) => body(
                        codes::AMBIGUOUS_ACCOUNT,
                        format!(
                            "the routing preferences don't settle which of accounts {} takes \
                             the run for {}: the one in {} no longer holds",
                            slots.join(", "),
                            detail.connector,
                            preference.key.as_str()
                        ),
                        &again(preference),
                    ),
                    None => body(
                        codes::AMBIGUOUS_ACCOUNT,
                        format!(
                            "{} is connected on accounts {}, which rlxd can't tell are the \
                             same one there",
                            detail.connector,
                            slots.join(", ")
                        ),
                        "pin the run's account",
                    ),
                };
                with(error, detail.clone().into())
            }
            Self::Limited(detail) => {
                let until = detail
                    .resets_at
                    .as_deref()
                    .map_or_else(String::new, |at| format!(" until {at}"));
                let error = match &detail.preference {
                    Some(preference) => body(
                        codes::CONNECTOR_ACCOUNT_LIMITED,
                        format!(
                            "{} goes on account {}, {}, which is usage-limited{until}: rlxd \
                             moves the run to no other",
                            detail.connector,
                            detail.account,
                            chosen(preference)
                        ),
                        &format!("wait for the limit to reset; or {}", again(preference)),
                    ),
                    None => body(
                        codes::CONNECTOR_ACCOUNT_LIMITED,
                        format!(
                            "{} is connected only on account {}, which is usage-limited{until}",
                            detail.connector, detail.account
                        ),
                        "wait for the limit to reset, or connect it on another account",
                    ),
                };
                with(error, detail.clone().into())
            }
        }
    }

    /// This refusal, of `preference`'s choice: a limit's names it.
    fn of_preference(self, preference: RoutePreference) -> Self {
        match self {
            Self::Limited(detail) => Self::Limited(detail.of_preference(preference)),
            other => other,
        }
    }
}

/// Gives [`route`] and [`pick`] the connector map, the routing preferences and the
/// brain's usage.
pub struct Router {
    connectors: Arc<Connectors>,
    brain: Arc<Brain>,
    settings: Arc<Settings>,
}

/// The preferences as read, and each key's version, for the log.
struct Read {
    prefs: Preferences,
    connectors_version: u64,
    spaces_version: u64,
}

impl Router {
    /// Routes by `connectors`' map and the preferences in `settings`, with `brain`'s
    /// usage.
    pub fn new(
        connectors: Arc<Connectors>,
        brain: Arc<Brain>,
        settings: Arc<Settings>,
    ) -> Arc<Self> {
        Arc::new(Self {
            connectors,
            brain,
            settings,
        })
    }

    /// The routing preferences, as the settings hold them now (in memory: no disk). A
    /// value the settings hold has passed the reader's check already, so one that can't be
    /// read here is rlxd's fault: the route fails, rather than run as if it said nothing.
    fn preferences(&self) -> Result<Read, ErrorBody> {
        // Why not, as the key and the kind of problem alone: the log never names a
        // connector id or a space name (#5498).
        let value = |key: &'static str| {
            let setting = self
                .settings
                .get(key)
                .map_err(|_| (key, "its setting can't be read"))?;
            Ok::<_, (&str, &str)>((setting.version, setting.value))
        };
        let read = || {
            let (connectors_version, connectors) = value(routing::keys::CONNECTORS)?;
            let (spaces_version, spaces) = value(routing::keys::SPACES)?;
            let connectors = connectors
                .map(|v| routing::connectors_of(&v, false))
                .transpose()
                .map_err(|why| (routing::keys::CONNECTORS, why.kind))?
                .unwrap_or_default();
            let spaces = spaces
                .map(|v| routing::spaces_of(&v, false))
                .transpose()
                .map_err(|why| (routing::keys::SPACES, why.kind))?
                .unwrap_or_default();
            Ok::<_, (&str, &str)>(Read {
                prefs: Preferences { connectors, spaces },
                connectors_version,
                spaces_version,
            })
        };
        read().map_err(|(key, kind)| {
            error!("route: the routing preferences could not be read: {key}: {kind}");
            ErrorBody::new(
                codes::INTERNAL,
                "rlxd could not read its routing preferences, so it routes no run by them",
            )
            .expect("an internal error has a code and a message")
            .with_hint("pin the run's account; rlxd's log says why")
        })
    }

    /// Refuses an unpinned run that a routing key set aside at start could decide, until a
    /// set or a delete of that key (#5498). rlxd can't tell what the key chose, so routing
    /// such a run by the rest, or by the strict rule, could put it on another workspace's
    /// account. `routing.connectors` could decide any run naming a connector;
    /// `routing.spaces` a run of a space it names, or any run when what it held can't be
    /// read as an object. Refused as a read error is, naming the key alone.
    fn set_aside(&self, params: &RunStartParams) -> Result<(), ErrorBody> {
        for key in routing::keys::ALL {
            let Some(aside) = self.settings.set_aside(key) else {
                continue;
            };
            let decides = if *key == routing::keys::CONNECTORS {
                !params.connectors.is_empty()
            } else {
                match &aside.value {
                    Some(serde_json::Value::Object(spaces)) => spaces.contains_key(&params.space),
                    _ => true,
                }
            };
            if decides {
                info!(
                    "run {}: refused, as {key} was set aside at start and no set or delete \
                     of it has come since",
                    params.run_id
                );
                return Err(ErrorBody::new(
                    codes::INTERNAL,
                    format!(
                        "rlxd set {key} aside at start, as it could not read it, so it routes \
                         no run {key} could decide"
                    ),
                )
                .expect("an internal error has a code and a message")
                .with_hint(format!(
                    "settings.set {key} again, or settings.delete it; until then, pin the \
                     run's account"
                )));
            }
        }
        Ok(())
    }

    /// Whether routing `params` asks the brain for usage: a route by connectors, with no
    /// pin, whether a routing preference or the connectors choose its account (a chosen
    /// account at its limit refuses the run).
    pub fn wants_usage(params: &RunStartParams) -> bool {
        params.account.is_none() && !params.connectors.is_empty()
    }

    /// Every account's usage, as the brain says: empty when it can't say (no brain, or
    /// it didn't answer in time). Then every account ranks as one with no reading, and
    /// none is refused as limited.
    pub async fn usage(&self) -> Usage {
        if let Some(usage) = test_usage() {
            return usage;
        }
        let data = match self
            .brain
            .call("usage", Data::new(), USAGE_ACCEPT, USAGE_RUN)
            .await
        {
            Ok(data) => data,
            Err(CallError::NotDelivered(error) | CallError::Failed(error)) => {
                info!("route: no usage: the brain said {}", error.code);
                return Usage::new();
            }
            Err(CallError::TimedOut) => {
                info!("route: no usage: the brain did not answer in time");
                return Usage::new();
            }
        };
        match usage_of(serde_json::Value::Object(data)) {
            Ok(usage) => usage,
            Err(why) => {
                info!("route: no usage: {why}");
                Usage::new()
            }
        }
    }

    /// The account `params` start on, as [`RunAccount`]: its slot for a pinned or routed
    /// run, none (worked out at each attempt) for a default one; or the refusal. `usage`
    /// is what [`Router::usage`] gave, when [`Router::wants_usage`] said to ask: without
    /// it, a route by connectors ranks every account as one with no reading.
    pub fn route(
        &self,
        params: &RunStartParams,
        usage: Option<&Usage>,
    ) -> Result<RunAccount, ErrorBody> {
        let accounts = self.connectors.route_view();
        // A pin reads no preference, so one rlxd can't read, or set aside, never refuses a
        // pinned run.
        let read = match params.account {
            Some(_) => None,
            None => {
                self.set_aside(params)?;
                Some(self.preferences()?)
            }
        };
        let none = Preferences::default();
        let prefs = read.as_ref().map_or(&none, |read| &read.prefs);
        let step = route(
            params.account,
            &params.space,
            &params.connectors,
            prefs,
            &accounts,
        )
        .map_err(|refused| refused.error())?;
        match step {
            Step::Default => Ok(RunAccount::new(None, RouteBy::Default)),
            Step::Pinned(slot) => Ok(RunAccount::new(Some(slot), RouteBy::Pinned)),
            Step::Preferred {
                candidates,
                preference,
                chosen,
            } => {
                // The chosen accounts' room decides among them, and their limits refuse the
                // run: it never moves to another account. A space's account, for a run with
                // no connectors, is one account, and as a pin's, no limit refuses it.
                let slot = match params.connectors.first() {
                    Some(first) => {
                        let none = Usage::new();
                        pick(first, &candidates, usage.unwrap_or(&none))
                            .map_err(|refused| refused.of_preference(preference.clone()).error())?
                    }
                    None => candidates[0],
                };
                if let Some(read) = &read {
                    let version = match preference.key {
                        PreferenceKey::Connectors => read.connectors_version,
                        PreferenceKey::Spaces => read.spaces_version,
                    };
                    info!(
                        "run {}: account {slot} is the choice of {}, at version {version}",
                        params.run_id,
                        preference.key.as_str()
                    );
                    if let Some(named) = chosen.filter(|named| *named != slot) {
                        info!(
                            "run {}: a choice in the routing preferences names account \
                             {named}, but the identity it names is account {slot}'s: \
                             account {slot} takes the run",
                            params.run_id
                        );
                    }
                }
                Ok(RunAccount::new(Some(slot), RouteBy::Preference))
            }
            Step::Candidates(candidates) => {
                let none = Usage::new();
                let first = params.connectors.first().map_or("", String::as_str);
                let slot = pick(first, &candidates, usage.unwrap_or(&none))
                    .map_err(|refused| refused.error())?;
                Ok(RunAccount::new(Some(slot), RouteBy::Connectors))
            }
        }
    }
}

/// The brain's `usage` reply: `{accounts: [{slot, used_percent?, limited, resets_at?}]}`.
fn usage_of(reply: serde_json::Value) -> Result<Usage, String> {
    #[derive(Deserialize)]
    struct Reply {
        accounts: Vec<Room>,
    }
    let reply: Reply = serde_json::from_value(reply)
        .map_err(|e| format!("the brain's usage was not read: {e}"))?;
    Ok(reply
        .accounts
        .into_iter()
        .map(|room| (room.slot, room))
        .collect())
}

/// Test builds only: `RLXD_TEST_USAGE` names a file holding the usage, as the brain's
/// `usage` would answer it, read each time it is asked for.
#[cfg(feature = "debug-methods")]
fn test_usage() -> Option<Usage> {
    let path = std::env::var_os("RLXD_TEST_USAGE")?;
    let read = std::fs::read_to_string(&path)
        .map_err(|e| format!("RLXD_TEST_USAGE could not be read: {e}"))
        .and_then(|text| serde_json::from_str(&text).map_err(|e| format!("RLXD_TEST_USAGE: {e}")))
        .and_then(usage_of);
    Some(read.unwrap_or_else(|why| {
        info!("route: no usage: {why}");
        Usage::new()
    }))
}

#[cfg(not(feature = "debug-methods"))]
fn test_usage() -> Option<Usage> {
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    const SLACK: &str = "claude.ai Slack";
    const GMAIL: &str = "claude.ai Gmail";

    fn who(workspace: &str) -> ConnectorIdentity {
        let mut identity = ConnectorIdentity::default();
        identity.workspace = Some(workspace.to_owned());
        identity
    }

    fn row(id: &str, state: ConnectorState, identity: Option<ConnectorIdentity>) -> Held {
        Held {
            id: id.to_owned(),
            state,
            identity,
        }
    }

    fn account(slot: u32, rows: Vec<Held>) -> Seen {
        Seen {
            slot,
            homes_known: true,
            connectors: Some(rows),
        }
    }

    fn connected(slot: u32, id: &str, identity: Option<&str>) -> Seen {
        account(
            slot,
            vec![row(id, ConnectorState::Connected, identity.map(who))],
        )
    }

    fn names(ids: &[&str]) -> Vec<String> {
        ids.iter().map(|id| (*id).to_owned()).collect()
    }

    fn room(slot: u32, used: Option<f64>, limited: bool, resets_at: Option<&str>) -> Room {
        Room {
            slot,
            used_percent: used,
            limited,
            resets_at: resets_at.map(str::to_owned),
        }
    }

    fn usage(rooms: Vec<Room>) -> Usage {
        rooms.into_iter().map(|r| (r.slot, r)).collect()
    }

    fn unavailable(refused: Result<Step, Refused>) -> (ConnectorUnavailable, Option<u32>) {
        match refused {
            Err(Refused::Unavailable { detail, pinned }) => (detail, pinned),
            other => panic!("not connector_unavailable: {other:?}"),
        }
    }

    // Default.

    #[test]
    fn neither_a_pin_nor_connectors_is_the_default_route() {
        let accounts = vec![connected(1, SLACK, None)];
        assert_eq!(eligible(None, &[], &accounts), Ok(Step::Default));
        assert_eq!(eligible(None, &[], &[]), Ok(Step::Default));
    }

    // Pinned.

    #[test]
    fn a_pin_with_no_connectors_is_taken_where_rlx_knows_the_account() {
        let accounts = vec![connected(1, SLACK, None), account(2, Vec::new())];
        assert_eq!(eligible(Some(2), &[], &accounts), Ok(Step::Pinned(2)));
    }

    #[test]
    fn a_pin_to_an_account_rlx_does_not_know_is_no_such_account() {
        let accounts = vec![connected(1, SLACK, None)];
        assert_eq!(
            eligible(Some(4), &names(&[SLACK]), &accounts),
            Err(Refused::NoSuchAccount(4, None))
        );
        assert_eq!(
            Refused::NoSuchAccount(4, None).error().code,
            codes::NO_SUCH_ACCOUNT
        );
    }

    #[test]
    fn a_pin_to_an_account_without_both_homes_is_account_unknown() {
        let mut two = connected(2, SLACK, None);
        two.homes_known = false;
        let accounts = vec![connected(1, SLACK, None), two];
        assert_eq!(
            eligible(Some(2), &names(&[SLACK]), &accounts),
            Err(Refused::AccountUnknown(2, None))
        );
        assert_eq!(
            Refused::AccountUnknown(2, None).error().code,
            codes::ACCOUNT_UNKNOWN
        );
    }

    #[test]
    fn a_pin_lacking_a_connector_is_connector_unavailable_with_every_accounts_status() {
        let accounts = vec![
            connected(1, SLACK, Some("Acme")),
            account(2, vec![row(SLACK, ConnectorState::NeedsAuth, None)]),
            account(3, Vec::new()),
        ];
        let (detail, pinned) = unavailable(eligible(Some(2), &names(&[SLACK]), &accounts));
        assert_eq!(pinned, Some(2));
        assert_eq!(detail.connector, SLACK);
        assert_eq!(
            detail.accounts,
            vec![
                AccountStatus::new(1, RouteStatus::Connected),
                AccountStatus::new(2, RouteStatus::NeedsAuth),
                AccountStatus::new(3, RouteStatus::Absent),
            ]
        );
        let error = Refused::Unavailable {
            detail,
            pinned: Some(2),
        }
        .error();
        assert_eq!(error.code, codes::CONNECTOR_UNAVAILABLE);
        assert!(error.message.contains("account 2"), "{}", error.message);
        assert!(error.detail.is_some());
    }

    #[test]
    fn a_pin_needs_every_connector_and_names_the_first_it_lacks() {
        let accounts = vec![account(
            2,
            vec![
                row(SLACK, ConnectorState::Connected, None),
                row(GMAIL, ConnectorState::Pending, None),
            ],
        )];
        let (detail, _) = unavailable(eligible(Some(2), &names(&[SLACK, GMAIL]), &accounts));
        assert_eq!(detail.connector, GMAIL);
        assert_eq!(
            detail.accounts,
            vec![AccountStatus::new(2, RouteStatus::Pending)]
        );
        assert_eq!(
            eligible(Some(2), &names(&[SLACK]), &accounts),
            Ok(Step::Pinned(2))
        );
    }

    #[test]
    fn a_pin_is_taken_whatever_the_other_accounts_identities_are() {
        // D2's ambiguity is for an unpinned run alone: the pin is the client's answer.
        let accounts = vec![connected(1, SLACK, Some("Acme")), connected(2, SLACK, None)];
        assert_eq!(
            eligible(Some(2), &names(&[SLACK]), &accounts),
            Ok(Step::Pinned(2))
        );
    }

    // By connectors: who holds them.

    #[test]
    fn the_sole_account_holding_the_connector_connected_is_the_only_candidate() {
        let accounts = vec![
            connected(1, SLACK, None),
            account(2, vec![row(SLACK, ConnectorState::NeedsAuth, None)]),
        ];
        assert_eq!(
            eligible(None, &names(&[SLACK]), &accounts),
            Ok(Step::Candidates(vec![1]))
        );
    }

    #[test]
    fn no_account_holding_it_is_connector_unavailable_with_each_status() {
        let mut unknown = connected(4, SLACK, None);
        unknown.homes_known = false;
        let accounts = vec![
            account(1, vec![row(SLACK, ConnectorState::Failed, None)]),
            Seen {
                slot: 2,
                homes_known: true,
                connectors: None,
            },
            account(3, vec![row(GMAIL, ConnectorState::Connected, None)]),
            unknown,
        ];
        let (detail, pinned) = unavailable(eligible(None, &names(&[SLACK]), &accounts));
        assert_eq!(pinned, None);
        assert_eq!(
            detail.accounts,
            vec![
                AccountStatus::new(1, RouteStatus::Failed),
                AccountStatus::new(2, RouteStatus::Unread),
                AccountStatus::new(3, RouteStatus::Absent),
                // Connected there, but no run starts on an account without both homes.
                AccountStatus::new(4, RouteStatus::Unread),
            ]
        );
    }

    #[test]
    fn with_no_account_known_every_connector_is_unavailable() {
        let (detail, _) = unavailable(eligible(None, &names(&[SLACK]), &[]));
        assert_eq!(detail.connector, SLACK);
        assert!(detail.accounts.is_empty());
    }

    #[test]
    fn an_account_needs_every_connector_and_the_first_that_leaves_none_is_named() {
        // Slack on 1 and 2, Gmail on 2 and 3: account 2 alone holds both.
        let accounts = vec![
            connected(1, SLACK, None),
            account(
                2,
                vec![
                    row(SLACK, ConnectorState::Connected, None),
                    row(GMAIL, ConnectorState::Connected, None),
                ],
            ),
            connected(3, GMAIL, None),
        ];
        assert_eq!(
            eligible(None, &names(&[SLACK, GMAIL]), &accounts),
            Ok(Step::Candidates(vec![2]))
        );
        // Slack on 1 alone, Gmail on 3 alone: none holds both, and Gmail is the one that
        // leaves none after Slack. It is named with its status on account 1 alone, the
        // one that holds Slack: connecting Gmail there is what the run needs. Account 3,
        // which lacks Slack, is not listed: its Gmail is connected, which would mislead.
        let apart = vec![connected(1, SLACK, None), connected(3, GMAIL, None)];
        let (detail, _) = unavailable(eligible(None, &names(&[SLACK, GMAIL]), &apart));
        assert_eq!(detail.connector, GMAIL);
        assert_eq!(
            detail.accounts,
            vec![AccountStatus::new(1, RouteStatus::Absent)]
        );
    }

    #[test]
    fn an_unavailable_connector_is_never_said_connected_where_it_is_listed() {
        let both = |slot, slack: ConnectorState, gmail: ConnectorState| {
            account(slot, vec![row(SLACK, slack, None), row(GMAIL, gmail, None)])
        };
        let mut unknown = both(4, ConnectorState::Connected, ConnectorState::Connected);
        unknown.homes_known = false;
        let cases = vec![
            vec![
                both(1, ConnectorState::Connected, ConnectorState::NeedsAuth),
                both(2, ConnectorState::NeedsAuth, ConnectorState::Connected),
                unknown.clone(),
            ],
            vec![
                both(1, ConnectorState::Failed, ConnectorState::Connected),
                both(2, ConnectorState::Pending, ConnectorState::Connected),
            ],
            vec![unknown],
        ];
        for accounts in cases {
            let (detail, _) = unavailable(eligible(None, &names(&[SLACK, GMAIL]), &accounts));
            assert!(
                detail
                    .accounts
                    .iter()
                    .all(|a| a.status != RouteStatus::Connected),
                "{detail:?}"
            );
        }
        // Slack on 1 (Gmail needs-auth there) and on 2 (Gmail connected there, Slack not):
        // Gmail is named, with account 1's status alone.
        let accounts = vec![
            both(1, ConnectorState::Connected, ConnectorState::NeedsAuth),
            both(2, ConnectorState::NeedsAuth, ConnectorState::Connected),
        ];
        let (detail, _) = unavailable(eligible(None, &names(&[SLACK, GMAIL]), &accounts));
        assert_eq!(detail.connector, GMAIL);
        assert_eq!(
            detail.accounts,
            vec![AccountStatus::new(1, RouteStatus::NeedsAuth)]
        );
    }

    #[test]
    fn a_connector_still_pending_or_needing_auth_is_not_connected_now() {
        for state in [
            ConnectorState::Pending,
            ConnectorState::NeedsAuth,
            ConnectorState::Failed,
        ] {
            let accounts = vec![account(1, vec![row(SLACK, state, Some(who("Acme")))])];
            assert!(
                matches!(
                    eligible(None, &names(&[SLACK]), &accounts),
                    Err(Refused::Unavailable { .. })
                ),
                "{state:?}"
            );
        }
    }

    // By connectors: D2, the strict rule.

    #[test]
    fn two_holders_with_different_identities_are_ambiguous() {
        let accounts = vec![
            connected(1, SLACK, Some("Acme")),
            connected(3, SLACK, Some("Other")),
        ];
        let Err(Refused::Ambiguous(detail)) = eligible(None, &names(&[SLACK]), &accounts) else {
            panic!("not ambiguous");
        };
        assert_eq!(detail.connector, SLACK);
        assert_eq!(
            detail.candidates,
            vec![
                Candidate::new(1, Some(who("Acme"))),
                Candidate::new(3, Some(who("Other"))),
            ]
        );
        let error = Refused::Ambiguous(detail).error();
        assert_eq!(error.code, codes::AMBIGUOUS_ACCOUNT);
        // The identities are in the detail alone, never in the message.
        assert!(!error.message.contains("Acme"), "{}", error.message);
        assert!(error.message.contains("1, 3"), "{}", error.message);
    }

    #[test]
    fn two_holders_with_unknown_identities_are_ambiguous_with_nulls() {
        let accounts = vec![connected(1, SLACK, None), connected(2, SLACK, None)];
        let Err(Refused::Ambiguous(detail)) = eligible(None, &names(&[SLACK]), &accounts) else {
            panic!("not ambiguous");
        };
        assert_eq!(
            detail.candidates,
            vec![Candidate::new(1, None), Candidate::new(2, None)]
        );
        let printed = serde_json::to_value(&detail).unwrap();
        assert!(printed["candidates"][0]["identity"].is_null(), "{printed}");
    }

    #[test]
    fn one_known_and_one_unknown_identity_are_ambiguous() {
        let accounts = vec![connected(1, SLACK, Some("Acme")), connected(2, SLACK, None)];
        let Err(Refused::Ambiguous(detail)) = eligible(None, &names(&[SLACK]), &accounts) else {
            panic!("not ambiguous");
        };
        assert_eq!(
            detail.candidates,
            vec![
                Candidate::new(1, Some(who("Acme"))),
                Candidate::new(2, None)
            ]
        );
        // Whichever is first.
        let flipped = vec![connected(1, SLACK, None), connected(2, SLACK, Some("Acme"))];
        assert!(matches!(
            eligible(None, &names(&[SLACK]), &flipped),
            Err(Refused::Ambiguous(_))
        ));
    }

    #[test]
    fn two_holders_known_to_be_the_same_identity_go_to_the_rank() {
        let accounts = vec![
            connected(1, SLACK, Some("Acme")),
            connected(3, SLACK, Some("Acme")),
        ];
        assert_eq!(
            eligible(None, &names(&[SLACK]), &accounts),
            Ok(Step::Candidates(vec![1, 3]))
        );
    }

    #[test]
    fn a_sole_holder_needs_no_identity() {
        let accounts = vec![connected(2, SLACK, None), account(1, Vec::new())];
        assert_eq!(
            eligible(None, &names(&[SLACK]), &accounts),
            Ok(Step::Candidates(vec![2]))
        );
    }

    #[test]
    fn every_connector_must_be_known_the_same_and_the_first_that_isnt_is_named() {
        let both = |slot, gmail: Option<&str>| {
            account(
                slot,
                vec![
                    row(SLACK, ConnectorState::Connected, Some(who("Acme"))),
                    row(GMAIL, ConnectorState::Connected, gmail.map(who)),
                ],
            )
        };
        let accounts = vec![both(1, Some("one")), both(2, Some("two"))];
        let Err(Refused::Ambiguous(detail)) = eligible(None, &names(&[SLACK, GMAIL]), &accounts)
        else {
            panic!("not ambiguous");
        };
        assert_eq!(detail.connector, GMAIL);
        let unknown = vec![both(1, Some("one")), both(2, None)];
        let Err(Refused::Ambiguous(detail)) = eligible(None, &names(&[SLACK, GMAIL]), &unknown)
        else {
            panic!("not ambiguous");
        };
        assert_eq!(detail.connector, GMAIL);
        let same = vec![both(1, Some("one")), both(2, Some("one"))];
        assert_eq!(
            eligible(None, &names(&[SLACK, GMAIL]), &same),
            Ok(Step::Candidates(vec![1, 2]))
        );
    }

    #[test]
    fn ambiguity_counts_only_accounts_that_hold_every_connector() {
        // Account 3 holds Slack under another workspace but not Gmail: it is no
        // candidate, so it makes nothing ambiguous.
        let accounts = vec![
            account(
                1,
                vec![
                    row(SLACK, ConnectorState::Connected, Some(who("Acme"))),
                    row(GMAIL, ConnectorState::Connected, None),
                ],
            ),
            connected(3, SLACK, Some("Other")),
        ];
        assert_eq!(
            eligible(None, &names(&[SLACK, GMAIL]), &accounts),
            Ok(Step::Candidates(vec![1]))
        );
    }

    #[test]
    fn an_identity_is_read_only_from_a_row_connected_now() {
        // Account 2's Slack row is connected, so it is a holder; its identity is known.
        // Account 3's is pending: not a holder, and its identity counts for nothing.
        let accounts = vec![
            connected(1, SLACK, Some("Acme")),
            connected(2, SLACK, Some("Acme")),
            account(
                3,
                vec![row(SLACK, ConnectorState::Pending, Some(who("Other")))],
            ),
        ];
        assert_eq!(
            eligible(None, &names(&[SLACK]), &accounts),
            Ok(Step::Candidates(vec![1, 2]))
        );
        assert_eq!(
            account(3, vec![row(SLACK, ConnectorState::Pending, Some(who("x")))]).identity(SLACK),
            None
        );
    }

    #[test]
    fn candidates_and_their_ambiguity_are_listed_lowest_slot_first() {
        let accounts = vec![
            connected(3, SLACK, Some("a")),
            connected(1, SLACK, Some("b")),
        ];
        let Err(Refused::Ambiguous(detail)) = eligible(None, &names(&[SLACK]), &accounts) else {
            panic!("not ambiguous");
        };
        let slots: Vec<u32> = detail.candidates.iter().map(|c| c.account).collect();
        assert_eq!(slots, vec![1, 3]);
    }

    // By connectors: the rank.

    #[test]
    fn the_least_used_account_not_limited_is_picked() {
        let usage = usage(vec![
            room(1, Some(70.0), false, None),
            room(2, Some(10.0), false, None),
            room(3, Some(40.0), false, None),
        ]);
        assert_eq!(pick(SLACK, &[1, 2, 3], &usage), Ok(2));
    }

    #[test]
    fn an_account_with_no_reading_ranks_last_but_stays_eligible() {
        let usage = usage(vec![
            room(1, None, false, None),
            room(2, Some(95.0), false, None),
        ]);
        assert_eq!(pick(SLACK, &[1, 2], &usage), Ok(2));
        // An account the brain says nothing of is one with no reading.
        assert_eq!(pick(SLACK, &[1, 3], &usage), Ok(1));
        assert_eq!(
            pick(SLACK, &[3], &usage),
            Ok(3),
            "alone, it is still picked"
        );
    }

    #[test]
    fn with_no_usage_at_all_the_lowest_slot_is_picked() {
        assert_eq!(pick(SLACK, &[2, 3], &Usage::new()), Ok(2));
    }

    #[test]
    fn a_tie_goes_to_the_lowest_slot() {
        let usage = usage(vec![
            room(3, Some(20.0), false, None),
            room(2, Some(20.0), false, None),
        ]);
        assert_eq!(pick(SLACK, &[3, 2], &usage), Ok(2));
    }

    #[test]
    fn a_reading_that_is_no_number_is_no_reading() {
        let usage = usage(vec![
            room(1, Some(f64::NAN), false, None),
            room(2, Some(99.0), false, None),
        ]);
        assert_eq!(pick(SLACK, &[1, 2], &usage), Ok(2));
    }

    #[test]
    fn a_limited_account_is_skipped_for_one_that_isnt() {
        let usage = usage(vec![
            room(1, Some(0.0), true, Some("2026-11-28T17:00:00Z")),
            room(2, Some(90.0), false, None),
        ]);
        assert_eq!(pick(SLACK, &[1, 2], &usage), Ok(2));
    }

    #[test]
    fn a_limited_sole_holder_is_connector_account_limited_with_its_reset() {
        let usage = usage(vec![room(
            1,
            Some(100.0),
            true,
            Some("2026-11-28T17:00:00Z"),
        )]);
        let Err(Refused::Limited(detail)) = pick(SLACK, &[1], &usage) else {
            panic!("not limited");
        };
        assert_eq!(
            detail,
            ConnectorAccountLimited::new(SLACK, 1, Some("2026-11-28T17:00:00Z".to_owned()))
        );
        let error = Refused::Limited(detail).error();
        assert_eq!(error.code, codes::CONNECTOR_ACCOUNT_LIMITED);
        assert!(
            error.message.contains("until 2026-11-28T17:00:00Z"),
            "{}",
            error.message
        );
    }

    #[test]
    fn every_holder_limited_names_the_soonest_reset() {
        let usage = usage(vec![
            room(1, None, true, Some("2026-11-29T09:00:00Z")),
            room(2, None, true, None),
            room(3, None, true, Some("2026-11-28T21:00:00+01:00")),
        ]);
        let Err(Refused::Limited(detail)) = pick(SLACK, &[1, 2, 3], &usage) else {
            panic!("not limited");
        };
        assert_eq!(detail.account, 3);
        // In UTC, as rlxd writes times.
        assert_eq!(detail.resets_at.as_deref(), Some("2026-11-28T20:00:00Z"));
        // None with a reset time: the lowest slot, and no time.
        let unknown = usage_of_slots(&[1, 2]);
        let Err(Refused::Limited(detail)) = pick(SLACK, &[2, 1], &unknown) else {
            panic!("not limited");
        };
        assert_eq!((detail.account, detail.resets_at), (1, None));
    }

    fn usage_of_slots(slots: &[u32]) -> Usage {
        usage(slots.iter().map(|s| room(*s, None, true, None)).collect())
    }

    #[test]
    fn ambiguity_is_decided_before_limits() {
        // Slack on 1 (Acme, limited) and 2 (Other, free): picking 2 would trade Acme's
        // workspace for Other's, so it is ambiguous before any usage is read.
        let accounts = vec![
            connected(1, SLACK, Some("Acme")),
            connected(2, SLACK, Some("Other")),
        ];
        assert!(matches!(
            eligible(None, &names(&[SLACK]), &accounts),
            Err(Refused::Ambiguous(_))
        ));
    }

    #[test]
    fn the_brains_reply_is_read_by_slot() {
        let reply = serde_json::json!({"accounts": [
            {"slot": 1, "used_percent": 40.5, "limited": false, "read_at": "2026-11-28T10:00:00Z"},
            {"slot": 2, "limited": true, "resets_at": "2026-11-28T17:00:00Z"},
            {"slot": 3}
        ]});
        let usage = usage_of(reply).unwrap();
        assert_eq!(usage[&1].used_percent, Some(40.5));
        assert!(usage[&2].limited);
        assert_eq!(usage[&2].resets_at.as_deref(), Some("2026-11-28T17:00:00Z"));
        assert_eq!(usage[&3], room(3, None, false, None));
        assert!(usage_of(serde_json::json!({"rows": []})).is_err());
    }

    #[test]
    fn only_a_route_by_connectors_with_no_pin_asks_for_usage() {
        let id = rlxd_proto::RunId::new("0f8e2d6c-3b1a-4c5d-9e7f-1a2b3c4d5e6f").unwrap();
        let mut params = RunStartParams::new(id, rlxd_proto::RunKind::Task, "hi");
        assert!(!Router::wants_usage(&params));
        params.connectors = names(&[SLACK]);
        assert!(Router::wants_usage(&params));
        params.account = Some(1);
        assert!(!Router::wants_usage(&params));
    }

    // By preference (#62).

    use rlxd_proto::routing::{ConnectorChoice, SpaceChoice};

    const SPACE: &str = "acme";

    /// `routing.connectors`: each `(connector, slot, workspace)`.
    fn by_connector(choices: &[(&str, u32, Option<&str>)]) -> Preferences {
        Preferences {
            connectors: choices
                .iter()
                .map(|(id, slot, workspace)| {
                    (
                        (*id).to_owned(),
                        ConnectorChoice::new(Some(*slot), workspace.map(who)),
                    )
                })
                .collect(),
            spaces: SpaceChoices::new(),
        }
    }

    /// `prefs`, with [`SPACE`]'s `account` and its own connectors' choices.
    fn with_space(
        mut prefs: Preferences,
        account: Option<u32>,
        own: &[(&str, u32, Option<&str>)],
    ) -> Preferences {
        let mut space = SpaceChoice::default();
        space.account = account;
        space.connectors = own
            .iter()
            .map(|(id, slot, workspace)| {
                (
                    (*id).to_owned(),
                    ConnectorChoice::new(Some(*slot), workspace.map(who)),
                )
            })
            .collect();
        prefs.spaces.insert(SPACE.to_owned(), space);
        prefs
    }

    fn preferred_slot(step: Result<Step, Refused>) -> (u32, RoutePreference) {
        match step {
            Ok(Step::Preferred {
                candidates,
                preference,
                ..
            }) if candidates.len() == 1 => (candidates[0], preference),
            other => panic!("not preferred, on one account: {other:?}"),
        }
    }

    fn ambiguous(step: Result<Step, Refused>) -> AmbiguousAccount {
        match step {
            Err(Refused::Ambiguous(detail)) => detail,
            other => panic!("not ambiguous: {other:?}"),
        }
    }

    #[test]
    fn a_pin_reads_no_preference() {
        let accounts = vec![connected(1, SLACK, None), connected(2, SLACK, None)];
        let prefs = with_space(by_connector(&[(SLACK, 1, None)]), Some(1), &[]);
        assert_eq!(
            route(Some(2), SPACE, &names(&[SLACK]), &prefs, &accounts),
            Ok(Step::Pinned(2))
        );
        // Not even a preference that names an account rlx doesn't know.
        let gone = by_connector(&[(SLACK, 9, None)]);
        assert_eq!(
            route(Some(2), SPACE, &names(&[SLACK]), &gone, &accounts),
            Ok(Step::Pinned(2))
        );
    }

    #[test]
    fn a_preference_settles_the_strict_rules_ambiguity_once_and_for_all() {
        // D2: two holders whose identities rlxd hasn't read are ambiguous; the user's
        // answer, saved, settles it.
        let accounts = vec![connected(1, SLACK, None), connected(2, SLACK, None)];
        let none = Preferences::default();
        assert!(matches!(
            route(None, SPACE, &names(&[SLACK]), &none, &accounts),
            Err(Refused::Ambiguous(_))
        ));
        let prefs = by_connector(&[(SLACK, 2, None)]);
        let (slot, preference) =
            preferred_slot(route(None, SPACE, &names(&[SLACK]), &prefs, &accounts));
        assert_eq!(slot, 2);
        assert_eq!(preference, RoutePreference::connector(SLACK));
    }

    #[test]
    fn a_preferred_account_lacking_the_connector_refuses_and_never_falls_to_another() {
        // For Acme's Slack the user chose account 1. Its Slack needs auth now; account 3
        // holds a Slack connected, another company's. Skipping the preference would send
        // Acme's run there, D2 finding a sole holder.
        let accounts = vec![
            account(
                1,
                vec![row(SLACK, ConnectorState::NeedsAuth, Some(who("Acme")))],
            ),
            account(2, Vec::new()),
            connected(3, SLACK, Some("Other")),
        ];
        assert_eq!(
            eligible(None, &names(&[SLACK]), &accounts),
            Ok(Step::Candidates(vec![3])),
            "what skipping would do"
        );
        let prefs = by_connector(&[(SLACK, 1, Some("Acme"))]);
        let refused = route(None, SPACE, &names(&[SLACK]), &prefs, &accounts);
        let (detail, pinned) = unavailable(refused);
        assert_eq!(pinned, Some(1));
        assert_eq!(detail.preference, Some(RoutePreference::connector(SLACK)));
        // Every account's status, as for a pin: the client can offer to connect it on 1,
        // or to choose again.
        assert_eq!(
            detail.accounts,
            vec![
                AccountStatus::new(1, RouteStatus::NeedsAuth),
                AccountStatus::new(2, RouteStatus::Absent),
                AccountStatus::new(3, RouteStatus::Connected),
            ]
        );
        let error = Refused::Unavailable {
            detail,
            pinned: Some(1),
        }
        .error();
        assert_eq!(error.code, codes::CONNECTOR_UNAVAILABLE);
        assert!(
            error.message.contains("account 1")
                && error.message.contains("routing.connectors")
                && !error.message.contains("Acme"),
            "{}",
            error.message
        );
        assert!(
            error
                .hint
                .as_deref()
                .unwrap()
                .contains("settings.set routing.connectors")
        );
        let printed = serde_json::to_value(error.detail.unwrap()).unwrap();
        assert_eq!(
            printed["preference"],
            serde_json::json!({"key": "routing.connectors", "connector": SLACK})
        );
    }

    #[test]
    fn a_preferred_account_rlx_does_not_know_or_whose_homes_it_does_not_is_refused() {
        let mut two = connected(2, SLACK, None);
        two.homes_known = false;
        let accounts = vec![connected(1, SLACK, None), two];
        let gone = by_connector(&[(SLACK, 7, None)]);
        let preference = Some(RoutePreference::connector(SLACK));
        assert_eq!(
            route(None, SPACE, &names(&[SLACK]), &gone, &accounts),
            Err(Refused::NoSuchAccount(7, preference.clone()))
        );
        let error = Refused::NoSuchAccount(7, preference.clone()).error();
        assert_eq!(error.code, codes::NO_SUCH_ACCOUNT);
        assert!(
            error.message.contains("routing.connectors"),
            "{}",
            error.message
        );
        let printed = serde_json::to_value(error.detail.unwrap()).unwrap();
        assert_eq!(
            printed,
            serde_json::json!({"account": 7,
                "preference": {"key": "routing.connectors", "connector": SLACK}})
        );
        let homeless = by_connector(&[(SLACK, 2, None)]);
        assert_eq!(
            route(None, SPACE, &names(&[SLACK]), &homeless, &accounts),
            Err(Refused::AccountUnknown(2, preference.clone()))
        );
        let error = Refused::AccountUnknown(2, preference).error();
        assert_eq!(error.code, codes::ACCOUNT_UNKNOWN);
        assert!(error.detail.is_some());
        // A pin's refusals carry no detail, as before.
        assert!(Refused::NoSuchAccount(7, None).error().detail.is_none());
        assert!(Refused::AccountUnknown(2, None).error().detail.is_none());
    }

    #[test]
    fn a_spaces_own_choice_beats_its_account_which_beats_the_connectors_choice() {
        let accounts = vec![
            account(
                1,
                vec![
                    row(SLACK, ConnectorState::Connected, None),
                    row(GMAIL, ConnectorState::Connected, None),
                ],
            ),
            account(
                2,
                vec![
                    row(SLACK, ConnectorState::Connected, None),
                    row(GMAIL, ConnectorState::Connected, None),
                ],
            ),
            connected(3, SLACK, None),
        ];
        let global = by_connector(&[(SLACK, 1, None)]);
        // Another space: the connector's choice alone.
        let prefs = with_space(global.clone(), Some(2), &[(SLACK, 3, None)]);
        assert_eq!(
            preferred_slot(route(None, "default", &names(&[SLACK]), &prefs, &accounts)),
            (1, RoutePreference::connector(SLACK))
        );
        // In the space, its own choice for Slack.
        assert_eq!(
            preferred_slot(route(None, SPACE, &names(&[SLACK]), &prefs, &accounts)),
            (3, RoutePreference::space(SPACE, Some(SLACK.to_owned())))
        );
        // Its account, for a connector it names no choice for, over the connector's.
        let account_only = with_space(global, Some(2), &[]);
        assert_eq!(
            preferred_slot(route(
                None,
                SPACE,
                &names(&[SLACK]),
                &account_only,
                &accounts
            )),
            (2, RoutePreference::space(SPACE, None))
        );
    }

    #[test]
    fn a_spaces_account_takes_its_runs_that_name_no_connector() {
        let accounts = vec![account(1, Vec::new()), account(2, Vec::new())];
        let prefs = with_space(Preferences::default(), Some(2), &[]);
        assert_eq!(
            preferred_slot(route(None, SPACE, &[], &prefs, &accounts)),
            (2, RoutePreference::space(SPACE, None))
        );
        // Another space's run is the default; so is one where only connectors choose.
        assert_eq!(
            route(None, "default", &[], &prefs, &accounts),
            Ok(Step::Default)
        );
        let only_connectors = with_space(Preferences::default(), None, &[(SLACK, 2, None)]);
        assert_eq!(
            route(None, SPACE, &[], &only_connectors, &accounts),
            Ok(Step::Default)
        );
        // An account rlx doesn't know refuses it, as for a run with connectors.
        let gone = with_space(Preferences::default(), Some(5), &[]);
        assert_eq!(
            route(None, SPACE, &[], &gone, &accounts),
            Err(Refused::NoSuchAccount(
                5,
                Some(RoutePreference::space(SPACE, None))
            ))
        );
    }

    #[test]
    fn choices_that_disagree_are_ambiguous_and_name_the_one_that_disagrees() {
        let both = |slot| {
            account(
                slot,
                vec![
                    row(SLACK, ConnectorState::Connected, None),
                    row(GMAIL, ConnectorState::Connected, Some(who("x"))),
                ],
            )
        };
        let accounts = vec![both(1), both(2), both(3)];
        let prefs = by_connector(&[(SLACK, 1, None), (GMAIL, 3, None)]);
        let detail = ambiguous(route(
            None,
            SPACE,
            &names(&[SLACK, GMAIL]),
            &prefs,
            &accounts,
        ));
        assert_eq!(detail.connector, GMAIL);
        assert_eq!(
            detail.candidates,
            vec![
                Candidate::new(1, Some(who("x"))),
                Candidate::new(3, Some(who("x")))
            ]
        );
        assert_eq!(detail.preference, Some(RoutePreference::connector(GMAIL)));
        let error = Refused::Ambiguous(detail).error();
        assert_eq!(error.code, codes::AMBIGUOUS_ACCOUNT);
        assert!(
            error.message.contains("1, 3") && !error.message.contains('x'),
            "{}",
            error.message
        );
        // Account 2 holds both, but no choice names it: never taken.
        assert!(matches!(
            route(None, SPACE, &names(&[GMAIL, SLACK]), &prefs, &accounts),
            Err(Refused::Ambiguous(_))
        ));
        // A space's account and its own choice for a connector disagree the same way.
        let spaced = with_space(Preferences::default(), Some(2), &[(GMAIL, 1, None)]);
        let detail = ambiguous(route(
            None,
            SPACE,
            &names(&[SLACK, GMAIL]),
            &spaced,
            &accounts,
        ));
        assert_eq!(
            detail.preference,
            Some(RoutePreference::space(SPACE, Some(GMAIL.to_owned())))
        );
    }

    /// `routing.connectors` with Slack's choice `account` (or none), who `workspace` is.
    fn slack_choice(account: Option<u32>, workspace: &str) -> Preferences {
        let mut prefs = Preferences::default();
        prefs.connectors.insert(
            SLACK.to_owned(),
            ConnectorChoice::new(account, Some(who(workspace))),
        );
        prefs
    }

    /// The accounts `prefs` route a Slack run to among `accounts`, and the slot the choice
    /// names by `account`.
    fn by_identity(prefs: &Preferences, accounts: &[Seen]) -> (Vec<u32>, Option<u32>) {
        match route(None, SPACE, &names(&[SLACK]), prefs, accounts) {
            Ok(Step::Preferred {
                candidates, chosen, ..
            }) => (candidates, chosen),
            other => panic!("not preferred: {other:?}"),
        }
    }

    #[test]
    fn a_choices_identity_names_its_account_first_whatever_its_slot_says() {
        // rlx.app's rule (rlxapp PR #18): identity first, then the slot.
        let accounts = vec![
            connected(1, SLACK, Some("Acme")),
            connected(2, SLACK, Some("Other")),
            connected(3, SLACK, None),
        ];
        // Known, and the slot's own.
        assert_eq!(
            by_identity(&slack_choice(Some(1), "Acme"), &accounts),
            (vec![1], Some(1))
        );
        // Known on another slot than the one it names: that one, and the log says so.
        assert_eq!(
            by_identity(&slack_choice(Some(2), "Acme"), &accounts),
            (vec![1], Some(2))
        );
        assert_eq!(
            by_identity(&slack_choice(Some(3), "Acme"), &accounts),
            (vec![1], Some(3))
        );
        // No slot: the identity alone.
        assert_eq!(
            by_identity(&slack_choice(None, "Other"), &accounts),
            (vec![2], None)
        );
    }

    #[test]
    fn accounts_connected_as_the_identity_narrow_to_those_and_the_most_headroom_takes_it() {
        // (a), the manager's decision of 2026-11-30: D2's own exception, each one's
        // identity known and the same. The choice's slot, 1, is one of them, and the room
        // decides; a third account, Other's, is no candidate.
        let accounts = vec![
            connected(1, SLACK, Some("Acme")),
            connected(2, SLACK, Some("Other")),
            connected(3, SLACK, Some("Acme")),
        ];
        let step = route(
            None,
            SPACE,
            &names(&[SLACK]),
            &slack_choice(Some(1), "Acme"),
            &accounts,
        );
        assert_eq!(
            step,
            Ok(Step::Preferred {
                candidates: vec![1, 3],
                preference: RoutePreference::connector(SLACK),
                chosen: Some(1),
            })
        );
        // The Router's pick among them: the least used, never account 2, emptier still.
        let rooms = usage(vec![
            room(1, Some(80.0), false, None),
            room(2, Some(0.0), false, None),
            room(3, Some(10.0), false, None),
        ]);
        assert_eq!(pick(SLACK, &[1, 3], &rooms), Ok(3));
        // One with no reading ranks last, but stays eligible.
        let unread = usage(vec![room(3, Some(10.0), false, None)]);
        assert_eq!(pick(SLACK, &[1, 3], &unread), Ok(3));
        // Both limited: refused as limited, naming the choice, and never moved to 2.
        let limited = usage(vec![
            room(1, Some(100.0), true, Some("2026-11-28T18:00:00Z")),
            room(2, Some(0.0), false, None),
            room(3, Some(100.0), true, Some("2026-11-28T17:00:00Z")),
        ]);
        let refused = pick(SLACK, &[1, 3], &limited)
            .map_err(|r| r.of_preference(RoutePreference::connector(SLACK)));
        let Err(Refused::Limited(detail)) = refused else {
            panic!("not limited: {refused:?}");
        };
        assert_eq!(detail.account, 3, "the soonest reset");
        assert_eq!(detail.preference, Some(RoutePreference::connector(SLACK)));
    }

    #[test]
    fn an_identity_last_read_on_an_account_not_connected_now_is_that_account_to_connect() {
        // Acme's Slack was read on 2, and needs auth there now; 1 is Other's, connected.
        let accounts = vec![
            connected(1, SLACK, Some("Other")),
            account(
                2,
                vec![row(SLACK, ConnectorState::NeedsAuth, Some(who("Acme")))],
            ),
        ];
        for choice in [slack_choice(None, "Acme"), slack_choice(Some(1), "Acme")] {
            let (detail, pinned) =
                unavailable(route(None, SPACE, &names(&[SLACK]), &choice, &accounts));
            assert_eq!(pinned, Some(2), "the account to connect it on");
            assert_eq!(detail.preference, Some(RoutePreference::connector(SLACK)));
            assert_eq!(
                detail.accounts,
                vec![
                    AccountStatus::new(1, RouteStatus::Connected),
                    AccountStatus::new(2, RouteStatus::NeedsAuth),
                ]
            );
        }
    }

    #[test]
    fn an_identity_no_account_is_known_as_falls_back_to_the_slot_its_own_identity_unread() {
        // (d): the chosen slot's own identity on the connector unread, as a release build's
        // always is: the user's word, whoever else rlxd has read.
        let unread = vec![connected(1, SLACK, None), connected(2, SLACK, None)];
        assert_eq!(
            by_identity(&slack_choice(Some(2), "Acme"), &unread),
            (vec![2], Some(2))
        );
        // Slot 1 read as OtherCo does not stop the fall back to slot 2.
        let partly = vec![
            connected(1, SLACK, Some("OtherCo")),
            connected(2, SLACK, None),
        ];
        assert_eq!(
            by_identity(&slack_choice(Some(2), "Acme"), &partly),
            (vec![2], Some(2))
        );
        // The fallen-back slot still has to hold it: rlx.app's bad case.
        let lacking = vec![
            connected(1, SLACK, None),
            account(2, vec![row(SLACK, ConnectorState::NeedsAuth, None)]),
        ];
        let (_, pinned) = unavailable(route(
            None,
            SPACE,
            &names(&[SLACK]),
            &slack_choice(Some(2), "Acme"),
            &lacking,
        ));
        assert_eq!(pinned, Some(2));
    }

    #[test]
    fn an_identity_only_choice_with_no_identity_read_anywhere_waits() {
        // (b): no slot to fall back on, and no account known as anyone: it waits, as
        // connector_unavailable, never ambiguous_account (nothing to choose between yet).
        let unread = vec![connected(1, SLACK, None), connected(2, SLACK, None)];
        let (detail, pinned) = unavailable(route(
            None,
            SPACE,
            &names(&[SLACK]),
            &slack_choice(None, "Acme"),
            &unread,
        ));
        assert_eq!(pinned, None);
        assert_eq!(detail.preference, Some(RoutePreference::connector(SLACK)));
        assert_eq!(
            detail.accounts,
            vec![
                AccountStatus::new(1, RouteStatus::Connected),
                AccountStatus::new(2, RouteStatus::Connected),
            ]
        );
        // Connected nowhere: the same.
        let none = vec![account(
            1,
            vec![row(SLACK, ConnectorState::NeedsAuth, None)],
        )];
        let (detail, pinned) = unavailable(route(
            None,
            SPACE,
            &names(&[SLACK]),
            &slack_choice(None, "Acme"),
            &none,
        ));
        assert_eq!(pinned, None);
        assert_eq!(detail.preference, Some(RoutePreference::connector(SLACK)));
        // Two workspaces connected and read, neither Acme: the person chooses again.
        let read = vec![
            connected(1, SLACK, Some("Other")),
            connected(2, SLACK, Some("Beta")),
        ];
        let detail = ambiguous(route(
            None,
            SPACE,
            &names(&[SLACK]),
            &slack_choice(None, "Acme"),
            &read,
        ));
        assert_eq!(detail.preference, Some(RoutePreference::connector(SLACK)));
    }

    #[test]
    fn a_chosen_slot_known_as_another_workspace_waits_and_never_moves() {
        // (c): the chosen slot, 2, is the only holder connected, and is Other's: it waits,
        // connector_unavailable on slot 2, not an ambiguous_account of one candidate.
        let alone = vec![
            account(1, vec![row(SLACK, ConnectorState::NeedsAuth, None)]),
            connected(2, SLACK, Some("Other")),
        ];
        let (detail, pinned) = unavailable(route(
            None,
            SPACE,
            &names(&[SLACK]),
            &slack_choice(Some(2), "Acme"),
            &alone,
        ));
        assert_eq!(pinned, Some(2));
        assert_eq!(detail.preference, Some(RoutePreference::connector(SLACK)));
        // Another holder connected but unread: still one workspace known, so it waits.
        let partly = vec![
            connected(1, SLACK, None),
            connected(2, SLACK, Some("Other")),
        ];
        let (_, pinned) = unavailable(route(
            None,
            SPACE,
            &names(&[SLACK]),
            &slack_choice(Some(2), "Acme"),
            &partly,
        ));
        assert_eq!(pinned, Some(2));
        // Both connected and read as other workspaces: the person chooses again, with
        // every holder and who each is.
        let both = vec![
            connected(1, SLACK, Some("Beta")),
            connected(2, SLACK, Some("Other")),
        ];
        let detail = ambiguous(route(
            None,
            SPACE,
            &names(&[SLACK]),
            &slack_choice(Some(2), "Acme"),
            &both,
        ));
        assert_eq!(
            detail.candidates,
            vec![
                Candidate::new(1, Some(who("Beta"))),
                Candidate::new(2, Some(who("Other")))
            ]
        );
        assert_eq!(detail.preference, Some(RoutePreference::connector(SLACK)));
    }

    #[test]
    fn e7_the_identity_is_judged_on_its_connector_and_its_account_lacking_another_waits() {
        // (e), rlxapp #41's E7: a Slack and Gmail run. Slot 1 is Acme's Slack, connected,
        // with no Gmail; slot 2, the choice's slot, unread, holds both. Acme is slot 1's,
        // so the run waits on slot 1's Gmail, and never falls back to slot 2, which may be
        // another workspace.
        let accounts = vec![
            connected(1, SLACK, Some("Acme")),
            account(
                2,
                vec![
                    row(SLACK, ConnectorState::Connected, None),
                    row(GMAIL, ConnectorState::Connected, None),
                ],
            ),
        ];
        let (detail, pinned) = unavailable(route(
            None,
            SPACE,
            &names(&[SLACK, GMAIL]),
            &slack_choice(Some(2), "Acme"),
            &accounts,
        ));
        assert_eq!((detail.connector.as_str(), pinned), (GMAIL, Some(1)));
        assert_eq!(detail.preference, Some(RoutePreference::connector(SLACK)));
        let error = Refused::Unavailable {
            detail,
            pinned: Some(1),
        }
        .error();
        assert!(error.message.contains("account 1"), "{}", error.message);
        assert_eq!(
            error.hint.as_deref(),
            Some(
                "Connect claude.ai Gmail on slot 1; or pin the run's account, or settings.set \
                 routing.connectors to change the choice"
            )
        );
        // Of two accounts known as Acme, the one that holds every connector takes it.
        let two = vec![
            connected(1, SLACK, Some("Acme")),
            account(
                3,
                vec![
                    row(SLACK, ConnectorState::Connected, Some(who("Acme"))),
                    row(GMAIL, ConnectorState::Connected, None),
                ],
            ),
        ];
        assert_eq!(
            route(
                None,
                SPACE,
                &names(&[SLACK, GMAIL]),
                &slack_choice(Some(1), "Acme"),
                &two
            ),
            Ok(Step::Preferred {
                candidates: vec![3],
                preference: RoutePreference::connector(SLACK),
                chosen: Some(1),
            })
        );
    }

    #[test]
    fn a_preferences_connector_unavailable_names_the_fix_as_the_handoff_quotes_it() {
        // 7.5 quotes all three: "Connect <connector> on slot N"; connected there as another
        // workspace, that it is; or, with no slot, where the chosen workspace is; then pin or
        // change the choice.
        let detail = ConnectorUnavailable::new(
            SLACK,
            vec![
                AccountStatus::new(1, RouteStatus::Connected),
                AccountStatus::new(2, RouteStatus::NeedsAuth),
            ],
        )
        .of_preference(RoutePreference::connector(SLACK));
        let on_two = Refused::Unavailable {
            detail: detail.clone(),
            pinned: Some(2),
        }
        .error();
        assert_eq!(on_two.code, codes::CONNECTOR_UNAVAILABLE);
        assert_eq!(
            on_two.hint.as_deref(),
            Some(
                "Connect claude.ai Slack on slot 2; or pin the run's account, or settings.set \
                 routing.connectors to change the choice"
            )
        );
        assert!(
            on_two.message.contains("not connected on account 2"),
            "{}",
            on_two.message
        );
        // Connected there, as another workspace: said so, and the same fix.
        let on_one = Refused::Unavailable {
            detail: detail.clone(),
            pinned: Some(1),
        }
        .error();
        assert!(
            on_one.message.contains("another workspace"),
            "{}",
            on_one.message
        );
        assert_eq!(
            on_one.hint.as_deref(),
            Some(
                "claude.ai Slack on slot 1 is another workspace; pin the run's account, or \
                 settings.set routing.connectors to change the choice"
            )
        );
        // No slot: where the chosen workspace is.
        let nowhere = Refused::Unavailable {
            detail,
            pinned: None,
        }
        .error();
        assert_eq!(
            nowhere.hint.as_deref(),
            Some(
                "Connect claude.ai Slack where the chosen workspace is, or connectors.list \
                 {\"refresh\": true} reads who each account is; or pin the run's account, or \
                 settings.set routing.connectors to change the choice"
            )
        );
        // A pin's, or Auto's with no preference, is as it was.
        let pinned = Refused::Unavailable {
            detail: ConnectorUnavailable::new(SLACK, Vec::new()),
            pinned: Some(2),
        }
        .error();
        assert_eq!(
            pinned.hint.as_deref(),
            Some(
                "connectors.login signs a connector in again, and connectors.list \
                 {\"refresh\": true} reads each account's again"
            )
        );
    }

    #[test]
    fn an_identity_matches_on_every_field_it_names_and_only_those() {
        let mut wanted = who("Acme");
        wanted.user = Some("sam".to_owned());
        let mut known = who("Acme");
        known.user = Some("sam".to_owned());
        known.email = Some("sam@example.com".to_owned());
        assert!(is_named(&wanted, &known), "a field it doesn't name is free");
        known.user = None;
        assert!(!is_named(&wanted, &known), "a field it names must be known");
        known.user = Some("kim".to_owned());
        assert!(!is_named(&wanted, &known));
        assert!(names_any(&who("x")));
        assert!(!names_any(&ConnectorIdentity::default()));
        // A choice whose identity names no field this rlxd knows is its slot alone.
        let mut prefs = Preferences::default();
        prefs.connectors.insert(
            SLACK.to_owned(),
            ConnectorChoice::new(Some(2), Some(ConnectorIdentity::default())),
        );
        let accounts = vec![connected(1, SLACK, Some("Acme")), connected(2, SLACK, None)];
        assert_eq!(by_identity(&prefs, &accounts), (vec![2], Some(2)));
    }

    #[test]
    fn a_choices_identity_that_names_another_account_than_another_choice_is_ambiguous() {
        let both = |slot, workspace| {
            account(
                slot,
                vec![
                    row(SLACK, ConnectorState::Connected, Some(who(workspace))),
                    row(GMAIL, ConnectorState::Connected, None),
                ],
            )
        };
        let accounts = vec![both(1, "Acme"), both(2, "Other")];
        let mut prefs = slack_choice(Some(2), "Acme");
        prefs
            .connectors
            .insert(GMAIL.to_owned(), ConnectorChoice::new(Some(2), None));
        let detail = ambiguous(route(
            None,
            SPACE,
            &names(&[SLACK, GMAIL]),
            &prefs,
            &accounts,
        ));
        assert_eq!(detail.connector, GMAIL);
        assert_eq!(
            detail.candidates,
            vec![Candidate::new(1, None), Candidate::new(2, None)]
        );
    }

    #[test]
    fn a_chosen_account_takes_the_runs_other_connectors_as_a_pin_does() {
        // Gmail on 1 and 2, identities unread: ambiguous alone. With Slack's choice, the
        // run's account is decided by the user, never by headroom, so Gmail is account
        // 2's.
        let both = |slot| {
            account(
                slot,
                vec![
                    row(SLACK, ConnectorState::Connected, None),
                    row(GMAIL, ConnectorState::Connected, None),
                ],
            )
        };
        let accounts = vec![both(1), both(2)];
        let prefs = by_connector(&[(SLACK, 2, None)]);
        assert_eq!(
            preferred_slot(route(
                None,
                SPACE,
                &names(&[GMAIL, SLACK]),
                &prefs,
                &accounts
            )),
            (2, RoutePreference::connector(SLACK))
        );
        // The chosen account lacking another connector names the choice that chose it.
        let lacking = vec![both(1), connected(2, SLACK, None)];
        let (detail, pinned) = unavailable(route(
            None,
            SPACE,
            &names(&[SLACK, GMAIL]),
            &prefs,
            &lacking,
        ));
        assert_eq!((detail.connector.as_str(), pinned), (GMAIL, Some(2)));
        assert_eq!(detail.preference, Some(RoutePreference::connector(SLACK)));
    }

    #[test]
    fn a_choice_for_a_connector_the_run_does_not_name_does_not_apply() {
        let accounts = vec![connected(1, GMAIL, None), connected(2, SLACK, None)];
        let prefs = with_space(by_connector(&[(GMAIL, 1, None)]), None, &[(GMAIL, 1, None)]);
        assert_eq!(
            route(None, SPACE, &names(&[SLACK]), &prefs, &accounts),
            Ok(Step::Candidates(vec![2]))
        );
    }

    #[test]
    fn with_no_preference_the_route_is_the_strict_rules() {
        let none = Preferences::default();
        let cases: Vec<(Option<u32>, Vec<String>, Vec<Seen>)> = vec![
            (None, Vec::new(), vec![connected(1, SLACK, None)]),
            (Some(2), names(&[SLACK]), vec![connected(2, SLACK, None)]),
            (None, names(&[SLACK]), vec![connected(1, SLACK, None)]),
            (
                None,
                names(&[SLACK]),
                vec![connected(1, SLACK, None), connected(2, SLACK, None)],
            ),
            (None, names(&[GMAIL]), vec![connected(1, SLACK, None)]),
            (Some(4), names(&[SLACK]), vec![connected(1, SLACK, None)]),
        ];
        for (pinned, connectors, accounts) in cases {
            assert_eq!(
                route(pinned, SPACE, &connectors, &none, &accounts),
                eligible(pinned, &connectors, &accounts)
            );
        }
    }

    #[test]
    fn a_limited_chosen_account_is_refused_naming_its_choice_and_never_moved() {
        let usage = usage(vec![
            room(1, Some(100.0), true, Some("2026-11-28T17:00:00Z")),
            room(2, Some(0.0), false, None),
        ]);
        // The run's account is the choice alone: account 2's room is no way out.
        let refused = pick(SLACK, &[1], &usage)
            .map_err(|r| r.of_preference(RoutePreference::space(SPACE, None)));
        let Err(Refused::Limited(detail)) = refused else {
            panic!("not limited: {refused:?}");
        };
        assert_eq!(detail.account, 1);
        assert_eq!(detail.preference, Some(RoutePreference::space(SPACE, None)));
        let error = Refused::Limited(detail).error();
        assert_eq!(error.code, codes::CONNECTOR_ACCOUNT_LIMITED);
        assert!(
            error.message.contains("routing.spaces") && error.message.contains("no other"),
            "{}",
            error.message
        );
        let printed = serde_json::to_value(error.detail.unwrap()).unwrap();
        assert_eq!(
            printed["preference"],
            serde_json::json!({"key": "routing.spaces", "space": SPACE})
        );
        // Of any other refusal, of_preference changes nothing.
        let other = Refused::NoSuchAccount(3, None);
        assert_eq!(
            other
                .clone()
                .of_preference(RoutePreference::connector(SLACK)),
            other
        );
    }
}
