//! The `gate` topic and the gate's audit (handoff 0.11.0, 5.1, with the hub's ruling on
//! the new-device approval path, 2026-11-29).
//!
//! - **Who approves a new device.** Once a device is paired, only a paired device's app
//!   approves another (`gate.pair_answer`). The user on the host (`rlxd gate pair
//!   --request-id`, a `cli` or `tui` connection) approves only while no device is paired:
//!   the first device, and the first after `rlxd gate unpair --all`.
//! - **The `gate` topic** carries pairing requests as they come and go
//!   ([`types::PAIR_REQUESTED`], [`types::PAIR_ANSWERED`], [`types::PAIR_WITHDRAWN`],
//!   [`types::PAIR_EXPIRED`]), and every pairing and unpairing ([`types::PAIRED`],
//!   [`types::UNPAIRED`], [`types::PAIR_UNDONE`]), so a paired app can prompt without
//!   polling and sees each change. Only an app-role connection that holds the gate reads
//!   it: a `cli`, `tui` or `remote` subscriber never gets its events, and one that names
//!   the topic gets `not_gate`.
//! - **The audit.** Every pairing, answer and unpairing is also kept on disk, in
//!   `<home>/rlxd/gate-audit.jsonl` (0600, one [`GateAuditRecord`] a line), before its
//!   reply. Each names who approved it, `approved_by`: a paired device's name, or one of
//!   [`approvers`]. It never holds a credential, a credential's hash or the token.
//!   `gate.audit` ([`GateAuditParams`], [`GateAuditData`]) reads it, for a paired app
//!   only.
//! - **`gate.pair`'s reply** ([`GatePairData`]): the credential it mints for one device,
//!   and how that device paired ([`GateRoute`]).

use std::borrow::Cow;

use schemars::{JsonSchema, Schema, SchemaGenerator, json_schema};
use serde::{Deserialize, Deserializer, Serialize, Serializer, de};
use serde_json::{Value, json};

use crate::check::{self, Invalid, drop_null, present};
use crate::envelope::Data;

/// The longest device name, in characters, as rlxd keeps it.
pub const MAX_DEVICE: usize = 64;

/// The most records one `gate.audit` returns.
pub const MAX_AUDIT_LIMIT: u32 = 1000;

/// How many records a `gate.audit` without `limit` returns.
pub const DEFAULT_AUDIT_LIMIT: u32 = 100;

/// How a device was paired (5.1).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "lowercase")]
pub enum GateRoute {
    /// Over the local socket, from a peer that passed the identity check.
    Local,
    /// Inside an authenticated SSH session, as the host's user. Its connections' peer is
    /// sshd, so the credential alone would admit them. SSH pairing isn't built yet, so
    /// such a device is refused.
    Ssh,
}

impl GateRoute {
    /// The route as `gate.json` and the replies write it.
    pub fn name(self) -> &'static str {
        match self {
            Self::Local => "local",
            Self::Ssh => "ssh",
        }
    }
}

/// What a gate peer's identity check rests on (5.1; #57): the guarantee behind a pairing,
/// or behind an app connection's `hello`, from the strongest to the weakest.
///
/// rlx's app ships unsigned until it has an Apple Team ID and a Windows code-signing
/// certificate. Each is a build-time value of rlxd's: once set, the signature is required
/// and no peer passes unsigned.
#[derive(
    Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize, JsonSchema,
)]
#[serde(rename_all = "snake_case")]
pub enum GateTrust {
    /// Built without gate dev mode's check: a test build in gate dev mode, which runs no
    /// identity check. Never in a release build.
    Dev,
    /// Unsigned, installed where the user can write: the Windows per-user install, macOS's
    /// `/Applications/rlx.app`, the Linux AppImage. The check rests on the user id and the
    /// credential, at the app's path: a process of the same user that replaces the app's
    /// binary is not kept out.
    UnsignedUser,
    /// Unsigned, installed where only root or the administrators can write: the Windows
    /// per-machine install, the Linux `.deb` and `.rpm`. A process of the same user can't
    /// replace the binary.
    UnsignedProtected,
    /// Signed by rlx's app's publisher, as this rlxd was built to require.
    Signed,
}

/// Which build rlxd is (#57; `status`'s `gate_trust`): whether it was built with rlx's
/// app's signer, whose signature every gate peer then needs.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum GateBuildTrust {
    /// Built with rlx's app's signer: an Apple Team ID on macOS, a Windows publisher on
    /// Windows. A gate peer must be signed by it.
    Signed,
    /// Built without one, as while rlx's app ships unsigned: a gate peer passes on its
    /// install's path and permissions plus its credential ([`GateTrust`]'s unsigned
    /// levels). Linux builds are always this.
    Unsigned,
}

impl GateTrust {
    /// The level as the wire writes it.
    pub fn name(self) -> &'static str {
        match self {
            Self::Dev => "dev",
            Self::UnsignedUser => "unsigned_user",
            Self::UnsignedProtected => "unsigned_protected",
            Self::Signed => "signed",
        }
    }

    /// How `rlxd gate devices`, the audit's view and `status` name the level for a person.
    /// `unsigned_user` is "unsigned (weaker)", the owner's word (#57 part 3): it rests on
    /// the user id, the credential and the executable's pinned hash, not a signature.
    pub fn label(self) -> &'static str {
        match self {
            Self::Dev => "dev mode",
            Self::UnsignedUser => "unsigned (weaker)",
            Self::UnsignedProtected => "unsigned, protected install",
            Self::Signed => "signed",
        }
    }
}

/// What a pin's hash is (#57 part 3).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum GatePinKind {
    /// macOS: the kernel's code-directory hash of the running code.
    Cdhash,
    /// Windows and the Linux AppImage: the SHA-256 of the executable file the process
    /// runs, read through the pinned process.
    Sha256,
}

impl GatePinKind {
    /// The kind as the wire writes it.
    pub fn name(self) -> &'static str {
        match self {
            Self::Cdhash => "cdhash",
            Self::Sha256 => "sha256",
        }
    }
}

/// An `unsigned_user` device's pin as the wire shows it (#57 part 3): its kind and the
/// first [`GatePin::SHORT`] hex digits of its hash. The full hash is kept in gate.json
/// alone: no reply, event, audit record or log line carries it.
///
/// ```json
/// {"kind": "cdhash", "short": "3f9a0c1d2e4b"}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, JsonSchema)]
#[schemars(title = "GatePin")]
#[non_exhaustive]
pub struct GatePin {
    /// What the hash is.
    pub kind: GatePinKind,
    /// The hash's first 12 hex digits.
    #[schemars(regex(pattern = "^[0-9a-f]{12}$"))]
    pub short: String,
}

#[derive(Serialize, Deserialize)]
#[serde(remote = "GatePin")]
struct UncheckedPin {
    kind: GatePinKind,
    short: String,
}

impl GatePin {
    /// How many hex digits of the hash the wire shows.
    pub const SHORT: usize = 12;

    /// A pin of `kind` whose hash begins with `short`.
    pub fn new(kind: GatePinKind, short: impl Into<String>) -> Result<Self, Invalid> {
        let pin = Self {
            kind,
            short: short.into(),
        };
        pin.validate()?;
        Ok(pin)
    }

    /// Whether this pin keeps every rule of its schema.
    pub fn validate(&self) -> Result<(), Invalid> {
        let hex = |b: u8| matches!(b, b'0'..=b'9' | b'a'..=b'f');
        if self.short.len() == Self::SHORT && self.short.bytes().all(hex) {
            return Ok(());
        }
        Err(Invalid::new("short", "is not 12 lowercase hex digits"))
    }
}

/// Whether `gate.pair` paired, or waits for a confirm.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum GatePairStatus {
    /// Paired: the reply carries the credential.
    Paired,
    /// Waiting for a confirm from outside the asking app: `gate.pair_wait` collects it.
    Pending,
}

/// Who may confirm a pairing that waits.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum GateConfirmBy {
    /// rlx's app on another paired device, by `gate.pair_answer`.
    Device,
    /// The user on the host, by `rlxd gate approve <request_id>` in a terminal, typing the
    /// request's code.
    Host,
}

/// `gate.pair`'s reply when it paired, and `gate.pair_wait`'s: `{status: "paired",
/// gate_credential, device, route, trust, pin?}`, the credential just minted for
/// `device`. It is shown this once: present it as `hello`'s `gate_credential`, and as
/// `gate.pair`'s to pair the device again.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[schemars(title = "GatePairData")]
#[non_exhaustive]
pub struct GatePairData {
    /// `paired`.
    #[schemars(extend("const" = "paired"))]
    pub status: GatePairStatus,
    /// The new credential. Any credential the device had before is refused from now on.
    #[schemars(length(min = 1))]
    pub gate_credential: String,
    /// The device it is for, as rlxd keeps its name: NFKC, trimmed, 1 to 64 characters.
    #[schemars(length(min = 1, max = 64))]
    pub device: String,
    /// How the device paired: over the socket, always `local`.
    pub route: GateRoute,
    /// What the peer check that let it pair rests on.
    pub trust: GateTrust,
    /// For `unsigned_user`, the executable's pinned hash: every later `hello` must match
    /// it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null)]
    pub pin: Option<GatePin>,
}

impl GatePairData {
    /// `gate_credential`, minted for `device`, which paired by `route`, its peer passing
    /// as `trust`.
    pub fn new(
        gate_credential: impl Into<String>,
        device: impl Into<String>,
        route: GateRoute,
        trust: GateTrust,
    ) -> Self {
        Self {
            status: GatePairStatus::Paired,
            gate_credential: gate_credential.into(),
            device: device.into(),
            route,
            trust,
            pin: None,
        }
    }

    /// This reply, with the device's pin.
    #[must_use]
    pub fn with_pin(mut self, pin: Option<GatePin>) -> Self {
        self.pin = pin;
        self
    }
}

/// `gate.pair`'s reply when the pairing waits for a confirm from outside the asking app
/// (#57 part 3): every new device once one is paired, and an `unsigned_user` app's first
/// pairing and re-pairing after its executable changed. Keep the connection open and call
/// `gate.pair_wait {request_id}` on it: it returns [`GatePairData`] once confirmed. Show
/// `code`: the user types it at `rlxd gate approve`. It is valid for this request alone,
/// once, until `expires_at`, and three wrong tries end the request.
///
/// ```json
/// {"status": "pending", "request_id": "3f9a0c1d2e4b5a69", "code": "7KQ2-M9XA",
///  "expires_at": "2026-11-30T12:02:00.000Z", "device": "Sam MacBook",
///  "trust": "unsigned_user", "pin": {"kind": "cdhash", "short": "3f9a0c1d2e4b"},
///  "re_pair": false, "confirm": ["host"]}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[schemars(title = "GatePairPending")]
#[non_exhaustive]
pub struct GatePairPending {
    /// `pending`.
    #[schemars(extend("const" = "pending"))]
    pub status: GatePairStatus,
    /// The request, for `gate.pair_wait` and the confirm.
    #[schemars(regex(pattern = "^[0-9a-f]{16}$"))]
    pub request_id: String,
    /// The request's code, 8 characters of Crockford base32 as `XXXX-XXXX`.
    #[schemars(regex(pattern = "^[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}$"))]
    pub code: String,
    /// When the request ends unconfirmed.
    #[schemars(extend("format" = "date-time"))]
    pub expires_at: String,
    /// The device, as rlxd keeps its name.
    #[schemars(length(min = 1, max = 64))]
    pub device: String,
    /// What the asking app's peer check rests on now.
    pub trust: GateTrust,
    /// For `unsigned_user`, the hash a confirm pins.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null)]
    pub pin: Option<GatePin>,
    /// Whether a paired device pairs again (its executable changed, or it had no pin).
    pub re_pair: bool,
    /// Who may confirm it.
    #[schemars(length(min = 1))]
    pub confirm: Vec<GateConfirmBy>,
}

impl GatePairPending {
    /// Request `request_id` for `device`, whose peer check rests on `trust` (pinning
    /// `pin`), with `code`, until `expires_at`, which `confirm` may confirm; `re_pair` for
    /// a paired device pairing again.
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        request_id: impl Into<String>,
        code: impl Into<String>,
        expires_at: impl Into<String>,
        device: impl Into<String>,
        trust: GateTrust,
        pin: Option<GatePin>,
        re_pair: bool,
        confirm: Vec<GateConfirmBy>,
    ) -> Self {
        Self {
            status: GatePairStatus::Pending,
            request_id: request_id.into(),
            code: code.into(),
            expires_at: expires_at.into(),
            device: device.into(),
            trust,
            pin,
            re_pair,
            confirm,
        }
    }
}

/// `gate.pair`'s reply, either shape: what `gate-pair-reply.json` holds.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(untagged)]
#[schemars(title = "GatePairReply")]
pub enum GatePairReply {
    /// Paired: the credential.
    Paired(GatePairData),
    /// Waiting for a confirm.
    Pending(GatePairPending),
}

/// Why `not_gate` refused, in a word a client can act on (#57 part 3): `detail.reason`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum NotGateReason {
    /// The app is not the one that paired: its executable's hash isn't the device's pin,
    /// or the device has none. Pair again (`gate.pair` with its credential), confirmed
    /// outside the app.
    AppChanged,
    /// This rlxd was built to require a signed app, and the peer isn't: no unsigned
    /// pairing, and no hash pin, exists in such a build.
    SignatureRequired,
    /// A confirm from the request's own device or connection.
    SelfConfirm,
    /// The user on the host answered a request that needs its code without one.
    CodeRequired,
    /// The code was wrong: `tries_left` more before the request ends.
    WrongCode,
    /// `gate.pair_wait` on a connection that didn't ask.
    NotTheRequester,
    /// The request was denied.
    Denied,
    /// No confirm came before the request's expiry.
    Expired,
    /// Three wrong codes ended the request.
    TooManyTries,
}

/// `not_gate`'s detail when it names a reason (#57 part 3).
///
/// ```json
/// {"reason": "app_changed", "device": "Sam MacBook",
///  "pinned": {"kind": "cdhash", "short": "3f9a0c1d2e4b"},
///  "now": {"kind": "cdhash", "short": "a01b2c3d4e5f"}}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[schemars(title = "NotGateDetail")]
#[non_exhaustive]
pub struct NotGateDetail {
    /// Why.
    pub reason: NotGateReason,
    /// The device it is about.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null, length(min = 1, max = 64))]
    pub device: Option<String>,
    /// For `app_changed`: the device's pin, absent when it paired before rlxd pinned.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null)]
    pub pinned: Option<GatePin>,
    /// For `app_changed`: the connecting app's hash.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null)]
    pub now: Option<GatePin>,
    /// For `wrong_code`: the tries left.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null, range(min = 1))]
    pub tries_left: Option<u32>,
}

impl NotGateDetail {
    /// `reason`, about nothing more.
    pub fn new(reason: NotGateReason) -> Self {
        Self {
            reason,
            device: None,
            pinned: None,
            now: None,
            tries_left: None,
        }
    }

    /// This detail, about `device`.
    #[must_use]
    pub fn of_device(mut self, device: impl Into<String>) -> Self {
        self.device = Some(device.into());
        self
    }

    /// This detail, with the device's pin and the connecting app's.
    #[must_use]
    pub fn with_pins(mut self, pinned: Option<GatePin>, now: Option<GatePin>) -> Self {
        self.pinned = pinned;
        self.now = now;
        self
    }

    /// This detail, with the tries left.
    #[must_use]
    pub fn with_tries_left(mut self, tries_left: u32) -> Self {
        self.tries_left = Some(tries_left);
        self
    }
}

impl From<NotGateDetail> for Data {
    fn from(detail: NotGateDetail) -> Self {
        match serde_json::to_value(&detail) {
            Ok(Value::Object(data)) => data,
            _ => Data::new(),
        }
    }
}

impl From<NotGateDetail> for crate::envelope::Detail {
    fn from(detail: NotGateDetail) -> Self {
        Self::Object(detail.into())
    }
}

/// The types of the `gate` topic. A client must also accept types not listed here.
pub mod types {
    /// [`GatePairRequested`](crate::GatePairRequested): a new device asks to pair, and
    /// waits for a paired app to answer.
    pub const PAIR_REQUESTED: &str = "gate.pair_requested";
    /// [`GatePairAnswered`](crate::GatePairAnswered): a request was approved or denied.
    pub const PAIR_ANSWERED: &str = "gate.pair_answered";
    /// [`GatePairEnded`](crate::GatePairEnded): the asking client left, or rlxd stopped,
    /// before an answer came.
    pub const PAIR_WITHDRAWN: &str = "gate.pair_withdrawn";
    /// [`GatePairEnded`](crate::GatePairEnded): no answer came in time.
    pub const PAIR_EXPIRED: &str = "gate.pair_expired";
    /// [`GatePairEnded`](crate::GatePairEnded): three wrong codes ended the request (#57
    /// part 3).
    pub const PAIR_CANCELLED: &str = "gate.pair_cancelled";
    /// [`GatePaired`](crate::GatePaired): a device got a new credential.
    pub const PAIRED: &str = "gate.paired";
    /// [`GateUnpaired`](crate::GateUnpaired): the user unpaired devices.
    pub const UNPAIRED: &str = "gate.unpaired";
    /// [`GatePairUndone`](crate::GatePairUndone): a pairing's reply never reached its
    /// client, so rlxd undid it.
    pub const PAIR_UNDONE: &str = "gate.pair_undone";

    /// The types the audit keeps: the pairings, answers and unpairings, not the requests.
    pub const AUDITED: &[&str] = &[PAIRED, PAIR_ANSWERED, UNPAIRED, PAIR_UNDONE];
}

/// What `approved_by` says when no paired device approved. No device may take one of
/// these names, nor one that looks like it.
pub mod approvers {
    /// The user on the host, trusting the first use: a pairing while no device is
    /// paired, in a home that never had one.
    pub const CLI_TOFU: &str = "cli-tofu";
    /// The user on the host, after a reset: `rlxd gate unpair --all` itself, and a
    /// pairing while no device is paired, once one had been.
    pub const CLI_RESET: &str = "cli-reset";
    /// The user on the host, unpairing one device.
    pub const CLI: &str = "cli";
    /// The user on the host, confirming a pairing with its code at `rlxd gate approve`
    /// (#57 part 3): an `unsigned_user` app's pin, at any time.
    pub const CLI_CODE: &str = "cli-code";

    /// Every name above.
    pub const ALL: &[&str] = &[CLI_TOFU, CLI_RESET, CLI, CLI_CODE];
}

/// The process that asked to pair, as the socket's peer check saw it.
///
/// ```json
/// {"pid": 4242, "image": "/Applications/rlx.app/Contents/MacOS/rlx"}
/// ```
#[derive(Clone, Debug, Default, PartialEq, Eq, JsonSchema)]
#[schemars(title = "GatePeer")]
#[non_exhaustive]
pub struct GatePeer {
    /// Its pid, when the OS gave one.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null, range(min = 1, max = 2_147_483_647))]
    pub pid: Option<u32>,
    /// Its binary's path, when rlxd could read it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null, length(min = 1))]
    pub image: Option<String>,
}

#[derive(Serialize, Deserialize)]
#[serde(remote = "GatePeer")]
struct UncheckedPeer {
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    pid: Option<u32>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    image: Option<String>,
}

impl GatePeer {
    /// The peer `pid`, running `image`.
    pub fn new(pid: Option<u32>, image: Option<String>) -> Result<Self, Invalid> {
        let peer = Self { pid, image };
        peer.validate()?;
        Ok(peer)
    }

    /// This peer, when anything of it is known.
    pub fn known(self) -> Option<Self> {
        (self.pid.is_some() || self.image.is_some()).then_some(self)
    }

    /// Whether this peer keeps every rule of its schema.
    pub fn validate(&self) -> Result<(), Invalid> {
        if let Some(pid) = self.pid {
            check::pid("pid", pid)?;
        }
        if let Some(image) = &self.image {
            check::non_empty("image", image)?;
        }
        Ok(())
    }
}

/// `gate.pair_requested`'s data: a new device asks to pair, and waits until
/// `expires_at` for a paired app to answer it with `gate.pair_answer`.
///
/// ```json
/// {"request_id": "3f9a0c1d2e4b5a69", "device": "Sam's phone", "route": "local",
///  "peer": {"pid": 4242, "image": "/Applications/rlx.app/Contents/MacOS/rlx"},
///  "revoked": false, "requested_at": "2026-11-29T12:00:00.000Z",
///  "expires_at": "2026-11-29T12:02:00.000Z"}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, JsonSchema)]
#[schemars(title = "GatePairRequested")]
#[non_exhaustive]
pub struct GatePairRequested {
    /// The request's id, for `gate.pair_answer`.
    #[schemars(regex(pattern = "^[0-9a-f]{16}$"))]
    pub request_id: String,
    /// The name the new device asks for.
    #[schemars(length(min = 1, max = 64))]
    pub device: String,
    /// How it pairs: `local`.
    #[schemars(regex(pattern = "^(local|ssh)$"))]
    pub route: String,
    /// The process that asked.
    pub peer: GatePeer,
    /// Whether the user unpaired a device of that name: approving it needs `force`.
    pub revoked: bool,
    /// When it asked.
    #[schemars(extend("format" = "date-time"))]
    pub requested_at: String,
    /// When it stops waiting.
    #[schemars(extend("format" = "date-time"))]
    pub expires_at: String,
    /// What the asking app's peer check rests on (#57 part 3).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null)]
    pub trust: Option<GateTrust>,
    /// For `unsigned_user`, the hash a confirm pins: show its short form in the confirm.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null)]
    pub pin: Option<GatePin>,
    /// Whether a paired device pairs again: its executable changed, or it had no pin.
    #[serde(default)]
    pub re_pair: bool,
}

#[derive(Serialize, Deserialize)]
#[serde(remote = "GatePairRequested")]
struct UncheckedRequested {
    request_id: String,
    device: String,
    route: String,
    peer: GatePeer,
    revoked: bool,
    requested_at: String,
    expires_at: String,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    trust: Option<GateTrust>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    pin: Option<GatePin>,
    #[serde(default)]
    re_pair: bool,
}

impl GatePairRequested {
    /// Request `request_id` of the new `device`, by `peer`, from `requested_at` until
    /// `expires_at`, over `route`.
    pub fn new(
        request_id: impl Into<String>,
        device: impl Into<String>,
        route: impl Into<String>,
        peer: GatePeer,
        revoked: bool,
        requested_at: impl Into<String>,
        expires_at: impl Into<String>,
    ) -> Result<Self, Invalid> {
        let requested = Self {
            request_id: request_id.into(),
            device: device.into(),
            route: route.into(),
            peer,
            revoked,
            requested_at: requested_at.into(),
            expires_at: expires_at.into(),
            trust: None,
            pin: None,
            re_pair: false,
        };
        requested.validate()?;
        Ok(requested)
    }

    /// This request, from an app whose peer check rests on `trust`, which a confirm pins
    /// at `pin`; `re_pair` for a paired device pairing again.
    #[must_use]
    pub fn with_confirm(mut self, trust: GateTrust, pin: Option<GatePin>, re_pair: bool) -> Self {
        self.trust = Some(trust);
        self.pin = pin;
        self.re_pair = re_pair;
        self
    }

    /// Whether this request keeps every rule of its schema.
    pub fn validate(&self) -> Result<(), Invalid> {
        check_request_id("request_id", &self.request_id)?;
        check_device("device", &self.device)?;
        check_route("route", &self.route)?;
        self.peer.validate().map_err(|e| e.within("peer"))?;
        check::date_time("requested_at", &self.requested_at)?;
        check::date_time("expires_at", &self.expires_at)?;
        if let Some(pin) = &self.pin {
            pin.validate().map_err(|e| e.within("pin"))?;
        }
        Ok(())
    }
}

/// `gate.pair_answered`'s data: request `request_id` was approved or denied, by
/// `approved_by`, the device whose app answered, or the user on the host (one of the
/// `approvers`) while no device was paired. An approved device still has to pass the peer
/// check again before it gets its credential, which `gate.paired` then says.
///
/// ```json
/// {"request_id": "3f9a0c1d2e4b5a69", "device": "Sam's phone", "approved": true,
///  "approved_by": "Sam MacBook",
///  "peer": {"pid": 4242, "image": "/Applications/rlx.app/Contents/MacOS/rlx"}}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, JsonSchema)]
#[schemars(title = "GatePairAnswered")]
#[non_exhaustive]
pub struct GatePairAnswered {
    /// The request.
    #[schemars(regex(pattern = "^[0-9a-f]{16}$"))]
    pub request_id: String,
    /// The name the new device asked for.
    #[schemars(length(min = 1, max = 64))]
    pub device: String,
    /// Approved, or denied.
    pub approved: bool,
    /// Who answered: a paired device's name, or `cli-tofu` or `cli-reset`.
    #[schemars(length(min = 1, max = 64))]
    pub approved_by: String,
    /// The process that asked, as the peer check saw it, when the OS gave anything of it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null)]
    pub peer: Option<GatePeer>,
}

#[derive(Serialize, Deserialize)]
#[serde(remote = "GatePairAnswered")]
struct UncheckedAnswered {
    request_id: String,
    device: String,
    approved: bool,
    approved_by: String,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    peer: Option<GatePeer>,
}

impl GatePairAnswered {
    /// Request `request_id` for `device`, `approved` or not, by `approved_by`.
    pub fn new(
        request_id: impl Into<String>,
        device: impl Into<String>,
        approved: bool,
        approved_by: impl Into<String>,
    ) -> Result<Self, Invalid> {
        let answered = Self {
            request_id: request_id.into(),
            device: device.into(),
            approved,
            approved_by: approved_by.into(),
            peer: None,
        };
        answered.validate()?;
        Ok(answered)
    }

    /// This answer, naming the process that asked, when anything of it is known.
    #[must_use]
    pub fn with_peer(mut self, peer: GatePeer) -> Self {
        self.peer = peer.known();
        self
    }

    /// Whether this answer keeps every rule of its schema.
    pub fn validate(&self) -> Result<(), Invalid> {
        check_request_id("request_id", &self.request_id)?;
        check_device("device", &self.device)?;
        check_device("approved_by", &self.approved_by)?;
        if let Some(peer) = &self.peer {
            peer.validate().map_err(|e| e.within("peer"))?;
        }
        Ok(())
    }
}

/// `gate.pair_withdrawn`'s and `gate.pair_expired`'s data: request `request_id` stopped
/// waiting with no answer, and nothing was paired.
///
/// ```json
/// {"request_id": "3f9a0c1d2e4b5a69", "device": "Sam's phone"}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, JsonSchema)]
#[schemars(title = "GatePairEnded")]
#[non_exhaustive]
pub struct GatePairEnded {
    /// The request.
    #[schemars(regex(pattern = "^[0-9a-f]{16}$"))]
    pub request_id: String,
    /// The name the new device asked for.
    #[schemars(length(min = 1, max = 64))]
    pub device: String,
}

#[derive(Serialize, Deserialize)]
#[serde(remote = "GatePairEnded")]
struct UncheckedEnded {
    request_id: String,
    device: String,
}

impl GatePairEnded {
    /// Request `request_id`, for `device`, ended unanswered.
    pub fn new(request_id: impl Into<String>, device: impl Into<String>) -> Result<Self, Invalid> {
        let ended = Self {
            request_id: request_id.into(),
            device: device.into(),
        };
        ended.validate()?;
        Ok(ended)
    }

    /// Whether this end keeps every rule of its schema.
    pub fn validate(&self) -> Result<(), Invalid> {
        check_request_id("request_id", &self.request_id)?;
        check_device("device", &self.device)
    }
}

/// `gate.paired`'s data: `device` got a new credential, approved by `approved_by`. For a
/// new device, that is the paired device whose app approved it (its request is
/// `request_id`), or, while no device was paired, the user on the host: `cli-tofu` the
/// first time, `cli-reset` after an unpair left none. A device that re-paired itself,
/// with its current credential, is its own approver (`re_paired`), and its old
/// credential's connections were dropped. `trust` is what the peer check that let it pair
/// rests on ([`GateTrust`]).
///
/// ```json
/// {"device": "Sam's phone", "route": "local", "approved_by": "Sam MacBook",
///  "re_paired": false, "trust": "unsigned_user", "request_id": "3f9a0c1d2e4b5a69",
///  "peer": {"pid": 4242, "image": "/Applications/rlx.app/Contents/MacOS/rlxapp"}}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, JsonSchema)]
#[schemars(title = "GatePaired")]
#[non_exhaustive]
pub struct GatePaired {
    /// The device.
    #[schemars(length(min = 1, max = 64))]
    pub device: String,
    /// How it paired: `local`.
    #[schemars(regex(pattern = "^(local|ssh)$"))]
    pub route: String,
    /// Who approved it: a paired device's name, or `cli-tofu` or `cli-reset`.
    #[schemars(length(min = 1, max = 64))]
    pub approved_by: String,
    /// Whether the device replaced its own credential.
    pub re_paired: bool,
    /// What the peer check that let it pair rests on.
    pub trust: GateTrust,
    /// The request a paired app or the user approved, for a new device that asked.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null, regex(pattern = "^[0-9a-f]{16}$"))]
    pub request_id: Option<String>,
    /// The process that paired, as the peer check saw it, when the OS gave anything of it:
    /// its pid and binary, never its credential.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null)]
    pub peer: Option<GatePeer>,
    /// For `unsigned_user`, the executable's pinned hash (#57 part 3).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null)]
    pub pin: Option<GatePin>,
}

#[derive(Serialize, Deserialize)]
#[serde(remote = "GatePaired")]
struct UncheckedPaired {
    device: String,
    route: String,
    approved_by: String,
    re_paired: bool,
    trust: GateTrust,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    request_id: Option<String>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    peer: Option<GatePeer>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    pin: Option<GatePin>,
}

impl GatePaired {
    /// `device`, paired over `route`, approved by `approved_by`, its peer passing as
    /// `trust`; `re_paired` when it replaced its own credential.
    pub fn new(
        device: impl Into<String>,
        route: impl Into<String>,
        approved_by: impl Into<String>,
        re_paired: bool,
        trust: GateTrust,
    ) -> Result<Self, Invalid> {
        let paired = Self {
            device: device.into(),
            route: route.into(),
            approved_by: approved_by.into(),
            re_paired,
            trust,
            request_id: None,
            peer: None,
            pin: None,
        };
        paired.validate()?;
        Ok(paired)
    }

    /// This pairing, pinned at `pin`.
    #[must_use]
    pub fn with_pin(mut self, pin: Option<GatePin>) -> Self {
        self.pin = pin;
        self
    }

    /// This pairing, naming the process that paired, when anything of it is known.
    #[must_use]
    pub fn with_peer(mut self, peer: GatePeer) -> Self {
        self.peer = peer.known();
        self
    }

    /// This pairing, of the request `request_id`.
    pub fn with_request(mut self, request_id: Option<String>) -> Result<Self, Invalid> {
        self.request_id = request_id;
        self.validate()?;
        Ok(self)
    }

    /// Whether this pairing keeps every rule of its schema.
    pub fn validate(&self) -> Result<(), Invalid> {
        check_device("device", &self.device)?;
        check_route("route", &self.route)?;
        check_device("approved_by", &self.approved_by)?;
        if let Some(request_id) = &self.request_id {
            check_request_id("request_id", request_id)?;
        }
        if let Some(peer) = &self.peer {
            peer.validate().map_err(|e| e.within("peer"))?;
        }
        if let Some(pin) = &self.pin {
            pin.validate().map_err(|e| e.within("pin"))?;
        }
        Ok(())
    }
}

/// `gate.unpaired`'s data: the user unpaired `devices`, and rlxd dropped their `dropped`
/// app connections. `all` is `rlxd gate unpair --all` (or `rlxd gate unpair` with no
/// device), the reset, by `cli-reset`; one device by name is by `cli`. Every app
/// connection still holding the gate gets it, the ones dropped by it included, before
/// they are dropped.
///
/// ```json
/// {"devices": ["Sam's phone"], "all": false, "approved_by": "cli", "dropped": 1}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, JsonSchema)]
#[schemars(title = "GateUnpaired")]
#[non_exhaustive]
pub struct GateUnpaired {
    /// The devices unpaired, which may be none.
    #[schemars(inner(length(min = 1, max = 64)))]
    pub devices: Vec<String>,
    /// Whether every device was unpaired.
    pub all: bool,
    /// Who unpaired them: `cli-reset` for every device, `cli` for one.
    #[schemars(length(min = 1, max = 64))]
    pub approved_by: String,
    /// The app connections dropped.
    pub dropped: u64,
}

#[derive(Serialize, Deserialize)]
#[serde(remote = "GateUnpaired")]
struct UncheckedUnpaired {
    devices: Vec<String>,
    all: bool,
    approved_by: String,
    dropped: u64,
}

impl GateUnpaired {
    /// `devices` unpaired (`all` of them, or not) by `approved_by`, dropping `dropped`
    /// connections.
    pub fn new(
        devices: Vec<String>,
        all: bool,
        approved_by: impl Into<String>,
        dropped: u64,
    ) -> Result<Self, Invalid> {
        let unpaired = Self {
            devices,
            all,
            approved_by: approved_by.into(),
            dropped,
        };
        unpaired.validate()?;
        Ok(unpaired)
    }

    /// Whether this unpairing keeps every rule of its schema.
    pub fn validate(&self) -> Result<(), Invalid> {
        for (index, device) in self.devices.iter().enumerate() {
            check_device(&format!("devices.{index}"), device)?;
        }
        check_device("approved_by", &self.approved_by)
    }
}

/// `gate.pair_undone`'s data: `device`'s new credential never reached its client, so
/// rlxd undid the pairing. A new device is unpaired again; a device that re-paired itself
/// (`re_paired`) keeps its previous credential.
///
/// ```json
/// {"device": "Sam's phone", "re_paired": false}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, JsonSchema)]
#[schemars(title = "GatePairUndone")]
#[non_exhaustive]
pub struct GatePairUndone {
    /// The device.
    #[schemars(length(min = 1, max = 64))]
    pub device: String,
    /// Whether it was a re-pairing, whose previous credential is back.
    pub re_paired: bool,
}

#[derive(Serialize, Deserialize)]
#[serde(remote = "GatePairUndone")]
struct UncheckedUndone {
    device: String,
    re_paired: bool,
}

impl GatePairUndone {
    /// `device`'s pairing undone; `re_paired` when it was a re-pairing.
    pub fn new(device: impl Into<String>, re_paired: bool) -> Result<Self, Invalid> {
        let undone = Self {
            device: device.into(),
            re_paired,
        };
        undone.validate()?;
        Ok(undone)
    }

    /// Whether this undo keeps every rule of its schema.
    pub fn validate(&self) -> Result<(), Invalid> {
        check_device("device", &self.device)
    }
}

/// One record of the gate's audit, `<home>/rlxd/gate-audit.jsonl`: one of the `gate`
/// topic's pairings, answers and unpairings (`types::AUDITED`), with when it happened.
/// Its `data` is that event's.
///
/// ```json
/// {"time": "2026-11-29T12:00:05.000Z", "type": "gate.paired",
///  "data": {"device": "Sam's phone", "route": "local", "approved_by": "Sam MacBook",
///           "re_paired": false, "request_id": "3f9a0c1d2e4b5a69"}}
/// ```
#[derive(Clone, Debug, PartialEq)]
#[non_exhaustive]
pub struct GateAuditRecord {
    /// When it happened: RFC 3339, in UTC, to the millisecond.
    pub time: String,
    /// What happened: `gate.paired`, `gate.pair_answered`, `gate.unpaired` or
    /// `gate.pair_undone`.
    pub r#type: String,
    /// The event's data.
    pub data: Data,
}

#[derive(Serialize, Deserialize)]
#[serde(remote = "GateAuditRecord")]
struct UncheckedRecord {
    time: String,
    r#type: String,
    data: Data,
}

impl GateAuditRecord {
    /// A record of `type`, whose data is `data`, at `time`.
    pub fn new(
        time: impl Into<String>,
        r#type: impl Into<String>,
        data: Data,
    ) -> Result<Self, Invalid> {
        let record = Self {
            time: time.into(),
            r#type: r#type.into(),
            data,
        };
        record.validate()?;
        Ok(record)
    }

    /// Whether this record keeps every rule of its schema: its time, an audited type, and
    /// that type's data.
    pub fn validate(&self) -> Result<(), Invalid> {
        check::date_time("time", &self.time)?;
        let data = Value::Object(self.data.clone());
        let checked = match self.r#type.as_str() {
            types::PAIRED => GatePaired::deserialize(data).map(drop),
            types::PAIR_ANSWERED => GatePairAnswered::deserialize(data).map(drop),
            types::UNPAIRED => GateUnpaired::deserialize(data).map(drop),
            types::PAIR_UNDONE => GatePairUndone::deserialize(data).map(drop),
            other => {
                return Err(Invalid::new(
                    "type",
                    format!("{other:?} is not one the audit keeps"),
                ));
            }
        };
        checked.map_err(|e| Invalid::new("data", e.to_string()))
    }
}

impl JsonSchema for GateAuditRecord {
    fn schema_name() -> Cow<'static, str> {
        Cow::Borrowed("GateAuditRecord")
    }

    fn json_schema(generator: &mut SchemaGenerator) -> Schema {
        let typed = typed_data(generator, types::AUDITED);
        json_schema!({
            "description": "One record of the gate's audit: one of the gate topic's \
                            pairings, answers and unpairings, with when it happened. Its \
                            data is that event's.",
            "type": "object",
            "properties": {
                "time": {
                    "description": "When it happened: RFC 3339, in UTC, to the millisecond.",
                    "type": "string",
                    "format": "date-time",
                },
                "type": {
                    "description": "What happened.",
                    "enum": types::AUDITED,
                },
                "data": {"type": "object"},
            },
            "required": ["time", "type", "data"],
            "allOf": typed,
        })
    }
}

/// `gate.audit`'s params: how many of the latest records to read.
///
/// ```json
/// {"limit": 20}
/// ```
#[derive(Clone, Debug, PartialEq, Eq, JsonSchema)]
#[schemars(title = "GateAuditParams")]
#[non_exhaustive]
pub struct GateAuditParams {
    /// At most this many records, the latest: 100 when absent, at most 1000.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null, range(min = 1, max = 1000))]
    pub limit: Option<u32>,
}

#[derive(Serialize, Deserialize)]
#[serde(remote = "GateAuditParams")]
struct UncheckedAuditParams {
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    limit: Option<u32>,
}

impl GateAuditParams {
    /// The latest `limit` records, or the default number.
    pub fn new(limit: Option<u32>) -> Result<Self, Invalid> {
        let params = Self { limit };
        params.validate()?;
        Ok(params)
    }

    /// How many records to read.
    pub fn limit(&self) -> u32 {
        self.limit.unwrap_or(DEFAULT_AUDIT_LIMIT)
    }

    /// Whether these params keep every rule of their schema.
    pub fn validate(&self) -> Result<(), Invalid> {
        if let Some(limit) = self.limit {
            check::at_least("limit", u64::from(limit), 1)?;
            check::at_most("limit", u64::from(limit), u64::from(MAX_AUDIT_LIMIT))?;
        }
        Ok(())
    }
}

/// `gate.audit`'s reply: the gate's latest audit records, oldest first. A record the file
/// holds but that can't be read, as a line a crash cut short, is left out and counted in
/// `unreadable`.
///
/// ```json
/// {"records": [{"time": "2026-11-29T12:00:05.000Z", "type": "gate.unpaired",
///               "data": {"devices": ["Sam's phone"], "all": false,
///                        "approved_by": "cli", "dropped": 1}}],
///  "unreadable": 0}
/// ```
#[derive(Clone, Debug, PartialEq, JsonSchema)]
#[schemars(title = "GateAuditData")]
#[non_exhaustive]
pub struct GateAuditData {
    /// The records, oldest first.
    pub records: Vec<GateAuditRecord>,
    /// How many lines of the file could not be read as records.
    pub unreadable: u64,
}

#[derive(Serialize, Deserialize)]
#[serde(remote = "GateAuditData")]
struct UncheckedAuditData {
    records: Vec<GateAuditRecord>,
    unreadable: u64,
}

impl GateAuditData {
    /// `records`, with `unreadable` lines left out.
    pub fn new(records: Vec<GateAuditRecord>, unreadable: u64) -> Self {
        Self {
            records,
            unreadable,
        }
    }

    /// Whether this reply keeps every rule of its schema.
    pub fn validate(&self) -> Result<(), Invalid> {
        for (index, record) in self.records.iter().enumerate() {
            record
                .validate()
                .map_err(|e| e.within(&format!("records.{index}")))?;
        }
        Ok(())
    }
}

/// One event of the `gate` topic: an event (event.json) whose data, for each gate type,
/// carries that type's fields.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct GateEvent(pub Value);

impl JsonSchema for GateEvent {
    fn schema_name() -> Cow<'static, str> {
        Cow::Borrowed("GateEvent")
    }

    fn json_schema(generator: &mut SchemaGenerator) -> Schema {
        let mut rules = vec![Value::from(generator.subschema_for::<crate::Event>())];
        rules.extend(typed_data(
            generator,
            &[
                types::PAIR_REQUESTED,
                types::PAIR_ANSWERED,
                types::PAIR_WITHDRAWN,
                types::PAIR_EXPIRED,
                types::PAIR_CANCELLED,
                types::PAIRED,
                types::UNPAIRED,
                types::PAIR_UNDONE,
            ],
        ));
        json_schema!({
            "description": "One event of the gate topic, which only an app-role connection \
                            holding the gate reads: an event (event.json) whose data, for \
                            each gate type, carries that type's fields.",
            "allOf": rules,
        })
    }
}

/// For each type of `types`, a rule that its `data` has that type's schema.
fn typed_data(generator: &mut SchemaGenerator, of: &[&str]) -> Vec<Value> {
    of.iter()
        .map(|&r#type| {
            let data = match r#type {
                types::PAIR_REQUESTED => generator.subschema_for::<GatePairRequested>(),
                types::PAIR_ANSWERED => generator.subschema_for::<GatePairAnswered>(),
                types::PAIR_WITHDRAWN | types::PAIR_EXPIRED | types::PAIR_CANCELLED => {
                    generator.subschema_for::<GatePairEnded>()
                }
                types::PAIRED => generator.subschema_for::<GatePaired>(),
                types::UNPAIRED => generator.subschema_for::<GateUnpaired>(),
                types::PAIR_UNDONE => generator.subschema_for::<GatePairUndone>(),
                other => unreachable!("{other} is a gate type"),
            };
            json!({
                "if": {"properties": {"type": {"const": r#type}}, "required": ["type"]},
                "then": {"properties": {"data": data}},
            })
        })
        .collect()
}

/// A device name's shape, as the events carry it: 1 to 64 characters. Which names rlxd
/// takes is rlxd's to say.
fn check_device(field: &str, device: &str) -> Result<(), Invalid> {
    check::non_empty(field, device)?;
    let count = device.chars().count();
    if count > MAX_DEVICE {
        return Err(Invalid::new(
            field,
            format!("has {count} characters, more than {MAX_DEVICE}"),
        ));
    }
    Ok(())
}

/// A request id's shape: 16 lowercase hex digits.
fn check_request_id(field: &str, id: &str) -> Result<(), Invalid> {
    if id.len() == 16 && id.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')) {
        return Ok(());
    }
    Err(Invalid::new(field, "is not 16 lowercase hex digits"))
}

fn check_route(field: &str, route: &str) -> Result<(), Invalid> {
    if matches!(route, "local" | "ssh") {
        return Ok(());
    }
    Err(Invalid::new(
        field,
        format!("{route:?} is not a route, local or ssh"),
    ))
}

macro_rules! checked_serde {
    ($type:ident, $unchecked:ident) => {
        impl Serialize for $type {
            fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
                self.validate().map_err(serde::ser::Error::custom)?;
                $unchecked::serialize(self, serializer)
            }
        }

        /// Reads an object only, as the schema does.
        impl<'de> Deserialize<'de> for $type {
            fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
                let object = Data::deserialize(deserializer)?;
                let value =
                    $unchecked::deserialize(Value::Object(object)).map_err(de::Error::custom)?;
                value.validate().map_err(de::Error::custom)?;
                Ok(value)
            }
        }
    };
}

checked_serde!(GatePeer, UncheckedPeer);
checked_serde!(GatePin, UncheckedPin);
checked_serde!(GatePairRequested, UncheckedRequested);
checked_serde!(GatePairAnswered, UncheckedAnswered);
checked_serde!(GatePairEnded, UncheckedEnded);
checked_serde!(GatePaired, UncheckedPaired);
checked_serde!(GateUnpaired, UncheckedUnpaired);
checked_serde!(GatePairUndone, UncheckedUndone);
checked_serde!(GateAuditRecord, UncheckedRecord);
checked_serde!(GateAuditParams, UncheckedAuditParams);
checked_serde!(GateAuditData, UncheckedAuditData);

#[cfg(test)]
mod tests {
    use super::*;

    fn data(value: Value) -> Data {
        match value {
            Value::Object(data) => data,
            other => panic!("not an object: {other}"),
        }
    }

    #[test]
    fn each_type_round_trips_and_refuses_what_its_schema_does() {
        let peer = GatePeer::new(Some(42), Some("/x/rlx".into())).unwrap();
        let requested = GatePairRequested::new(
            "0123456789abcdef",
            "phone",
            "local",
            peer,
            false,
            "2026-11-29T12:00:00.000Z",
            "2026-11-29T12:02:00.000Z",
        )
        .unwrap();
        let text = serde_json::to_string(&requested).unwrap();
        assert_eq!(
            serde_json::from_str::<GatePairRequested>(&text).unwrap(),
            requested
        );
        assert!(GatePairEnded::new("0123", "phone").is_err(), "a short id");
        let trust = GateTrust::UnsignedUser;
        assert!(GatePaired::new("phone", "wifi", "x", false, trust).is_err());
        assert!(GatePaired::new("", "local", "x", false, trust).is_err());
        assert!(GatePaired::new("x".repeat(65), "local", "x", false, trust).is_err());
        assert!(GatePeer::new(Some(0), None).is_err());
        let unpaired = GateUnpaired::new(vec!["a".into()], false, approvers::CLI, 1).unwrap();
        let text = serde_json::to_string(&unpaired).unwrap();
        assert!(serde_json::from_str::<GateUnpaired>(&text).is_ok());
        assert!(
            serde_json::from_str::<GatePaired>(
                r#"{"device":"a","route":"local","approved_by":"b","re_paired":false,"trust":"signed","request_id":null}"#
            )
            .is_err(),
            "null is not absent"
        );
    }

    #[test]
    fn an_audit_record_holds_an_audited_type_and_that_types_data() {
        let paired = GatePaired::new(
            "phone",
            "local",
            approvers::CLI_TOFU,
            false,
            GateTrust::UnsignedProtected,
        )
        .unwrap();
        let record = GateAuditRecord::new(
            "2026-11-29T12:00:00.000Z",
            types::PAIRED,
            data(serde_json::to_value(&paired).unwrap()),
        )
        .unwrap();
        let text = serde_json::to_string(&record).unwrap();
        assert_eq!(
            serde_json::from_str::<GateAuditRecord>(&text).unwrap(),
            record
        );
        let requested = data(json!({"request_id": "0123456789abcdef", "device": "phone"}));
        assert!(
            GateAuditRecord::new("2026-11-29T12:00:00.000Z", types::PAIR_EXPIRED, requested)
                .is_err(),
            "requests are not audited"
        );
        assert!(
            GateAuditRecord::new(
                "2026-11-29T12:00:00.000Z",
                types::PAIRED,
                data(json!({"device": "phone"}))
            )
            .is_err(),
            "the data must be the type's"
        );
        assert!(GateAuditParams::new(Some(0)).is_err());
        assert!(GateAuditParams::new(Some(1001)).is_err());
        assert_eq!(GateAuditParams::new(None).unwrap().limit(), 100);
    }
}
