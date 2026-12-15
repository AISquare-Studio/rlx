//! `rlxd pipe` (#89, handoff 1.9): one connection kept open for the program that started it,
//! carried both ways at once, on every OS.

mod common;

use std::io::{BufRead, BufReader, Write};
use std::process::{Child, ChildStdin, Stdio};
use std::sync::mpsc::{self, Receiver};
use std::time::{Duration, Instant};

use common::{TestHome, eventually, launch};
use serde_json::{Value, json};

/// How long a line may take on a loaded CI machine.
const LINE: Duration = Duration::from_secs(20);

/// An `rlxd pipe`, its lines read on a thread of their own.
struct Pipe {
    child: Child,
    stdin: Option<ChildStdin>,
    lines: Receiver<String>,
}

impl Pipe {
    fn open(home: &TestHome, args: &[&str]) -> Self {
        let mut all = vec!["pipe"];
        all.extend_from_slice(args);
        let mut command = home.command(&all);
        command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        let mut child = launch(&mut command).expect("rlxd starts");
        let stdin = child.stdin.take();
        let stdout = BufReader::new(child.stdout.take().unwrap());
        let (said, lines) = mpsc::channel();
        std::thread::spawn(move || {
            for line in stdout.lines().map_while(Result::ok) {
                if said.send(line).is_err() {
                    return;
                }
            }
        });
        Self {
            child,
            stdin,
            lines,
        }
    }

    /// An open one, past `hello`'s reply.
    fn ready(home: &TestHome) -> Self {
        Self::ready_as(home, &[])
    }

    fn ready_as(home: &TestHome, args: &[&str]) -> Self {
        let pipe = Self::open(home, args);
        let hello = pipe.line();
        assert_eq!(hello["ok"], true, "{hello}");
        assert_eq!(hello["id"], 0, "{hello}");
        pipe
    }

    fn send(&mut self, id: u32, method: &str, params: &Value) {
        let frame = json!({"id": id, "method": method, "params": params});
        let stdin = self.stdin.as_mut().expect("stdin is open");
        writeln!(stdin, "{frame}").expect("the pipe takes a frame");
        stdin.flush().unwrap();
    }

    fn line(&self) -> Value {
        let line = self.lines.recv_timeout(LINE).expect("a line comes");
        serde_json::from_str(&line).unwrap_or_else(|e| panic!("not JSON ({e}): {line}"))
    }

    /// Its exit code, once it ended by itself within `limit`.
    fn ends_within(&mut self, limit: Duration) -> Option<i32> {
        let deadline = Instant::now() + limit;
        loop {
            if let Some(status) = self.child.try_wait().unwrap() {
                return status.code();
            }
            assert!(Instant::now() < deadline, "it never ended");
            std::thread::sleep(Duration::from_millis(10));
        }
    }
}

impl Drop for Pipe {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// A program that says what it is told, and what tells it to say `hello`.
fn echoes() -> (Value, &'static str) {
    if cfg!(windows) {
        (json!(["cmd", "/q"]), "echo hello\r")
    } else {
        (json!(["cat"]), "hello\r")
    }
}

fn spawn(home: &TestHome, argv: &Value) -> String {
    let params = json!({"argv": argv, "cols": 80, "rows": 24}).to_string();
    let run = home.rlxd(&["call", "pty.spawn", &params]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    run.data()["pty_id"].as_str().unwrap().to_owned()
}

#[test]
fn one_process_answers_request_after_request() {
    let home = TestHome::new();
    let pid = home.start()["pid"].clone();
    let mut pipe = Pipe::ready(&home);
    for id in 1..=3 {
        pipe.send(id, "status", &json!({}));
        let reply = pipe.line();
        assert_eq!(reply["id"], id, "{reply}");
        assert_eq!(reply["data"]["pid"], pid, "{reply}");
        // One connection, and a command's, which never keeps rlxd up.
        assert_eq!(reply["data"]["clients"]["cli"], 1, "{reply}");
        assert_eq!(reply["data"]["clients"]["tui"], 0, "{reply}");
    }
    // A refusal is a reply like any other, and the connection goes on.
    pipe.send(4, "no.such_method", &json!({}));
    assert_eq!(pipe.line()["error"]["code"], "unknown_method");
    pipe.send(5, "status", &json!({}));
    assert_eq!(pipe.line()["id"], 5);
}

#[test]
fn it_says_hello_as_the_role_it_is_given() {
    let home = TestHome::new();
    home.start();
    let mut pipe = Pipe::open(&home, &["--role", "remote"]);
    assert_eq!(pipe.line()["ok"], true);
    pipe.send(1, "status", &json!({}));
    let clients = pipe.line()["data"]["clients"].clone();
    assert_eq!(
        (&clients["remote"], &clients["tui"]),
        (&json!(1), &json!(0))
    );
    pipe.send(2, "pty.screen", &json!({"pty_id": "0".repeat(32)}));
    assert_eq!(pipe.line()["error"]["code"], "role_not_allowed");
}

/// On Windows, a read that waits on a pipe opened for synchronous use holds up every write:
/// there this would never get past its `pty.write`.
#[test]
fn rlxd_push_a_key_goes_out_while_the_stream_waits_and_its_output_comes_unasked() {
    let home = TestHome::new();
    home.start();
    let (argv, hello) = echoes();
    let id = spawn(&home, &argv);
    let mut pipe = Pipe::ready(&home);
    pipe.send(
        1,
        "pty.subscribe",
        &json!({"pty_id": id, "read_only": false}),
    );
    let first = pipe.line();
    assert_eq!(first["type"], "pty.snapshot", "{first}");
    // Its reader waits by now, with nothing to read.
    std::thread::sleep(Duration::from_millis(500));
    pipe.send(2, "pty.write", &json!({"pty_id": id, "text": hello}));
    let (mut output, mut written) = (false, false);
    while !(output && written) {
        let line = pipe.line();
        output |= line["type"] == "pty.output";
        written |= line["id"] == 2 && line["ok"] == true;
    }
}

#[test]
fn many_requests_written_at_once_are_all_answered_in_order() {
    let home = TestHome::new();
    home.start();
    let mut pipe = Pipe::ready(&home);
    // Their replies are far more than an OS pipe holds, and none is read meanwhile.
    for id in 1..=300 {
        pipe.send(id, "status", &json!({}));
    }
    for id in 1..=300 {
        assert_eq!(pipe.line()["id"], id);
    }
}

#[test]
fn it_ends_at_once_when_its_caller_does_and_leaves_no_client() {
    let home = TestHome::new();
    home.start();
    // A role rlxd counts and stays up for, so a client left behind would show.
    let mut pipe = Pipe::ready_as(&home, &["--role", "tui"]);
    assert_eq!(home.status()["clients"]["tui"], 1);
    let asked = Instant::now();
    drop(pipe.stdin.take()); // as the OS closes it for a caller that was killed
    assert_eq!(pipe.ends_within(Duration::from_secs(5)), Some(0));
    println!("it ended {:?} after its caller", asked.elapsed());
    eventually("rlxd counts no client of it", || {
        home.status()["clients"]["tui"] == 0
    });
    let idle = home.rlxd(&["call", "stop_if_idle"]);
    assert_eq!(idle.code(), Some(0), "it keeps rlxd up: {idle:?}");
}

/// Nothing is asked on it, and it must notice all the same: on Windows a client that stayed
/// would keep the old pipe's name, which the next rlxd must be the first to make.
#[test]
fn it_ends_when_rlxd_does_though_nothing_is_asked_and_the_next_rlxd_starts() {
    let home = TestHome::new();
    home.start();
    let mut pipe = Pipe::ready(&home);
    home.stop();
    assert_eq!(pipe.ends_within(Duration::from_secs(5)), Some(1));
    let again = home.start();
    assert!(again["pid"].is_u64(), "{again}");
    let mut pipe = Pipe::ready(&home);
    pipe.send(1, "status", &json!({}));
    assert_eq!(pipe.line()["data"]["pid"], again["pid"]);
}

#[test]
fn no_rlxd_is_not_running_and_a_refused_hello_is_said() {
    let home = TestHome::new();
    let run = home.rlxd(&["pipe"]);
    assert_eq!(
        (run.code(), run.error_code().as_str()),
        (Some(3), "not_running")
    );
    home.start();
    let token = home.root().join("rlxd").join("token");
    let kept = std::fs::read_to_string(&token).unwrap();
    std::fs::write(&token, "not the token").unwrap();
    let mut refused = Pipe::open(&home, &[]);
    let said = refused.line();
    std::fs::write(&token, kept).unwrap();
    assert_eq!(said["error"]["code"], "unauthorized", "{said}");
    assert_eq!(refused.ends_within(Duration::from_secs(5)), Some(1));
}
