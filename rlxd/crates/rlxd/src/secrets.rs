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
use rlxd_proto::{Data, ErrorBody, SecretSet, brain_methods, codes, env_keys};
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

/// What rlxd knows of the names set: its record's, or that the record could not be read,
/// and why. A record it cannot read never reads as "none set" (#4969): the brain is asked.
enum Known {
    Names(BTreeSet<String>),
    Unreadable(String),
}

/// The secrets the app set, as rlxd knows them: their names, and the brain that keeps them.
pub struct Secrets {
    path: PathBuf,
    brain: Arc<Brain>,
    known: Mutex<Known>,
    /// One change at a time: the record, then the brain, or the brain, then the record.
    changing: tokio::sync::Mutex<()>,
}

impl Secrets {
    /// The secrets of `home`, as its record lists them, kept by `brain`. A record that is
    /// there but cannot be read (not JSON, a folder, unreadable) is known to be unreadable,
    /// and every use asks the brain which are set until one is written again.
    pub fn open(home: &Home, brain: Arc<Brain>) -> Arc<Self> {
        let path = home.rlxd_dir().join(FILE);
        let known = match std::fs::read(&path) {
            Ok(bytes) => match serde_json::from_slice::<Record>(&bytes) {
                Ok(record) => Known::Names(record.set.into_iter().collect()),
                Err(e) => Known::Unreadable(format!("{} is not a record: {e}", path.display())),
            },
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Known::Names(BTreeSet::new()),
            Err(e) => Known::Unreadable(format!("{} cannot be read: {e}", path.display())),
        };
        match &known {
            Known::Names(names) if !names.is_empty() => {
                let listed: Vec<&str> = names.iter().map(String::as_str).collect();
                info!("secrets: the app set {}", listed.join(", "));
            }
            Known::Names(_) => {}
            Known::Unreadable(why) => {
                warning!("secrets: {why}: the brain will be asked which are set");
            }
        }
        Arc::new(Self {
            path,
            brain,
            known: Mutex::new(known),
            changing: tokio::sync::Mutex::new(()),
        })
    }

    fn known(&self) -> MutexGuard<'_, Known> {
        self.known.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// The names set: the record's, or, when it cannot be read, those the brain holds of
    /// every provider secret (then written back, when that can be). `Unavailable` when the
    /// record cannot be read and the brain cannot say.
    async fn names(&self) -> Result<BTreeSet<String>, Unavailable> {
        let why = match &*self.known() {
            Known::Names(names) => return Ok(names.clone()),
            Known::Unreadable(why) => why.clone(),
        };
        let (names, _) = self
            .held(&provider_names())
            .await
            .map_err(|e| Unavailable {
                message: format!(
                    "which secrets are set is not known ({why}), and the brain could not say: {e}"
                ),
            })?;
        if self.save(&names).is_ok() {
            info!("secrets: the record of which are set is written again, from the brain");
            *self.known() = Known::Names(names.clone());
        }
        Ok(names)
    }

    /// Each of `names` the brain holds, and its value.
    async fn held(
        &self,
        names: &[String],
    ) -> Result<(BTreeSet<String>, BTreeMap<String, Secret>), String> {
        let reply = self
            .brain
            .call(
                brain_methods::SECRET_GET,
                params(json!({ "names": names })),
                ACCEPT,
                RUN,
            )
            .await
            .map_err(|e| why(&e))?;
        let values: BTreeMap<String, Secret> = match reply.get("values") {
            Some(Value::Object(values)) => values
                .iter()
                .filter(|(name, _)| names.contains(name))
                .filter_map(|(name, value)| {
                    Some((name.clone(), Secret::new(value.as_str()?.to_owned())))
                })
                .collect(),
            _ => BTreeMap::new(),
        };
        drop(reply);
        Ok((values.keys().cloned().collect(), values))
    }

    /// What `status`'s probe compares to know when to probe again: the names as known now,
    /// with no brain trip. It decides nothing: [`Secrets::for_child`] does.
    pub fn known_now(&self) -> Vec<String> {
        match &*self.known() {
            Known::Names(names) => names.iter().cloned().collect(),
            Known::Unreadable(_) => vec!["(unreadable)".to_owned()],
        }
    }

    /// `env.get`'s `secrets`: each name set, as `"set"`; `None` when none is.
    /// `Unavailable` when that is not known (the record unreadable, the brain down).
    pub async fn reported(&self) -> Result<Option<BTreeMap<String, SecretSet>>, Unavailable> {
        let names = self.names().await?;
        Ok((!names.is_empty()).then(|| {
            names
                .into_iter()
                .map(|name| (name, SecretSet::Set))
                .collect()
        }))
    }

    /// Keeps or forgets each of `secrets` (a name, and a value or `None`), one request each,
    /// failing closed: a secret kept is recorded FIRST, so the record never misses one the
    /// store holds (a record that cannot be written fails it, `internal`, as `env.json`'s
    /// does), and a secret forgotten is removed from the record only once the store has let
    /// it go. The first that fails stops it; those before it stand.
    pub async fn apply(&self, secrets: BTreeMap<String, Option<Secret>>) -> Result<(), ErrorBody> {
        let _one = self.changing.lock().await;
        for (name, value) in secrets {
            let names = self.names().await.map_err(|u| u.error())?;
            match value {
                Some(secret) => {
                    let mut with = names.clone();
                    with.insert(name.clone());
                    self.save(&with).map_err(|e| unwritten(&name, &e))?;
                    let kept = self
                        .brain
                        .call(
                            brain_methods::SECRET_SET,
                            params(json!({"name": name, "value": secret.as_str()})),
                            ACCEPT,
                            RUN,
                        )
                        .await;
                    drop(secret);
                    if let Err(e) = kept {
                        // Undone. Should that write fail too, the record names a secret the
                        // store lacks: every start then fails secret_unavailable, closed.
                        let _ = self.save(&names);
                        return Err(Unavailable {
                            message: format!("{name} could not be kept: {}", why(&e)),
                        }
                        .error());
                    }
                    *self.known() = Known::Names(with);
                    info!("secrets: {name} set");
                }
                None => {
                    if let Err(e) = self
                        .brain
                        .call(
                            brain_methods::SECRET_DELETE,
                            params(json!({ "name": name })),
                            ACCEPT,
                            RUN,
                        )
                        .await
                    {
                        return Err(Unavailable {
                            message: format!("{name} could not be removed: {}", why(&e)),
                        }
                        .error());
                    }
                    let mut without = names;
                    without.remove(&name);
                    // Not written: the record still names it, so every start fails
                    // secret_unavailable rather than run without knowing.
                    self.save(&without).map_err(|e| unwritten(&name, &e))?;
                    *self.known() = Known::Names(without);
                    info!("secrets: {name} removed");
                }
            }
        }
        Ok(())
    }

    /// The environment a Claude Code starting now gets of the secrets: each name set, and
    /// its value, which the brain has. None asked when none is known to be set. A name set
    /// that the brain lacks, a brain that cannot answer, or a record that cannot be read
    /// with a brain that cannot say: `Unavailable`, and the start never happens.
    pub async fn for_child(&self) -> Result<Vec<(OsString, OsString)>, Unavailable> {
        let unreadable = matches!(&*self.known(), Known::Unreadable(_));
        let names: Vec<String> = if unreadable {
            // The brain says which are set, and gives them, in one request.
            provider_names()
        } else {
            self.names().await?.into_iter().collect()
        };
        if names.is_empty() {
            return Ok(Vec::new());
        }
        let listed = names.join(", ");
        let (held, mut values) = self.held(&names).await.map_err(|e| Unavailable {
            message: format!("{listed} could not be had: {e}"),
        })?;
        let wanted: Vec<String> = if unreadable {
            if self.save(&held).is_ok() {
                *self.known() = Known::Names(held.clone());
            }
            held.into_iter().collect()
        } else {
            names
        };
        let mut env = Vec::with_capacity(wanted.len());
        for name in wanted {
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

    fn save(&self, names: &BTreeSet<String>) -> std::io::Result<()> {
        let record = Record {
            set: names.iter().cloned().collect(),
        };
        let text = serde_json::to_vec(&record).expect("a list of names prints");
        durable::write(&self.path, &text).inspect_err(|e| {
            warning!("secrets: {} was not written: {e}", self.path.display());
        })
    }
}

/// Every provider secret's name: the one table's (`rlxd_proto::env_keys::SECRETS`).
fn provider_names() -> Vec<String> {
    env_keys::SECRETS
        .iter()
        .filter(|(_, kind)| *kind == env_keys::SecretKind::Provider)
        .map(|(name, _)| (*name).to_owned())
        .collect()
}

/// `internal`: the record of which secrets are set could not be written, so nothing of
/// `name` changed (a change to keep), or it stays named (a change to forget).
fn unwritten(name: &str, error: &std::io::Error) -> ErrorBody {
    ErrorBody::new(
        codes::INTERNAL,
        format!("{name}: the record of which secrets are set could not be written: {error}"),
    )
    .expect("internal has a message")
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
