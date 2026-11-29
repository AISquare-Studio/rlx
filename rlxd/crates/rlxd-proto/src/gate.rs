//! The gate's pairing (handoff 0.10.3, 5.1): `gate.pair`'s reply, the credential it mints
//! for one device, and how that device paired.

use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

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

/// `gate.pair`'s reply: `{gate_credential, device, route}`, the credential just minted for
/// `device`. It is shown this once: present it as `hello`'s `gate_credential`, and as
/// `gate.pair`'s to pair the device again.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[schemars(title = "GatePairData")]
#[non_exhaustive]
pub struct GatePairData {
    /// The new credential. Any credential the device had before is refused from now on.
    #[schemars(length(min = 1))]
    pub gate_credential: String,
    /// The device it is for, as rlxd keeps its name: NFKC, trimmed, 1 to 64 characters.
    #[schemars(length(min = 1, max = 64))]
    pub device: String,
    /// How the device paired: over the socket, always `local`.
    pub route: GateRoute,
}

impl GatePairData {
    /// `gate_credential`, minted for `device`, which paired by `route`.
    pub fn new(
        gate_credential: impl Into<String>,
        device: impl Into<String>,
        route: GateRoute,
    ) -> Self {
        Self {
            gate_credential: gate_credential.into(),
            device: device.into(),
            route,
        }
    }
}
