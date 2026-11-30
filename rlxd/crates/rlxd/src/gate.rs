//! The app gate: which devices are paired as the gate, and which connections hold it now
//! (handoff 0.10.3 rev 6, 5.1 and 7.2, with the hub's per-device gate of 2026-11-25).
//!
//! - **A credential per device.** `gate.pair` mints a named device's `gate_credential`
//!   and returns it once. rlxd keeps only its SHA-256, in `<home>/rlxd/gate.json`
//!   (0600), with the device's name, its pairing route (`local`, or `ssh` once SSH
//!   pairing lands), when the credential was made and when the device last said hello.
//!   That last time is kept in memory while rlxd runs, and written with the next change
//!   to the devices or when rlxd stops, so a hello never rewrites the file.
//! - **Trust on first use.** While no device is paired, the first `gate.pair` from a peer
//!   that passes the identity check pairs. Re-pairing a device needs that device's
//!   current credential, and replaces it: every connection that used the old one is
//!   dropped. Anything else gets `not_gate` and changes nothing.
//! - **A new device, once one is paired,** needs an approval: its `gate.pair` waits up to
//!   [`PAIR_WAIT`] for a paired device's app to approve it (`gate.pair_answer`). A denial
//!   or no answer gets `not_gate`. A request whose client leaves is withdrawn, and a new
//!   device may take the name of one the user unpaired only when its approver says
//!   `force`.
//! - **Unpairing** is the user's, in a terminal (`rlxd gate unpair [<device> | --all]`).
//!   It removes one device, or every device, and drops their connections. Unpairing one
//!   never touches another. With none left, `gate.json` is gone and the next `gate.pair`
//!   is a first pairing again.
//! - **Dev mode** relaxes only the peer identity check; every rule here still holds.
//!
//! **Who approves a new device** (the hub's ruling of 2026-11-29, on review #1991). Only a
//! paired device's app, once any device is paired. The user on the host (a command-line
//! or TUI client: `rlxd gate pair --request-id`) approves only while no device is paired:
//! the first device, and the first after `rlxd gate unpair --all`. Any other time, its
//! answer, and its listing of the requests, get `not_gate`. Dev mode changes none of
//! this. Any process of the user's can do what the user's terminal does, so a host
//! approval, while it was allowed at any time, let same-user code ask on one connection
//! and approve on another, minting itself a credential wherever the peer check is
//! best-effort or relaxed. Now that takes a paired app, or an empty gate, which the
//! paired apps are told of ([`approvers::CLI_RESET`]). The host's approval counts once:
//! it is checked again when the credential is minted, so two approvals after a reset
//! can't both mint, and a device's approval is void once that device is unpaired or
//! re-paired.
//!
//! **What the paired apps are told, and what is kept.** Every pairing, answer and
//! unpairing is appended to the gate's audit ([`crate::gate_audit`]) before its reply,
//! with who approved it, and published on the `gate` topic, which only app connections
//! read: so every paired app sees it, the ones an unpairing drops included (each gets the
//! event before it is dropped). The requests come and go on that topic too. When the
//! audit can't be written, a pairing or an answer fails and changes nothing; an
//! unpairing goes on, logged loudly, since the user's reset must never be blocked.

use std::collections::HashMap;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};
use std::time::{Duration, SystemTime};

use rlxd_proto::{
    Data, GateConfirmBy, GatePairAnswered, GatePairEnded, GatePairRequested, GatePairUndone,
    GatePaired, GatePeer, GatePin, GatePinKind, GateTrust as Trust, GateUnpaired,
    gate_approvers as approvers, gate_types, topics,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tokio::sync::{oneshot, watch};

use crate::bus::{Audience, Bus};
use crate::gate_audit::Audit;
use crate::log::warning;
use crate::peer::CodeHash;
use crate::{clock, files, token};

/// The device name a `gate.pair` without one pairs as.
pub const DEFAULT_DEVICE: &str = "default";

/// How long a new device's `gate.pair` waits for an approval.
pub const PAIR_WAIT: Duration = Duration::from_secs(120);

/// How many wrong codes the user on the host may type for one request before it ends
/// (#57 part 3, the hub's #5572).
pub const CODE_TRIES: u8 = 3;

/// How long a new device's `gate.pair` waits for an approval: [`PAIR_WAIT`], or in a test
/// build (the `debug-methods` feature) `RLXD_TEST_PAIR_WAIT_MS`, so a test sees a request
/// expire. A release build holds no such name (`tests/release_build.rs`).
pub fn pair_wait() -> Duration {
    #[cfg(feature = "debug-methods")]
    if let Some(ms) = std::env::var("RLXD_TEST_PAIR_WAIT_MS")
        .ok()
        .and_then(|ms| ms.trim().parse::<u64>().ok())
    {
        return Duration::from_millis(ms);
    }
    PAIR_WAIT
}

/// The longest device name, in characters.
const DEVICE_MAX: usize = 64;

/// The most pairing requests that wait at once, so no client floods the paired apps.
const PENDING_MAX: usize = 4;

/// `gate.json`'s format version.
const FILE_VERSION: u32 = 1;

/// How a device was paired: `gate.pair`'s reply carries it, so it is a wire type,
/// `rlxd_proto::GateRoute`. An SSH device is refused until SSH pairing is built (see
/// [`ssh_refused`]).
pub use rlxd_proto::GateRoute as Route;

/// One paired device, as `gate.json` holds it.
#[derive(Clone, Debug, Serialize, Deserialize)]
struct Device {
    device: String,
    route: Route,
    /// The SHA-256 of its credential, in hex.
    sha256: String,
    /// When its current credential was minted.
    created: String,
    /// When it last said `hello {role: "app"}`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    last_seen: Option<String>,
    /// What the peer check that let it pair rested on (#57); absent for a pairing made
    /// before rlxd kept it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    trust: Option<Trust>,
    /// For a device paired as `unsigned_user`: the hash of the code its app ran when its
    /// pairing was confirmed, which every later hello must match (#57 part 3).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pin: Option<StoredPin>,
}

/// A device's pin as gate.json keeps it: the whole hash, which nothing else holds.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct StoredPin {
    kind: GatePinKind,
    hash: String,
}

impl StoredPin {
    /// The pin of the code `code`.
    pub fn of(code: &CodeHash) -> Self {
        Self {
            kind: code.kind(),
            hash: code.hex(),
        }
    }

    /// Whether the peer runs this code: its hash is this pin's, compared in constant time.
    pub fn matches(&self, code: &CodeHash) -> bool {
        self.kind == code.kind() && token::matches(&self.hash, &code.hex())
    }

    /// This pin as the wire shows it: its kind and short form.
    pub fn pin(&self) -> GatePin {
        let short: String = self.hash.chars().take(GatePin::SHORT).collect();
        GatePin::new(self.kind, short).expect("a stored pin's hash is lowercase hex")
    }
}

#[derive(Serialize, Deserialize)]
struct Stored {
    version: u32,
    devices: Vec<Device>,
    /// Names of devices the user unpaired while others stayed paired. A new device may
    /// take one only when its approver says `force`, so no request can pass itself off
    /// as a device the user revoked. Forgotten with the file, when the last device goes.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    revoked: Vec<String>,
}

/// The gate's state: the paired devices, and the app connections holding the gate now.
pub struct Gate {
    path: PathBuf,
    dev_mode: bool,
    /// Every pairing, answer and unpairing, kept on disk.
    audit: Audit,
    /// Where the `gate` topic's events go, once rlxd serves: none with rlxd stopped.
    bus: OnceLock<Arc<Bus>>,
    state: Mutex<State>,
}

#[derive(Default)]
struct State {
    devices: Vec<Device>,
    revoked: Vec<String>,
    holders: HashMap<u64, Holder>,
    /// How many app connections hold the gate, as it changes: what the scheduler follows
    /// for "an app gate client is connected" (2.3).
    apps: watch::Sender<u32>,
    pending: Vec<Pending>,
    next: u64,
    /// A `last_seen` changed since gate.json was written.
    unsaved: bool,
    /// The audit holds a record: this home has paired a device before, so a pairing
    /// while none is paired is after a reset.
    audited: bool,
}

/// An app connection holding the gate.
struct Holder {
    device: String,
    sha256: String,
    /// What its `hello`'s peer check rested on.
    trust: Trust,
    kick: watch::Sender<bool>,
}

/// A new device's pairing, waiting for an approval.
struct Pending {
    request_id: String,
    device: String,
    peer_pid: Option<u32>,
    peer_image: Option<String>,
    requested_at: String,
    expires_at: String,
    answer: oneshot::Sender<Answer>,
    /// The code the user on the host types to confirm it (#57 part 3).
    code: String,
    /// The wrong codes left before the request ends.
    tries_left: u8,
    /// What the asking app's peer check rested on: `unsigned_user` makes it a pin request.
    trust: Trust,
    /// For a pin request, the hash a confirm pins.
    pin: Option<CodeHash>,
    /// A paired device pairing again.
    re_pair: bool,
    /// The connection that asked, which may never confirm it.
    requester: u64,
}

impl Pending {
    /// Whether a confirm pins the asking app's hash: its peer check rests on
    /// `unsigned_user`, so the user on the host may confirm it, with its code, at any time.
    fn pins(&self) -> bool {
        self.trust == Trust::UnsignedUser
    }
}

/// Who answers a pairing request.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Approver {
    /// A paired device's app: the device, and the SHA-256 of the credential its
    /// connection presented, so its approval is void once that credential is gone.
    Device {
        /// The device's name.
        device: String,
        /// Its credential's SHA-256, then.
        sha256: String,
    },
    /// The user on the host, a command-line or TUI client: only while no device is
    /// paired.
    Host,
    /// The user on the host who typed a pin request's code (#57 part 3): at any time, for
    /// that request alone.
    HostCode,
}

/// How a pairing request was answered, and by whom.
#[derive(Debug)]
pub enum Answer {
    /// Approved by this approver, whose approval is checked again at the mint.
    Approved(Approver),
    /// Denied, by the `approved_by` named.
    Denied(String),
    /// Ended by too many wrong codes.
    Cancelled,
}

/// One app connection's hold on the gate. Dropping it lets go.
pub struct Hold {
    gate: Arc<Gate>,
    id: u64,
    device: String,
    kicked: watch::Receiver<bool>,
}

/// A credential just minted.
#[derive(Debug)]
pub struct Paired {
    /// The new credential, shown this once.
    pub credential: String,
    /// The device it is for.
    pub device: String,
    /// How the device paired.
    pub route: Route,
    /// What the peer check that let it pair rested on.
    pub trust: Trust,
    /// The app connections dropped because they used the credential it replaced.
    pub dropped: usize,
    /// Whether the caller's own app connection used it, and so is dropped after the
    /// reply.
    pub drop_caller: bool,
    /// The new credential's SHA-256, to undo it if the reply can't be delivered.
    pub sha256: String,
    /// For a re-pairing, what it replaced, which an undelivered reply puts back.
    pub replaced: Option<Replaced>,
    /// For `unsigned_user`, the pin now.
    pub pin: Option<GatePin>,
}

/// What a re-pairing replaced: the credential's SHA-256, when it was made, and the pin
/// and level it had.
#[derive(Clone, Debug)]
pub struct Replaced {
    sha256: String,
    created: String,
    pin: Option<StoredPin>,
    trust: Option<Trust>,
}

/// Why `gate.pair` did not pair.
#[derive(Debug)]
pub enum Refused {
    /// The caller may not pair this device: `not_gate`.
    NotGate(String),
    /// It needs a confirm: a new device while another is paired, or (#57 part 3) an
    /// `unsigned_user` app's first pairing, or a paired device's re-pairing whose
    /// executable isn't its pin.
    NeedsApproval {
        /// The device.
        device: String,
        /// Whether it is a paired device pairing again.
        re_pair: bool,
    },
    /// gate.json could not be written.
    Failed(String),
}

/// Why `gate.pair_answer` answered nothing.
#[derive(Debug)]
pub enum AnswerError {
    /// The approver may not answer: the user on the host while a device is paired, or a
    /// device no longer paired.
    NotGate(String),
    /// No request of that id waits.
    NoRequest,
    /// Approving it would give a revoked device's name to a new device, and the
    /// approver did not say `force`.
    Revoked(String),
    /// The audit could not record the answer, so it was not given.
    Failed(String),
    /// The request's own device, or its own connection, answered it (#57 part 3).
    SelfConfirm,
    /// The user on the host answered a pin request without its code.
    CodeRequired,
    /// The code was wrong: the tries left.
    WrongCode(u8),
    /// The last wrong code: the request ended.
    TooManyTries,
}

/// What `gate.unpair` could not do.
#[derive(Debug)]
pub enum UnpairError {
    /// No device of that name is paired.
    Unknown(String),
    /// gate.json could not be written or removed.
    Failed(String),
}

/// A waiting pairing request, and where its answer comes.
pub struct Request {
    /// Its id, for `gate.pair_answer`.
    pub request_id: String,
    /// The answer, when one comes.
    pub answer: oneshot::Receiver<Answer>,
    /// Its code, for the asking app alone to show (#57 part 3).
    pub code: String,
    /// When it ends unconfirmed.
    pub expires_at: String,
    /// Who may confirm it.
    pub confirm: Vec<GateConfirmBy>,
}

impl Gate {
    /// The gate as `path` (gate.json) says, in dev mode or not. A missing file is no
    /// device paired. A file that is there but not valid fails the start: rlxd never
    /// reads a broken file as "nothing paired", which would let anyone pair first. A
    /// device with route `ssh` is kept, so the user sees and unpairs it, but refused
    /// (see [`ssh_refused`]), and logged.
    pub fn load(path: &Path, dev_mode: bool) -> Result<Self, String> {
        let (devices, revoked) = read(path)?;
        for device in devices.iter().filter(|d| d.route == Route::Ssh) {
            warning!("gate: {}", ssh_refused(&device.device));
        }
        Ok(Self::with(path, dev_mode, devices, revoked))
    }

    fn with(path: &Path, dev_mode: bool, devices: Vec<Device>, revoked: Vec<String>) -> Self {
        let audit = Audit::beside(path);
        let audited = audit.has_records();
        Self {
            path: path.to_path_buf(),
            dev_mode,
            audit,
            bus: OnceLock::new(),
            state: Mutex::new(State {
                devices,
                revoked,
                audited,
                ..State::default()
            }),
        }
    }

    /// Publishes the `gate` topic's events on `bus` from now on.
    pub fn publish_on(&self, bus: Arc<Bus>) {
        let _ = self.bus.set(bus);
    }

    /// Whether rlxd runs in gate dev mode: never in a build without the `gate-dev-mode`
    /// feature, whatever it was loaded with.
    pub fn dev_mode(&self) -> bool {
        cfg!(feature = "gate-dev-mode") && self.dev_mode
    }

    fn state(&self) -> MutexGuard<'_, State> {
        self.state
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    /// The device `credential` belongs to, and its route.
    pub fn device_of(&self, credential: &str) -> Option<(String, Route)> {
        let state = self.state();
        let index = find(&state.devices, credential)?;
        let device = &state.devices[index];
        Some((device.device.clone(), device.route))
    }

    /// What the peer check that let `credential`'s device pair rested on, when rlxd kept
    /// it.
    pub fn trust_of(&self, credential: &str) -> Option<Trust> {
        let state = self.state();
        let index = find(&state.devices, credential)?;
        state.devices[index].trust
    }

    /// [`Gate::attach_as`], for a connection whose peer passed as an unsigned user install.
    #[cfg(test)]
    pub fn attach(self: &Arc<Self>, credential: &str) -> Option<Hold> {
        self.attach_as(credential, Trust::UnsignedUser)
    }

    /// Makes a connection presenting `credential`, whose `hello` passed the peer check as
    /// `trust`, a holder of the gate, and notes when its device was last seen. `None` when
    /// the credential is no longer valid, as when it was replaced or unpaired while the
    /// connection said hello.
    pub fn attach_as(self: &Arc<Self>, credential: &str, trust: Trust) -> Option<Hold> {
        let mut state = self.state();
        let index = find(&state.devices, credential)?;
        state.devices[index].last_seen = Some(clock::now());
        state.unsaved = true;
        let device = state.devices[index].device.clone();
        let sha256 = state.devices[index].sha256.clone();
        state.next += 1;
        let id = state.next;
        let (kick, kicked) = watch::channel(false);
        state.holders.insert(
            id,
            Holder {
                device: device.clone(),
                sha256,
                trust,
                kick,
            },
        );
        state.recount();
        Some(Hold {
            gate: Arc::clone(self),
            id,
            device,
            kicked,
        })
    }

    /// The app connections holding the gate now: `status`'s `clients.app`.
    pub fn app_connections(&self) -> u32 {
        u32::try_from(self.state().holders.len()).unwrap_or(u32::MAX)
    }

    /// What the app connections holding the gate now rest on, the weakest of them, as
    /// each one's `hello` was checked: `status`'s `gate_holder_trust`. `None` while none
    /// holds it.
    pub fn holder_trust(&self) -> Option<Trust> {
        self.state().holders.values().map(|h| h.trust).min()
    }

    /// [`Gate::app_connections`], as it changes.
    pub fn apps(&self) -> watch::Receiver<u32> {
        self.state().apps.subscribe()
    }

    /// `gate.pair`, for a caller whose peer already passed the identity check (or in dev
    /// mode). `caller` is the caller's own hold, if its connection holds the gate.
    #[cfg(test)]
    pub fn pair(
        &self,
        device: Option<&str>,
        credential: Option<&str>,
        caller: Option<u64>,
    ) -> Result<Paired, Refused> {
        self.pair_as(
            device,
            credential,
            caller,
            GatePeer::default(),
            Trust::UnsignedProtected,
            None,
        )
    }

    /// [`Gate::pair`], from the process `peer`, which passed the peer check as `trust`,
    /// running `code`: the audit keeps both with the pairing. An `unsigned_user` app pairs
    /// only by a confirm from outside it (#57 part 3): its first pairing, and a re-pairing
    /// whose code isn't the device's pin, need one ([`Refused::NeedsApproval`]).
    pub fn pair_as(
        &self,
        device: Option<&str>,
        credential: Option<&str>,
        caller: Option<u64>,
        peer: GatePeer,
        trust: Trust,
        code: Option<&CodeHash>,
    ) -> Result<Paired, Refused> {
        let mut state = self.state();
        if let Some(credential) = credential {
            let Some(index) = find(&state.devices, credential) else {
                return Err(Refused::NotGate(
                    "that gate_credential is not one this rlxd paired: it is wrong, was \
                     replaced, or its device was unpaired"
                        .to_owned(),
                ));
            };
            let paired = state.devices[index].device.clone();
            if state.devices[index].route == Route::Ssh {
                return Err(Refused::NotGate(ssh_refused(&paired)));
            }
            if let Some(device) = device
                && device != paired
            {
                return Err(Refused::NotGate(format!(
                    "that gate_credential is device {paired:?}'s, not {device:?}'s"
                )));
            }
            // Its own credential approves an unsigned_user app's re-pairing only while it
            // runs the pinned code: a changed app, or a device with no pin, needs a confirm
            // from outside it, and the old credential never moves the pin.
            let pinned = state.devices[index].pin.clone();
            if trust == Trust::UnsignedUser
                && !pinned
                    .as_ref()
                    .is_some_and(|pin| code.is_some_and(|code| pin.matches(code)))
            {
                return Err(Refused::NeedsApproval {
                    device: paired,
                    re_pair: true,
                });
            }
            let pin = if trust == Trust::UnsignedUser {
                pinned
            } else {
                None
            };
            let (new, sha256) = mint().map_err(Refused::Failed)?;
            let mut devices = state.devices.clone();
            let replaced = Replaced {
                sha256: devices[index].sha256.clone(),
                created: devices[index].created.clone(),
                pin: devices[index].pin.clone(),
                trust: devices[index].trust,
            };
            let old = std::mem::replace(&mut devices[index].sha256, sha256);
            devices[index].created = clock::now();
            devices[index].trust = Some(trust);
            devices[index].pin.clone_from(&pin);
            let sha256 = devices[index].sha256.clone();
            let route = devices[index].route;
            let shown = pin.as_ref().map(StoredPin::pin);
            // A device that presents its current credential approves its own re-pairing.
            let event = GatePaired::new(&paired, route.name(), &paired, true, trust)
                .map_err(|e| Refused::Failed(e.to_string()))?
                .with_peer(peer)
                .with_pin(shown.clone());
            self.record(&mut state, gate_types::PAIRED, &event)
                .map_err(Refused::Failed)?;
            if let Err(e) = self.save(&devices, &state.revoked) {
                self.record_undone(&mut state, &paired, true);
                return Err(Refused::Failed(format!("cannot write gate.json: {e}")));
            }
            state.devices = devices;
            let drop_caller = caller.is_some_and(|id| {
                state
                    .holders
                    .get(&id)
                    .is_some_and(|holder| holder.sha256 == old)
            });
            // Told before they are dropped, so the old credential's connections see it too.
            self.publish(gate_types::PAIRED, &event);
            let dropped = kick(&mut state, |holder| holder.sha256 == old, caller);
            if drop_caller {
                state.holders.remove(&caller.unwrap_or_default());
                state.recount();
            }
            return Ok(Paired {
                credential: new,
                device: paired,
                route,
                trust,
                dropped: dropped + usize::from(drop_caller),
                drop_caller,
                sha256,
                replaced: Some(replaced),
                pin: shown,
            });
        }
        let device = device.unwrap_or(DEFAULT_DEVICE);
        if let Some(paired) = state.devices.iter().find(|d| same_name(&d.device, device)) {
            return Err(Refused::NotGate(format!(
                "device {:?} is paired already{}: re-pairing it needs its current \
                 gate_credential",
                paired.device,
                look_alike(&paired.device, device)
            )));
        }
        // A new device once one is paired, and an unsigned_user app's first pairing, wait
        // for a confirm.
        if !state.devices.is_empty() || trust == Trust::UnsignedUser {
            return Err(Refused::NeedsApproval {
                device: device.to_owned(),
                re_pair: false,
            });
        }
        // Trust on first use: the user on the host's, as the audit names it.
        let approved_by = state.host().to_owned();
        self.add(
            &mut state,
            device,
            Route::Local,
            approved_by,
            None,
            peer,
            trust,
            None,
        )
    }

    /// Pairs `device`, a new device whose request `request_id` `approver` just approved,
    /// unless that approval no longer holds: a device of that name was paired meanwhile,
    /// the user on the host approved but a device has paired since (the host's approval
    /// counts once, while none is paired), or the approving device was unpaired or
    /// re-paired since.
    #[cfg(test)]
    pub fn pair_approved(
        &self,
        device: &str,
        approver: &Approver,
        request_id: &str,
    ) -> Result<Paired, Refused> {
        self.pair_approved_as(
            device,
            approver,
            request_id,
            GatePeer::default(),
            Trust::UnsignedProtected,
            None,
            false,
        )
    }

    /// [`Gate::pair_approved`], for the process `peer` that asked, which passed the peer
    /// check as `trust` running `code`: the audit keeps both. For `unsigned_user`, `code`
    /// is pinned. `re_pair`: the paired `device` pairs again, its connections dropped.
    #[allow(clippy::too_many_arguments)]
    pub fn pair_approved_as(
        &self,
        device: &str,
        approver: &Approver,
        request_id: &str,
        peer: GatePeer,
        trust: Trust,
        code: Option<&CodeHash>,
        re_pair: bool,
    ) -> Result<Paired, Refused> {
        let mut state = self.state();
        let pin = match (trust, code) {
            (Trust::UnsignedUser, Some(code)) => Some(StoredPin::of(code)),
            (Trust::UnsignedUser, None) => {
                return Err(Refused::NotGate(
                    "rlxd read no hash of the app's code to pin".to_owned(),
                ));
            }
            _ => None,
        };
        let approved_by = state
            .approved_by(approver)
            .map_err(|why| Refused::NotGate(format!("its approval no longer holds: {why}")))?;
        if re_pair {
            return self.re_pair(
                &mut state,
                device,
                approved_by,
                request_id,
                peer,
                trust,
                pin,
            );
        }
        if state.devices.iter().any(|d| same_name(&d.device, device)) {
            return Err(Refused::NotGate(format!(
                "a device named like {device:?} was paired by another request meanwhile"
            )));
        }
        self.add(
            &mut state,
            device,
            Route::Local,
            approved_by,
            Some(request_id.to_owned()),
            peer,
            trust,
            pin,
        )
    }

    /// Pairs the paired `device` again, confirmed by `approved_by` (request
    /// `request_id`): a new credential, at `trust`, pinned at `pin`. Its app connections,
    /// which used the old one, are dropped.
    #[allow(clippy::too_many_arguments)]
    fn re_pair(
        &self,
        state: &mut State,
        device: &str,
        approved_by: String,
        request_id: &str,
        peer: GatePeer,
        trust: Trust,
        pin: Option<StoredPin>,
    ) -> Result<Paired, Refused> {
        let Some(index) = state.devices.iter().position(|d| d.device == device) else {
            return Err(Refused::NotGate(format!(
                "device {device:?} was unpaired meanwhile"
            )));
        };
        let shown = pin.as_ref().map(StoredPin::pin);
        let event = GatePaired::new(device, Route::Local.name(), approved_by, true, trust)
            .and_then(|event| event.with_request(Some(request_id.to_owned())))
            .map_err(|e| Refused::Failed(e.to_string()))?
            .with_peer(peer)
            .with_pin(shown.clone());
        let (credential, sha256) = mint().map_err(Refused::Failed)?;
        let mut devices = state.devices.clone();
        let replaced = Replaced {
            sha256: devices[index].sha256.clone(),
            created: devices[index].created.clone(),
            pin: devices[index].pin.clone(),
            trust: devices[index].trust,
        };
        devices[index].sha256.clone_from(&sha256);
        devices[index].created = clock::now();
        devices[index].trust = Some(trust);
        devices[index].pin = pin;
        let route = devices[index].route;
        self.record(state, gate_types::PAIRED, &event)
            .map_err(Refused::Failed)?;
        if let Err(e) = self.save(&devices, &state.revoked) {
            self.record_undone(state, device, true);
            return Err(Refused::Failed(format!("cannot write gate.json: {e}")));
        }
        state.devices = devices;
        self.publish(gate_types::PAIRED, &event);
        let old = replaced.sha256.clone();
        let dropped = kick(state, |holder| holder.sha256 == old, None);
        Ok(Paired {
            credential,
            device: device.to_owned(),
            route,
            trust,
            dropped,
            drop_caller: false,
            sha256,
            replaced: Some(replaced),
            pin: shown,
        })
    }

    /// Pairs the new `device`, approved by `approved_by` (for request `request_id`), from
    /// the process `peer`, which passed the peer check as `trust`. The audit records it
    /// first: if it can't, nothing is paired.
    #[allow(clippy::too_many_arguments)]
    fn add(
        &self,
        state: &mut State,
        device: &str,
        route: Route,
        approved_by: String,
        request_id: Option<String>,
        peer: GatePeer,
        trust: Trust,
        pin: Option<StoredPin>,
    ) -> Result<Paired, Refused> {
        let shown = pin.as_ref().map(StoredPin::pin);
        let event = GatePaired::new(device, route.name(), approved_by, false, trust)
            .and_then(|event| event.with_request(request_id))
            .map_err(|e| Refused::Failed(e.to_string()))?
            .with_peer(peer)
            .with_pin(shown.clone());
        let (credential, sha256) = mint().map_err(Refused::Failed)?;
        let mut devices = state.devices.clone();
        devices.push(Device {
            device: device.to_owned(),
            route,
            sha256: sha256.clone(),
            created: clock::now(),
            last_seen: None,
            trust: Some(trust),
            pin,
        });
        // An approver who said `force` let the new device take a revoked name.
        let revoked: Vec<String> = state
            .revoked
            .iter()
            .filter(|name| !same_name(name, device))
            .cloned()
            .collect();
        self.record(state, gate_types::PAIRED, &event)
            .map_err(Refused::Failed)?;
        if let Err(e) = self.save(&devices, &revoked) {
            self.record_undone(state, device, false);
            return Err(Refused::Failed(format!("cannot write gate.json: {e}")));
        }
        state.devices = devices;
        state.revoked = revoked;
        self.publish(gate_types::PAIRED, &event);
        Ok(Paired {
            credential,
            device: device.to_owned(),
            route,
            trust,
            dropped: 0,
            drop_caller: false,
            sha256,
            replaced: None,
            pin: shown,
        })
    }

    /// Undoes a pairing whose reply never reached its client, if `device`'s credential
    /// is still the one minted for it (SHA-256 `sha256`), which nobody holds:
    ///
    /// - a re-pairing puts back the credential it `replaced`, so the device keeps the
    ///   credential its app still holds, gate.json stays, and nothing is opened to a
    ///   first pairing;
    /// - a new device is unpaired, so none is left paired with a credential nobody
    ///   received.
    pub fn undo_undelivered(&self, device: &str, sha256: &str, replaced: Option<&Replaced>) {
        let mut state = self.state();
        let Some(index) = state
            .devices
            .iter()
            .position(|d| d.device == device && d.sha256 == sha256)
        else {
            return;
        };
        let mut devices = state.devices.clone();
        let undo = match replaced {
            Some(old) => {
                devices[index].sha256.clone_from(&old.sha256);
                devices[index].created.clone_from(&old.created);
                devices[index].pin.clone_from(&old.pin);
                devices[index].trust = old.trust;
                "its previous credential is back"
            }
            None => {
                devices.remove(index);
                "the device is unpaired"
            }
        };
        match self.save(&devices, &state.revoked) {
            Ok(()) => {
                state.devices = devices;
                warning!(
                    "gate: device {device:?}'s new credential never reached its client, so {undo}"
                );
                if let Some(event) = self.record_undone(&mut state, device, replaced.is_some()) {
                    self.publish(gate_types::PAIR_UNDONE, &event);
                }
                kick(&mut state, |holder| holder.sha256 == sha256, None);
            }
            Err(e) => warning!(
                "gate: device {device:?}'s new credential never reached its client, and \
                 gate.json could not be written to undo it: {e}"
            ),
        }
    }

    /// [`Gate::request_as`] for a request that pins nothing, from no connection.
    #[cfg(test)]
    pub fn request(
        &self,
        device: &str,
        peer_pid: Option<u32>,
        peer_image: Option<String>,
    ) -> Result<Request, Refused> {
        self.request_as(
            device,
            peer_pid,
            peer_image,
            Trust::UnsignedProtected,
            None,
            false,
            0,
        )
    }

    /// Makes a pairing request for `device`, from the peer `peer_pid` running
    /// `peer_image` on connection `requester`, which waits for an answer. One request per
    /// device name waits at a time. Its peer check rests on `trust`, running `code`: for
    /// `unsigned_user` a confirm pins `code`, and the user on the host may give it, with
    /// the request's code, at any time (#57 part 3). `re_pair`: a paired device pairs
    /// again.
    #[allow(clippy::too_many_arguments)]
    pub fn request_as(
        &self,
        device: &str,
        peer_pid: Option<u32>,
        peer_image: Option<String>,
        trust: Trust,
        code: Option<&CodeHash>,
        re_pair: bool,
        requester: u64,
    ) -> Result<Request, Refused> {
        let mut state = self.state();
        if state.pending.iter().any(|p| same_name(&p.device, device)) {
            return Err(Refused::NotGate(format!(
                "a pairing request for device {device:?} is already waiting"
            )));
        }
        if state.pending.len() >= PENDING_MAX {
            return Err(Refused::NotGate(format!(
                "{PENDING_MAX} pairing requests already wait for an answer"
            )));
        }
        let request_id = token::random_hex()
            .map_err(|e| Refused::Failed(e.to_string()))?
            .chars()
            .take(16)
            .collect::<String>();
        let pairing_code = pairing_code().map_err(Refused::Failed)?;
        let (answer, answered) = oneshot::channel();
        let now = SystemTime::now();
        let pending = Pending {
            request_id: request_id.clone(),
            device: device.to_owned(),
            peer_pid,
            peer_image,
            requested_at: clock::format(now),
            expires_at: clock::format(now + pair_wait()),
            answer,
            code: pairing_code.clone(),
            tries_left: CODE_TRIES,
            trust,
            pin: code.cloned(),
            re_pair,
            requester,
        };
        // Another paired device confirms any request; the user on the host a pin request
        // at any time, and any other while no device is paired.
        let mut confirm = Vec::new();
        if state.devices.iter().any(|d| !same_name(&d.device, device)) {
            confirm.push(GateConfirmBy::Device);
        }
        if pending.pins() || state.devices.is_empty() {
            confirm.push(GateConfirmBy::Host);
        }
        let expires_at = pending.expires_at.clone();
        let revoked = state.revoked.iter().any(|r| same_name(r, device));
        let event = GatePeer::new(pending.peer_pid, pending.peer_image.clone()).and_then(|peer| {
            GatePairRequested::new(
                &pending.request_id,
                &pending.device,
                Route::Local.name(),
                peer,
                revoked,
                &pending.requested_at,
                &pending.expires_at,
            )
            .map(|event| event.with_confirm(trust, code.map(CodeHash::pin), re_pair))
        });
        state.pending.push(pending);
        match event {
            Ok(event) => self.publish(gate_types::PAIR_REQUESTED, &event),
            Err(e) => warning!("gate: pairing request {request_id} is not published: {e}"),
        }
        Ok(Request {
            request_id,
            answer: answered,
            code: pairing_code,
            expires_at,
            confirm,
        })
    }

    /// Drops a request that is no longer waited on: its client left, or rlxd stops.
    pub fn withdraw(&self, request_id: &str) {
        self.end(request_id, gate_types::PAIR_WITHDRAWN);
    }

    /// Drops a request no answer came for in time.
    pub fn expire(&self, request_id: &str) {
        self.end(request_id, gate_types::PAIR_EXPIRED);
    }

    /// Drops request `request_id`, if it still waits, and says so with `type`.
    fn end(&self, request_id: &str, r#type: &str) {
        let mut state = self.state();
        let Some(index) = state
            .pending
            .iter()
            .position(|p| p.request_id == request_id)
        else {
            return;
        };
        let pending = state.pending.remove(index);
        match GatePairEnded::new(&pending.request_id, &pending.device) {
            Ok(event) => self.publish(r#type, &event),
            Err(e) => warning!("gate: {type} of request {request_id} is not published: {e}"),
        }
    }

    /// Whether the user on the host may answer pairing requests now: only while no device
    /// is paired.
    pub fn host_may_answer(&self) -> bool {
        self.state().devices.is_empty()
    }

    /// `hold`'s connection as an approver: its device, while it still holds the gate.
    pub fn approver_of(&self, hold: &Hold) -> Option<Approver> {
        let state = self.state();
        let holder = state.holders.get(&hold.id)?;
        Some(Approver::Device {
            device: holder.device.clone(),
            sha256: holder.sha256.clone(),
        })
    }

    /// The requests waiting for an answer, or with `pins_only` the pin requests alone:
    /// each one's id, device name, route, the peer that asked (pid and binary), whether
    /// the name is one the user revoked, its peer check's level and pin, and whether it
    /// re-pairs a device. Never its code.
    pub fn requests(&self, pins_only: bool) -> Vec<Value> {
        let state = self.state();
        state
            .pending
            .iter()
            .filter(|p| !pins_only || p.pins())
            .map(|p| {
                let mut listed = json!({
                    "request_id": p.request_id,
                    "device": p.device,
                    "route": Route::Local.name(),
                    "peer": {"pid": p.peer_pid, "image": p.peer_image},
                    "revoked": state.revoked.iter().any(|r| same_name(r, &p.device)),
                    "requested_at": p.requested_at,
                    "expires_at": p.expires_at,
                    "trust": p.trust.name(),
                    "label": p.trust.label(),
                    "re_pair": p.re_pair,
                });
                if let Some(pin) = &p.pin {
                    listed["pin"] = json!(pin.pin());
                }
                listed
            })
            .collect()
    }

    /// Whether the app of the device whose credential is `credential` runs `code`, the
    /// device's pin: what an `unsigned_user` hello must show (#57 part 3). Else the
    /// device's pin as the wire shows it, `None` when it has none.
    pub fn pinned(&self, credential: &str, code: Option<&CodeHash>) -> Result<(), Option<GatePin>> {
        let state = self.state();
        let Some(index) = find(&state.devices, credential) else {
            return Err(None);
        };
        match &state.devices[index].pin {
            Some(pin) if code.is_some_and(|code| pin.matches(code)) => Ok(()),
            pin => Err(pin.as_ref().map(StoredPin::pin)),
        }
    }

    /// Answers the waiting request `request_id`, as `approver`, who must still be one
    /// who may: the user on the host only while no device is paired, a device only while
    /// its credential is the one it answered with. Approving a request for a name the
    /// user revoked needs `force`. The audit records the answer first: if it can't,
    /// nothing is answered. Returns the request's device and who answered, as the audit
    /// names them.
    #[cfg(test)]
    pub fn answer(
        &self,
        request_id: &str,
        approve: bool,
        force: bool,
        approver: &Approver,
    ) -> Result<(String, String), AnswerError> {
        self.answer_as(request_id, approve, force, approver, None, None, None)
    }

    /// [`Gate::answer`], from connection `connection` of the process `peer_pid`, with the
    /// `code` the user on the host typed (#57 part 3). The request's own device and
    /// connection never answer it. Nor does the pinned code itself: a paired device's
    /// answer to a pin request is refused when it comes from the asking process, or when
    /// that device's pin is the request's (on one host, every local unsigned_user app runs
    /// the same code, so a pin request is confirmed by the host's code, or by a device not
    /// pinned to it: signed, protected, or later SSH). The user on the host answers a pin
    /// request only with its code: a wrong one costs a try, and the last ends the request.
    #[allow(clippy::too_many_arguments)]
    pub fn answer_as(
        &self,
        request_id: &str,
        approve: bool,
        force: bool,
        approver: &Approver,
        code: Option<&str>,
        connection: Option<u64>,
        peer_pid: Option<u32>,
    ) -> Result<(String, String), AnswerError> {
        let mut state = self.state();
        let index = state
            .pending
            .iter()
            .position(|p| p.request_id == request_id)
            .ok_or(AnswerError::NoRequest)?;
        let own_device = matches!(
            approver,
            Approver::Device { device, .. } if same_name(device, &state.pending[index].device)
        );
        if own_device || connection == Some(state.pending[index].requester) {
            return Err(AnswerError::SelfConfirm);
        }
        if let Approver::Device { sha256, .. } = approver
            && state.pending[index].pins()
        {
            let pending = &state.pending[index];
            // (a) The asking process, as another of its devices.
            let same_process = peer_pid.is_some() && peer_pid == pending.peer_pid;
            // (b) The pinned code confirming itself: the approving device runs it too.
            let same_code = state
                .devices
                .iter()
                .find(|d| &d.sha256 == sha256)
                .and_then(|d| d.pin.as_ref())
                .is_some_and(|pin| pending.pin.as_ref().is_some_and(|code| pin.matches(code)));
            if same_process || same_code {
                return Err(AnswerError::SelfConfirm);
            }
        }
        let approver = match approver {
            Approver::Host if state.pending[index].pins() => {
                let Some(given) = code else {
                    return Err(AnswerError::CodeRequired);
                };
                if !code_matches(&state.pending[index].code, given) {
                    let pending = &mut state.pending[index];
                    pending.tries_left = pending.tries_left.saturating_sub(1);
                    if pending.tries_left > 0 {
                        warning!(
                            "gate: a wrong code for pairing request {request_id}: {} tries left",
                            pending.tries_left
                        );
                        return Err(AnswerError::WrongCode(pending.tries_left));
                    }
                    let pending = state.pending.remove(index);
                    let _ = pending.answer.send(Answer::Cancelled);
                    match GatePairEnded::new(&pending.request_id, &pending.device) {
                        Ok(event) => self.publish(gate_types::PAIR_CANCELLED, &event),
                        Err(e) => {
                            warning!("gate: request {request_id}'s end is not published: {e}")
                        }
                    }
                    warning!(
                        "gate: pairing request {request_id} for {:?} ended: {CODE_TRIES} wrong codes",
                        pending.device
                    );
                    return Err(AnswerError::TooManyTries);
                }
                Approver::HostCode
            }
            other => other.clone(),
        };
        let approved_by = state.approved_by(&approver).map_err(AnswerError::NotGate)?;
        let device = &state.pending[index].device;
        if approve && !force && state.revoked.iter().any(|r| same_name(r, device)) {
            return Err(AnswerError::Revoked(device.clone()));
        }
        // The process that asked, as it asked: the audit keeps it with the answer.
        let asker = GatePeer::new(
            state.pending[index].peer_pid,
            state.pending[index].peer_image.clone(),
        )
        .unwrap_or_default();
        let event = GatePairAnswered::new(request_id, device, approve, &approved_by)
            .map_err(|e| AnswerError::Failed(e.to_string()))?
            .with_peer(asker);
        self.record(&mut state, gate_types::PAIR_ANSWERED, &event)
            .map_err(AnswerError::Failed)?;
        let pending = state.pending.remove(index);
        let answer = if approve {
            Answer::Approved(approver)
        } else {
            Answer::Denied(approved_by.clone())
        };
        // A requester that gave up has dropped its receiver: nothing to tell.
        let _ = pending.answer.send(answer);
        self.publish(gate_types::PAIR_ANSWERED, &event);
        Ok((pending.device, approved_by))
    }

    /// The paired devices, each with its open app connections.
    pub fn devices(&self) -> Vec<Value> {
        let state = self.state();
        state
            .devices
            .iter()
            .map(|d| {
                let connections = state
                    .holders
                    .values()
                    .filter(|h| h.device == d.device)
                    .count();
                let mut listed = json!({
                    "device": d.device,
                    "route": d.route.name(),
                    "created": d.created,
                    "last_seen": d.last_seen,
                    "connections": connections,
                });
                if let Some(trust) = d.trust {
                    listed["trust"] = json!(trust.name());
                    listed["label"] = json!(trust.label());
                }
                if let Some(pin) = &d.pin {
                    listed["pin"] = json!(pin.pin());
                }
                listed
            })
            .collect()
    }

    /// Unpairs `device`, or every device, and drops their app connections. Returns the
    /// devices unpaired and the connections dropped.
    pub fn unpair(&self, device: Option<&str>) -> Result<(Vec<String>, usize), UnpairError> {
        let mut state = self.state();
        let (kept, gone): (Vec<Device>, Vec<Device>) = match device {
            Some(name) => {
                if !state.devices.iter().any(|d| d.device == name) {
                    return Err(UnpairError::Unknown(name.to_owned()));
                }
                state
                    .devices
                    .iter()
                    .cloned()
                    .partition(|d| d.device != name)
            }
            None => (Vec::new(), state.devices.clone()),
        };
        let names: Vec<String> = gone.into_iter().map(|d| d.device).collect();
        // While other devices stay paired, a revoked name stays taken (see `Stored`).
        let mut revoked = Vec::new();
        if !kept.is_empty() {
            revoked.clone_from(&state.revoked);
            for name in &names {
                if !revoked.contains(name) {
                    revoked.push(name.clone());
                }
            }
        }
        self.save(&kept, &revoked)
            .map_err(|e| UnpairError::Failed(format!("cannot write gate.json: {e}")))?;
        state.devices = kept;
        state.revoked = revoked;
        let dropping = |holder: &Holder| device.is_none_or(|name| holder.device == name);
        let count = state.holders.values().filter(|h| dropping(h)).count();
        // Every device (the reset) is the user's, after which the next pairing is
        // `cli-reset`'s; one device, by name, is the user's too.
        let approved_by = if device.is_none() {
            approvers::CLI_RESET
        } else {
            approvers::CLI
        };
        // Unpairing nothing in a home that never paired changes nothing, and is not
        // recorded: its first pairing stays the trust on first use it is.
        let never_paired = names.is_empty() && !state.audited;
        match GateUnpaired::new(names.clone(), device.is_none(), approved_by, count as u64) {
            Ok(_) if never_paired => {}
            Ok(event) => {
                // The user's unpairing goes on whatever the audit says, logged loudly.
                if let Err(e) = self.record(&mut state, gate_types::UNPAIRED, &event) {
                    warning!(
                        "gate: the audit did not record this unpairing ({e}); the devices are \
                         unpaired all the same"
                    );
                }
                // Told before they are dropped: the dropped connections see it too.
                self.publish(gate_types::UNPAIRED, &event);
            }
            Err(e) => warning!("gate: the unpairing of {names:?} is not recorded: {e}"),
        }
        let dropped = kick(&mut state, dropping, None);
        Ok((names, dropped))
    }

    /// The gate's latest `limit` audit records, oldest first, and how many lines could
    /// not be read.
    pub fn audit(&self, limit: usize) -> io::Result<(Vec<rlxd_proto::GateAuditRecord>, u64)> {
        self.audit.latest(limit)
    }

    /// Appends `event`, a `type` the audit keeps, to the audit. Called with the state
    /// held, so records go in the order their changes did.
    fn record<T: Serialize>(
        &self,
        state: &mut State,
        r#type: &str,
        event: &T,
    ) -> Result<(), String> {
        let data = data_of(event).map_err(|e| format!("cannot write the gate's audit: {e}"))?;
        self.audit
            .append(r#type, data)
            .map_err(|e| format!("cannot write the gate's audit: {e}"))?;
        state.audited = true;
        Ok(())
    }

    /// Records that `device`'s pairing was undone, as best it can: a warning when it
    /// can't. The event, to publish.
    fn record_undone(
        &self,
        state: &mut State,
        device: &str,
        re_paired: bool,
    ) -> Option<GatePairUndone> {
        let recorded = GatePairUndone::new(device, re_paired)
            .map_err(|e| e.to_string())
            .and_then(|event| {
                self.record(state, gate_types::PAIR_UNDONE, &event)?;
                Ok(event)
            });
        match recorded {
            Ok(event) => Some(event),
            Err(e) => {
                warning!("gate: undoing device {device:?}'s pairing is not recorded: {e}");
                None
            }
        }
    }

    /// Publishes `event` on the `gate` topic, for app connections only, when rlxd serves.
    fn publish<T: Serialize>(&self, r#type: &str, event: &T) {
        let Some(bus) = self.bus.get() else {
            return;
        };
        let published = data_of(event).map_err(|e| e.to_string()).and_then(|data| {
            bus.publish_to(Audience::APP, topics::GATE, r#type, data)
                .map_err(|e| e.to_string())
        });
        if let Err(e) = published {
            warning!("gate: {type} is not published: {e}");
        }
    }

    /// Writes when each device was last seen, if that changed: when rlxd stops.
    pub fn flush(&self) {
        let mut state = self.state();
        if !state.unsaved || state.devices.is_empty() {
            return;
        }
        match self.save(&state.devices, &state.revoked) {
            Ok(()) => state.unsaved = false,
            Err(e) => warning!("gate: cannot write when each device was last seen: {e}"),
        }
    }

    /// Writes `devices` and `revoked` to gate.json, or removes it when no device is left.
    fn save(&self, devices: &[Device], revoked: &[String]) -> io::Result<()> {
        if devices.is_empty() {
            return files::remove(&self.path);
        }
        let stored = Stored {
            version: FILE_VERSION,
            devices: devices.to_vec(),
            revoked: revoked.to_vec(),
        };
        let text = serde_json::to_string_pretty(&stored).map_err(io::Error::other)?;
        files::write_private(&self.path, &text)
    }

    fn detach(&self, id: u64) {
        let mut state = self.state();
        state.holders.remove(&id);
        state.recount();
    }
}

impl Hold {
    /// This hold's id, unique while rlxd runs.
    pub fn id(&self) -> u64 {
        self.id
    }

    /// The device this connection is.
    pub fn device(&self) -> &str {
        &self.device
    }

    /// Whether the connection was dropped from the gate: its credential was replaced, or
    /// its device unpaired.
    pub fn is_kicked(&self) -> bool {
        *self.kicked.borrow()
    }

    /// Resolves once the connection is dropped from the gate.
    pub async fn kicked(&self) {
        let mut kicked = self.kicked.clone();
        if kicked.wait_for(|kicked| *kicked).await.is_err() {
            // The sender went with its holder entry: this hold was dropped from the
            // gate without a kick, which only `pair` does, for the caller.
            std::future::pending::<()>().await;
        }
    }
}

impl Drop for Hold {
    fn drop(&mut self) {
        self.gate.detach(self.id);
    }
}

/// Removes every holder `drop` picks, except `keep`, and tells each it was dropped.
/// Returns how many.
fn kick(state: &mut State, drop: impl Fn(&Holder) -> bool, keep: Option<u64>) -> usize {
    let ids: Vec<u64> = state
        .holders
        .iter()
        .filter(|(id, holder)| Some(**id) != keep && drop(holder))
        .map(|(id, _)| *id)
        .collect();
    for id in &ids {
        if let Some(holder) = state.holders.remove(id) {
            holder.kick.send_replace(true);
        }
    }
    state.recount();
    ids.len()
}

impl State {
    /// The user on the host, as the audit names them while no device is paired: after a
    /// reset, once this home has paired before, else trusting the first use.
    fn host(&self) -> &'static str {
        if self.audited {
            approvers::CLI_RESET
        } else {
            approvers::CLI_TOFU
        }
    }

    /// Who `approver` is, as the audit names them, if they may approve now: the user on
    /// the host only while no device is paired, a device only while the credential it
    /// answered with is still its own. Else why not.
    fn approved_by(&self, approver: &Approver) -> Result<String, String> {
        match approver {
            Approver::Host if self.devices.is_empty() => Ok(self.host().to_owned()),
            Approver::Host => Err(
                "a device is paired, so only a paired device's app approves a new one; the \
                 user on the host approves only while no device is paired"
                    .to_owned(),
            ),
            // The code was checked for this request alone.
            Approver::HostCode => Ok(approvers::CLI_CODE.to_owned()),
            Approver::Device { device, sha256 } => {
                if self.devices.iter().any(|d| &d.sha256 == sha256) {
                    Ok(device.clone())
                } else {
                    Err(format!(
                        "device {device:?} approved it, and has been unpaired or re-paired since"
                    ))
                }
            }
        }
    }

    /// Sends the app connections' count on, when it changed.
    fn recount(&mut self) {
        let now = u32::try_from(self.holders.len()).unwrap_or(u32::MAX);
        self.apps.send_if_modified(|count| {
            let changed = *count != now;
            *count = now;
            changed
        });
    }
}

/// The index of the device whose credential is `credential`.
fn find(devices: &[Device], credential: &str) -> Option<usize> {
    let sha256 = hash(credential);
    devices
        .iter()
        .position(|d| token::matches(&d.sha256, &sha256))
}

/// A request's code (#57 part 3): 8 characters of Crockford base32, 40 random bits, as
/// `XXXX-XXXX`.
fn pairing_code() -> Result<String, String> {
    const CROCKFORD: &[u8; 32] = b"0123456789ABCDEFGHJKMNPQRSTVWXYZ";
    let hex = token::random_hex().map_err(|e| e.to_string())?;
    let bits = hex
        .get(..10)
        .and_then(|digits| u64::from_str_radix(digits, 16).ok())
        .ok_or("the random source gave too little")?;
    let chars: Vec<char> = (0..8)
        .rev()
        .map(|i| char::from(CROCKFORD[((bits >> (i * 5)) & 31) as usize]))
        .collect();
    Ok(format!(
        "{}-{}",
        chars[..4].iter().collect::<String>(),
        chars[4..].iter().collect::<String>()
    ))
}

/// Whether `given`, as a person typed it, is `code`: its case, spaces and dash aside,
/// compared in constant time.
fn code_matches(code: &str, given: &str) -> bool {
    let plain = |text: &str| -> String {
        text.chars()
            .filter(char::is_ascii_alphanumeric)
            .map(|c| c.to_ascii_uppercase())
            .collect()
    };
    token::matches(&plain(code), &plain(given))
}

/// A new credential, and its SHA-256.
fn mint() -> Result<(String, String), String> {
    let credential = token::random_hex().map_err(|e| e.to_string())?;
    let sha256 = hash(&credential);
    Ok((credential, sha256))
}

/// The SHA-256 of `credential`, in hex.
fn hash(credential: &str) -> String {
    Sha256::digest(credential.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

/// `event` as an event's data.
fn data_of<T: Serialize>(event: &T) -> Result<Data, serde_json::Error> {
    match serde_json::to_value(event)? {
        Value::Object(data) => Ok(data),
        other => Err(serde::ser::Error::custom(format!(
            "{other} is not a JSON object"
        ))),
    }
}

/// The devices and revoked names gate.json at `path` holds: none when it is missing.
fn read(path: &Path) -> Result<(Vec<Device>, Vec<String>), String> {
    let text = match fs::read_to_string(path) {
        Ok(text) => text,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok((Vec::new(), Vec::new())),
        Err(e) => return Err(format!("cannot read {}: {e}", path.display())),
    };
    let broken = |why: String| {
        format!(
            "{} is not valid ({why}); `rlxd gate unpair` removes it, and the app then pairs \
             again",
            path.display()
        )
    };
    let stored: Stored = serde_json::from_str(&text).map_err(|e| broken(e.to_string()))?;
    if stored.version != FILE_VERSION {
        return Err(broken(format!("version {}", stored.version)));
    }
    Ok((stored.devices, stored.revoked))
}

/// Why a device with route `ssh` is refused. SSH pairing isn't built yet (hub q1), so
/// this rlxd never minted an ssh-route credential: such an entry in gate.json was written
/// by something else, and admitting it on its credential alone, as an SSH device would
/// be, would let an unsigned client hold the gate. It fails closed until SSH pairing
/// lands.
pub fn ssh_refused(device: &str) -> String {
    format!(
        "device {device:?} has route ssh, which this rlxd refuses: SSH pairing is not \
         available yet, so rlxd never paired it (`rlxd gate unpair {device:?}` removes it)"
    )
}

/// `raw` as a device name, as rlxd keeps it, or why it can't be one. It is NFKC-
/// normalized and trimmed, then must have 1 to 64 characters and not look blank (its
/// [`name_key`] is not empty). Each character is a space, or a letter, a digit, `.`, `_`
/// or `-` that UTS #39 allows in identifiers, all in one script (digits and those marks
/// go with any). So zero-width and bidi controls, combining letters, fillers, other
/// punctuation and mixed scripts are refused, and so are the scripts UTS #39 marks
/// Limited Use or Excluded, such as Cherokee or Tifinagh: a trade-off, accepted for the
/// gate, against names that only look alike.
pub fn device_name(raw: &str) -> Result<String, String> {
    use unicode_normalization::UnicodeNormalization;
    use unicode_security::MixedScript;
    let normalized: String = raw.nfkc().collect();
    let name = normalized.trim();
    let count = name.chars().count();
    if count == 0 || count > DEVICE_MAX {
        return Err(format!(
            "a device name has 1 to {DEVICE_MAX} characters, not {count}"
        ));
    }
    if name_key(name).is_empty() {
        return Err(format!("the device name {name:?} looks blank"));
    }
    if let Some(c) = name.chars().find(|&c| !allowed_in_name(c)) {
        return Err(if c.is_alphanumeric() {
            format!(
                "a device name has only letters and digits that UTS #39 allows in \
                 identifiers, and {c:?} is not one: combining letters, fillers, and the \
                 letters of the scripts it marks Limited Use or Excluded (such as \
                 Cherokee, Inuktitut, Tifinagh or Javanese) are refused, a security \
                 trade-off so that names can't only look alike"
            )
        } else {
            format!("a device name has letters, digits, spaces, '.', '_' and '-' only, not {c:?}")
        });
    }
    if !name.is_single_script() {
        return Err("a device name is written in one script".to_owned());
    }
    let lower = name.to_lowercase();
    let folded = fold_separators(&lower);
    if let Some(reserved) = approvers::ALL.iter().find(|r| {
        same_name(r, name) || same_name(r, &lower) || same_name(&fold_separators(r), &folded)
    }) {
        return Err(format!(
            "the device name {name:?} is taken: the gate's audit names the user on the host \
             {reserved:?}, so no device may be named like it"
        ));
    }
    Ok(name.to_owned())
}

/// `name` with each run of spaces, `.`, `_` and `-` as one `-`, and none at either end: so
/// `cli_reset`, `cli  reset` and `cli.reset` all read as `cli-reset`, for the names the
/// audit keeps for the user on the host (#4975).
fn fold_separators(name: &str) -> String {
    name.split(|c: char| c.is_whitespace() || matches!(c, '.' | '_' | '-'))
        .filter(|part| !part.is_empty())
        .collect::<Vec<_>>()
        .join("-")
}

/// Whether a device name may have `c`: a space, or a letter, a digit, `.`, `_` or `-`
/// whose UTS #39 identifier status is Allowed. That leaves out the letters that change
/// how a name looks while comparing apart, such as combining Latin letters, and the ones
/// that look like nothing, such as Hangul fillers.
fn allowed_in_name(c: char) -> bool {
    use unicode_security::GeneralSecurityProfile;
    c == ' ' || ((c.is_alphanumeric() || matches!(c, '.' | '_' | '-')) && c.identifier_allowed())
}

/// The form two device names are compared in: NFKD with its combining marks dropped,
/// then the UTS #39 confusable skeleton, lowercased, with runs of spaces as one. Names
/// that only look alike (a diacritic, Cyrillic for Latin, `I` for `l`, a case or a
/// doubled space apart) have one key.
fn name_key(name: &str) -> String {
    use unicode_normalization::UnicodeNormalization;
    use unicode_normalization::char::is_combining_mark;
    let bare = |text: &str| -> String { text.nfkd().filter(|&c| !is_combining_mark(c)).collect() };
    let skeleton: String = unicode_security::skeleton(&bare(name)).collect();
    let lower: String = unicode_security::skeleton(&skeleton.to_lowercase()).collect();
    bare(&lower)
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}

/// Whether two device names are one name, or look alike.
fn same_name(a: &str, b: &str) -> bool {
    a == b || name_key(a) == name_key(b)
}

/// " (named like X)" when `asked` only looks like `paired`.
fn look_alike(paired: &str, asked: &str) -> String {
    if paired == asked {
        String::new()
    } else {
        format!(", and {asked:?} looks like it")
    }
}

/// Unpairs with rlxd stopped: edits gate.json at `path` directly. The caller holds
/// rlxd's lock, so no rlxd starts meanwhile.
pub fn unpair_offline(path: &Path, device: Option<&str>) -> Result<Vec<String>, UnpairError> {
    let (devices, revoked) = match (read(path), device) {
        (Ok(read), _) => read,
        // A broken file can still be removed whole, and the audit records it.
        (Err(_), None) => {
            files::remove(path).map_err(|e| UnpairError::Failed(e.to_string()))?;
            return Gate::with(path, false, Vec::new(), Vec::new())
                .unpair(None)
                .map(|(names, _)| names);
        }
        (Err(e), Some(_)) => return Err(UnpairError::Failed(e)),
    };
    let gate = Gate::with(path, false, devices, revoked);
    gate.unpair(device).map(|(names, _)| names)
}

/// The devices gate.json at `path` holds, as `gate.devices` lists them, with rlxd
/// stopped: no connections.
pub fn devices_offline(path: &Path) -> Result<Vec<Value>, String> {
    let gate = Gate::load(path, false)?;
    Ok(gate.devices())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A gate in a fresh folder, removed when the test ends.
    struct Fixture {
        gate: Arc<Gate>,
        dir: PathBuf,
    }

    impl std::ops::Deref for Fixture {
        type Target = Arc<Gate>;
        fn deref(&self) -> &Arc<Gate> {
            &self.gate
        }
    }

    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.dir);
        }
    }

    fn gate(name: &str) -> Fixture {
        let dir = std::env::temp_dir().join(format!("rlxd-gate-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let gate = Arc::new(Gate::load(&dir.join("gate.json"), false).unwrap());
        Fixture { gate, dir }
    }

    /// The app of the device whose credential is `credential`, as an approver.
    fn approver(gate: &Arc<Gate>, credential: &str) -> Approver {
        let hold = gate.attach(credential).unwrap();
        gate.approver_of(&hold).unwrap()
    }

    /// The new `device`, its request approved by the app of the device whose credential
    /// is `by`.
    fn approved(gate: &Arc<Gate>, by: &str, device: &str) -> Paired {
        let request = gate.request(device, Some(1), None).unwrap();
        let approver = approver(gate, by);
        gate.answer(&request.request_id, true, false, &approver)
            .unwrap();
        gate.pair_approved(device, &approver, &request.request_id)
            .unwrap()
    }

    /// The audit's records, as `(type, data)`.
    fn audited(gate: &Gate) -> Vec<(String, Value)> {
        let (records, unreadable) = gate.audit(1000).unwrap();
        assert_eq!(unreadable, 0);
        records
            .into_iter()
            .map(|r| (r.r#type, Value::Object(r.data)))
            .collect()
    }

    #[test]
    fn the_host_answers_only_while_no_device_is_paired_and_its_approval_counts_once() {
        // Review #1991, major 2, at the gate: the hub's ruling of 2026-11-29.
        let gate = gate("host");
        let a = gate.pair(None, None, None).unwrap();
        let b = gate.request("b", Some(1), None).unwrap();
        let c = gate.request("c", Some(1), None).unwrap();
        assert!(!gate.host_may_answer());
        assert!(matches!(
            gate.answer(&b.request_id, true, false, &Approver::Host),
            Err(AnswerError::NotGate(_))
        ));
        assert_eq!(gate.requests(false).len(), 2, "nothing answered");
        assert_eq!(gate.devices().len(), 1, "nothing paired");
        // A reset: no device is paired, so the host answers, both requests.
        gate.unpair(None).unwrap();
        assert!(gate.host_may_answer());
        let (_, by) = gate
            .answer(&b.request_id, true, false, &Approver::Host)
            .unwrap();
        assert_eq!(by, approvers::CLI_RESET);
        gate.answer(&c.request_id, true, false, &Approver::Host)
            .unwrap();
        let paired = gate
            .pair_approved("b", &Approver::Host, &b.request_id)
            .unwrap();
        assert_eq!(paired.device, "b");
        // Once: c's approval no longer holds, now that b is paired.
        assert!(matches!(
            gate.pair_approved("c", &Approver::Host, &c.request_id),
            Err(Refused::NotGate(_))
        ));
        let d = gate.request("d", Some(1), None).unwrap();
        assert!(matches!(
            gate.answer(&d.request_id, true, false, &Approver::Host),
            Err(AnswerError::NotGate(_))
        ));
        assert!(gate.attach(&a.credential).is_none(), "a was reset");
        let names: Vec<Value> = gate.devices().iter().map(|d| d["device"].clone()).collect();
        assert_eq!(names, ["b"]);
    }

    #[test]
    fn a_devices_approval_is_void_once_it_is_unpaired_or_re_paired() {
        let gate = gate("void");
        let a = gate.pair(None, None, None).unwrap();
        let other = approved(&gate, &a.credential, "other");
        let by_a = approver(&gate, &a.credential);
        let x = gate.request("x", Some(1), None).unwrap();
        gate.answer(&x.request_id, true, false, &by_a).unwrap();
        gate.unpair(Some(DEFAULT_DEVICE)).unwrap();
        assert!(matches!(
            gate.pair_approved("x", &by_a, &x.request_id),
            Err(Refused::NotGate(_))
        ));
        let by_other = approver(&gate, &other.credential);
        gate.pair(None, Some(&other.credential), None).unwrap();
        let y = gate.request("y", Some(1), None).unwrap();
        assert!(
            matches!(
                gate.answer(&y.request_id, true, false, &by_other),
                Err(AnswerError::NotGate(_))
            ),
            "its credential was replaced"
        );
        assert_eq!(gate.devices().len(), 1);
    }

    #[test]
    fn the_audit_names_who_approved_each_change_and_holds_no_credential() {
        let gate = gate("audit");
        let a = gate.pair(None, None, None).unwrap();
        let b = approved(&gate, &a.credential, "b");
        let again = gate.pair(Some("b"), Some(&b.credential), None).unwrap();
        let denied = gate.request("c", Some(1), None).unwrap();
        gate.answer(
            &denied.request_id,
            false,
            false,
            &approver(&gate, &a.credential),
        )
        .unwrap();
        gate.unpair(Some("b")).unwrap();
        gate.unpair(None).unwrap();
        let first_after = gate.pair(Some("z"), None, None).unwrap();
        let records = audited(&gate);
        let summary: Vec<(&str, &Value)> = records
            .iter()
            .map(|(t, d)| (t.as_str(), &d["approved_by"]))
            .collect();
        assert_eq!(
            summary,
            [
                (gate_types::PAIRED, &json!("cli-tofu")),
                (gate_types::PAIR_ANSWERED, &json!("default")),
                (gate_types::PAIRED, &json!("default")),
                (gate_types::PAIRED, &json!("b")),
                (gate_types::PAIR_ANSWERED, &json!("default")),
                (gate_types::UNPAIRED, &json!("cli")),
                (gate_types::UNPAIRED, &json!("cli-reset")),
                (gate_types::PAIRED, &json!("cli-reset")),
            ]
        );
        assert_eq!(records[3].1["re_paired"], true);
        assert_eq!(records[4].1["approved"], false);
        assert_eq!(records[6].1["all"], true);
        assert_eq!(records[6].1["devices"], json!(["default"]));
        let text = fs::read_to_string(gate.audit.path_for_tests()).unwrap();
        for credential in [&a, &b, &again, &first_after] {
            assert!(!text.contains(&credential.credential));
            assert!(!text.contains(&credential.sha256));
        }
        // It outlives the devices, and a restart.
        let reloaded = Gate::load(&gate.path, false).unwrap();
        assert_eq!(audited(&reloaded).len(), records.len());
        assert!(reloaded.state().audited);
    }

    #[test]
    fn an_audit_that_cannot_be_written_fails_a_pairing_and_an_answer_but_not_an_unpairing() {
        let gate = gate("unwritable");
        // A folder where the audit's file goes: every append fails.
        fs::create_dir(gate.dir.join(crate::gate_audit::FILE)).unwrap();
        assert!(matches!(
            gate.pair(None, None, None),
            Err(Refused::Failed(_))
        ));
        assert!(!gate.path.exists(), "nothing paired");
        fs::remove_dir(gate.dir.join(crate::gate_audit::FILE)).unwrap();
        let a = gate.pair(None, None, None).unwrap();
        let request = gate.request("b", Some(1), None).unwrap();
        let by = approver(&gate, &a.credential);
        fs::remove_file(gate.dir.join(crate::gate_audit::FILE)).unwrap();
        fs::create_dir(gate.dir.join(crate::gate_audit::FILE)).unwrap();
        assert!(matches!(
            gate.answer(&request.request_id, true, false, &by),
            Err(AnswerError::Failed(_))
        ));
        assert_eq!(gate.requests(false).len(), 1, "it still waits");
        assert!(matches!(
            gate.pair(None, Some(&a.credential), None),
            Err(Refused::Failed(_))
        ));
        assert!(gate.device_of(&a.credential).is_some(), "not re-paired");
        let (names, _) = gate.unpair(None).unwrap();
        assert_eq!(names, [DEFAULT_DEVICE]);
        assert!(!gate.path.exists(), "the reset goes through");
    }

    #[test]
    fn every_change_is_on_the_gate_topic_for_app_readers_only() {
        let gate = gate("topic");
        let bus =
            Arc::new(Bus::open_at(gate.dir.join("seq"), crate::bus::Limits::DEFAULT).unwrap());
        gate.publish_on(Arc::clone(&bus));
        let a = gate.pair(None, None, None).unwrap();
        let answered = gate.request("b", Some(9), Some("/x/rlx".into())).unwrap();
        let by = approver(&gate, &a.credential);
        gate.answer(&answered.request_id, true, false, &by).unwrap();
        gate.pair_approved("b", &by, &answered.request_id).unwrap();
        let left = gate.request("c", Some(9), None).unwrap();
        gate.withdraw(&left.request_id);
        gate.withdraw(&left.request_id);
        let late = gate.request("d", Some(9), None).unwrap();
        gate.expire(&late.request_id);
        gate.unpair(None).unwrap();
        let read = |reader: Audience| -> Vec<Value> {
            let mut cursor = bus
                .cursor(crate::bus::Topics::ALL, Some(0), false, reader)
                .unwrap();
            bus.read(&mut cursor, 100, usize::MAX)
                .iter()
                .map(|line| serde_json::from_slice(line).unwrap())
                .collect()
        };
        let events = read(Audience::reader(rlxd_proto::Role::App));
        let types: Vec<&str> = events.iter().map(|e| e["type"].as_str().unwrap()).collect();
        assert_eq!(
            types,
            [
                gate_types::PAIRED,
                gate_types::PAIR_REQUESTED,
                gate_types::PAIR_ANSWERED,
                gate_types::PAIRED,
                gate_types::PAIR_REQUESTED,
                gate_types::PAIR_WITHDRAWN,
                gate_types::PAIR_REQUESTED,
                gate_types::PAIR_EXPIRED,
                gate_types::UNPAIRED,
            ]
        );
        assert!(events.iter().all(|e| e["topic"] == topics::GATE));
        assert_eq!(
            events[1]["data"]["peer"],
            json!({"pid": 9, "image": "/x/rlx"})
        );
        assert_eq!(events[3]["data"]["approved_by"], "default");
        assert_eq!(events[3]["data"]["request_id"], json!(answered.request_id));
        for role in [
            rlxd_proto::Role::Cli,
            rlxd_proto::Role::Tui,
            rlxd_proto::Role::Remote,
        ] {
            assert!(read(Audience::reader(role)).is_empty(), "{role:?}");
        }
        assert!(
            read(Audience::EVERYONE).is_empty(),
            "a reader of every role"
        );
    }

    #[test]
    fn unpairing_nothing_in_a_home_that_never_paired_records_nothing() {
        let gate = gate("never");
        gate.unpair(None).unwrap();
        assert!(audited(&gate).is_empty());
        gate.pair(None, None, None).unwrap();
        assert_eq!(audited(&gate)[0].1["approved_by"], approvers::CLI_TOFU);
        gate.unpair(None).unwrap();
        gate.unpair(None).unwrap();
        let records = audited(&gate);
        assert_eq!(records.len(), 3, "once paired, every reset is recorded");
        assert_eq!(records[2].1["devices"], json!([]));
    }

    #[test]
    fn no_device_takes_the_name_the_audit_gives_the_host() {
        for name in [
            "cli-tofu",
            "CLI-Reset",
            "cli",
            "CLI",
            "CLI-TOFU",
            "cli-tоfu",
            "cli_reset",
            "cli  reset",
            "cli.tofu",
            "cli reset",
            "Cli_Tofu",
            "cli-_reset",
        ] {
            assert!(device_name(name).is_err(), "{name:?}");
        }
        for name in ["cli box", "clireset", "cli-reset-2", "my cli"] {
            assert!(device_name(name).is_ok(), "{name:?}");
        }
    }

    #[test]
    fn the_first_pairing_is_trust_on_first_use_and_a_second_is_not_gate() {
        let gate = gate("first");
        let first = gate.pair(None, None, None).unwrap();
        assert_eq!(first.device, DEFAULT_DEVICE);
        assert_eq!(first.credential.len(), 64);
        let stored = fs::read_to_string(&gate.path).unwrap();
        assert!(!stored.contains(&first.credential), "only the hash is kept");
        assert!(stored.contains(&hash(&first.credential)));
        assert!(matches!(
            gate.pair(None, None, None),
            Err(Refused::NotGate(_))
        ));
        assert!(matches!(
            gate.pair(None, Some("wrong"), None),
            Err(Refused::NotGate(_))
        ));
        assert!(matches!(
            gate.pair(Some("laptop"), None, None),
            Err(Refused::NeedsApproval { .. })
        ));
    }

    #[test]
    fn re_pairing_replaces_the_credential_and_drops_its_connections_only() {
        let gate = gate("repair");
        let a = gate.pair(None, None, None).unwrap();
        let b = approved(&gate, &a.credential, "b");
        let hold_a = gate.attach(&a.credential).unwrap();
        let hold_b = gate.attach(&b.credential).unwrap();
        assert_eq!(gate.app_connections(), 2);
        let again = gate.pair(None, Some(&a.credential), None).unwrap();
        assert_eq!(again.device, DEFAULT_DEVICE);
        assert_eq!(again.dropped, 1);
        assert!(hold_a.is_kicked() && !hold_b.is_kicked());
        assert_eq!(gate.app_connections(), 1);
        assert!(
            gate.attach(&a.credential).is_none(),
            "the old one is refused"
        );
        assert!(gate.attach(&again.credential).is_some());
        assert!(matches!(
            gate.pair(Some("b"), Some(&again.credential), None),
            Err(Refused::NotGate(_))
        ));
    }

    #[test]
    fn the_callers_own_connection_is_dropped_after_its_reply() {
        let gate = gate("caller");
        let a = gate.pair(None, None, None).unwrap();
        let hold = gate.attach(&a.credential).unwrap();
        let again = gate
            .pair(None, Some(&a.credential), Some(hold.id()))
            .unwrap();
        assert!(again.drop_caller);
        assert!(!hold.is_kicked(), "the caller is told after its reply");
        assert_eq!(gate.app_connections(), 0);
    }

    #[test]
    fn unpairing_one_device_leaves_the_other_and_the_last_removes_the_file() {
        let gate = gate("unpair");
        let a = gate.pair(None, None, None).unwrap();
        let b = approved(&gate, &a.credential, "b");
        let hold_a = gate.attach(&a.credential).unwrap();
        let hold_b = gate.attach(&b.credential).unwrap();
        let (names, dropped) = gate.unpair(Some("b")).unwrap();
        assert_eq!((names, dropped), (vec!["b".to_owned()], 1));
        assert!(hold_b.is_kicked() && !hold_a.is_kicked());
        assert!(gate.attach(&a.credential).is_some());
        assert!(matches!(
            gate.unpair(Some("b")),
            Err(UnpairError::Unknown(_))
        ));
        gate.unpair(None).unwrap();
        assert!(hold_a.is_kicked());
        assert!(!gate.path.exists());
        assert!(gate.pair(None, None, None).is_ok(), "a first pairing again");
    }

    #[test]
    fn a_broken_gate_json_fails_the_load_and_unpair_removes_it() {
        let gate = gate("broken");
        fs::write(&gate.path, "{not json").unwrap();
        assert!(Gate::load(&gate.path, false).is_err());
        assert!(unpair_offline(&gate.path, Some("x")).is_err());
        unpair_offline(&gate.path, None).unwrap();
        assert!(!gate.path.exists());
    }

    #[test]
    fn requests_wait_one_per_device_and_a_few_at_once() {
        let gate = gate("pending");
        let a = gate.pair(None, None, None).unwrap();
        let first = gate.request("a", Some(1), None).unwrap();
        assert!(matches!(
            gate.request("a", Some(2), None),
            Err(Refused::NotGate(_))
        ));
        let _rest: Vec<Request> = (1..PENDING_MAX)
            .map(|n| gate.request(&format!("d{n}"), Some(3), None).unwrap())
            .collect();
        assert!(matches!(
            gate.request("one more", Some(4), None),
            Err(Refused::NotGate(_))
        ));
        gate.withdraw(&first.request_id);
        assert!(gate.request("one more", Some(4), None).is_ok());
        assert!(matches!(
            gate.answer("no such id", true, false, &approver(&gate, &a.credential)),
            Err(AnswerError::NoRequest)
        ));
    }

    #[test]
    fn a_revoked_name_needs_force_while_other_devices_stay_paired() {
        let gate = gate("revoked");
        let a = gate.pair(None, None, None).unwrap();
        approved(&gate, &a.credential, "laptop");
        gate.unpair(Some("laptop")).unwrap();
        let again = gate.request("laptop", Some(7), Some("/x".into())).unwrap();
        assert_eq!(gate.requests(false)[0]["revoked"], true);
        assert_eq!(gate.requests(false)[0]["peer"]["pid"], 7);
        let by = approver(&gate, &a.credential);
        assert!(matches!(
            gate.answer(&again.request_id, true, false, &by),
            Err(AnswerError::Revoked(_))
        ));
        assert_eq!(gate.requests(false).len(), 1, "it still waits");
        gate.answer(&again.request_id, true, true, &by).unwrap();
        gate.pair_approved("laptop", &by, &again.request_id)
            .unwrap();
        let reloaded = Gate::load(&gate.path, false).unwrap();
        assert!(
            reloaded.state().revoked.is_empty(),
            "force took the name back"
        );
        // Unpaired again while "default" stays, the name is recorded; unpairing every
        // device forgets it with gate.json.
        gate.unpair(Some("laptop")).unwrap();
        assert_eq!(
            Gate::load(&gate.path, false).unwrap().state().revoked,
            ["laptop"]
        );
        assert!(gate.attach(&a.credential).is_some(), "default is untouched");
        gate.unpair(None).unwrap();
        assert!(!gate.path.exists());
    }

    #[test]
    fn an_undelivered_re_pairing_keeps_the_old_credential_and_the_file() {
        // Review #2031, N5: the last device, re-paired, its reply undelivered.
        let gate = gate("undelivered-repair");
        let a = gate.pair(None, None, None).unwrap();
        let again = gate.pair(None, Some(&a.credential), None).unwrap();
        assert!(gate.attach(&a.credential).is_none(), "replaced at once");
        gate.undo_undelivered(&again.device, &again.sha256, again.replaced.as_ref());
        assert!(gate.attach(&a.credential).is_some(), "the old one is back");
        assert!(gate.attach(&again.credential).is_none());
        assert!(gate.path.exists(), "gate.json stays");
        assert!(
            matches!(gate.pair(None, None, None), Err(Refused::NotGate(_))),
            "no first pairing reopens"
        );
        let reloaded = Gate::load(&gate.path, false).unwrap();
        assert!(reloaded.device_of(&a.credential).is_some(), "and on disk");
    }

    #[test]
    fn an_undelivered_new_device_is_unpaired() {
        let gate = gate("undelivered-new");
        let a = gate.pair(None, None, None).unwrap();
        let b = approved(&gate, &a.credential, "b");
        gate.undo_undelivered(&b.device, &a.sha256, None);
        assert_eq!(
            gate.devices().len(),
            2,
            "another credential's hash changes nothing"
        );
        gate.undo_undelivered(&b.device, &b.sha256, b.replaced.as_ref());
        assert_eq!(gate.devices().len(), 1);
        assert!(gate.attach(&a.credential).is_some());
    }

    #[test]
    fn a_device_with_route_ssh_is_kept_but_never_re_paired() {
        let gate = gate("ssh");
        let credential = "planted";
        let planted = format!(
            "{{\"version\":1,\"devices\":[{{\"device\":\"x\",\"route\":\"ssh\",\
             \"sha256\":\"{}\",\"created\":\"2026-11-26T00:00:00.000Z\"}}]}}",
            hash(credential)
        );
        fs::write(&gate.path, planted).unwrap();
        let loaded = Gate::load(&gate.path, false).unwrap();
        assert_eq!(loaded.device_of(credential).unwrap().1, Route::Ssh);
        assert!(matches!(
            loaded.pair(None, Some(credential), None),
            Err(Refused::NotGate(_))
        ));
        assert_eq!(loaded.devices().len(), 1);
    }

    #[test]
    fn combining_letters_and_hangul_fillers_are_no_part_of_a_name() {
        // Review #2068, r3 minor 2: a combining Latin letter after a revoked name's last
        // letter made a new name that looks like it, and Hangul fillers a blank one.
        for (name, why) in [
            ("laptop\u{0363}", "UTS #39"),
            ("lapto\u{0369}p", "UTS #39"),
            ("laptop\u{1DE7}", "UTS #39"),
            ("\u{3164}", "looks blank"),
            ("\u{FFA0}\u{FFA0}", "looks blank"),
            ("\u{115F}", "looks blank"),
            ("\u{064E}", "looks blank"),
            ("\u{064E}\u{0650}", "looks blank"),
            ("laptop\u{3164}", "UTS #39"),
        ] {
            let refused = device_name(name).expect_err(name);
            assert!(refused.contains(why), "{name:?}: {refused}");
        }
        for name in ["ноутбук", "Λάπτοπ", "笔记本", "ラップトップ", "노트북"]
        {
            assert!(device_name(name).is_ok(), "{name:?}");
            assert!(!name_key(name).is_empty(), "{name:?}");
        }
    }

    #[test]
    fn diacritics_do_not_tell_names_apart() {
        // Review #2340: a diacritic made a name that looks like a revoked one.
        for (a, b) in [
            ("laptop", "lapt\u{1ECD}p"),
            ("laptop", "lapto\u{0323}p"),
            ("cafe", "caf\u{E9}"),
            ("Muller", "M\u{FC}ller"),
            ("laptop", "\u{1E37}apt\u{F6}p"),
        ] {
            assert!(same_name(a, b), "{a:?} and {b:?}");
            assert!(device_name(b).is_ok(), "{b:?} is still a name");
        }
        assert!(!same_name("laptop", "desktop"));
    }

    #[test]
    fn limited_use_scripts_are_refused_and_the_refusal_says_why() {
        // Review #2340: accepted as a security trade-off, and said so.
        for name in ["\u{13E3}\u{13B3}\u{13A9}", "\u{2D5C}\u{2D49}\u{2D3C}"] {
            let refused = device_name(name).expect_err(name);
            assert!(refused.contains("Limited Use"), "{name:?}: {refused}");
            assert!(refused.contains("trade-off"), "{name:?}: {refused}");
        }
    }

    #[test]
    fn a_device_name_is_short_and_printable() {
        assert_eq!(
            device_name("  Anmol MacBook Pro ").unwrap(),
            "Anmol MacBook Pro"
        );
        assert_eq!(
            device_name("Müller-PC_2.local").unwrap(),
            "Müller-PC_2.local"
        );
        assert_eq!(
            device_name("ｌａｐｔｏｐ").unwrap(),
            "laptop",
            "NFKC folds full-width"
        );
        for refused in [
            "",
            "   ",
            "Anmol's MacBook",
            "a\nb",
            "lap\u{200B}top",
            "lap\u{202E}top",
            "l\u{0430}ptop",
        ] {
            assert!(device_name(refused).is_err(), "{refused:?}");
        }
        assert!(device_name(&"x".repeat(65)).is_err());
        assert!(same_name("laptop", "LAPTOP"));
        assert!(same_name("laptop", "Iaptop"), "I for l");
        assert!(same_name("lap top", "lap  top"));
        assert!(same_name("рсе", "pce"), "all-Cyrillic look-alike");
        assert!(!same_name("laptop", "desktop"));
    }

    // --- #57 part 3: the unsigned_user executable-hash pin -----------------------------

    /// A code hash: `byte` 32 times.
    fn code(byte: u8) -> CodeHash {
        CodeHash::new(GatePinKind::Sha256, vec![byte; 32])
    }

    /// `device`'s pin request from connection `requester`, running `code`, confirmed by
    /// the user on the host from connection `by` with its code: the pairing.
    fn pinned_by_host(gate: &Arc<Gate>, device: &str, code: &CodeHash, re_pair: bool) -> Paired {
        let request = gate
            .request_as(
                device,
                Some(1),
                None,
                Trust::UnsignedUser,
                Some(code),
                re_pair,
                41,
            )
            .unwrap();
        gate.answer_as(
            &request.request_id,
            true,
            false,
            &Approver::Host,
            Some(&request.code),
            Some(42),
            None,
        )
        .unwrap();
        gate.pair_approved_as(
            device,
            &Approver::HostCode,
            &request.request_id,
            GatePeer::default(),
            Trust::UnsignedUser,
            Some(code),
            re_pair,
        )
        .unwrap()
    }

    #[test]
    fn an_unsigned_user_first_pairing_waits_and_the_host_confirms_it_with_its_code() {
        let gate = gate("pin-first");
        let a = code(0xa1);
        // No trust on first use for an unsigned_user app: it needs a confirm.
        assert!(matches!(
            gate.pair_as(
                None,
                None,
                None,
                GatePeer::default(),
                Trust::UnsignedUser,
                Some(&a)
            ),
            Err(Refused::NeedsApproval { re_pair: false, .. })
        ));
        let request = gate
            .request_as(
                "default",
                Some(1),
                None,
                Trust::UnsignedUser,
                Some(&a),
                false,
                41,
            )
            .unwrap();
        assert_eq!(
            request.confirm,
            [GateConfirmBy::Host],
            "no device to confirm it"
        );
        let code_shape = |text: &str| {
            text.len() == 9
                && text.as_bytes()[4] == b'-'
                && text
                    .chars()
                    .filter(|c| *c != '-')
                    .all(|c| "0123456789ABCDEFGHJKMNPQRSTVWXYZ".contains(c))
        };
        assert!(code_shape(&request.code), "{}", request.code);
        let listed = &gate.requests(true)[0];
        assert_eq!(listed["pin"], json!(a.pin()), "{listed}");
        assert_eq!(listed["label"], "unsigned (weaker)");
        assert!(
            !listed.to_string().contains(&request.code),
            "never the code"
        );
        let id = &request.request_id;
        let answer = |given: Option<&str>| {
            gate.answer_as(id, true, false, &Approver::Host, given, Some(42), None)
        };
        assert!(matches!(answer(None), Err(AnswerError::CodeRequired)));
        assert!(matches!(
            answer(Some("0000-0000")),
            Err(AnswerError::WrongCode(2))
        ));
        // As a person types it: lower case, no dash, spaces.
        let typed = format!(" {} ", request.code.replace('-', "").to_lowercase());
        assert_eq!(
            answer(Some(&typed)).unwrap(),
            ("default".to_owned(), approvers::CLI_CODE.to_owned())
        );
        let paired = gate
            .pair_approved_as(
                "default",
                &Approver::HostCode,
                id,
                GatePeer::default(),
                Trust::UnsignedUser,
                Some(&a),
                false,
            )
            .unwrap();
        assert_eq!(paired.pin, Some(a.pin()));
        // Every later hello must run the pinned code.
        assert_eq!(gate.pinned(&paired.credential, Some(&a)), Ok(()));
        assert_eq!(
            gate.pinned(&paired.credential, Some(&code(0xb2))),
            Err(Some(a.pin()))
        );
        assert_eq!(gate.pinned(&paired.credential, None), Err(Some(a.pin())));
        let listed = &gate.devices()[0];
        assert_eq!(listed["pin"], json!(a.pin()), "{listed}");
        assert_eq!(listed["label"], "unsigned (weaker)", "{listed}");
        // The full hash is gate.json's alone: never the audit's.
        let full = a.hex();
        assert!(
            fs::read_to_string(gate.dir.join("gate.json"))
                .unwrap()
                .contains(&full)
        );
        let audit = fs::read_to_string(gate.dir.join(crate::gate_audit::FILE)).unwrap();
        assert!(
            audit.contains(&a.pin().short) && !audit.contains(&full),
            "{audit}"
        );
    }

    #[test]
    fn three_wrong_codes_end_the_request() {
        let gate = gate("pin-tries");
        let mut request = gate
            .request_as(
                "default",
                Some(1),
                None,
                Trust::UnsignedUser,
                Some(&code(1)),
                false,
                41,
            )
            .unwrap();
        let id = request.request_id.clone();
        let wrong = || {
            gate.answer_as(
                &id,
                true,
                false,
                &Approver::Host,
                Some("ZZZZ-ZZZZ"),
                Some(42),
                None,
            )
        };
        assert!(matches!(wrong(), Err(AnswerError::WrongCode(2))));
        assert!(matches!(wrong(), Err(AnswerError::WrongCode(1))));
        assert!(matches!(wrong(), Err(AnswerError::TooManyTries)));
        assert!(gate.requests(false).is_empty(), "the request ended");
        assert!(matches!(request.answer.try_recv(), Ok(Answer::Cancelled)));
        // Not even the right code answers it now.
        assert!(matches!(
            gate.answer_as(
                &id,
                true,
                false,
                &Approver::Host,
                Some(&request.code),
                Some(42),
                None
            ),
            Err(AnswerError::NoRequest)
        ));
    }

    #[test]
    fn a_changed_app_re_pairs_only_by_a_confirm_from_outside_it() {
        let gate = gate("pin-repair");
        let (a, b) = (code(0xa1), code(0xb2));
        let first = pinned_by_host(&gate, "laptop", &a, false);
        // The same code: its own credential rotates it, and the pin stays.
        let rotated = gate
            .pair_as(
                None,
                Some(&first.credential),
                None,
                GatePeer::default(),
                Trust::UnsignedUser,
                Some(&a),
            )
            .unwrap();
        assert_eq!(rotated.pin, Some(a.pin()));
        // A changed app: the old credential never moves the pin.
        assert!(matches!(
            gate.pair_as(
                None,
                Some(&rotated.credential),
                None,
                GatePeer::default(),
                Trust::UnsignedUser,
                Some(&b)
            ),
            Err(Refused::NeedsApproval { re_pair: true, .. })
        ));
        let request = gate
            .request_as(
                "laptop",
                Some(1),
                None,
                Trust::UnsignedUser,
                Some(&b),
                true,
                41,
            )
            .unwrap();
        assert_eq!(
            request.confirm,
            [GateConfirmBy::Host],
            "laptop alone is paired"
        );
        // Never its own device, nor its own connection.
        let own = approver(&gate, &rotated.credential);
        let id = &request.request_id;
        assert!(matches!(
            gate.answer_as(id, true, false, &own, None, Some(43), None),
            Err(AnswerError::SelfConfirm)
        ));
        assert!(matches!(
            gate.answer_as(
                id,
                true,
                false,
                &Approver::Host,
                Some(&request.code),
                Some(41),
                None
            ),
            Err(AnswerError::SelfConfirm)
        ));
        gate.answer_as(
            id,
            true,
            false,
            &Approver::Host,
            Some(&request.code),
            Some(42),
            None,
        )
        .unwrap();
        let again = gate
            .pair_approved_as(
                "laptop",
                &Approver::HostCode,
                id,
                GatePeer::default(),
                Trust::UnsignedUser,
                Some(&b),
                true,
            )
            .unwrap();
        assert_eq!(again.pin, Some(b.pin()));
        assert_eq!(gate.devices().len(), 1, "the same device, pinned anew");
        assert!(
            gate.device_of(&rotated.credential).is_none(),
            "its old credential is gone"
        );
        assert_eq!(gate.pinned(&again.credential, Some(&b)), Ok(()));
        // An undelivered reply puts the old credential and its pin back.
        gate.undo_undelivered("laptop", &again.sha256, again.replaced.as_ref());
        assert_eq!(gate.pinned(&rotated.credential, Some(&a)), Ok(()));
    }

    #[test]
    fn another_paired_device_confirms_a_pin_request_and_the_host_only_with_the_code() {
        let gate = gate("pin-device");
        let phone = gate.pair(Some("phone"), None, None).unwrap();
        let request = gate
            .request_as(
                "laptop",
                Some(1),
                None,
                Trust::UnsignedUser,
                Some(&code(7)),
                false,
                41,
            )
            .unwrap();
        assert_eq!(
            request.confirm,
            [GateConfirmBy::Device, GateConfirmBy::Host]
        );
        // The host, once a device is paired, answers a pin request with its code alone.
        assert!(matches!(
            gate.answer_as(
                &request.request_id,
                true,
                false,
                &Approver::Host,
                None,
                Some(42),
                None
            ),
            Err(AnswerError::CodeRequired)
        ));
        let by_phone = approver(&gate, &phone.credential);
        let (_, by) = gate
            .answer_as(
                &request.request_id,
                true,
                false,
                &by_phone,
                None,
                Some(43),
                None,
            )
            .unwrap();
        assert_eq!(by, "phone");
    }

    #[test]
    fn protected_and_signed_pairings_need_no_pin_and_a_pinless_unsigned_user_device_re_pairs() {
        let gate = gate("pin-none");
        // A protected install pairs on trust first, as before: no pin.
        let protected = gate
            .pair_as(
                None,
                None,
                None,
                GatePeer::default(),
                Trust::UnsignedProtected,
                None,
            )
            .unwrap();
        assert_eq!(protected.pin, None);
        // A device with no pin, now passing as unsigned_user: its pin is none, so its
        // hello fails, and it pairs again only by a confirm.
        assert_eq!(
            gate.pinned(&protected.credential, Some(&code(3))),
            Err(None)
        );
        assert!(matches!(
            gate.pair_as(
                None,
                Some(&protected.credential),
                None,
                GatePeer::default(),
                Trust::UnsignedUser,
                Some(&code(3))
            ),
            Err(Refused::NeedsApproval { re_pair: true, .. })
        ));
        // A protected device a paired device confirms is never pinned, whatever hash
        // came with it: its install's owner and mode suffice.
        let request = gate
            .request_as(
                "tablet",
                Some(1),
                None,
                Trust::UnsignedProtected,
                Some(&code(4)),
                false,
                41,
            )
            .unwrap();
        let by = approver(&gate, &protected.credential);
        gate.answer_as(&request.request_id, true, false, &by, None, Some(43), None)
            .unwrap();
        let tablet = gate
            .pair_approved_as(
                "tablet",
                &by,
                &request.request_id,
                GatePeer::default(),
                Trust::UnsignedProtected,
                Some(&code(4)),
                false,
            )
            .unwrap();
        assert_eq!(tablet.pin, None);
        assert!(gate.devices().iter().all(|d| d.get("pin").is_none()));
        // A pin request with no code to pin is refused at the mint.
        let request = gate
            .request_as("x", Some(1), None, Trust::UnsignedUser, None, false, 41)
            .unwrap();
        assert!(matches!(
            gate.pair_approved_as(
                "x",
                &Approver::HostCode,
                &request.request_id,
                GatePeer::default(),
                Trust::UnsignedUser,
                None,
                false
            ),
            Err(Refused::NotGate(_))
        ));
    }

    #[test]
    fn the_pinned_code_never_confirms_itself_through_another_device_or_process() {
        // The tester's B1 (#5632): a paired device's confirm of a pin request is refused
        // when (a) it comes from the asking process, or (b) that device's pin is the
        // request's: the code being pinned confirming itself.
        let gate = gate("pin-self");
        let a = code(0xa1);
        let laptop = pinned_by_host(&gate, "laptop", &a, false);
        // A protected device, which laptop approved: no pin.
        let phone = approved(&gate, &laptop.credential, "phone");
        let (by_laptop, by_phone) = (
            approver(&gate, &laptop.credential),
            approver(&gate, &phone.credential),
        );
        // `zed`, asked by pid 7 running the same code as laptop.
        let request = gate
            .request_as(
                "zed",
                Some(7),
                None,
                Trust::UnsignedUser,
                Some(&a),
                false,
                41,
            )
            .unwrap();
        let id = &request.request_id;
        // (b) Laptop runs the pinned code: from another process, still itself.
        assert!(matches!(
            gate.answer_as(id, true, false, &by_laptop, None, Some(43), Some(8)),
            Err(AnswerError::SelfConfirm)
        ));
        // (a) The asking process, as an unpinned device of its own.
        assert!(matches!(
            gate.answer_as(id, true, false, &by_phone, None, Some(44), Some(7)),
            Err(AnswerError::SelfConfirm)
        ));
        // A device not pinned to it, from another process, confirms it.
        let (_, by) = gate
            .answer_as(id, true, false, &by_phone, None, Some(44), Some(9))
            .unwrap();
        assert_eq!(by, "phone");
        // A device pinned to other code confirms a pin request too: it isn't the code
        // being pinned.
        let b = code(0xb2);
        let other = gate
            .request_as(
                "yak",
                Some(10),
                None,
                Trust::UnsignedUser,
                Some(&b),
                false,
                45,
            )
            .unwrap();
        let (_, by) = gate
            .answer_as(
                &other.request_id,
                true,
                false,
                &by_laptop,
                None,
                Some(46),
                Some(11),
            )
            .unwrap();
        assert_eq!(by, "laptop");
    }

    #[test]
    fn every_request_has_a_code_of_its_own() {
        // The tester's M12b (#5632): no constant code survives.
        let codes: std::collections::BTreeSet<String> =
            (0..500).map(|_| pairing_code().unwrap()).collect();
        assert_eq!(codes.len(), 500, "500 codes, none twice");
        for code in &codes {
            let (left, right) = code.split_once('-').unwrap();
            assert!(left.len() == 4 && right.len() == 4, "{code}");
            assert!(
                code.chars()
                    .filter(|c| *c != '-')
                    .all(|c| "0123456789ABCDEFGHJKMNPQRSTVWXYZ".contains(c)),
                "{code}"
            );
        }
        let gate = gate("pin-codes");
        let first = gate
            .request_as(
                "a",
                Some(1),
                None,
                Trust::UnsignedUser,
                Some(&code(1)),
                false,
                41,
            )
            .unwrap();
        let second = gate
            .request_as(
                "b",
                Some(2),
                None,
                Trust::UnsignedUser,
                Some(&code(2)),
                false,
                42,
            )
            .unwrap();
        assert_ne!(first.code, second.code);
        // One request's code never confirms another.
        assert!(matches!(
            gate.answer_as(
                &second.request_id,
                true,
                false,
                &Approver::Host,
                Some(&first.code),
                Some(43),
                None
            ),
            Err(AnswerError::WrongCode(2))
        ));
    }
}
