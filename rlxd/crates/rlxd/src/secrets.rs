//! Claude Code's provider secrets (#52, hub #4532): `ANTHROPIC_API_KEY` and the rest of the
//! one table's provider names (`rlxd_proto::env_keys::SECRETS`), which the app sets through
//! `env.set`. rlxd keeps none of them: it hands each value straight to the brain, which
//! keeps it in the system's credential store (rlx's `core.secret_store`: the macOS
//! Keychain, the Secret Service, Credential Manager), and asks the brain for them at each
//! Claude Code's start. rlxd never touches a keyring, so handoff 4.3 holds.
//!
//! - **What rlxd keeps** is the names the app set, in `<home>/rlxd/secrets-set.json`
//!   (0600, written whole): never a value. `env.get` answers from it, with no brain trip
//!   ([`Secrets::reported`]); a secret deleted outside rlx surfaces as
//!   `secret_unavailable` at the next start.
//! - **Setting** ([`Secrets::apply`]): `secret.set {name, value}`, or `secret.delete
//!   {name}` for a `null` or empty value, one request each. The name is recorded once the
//!   brain has kept it, and forgotten once the brain has deleted it.
//! - **At a Claude Code's start** ([`Secrets::for_child`]): with no name recorded, nothing
//!   to ask. Else one `secret.get {names}`, and the values go only into that child's
//!   environment. A brain that is down, a store that is locked, or a name it no longer
//!   holds is `secret_unavailable` ([`Unavailable`]), and the start never happens: Claude
//!   Code never runs without the secret.
//! - **Who gets them**: a run's attempts, `connectors.call`, the connectors' reads
//!   (identity, discovery, the one-turn probe), a connector's login and `status`'s probe.
//!   Never an ordinary PTY, and never the brain.
//!
//! A value in rlxd is a [`Secret`]: no `Debug`, `Display` or `Serialize`, and its bytes are
//! zeroed when it is dropped. What cannot be zeroed: the JSON line that carries it to or
//! from the brain (serde's buffers and the pipe's), the copies the OS and `std::process`
//! make of a child's environment, and the child's own memory.

use std::collections::{BTreeMap, BTreeSet};
use std::ffi::OsString;
use std::path::PathBuf;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use rlxd_client::Home;
use rlxd_proto::{Data, ErrorBody, SecretSet, brain_methods, codes};
use serde_json::{Value, json};

use crate::brain::{Brain, CallError};
use crate::durable;
use crate::log::{info, warning};

/// The record of the names the app set, under `<home>/rlxd/`.
const FILE: &str = "secrets-set.json";

/// How long the brain may take to accept a secret's request, and to answer it: its store
/// waits at most 10 s for the system's.
const ACCEPT: Duration = Duration::from_secs(5);
const RUN: Duration = Duration::from_secs(20);

/// A secret's value, as rlxd holds it: shown nowhere, and zeroed when dropped.
pub struct Secret(Vec<u8>);

impl Secret {
    /// `value`, taken over.
    pub fn new(value: String) -> Self {
        Self(value.into_bytes())
    }

    /// The value, for the one place it goes.
    fn as_str(&self) -> &str {
        std::str::from_utf8(&self.0).unwrap_or_default()
    }
}

impl Drop for Secret {
    fn drop(&mut self) {
        self.0.fill(0);
        // Seen as read, so the zeroing is not optimised away.
        std::hint::black_box(&self.0);
    }
}

/// Why a start could not have its secrets: the message names the secret and why, never a
/// value.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Unavailable {
    /// Said to the user.
    pub message: String,
}

impl Unavailable {
    /// `secret_unavailable`, as an error body.
    pub fn error(&self) -> ErrorBody {
        ErrorBody::new(codes::SECRET_UNAVAILABLE, &self.message)
            .expect("secret_unavailable has a message")
            .with_hint(
                "rlxd asks the brain for the secrets the app set at each Claude Code's start, \
                 and never starts one without them. Is the brain running, and the system's \
                 credential store unlocked? Set the secret again, or remove it, through the app.",
            )
    }
}

/// The secrets the app set, as rlxd knows them: their names, and the brain that keeps them.
pub struct Secrets {
    path: PathBuf,
    brain: Arc<Brain>,
    names: Mutex<BTreeSet<String>>,
}

impl Secrets {
    /// The secrets of `home`, as its record lists them, kept by `brain`.
    pub fn open(home: &Home, brain: Arc<Brain>) -> Arc<Self> {
        let path = home.rlxd_dir().join(FILE);
        let names = match std::fs::read(&path) {
            Ok(bytes) => match serde_json::from_slice::<Record>(&bytes) {
                Ok(record) => record.set.into_iter().collect(),
                Err(e) => {
                    warning!(
                        "secrets: {} could not be read ({e}): no secret is known to be set",
                        path.display()
                    );
                    BTreeSet::new()
                }
            },
            Err(_) => BTreeSet::new(),
        };
        if !names.is_empty() {
            let listed: Vec<&str> = names.iter().map(String::as_str).collect();
            info!("secrets: the app set {}", listed.join(", "));
        }
        Arc::new(Self {
            path,
            brain,
            names: Mutex::new(names),
        })
    }

    fn names(&self) -> MutexGuard<'_, BTreeSet<String>> {
        self.names.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// `env.get`'s `secrets`: each name set, as `"set"`; `None` when none is.
    pub fn reported(&self) -> Option<BTreeMap<String, SecretSet>> {
        let names = self.names();
        (!names.is_empty()).then(|| {
            names
                .iter()
                .map(|name| (name.clone(), SecretSet::Set))
                .collect()
        })
    }

    /// Keeps or forgets each of `secrets` (a name, and a value or `None`), through the
    /// brain, one request each, and records the names. The first that fails stops it, as
    /// `secret_unavailable`; those before it stand, and are recorded.
    pub async fn apply(&self, secrets: BTreeMap<String, Option<Secret>>) -> Result<(), ErrorBody> {
        for (name, value) in secrets {
            let (method, params) = match &value {
                Some(secret) => (
                    brain_methods::SECRET_SET,
                    params(json!({"name": name, "value": secret.as_str()})),
                ),
                None => (brain_methods::SECRET_DELETE, params(json!({"name": name}))),
            };
            drop(value);
            if let Err(e) = self.brain.call(method, params, ACCEPT, RUN).await {
                let doing = if method == brain_methods::SECRET_SET {
                    "kept"
                } else {
                    "removed"
                };
                return Err(Unavailable {
                    message: format!("{name} could not be {doing}: {}", why(&e)),
                }
                .error());
            }
            let mut names = self.names();
            if method == brain_methods::SECRET_SET {
                names.insert(name.clone());
            } else {
                names.remove(&name);
            }
            self.save(&names);
            info!(
                "secrets: {name} {}",
                if method == brain_methods::SECRET_SET {
                    "set"
                } else {
                    "removed"
                }
            );
        }
        Ok(())
    }

    /// The environment a Claude Code starting now gets of the secrets: each name set, and
    /// its value, which the brain has. None asked when none is set.
    pub async fn for_child(&self) -> Result<Vec<(OsString, OsString)>, Unavailable> {
        let names: Vec<String> = self.names().iter().cloned().collect();
        if names.is_empty() {
            return Ok(Vec::new());
        }
        let listed = names.join(", ");
        let reply = self
            .brain
            .call(
                brain_methods::SECRET_GET,
                params(json!({ "names": names })),
                ACCEPT,
                RUN,
            )
            .await
            .map_err(|e| Unavailable {
                message: format!("{listed} could not be had: {}", why(&e)),
            })?;
        let mut values: BTreeMap<String, Secret> = match reply.get("values") {
            Some(Value::Object(values)) => values
                .iter()
                .filter_map(|(name, value)| {
                    Some((name.clone(), Secret::new(value.as_str()?.to_owned())))
                })
                .collect(),
            _ => BTreeMap::new(),
        };
        drop(reply);
        let mut env = Vec::with_capacity(names.len());
        for name in names {
            let Some(secret) = values.remove(&name) else {
                return Err(Unavailable {
                    message: format!(
                        "{name} is set, but the system's credential store no longer holds it"
                    ),
                });
            };
            env.push((OsString::from(&name), OsString::from(secret.as_str())));
        }
        Ok(env)
    }

    fn save(&self, names: &BTreeSet<String>) {
        let record = Record {
            set: names.iter().cloned().collect(),
        };
        let text = serde_json::to_vec(&record).expect("a list of names prints");
        if let Err(e) = durable::write(&self.path, &text) {
            warning!("secrets: {} was not written: {e}", self.path.display());
        }
    }
}

/// `<home>/rlxd/secrets-set.json`: the names, never a value.
#[derive(serde::Serialize, serde::Deserialize)]
struct Record {
    set: Vec<String>,
}

fn params(value: Value) -> Data {
    match value {
        Value::Object(data) => data,
        _ => Data::new(),
    }
}

/// Why a brain call failed, as the user is told: the brain's own reason, which never holds
/// a value.
fn why(error: &CallError) -> String {
    match error {
        CallError::NotDelivered(body) | CallError::Failed(body) => body.message.clone(),
        CallError::TimedOut => "the brain did not answer in time".to_owned(),
    }
}
