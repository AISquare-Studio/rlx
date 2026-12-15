//! The app's environment for Claude Code (handoff 0.11.0, 4.3): `PATH`,
//! `CLAUDE_CONFIG_DIR` and `CLAUDE_SECURESTORAGE_CONFIG_DIR`, which the app reads once from
//! a login shell and hands to rlxd, which passes them raw to the brain and to every Claude
//! Code it starts. They decide which `claude` a gated run starts and where it reads its
//! settings, so only the gate holder sets them. So do Claude Code's selectors
//! ([`keys::SELECTORS`], hub #4527): its provider, endpoint, regions and models, none a
//! secret. A child gets nothing of rlxd's own environment but an allowlist, so these come
//! only from here. Claude Code's provider secrets ([`keys::SECRETS`]) are set here too,
//! but never kept with the values: rlxd hands each straight to the brain, which keeps it
//! in the system's credential store (#52), and `env.get` says only that it is set. A
//! subscription login's token is refused, always (`subscription_login`).
//!
//! - `env.set {<key>: <value>, …}` → [`EnvValues`], every value now: only on an app-role
//!   connection that holds the gate, else `not_gate`. A key it doesn't name keeps its
//!   value, and an empty value removes the key.
//! - `env.get` → [`EnvValues`], with the secrets set ([`EnvValues::secrets`]): every
//!   client but `remote`, which gets `role_not_allowed`.
//! - `hello {…, env}`: as `env.set`, in the hello that takes the app role; any other
//!   hello with `env` is refused with `not_gate`.
//!
//! Any key but [`keys::ALL`] and the secrets is refused with `bad_env_key`, and a login's
//! token with `subscription_login`, and so is the whole request: nothing changes
//! ([`EnvValues::from_object`]). A value is a string of at most
//! [`MAX_VALUE`] bytes with no NUL, kept as it was sent: a relative path stays relative.

use std::collections::BTreeMap;

use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::Data;
use crate::check::drop_null;

/// The keys the app may set: nothing else.
pub mod keys {
    /// The app's login-shell `PATH`, on which rlxd finds `claude`.
    pub const PATH: &str = "PATH";
    /// Where Claude Code keeps its settings and sign-in.
    pub const CLAUDE_CONFIG_DIR: &str = "CLAUDE_CONFIG_DIR";
    /// Where Claude Code's secure storage keeps its config.
    pub const CLAUDE_SECURESTORAGE_CONFIG_DIR: &str = "CLAUDE_SECURESTORAGE_CONFIG_DIR";

    // Claude Code's selectors (hub #4527): which provider, endpoint, region and models it
    // takes. None is a secret: each may be kept in `env.json`. Every name is Claude Code's
    // own, from its documentation (code.claude.com/docs/en/env-vars and model-config).
    /// Claude Code on Amazon Bedrock.
    pub const CLAUDE_CODE_USE_BEDROCK: &str = "CLAUDE_CODE_USE_BEDROCK";
    /// Claude Code on Google Cloud's Vertex AI (Agent Platform).
    pub const CLAUDE_CODE_USE_VERTEX: &str = "CLAUDE_CODE_USE_VERTEX";
    /// The API endpoint, through a proxy or gateway.
    pub const ANTHROPIC_BASE_URL: &str = "ANTHROPIC_BASE_URL";
    /// The model setting to use.
    pub const ANTHROPIC_MODEL: &str = "ANTHROPIC_MODEL";
    /// The model new sessions start on.
    pub const ANTHROPIC_DEFAULT_MODEL: &str = "ANTHROPIC_DEFAULT_MODEL";
    /// The model `opus` resolves to.
    pub const ANTHROPIC_DEFAULT_OPUS_MODEL: &str = "ANTHROPIC_DEFAULT_OPUS_MODEL";
    /// The model `sonnet` resolves to.
    pub const ANTHROPIC_DEFAULT_SONNET_MODEL: &str = "ANTHROPIC_DEFAULT_SONNET_MODEL";
    /// The model `haiku` resolves to, for background work too.
    pub const ANTHROPIC_DEFAULT_HAIKU_MODEL: &str = "ANTHROPIC_DEFAULT_HAIKU_MODEL";
    /// The model `fable` resolves to.
    pub const ANTHROPIC_DEFAULT_FABLE_MODEL: &str = "ANTHROPIC_DEFAULT_FABLE_MODEL";
    /// The Haiku-class model for background tasks (deprecated by Claude Code for `ANTHROPIC_DEFAULT_HAIKU_MODEL`).
    pub const ANTHROPIC_SMALL_FAST_MODEL: &str = "ANTHROPIC_SMALL_FAST_MODEL";
    /// The Haiku-class model's AWS region on Bedrock.
    pub const ANTHROPIC_SMALL_FAST_MODEL_AWS_REGION: &str = "ANTHROPIC_SMALL_FAST_MODEL_AWS_REGION";
    /// A model to add to the `/model` picker.
    pub const ANTHROPIC_CUSTOM_MODEL_OPTION: &str = "ANTHROPIC_CUSTOM_MODEL_OPTION";
    /// The model for subagents and teammates given none.
    pub const CLAUDE_CODE_SUBAGENT_MODEL: &str = "CLAUDE_CODE_SUBAGENT_MODEL";
    /// The model for auto mode's classifier.
    pub const CLAUDE_CODE_AUTO_MODE_MODEL: &str = "CLAUDE_CODE_AUTO_MODE_MODEL";
    /// The AWS region, for Bedrock.
    pub const AWS_REGION: &str = "AWS_REGION";
    /// The AWS profile, for Bedrock.
    pub const AWS_PROFILE: &str = "AWS_PROFILE";
    /// The Google Cloud region, for Vertex AI.
    pub const CLOUD_ML_REGION: &str = "CLOUD_ML_REGION";
    /// The Google Cloud project, for Vertex AI.
    pub const ANTHROPIC_VERTEX_PROJECT_ID: &str = "ANTHROPIC_VERTEX_PROJECT_ID";
    /// The path of a Google Cloud credentials file, for Vertex AI (a path, not the secret).
    pub const GOOGLE_APPLICATION_CREDENTIALS: &str = "GOOGLE_APPLICATION_CREDENTIALS";

    /// Claude Code's selectors above, the app's to set: none a secret.
    pub const SELECTORS: &[&str] = &[
        CLAUDE_CODE_USE_BEDROCK,
        CLAUDE_CODE_USE_VERTEX,
        ANTHROPIC_BASE_URL,
        ANTHROPIC_MODEL,
        ANTHROPIC_DEFAULT_MODEL,
        ANTHROPIC_DEFAULT_OPUS_MODEL,
        ANTHROPIC_DEFAULT_SONNET_MODEL,
        ANTHROPIC_DEFAULT_HAIKU_MODEL,
        ANTHROPIC_DEFAULT_FABLE_MODEL,
        ANTHROPIC_SMALL_FAST_MODEL,
        ANTHROPIC_SMALL_FAST_MODEL_AWS_REGION,
        ANTHROPIC_CUSTOM_MODEL_OPTION,
        CLAUDE_CODE_SUBAGENT_MODEL,
        CLAUDE_CODE_AUTO_MODE_MODEL,
        AWS_REGION,
        AWS_PROFILE,
        CLOUD_ML_REGION,
        ANTHROPIC_VERTEX_PROJECT_ID,
        GOOGLE_APPLICATION_CREDENTIALS,
    ];

    /// Every key the app may set: the three above the selectors, and the selectors.
    pub const ALL: &[&str] = &[
        PATH,
        CLAUDE_CONFIG_DIR,
        CLAUDE_SECURESTORAGE_CONFIG_DIR,
        CLAUDE_CODE_USE_BEDROCK,
        CLAUDE_CODE_USE_VERTEX,
        ANTHROPIC_BASE_URL,
        ANTHROPIC_MODEL,
        ANTHROPIC_DEFAULT_MODEL,
        ANTHROPIC_DEFAULT_OPUS_MODEL,
        ANTHROPIC_DEFAULT_SONNET_MODEL,
        ANTHROPIC_DEFAULT_HAIKU_MODEL,
        ANTHROPIC_DEFAULT_FABLE_MODEL,
        ANTHROPIC_SMALL_FAST_MODEL,
        ANTHROPIC_SMALL_FAST_MODEL_AWS_REGION,
        ANTHROPIC_CUSTOM_MODEL_OPTION,
        CLAUDE_CODE_SUBAGENT_MODEL,
        CLAUDE_CODE_AUTO_MODE_MODEL,
        AWS_REGION,
        AWS_PROFILE,
        CLOUD_ML_REGION,
        ANTHROPIC_VERTEX_PROJECT_ID,
        GOOGLE_APPLICATION_CREDENTIALS,
    ];

    // Claude Code's secrets (hub #4527, #4647), every one in ONE table, [`SECRETS`], which
    // `env.set`'s refusal and every printed environment's redaction read: adding a name is
    // one line. Never in `env.json`, a log or an event. Each name is Claude Code's own,
    // from its documentation (code.claude.com/docs/en/env-vars).

    /// A provider's API key: Anthropic's.
    pub const ANTHROPIC_API_KEY: &str = "ANTHROPIC_API_KEY";
    /// A provider's bearer token: Anthropic's, or a gateway's.
    pub const ANTHROPIC_AUTH_TOKEN: &str = "ANTHROPIC_AUTH_TOKEN";
    /// Amazon Bedrock's access key id.
    pub const AWS_ACCESS_KEY_ID: &str = "AWS_ACCESS_KEY_ID";
    /// Amazon Bedrock's secret access key.
    pub const AWS_SECRET_ACCESS_KEY: &str = "AWS_SECRET_ACCESS_KEY";
    /// Amazon Bedrock's session token.
    pub const AWS_SESSION_TOKEN: &str = "AWS_SESSION_TOKEN";
    /// Amazon Bedrock's API key.
    pub const AWS_BEARER_TOKEN_BEDROCK: &str = "AWS_BEARER_TOKEN_BEDROCK";
    /// Microsoft Foundry's API key.
    pub const ANTHROPIC_FOUNDRY_API_KEY: &str = "ANTHROPIC_FOUNDRY_API_KEY";
    /// Microsoft Foundry's bearer token.
    pub const ANTHROPIC_FOUNDRY_AUTH_TOKEN: &str = "ANTHROPIC_FOUNDRY_AUTH_TOKEN";
    /// Claude Platform on AWS's workspace API key.
    pub const ANTHROPIC_AWS_API_KEY: &str = "ANTHROPIC_AWS_API_KEY";
    /// A claude.ai subscription login's access token (`claude setup-token`).
    pub const CLAUDE_CODE_OAUTH_TOKEN: &str = "CLAUDE_CODE_OAUTH_TOKEN";
    /// A claude.ai subscription login's refresh token.
    pub const CLAUDE_CODE_OAUTH_REFRESH_TOKEN: &str = "CLAUDE_CODE_OAUTH_REFRESH_TOKEN";

    /// What kind of secret a name is, which says what `env.set` does with it.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub enum SecretKind {
        /// A provider's key or token: kept in the system's credential store, through the
        /// brain (#52), and given to each Claude Code rlxd starts.
        Provider,
        /// A claude.ai subscription login: always refused, `subscription_login`, as it
        /// would override every run's own account (its `CLAUDE_CONFIG_DIR`), so every run
        /// would quietly use one subscription. `rlx accounts add` signs an account in.
        Login,
    }

    /// Every one of Claude Code's secrets, and its kind: the one table (hub #4647).
    pub const SECRETS: &[(&str, SecretKind)] = &[
        (ANTHROPIC_API_KEY, SecretKind::Provider),
        (ANTHROPIC_AUTH_TOKEN, SecretKind::Provider),
        (AWS_ACCESS_KEY_ID, SecretKind::Provider),
        (AWS_SECRET_ACCESS_KEY, SecretKind::Provider),
        (AWS_SESSION_TOKEN, SecretKind::Provider),
        (AWS_BEARER_TOKEN_BEDROCK, SecretKind::Provider),
        (ANTHROPIC_FOUNDRY_API_KEY, SecretKind::Provider),
        (ANTHROPIC_FOUNDRY_AUTH_TOKEN, SecretKind::Provider),
        (ANTHROPIC_AWS_API_KEY, SecretKind::Provider),
        (CLAUDE_CODE_OAUTH_TOKEN, SecretKind::Login),
        (CLAUDE_CODE_OAUTH_REFRESH_TOKEN, SecretKind::Login),
    ];

    /// Whether `name` is one of [`SECRETS`], and which kind: whatever its case, so a name
    /// Windows would take as the secret is one too.
    pub fn secret(name: &str) -> Option<SecretKind> {
        SECRETS
            .iter()
            .find(|(secret, _)| secret.eq_ignore_ascii_case(name))
            .map(|(_, kind)| *kind)
    }
}

/// The longest value, in bytes: 64 KiB, room for any `PATH`.
pub const MAX_VALUE: usize = 65_536;

/// The app's environment: `env.set`'s params, `env.get`'s and `env.set`'s reply, and
/// `<home>/rlxd/env.json`. A key not set is absent.
///
/// ```json
/// {"PATH": "/opt/homebrew/bin:/usr/bin:/bin", "CLAUDE_CONFIG_DIR": "/Users/u/.claude-work"}
/// ```
///
/// Reading one checks it whole, as its schema does: no other key, no `null`, and every
/// value at most [`MAX_VALUE`] bytes with no NUL.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, JsonSchema)]
#[serde(deny_unknown_fields)]
#[schemars(title = "EnvValues")]
#[non_exhaustive]
pub struct EnvValues {
    /// The app's login-shell `PATH`.
    #[serde(rename = "PATH", default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub path: Option<String>,
    /// `CLAUDE_CONFIG_DIR`.
    #[serde(
        rename = "CLAUDE_CONFIG_DIR",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub claude_config_dir: Option<String>,
    /// `CLAUDE_SECURESTORAGE_CONFIG_DIR`.
    #[serde(
        rename = "CLAUDE_SECURESTORAGE_CONFIG_DIR",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub claude_securestorage_config_dir: Option<String>,
    /// `CLAUDE_CODE_USE_BEDROCK`: Claude Code on Amazon Bedrock.
    #[serde(
        rename = "CLAUDE_CODE_USE_BEDROCK",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub claude_code_use_bedrock: Option<String>,
    /// `CLAUDE_CODE_USE_VERTEX`: Claude Code on Google Cloud's Vertex AI (Agent Platform).
    #[serde(
        rename = "CLAUDE_CODE_USE_VERTEX",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub claude_code_use_vertex: Option<String>,
    /// `ANTHROPIC_BASE_URL`: The API endpoint, through a proxy or gateway.
    #[serde(
        rename = "ANTHROPIC_BASE_URL",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub anthropic_base_url: Option<String>,
    /// `ANTHROPIC_MODEL`: The model setting to use.
    #[serde(
        rename = "ANTHROPIC_MODEL",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub anthropic_model: Option<String>,
    /// `ANTHROPIC_DEFAULT_MODEL`: The model new sessions start on.
    #[serde(
        rename = "ANTHROPIC_DEFAULT_MODEL",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub anthropic_default_model: Option<String>,
    /// `ANTHROPIC_DEFAULT_OPUS_MODEL`: The model `opus` resolves to.
    #[serde(
        rename = "ANTHROPIC_DEFAULT_OPUS_MODEL",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub anthropic_default_opus_model: Option<String>,
    /// `ANTHROPIC_DEFAULT_SONNET_MODEL`: The model `sonnet` resolves to.
    #[serde(
        rename = "ANTHROPIC_DEFAULT_SONNET_MODEL",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub anthropic_default_sonnet_model: Option<String>,
    /// `ANTHROPIC_DEFAULT_HAIKU_MODEL`: The model `haiku` resolves to, for background work too.
    #[serde(
        rename = "ANTHROPIC_DEFAULT_HAIKU_MODEL",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub anthropic_default_haiku_model: Option<String>,
    /// `ANTHROPIC_DEFAULT_FABLE_MODEL`: The model `fable` resolves to.
    #[serde(
        rename = "ANTHROPIC_DEFAULT_FABLE_MODEL",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub anthropic_default_fable_model: Option<String>,
    /// `ANTHROPIC_SMALL_FAST_MODEL`: The Haiku-class model for background tasks (deprecated by Claude Code for `ANTHROPIC_DEFAULT_HAIKU_MODEL`).
    #[serde(
        rename = "ANTHROPIC_SMALL_FAST_MODEL",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub anthropic_small_fast_model: Option<String>,
    /// `ANTHROPIC_SMALL_FAST_MODEL_AWS_REGION`: The Haiku-class model's AWS region on Bedrock.
    #[serde(
        rename = "ANTHROPIC_SMALL_FAST_MODEL_AWS_REGION",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub anthropic_small_fast_model_aws_region: Option<String>,
    /// `ANTHROPIC_CUSTOM_MODEL_OPTION`: A model to add to the `/model` picker.
    #[serde(
        rename = "ANTHROPIC_CUSTOM_MODEL_OPTION",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub anthropic_custom_model_option: Option<String>,
    /// `CLAUDE_CODE_SUBAGENT_MODEL`: The model for subagents and teammates given none.
    #[serde(
        rename = "CLAUDE_CODE_SUBAGENT_MODEL",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub claude_code_subagent_model: Option<String>,
    /// `CLAUDE_CODE_AUTO_MODE_MODEL`: The model for auto mode's classifier.
    #[serde(
        rename = "CLAUDE_CODE_AUTO_MODE_MODEL",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub claude_code_auto_mode_model: Option<String>,
    /// `AWS_REGION`: The AWS region, for Bedrock.
    #[serde(
        rename = "AWS_REGION",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub aws_region: Option<String>,
    /// `AWS_PROFILE`: The AWS profile, for Bedrock.
    #[serde(
        rename = "AWS_PROFILE",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub aws_profile: Option<String>,
    /// `CLOUD_ML_REGION`: The Google Cloud region, for Vertex AI.
    #[serde(
        rename = "CLOUD_ML_REGION",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub cloud_ml_region: Option<String>,
    /// `ANTHROPIC_VERTEX_PROJECT_ID`: The Google Cloud project, for Vertex AI.
    #[serde(
        rename = "ANTHROPIC_VERTEX_PROJECT_ID",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub anthropic_vertex_project_id: Option<String>,
    /// `GOOGLE_APPLICATION_CREDENTIALS`: The path of a Google Cloud credentials file, for Vertex AI (a path, not the secret).
    #[serde(
        rename = "GOOGLE_APPLICATION_CREDENTIALS",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    #[schemars(transform = drop_null, length(max = 65536), regex(pattern = r"^[^\x00]*$"))]
    pub google_application_credentials: Option<String>,
    /// `env.get`'s and `env.set`'s reply alone (#52): each of Claude Code's provider secrets
    /// the app set, as `"set"`, never its value, which only the system's credential store
    /// keeps. Absent when none is. Never in `env.set`'s params (`bad_env_key`) nor in
    /// `env.json`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(transform = drop_null)]
    pub secrets: Option<BTreeMap<String, SecretSet>>,
}

/// A secret `env.get` reports: set. One not set is absent.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
pub enum SecretSet {
    /// The app set it, and the credential store keeps it.
    #[serde(rename = "set")]
    Set,
}

impl<'de> Deserialize<'de> for EnvValues {
    /// An object of strings only, read as a map: an array or a `null` is refused, as the
    /// schema refuses them, then every key and value checked.
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let mut read = BTreeMap::<String, Value>::deserialize(deserializer)?;
        // A reply's secrets: provider secrets' names, each "set".
        let secrets = match read.remove(SECRETS_FIELD) {
            None => None,
            Some(field) => {
                let set: BTreeMap<String, SecretSet> =
                    serde_json::from_value(field).map_err(serde::de::Error::custom)?;
                if let Some(name) = set
                    .keys()
                    .find(|name| keys::secret(name) != Some(keys::SecretKind::Provider))
                {
                    return Err(serde::de::Error::custom(format!(
                        "{name:?} is not one of Claude Code's provider secrets"
                    )));
                }
                Some(set)
            }
        };
        if let Some(key) = read.keys().find(|key| !keys::ALL.contains(&key.as_str())) {
            return Err(serde::de::Error::custom(EnvRefusal::BadKey(key.clone())));
        }
        let mut read: BTreeMap<String, String> = read
            .into_iter()
            .map(|(key, value)| match value {
                Value::String(text) => Ok((key, text)),
                _ => Err(serde::de::Error::custom(EnvRefusal::BadValue {
                    key,
                    why: "is not a string".to_owned(),
                })),
            })
            .collect::<Result<_, _>>()?;
        let values = Self {
            path: read.remove(keys::PATH),
            claude_config_dir: read.remove(keys::CLAUDE_CONFIG_DIR),
            claude_securestorage_config_dir: read.remove(keys::CLAUDE_SECURESTORAGE_CONFIG_DIR),
            claude_code_use_bedrock: read.remove(keys::CLAUDE_CODE_USE_BEDROCK),
            claude_code_use_vertex: read.remove(keys::CLAUDE_CODE_USE_VERTEX),
            anthropic_base_url: read.remove(keys::ANTHROPIC_BASE_URL),
            anthropic_model: read.remove(keys::ANTHROPIC_MODEL),
            anthropic_default_model: read.remove(keys::ANTHROPIC_DEFAULT_MODEL),
            anthropic_default_opus_model: read.remove(keys::ANTHROPIC_DEFAULT_OPUS_MODEL),
            anthropic_default_sonnet_model: read.remove(keys::ANTHROPIC_DEFAULT_SONNET_MODEL),
            anthropic_default_haiku_model: read.remove(keys::ANTHROPIC_DEFAULT_HAIKU_MODEL),
            anthropic_default_fable_model: read.remove(keys::ANTHROPIC_DEFAULT_FABLE_MODEL),
            anthropic_small_fast_model: read.remove(keys::ANTHROPIC_SMALL_FAST_MODEL),
            anthropic_small_fast_model_aws_region: read
                .remove(keys::ANTHROPIC_SMALL_FAST_MODEL_AWS_REGION),
            anthropic_custom_model_option: read.remove(keys::ANTHROPIC_CUSTOM_MODEL_OPTION),
            claude_code_subagent_model: read.remove(keys::CLAUDE_CODE_SUBAGENT_MODEL),
            claude_code_auto_mode_model: read.remove(keys::CLAUDE_CODE_AUTO_MODE_MODEL),
            aws_region: read.remove(keys::AWS_REGION),
            aws_profile: read.remove(keys::AWS_PROFILE),
            cloud_ml_region: read.remove(keys::CLOUD_ML_REGION),
            anthropic_vertex_project_id: read.remove(keys::ANTHROPIC_VERTEX_PROJECT_ID),
            google_application_credentials: read.remove(keys::GOOGLE_APPLICATION_CREDENTIALS),
            secrets,
        };
        values.check().map_err(serde::de::Error::custom)?;
        Ok(values)
    }
}

/// Why a set of values is refused. Nothing of it may be applied.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum EnvRefusal {
    /// A key that is not one of [`keys::ALL`]: `bad_env_key`.
    BadKey(String),
    /// A claude.ai subscription login's token ([`keys::SecretKind::Login`]):
    /// `subscription_login`, always. Only the key is named, never the value.
    Login(String),
    /// A value that is not a string, is longer than [`MAX_VALUE`] or holds a NUL:
    /// `invalid_params`, with why.
    BadValue {
        /// The key.
        key: String,
        /// Why.
        why: String,
    },
}

impl std::fmt::Display for EnvRefusal {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::BadKey(key) => write!(
                f,
                "{key:?} is not one of the keys the app may set: {}",
                keys::ALL.join(", ")
            ),
            Self::BadValue { key, why } => write!(f, "{key}'s value {why}"),
            Self::Login(key) => write!(
                f,
                "{key} is a claude.ai subscription login, which would override every run's own \
                 account, so it is never set through env.set: sign the account in with \
                 `rlx accounts add` instead. Nothing changed"
            ),
        }
    }
}

impl std::error::Error for EnvRefusal {}

/// `env` as it may be printed: the value of every one of Claude Code's secrets
/// ([`keys::SECRETS`], whatever the name's case) shown as `<redacted>`, so a logged `hello`
/// leaks none.
pub fn redacted(env: &BTreeMap<String, String>) -> BTreeMap<&str, &str> {
    env.iter()
        .map(|(key, value)| {
            let shown = if keys::secret(key).is_some() {
                "<redacted>"
            } else {
                value.as_str()
            };
            (key.as_str(), shown)
        })
        .collect()
}

/// A change to the values: each key given to set, or with `None` to remove.
pub type EnvChange = BTreeMap<String, Option<String>>;

/// The field of a reply that names the secrets set.
const SECRETS_FIELD: &str = "secrets";

/// What an `env.set`, or an app `hello`'s `env`, asks (#52): the change to the values, kept
/// in `env.json`, and each of Claude Code's provider secrets to keep (a value) or forget
/// (`None`), by its name as the one table spells it, for the system's credential store.
#[derive(Clone, PartialEq, Eq, Default)]
pub struct EnvRequest {
    /// The values' change.
    pub change: EnvChange,
    /// The secrets' change.
    pub secrets: BTreeMap<String, Option<String>>,
}

/// Shows the change and the secrets' names, never a secret's value.
impl std::fmt::Debug for EnvRequest {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let secrets: BTreeMap<&str, &str> = self
            .secrets
            .iter()
            .map(|(name, value)| {
                (
                    name.as_str(),
                    if value.is_some() { "<set>" } else { "<forget>" },
                )
            })
            .collect();
        f.debug_struct("EnvRequest")
            .field("change", &self.change)
            .field("secrets", &secrets)
            .finish()
    }
}

impl EnvValues {
    /// What `object` asks: `env.set`'s params or `hello`'s `env`, every key and value
    /// checked first, so a refusal changes nothing. An empty string removes its key. A
    /// provider secret (the one table, [`keys::SECRETS`], whatever the name's case) goes to
    /// [`EnvRequest::secrets`], never to the values: a value keeps it, `null` or an empty
    /// string forgets it (#52). A subscription login's token is refused, always.
    pub fn from_object(object: &Data) -> Result<EnvRequest, EnvRefusal> {
        let mut request = EnvRequest::default();
        // The secrets first, from the one table (hub #4527, #4647), each value checked
        // before anything else is read.
        for (key, value) in object {
            let Some(kind) = keys::secret(key) else {
                continue;
            };
            if kind == keys::SecretKind::Login {
                return Err(EnvRefusal::Login(key.clone()));
            }
            let name = keys::SECRETS
                .iter()
                .find(|(secret, _)| secret.eq_ignore_ascii_case(key))
                .map(|(secret, _)| (*secret).to_owned())
                .expect("a name the table holds");
            // One secret named twice, in two cases: which is meant is not guessed.
            if request.secrets.contains_key(&name) {
                return Err(EnvRefusal::BadValue {
                    key: name,
                    why: "is given more than once, in different cases".to_owned(),
                });
            }
            let value = match value {
                Value::Null => None,
                Value::String(text) if text.is_empty() => None,
                Value::String(text) => {
                    check_secret(&name, text)?;
                    Some(text.clone())
                }
                _ => {
                    return Err(EnvRefusal::BadValue {
                        key: name,
                        why: "is not a string".to_owned(),
                    });
                }
            };
            request.secrets.insert(name, value);
        }
        if let Some(key) = object
            .keys()
            .find(|key| keys::secret(key).is_none() && !keys::ALL.contains(&key.as_str()))
        {
            return Err(EnvRefusal::BadKey(key.clone()));
        }
        for (key, value) in object.iter().filter(|(key, _)| keys::secret(key).is_none()) {
            let Value::String(text) = value else {
                return Err(EnvRefusal::BadValue {
                    key: key.clone(),
                    why: "is not a string".to_owned(),
                });
            };
            check_value(key, text)?;
            request
                .change
                .insert(key.clone(), (!text.is_empty()).then(|| text.clone()));
        }
        Ok(request)
    }

    /// [`EnvValues::from_object`], for `hello`'s `env`.
    pub fn from_map(map: &BTreeMap<String, String>) -> Result<EnvRequest, EnvRefusal> {
        let object: Data = map
            .iter()
            .map(|(key, value)| (key.clone(), Value::String(value.clone())))
            .collect();
        Self::from_object(&object)
    }

    /// These values with `change` applied.
    pub fn with(&self, change: &EnvChange) -> Self {
        let mut values = self.clone();
        for (key, value) in change {
            if let Some(slot) = values.slot(key) {
                *slot = value.clone();
            }
        }
        values
    }

    /// Every key set, and its value, in key order.
    pub fn pairs(&self) -> Vec<(&'static str, &str)> {
        [
            (keys::ANTHROPIC_BASE_URL, &self.anthropic_base_url),
            (
                keys::ANTHROPIC_CUSTOM_MODEL_OPTION,
                &self.anthropic_custom_model_option,
            ),
            (
                keys::ANTHROPIC_DEFAULT_FABLE_MODEL,
                &self.anthropic_default_fable_model,
            ),
            (
                keys::ANTHROPIC_DEFAULT_HAIKU_MODEL,
                &self.anthropic_default_haiku_model,
            ),
            (keys::ANTHROPIC_DEFAULT_MODEL, &self.anthropic_default_model),
            (
                keys::ANTHROPIC_DEFAULT_OPUS_MODEL,
                &self.anthropic_default_opus_model,
            ),
            (
                keys::ANTHROPIC_DEFAULT_SONNET_MODEL,
                &self.anthropic_default_sonnet_model,
            ),
            (keys::ANTHROPIC_MODEL, &self.anthropic_model),
            (
                keys::ANTHROPIC_SMALL_FAST_MODEL,
                &self.anthropic_small_fast_model,
            ),
            (
                keys::ANTHROPIC_SMALL_FAST_MODEL_AWS_REGION,
                &self.anthropic_small_fast_model_aws_region,
            ),
            (
                keys::ANTHROPIC_VERTEX_PROJECT_ID,
                &self.anthropic_vertex_project_id,
            ),
            (keys::AWS_PROFILE, &self.aws_profile),
            (keys::AWS_REGION, &self.aws_region),
            (
                keys::CLAUDE_CODE_AUTO_MODE_MODEL,
                &self.claude_code_auto_mode_model,
            ),
            (
                keys::CLAUDE_CODE_SUBAGENT_MODEL,
                &self.claude_code_subagent_model,
            ),
            (keys::CLAUDE_CODE_USE_BEDROCK, &self.claude_code_use_bedrock),
            (keys::CLAUDE_CODE_USE_VERTEX, &self.claude_code_use_vertex),
            (keys::CLAUDE_CONFIG_DIR, &self.claude_config_dir),
            (
                keys::CLAUDE_SECURESTORAGE_CONFIG_DIR,
                &self.claude_securestorage_config_dir,
            ),
            (keys::CLOUD_ML_REGION, &self.cloud_ml_region),
            (
                keys::GOOGLE_APPLICATION_CREDENTIALS,
                &self.google_application_credentials,
            ),
            (keys::PATH, &self.path),
        ]
        .into_iter()
        .filter_map(|(key, value)| value.as_deref().map(|value| (key, value)))
        .collect()
    }

    /// Checks every value, as [`EnvValues::from_object`] does: for values read from a file.
    pub fn check(&self) -> Result<(), EnvRefusal> {
        self.pairs()
            .into_iter()
            .try_for_each(|(key, value)| check_value(key, value))
    }

    fn slot(&mut self, key: &str) -> Option<&mut Option<String>> {
        match key {
            keys::PATH => Some(&mut self.path),
            keys::CLAUDE_CONFIG_DIR => Some(&mut self.claude_config_dir),
            keys::CLAUDE_SECURESTORAGE_CONFIG_DIR => {
                Some(&mut self.claude_securestorage_config_dir)
            }
            keys::CLAUDE_CODE_USE_BEDROCK => Some(&mut self.claude_code_use_bedrock),
            keys::CLAUDE_CODE_USE_VERTEX => Some(&mut self.claude_code_use_vertex),
            keys::ANTHROPIC_BASE_URL => Some(&mut self.anthropic_base_url),
            keys::ANTHROPIC_MODEL => Some(&mut self.anthropic_model),
            keys::ANTHROPIC_DEFAULT_MODEL => Some(&mut self.anthropic_default_model),
            keys::ANTHROPIC_DEFAULT_OPUS_MODEL => Some(&mut self.anthropic_default_opus_model),
            keys::ANTHROPIC_DEFAULT_SONNET_MODEL => Some(&mut self.anthropic_default_sonnet_model),
            keys::ANTHROPIC_DEFAULT_HAIKU_MODEL => Some(&mut self.anthropic_default_haiku_model),
            keys::ANTHROPIC_DEFAULT_FABLE_MODEL => Some(&mut self.anthropic_default_fable_model),
            keys::ANTHROPIC_SMALL_FAST_MODEL => Some(&mut self.anthropic_small_fast_model),
            keys::ANTHROPIC_SMALL_FAST_MODEL_AWS_REGION => {
                Some(&mut self.anthropic_small_fast_model_aws_region)
            }
            keys::ANTHROPIC_CUSTOM_MODEL_OPTION => Some(&mut self.anthropic_custom_model_option),
            keys::CLAUDE_CODE_SUBAGENT_MODEL => Some(&mut self.claude_code_subagent_model),
            keys::CLAUDE_CODE_AUTO_MODE_MODEL => Some(&mut self.claude_code_auto_mode_model),
            keys::AWS_REGION => Some(&mut self.aws_region),
            keys::AWS_PROFILE => Some(&mut self.aws_profile),
            keys::CLOUD_ML_REGION => Some(&mut self.cloud_ml_region),
            keys::ANTHROPIC_VERTEX_PROJECT_ID => Some(&mut self.anthropic_vertex_project_id),
            keys::GOOGLE_APPLICATION_CREDENTIALS => Some(&mut self.google_application_credentials),
            _ => None,
        }
    }
}

/// A secret's value: printable ASCII, as every credential store keeps it, at most
/// [`MAX_VALUE`] bytes. What is wrong is said, never the value.
fn check_secret(name: &str, value: &str) -> Result<(), EnvRefusal> {
    let why = if value.len() > MAX_VALUE {
        format!("is {} bytes, more than {MAX_VALUE}", value.len())
    } else if !value.bytes().all(|b| (b' '..=b'~').contains(&b)) {
        "is not printable ASCII".to_owned()
    } else {
        return Ok(());
    };
    Err(EnvRefusal::BadValue {
        key: name.to_owned(),
        why,
    })
}

/// A value: at most [`MAX_VALUE`] bytes, and no NUL.
fn check_value(key: &str, value: &str) -> Result<(), EnvRefusal> {
    let why = if value.len() > MAX_VALUE {
        format!("is {} bytes, more than {MAX_VALUE}", value.len())
    } else if value.contains('\0') {
        "holds a NUL".to_owned()
    } else {
        return Ok(());
    };
    Err(EnvRefusal::BadValue {
        key: key.to_owned(),
        why,
    })
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn object(value: Value) -> Data {
        match value {
            Value::Object(object) => object,
            _ => panic!("an object"),
        }
    }

    #[test]
    fn any_other_key_refuses_the_whole_change() {
        let refused = EnvValues::from_object(&object(json!({"PATH": "/bin", "HOME": "x"})));
        assert_eq!(refused, Err(EnvRefusal::BadKey("HOME".to_owned())));
    }

    #[test]
    fn values_are_strings_bounded_and_without_nul() {
        for (value, why) in [
            (json!(1), "is not a string"),
            (json!("a\u{0}b"), "holds a NUL"),
            (json!("x".repeat(MAX_VALUE + 1)), "more than"),
        ] {
            let refused = EnvValues::from_object(&object(json!({"PATH": value})));
            let Err(EnvRefusal::BadValue { key, why: said }) = refused else {
                panic!("{refused:?}")
            };
            assert_eq!(key, "PATH");
            assert!(said.contains(why), "{said}");
        }
        assert!(EnvValues::from_object(&object(json!({"PATH": "x".repeat(MAX_VALUE)}))).is_ok());
    }

    #[test]
    fn a_provider_secret_goes_to_the_store_a_login_is_refused_and_selectors_are_set() {
        for (secret, kind) in keys::SECRETS {
            for name in [secret.to_string(), secret.to_lowercase()] {
                let asked = EnvValues::from_object(&object(
                    json!({"PATH": "/bin", name.clone(): "sk-value-7d1e"}),
                ));
                match kind {
                    keys::SecretKind::Provider => {
                        let asked = asked.unwrap();
                        // By the table's own spelling, apart from the values.
                        assert_eq!(
                            asked.secrets,
                            BTreeMap::from([(
                                (*secret).to_owned(),
                                Some("sk-value-7d1e".to_owned())
                            )])
                        );
                        assert_eq!(
                            asked.change,
                            BTreeMap::from([("PATH".to_owned(), Some("/bin".to_owned()))])
                        );
                        assert!(!format!("{asked:?}").contains("sk-value-7d1e"));
                    }
                    keys::SecretKind::Login => {
                        assert_eq!(asked, Err(EnvRefusal::Login(name.clone())));
                        let said = asked.unwrap_err().to_string();
                        assert!(said.contains(&name) && !said.contains("sk-value-7d1e"));
                        assert!(said.contains("rlx accounts add"), "{said}");
                    }
                }
            }
        }
        // null, or an empty string, forgets one.
        for gone in [json!(null), json!("")] {
            let asked = EnvValues::from_object(&object(json!({"ANTHROPIC_API_KEY": gone})));
            assert_eq!(
                asked.unwrap().secrets,
                BTreeMap::from([("ANTHROPIC_API_KEY".to_owned(), None)])
            );
        }
        // A value no credential store keeps is refused, naming no value.
        for (bad, why) in [
            (json!("caf\u{e9}"), "printable ASCII"),
            (json!("a\nb"), "printable ASCII"),
            (json!(7), "is not a string"),
            (json!("x".repeat(MAX_VALUE + 1)), "more than"),
        ] {
            let refused = EnvValues::from_object(&object(json!({"ANTHROPIC_API_KEY": bad})));
            let Err(EnvRefusal::BadValue { key, why: said }) = refused else {
                panic!("{refused:?}")
            };
            assert_eq!(key, "ANTHROPIC_API_KEY");
            assert!(said.contains(why), "{said}");
        }
        // One secret named twice, in two cases, is refused, never one picked.
        let twice = EnvValues::from_object(&object(
            json!({"ANTHROPIC_API_KEY": "a", "anthropic_api_key": "b"}),
        ));
        let Err(EnvRefusal::BadValue { key, why }) = twice else {
            panic!("{twice:?}")
        };
        assert_eq!(key, "ANTHROPIC_API_KEY");
        assert!(why.contains("more than once"), "{why}");
        // A bad key beside a secret refuses the whole request.
        let refused =
            EnvValues::from_object(&object(json!({"ANTHROPIC_API_KEY": "k", "bogus": "1"})));
        assert_eq!(refused, Err(EnvRefusal::BadKey("bogus".to_owned())));
        assert!(
            keys::SECRETS
                .iter()
                .all(|(key, _)| !keys::ALL.contains(key))
        );
        let change = EnvValues::from_object(&object(
            json!({"ANTHROPIC_MODEL": "m", "AWS_REGION": "eu-west-1", "CLAUDE_CODE_USE_VERTEX": ""}),
        ))
        .unwrap();
        let values = EnvValues::default().with(&change.change);
        assert_eq!(
            values.pairs(),
            [("ANTHROPIC_MODEL", "m"), ("AWS_REGION", "eu-west-1")]
        );
        for selector in keys::SELECTORS {
            let set = EnvValues::from_object(&object(json!({*selector: "v"}))).unwrap();
            let values = EnvValues::default().with(&set.change);
            assert_eq!(values.pairs(), [(*selector, "v")], "{selector}");
            let read: EnvValues = serde_json::from_value(json!({*selector: "v"})).unwrap();
            assert_eq!(read, values, "{selector} read back from env.json");
        }
    }

    #[test]
    fn a_reply_names_the_secrets_set_never_a_value() {
        let mut values = EnvValues::default().with(&BTreeMap::from([(
            "PATH".to_owned(),
            Some("/bin".to_owned()),
        )]));
        values.secrets = Some(BTreeMap::from([(
            "ANTHROPIC_API_KEY".to_owned(),
            SecretSet::Set,
        )]));
        let printed = serde_json::to_value(&values).unwrap();
        assert_eq!(
            printed,
            json!({"PATH": "/bin", "secrets": {"ANTHROPIC_API_KEY": "set"}})
        );
        let read: EnvValues = serde_json::from_value(printed).unwrap();
        assert_eq!(read, values);
        for wrong in [
            json!({"secrets": {"ANTHROPIC_API_KEY": "sk-x"}}),
            json!({"secrets": {"PATH": "set"}}),
            json!({"secrets": {"CLAUDE_CODE_OAUTH_TOKEN": "set"}}),
        ] {
            assert!(
                serde_json::from_value::<EnvValues>(wrong.clone()).is_err(),
                "{wrong}"
            );
        }
        // env.set never takes it.
        let refused =
            EnvValues::from_object(&object(json!({"secrets": {"ANTHROPIC_API_KEY": "set"}})));
        assert_eq!(refused, Err(EnvRefusal::BadKey("secrets".to_owned())));
    }

    #[test]
    fn a_printed_env_shows_no_secrets_value() {
        let env: BTreeMap<String, String> = keys::SECRETS
            .iter()
            .map(|(secret, _)| ((*secret).to_owned(), format!("value-of-{secret}")))
            .chain([
                ("PATH".to_owned(), "/bin".to_owned()),
                ("anthropic_api_key".to_owned(), "lower-value".to_owned()),
            ])
            .collect();
        let shown = format!("{:?}", redacted(&env));
        assert!(shown.contains("/bin"), "{shown}");
        assert!(
            !shown.contains("value-of-") && !shown.contains("lower-value"),
            "{shown}"
        );
    }

    #[test]
    fn a_change_sets_keeps_and_removes() {
        let values = EnvValues::default().with(
            &EnvValues::from_object(&object(json!({"PATH": "/bin", "CLAUDE_CONFIG_DIR": "cc"})))
                .unwrap()
                .change,
        );
        let values = values.with(
            &EnvValues::from_object(&object(json!({"CLAUDE_CONFIG_DIR": ""})))
                .unwrap()
                .change,
        );
        assert_eq!(values.path.as_deref(), Some("/bin"), "kept: not named");
        assert_eq!(values.claude_config_dir, None, "removed: empty");
        assert_eq!(
            serde_json::to_value(&values).unwrap(),
            json!({"PATH": "/bin"})
        );
    }
}
