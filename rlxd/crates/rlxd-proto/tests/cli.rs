//! #7: the rlx CLI's `--json --schema-version 1` documents (`rlxd_proto::cli`), against what
//! rlx prints. `tests/fixtures/cli_envelope/` at the repo's root holds each command's bare
//! `--json` on fixed inputs (tests/cli_envelope_fixtures.py); wrapped as rlx wraps it, each
//! validates against its `cli-<command>.json`, `date-time` formats asserted, and reads as its
//! type. A refusal validates against every one of them.

use std::fs;
use std::path::{Path, PathBuf};

use rlxd_proto::cli::{
    AccountsListData, BoardData, CheckStatus, CliEnvelope, CliOutcome, DoctorData, FleetLsData,
    KeychainCode, UpgradeCheckData,
};
use serde::de::DeserializeOwned;
use serde_json::{Value, json};

fn workspace() -> &'static Path {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .and_then(Path::parent)
        .unwrap()
}

fn golden(name: &str) -> Value {
    let path: PathBuf = workspace()
        .parent()
        .unwrap()
        .join("tests")
        .join("fixtures")
        .join("cli_envelope")
        .join(format!("{name}.json"));
    let text = fs::read_to_string(&path).unwrap_or_else(|e| panic!("{}: {e}", path.display()));
    serde_json::from_str(&text).unwrap_or_else(|e| panic!("{}: {e}", path.display()))
}

fn validator(schema: &str) -> jsonschema::Validator {
    let path = workspace().join("schemas").join("v1").join(schema);
    let text = fs::read_to_string(&path).unwrap_or_else(|e| panic!("{}: {e}", path.display()));
    jsonschema::options()
        .should_validate_formats(true)
        .build(&serde_json::from_str(&text).unwrap())
        .unwrap_or_else(|e| panic!("{schema}: {e}"))
}

fn ok(data: Value) -> Value {
    json!({"schema_version": 1, "ok": true, "data": data})
}

/// `document` validates against `schema`, and reads as `CliEnvelope<T>`: its data, a
/// `T`.
fn reads<T: DeserializeOwned>(schema: &str, document: &Value) -> T {
    if let Err(error) = validator(schema).validate(document) {
        panic!("{schema}: {error}\n{document:#}");
    }
    let read: CliEnvelope<T> = serde_json::from_value(document.clone())
        .unwrap_or_else(|e| panic!("{schema}: {e}\n{document:#}"));
    match read.outcome {
        CliOutcome::Ok { data, .. } => data,
        CliOutcome::Err { error, .. } => panic!("{schema}: an error, {error:?}"),
    }
}

#[test]
fn every_commands_document_as_rlx_prints_it_validates_and_reads_as_its_type() {
    let accounts: AccountsListData = reads("cli-accounts-list.json", &ok(golden("accounts-list")));
    assert_eq!(
        accounts
            .accounts
            .iter()
            .map(|row| row.keychain)
            .collect::<Vec<_>>(),
        [KeychainCode::Ok, KeychainCode::Locked]
    );
    let board: BoardData = reads("cli-board.json", &ok(golden("board")));
    assert_eq!(board.tasks[0].number, Some(7));
    assert_eq!(board.events[0].payload.text, "#7 is yours");
    let doctor: DoctorData = reads(
        "cli-doctor.json",
        &ok(json!({"checks": golden("doctor"), "fixes": ["created the rlx home"]})),
    );
    assert_eq!(doctor.checks[3].status, CheckStatus::Fail);
    assert_eq!(doctor.fixes, ["created the rlx home"]);
    let fleet: FleetLsData = reads("cli-fleet-ls.json", &ok(golden("fleet-ls")));
    assert_eq!(fleet.agents[0].agent.id, "agt_manager");
    assert!(fleet.agents[0].held);
    assert_eq!(fleet.agents[1].agent.exit_status, Some(0));
    let upgrade: UpgradeCheckData = reads("cli-upgrade-check.json", &ok(golden("upgrade-check")));
    assert_eq!(upgrade.update_available, Some(true));
    assert_eq!(upgrade.ptys[0].pty_id.as_deref(), Some("p1"));
}

#[test]
fn a_refusal_validates_against_every_commands_schema_and_data_with_it_does_not() {
    let refused = json!({"schema_version": 1, "ok": false, "error": {
        "code": "no_versioned_form", "message": "`task list` has no --schema-version 1 form yet",
        "hint": "leave out --schema-version for its bare --json",
        "detail": {"command": "task list"}, "ref": "an extra field"}});
    for schema in [
        "cli-accounts-list.json",
        "cli-board.json",
        "cli-doctor.json",
        "cli-fleet-ls.json",
        "cli-upgrade-check.json",
    ] {
        assert!(validator(schema).is_valid(&refused), "{schema}");
        let mut both = refused.clone();
        both["data"] = json!({});
        assert!(
            !validator(schema).is_valid(&both),
            "{schema}: data beside an error"
        );
        let mut empty = refused.clone();
        empty["error"]["message"] = json!("");
        assert!(
            !validator(schema).is_valid(&empty),
            "{schema}: an empty message"
        );
    }
    let read: CliEnvelope<DoctorData> = serde_json::from_value(refused).unwrap();
    assert!(
        matches!(read.outcome, CliOutcome::Err { error, .. } if error.code == "no_versioned_form")
    );
}

#[test]
fn a_keychain_code_is_one_of_the_six_and_a_seventh_is_refused() {
    let mut document = ok(golden("accounts-list"));
    for code in ["ok", "locked", "denied", "timeout", "failed", "none"] {
        document["data"]["accounts"][0]["keychain"] = json!(code);
        let _: AccountsListData = reads("cli-accounts-list.json", &document);
    }
    document["data"]["accounts"][0]["keychain"] = json!("open");
    assert!(!validator("cli-accounts-list.json").is_valid(&document));
    assert!(serde_json::from_value::<CliEnvelope<AccountsListData>>(document).is_err());
}

#[test]
fn every_projects_lines_are_a_snapshot_a_removed_project_or_the_synced_line() {
    use rlxd_proto::cli::FleetLsEveryProjectLine;
    let schema = "cli-fleet-ls-every-project.json";
    let snapshot: FleetLsEveryProjectLine = reads(schema, &ok(golden("fleet-ls")));
    assert!(matches!(snapshot, FleetLsEveryProjectLine::Snapshot(data) if data.agents.len() == 2));
    let removed: FleetLsEveryProjectLine = reads(
        schema,
        &ok(json!({"project": {"id": "prj_gone"}, "codename": "amber-otter", "removed": true})),
    );
    assert!(
        matches!(removed, FleetLsEveryProjectLine::Removed(gone) if gone.project.id == "prj_gone")
    );
    let synced: FleetLsEveryProjectLine =
        reads(schema, &ok(json!({"synced": true, "projects": 3})));
    assert!(matches!(synced, FleetLsEveryProjectLine::Synced(said) if said.projects == 3));
    // None passes for another: a removed line with removed false, a synced line with no count,
    // a project's snapshot with no agents.
    for broken in [
        json!({"project": {"id": "prj_gone"}, "codename": null, "removed": false}),
        json!({"synced": true}),
        {
            let mut no_agents = golden("fleet-ls");
            no_agents.as_object_mut().unwrap().remove("agents");
            no_agents
        },
    ] {
        assert!(
            !validator(schema).is_valid(&ok(broken.clone())),
            "{broken:#}"
        );
    }
}
