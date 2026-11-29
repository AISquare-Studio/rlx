//! Where the tool-call gate takes a tool's read-only hint from (task #49; 5.1's kind rule,
//! hub #2718, ruled in #4436), through the real socket, with fake-claude standing in for
//! Claude Code on every OS.
//!
//! A run's own `system/init` decides when its tool carries a hint. Real Claude Code's
//! carries none (spike #5's e2), and then the hint is the run's OWN account's latest
//! listing with no model turn (`mcp_status`, capability `connectors.no_turn`), else none:
//! `null`, a write. The ledger (`run.get`'s `calls[]`) keeps the hint and its source.
//!
//! Two accounts, as the brain's `accounts` would list them (`RLXD_TEST_ACCOUNTS`): slot 1,
//! the plain one rlxd runs on, and slot 2, a managed one with homes of its own. Each
//! account's listing is its config dir's `fake-connectors.json`, which a refresh reads
//! (`mcp-accounts`). The runs then play fake-claude's gate scenarios, named by their
//! prompt, with rlxd as their hook (`RLXD_TEST_HOOK`): `bare-read` (init with no
//! annotations, as 2.1.332's), `bare-relisted` (the same with one Slack tool more) and
//! `slack-read` (init annotated, the read tool `readOnlyHint: true`). Each makes one call
//! of the read tool, which only a read-only hint lets a `widget_refresh` run make.

mod common;

use std::path::{Path, PathBuf};
use std::thread;
use std::time::{Duration, Instant};

use common::runs::{home_with_scenario_file_in, run_id};
use common::{TestHome, assert_valid};
use serde_json::{Value, json};

const SLACK: &str = "claude.ai Slack";

/// fake-claude's one call, of the read tool.
const CALL_ID: &str = "toolu_01FakeGateCall000000000001";
const READ: &str = "mcp__claude_ai_Slack__slack_search_public";

const MARK_1: &str = "mark-of-slot-1";
const MARK_2: &str = "mark-of-slot-2";

/// Slack's `mcp_status` row, `connected`, with the gate scenarios' three tools, the read
/// tool `readOnly: true` when `read_only` (else, as `mcp_status` gives a tool marked
/// `readOnlyHint: false` and one marked nothing alike, `{}`), and `more` besides.
fn slack(read_only: bool, more: &[&str]) -> Value {
    let read = if read_only {
        json!({"name": "slack_search_public", "annotations": {"readOnly": true}})
    } else {
        json!({"name": "slack_search_public", "annotations": {}})
    };
    let mut tools = vec![
        json!({"name": "send_message", "annotations": {}}),
        read,
        json!({"name": "slack_read_canvas", "annotations": {}}),
    ];
    tools.extend(
        more.iter()
            .map(|name| json!({"name": name, "annotations": {}})),
    );
    json!([{"name": SLACK, "status": "connected", "source": "claudeai", "tools": tools}])
}

/// #4556's rows: the connector, listing `connector` (of the gate scenarios' tools, by
/// their own names) with no `readOnly`, and beside it a local server Claude Code names as
/// it does (`claude_ai_Slack`), listing the read tool read-only.
fn look_alike(connector: &[&str]) -> Value {
    let tools: Vec<Value> = connector
        .iter()
        .map(|name| json!({"name": name, "annotations": {}}))
        .collect();
    json!([
        {"name": SLACK, "status": "connected", "source": "claudeai", "tools": tools},
        {"name": "claude_ai_Slack", "status": "connected", "source": "local",
            "tools": [{"name": "slack_search_public", "annotations": {"readOnly": true}}]},
    ])
}

/// Gmail alone, `connected`: an account with no Slack. (A list of no server never
/// settles, so its read would fail.)
fn no_slack() -> Value {
    json!([{"name": "claude.ai Gmail", "status": "connected", "source": "claudeai",
        "tools": [{"name": "gmail_search", "annotations": {"readOnly": true}}]}])
}

/// The two accounts' homes in a test home.
struct Accounts {
    plain: PathBuf,
    managed: PathBuf,
    managed_tmp: PathBuf,
    listed: PathBuf,
    usage: PathBuf,
}

impl Accounts {
    fn of(root: &Path) -> Self {
        Self {
            plain: root.join("user-home").join(".claude"),
            managed: root.join("account-2"),
            managed_tmp: root.join("account-2-tmp"),
            listed: root.join("accounts.json"),
            usage: root.join("usage.json"),
        }
    }

    /// Writes `rows` as `slot`'s connectors, as its next listing gives them.
    fn set(&self, slot: u32, rows: &Value) {
        let dir = if slot == 1 {
            &self.plain
        } else {
            &self.managed
        };
        std::fs::create_dir_all(dir).unwrap();
        std::fs::write(dir.join("fake-connectors.json"), rows.to_string()).unwrap();
    }

    /// The brain's list, slots 1 and 2, and its usage: none.
    fn list(&self) {
        let listed = json!([
            {"slot": 1, "label": "main", "login": MARK_1},
            {"slot": 2, "label": "work", "config_dir": self.managed,
                "tmp_dir": self.managed_tmp, "login": MARK_2},
        ]);
        std::fs::write(&self.listed, listed.to_string()).unwrap();
        std::fs::write(&self.usage, json!({"accounts": []}).to_string()).unwrap();
    }
}

/// A home whose rlxd runs the gate scenarios with rlxd as their hook, on slot 1 (rlxd's
/// own environment names no `CLAUDE_CONFIG_DIR`), its accounts' listings `one` and `two`,
/// read once with no turn when `no_turn`, else not at all (a release build's rlxd);
/// `seeded`, when given, is rlxd's own `connectors.json` before it starts.
fn hint_home(
    one: &Value,
    two: &Value,
    no_turn: bool,
    seeded: Option<&Value>,
) -> (TestHome, Accounts) {
    let root = TestHome::new();
    let accounts = Accounts::of(root.root());
    accounts.set(1, one);
    accounts.set(2, two);
    accounts.list();
    if let Some(saved) = seeded {
        std::fs::create_dir_all(root.root().join("rlxd")).unwrap();
        std::fs::write(
            root.root().join("rlxd").join("connectors.json"),
            saved.to_string(),
        )
        .unwrap();
    }
    let listed = accounts.listed.to_str().unwrap().to_owned();
    let usage = accounts.usage.to_str().unwrap().to_owned();
    let mut envs = vec![
        ("RLXD_TEST_ACCOUNTS", listed.as_str()),
        ("RLXD_TEST_USAGE", usage.as_str()),
        ("RLXD_TEST_CONNECTOR_MAP_MS", "off"),
        ("RLXD_TEST_HOOK", "1"),
        ("CLAUDE_CONFIG_DIR", ""),
    ];
    if no_turn {
        envs.push(("RLXD_TEST_CONNECTORS_NO_TURN", "1"));
    }
    let home = home_with_scenario_file_in(root, "mcp-accounts", &envs);
    if no_turn {
        refresh(&home);
    }
    // Every run from here on plays the gate scenario its prompt names.
    std::fs::write(home.root().join("scenario"), "gate").unwrap();
    common::eventually("the pairing call is gone", || home.app_clients() == 0);
    (home, accounts)
}

/// A refresh of every account's connectors with no turn, which must succeed.
fn refresh(home: &TestHome) {
    let before = std::fs::read_to_string(home.root().join("scenario")).unwrap();
    std::fs::write(home.root().join("scenario"), "mcp-accounts").unwrap();
    let run = home.rlxd(&["call", "connectors.list", r#"{"refresh": true}"#]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    assert_eq!(run.data()["from"], "listing", "{run:?}");
    std::fs::write(home.root().join("scenario"), before).unwrap();
}

/// An app connection, held while this lives: an `rlxd events --as-app` capture.
struct App {
    capture: std::process::Child,
}

impl App {
    fn open(home: &TestHome) -> Self {
        let before = home.app_clients();
        let capture = home.spawn(&[
            "events",
            "--as-app",
            "--topics",
            "daemon",
            "--follow",
            "--timeout",
            "300",
        ]);
        common::eventually("the app is connected", || home.app_clients() > before);
        Self { capture }
    }
}

impl Drop for App {
    fn drop(&mut self) {
        let _ = self.capture.kill();
        let _ = self.capture.wait();
    }
}

/// A `widget_refresh` run of the gate scenario `scenario`, mounting Slack, pinned to
/// `account` when given (else on slot 1, rlxd's own).
fn refresh_run(scenario: &str, account: Option<u32>) -> Value {
    let mut params = json!({"kind": "widget_refresh", "prompt": scenario,
        "mount": {"kind": "connectors", "connectors": [SLACK]}});
    if let Some(slot) = account {
        params["account"] = json!(slot);
    }
    params
}

fn seq(home: &TestHome) -> u64 {
    home.status()["seq"].as_u64().unwrap()
}

/// `run.start params`, which must succeed: the run's id.
fn start(home: &TestHome, params: &Value) -> String {
    let id = run_id();
    let mut params = params.clone();
    params["run_id"] = json!(id);
    let run = home.rlxd(&["call", "run.start", &params.to_string()]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    id
}

/// The run events rlxd holds after `since`.
fn replay(home: &TestHome, since: u64) -> Vec<Value> {
    let run = home.rlxd(&["events", "--topics", "run", "--since", &since.to_string()]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    run.lines()
}

/// Run `id`'s events after `since`, of `type`.
fn of(events: &[Value], id: &str, r#type: &str) -> Vec<Value> {
    events
        .iter()
        .filter(|e| e["data"]["run_id"] == id && e["type"] == r#type)
        .cloned()
        .collect()
}

/// Waits until the replay after `since` satisfies `done`: the events so far.
fn wait_until(
    home: &TestHome,
    since: u64,
    what: &str,
    done: impl Fn(&[Value]) -> bool,
) -> Vec<Value> {
    let deadline = Instant::now() + Duration::from_secs(60);
    loop {
        let events = replay(home, since);
        if done(&events) {
            return events;
        }
        assert!(Instant::now() < deadline, "never: {what}: {events:#?}");
        thread::sleep(Duration::from_millis(100));
    }
}

/// Waits until run `id` ends: the events so far.
fn end_of(home: &TestHome, since: u64, id: &str) -> Vec<Value> {
    wait_until(home, since, &format!("the end of {id}"), |events| {
        ["run.done", "run.failed", "run.needs_you"]
            .iter()
            .any(|end| !of(events, id, end).is_empty())
    })
}

/// Run `id`'s one ledger entry, as `run.get` gives it, the reply valid.
fn entry(home: &TestHome, id: &str) -> Value {
    let run = home.rlxd(&["call", "run.get", &json!({"run_id": id}).to_string()]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    let data = run.data();
    assert_valid("run-get-reply.json", &data);
    let calls = data["calls"].as_array().cloned().unwrap_or_default();
    assert_eq!(calls.len(), 1, "{calls:#?}");
    assert_eq!(calls[0]["call_id"], CALL_ID);
    assert_eq!(calls[0]["tool"], READ);
    calls[0].clone()
}

/// Starts `params` with the app connected: its call must reach the app as
/// `run.tool_call`, which allows it, and the tool runs. Its ledger entry.
fn reaches_the_app(home: &TestHome, params: &Value) -> Value {
    let since = seq(home);
    let id = start(home, params);
    wait_until(home, since, "the call reaches the app", |events| {
        !of(events, &id, "run.tool_call").is_empty()
    });
    let params = json!({"run_id": id, "call_id": CALL_ID, "decision": "allow", "reason": "a read"});
    let decided = home.rlxd(&["call", "--as-app", "run.decide", &params.to_string()]);
    assert_eq!(decided.code(), Some(0), "{decided:?}");
    let events = end_of(home, since, &id);
    let decisions = of(&events, &id, "run.tool_decided");
    assert_eq!(decisions.len(), 1, "{events:#?}");
    assert_eq!(decisions[0]["data"]["by"], "app");
    let entry = entry(home, &id);
    assert_eq!(entry["decision"], "allow", "{entry:#}");
    assert_eq!(entry["state"], "ok", "{entry:#}");
    entry
}

/// Starts `params` with the app connected: its call must be denied by rlxd's kind rule
/// at once, the app never asked. Its ledger entry.
fn denied_as_a_write(home: &TestHome, params: &Value) -> Value {
    let since = seq(home);
    let id = start(home, params);
    let events = end_of(home, since, &id);
    assert!(of(&events, &id, "run.tool_call").is_empty(), "{events:#?}");
    let decisions = of(&events, &id, "run.tool_decided");
    assert_eq!(decisions.len(), 1, "{events:#?}");
    assert_eq!(decisions[0]["data"]["by"], "rlxd");
    assert_eq!(decisions[0]["data"]["decision"], "deny");
    let reason = decisions[0]["data"]["reason"].as_str().unwrap();
    assert!(reason.contains("not marked read-only"), "{reason}");
    let entry = entry(home, &id);
    assert_eq!(entry["by"], "rlxd", "{entry:#}");
    entry
}

/// Asserts `entry` keeps the hint `read_only_hint` (`None`: absent, a write) from `from`.
fn hinted(entry: &Value, read_only_hint: Option<bool>, from: &str) {
    assert_eq!(entry["hint_from"], from, "{entry:#}");
    match read_only_hint {
        Some(hint) => assert_eq!(entry["read_only_hint"], hint, "{entry:#}"),
        None => assert!(entry.get("read_only_hint").is_none(), "{entry:#}"),
    }
}

#[test]
fn an_init_with_no_annotations_takes_the_hint_from_the_runs_own_accounts_listing() {
    // Slot 1 lists the read tool read-only; slot 2 lists it with no readOnly.
    let (home, accounts) = hint_home(&slack(true, &[]), &slack(false, &[]), true, None);
    let _app = App::open(&home);
    // Slot 1's run: through to the app as a read, from slot 1's listing.
    let entry = reaches_the_app(&home, &refresh_run("bare-read", None));
    hinted(&entry, Some(true), "listing");
    // Slot 2's own listing says no readOnly: a write, though slot 1's says true.
    let entry = denied_as_a_write(&home, &refresh_run("bare-read", Some(2)));
    hinted(&entry, None, "listing");
    // An init's own hint decides over the listing's.
    let entry = reaches_the_app(&home, &refresh_run("slack-read", Some(2)));
    hinted(&entry, Some(true), "init");
    // Slot 2 lists no Slack at all now: nothing of its own, and slot 1's true still
    // doesn't count for it.
    accounts.set(2, &no_slack());
    refresh(&home);
    let entry = denied_as_a_write(&home, &refresh_run("bare-read", Some(2)));
    hinted(&entry, None, "none");
    // Slot 1's run still takes slot 1's.
    let entry = reaches_the_app(&home, &refresh_run("bare-read", None));
    hinted(&entry, Some(true), "listing");
}

#[test]
fn a_server_an_init_lists_with_other_tools_has_no_listing_hint_until_listed_again() {
    let (home, _accounts) = hint_home(&slack(true, &[]), &no_slack(), true, None);
    let _app = App::open(&home);
    // The run's own init lists Slack with one tool more than the listing: not taken.
    let entry = denied_as_a_write(&home, &refresh_run("bare-relisted", None));
    hinted(&entry, None, "none");
    // That init listed Slack again, otherwise: the listing's entries for it are gone,
    // for a run whose init lists the three tools too.
    let entry = denied_as_a_write(&home, &refresh_run("bare-read", None));
    hinted(&entry, None, "none");
    // Listed again: taken again.
    refresh(&home);
    let entry = reaches_the_app(&home, &refresh_run("bare-read", None));
    hinted(&entry, Some(true), "listing");
}

#[test]
fn with_no_turn_off_no_listing_is_taken_and_the_hint_is_a_write() {
    // A listing a test build kept, seeded: a release rlxd (no connectors.no_turn) takes
    // none of it.
    let tool = |name: &str, hint: Option<bool>| json!({"name": name, "read_only_hint": hint});
    let seeded = json!({"listed": true, "accounts": {"1": {
        "label": "main", "login": MARK_1, "as_of": "2026-11-28T10:00:00Z", "from": "listing",
        "connectors": [{"id": SLACK, "source": "claude.ai", "status": "connected",
            "tools": [tool(READ, Some(true))]}],
        "listing": {"as_of": "2026-11-28T10:00:00Z", "login": MARK_1, "servers": {
            SLACK: {"source": "claudeai", "tools": {
                "mcp__claude_ai_Slack__send_message": null,
                READ: true,
                "mcp__claude_ai_Slack__slack_read_canvas": null}}}}}}});
    let (home, _accounts) = hint_home(&slack(true, &[]), &no_slack(), false, Some(&seeded));
    let capabilities = home.status()["capabilities"].clone();
    assert!(
        !capabilities
            .as_array()
            .unwrap()
            .iter()
            .any(|c| c == "connectors.no_turn"),
        "{capabilities}"
    );
    let _app = App::open(&home);
    let entry = denied_as_a_write(&home, &refresh_run("bare-read", None));
    hinted(&entry, None, "none");
    // An annotated init still decides by its own hint.
    let entry = reaches_the_app(&home, &refresh_run("slack-read", None));
    hinted(&entry, Some(true), "init");
}

#[test]
fn a_look_alike_servers_read_only_never_counts_for_the_connectors_tool() {
    let (home, accounts) = hint_home(&slack(true, &[]), &no_slack(), true, None);
    let _app = App::open(&home);
    // The control: the connector's own row says read-only, so a read.
    let entry = reaches_the_app(&home, &refresh_run("bare-read", None));
    hinted(&entry, Some(true), "listing");
    // 7a: the connector lists the read tool with no readOnly, the look-alike with it.
    // 7b: the connector doesn't list it at all. Either way a write, from no source.
    let three = ["send_message", "slack_search_public", "slack_read_canvas"];
    for connector in [&three[..], &["send_message", "slack_read_canvas"][..]] {
        accounts.set(1, &look_alike(connector));
        refresh(&home);
        let saved: Value = serde_json::from_str(
            &std::fs::read_to_string(home.root().join("rlxd").join("connectors.json")).unwrap(),
        )
        .unwrap();
        let listing = &saved["accounts"]["1"]["listing"]["servers"];
        assert!(
            listing[SLACK]["tools"].get(READ).is_none(),
            "{connector:?}: {listing:#}"
        );
        let entry = denied_as_a_write(&home, &refresh_run("bare-read", None));
        hinted(&entry, None, "none");
    }
}

#[test]
fn a_call_open_as_its_run_ends_keeps_its_hint_in_the_ledger() {
    let (home, _accounts) = hint_home(&slack(true, &[]), &no_slack(), true, None);
    let _app = App::open(&home);
    let since = seq(&home);
    let id = start(&home, &refresh_run("bare-read", None));
    wait_until(&home, since, "the call reaches the app", |events| {
        !of(events, &id, "run.tool_call").is_empty()
    });
    let cancel = home.rlxd(&["call", "run.cancel", &json!({"run_id": id}).to_string()]);
    assert_eq!(cancel.code(), Some(0), "{cancel:?}");
    let events = end_of(&home, since, &id);
    let decisions = of(&events, &id, "run.tool_decided");
    assert_eq!(decisions.len(), 1, "{events:#?}");
    assert_eq!(decisions[0]["data"]["by"], "rlxd");
    // The run's end denies it (on Windows, the hook's connection may end first: the same
    // call, the same hint).
    if cfg!(unix) {
        assert_eq!(
            decisions[0]["data"]["reason"], "the run ended before the call was decided",
            "{events:#?}"
        );
    }
    let entry = entry(&home, &id);
    assert_eq!(entry["decision"], "deny", "{entry:#}");
    assert_eq!(entry["state"], "decided", "{entry:#}");
    hinted(&entry, Some(true), "listing");
}
