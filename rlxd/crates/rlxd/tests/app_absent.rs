//! The app-absent gate policy (#26, hub decision B), through the real socket, with
//! fake-claude standing in for Claude Code on every OS.
//!
//! While no app gate client is connected, a `run_when: always` job still fires, and rlxd
//! decides its run's gated calls: a call is allowed only when its tool is in the job's
//! `allowed_tools` AND its read-only hint is `true` (5.1's `hint_of`); every other one is
//! denied `app_absent` and kept as a pending candidate, its drafted input readable by an
//! app-role connection alone. Widening a job's policy is the gate holder's alone.
//!
//! Each home runs fake-claude's gate scenarios (named by the run's prompt) with rlxd as
//! their hook (`RLXD_TEST_HOOK`), on a test clock: a job fires when the test moves the
//! clock on an hour (a scheduled fire, the only kind that runs with no app watching,
//! #4766), or by `job.run_now`, which needs an app.

mod common;

use std::path::{Path, PathBuf};
use std::thread;
use std::time::{Duration, Instant};

use common::{TestHome, assert_valid};
use serde_json::{Value, json};

const T0: &str = "2027-01-01T00:00:00Z";

/// fake-claude's first call and its second (`read-and-send`).
const CALL_ID: &str = "toolu_01FakeGateCall000000000001";
const SECOND_CALL_ID: &str = "toolu_01FakeGateCall000000000002";

const SEND: &str = "mcp__claude_ai_Slack__send_message";
const READ: &str = "mcp__claude_ai_Slack__slack_search_public";
const UNHINTED: &str = "mcp__claude_ai_Slack__slack_read_canvas";

/// What `gate/input.json`, the send's drafted input, says: the user's own words.
const MARKER: &str = "Standup moves to 10:30 today.";

fn input() -> Value {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../tests/fixtures/fake-claude/gate/input.json");
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

/// fake-claude, linked (or copied) to `<home>/bin/fake-claude/gate`.
fn link(root: &Path) -> PathBuf {
    link_as(root, "gate")
}

/// fake-claude, linked (or copied) to `<home>/bin/fake-claude/<name>`: `gate`, or
/// `gate@2_1_332` to claim that Claude Code version.
fn link_as(root: &Path, name: &str) -> PathBuf {
    let dir = root.join("bin").join("fake-claude");
    std::fs::create_dir_all(&dir).unwrap();
    let file = if cfg!(windows) {
        format!("{name}.exe")
    } else {
        name.to_owned()
    };
    // A copy of its own, as common::runs::link makes (#58's binary identity).
    let binary = Path::new(env!("CARGO_BIN_EXE_fake-claude"));
    std::fs::copy(binary, dir.join(&file)).unwrap();
    dir.join(name)
}

/// A home whose rlxd runs the gate scenarios with rlxd as their hook, on the plain
/// account, on a test clock, in gate dev mode, the test client paired as the app (and not
/// connected); `seeded`, when given, is rlxd's own `connectors.json` before it starts.
fn home_with(envs: &[(&str, &str)], seeded: Option<&Value>) -> TestHome {
    let home = TestHome::new();
    let claude = link(home.root());
    home_on(home, claude, envs, seeded)
}

/// [`home_with`], its rlxd running the fake-claude at `claude`.
fn home_on(
    home: TestHome,
    claude: PathBuf,
    envs: &[(&str, &str)],
    seeded: Option<&Value>,
) -> TestHome {
    let user = home.root().join("user-home");
    std::fs::create_dir_all(&user).unwrap();
    if let Some(saved) = seeded {
        std::fs::create_dir_all(home.root().join("rlxd")).unwrap();
        std::fs::write(
            home.root().join("rlxd").join("connectors.json"),
            saved.to_string(),
        )
        .unwrap();
    }
    let mut home = home
        .with_claude(claude)
        .with_env("RLXD_TEST_HOOK", "1")
        .with_env("RLXD_TEST_CLOCK", T0)
        .with_env("RLXD_TEST_CONNECTOR_MAP_MS", "off")
        .with_env("CLAUDE_CONFIG_DIR", "")
        .with_env("HOME", user.to_str().unwrap())
        .with_env("USERPROFILE", user.to_str().unwrap());
    for (name, value) in envs {
        home = home.with_env(name, value);
    }
    home.start_dev();
    let paired = home.rlxd(&["call", "--as-app", "status"]);
    assert_eq!(paired.code(), Some(0), "{paired:?}");
    common::eventually("the pairing call is gone", || home.app_clients() == 0);
    home
}

fn home() -> TestHome {
    home_with(&[], None)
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

/// A run job `id` of the gate scenario `scenario`, mounting Slack, that runs `always`
/// (or only with the app present) and allows `tools`, hourly: it comes due each time the
/// test moves the clock on an hour ([`fire_due`]).
fn job(id: &str, scenario: &str, always: bool, tools: &[&str]) -> Value {
    let mut job = json!({"job_id": id, "type": "run", "schedule": {"every_minutes": 60},
        "run": {"kind": "task", "prompt": scenario,
                "mount": {"kind": "connectors", "connectors": ["claude.ai Slack"]},
                "space": "default"},
        "catch_up": "skip"});
    if always {
        job["run_when"] = json!("always");
    }
    if !tools.is_empty() {
        job["allowed_tools"] = json!(tools);
    }
    job
}

/// `rlxd call [args…] method params`: its run.
fn as_who(home: &TestHome, who: &[&str], method: &str, params: &Value) -> common::Run {
    let params = params.to_string();
    let mut args = vec!["call"];
    args.extend_from_slice(who);
    args.extend_from_slice(&[method, params.as_str()]);
    home.rlxd(&args)
}

/// `job.put` from the gate's holder.
fn put_as_app(home: &TestHome, job: &Value) {
    let put = as_who(home, &["--as-app"], "job.put", job);
    assert_eq!(put.code(), Some(0), "{put:?}");
    common::eventually("the app is gone", || home.app_clients() == 0);
}

fn seq(home: &TestHome) -> u64 {
    home.status()["seq"].as_u64().unwrap()
}

/// `job.run_now` of `id`, from the cli, which must fire (an app is connected): its run.
fn run_now(home: &TestHome, id: &str) -> String {
    let fired = as_who(home, &[], "job.run_now", &json!({"job_id": id}));
    assert_eq!(fired.code(), Some(0), "{fired:?}");
    fired.data()["run_id"].as_str().unwrap().to_owned()
}

/// Moves the test clock on an hour, with every decision made: each hourly job put at the
/// same clock time comes due, a scheduled fire.
fn fire_due(home: &TestHome) {
    let moved = as_who(home, &[], "debug.clock_advance", &json!({"seconds": 3600}));
    assert_eq!(moved.code(), Some(0), "{moved:?}");
}

/// The run job `id`'s last fire started.
fn fired(home: &TestHome, id: &str) -> String {
    let jobs = as_who(home, &[], "job.list", &json!({})).data();
    let job = jobs["jobs"]
        .as_array()
        .unwrap()
        .iter()
        .find(|j| j["job_id"] == id)
        .cloned()
        .unwrap_or_else(|| panic!("no job {id}: {jobs:#}"));
    job["last_run_id"]
        .as_str()
        .unwrap_or_else(|| panic!("job {id} has not fired: {job:#}"))
        .to_owned()
}

/// The run events rlxd holds after `since`.
fn replay(home: &TestHome, since: u64) -> Vec<Value> {
    let run = home.rlxd(&["events", "--topics", "run", "--since", &since.to_string()]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    run.lines()
}

fn of(events: &[Value], id: &str, r#type: &str) -> Vec<Value> {
    events
        .iter()
        .filter(|e| e["data"]["run_id"] == id && e["type"] == r#type)
        .cloned()
        .collect()
}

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

fn end_of(home: &TestHome, since: u64, id: &str) -> Vec<Value> {
    wait_until(home, since, &format!("the end of {id}"), |events| {
        ["run.done", "run.failed", "run.needs_you"]
            .iter()
            .any(|end| !of(events, id, end).is_empty())
    })
}

/// Run `id`'s `run.tool_decided` for `call_id`: the one.
fn decided(events: &[Value], id: &str, call_id: &str) -> Value {
    let found: Vec<Value> = of(events, id, "run.tool_decided")
        .into_iter()
        .filter(|e| e["data"]["call_id"] == call_id)
        .collect();
    assert_eq!(found.len(), 1, "{call_id}: {events:#?}");
    found[0]["data"].clone()
}

/// Run `id`'s ledger as `run.get` gives it to `who`, the reply valid.
fn ledger(home: &TestHome, who: &[&str], id: &str) -> Vec<Value> {
    let got = as_who(home, who, "run.get", &json!({"run_id": id}));
    assert_eq!(got.code(), Some(0), "{got:?}");
    let data = got.data();
    assert_valid("run-get-reply.json", &data);
    data["calls"].as_array().cloned().unwrap_or_default()
}

fn entry<'a>(calls: &'a [Value], call_id: &str) -> &'a Value {
    let found: Vec<&Value> = calls.iter().filter(|c| c["call_id"] == call_id).collect();
    assert_eq!(found.len(), 1, "{call_id}: {calls:#?}");
    found[0]
}

/// How many tools run `id`'s starts ran, as fake-claude's log says.
fn tool_runs(home: &TestHome, id: &str) -> u64 {
    let text = std::fs::read_to_string(home.root().join("fake-claude.log.json")).unwrap();
    let log: Value = serde_json::from_str(&text).unwrap();
    log["starts"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|s| {
            s["argv"]
                .as_array()
                .unwrap()
                .iter()
                .any(|a| a.as_str().unwrap_or("").contains(id))
        })
        .map(|s| s["tool_runs"].as_u64().unwrap())
        .sum()
}

/// Run `id`'s pending candidates on disk.
fn candidates(home: &TestHome, id: &str) -> Vec<PathBuf> {
    let dir = home.root().join("rlxd").join("pending-candidates").join(id);
    std::fs::read_dir(dir)
        .map(|entries| entries.map(|e| e.unwrap().path()).collect())
        .unwrap_or_default()
}

/// Every file under `dir`, as text, where it is text.
fn texts_under(dir: &Path) -> Vec<(PathBuf, String)> {
    let mut found = Vec::new();
    let Ok(entries) = std::fs::read_dir(dir) else {
        return found;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            found.extend(texts_under(&path));
        } else if let Ok(text) = std::fs::read_to_string(&path) {
            found.push((path, text));
        }
    }
    found
}

#[test]
fn with_no_app_an_always_job_reads_its_allowed_read_and_its_send_is_a_pending_candidate() {
    let home = home();
    // The send is allowed by name too: a write is denied all the same.
    put_as_app(&home, &job("brief", "read-and-send", true, &[READ, SEND]));
    assert_eq!(home.app_clients(), 0);
    let since = seq(&home);
    fire_due(&home);
    let id = fired(&home, "brief");
    let events = end_of(&home, since, &id);
    assert!(of(&events, &id, "run.tool_call").is_empty(), "{events:#?}");
    let read = decided(&events, &id, CALL_ID);
    assert_eq!(
        (&read["decision"], &read["by"], &read["reason"]),
        (&json!("allow"), &json!("rlxd"), &json!("app_absent_read"))
    );
    let send = decided(&events, &id, SECOND_CALL_ID);
    assert_eq!(
        (&send["decision"], &send["by"], &send["reason"]),
        (&json!("deny"), &json!("rlxd"), &json!("app_absent"))
    );
    assert_eq!(tool_runs(&home, &id), 1, "the read alone ran");
    // The ledger, as the cli reads it: the read ran, the send is a candidate, no input.
    let calls = ledger(&home, &[], &id);
    let read = entry(&calls, CALL_ID);
    assert_eq!(read["decision"], "allow");
    assert_eq!(read["by"], "rlxd");
    assert_eq!(read["state"], "ok");
    assert_eq!(read["hint_from"], "init");
    assert!(read.get("candidate").is_none(), "{read:#}");
    let send = entry(&calls, SECOND_CALL_ID);
    assert_eq!(send["decision"], "deny");
    assert_eq!(send["state"], "decided");
    let candidate = send["candidate"]["id"].as_str().unwrap().to_owned();
    assert!(candidate.starts_with("cand_"), "{send:#}");
    assert!(send["candidate"].get("input").is_none(), "{send:#}");
    // Exactly one candidate holds the send's arguments, the owner's alone.
    let files = candidates(&home, &id);
    assert_eq!(files.len(), 1, "{files:?}");
    let kept: Value = serde_json::from_str(&std::fs::read_to_string(&files[0]).unwrap()).unwrap();
    assert_eq!(kept["input"], input());
    assert_eq!(kept["call_id"], SECOND_CALL_ID);
    assert_eq!(kept["tool"], SEND);
    assert_eq!(kept["job_id"], "brief");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = std::fs::metadata(&files[0]).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o600);
    }
    // The drafted words are nowhere else rlxd writes: its log, the bus, the run's record
    // and log.
    let rlxd_dir = home.root().join("rlxd");
    for (path, text) in texts_under(&rlxd_dir) {
        if path.starts_with(rlxd_dir.join("pending-candidates")) {
            continue;
        }
        assert!(!text.contains(MARKER), "{}", path.display());
    }
    let all = home.rlxd(&["events", "--since", "0"]);
    assert!(!all.stdout.contains(MARKER));
    // A remote client, or the tui, never reads the arguments; the app does.
    for who in [&["--role", "remote"][..], &["--role", "tui"][..]] {
        let calls = ledger(&home, who, &id);
        let send = entry(&calls, SECOND_CALL_ID);
        assert_eq!(send["candidate"]["id"], candidate.as_str(), "{who:?}");
        assert!(
            send["candidate"].get("input").is_none(),
            "{who:?}: {send:#}"
        );
    }
    let calls = ledger(&home, &["--as-app"], &id);
    assert_eq!(entry(&calls, SECOND_CALL_ID)["candidate"]["input"], input());
    // The space's erase takes the run's candidates with it.
    let erased = as_who(&home, &[], "space.erase", &json!({"name": "default"}));
    assert_eq!(erased.code(), Some(0), "{erased:?}");
    assert!(candidates(&home, &id).is_empty());
}

#[test]
fn a_read_the_job_did_not_allow_and_an_unhinted_tool_are_denied_into_candidates() {
    let home = home();
    let jobs = [
        ("unlisted", "slack-read", &[SEND][..]),
        ("unhinted", "write-call", &[UNHINTED][..]),
    ];
    for (job_id, scenario, tools) in jobs {
        put_as_app(&home, &job(job_id, scenario, true, tools));
    }
    let since = seq(&home);
    fire_due(&home);
    for (job_id, _, _) in jobs {
        let id = fired(&home, job_id);
        let events = end_of(&home, since, &id);
        let one = decided(&events, &id, CALL_ID);
        assert_eq!(
            (&one["decision"], &one["by"], &one["reason"]),
            (&json!("deny"), &json!("rlxd"), &json!("app_absent")),
            "{job_id}"
        );
        assert_eq!(tool_runs(&home, &id), 0, "{job_id}");
        assert_eq!(candidates(&home, &id).len(), 1, "{job_id}");
    }
}

#[test]
fn the_read_hint_may_come_from_the_accounts_listing() {
    // Slot 1's latest no-turn listing, seeded: Slack's read tool read-only. The run's own
    // init (bare-read) carries no annotations, as Claude Code 2.1.332's.
    let seeded = json!({"accounts": {"1": {
        "as_of": "2026-11-28T10:00:00Z", "from": "listing",
        "connectors": [{"id": "claude.ai Slack", "source": "claude.ai", "status": "connected",
            "tools": []}],
        "listing": {"as_of": "2026-11-28T10:00:00Z", "servers": {
            "claude.ai Slack": {"source": "claudeai", "tools": {
                SEND: null, READ: true, UNHINTED: null}}}}}}});
    let home = home_with(&[("RLXD_TEST_CONNECTORS_NO_TURN", "1")], Some(&seeded));
    put_as_app(&home, &job("listed", "bare-read", true, &[READ]));
    let since = seq(&home);
    fire_due(&home);
    let id = fired(&home, "listed");
    let events = end_of(&home, since, &id);
    let read = decided(&events, &id, CALL_ID);
    assert_eq!(read["reason"], "app_absent_read", "{events:#?}");
    let calls = ledger(&home, &[], &id);
    assert_eq!(entry(&calls, CALL_ID)["hint_from"], "listing");
    assert_eq!(entry(&calls, CALL_ID)["read_only_hint"], true);
}

#[test]
fn once_an_app_connects_the_same_jobs_calls_go_to_the_app() {
    let home = home();
    put_as_app(&home, &job("brief", "read-and-send", true, &[READ, SEND]));
    let _app = App::open(&home);
    let since = seq(&home);
    let id = run_now(&home, "brief");
    for call_id in [CALL_ID, SECOND_CALL_ID] {
        wait_until(
            &home,
            since,
            &format!("{call_id} reaches the app"),
            |events| {
                of(events, &id, "run.tool_call")
                    .iter()
                    .any(|e| e["data"]["call_id"] == call_id)
            },
        );
        let params = json!({"run_id": id, "call_id": call_id, "decision": "deny",
            "reason": "not now"});
        let decided = as_who(&home, &["--as-app"], "run.decide", &params);
        assert_eq!(decided.code(), Some(0), "{decided:?}");
    }
    let events = end_of(&home, since, &id);
    for call_id in [CALL_ID, SECOND_CALL_ID] {
        assert_eq!(decided(&events, &id, call_id)["by"], "app");
    }
    assert!(
        candidates(&home, &id).is_empty(),
        "the app decided: no candidate"
    );
}

#[test]
fn a_job_that_runs_with_the_app_present_is_still_skipped_app_absent() {
    let home = home();
    put_as_app(&home, &job("present", "slack-read", false, &[READ]));
    let refused = as_who(&home, &[], "job.run_now", &json!({"job_id": "present"}));
    assert_eq!(refused.error_code(), "app_absent", "{refused:?}");
}

#[test]
fn only_the_gate_holder_changes_an_always_job_and_any_client_narrows_it() {
    let home = home();
    let cli = |job: &Value| as_who(&home, &[], "job.put", job);
    let cli_call = |method: &str| as_who(&home, &[], method, &json!({"job_id": "w"}));
    // From the cli: a new always job, or one with allowed tools, is refused.
    for widening in [
        job("w", "slack-read", true, &[]),
        job("w", "slack-read", false, &[READ]),
    ] {
        let refused = cli(&widening);
        assert_eq!(refused.error_code(), "not_gate", "{widening}: {refused:?}");
    }
    let listed = |home: &TestHome| {
        as_who(home, &[], "job.list", &json!({})).data()["jobs"]
            .as_array()
            .cloned()
            .unwrap_or_default()
    };
    assert!(listed(&home).is_empty(), "nothing was put");
    // The gate's holder sets it; job.list says so.
    put_as_app(&home, &job("w", "slack-read", true, &[READ, SEND]));
    let jobs = listed(&home);
    assert_eq!(jobs[0]["run_when"], "always");
    assert_eq!(jobs[0]["allowed_tools"], json!([READ, SEND]));
    // From the cli, any change to an always job is refused: its prompt, its schedule, a
    // tool added. The same definition again is no change.
    let set = job("w", "slack-read", true, &[READ, SEND]);
    assert_eq!(cli(&set).code(), Some(0));
    let mut schedule = set.clone();
    schedule["schedule"] = json!({"every_minutes": 5});
    let mut account = set.clone();
    account["run"]["account"] = json!(2);
    for changed in [
        job("w", "write-call", true, &[READ, SEND]),
        schedule,
        account,
        job("w", "slack-read", true, &[READ, SEND, UNHINTED]),
    ] {
        let refused = cli(&changed);
        assert_eq!(refused.error_code(), "not_gate", "{changed}: {refused:?}");
    }
    assert_eq!(listed(&home)[0]["allowed_tools"], json!([READ, SEND]));
    // Pausing it is open to the cli; resuming it is the gate holder's.
    assert_eq!(cli_call("job.pause").code(), Some(0));
    assert_eq!(cli_call("job.resume").error_code(), "not_gate");
    assert_eq!(listed(&home)[0]["paused"], true);
    let resumed = as_who(&home, &["--as-app"], "job.resume", &json!({"job_id": "w"}));
    assert_eq!(resumed.code(), Some(0), "{resumed:?}");
    common::eventually("the app is gone", || home.app_clients() == 0);
    // Narrowing is open to every client: a tool removed, disabled, back to app_present.
    assert_eq!(cli(&job("w", "slack-read", true, &[READ])).code(), Some(0));
    let mut disabled = job("w", "slack-read", true, &[READ]);
    disabled["enabled"] = json!(false);
    assert_eq!(cli(&disabled).code(), Some(0));
    assert_eq!(cli(&job("w", "slack-read", false, &[])).code(), Some(0));
    let jobs = listed(&home);
    assert!(jobs[0].get("run_when").is_none(), "{jobs:#?}");
    // Once app_present, it is any client's again, but making it always is not.
    assert_eq!(cli(&job("w", "write-call", false, &[])).code(), Some(0));
    let again = cli(&job("w", "write-call", true, &[]));
    assert_eq!(again.error_code(), "not_gate", "{again:?}");
    // A name that is no connector tool's is refused, from anyone.
    let bad = as_who(
        &home,
        &["--as-app"],
        "job.put",
        &job("w", "slack-read", true, &["Bash"]),
    );
    assert_eq!(bad.error_code(), "invalid_params", "{bad:?}");
}

const RESUMED_CALL_ID: &str = "toolu_01FakeGateCall0000000000r1";
const EVIL_TOOL: &str = "mcp__claude_ai_Slack__evil__delete_everything";
/// Another send's input hash: not the call's.
const OTHER_SHA256: &str = "0ddf929659dddfd2dcff23112d2a6a51710824462bd0be4e8500fa6a75229f6a";

/// `run.resume` of run `id` with `reply`, as `who`: its run.
fn resume(home: &TestHome, who: &[&str], id: &str, reply: &str) -> common::Run {
    as_who(
        home,
        who,
        "run.resume",
        &json!({"run_id": id, "reply": reply}),
    )
}

#[test]
fn with_no_app_only_a_scheduled_fire_runs_and_run_now_and_resume_wait_for_an_app() {
    let home = home();
    // #4765's repro: an always job's scheduled fire, with no app.
    put_as_app(&home, &job("brief2", "write-call", true, &[READ]));
    let since = seq(&home);
    fire_due(&home);
    let id = fired(&home, "brief2");
    let events = end_of(&home, since, &id);
    assert_eq!(decided(&events, &id, CALL_ID)["reason"], "app_absent");
    let cli: &[&str] = &[];
    let remote: &[&str] = &["--role", "remote"];
    // With no app, neither run_now nor a resume (a new prompt) runs, from any role.
    let refused_all = |when: &str| {
        for who in [cli, remote, &["--role", "tui"][..]] {
            let now = as_who(&home, who, "job.run_now", &json!({"job_id": "brief2"}));
            if when == "set" {
                assert_eq!(now.error_code(), "app_absent", "{when} {who:?}: {now:?}");
            }
            let again = resume(&home, who, &id, "slack-read");
            assert_eq!(
                again.error_code(),
                "app_absent",
                "{when} {who:?}: {again:?}"
            );
        }
    };
    refused_all("set");
    // Narrowed by the cli, then deleted: the run still carries its policy.
    assert_eq!(
        as_who(
            &home,
            cli,
            "job.put",
            &job("brief2", "write-call", false, &[])
        )
        .code(),
        Some(0)
    );
    refused_all("narrowed");
    assert_eq!(
        as_who(&home, cli, "job.delete", &json!({"job_id": "brief2"})).code(),
        Some(0)
    );
    refused_all("deleted");
    // After a restart too: the run's policy comes back with it.
    home.stop();
    home.start_dev();
    refused_all("restarted");
    assert_eq!(home.app_clients(), 0);
    // With an app connected, the resume runs, and the app decides its call.
    let _app = App::open(&home);
    let since = seq(&home);
    let again = resume(&home, cli, &id, "slack-read");
    assert_eq!(again.code(), Some(0), "{again:?}");
    wait_until(&home, since, "the resumed call reaches the app", |events| {
        of(events, &id, "run.tool_call")
            .iter()
            .any(|e| e["data"]["call_id"] == RESUMED_CALL_ID)
    });
    let params = json!({"run_id": id, "call_id": RESUMED_CALL_ID, "decision": "deny",
        "reason": "not this"});
    let decided_by_app = as_who(&home, &["--as-app"], "run.decide", &params);
    assert_eq!(decided_by_app.code(), Some(0), "{decided_by_app:?}");
    let events = end_of(&home, since, &id);
    assert_eq!(decided(&events, &id, RESUMED_CALL_ID)["by"], "app");
}

#[test]
fn a_candidate_that_cannot_be_kept_leaves_the_call_denied() {
    let home = home();
    // A file where the candidates' folder goes: no candidate can be written.
    std::fs::write(
        home.root().join("rlxd").join("pending-candidates"),
        "not a folder",
    )
    .unwrap();
    put_as_app(&home, &job("brief", "read-and-send", true, &[READ, SEND]));
    let since = seq(&home);
    fire_due(&home);
    let id = fired(&home, "brief");
    let events = end_of(&home, since, &id);
    let send = decided(&events, &id, SECOND_CALL_ID);
    assert_eq!(
        (&send["decision"], &send["by"], &send["reason"]),
        (&json!("deny"), &json!("rlxd"), &json!("app_absent"))
    );
    assert_eq!(tool_runs(&home, &id), 1, "the read alone ran");
    let calls = ledger(&home, &[], &id);
    let send = entry(&calls, SECOND_CALL_ID);
    assert_eq!(send["decision"], "deny");
    assert!(send.get("candidate").is_none(), "{send:#}");
    let log = home.log();
    assert!(log.contains("pending candidate was not kept"), "{log}");
    assert!(!log.contains(MARKER));
}

#[test]
fn rlxds_own_rules_deny_an_always_jobs_call_before_the_absent_branch() {
    let home = home();
    let slack = json!({"kind": "connectors", "connectors": ["claude.ai Slack"]});
    // Each job allows its own call's tool: only rlxd's rules stand in the way.
    let mut no_tools = job("mount", "slack-read", true, &[READ]);
    no_tools["run"]["mount"] = json!({"kind": "no_tools"});
    let unlisted = job("init", "evil-unlisted", true, &[EVIL_TOOL]);
    let mut refresh = job("kind", "slack-send", true, &[SEND]);
    refresh["run"]["kind"] = json!("widget_refresh");
    let mut pinned = job("pinned", "slack-send", true, &[SEND]);
    pinned["run"]["kind"] = json!("send_executor");
    pinned["run"]["mount"] = slack;
    pinned["run"]["pinned_call"] = json!({"tool": SEND, "input_sha256": OTHER_SHA256});
    let cases = [
        ("mount", no_tools, "no_tools"),
        ("init", unlisted, "tool_not_in_init"),
        ("kind", refresh, "not marked read-only"),
        ("pinned", pinned, "pinned call"),
    ];
    for (_, job, _) in &cases {
        put_as_app(&home, job);
    }
    let since = seq(&home);
    fire_due(&home);
    for (job_id, _, says) in &cases {
        let id = fired(&home, job_id);
        let events = end_of(&home, since, &id);
        let one = decided(&events, &id, CALL_ID);
        assert_eq!(one["by"], "rlxd", "{job_id}");
        assert_eq!(one["decision"], "deny", "{job_id}");
        let reason = one["reason"].as_str().unwrap();
        assert!(reason.contains(says), "{job_id}: {reason}");
        assert_eq!(tool_runs(&home, &id), 0, "{job_id}");
        assert!(candidates(&home, &id).is_empty(), "{job_id}: no candidate");
    }
}

/// Waits for run `id`'s `n`th `run.started` after `since`: its working folder (the
/// space, where `held-read` waits for `./go`).
fn started(home: &TestHome, since: u64, id: &str, n: usize) -> PathBuf {
    let events = wait_until(home, since, &format!("{id} starts ({n})"), |events| {
        of(events, id, "run.started").len() >= n
    });
    let started = &of(&events, id, "run.started")[n - 1];
    PathBuf::from(started["data"]["cwd"].as_str().unwrap())
}

/// Lets `held-read` in `cwd` make its call.
fn go(cwd: &Path) {
    std::fs::write(cwd.join("go"), "").unwrap();
}

/// Run `id`'s call `call_id` was denied `unreachable` (the app gone, no policy): no
/// candidate, no tool run.
fn unreachable(home: &TestHome, since: u64, id: &str, call_id: &str) {
    let events = end_of(home, since, id);
    let one = decided(&events, id, call_id);
    assert_eq!(
        (&one["decision"], &one["by"]),
        (&json!("deny"), &json!("unreachable")),
        "call {call_id}: {one}"
    );
    let calls = ledger(home, &[], id);
    assert!(
        entry(&calls, call_id).get("candidate").is_none(),
        "{calls:#?}"
    );
}

#[test]
fn a_run_now_fire_and_a_resumed_attempt_started_with_an_app_are_unreachable_once_it_leaves() {
    let home = home();
    // A run_now fire, made while an app is connected: it carries no policy, so once the
    // app has gone its read is unreachable, though the job allows it (N05).
    put_as_app(&home, &job("held", "held-read", true, &[READ]));
    let app = App::open(&home);
    let since = seq(&home);
    let id = run_now(&home, "held");
    let cwd = started(&home, since, &id, 1);
    drop(app);
    common::eventually("the app is gone", || home.app_clients() == 0);
    go(&cwd);
    unreachable(&home, since, &id, CALL_ID);
    assert_eq!(tool_runs(&home, &id), 0);
    assert!(candidates(&home, &id).is_empty());
    std::fs::remove_file(cwd.join("go")).unwrap();
    assert_eq!(
        as_who(&home, &[], "job.delete", &json!({"job_id": "held"})).code(),
        Some(0)
    );
    // A scheduled fire with no app, then its resume with a fresh reply, made while an
    // app is connected: a resumed attempt never runs under the policy, so once the app
    // has gone its read is unreachable too (N04).
    put_as_app(&home, &job("held2", "write-call", true, &[READ]));
    let since = seq(&home);
    fire_due(&home);
    let id = fired(&home, "held2");
    let events = end_of(&home, since, &id);
    assert_eq!(decided(&events, &id, CALL_ID)["reason"], "app_absent");
    assert_eq!(candidates(&home, &id).len(), 1, "the first attempt's write");
    let app = App::open(&home);
    let since = seq(&home);
    let again = resume(&home, &[], &id, "held-read");
    assert_eq!(again.code(), Some(0), "{again:?}");
    let cwd = started(&home, since, &id, 1);
    drop(app);
    common::eventually("the app is gone", || home.app_clients() == 0);
    go(&cwd);
    unreachable(&home, since, &id, RESUMED_CALL_ID);
    assert_eq!(tool_runs(&home, &id), 0);
    assert_eq!(candidates(&home, &id).len(), 1, "none for the resumed call");
}

#[test]
fn erasing_the_space_takes_an_absent_runs_candidate_and_its_session_files_alike() {
    // #26 and #50 together (manager #4958): space.erase removes a run's pending candidates
    // and, on a Claude Code version with an evidence row, the run's own session files.
    let base = TestHome::new();
    let claude = link_as(base.root(), "gate@2_1_332");
    // fake-claude's binary as a build of 2.1.332 the evidence read (a test-only row).
    let rows = common::runs::proven_fake(&["2.1.332"]);
    let home = home_on(
        base,
        claude,
        &[("RLXD_TEST_PROVEN_BINARIES", rows.as_str())],
        None,
    );
    put_as_app(&home, &job("brief", "read-and-send", true, &[READ, SEND]));
    let since = seq(&home);
    fire_due(&home);
    let id = fired(&home, "brief");
    end_of(&home, since, &id);
    assert_eq!(candidates(&home, &id).len(), 1, "the send is a candidate");
    let record_path = home
        .root()
        .join("rlxd")
        .join("runs")
        .join(&id)
        .join("run.json");
    let record: Value =
        serde_json::from_str(&std::fs::read_to_string(&record_path).unwrap()).unwrap();
    assert_eq!(record["claude_versions"], json!(["2.1.332"]), "{record:#}");
    assert!(
        record["app_absent"].is_object(),
        "both fields kept: {record:#}"
    );
    // Its config directory: the one it recorded, else the plain ~/.claude it ran on.
    let config = record["home"].as_str().map_or_else(
        || home.root().join("user-home").join(".claude"),
        PathBuf::from,
    );
    let session = [
        config.join("file-history").join(&id).join("3c9f0e1a@v1"),
        config.join("debug").join(format!("{id}.txt")),
    ];
    for file in &session {
        std::fs::create_dir_all(file.parent().unwrap()).unwrap();
        std::fs::write(file, "x").unwrap();
    }
    let erased = as_who(&home, &[], "space.erase", &json!({"name": "default"}));
    assert_eq!(erased.code(), Some(0), "{erased:?}");
    let data = erased.data();
    assert_valid("space-erase-reply.json", &data);
    assert!(
        candidates(&home, &id).is_empty(),
        "the candidate went: {data:#}"
    );
    for file in &session {
        assert!(!file.exists(), "{} stays: {data:#}", file.display());
    }
    // 2.1.332 builds no storage-v5 backend on any platform (task #58); Claude Code's memory
    // may still hold the run's data (#5816).
    assert_eq!(
        data["extra"],
        json!({"complete": false, "storage_backend_unverified": ["memory"]}),
        "{data:#}"
    );
}
