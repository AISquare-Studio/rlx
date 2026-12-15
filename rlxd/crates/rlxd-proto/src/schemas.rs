//! The JSON Schemas of the wire types, as `rlxd/schemas/v1/` holds them.
//!
//! [`all`] is the whole of that directory: the `gen-schemas` binary writes it, and
//! `gen-schemas --check` (and this crate's tests) fail when the checked-in files differ.

use schemars::generate::SchemaSettings;
use schemars::transform::RecursiveTransform;
use schemars::{JsonSchema, Schema};
use serde_json::Value;

use crate::cli;
use crate::{
    AmbiguousAccount, BrainInput, BrainOutput, ConnectorAccountLimited, ConnectorChanged,
    ConnectorId, ConnectorLoginDone, ConnectorLoginError, ConnectorLoginOpenUrl,
    ConnectorLoginWaiting, ConnectorUnavailable, ConnectorsCallData, ConnectorsCallParams,
    ConnectorsList, ConnectorsListParams, ConnectorsLoginData, ConnectorsLoginParams, DaemonRecord,
    EnvValues, Envelope, Event, GateAuditData, GateAuditParams, GateEvent, GatePairReply,
    HelloData, HelloParams, HereData, HookEventData, HookParams, HookReply, JobEvent, JobListData,
    JobListParams, JobPutParams, JobRef, JobRunNowData, PreferredAccount, PtyClaimSizeParams,
    PtyExited, PtyKillParams, PtyList, PtyOutput, PtyRef, PtyResizeParams, PtyResized, PtyScreen,
    PtyScreenParams, PtySpawnParams, PtySubscribeParams, PtyWriteParams, Request, RunCancelData,
    RunDecideData, RunDecideParams, RunEvent, RunEventsData, RunEventsParams, RunGetData,
    RunListData, RunListParams, RunRef, RunResumeData, RunResumeParams, RunStartParams, Setting,
    SettingsChanged, SettingsDeleteParams, SettingsGetParams, SettingsList, SettingsListParams,
    SettingsSetParams, SpaceEnsureData, SpaceEraseData, SpaceParams, StatusData, SubscribeData,
    SubscribeParams,
};

/// One schema file: its name under `schemas/v1/`, and its contents.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SchemaFile {
    /// The file's name, such as `envelope.json`.
    pub name: &'static str,
    /// The file's exact contents: pretty-printed JSON and a final newline.
    pub contents: String,
}

/// Every schema file of this schema version, in name order.
pub fn all() -> Vec<SchemaFile> {
    let mut files = vec![
        file::<AmbiguousAccount>("ambiguous-account.json"),
        file::<BrainInput>("brain-input.json"),
        file::<BrainOutput>("brain-output.json"),
        cli_file::<cli::AccountsListData>(
            "cli-accounts-list.json",
            "CliAccountsList",
            "`rlx --json --schema-version 1 accounts list [--usage]`: one envelope, its data \
             the agents installed and every account slot, each with its `keychain` (7.4, 4.3).",
        ),
        cli_file::<cli::BoardData>(
            "cli-board.json",
            "CliBoard",
            "`rlx --json --schema-version 1 board [--project P]`: one envelope, its data one \
             project's sessions, tasks and recent updates.",
        ),
        cli_file::<cli::DoctorData>(
            "cli-doctor.json",
            "CliDoctor",
            "`rlx --json --schema-version 1 doctor [--fix] [--live]`: one envelope, its data \
             the checks and what --fix repaired. A doctor that ran exits 0, ok: true, a \
             failing check in data.checks.",
        ),
        cli_file::<cli::FleetLsData>(
            "cli-fleet-ls.json",
            "CliFleetLs",
            "`rlx --json --schema-version 1 fleet ls [--all] [--project P]`: one envelope, \
             its data one project's fleet agents and their live state.",
        ),
        cli_file::<cli::FleetLsEveryProjectLine>(
            "cli-fleet-ls-every-project.json",
            "CliFleetLsEveryProject",
            "One line of `rlx --json --schema-version 1 fleet ls --all --every-project \
             [--follow]`: one envelope, its data a project's snapshot (as fleet ls prints it), \
             a removed project {project{id}, codename, removed: true}, or the synced line \
             {synced: true, projects}.",
        ),
        cli_file::<cli::UpgradeCheckData>(
            "cli-upgrade-check.json",
            "CliUpgradeCheck",
            "`rlx --json --schema-version 1 upgrade --check`: one envelope, its data 7.8's \
             keys and the daemons, runs in flight and live PTYs an upgrade reckons with (4.2).",
        ),
        file::<ConnectorAccountLimited>("connector-account-limited.json"),
        file::<ConnectorChanged>("connector-changed.json"),
        file::<ConnectorId>("connector-id.json"),
        file::<ConnectorLoginDone>("connector-login-done.json"),
        file::<ConnectorLoginError>("connector-login-error.json"),
        file::<ConnectorLoginOpenUrl>("connector-login-open-url.json"),
        file::<ConnectorLoginWaiting>("connector-login-waiting.json"),
        file::<ConnectorUnavailable>("connector-unavailable.json"),
        file::<ConnectorsList>("connectors.json"),
        file::<ConnectorsCallParams>("connectors-call.json"),
        file::<ConnectorsCallData>("connectors-call-reply.json"),
        file::<ConnectorsListParams>("connectors-list.json"),
        file::<ConnectorsLoginParams>("connectors-login.json"),
        file::<ConnectorsLoginData>("connectors-login-reply.json"),
        file::<DaemonRecord>("daemon-record.json"),
        file::<EnvValues>("env.json"),
        file::<Envelope>("envelope.json"),
        file::<Event>("event.json"),
        file::<crate::BoardEvent>("board-event.json"),
        file::<crate::FleetEvent>("fleet-event.json"),
        file::<crate::WatchInput>("watch-input.json"),
        file::<crate::WatchOutput>("watch-output.json"),
        file::<SubscribeParams>("events-subscribe.json"),
        list_of::<Event>(
            "event-list.json",
            "EventList",
            "Events as a JSON array, such as `jq -s .` makes of `rlxd events`' lines.",
        ),
        file::<GateAuditParams>("gate-audit.json"),
        file::<GateAuditData>("gate-audit-reply.json"),
        file::<GateEvent>("gate-event.json"),
        file::<GatePairReply>("gate-pair-reply.json"),
        file::<crate::NotGateDetail>("not-gate.json"),
        file::<HelloParams>("hello.json"),
        file::<HelloData>("hello-reply.json"),
        file::<HereData>("here-reply.json"),
        file::<HookParams>("hook.json"),
        file::<HookEventData>("hook-event.json"),
        file::<HookReply>("hook-reply.json"),
        file::<JobEvent>("job-event.json"),
        file::<JobListParams>("job-list.json"),
        file::<JobListData>("job-list-reply.json"),
        file::<JobPutParams>("job-put.json"),
        file::<JobRef>("job-ref.json"),
        file::<JobRunNowData>("job-run-now-reply.json"),
        file::<PtyClaimSizeParams>("pty-claim-size.json"),
        file::<PtyExited>("pty-exited.json"),
        file::<PtyKillParams>("pty-kill.json"),
        file::<PtyList>("pty-list-reply.json"),
        file::<PtyOutput>("pty-output.json"),
        file::<PtyRef>("pty-ref.json"),
        file::<PtyResizeParams>("pty-resize.json"),
        file::<PtyResized>("pty-resized.json"),
        file::<PtyScreenParams>("pty-screen.json"),
        file::<PtyScreen>("pty-screen-reply.json"),
        file::<PtySpawnParams>("pty-spawn.json"),
        file::<PtySubscribeParams>("pty-subscribe.json"),
        file::<PtyWriteParams>("pty-write.json"),
        file::<PreferredAccount>("preferred-account.json"),
        file::<Request>("request.json"),
        file::<RunCancelData>("run-cancel-reply.json"),
        file::<RunDecideParams>("run-decide.json"),
        file::<RunDecideData>("run-decide-reply.json"),
        file::<RunEvent>("run-event.json"),
        list_of::<RunEvent>(
            "run-event-list.json",
            "RunEventList",
            "A run's events as a JSON array, such as `jq -s .` makes of a capture of the \
             run and needs_you topics, or of `run.events`.",
        ),
        file::<RunEventsParams>("run-events.json"),
        file::<RunEventsData>("run-events-reply.json"),
        file::<RunGetData>("run-get-reply.json"),
        file::<RunListParams>("run-list.json"),
        file::<RunListData>("run-list-reply.json"),
        file::<RunRef>("run-ref.json"),
        file::<RunResumeParams>("run-resume.json"),
        file::<RunResumeData>("run-resume-reply.json"),
        file::<RunStartParams>("run-start.json"),
        file::<StatusData>("status-reply.json"),
        file::<SubscribeData>("subscribe-reply.json"),
        file::<Setting>("setting.json"),
        file::<SettingsChanged>("settings-changed.json"),
        file::<SettingsDeleteParams>("settings-delete.json"),
        file::<SettingsGetParams>("settings-get.json"),
        file::<SettingsListParams>("settings-list.json"),
        file::<SettingsList>("settings-list-reply.json"),
        file::<SettingsSetParams>("settings-set.json"),
        file::<SpaceEnsureData>("space-ensure-reply.json"),
        file::<SpaceEraseData>("space-erase-reply.json"),
        file::<SpaceParams>("space.json"),
    ];
    files.sort_by_key(|file| file.name);
    files
}

/// The schema of `T`, as the files hold it: draft 2020-12, and every unsigned integer
/// bounded by its Rust type's maximum.
pub fn schema_for<T: JsonSchema>() -> Schema {
    SchemaSettings::draft2020_12()
        .with_transform(RecursiveTransform(integer_maxima))
        .into_generator()
        .into_root_schema_for::<T>()
}

/// Gives a `u8`, `u16`, `u32` or `u64` its type's `maximum`. schemars writes only
/// `format: uint32` and the like, which validators ignore, so without this a schema
/// would accept a number its type refuses.
fn integer_maxima(schema: &mut Schema) {
    let maximum = match schema.get("format").and_then(Value::as_str) {
        Some("uint8") => u64::from(u8::MAX),
        Some("uint16") => u64::from(u16::MAX),
        Some("uint32") => u64::from(u32::MAX),
        Some("uint64") => u64::MAX,
        _ => return,
    };
    if schema.get("maximum").is_none() {
        schema.insert("maximum".to_owned(), maximum.into());
    }
}

fn file<T: JsonSchema>(name: &'static str) -> SchemaFile {
    render(name, &schema_for::<T>())
}

/// The schema of an rlx command's `--json --schema-version 1` document, whose data is `T`
/// ([`cli::CliEnvelope`]), under its own title.
fn cli_file<T: JsonSchema>(name: &'static str, title: &str, description: &str) -> SchemaFile {
    let mut schema = schema_for::<cli::CliEnvelope<T>>();
    schema.insert("title".to_owned(), title.into());
    schema.insert("description".to_owned(), description.into());
    render(name, &schema)
}

/// The schema of a JSON array of `T`, under its own title.
fn list_of<T: JsonSchema>(name: &'static str, title: &str, description: &str) -> SchemaFile {
    let mut schema = schema_for::<Vec<T>>();
    schema.insert("title".to_owned(), title.into());
    schema.insert("description".to_owned(), description.into());
    render(name, &schema)
}

fn render(name: &'static str, schema: &Schema) -> SchemaFile {
    let mut contents =
        serde_json::to_string_pretty(schema).expect("a schema is a JSON value, and prints");
    contents.push('\n');
    SchemaFile { name, contents }
}
