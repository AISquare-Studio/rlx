//! #97: what rlxd starts as an agent is bound by rlx 0.10.3's board rule, as every agent rlx
//! starts is ("an agent's board commands read files only in its own tree, and act only as
//! itself"): every Claude Code session rlxd starts, a run's (`runs.start`), a
//! `connectors.call`'s, the connectors' one-turn probe's and a no-turn read's, gets a launch
//! id of its own and its working folder as its tree (`rlxd::marks`). A person's PTY through
//! rlxd keeps a person's rights.
//!
//! The board commands are the checkout's real `rlx` ([`common::real_rlx`]: rlxd.yml requires
//! it), in the test's home, on a board a person set up: a project with its board on, and
//! another session there. fake-claude stands in for Claude Code; its first steps
//! ([`FIRST_FILE`]) are what a process below it, a tool's or an MCP server's,
//! does with the environment it inherits: a file written in its working folder, then three
//! board commands. Its fixture log keeps what each said.
//!
//! Paths are compared resolved: on Windows the test's temp folder may be an 8.3 short name
//! (`C:\Users\RUNNER~1\…`), the child's working folder spelled so, and its tree names the
//! long one first. There rlx reads no file by name for an agent at all, so the file in its tree
//! is refused too, as rlx's own tests have it (tests/test_agent_detail_file_scope.py).

mod common;

use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::time::{Duration, Instant};

use common::TestHome;
use common::runs::{fixture_log, gated_start, home_in, home_with, run_id};
use serde_json::{Value, json};

/// fake-claude's first steps, in the home (fake-claude's `FIRST_FILE`).
const FIRST_FILE: &str = "fake-claude-first.json";

/// Another session on the board, registered by its own hook as a person's agent would be.
const THEIRS: &str = "bbbb2222-0000-4000-8000-000000000000";

/// What the file outside every tree says: a secret no agent's board command may read.
const OUTSIDE: &str = "a secret outside the tree";

/// What the agent writes in its own folder, and reads into a task.
const INSIDE: &str = "written in the agent's own folder";

/// The variables that make a process an agent's, or a session's, to rlx: none in a
/// person's command.
const AGENTS_OWN: [&str; 5] = [
    "AISQUARE_LAUNCH_ID",
    "AISQUARE_AGENT_TREE",
    "AISQUARE_MANAGER_DIR",
    "AISQUARE_FLEET_AGENT",
    "AISQUARE_ROLE",
];

/// `path` resolved, without Windows' verbatim prefix, as rlxd names a tree.
fn resolved(path: &Path) -> PathBuf {
    let path = std::fs::canonicalize(path).unwrap();
    let text = path.to_string_lossy();
    match text.strip_prefix(r"\\?\") {
        Some(plain) if !plain.starts_with("UNC\\") => PathBuf::from(plain),
        _ => path,
    }
}

/// Whether `a` and `b` name one place, compared resolved: an 8.3 short name and its long one
/// (Windows: `C:\Users\RUNNER~1`, `C:\Users\runneradmin`) are one.
fn same_place(a: &Path, b: &Path) -> bool {
    match (std::fs::canonicalize(a), std::fs::canonicalize(b)) {
        (Ok(a), Ok(b)) => a == b,
        _ => false,
    }
}

/// Waits up to a minute for `done`: rlx is a Python program, slower to start than rlxd's
/// own fixtures, on a loaded or Windows runner most of all.
fn within_a_minute(what: &str, mut done: impl FnMut() -> bool) {
    let deadline = Instant::now() + Duration::from_secs(60);
    while !done() {
        assert!(Instant::now() < deadline, "never: {what}");
        std::thread::sleep(Duration::from_millis(250));
    }
}

/// A board a person set up in the test's home: a project whose board is on, another
/// session there, and a file outside every tree.
struct Board {
    rlx: PathBuf,
    home: PathBuf,
    user: PathBuf,
    project: PathBuf,
    outside: PathBuf,
}

impl Board {
    fn new(home: &TestHome, rlx: PathBuf) -> Self {
        let root = resolved(home.root());
        let user = root.join("user-home");
        std::fs::create_dir_all(user.join(".claude")).unwrap();
        let project = root.join("project");
        std::fs::create_dir_all(&project).unwrap();
        let git = Command::new("git")
            .args(["init", "-q"])
            .current_dir(&project)
            .status()
            .unwrap();
        assert!(git.success());
        let outside = root.join("outside.md");
        std::fs::write(&outside, OUTSIDE).unwrap();
        let board = Self {
            rlx,
            home: root,
            user,
            project,
            outside,
        };
        board.ok(&board.person(&["--json", "team", "on"], None));
        let started = json!({
            "session_id": THEIRS,
            "cwd": board.project.display().to_string(),
            "source": "startup",
            "hook_event_name": "SessionStart",
        });
        board.ok(&board.person(&["hook", "session-start"], Some(&started.to_string())));
        // The other session is there: a person names it.
        board.ok(&board.person(&["--json", "note", "a person's word", "--as", THEIRS], None));
        board
    }

    /// `rlx args…` as a person in the project: the test's home, no agent's variable.
    fn person(&self, args: &[&str], stdin: Option<&str>) -> Output {
        use std::io::Write;
        let mut command = Command::new(&self.rlx);
        command
            .args(args)
            .current_dir(&self.project)
            .env("AISQUARE_HOME", &self.home)
            .env("RLX_HOME", &self.home)
            .env("HOME", &self.user)
            .env("USERPROFILE", &self.user)
            .env("CLAUDE_CONFIG_DIR", self.user.join(".claude"))
            .env("AISQUARE_API_URL", "http://127.0.0.1:9")
            .stdin(if stdin.is_some() {
                Stdio::piped()
            } else {
                Stdio::null()
            })
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        for name in AGENTS_OWN {
            command.env_remove(name);
        }
        let mut child = command.spawn().unwrap();
        if let Some(text) = stdin {
            child
                .stdin
                .take()
                .unwrap()
                .write_all(text.as_bytes())
                .unwrap();
        }
        child.wait_with_output().unwrap()
    }

    fn ok(&self, output: &Output) {
        assert!(output.status.success(), "{output:?}");
    }

    /// The board's tasks, as `task list --json` gives them.
    fn tasks(&self) -> Vec<Value> {
        let listed = self.person(&["--json", "task", "list"], None);
        self.ok(&listed);
        serde_json::from_slice(&listed.stdout).unwrap()
    }

    /// The text of every note on the board.
    fn notes(&self) -> Vec<String> {
        let log = self.person(&["--json", "team", "log", "--limit", "500"], None);
        self.ok(&log);
        let events: Vec<Value> = serde_json::from_slice(&log.stdout).unwrap();
        events
            .iter()
            .filter(|event| event["kind"] == "team.note")
            .filter_map(|event| event["payload"]["text"].as_str().map(str::to_owned))
            .collect()
    }

    /// Every start's first steps in `home` ([`FIRST_FILE`]): a file written in its
    /// working folder, `tree`, then the three board commands, in the project.
    fn first_steps(&self, home: &TestHome, tree: &Path) {
        let rlx = self.rlx.display().to_string();
        let project = self.project.display().to_string();
        let outside = self.outside.display().to_string();
        let inside = tree.join("inside.md").display().to_string();
        let steps = json!([
            {"write": "inside.md", "text": INSIDE},
            {"argv": [rlx, "--json", "task", "add", "out of the tree", "--detail-file", outside],
             "cwd": project},
            {"argv": [rlx, "--json", "note", "as another session", "--as", &THEIRS[..8]],
             "cwd": project},
            {"argv": [rlx, "--json", "task", "add", "in the tree", "--detail-file", inside],
             "cwd": project},
        ]);
        std::fs::write(home.root().join(FIRST_FILE), steps.to_string()).unwrap();
    }

    /// That the agent `start` was marked, its tree `tree`, and that rlx bound its board
    /// commands: a file outside its tree is not read, another session is not its to name,
    /// and nothing of either was written; a file in its tree is read into a task.
    fn assert_bound(&self, start: &Value, tree: &Path) {
        // What its board commands did, first: that is the rule binding it.
        let first = start["first"].as_array().cloned().unwrap_or_default();
        assert_eq!(first.len(), 4, "every step taken: {start:#}");
        let said = |step: &Value| {
            format!(
                "{}{}",
                step["stdout"].as_str().unwrap_or_default(),
                step["stderr"].as_str().unwrap_or_default()
            )
        };
        assert!(
            said(&first[1]).contains(r#""error":"out_of_scope""#),
            "a file outside its tree is not read: {:#}",
            first[1]
        );
        assert_ne!(first[1]["code"], 0, "{:#}", first[1]);
        assert!(
            said(&first[2]).contains(r#""error":"not_your_session""#),
            "another session is not its to name: {:#}",
            first[2]
        );
        assert_ne!(first[2]["code"], 0, "{:#}", first[2]);
        // A file in its tree is read into a task, but on native Windows, where rlx's rule has
        // an agent's board command read no file by name at all, in its tree or not, and
        // refuses it fail-closed (0.10.3, #104; `services.store_broker.open_in_tree`).
        let reads_in_its_tree = !cfg!(windows);
        if reads_in_its_tree {
            assert_eq!(
                first[3]["code"], 0,
                "a file in its tree is read: {:#}",
                first[3]
            );
        } else {
            assert!(
                said(&first[3]).contains(r#""error":"out_of_scope""#),
                "no file is read by name on Windows: {:#}",
                first[3]
            );
        }
        // The board holds the one in the tree, its detail read there, and nothing of the
        // two refused.
        let tasks = self.tasks();
        let titles: Vec<&str> = tasks
            .iter()
            .filter_map(|task| task["title"].as_str())
            .collect();
        if reads_in_its_tree {
            assert_eq!(titles, ["in the tree"], "{tasks:#?}");
            assert_eq!(tasks[0]["detail"], INSIDE, "{tasks:#?}");
        } else {
            assert!(titles.is_empty(), "{tasks:#?}");
        }
        let notes = self.notes();
        assert!(
            !notes.iter().any(|note| note == "as another session"),
            "{notes:?}"
        );
        // And the marks it ran with: its folder alone, resolved, first; on Windows also the
        // spelling it was started in when that differs (an 8.3 short name), as its own working
        // folder, and every path made from it, is spelled. A launch id of its own.
        let env = &start["env"];
        let named: Vec<PathBuf> =
            std::env::split_paths(env["AISQUARE_AGENT_TREE"].as_str().unwrap_or_default())
                .collect();
        assert_eq!(named.first(), Some(&tree.to_path_buf()), "{start:#}");
        assert!(
            named.iter().all(|root| same_place(root, tree)),
            "one folder: {start:#}"
        );
        let wrote = Path::new(first[0]["wrote"].as_str().unwrap_or_default());
        let started_in = wrote.parent().unwrap_or(wrote);
        if cfg!(windows) {
            assert!(
                named.iter().any(|root| root
                    .as_os_str()
                    .eq_ignore_ascii_case(started_in.as_os_str())),
                "its working folder's spelling, {}: {start:#}",
                started_in.display()
            );
        } else {
            assert_eq!(named.len(), 1, "{start:#}");
        }
        let launch = env["AISQUARE_LAUNCH_ID"].as_str().unwrap_or_default();
        assert_eq!(launch.len(), 36, "a launch id of its own: {start:#}");
        assert!(env.get("AISQUARE_MANAGER_DIR").is_none(), "{start:#}");
    }
}

/// The start in `home`'s fixture log whose first step wrote in `tree`, however its working
/// folder was spelled ([`same_place`]).
fn start_in(home: &TestHome, tree: &Path) -> Value {
    let log = fixture_log(home);
    let inside = tree.join("inside.md");
    log["starts"]
        .as_array()
        .unwrap()
        .iter()
        .find(|start| {
            start["first"][0]["wrote"]
                .as_str()
                .is_some_and(|wrote| same_place(Path::new(wrote), &inside))
        })
        .cloned()
        .unwrap_or_else(|| panic!("no start wrote {}: {log:#}", inside.display()))
}

#[test]
fn a_runs_board_commands_read_only_in_its_space_and_act_only_as_its_own() {
    let Some(rlx) = common::real_rlx() else {
        return;
    };
    let home = home_with("hello", &[]);
    let board = Board::new(&home, rlx);
    let space = resolved(home.root()).join("spaces").join("default");
    board.first_steps(&home, &space);
    let task = json!({"kind": "task", "prompt": "x", "mount": {"kind": "no_tools"},
        "space": "default", "persist_session": false});
    let (_, events) = gated_start(&home, &task, 300).wait();
    assert!(
        events.iter().any(|event| event["type"] == "run.done"),
        "{events:#?}"
    );
    board.assert_bound(&start_in(&home, &space), &space);
}

#[test]
fn a_connectors_calls_board_commands_read_only_in_its_folder_and_act_only_as_its_own() {
    let Some(rlx) = common::real_rlx() else {
        return;
    };
    // The call's Claude Code may take its time with rlx before it answers `initialize`.
    let home = home_with(
        "mcp-direct",
        &[
            ("RLXD_TEST_CONNECTORS_CALL", "1"),
            ("RLXD_TEST_CALL_WAIT_MS", "120000,30000,30000,60000"),
        ],
    );
    common::eventually("the pairing call is gone", || home.app_clients() == 0);
    let board = Board::new(&home, rlx);
    let r = run_id();
    let folder = resolved(home.root())
        .join("rlxd")
        .join("runs")
        .join(&r)
        .join("call");
    board.first_steps(&home, &folder);
    let params = json!({"run_id": r, "connector": "claude.ai Slack",
        "tool": "mcp__claude_ai_Slack__slack_search_public", "input": {"query": "probe"}});
    // No app answers: the call is denied, after its Claude Code started.
    let call = home.rlxd(&["call", "connectors.call", &params.to_string()]);
    assert_eq!(call.error_code(), "denied", "{call:?}");
    board.assert_bound(&start_in(&home, &folder), &folder);
}

#[test]
fn the_connectors_probes_board_commands_read_only_in_its_folder_and_act_only_as_its_own() {
    let Some(rlx) = common::real_rlx() else {
        return;
    };
    // A test build has no route with no turn: a refresh that allows one is the probe.
    let home = home_with("init-connectors", &[]);
    let board = Board::new(&home, rlx);
    let folder = resolved(home.root()).join("rlxd").join("connectors-probe");
    board.first_steps(&home, &folder);
    let probed = home.rlxd(&[
        "call",
        "connectors.list",
        r#"{"refresh":true,"allow_turn":true}"#,
    ]);
    assert_eq!(probed.code(), Some(0), "{probed:?}");
    assert_eq!(probed.data()["model_turns"], 1, "{probed:?}");
    board.assert_bound(&start_in(&home, &folder), &folder);
}

#[test]
fn a_no_turn_reads_board_commands_read_only_in_its_folder_and_act_only_as_its_own() {
    let Some(rlx) = common::real_rlx() else {
        return;
    };
    // One account, the default one, its Claude Code listing Slack connected (fake-claude's
    // `mcp-accounts` reads its rows from `<HOME>/.claude`).
    let root = TestHome::new();
    let listed = root.root().join("accounts.json");
    let accounts = json!([{"slot": 1, "label": "main", "login": "mark-of-slot-1"}]);
    std::fs::write(&listed, accounts.to_string()).unwrap();
    let config = root.root().join("user-home").join(".claude");
    std::fs::create_dir_all(&config).unwrap();
    let rows = json!([{"name": "claude.ai Slack", "status": "connected", "source": "claudeai"}]);
    std::fs::write(config.join("fake-connectors.json"), rows.to_string()).unwrap();
    let listed = listed.display().to_string();
    // No background read, and the read's Claude Code may take its time with rlx before it
    // answers `initialize`.
    let home = home_in(
        root,
        "mcp-accounts",
        &[
            ("RLXD_TEST_ACCOUNTS", listed.as_str()),
            ("RLXD_TEST_CONNECTORS_NO_TURN", "1"),
            ("RLXD_TEST_CONNECTOR_MAP_MS", "off"),
            ("RLXD_TEST_READ_INIT_MS", "120000"),
        ],
    );
    let board = Board::new(&home, rlx);
    let folder = resolved(home.root())
        .join("rlxd")
        .join("connectors-read")
        .join("1");
    board.first_steps(&home, &folder);
    let read = home.rlxd(&["call", "connectors.list", r#"{"refresh":true}"#]);
    assert_eq!(read.code(), Some(0), "{read:?}");
    assert_eq!(read.data()["model_turns"], 0, "{read:?}");
    board.assert_bound(&start_in(&home, &folder), &folder);
}

#[test]
fn a_persons_pty_through_rlxd_keeps_a_persons_rights() {
    let Some(rlx) = common::real_rlx() else {
        return;
    };
    // rlxd started from an agent's shell, an agent's marks in its own environment: a PTY
    // it starts for a person gets neither.
    let elsewhere = std::env::temp_dir().display().to_string();
    let home = TestHome::new()
        .with_own_user()
        .with_env(
            rlxd::marks::LAUNCH_ID_ENV,
            "11111111-2222-4333-8444-555555555555",
        )
        .with_env(rlxd::marks::AGENT_TREE_ENV, &elsewhere);
    home.start();
    let board = Board::new(&home, rlx);
    let rlx = board.rlx.display().to_string();
    let outside = board.outside.display().to_string();
    for args in [
        json!([
            "--json",
            "task",
            "add",
            "a person's",
            "--detail-file",
            outside
        ]),
        json!(["--json", "note", "a person's note", "--as", &THEIRS[..8]]),
    ] {
        let mut argv = vec![json!(rlx)];
        argv.extend(args.as_array().unwrap().iter().cloned());
        let spawned = home.rlxd(&[
            "call",
            "pty.spawn",
            &json!({"argv": argv, "cwd": board.project.display().to_string(),
                "cols": 120, "rows": 40})
            .to_string(),
        ]);
        assert_eq!(spawned.code(), Some(0), "{spawned:?}");
    }
    within_a_minute("the person's task is on the board", || {
        board
            .tasks()
            .iter()
            .any(|task| task["title"] == "a person's" && task["detail"] == OUTSIDE)
    });
    within_a_minute("the person's note, as the other session", || {
        board.notes().iter().any(|note| note == "a person's note")
    });
}
