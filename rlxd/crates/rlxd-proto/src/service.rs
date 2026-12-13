//! The rlx service under rlxd (#19, SP1; handoff addendum 7.1): what `status.service`
//! says, and the lines rlxd and the service's child, `rlx service run --under-rlxd`,
//! speak on its stdin and stdout.
//!
//! rlxd runs the service only when asked: `rlxd serve --service`, or
//! [`methods::SERVICE_START`](crate::methods::SERVICE_START) on a running rlxd. It then
//! starts the child, keeps it running (the brain's backoff), and starts the tray process
//! the child asks for. rlx and rlxd ship together, so the lines below are one release's:
//! a line either side cannot read is logged and passed over.
//!
//! - **The child says** ([`ServiceOutput`]), one JSON object a line on its stdout:
//!   `{"hello": {"pid", "rlx_version"}}` once its parts run; `{"tray": {"argv", "env"}}`
//!   to start the tray as `argv` in exactly `env`, or `{"tray": null}` to stop it; and
//!   `{"ended": "<why>"}` before it ends on purpose (asked to quit, or refused to start),
//!   after which rlxd does not start it again until it is asked to.
//! - **rlxd says** ([`ServiceInput`]), on the child's stdin: `{"tray_started": {"pid"}}`,
//!   `{"tray_ended": {"code", "said"}}` and `{"tray_failed": {"message"}}`. Its stdin
//!   ending says rlxd stops or died: the child stops as a quit request stops it.

use std::collections::BTreeMap;

use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

use crate::check::{drop_null, present};
use crate::envelope::ErrorBody;

/// `status.service`: the rlx service rlxd runs, when asked.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[non_exhaustive]
pub struct Service {
    /// Whether rlxd was asked to run it (`rlxd serve --service`, `service.start`), and was
    /// not since told it ended on purpose.
    pub wanted: bool,
    /// The child's process id, `rlx service run --under-rlxd`, while one runs: from 1 to
    /// 2147483647 (2^31 - 1), as rlxd's.
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    #[schemars(transform = drop_null, range(min = 1, max = 2147483647))]
    pub pid: Option<u32>,
    /// How many times rlxd started it again after it ended: 0 for the first.
    pub restarts: u64,
    /// Why none runs now, or why the last one ended: `service_not_found`,
    /// `service_start_failed`, `service_exited`, `service_ended` (on purpose: `message`
    /// says why) or `service_unsupported` (native Windows). Absent while one runs. A
    /// client ignores codes it does not know.
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    #[schemars(transform = drop_null)]
    pub error: Option<ErrorBody>,
    /// While rlxd waits to start it again: how long that wait is, in milliseconds, which
    /// doubles with each start that fails, up to 30 s.
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    #[schemars(transform = drop_null)]
    pub backoff_ms: Option<u64>,
    /// The tray process's id, while rlxd runs one for the service.
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    #[schemars(transform = drop_null, range(min = 1, max = 2147483647))]
    pub tray_pid: Option<u32>,
    /// Whether the OS started this rlxd at login, as the rlx service (`rlxd serve
    /// --at-login`, #19 SP2). Absent when it did not.
    #[serde(default, skip_serializing_if = "is_false")]
    pub at_login: bool,
}

fn is_false(value: &bool) -> bool {
    !value
}

/// `status.autostart` (handoff addendum 7.2, #19 SP2): start at login, as rlx says it.
/// `choice` is `config.toml`'s `[service] start_at_login`, the one store, `null` while none
/// was made (which means on); `registered`, whether this home's login item is in place and
/// the OS starts it. rlxd's settings hold no such key.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[non_exhaustive]
pub struct Autostart {
    /// The person's choice: `true`, `false`, or `null` while none was made.
    pub choice: Option<bool>,
    /// Whether this home's login item is registered, the OS starting it.
    pub registered: bool,
}

impl Autostart {
    /// Start at login as `choice` and `registered` say it.
    pub fn new(choice: Option<bool>, registered: bool) -> Self {
        Self { choice, registered }
    }
}

/// The codes of [`Service::error`].
pub mod codes {
    /// No `rlx` to run the service with was found (or `RLXD_RLX_BIN` names no program).
    pub const SERVICE_NOT_FOUND: &str = "service_not_found";
    /// The child could not be started at all.
    pub const SERVICE_START_FAILED: &str = "service_start_failed";
    /// The child exited, or was killed, and rlxd starts it again after `backoff_ms`.
    pub const SERVICE_EXITED: &str = "service_exited";
    /// The child ended on purpose, saying why: asked to quit, or refused to start.
    pub const SERVICE_ENDED: &str = "service_ended";
    /// The service does not run on this OS (native Windows in this release).
    pub const SERVICE_UNSUPPORTED: &str = "service_unsupported";
    /// `rlxd autostart on|off`, or `autostart.refresh`, could not do what it was asked:
    /// the message is rlx's own (#19, SP2).
    pub const AUTOSTART_FAILED: &str = "autostart_failed";
}

/// The tray the child asks rlxd to start: `argv`, run in exactly `env`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct TrayCommand {
    /// The program and its arguments.
    pub argv: Vec<String>,
    /// Its whole environment.
    pub env: BTreeMap<String, String>,
}

/// A line the child writes on its stdout.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ServiceOutput {
    /// Its parts run.
    Hello {
        /// Its process id, as it sees it.
        pid: u32,
        /// Its rlx's version.
        rlx_version: String,
    },
    /// Start this tray (stopping one that runs first), or with `null` stop it.
    Tray(Option<TrayCommand>),
    /// It ends on purpose, and why: rlxd does not start it again until asked to.
    Ended(String),
    /// Start at login as it stands now, for `status.autostart` (#19, SP2).
    Autostart(Autostart),
}

/// A line rlxd writes on the child's stdin.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ServiceInput {
    /// The tray it asked for runs.
    TrayStarted {
        /// Its process id.
        pid: u32,
    },
    /// The tray ended.
    TrayEnded {
        /// Its exit code, when it exited with one.
        code: Option<i32>,
        /// How it ended, such as `exit status: 1`.
        said: String,
    },
    /// The tray could not be started.
    TrayFailed {
        /// Why.
        message: String,
    },
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn the_lines_are_one_object_named_by_what_they_say() {
        let hello: ServiceOutput =
            serde_json::from_value(json!({"hello": {"pid": 7, "rlx_version": "0.11.0"}})).unwrap();
        assert_eq!(
            hello,
            ServiceOutput::Hello {
                pid: 7,
                rlx_version: "0.11.0".into()
            }
        );
        let stop: ServiceOutput = serde_json::from_value(json!({"tray": null})).unwrap();
        assert_eq!(stop, ServiceOutput::Tray(None));
        let start: ServiceOutput =
            serde_json::from_value(json!({"tray": {"argv": ["py", "-m", "t"], "env": {"A": "1"}}}))
                .unwrap();
        assert!(matches!(start, ServiceOutput::Tray(Some(ref tray)) if tray.argv.len() == 3));
        let ended: ServiceOutput = serde_json::from_value(json!({"ended": "asked"})).unwrap();
        assert_eq!(ended, ServiceOutput::Ended("asked".into()));
        let said = serde_json::to_value(ServiceInput::TrayEnded {
            code: Some(4),
            said: "exit status: 4".into(),
        })
        .unwrap();
        assert_eq!(
            said,
            json!({"tray_ended": {"code": 4, "said": "exit status: 4"}})
        );
    }
}
