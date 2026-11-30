//! TEMPORARY, task #59, not for merge: times the real brain's frames on each CI runner,
//! under `cargo test --workspace`'s own load, to decide `usage`'s deadline. It speaks the
//! brain protocol to `rlx brain --stdio` itself, in a home like
//! `connector_routing.rs`'s real-brain test, and writes what it measured to the process's
//! own stderr, which libtest does not capture, so a passing run shows it.

mod common;

use std::io::{BufRead, BufReader, Write};
use std::path::Path;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc;
use std::time::{Duration, Instant};

use common::{TestHome, real_rlx};
use serde_json::{Value, json};

/// A home like the real-brain routing test's: slot 2 signed in, a plain home.
fn home() -> TestHome {
    let home = TestHome::new();
    let slot = home.root().join("claude-accounts").join("2");
    std::fs::create_dir_all(&slot).unwrap();
    std::fs::write(
        slot.join(".aisquare-account.json"),
        r#"{"slot": 2, "created_at": "2026-11-28T00:00:00+00:00"}"#,
    )
    .unwrap();
    std::fs::write(
        slot.join(".claude.json"),
        json!({"oauthAccount": {"emailAddress": "fixture@example.com",
            "accountUuid": "0e9d6c1a-uuid-of-the-fixture"}})
        .to_string(),
    )
    .unwrap();
    std::fs::create_dir_all(home.root().join("user-home").join(".claude")).unwrap();
    home
}

struct Brain {
    child: Child,
    input: ChildStdin,
    lines: mpsc::Receiver<String>,
}

impl Brain {
    fn start(rlx: &Path, home: &TestHome) -> Self {
        let user = home.root().join("user-home");
        let mut command = Command::new(rlx);
        for (name, _) in std::env::vars_os() {
            let name = name.to_string_lossy().into_owned();
            if name.starts_with("AISQUARE_")
                || name.starts_with("CLAUDE")
                || name.starts_with("RLX")
            {
                command.env_remove(name);
            }
        }
        let mut child = command
            .args(["brain", "--stdio"])
            .env("AISQUARE_HOME", home.root())
            .env("HOME", &user)
            .env("USERPROFILE", &user)
            .current_dir(home.root())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        let input = child.stdin.take().unwrap();
        let output = child.stdout.take().unwrap();
        let (send, lines) = mpsc::channel();
        std::thread::spawn(move || {
            for line in BufReader::new(output).lines() {
                let Ok(line) = line else { break };
                if send.send(line).is_err() {
                    break;
                }
            }
        });
        Self {
            child,
            input,
            lines,
        }
    }

    fn send(&mut self, frame: &Value) {
        let mut line = frame.to_string();
        line.push('\n');
        self.input.write_all(line.as_bytes()).unwrap();
        self.input.flush().unwrap();
    }

    fn read(&self) -> Value {
        let line = self
            .lines
            .recv_timeout(Duration::from_secs(120))
            .expect("a frame within 120 s");
        serde_json::from_str(&line).unwrap()
    }
}

fn ms(since: Instant) -> u128 {
    since.elapsed().as_millis()
}

/// One brain: its hello's time, then each of `methods` in turn, accepted and answered.
fn measure(rlx: &Path, methods: &[&str]) -> String {
    let home = home();
    let started = Instant::now();
    let mut brain = Brain::start(rlx, &home);
    brain.send(&json!({
        "type": "hello",
        "protocol": rlxd_proto::BRAIN_PROTOCOL,
        "rlxd_version": "0.10.3",
        "env_allowlist": rlxd_proto::HOOK_ENV_NAMES,
    }));
    let hello = brain.read();
    assert_eq!(hello["type"], "hello", "{hello}");
    let mut said = format!("hello {} ms", ms(started));
    for (n, method) in methods.iter().enumerate() {
        let asked = Instant::now();
        brain.send(&json!({"type": "request", "id": n + 1, "method": method, "params": {}}));
        let accepted = brain.read();
        assert_eq!(accepted["type"], "accepted", "{accepted}");
        let accept = ms(asked);
        let reply = brain.read();
        assert_eq!(reply["ok"], true, "{reply}");
        said.push_str(&format!("; {method} {accept}/{} ms", ms(asked)));
    }
    drop(brain.input);
    let _ = brain.child.wait();
    said
}

#[test]
fn the_real_brains_latency() {
    let Some(rlx) = real_rlx() else { return };
    let os = std::env::consts::OS;
    let mut out = String::new();
    for round in 1..=3 {
        let order = ["accounts", "usage", "usage", "usage", "usage", "usage"];
        out.push_str(&format!(
            "BRAIN-LATENCY {os} accounts-first {round}: {}\n",
            measure(&rlx, &order)
        ));
        let order = ["usage", "usage", "usage"];
        out.push_str(&format!(
            "BRAIN-LATENCY {os} usage-first {round}: {}\n",
            measure(&rlx, &order)
        ));
    }
    std::io::stderr().write_all(out.as_bytes()).unwrap();
}
