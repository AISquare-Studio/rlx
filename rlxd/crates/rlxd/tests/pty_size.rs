//! A PTY's size (#89, handoff 1.9): every stream of it is told when it changes, and one
//! connection at a time owns it. On every OS.

mod common;

use std::process::Stdio;
use std::sync::atomic::{AtomicU16, Ordering};
use std::sync::mpsc::{self, Receiver};
use std::time::{Duration, Instant};

use common::{TestHome, eventually, launch};
use rlxd_client::proto::{HelloParams, PtySubscribeParams, Role};
use rlxd_client::{Connection, Home, Next};
use serde_json::{Value, json};

/// How long one thing may take on a loaded CI machine.
const LIMIT: Duration = Duration::from_secs(20);

fn connect_as(home: &TestHome, role: Role, client: &str) -> Connection {
    let token = std::fs::read_to_string(Home::at(home.root()).token()).unwrap();
    let mut connection = Connection::open(&Home::at(home.root())).unwrap();
    let hello = HelloParams::new(token.trim(), client, "0", role).unwrap();
    assert!(connection.hello(&hello).unwrap().is_ok());
    connection
}

/// The whole reply, as JSON.
fn ask(connection: &mut Connection, method: &str, params: &Value) -> Value {
    let reply = connection
        .request(method, params.as_object().unwrap().clone())
        .unwrap();
    serde_json::from_str(&reply.line).unwrap()
}

fn done(connection: &mut Connection, method: &str, params: &Value) -> Value {
    let reply = ask(connection, method, params);
    assert_eq!(reply["ok"], true, "{method} {params}: {reply}");
    reply["data"].clone()
}

fn refused(connection: &mut Connection, method: &str, params: &Value) -> Value {
    let reply = ask(connection, method, params);
    assert_eq!(reply["ok"], false, "{method} {params}: {reply}");
    reply["error"].clone()
}

/// A program that says what it is told, at 80 by 24.
fn echoes(connection: &mut Connection) -> String {
    let argv = if cfg!(windows) {
        json!(["cmd", "/q"])
    } else {
        json!(["cat"])
    };
    spawn(connection, &argv)
}

fn spawn(connection: &mut Connection, argv: &Value) -> String {
    let params = json!({"argv": argv, "cols": 80, "rows": 24});
    let data = done(connection, "pty.spawn", &params);
    data["pty_id"].as_str().unwrap().to_owned()
}

/// Waits until a program that says `ready`, as it waits for a line, has said it. On Windows
/// such a program is `set /p`, never `pause`, which drops the keys typed before it waits.
fn ready(connection: &mut Connection, id: &str) {
    eventually("it waits for a line", || {
        let screen = done(connection, "pty.screen", &json!({"pty_id": id}));
        screen["text"].as_str().unwrap().contains("ready")
    });
}

/// Has [`echoes`]' program say `word`: the terminal's echo of the typing holds it too.
fn say(connection: &mut Connection, id: &str, word: &str) {
    let text = if cfg!(windows) {
        format!("echo {word}\r")
    } else {
        format!("{word}\r")
    };
    done(
        connection,
        "pty.write",
        &json!({"pty_id": id, "text": text}),
    );
}

fn size(cols: u16, rows: u16, id: &str) -> Value {
    json!({"pty_id": id, "cols": cols, "rows": rows})
}

/// The PTY, as `pty.list` has it.
fn listed(connection: &mut Connection, id: &str) -> Value {
    let list = done(connection, "pty.list", &json!({}));
    let ptys = list["ptys"].as_array().unwrap();
    ptys.iter().find(|p| p["pty_id"] == id).unwrap().clone()
}

/// A `pty.subscribe` stream, read on a thread of its own, its last line the reply that ends
/// it.
struct Stream(Receiver<Value>);

impl Stream {
    fn of(home: &TestHome, id: &str) -> Self {
        let params = PtySubscribeParams::new(id, true).unwrap();
        Self::with(home, &params)
    }

    /// Past its first snapshot.
    fn with(home: &TestHome, params: &PtySubscribeParams) -> Self {
        let mut stream = connect_as(home, Role::Tui, "watcher")
            .subscribe_pty(params)
            .unwrap();
        let (said, lines) = mpsc::channel();
        std::thread::spawn(move || {
            loop {
                let (line, end) = match stream.next_frame() {
                    Ok(Next::Event(event)) => (event.line, false),
                    Ok(Next::End(reply)) => (reply.line, true),
                    Err(_) => return,
                };
                if said.send(serde_json::from_str(&line).unwrap()).is_err() || end {
                    return;
                }
            }
        });
        let stream = Self(lines);
        assert_eq!(stream.next()["type"], "pty.snapshot");
        stream
    }

    fn next(&self) -> Value {
        self.0.recv_timeout(LIMIT).expect("a line comes")
    }

    /// Every line up to the first `wanted` takes, that one included.
    fn until(&self, what: &str, wanted: impl Fn(&[Value]) -> bool) -> Vec<Value> {
        let deadline = Instant::now() + LIMIT;
        let mut seen = Vec::new();
        while !wanted(&seen) {
            assert!(Instant::now() < deadline, "never: {what}: {seen:#?}");
            seen.push(self.next());
        }
        seen
    }

    /// What comes in the next `time`.
    fn during(&self, time: Duration) -> Vec<Value> {
        let deadline = Instant::now() + time;
        let mut seen = Vec::new();
        while let Some(left) = deadline.checked_duration_since(Instant::now()) {
            match self.0.recv_timeout(left) {
                Ok(line) => seen.push(line),
                Err(_) => break,
            }
        }
        seen
    }
}

fn is_screen(event: &Value) -> bool {
    event["type"] == "pty.snapshot"
}

/// The sizes of the snapshots among `events`.
fn screens(events: &[Value]) -> Vec<(u64, u64)> {
    let of = |event: &Value, name: &str| event["data"][name].as_u64().unwrap();
    let screens = events.iter().filter(|event| is_screen(event));
    screens.map(|e| (of(e, "cols"), of(e, "rows"))).collect()
}

/// What the program printed among `events`.
fn printed(events: &[Value]) -> String {
    let output = events.iter().filter(|e| e["type"] == "pty.output");
    let bytes = output.flat_map(|e| {
        let text = e["data"]["bytes_b64"].as_str().unwrap();
        rlxd::pty::unbase64(text).unwrap()
    });
    String::from_utf8_lossy(&bytes.collect::<Vec<_>>()).into_owned()
}

/// rlx-app's first: two subscribers, and one of them resizes.
#[test]
fn rlxd_push_a_resize_sends_every_subscriber_one_screen_at_the_new_size_after_the_output_before() {
    let home = TestHome::new();
    home.start();
    let mut one = connect_as(&home, Role::Tui, "one");
    let id = echoes(&mut one);
    let spaces = PtySubscribeParams::new(&id, true)
        .unwrap()
        .with_keep_trailing_spaces(true)
        .with_include_modes(true);
    let streams = [Stream::of(&home, &id), Stream::with(&home, &spaces)];
    say(&mut one, &id, "before");
    let before: Vec<_> = streams
        .iter()
        .map(|s| s.until("the word", |seen| printed(seen).contains("before")))
        .collect();
    assert!(before.iter().all(|seen| screens(seen).is_empty()));

    done(&mut one, "pty.resize", &size(100, 30, &id));
    for (stream, modes) in streams.iter().zip([false, true]) {
        let seen = stream.until("a screen", |seen| seen.iter().any(is_screen));
        let screen = &seen.last().unwrap()["data"];
        assert_eq!(
            (&screen["cols"], &screen["rows"]),
            (&json!(100), &json!(30))
        );
        assert!(screen["text"].as_str().unwrap().contains("before"));
        // Printed as this stream asked for its first, and the other's as it did.
        assert_eq!(screen.get("modes").is_some(), modes, "{screen}");
    }
    say(&mut one, &id, "after");
    for stream in &streams {
        let seen = stream.until("the word", |seen| printed(seen).contains("after"));
        assert_eq!(screens(&seen), [], "one resize, one screen");
    }
}

/// `seen`, a stream's lines around one resize to 100 by 30, is all the output before it, the
/// screen, and the output that screen does not hold, as the bus has them.
fn in_order(home: &TestHome, id: &str, seen: &[Value]) {
    let at = seen.iter().position(is_screen).unwrap();
    let seqs = |events: &[Value]| -> Vec<u64> {
        events.iter().map(|e| e["seq"].as_u64().unwrap()).collect()
    };
    let (before, screen, after) = (
        seqs(&seen[..at]),
        seen[at]["seq"].as_u64().unwrap(),
        seqs(&seen[at + 1..]),
    );
    // The same span from the bus, which says where the resize was.
    let params = json!({"topics": ["pty"], "since": before[0] - 1, "follow": false});
    let run = home.rlxd(&["call", "events.subscribe", &params.to_string()]);
    let bus: Vec<Value> = run.lines();
    let resized: Vec<&Value> = bus.iter().filter(|e| e["type"] == "pty.resized").collect();
    assert_eq!(resized.len(), 1, "{resized:?}");
    assert_eq!(resized[0]["data"], size(100, 30, id));
    let at = resized[0]["seq"].as_u64().unwrap();
    let mut output = bus;
    output.retain(|e| e["type"] == "pty.output");
    let output = seqs(&output);
    let span = |from: u64, to: u64| -> Vec<u64> {
        let held = output.iter().copied();
        held.filter(|&seq| from <= seq && seq < to).collect()
    };
    assert_eq!(
        before,
        span(before[0], at),
        "all the output before it, and no more"
    );
    assert!(
        screen >= at,
        "the screen takes the resize in: {screen}, {at}"
    );
    let end = after.last().unwrap_or(&screen) + 1;
    assert_eq!(after, span(screen + 1, end));
}

/// Nothing printed is lost or told twice around it: the stream is the PTY's output before the
/// resize, the screen, and the output that screen does not hold yet.
#[test]
fn rlxd_push_a_screen_for_a_new_size_comes_in_order_with_the_output() {
    let home = TestHome::new();
    home.start();
    let mut one = connect_as(&home, Role::Tui, "one");
    // A line every 2 ms: always some on its way, and never so much that the bus drops any.
    let id = spawn(&mut one, &json!([env!("CARGO_BIN_EXE_ticker"), "2"]));
    let stream = Stream::of(&home, &id);
    let mut seen = stream.until("it prints", |seen| seen.len() > 5);
    done(&mut one, "pty.resize", &size(100, 30, &id));
    seen.extend(stream.until("output after the screen", |seen| {
        seen.iter()
            .position(is_screen)
            .is_some_and(|at| seen.len() > at + 5)
    }));
    in_order(&home, &id, &seen);
}

/// The same for a client that was not reading: it finds the resize with output on both sides
/// of it waiting, and gets what came after inside the screen, not again beside it.
#[cfg(unix)]
#[test]
fn rlxd_push_output_a_new_screen_holds_already_is_not_sent_to_a_client_that_lags() {
    let home = TestHome::new();
    home.start();
    let mut one = connect_as(&home, Role::Tui, "one");
    // More than a socket holds, though far less than the bus keeps; then twenty lines.
    let script = "read a; head -c 1000000 /dev/zero | tr '\\0' x; echo; echo first; read b; \
                  i=0; while [ $i -lt 20 ]; do i=$((i+1)); echo line $i; done; read c";
    let id = spawn(&mut one, &json!(["sh", "-c", script]));
    let params = PtySubscribeParams::new(&id, true).unwrap();
    let mut lags = connect_as(&home, Role::Tui, "lags")
        .subscribe_pty(&params)
        .unwrap();
    let told = |one: &mut Connection, word: &str| {
        done(one, "pty.write", &json!({"pty_id": id, "text": "\r"}));
        eventually(word, || {
            let shown = done(one, "pty.screen", &json!({"pty_id": id}));
            shown["text"].as_str().unwrap().contains(word)
        });
    };
    told(&mut one, "first");
    done(&mut one, "pty.resize", &size(100, 30, &id));
    told(&mut one, "line 20");
    let mut seen = Vec::new();
    let mut killed = false;
    while let Next::Event(event) = lags.next_frame().unwrap() {
        let event: Value = serde_json::from_str(&event.line).unwrap();
        assert_ne!(event["type"], "daemon.gap");
        seen.push(event);
        if !killed && screens(&seen).len() == 2 {
            done(&mut one, "pty.kill", &json!({"pty_id": id}));
            killed = true;
        }
    }
    assert_eq!(seen.pop().unwrap()["type"], "pty.exited");
    seen.remove(0); // the screen it started from
    let at = seen.iter().position(is_screen).unwrap();
    let screen = seen[at]["data"]["text"].as_str().unwrap();
    assert!(screen.contains("line 20"), "{screen}");
    in_order(&home, &id, &seen);
}

/// rlx-app's second: a person drags.
#[test]
fn rlxd_push_a_drag_of_twenty_sizes_sends_a_few_screens_and_the_last_is_the_final_size() {
    let home = TestHome::new();
    home.start();
    let mut one = connect_as(&home, Role::Tui, "one");
    let id = echoes(&mut one);
    let stream = Stream::of(&home, &id);
    let started = Instant::now();
    for step in 1..=20 {
        done(&mut one, "pty.resize", &size(80 + step, 24, &id));
        std::thread::sleep(Duration::from_millis(10));
    }
    let took = started.elapsed();
    let seen = stream.until("the final size", |seen| screens(seen).contains(&(100, 24)));
    let drawn = screens(&seen);
    // One at once, one every 100 ms, and the last.
    let most = 2 + took.as_millis() / 100;
    println!("{} screens for 20 sizes in {took:?}", drawn.len());
    assert!(drawn.len() as u128 <= most, "{drawn:?} in {took:?}");
    let later = stream.during(Duration::from_millis(400));
    assert_eq!(screens(&later), [], "the final size was the last");
}

/// A view opened while someone drags (the manager's check, 2026-12-14): it starts at the size
/// as of its subscribe, and goes only forward from there.
#[test]
fn rlxd_push_a_stream_opened_in_the_middle_of_a_drag_never_shows_an_older_size() {
    let home = TestHome::new();
    home.start();
    let mut one = connect_as(&home, Role::Tui, "one");
    let id = echoes(&mut one);
    // The widths asked for and answered so far, each wider than the one before it.
    let (asked, answered) = (AtomicU16::new(80), AtomicU16::new(80));
    let last = 480;
    let streams = std::thread::scope(|scope| {
        scope.spawn(|| {
            for cols in 81..=last {
                asked.store(cols, Ordering::SeqCst);
                done(&mut one, "pty.resize", &size(cols, 24, &id));
                answered.store(cols, Ordering::SeqCst);
                std::thread::sleep(Duration::from_millis(2));
            }
        });
        let mut streams = Vec::new();
        while answered.load(Ordering::SeqCst) < last && streams.len() < 20 {
            let before = answered.load(Ordering::SeqCst);
            let mut stream = connect_as(&home, Role::Tui, "opens")
                .subscribe_pty(&PtySubscribeParams::new(&id, true).unwrap())
                .unwrap();
            let Next::Event(first) = stream.next_frame().unwrap() else {
                panic!("the stream ended");
            };
            let after = asked.load(Ordering::SeqCst);
            let first: Value = serde_json::from_str(&first.line).unwrap();
            let shown = u16::try_from(first["data"]["cols"].as_u64().unwrap()).unwrap();
            assert!(
                (before..=after).contains(&shown),
                "opened at {shown}: {before} was answered before it, {after} asked after"
            );
            streams.push((stream, shown));
            std::thread::sleep(Duration::from_millis(20));
        }
        streams
    });
    let opened: Vec<u16> = streams.iter().map(|(_, shown)| *shown).collect();
    println!("opened at {opened:?}");
    assert!(
        opened.iter().filter(|&&at| at > 80 && at < last).count() > 3,
        "none was opened in the middle: {opened:?}"
    );
    for (mut stream, opened) in streams {
        let mut widths = vec![u64::from(opened)];
        while widths.last() != Some(&u64::from(last)) {
            let Next::Event(event) = stream.next_frame().unwrap() else {
                panic!("the stream ended at {widths:?}");
            };
            let event: Value = serde_json::from_str(&event.line).unwrap();
            if is_screen(&event) {
                widths.push(event["data"]["cols"].as_u64().unwrap());
            }
        }
        assert!(widths.is_sorted_by(|a, b| a < b), "{widths:?}");
    }
}

/// rlx-app's third.
#[test]
fn rlxd_push_a_resize_to_the_size_it_has_sends_nothing() {
    let home = TestHome::new();
    home.start();
    let mut one = connect_as(&home, Role::Tui, "one");
    let id = echoes(&mut one);
    let stream = Stream::of(&home, &id);
    done(&mut one, "pty.resize", &size(80, 24, &id));
    done(&mut one, "pty.claim_size", &size(80, 24, &id));
    say(&mut one, &id, "still");
    let seen = stream.until("the word", |seen| printed(seen).contains("still"));
    assert_eq!(screens(&seen), []);
    let run = home.rlxd(&[
        "call",
        "events.subscribe",
        r#"{"topics":["pty"],"since":0,"follow":false}"#,
    ]);
    let events = run.lines();
    assert!(!events.is_empty());
    assert!(
        events.iter().all(|e| e["type"] != "pty.resized"),
        "{events:?}"
    );
}

/// A screen held back during a drag holds back neither the PTY's end nor the stream's.
#[test]
fn a_pty_killed_while_a_screen_is_held_back_still_says_how_it_ended() {
    let home = TestHome::new();
    home.start();
    let mut one = connect_as(&home, Role::Tui, "one");
    for round in 0..5 {
        let id = echoes(&mut one);
        let stream = Stream::of(&home, &id);
        done(&mut one, "pty.resize", &size(90, 24, &id));
        stream.until("the first screen", |seen| seen.iter().any(is_screen));
        done(&mut one, "pty.resize", &size(100, 24, &id)); // held for 100 ms
        done(&mut one, "pty.kill", &json!({"pty_id": id}));
        let seen = stream.until("its end", |seen| {
            seen.last().is_some_and(|line| line["ok"] == true)
        });
        assert!(says_its_end(&seen), "round {round}: {seen:#?}");
    }
}

/// Whether the last thing a stream said before its reply is that its PTY's process ended, and
/// by one `pty.exited` at most.
fn says_its_end(seen: &[Value]) -> bool {
    let [.., last, reply] = seen else {
        return false;
    };
    let exits = seen.iter().filter(|e| e["type"] == "pty.exited").count();
    reply["ok"] == true
        && (last["type"] == "pty.exited" || last["data"]["exited"] == true)
        && exits <= 1
}

/// On Windows a ConPTY holds its first process until its own question is answered, which it
/// is not once the PTY is ending, and only then does that process join the PTY's job: a kill
/// that ended the job alone left it waiting, and let the PTY go 4 s later with no end said.
#[test]
fn a_pty_killed_as_it_starts_says_how_it_ended_and_soon() {
    let home = TestHome::new();
    home.start();
    let mut one = connect_as(&home, Role::Tui, "one");
    for round in 0..5 {
        let id = echoes(&mut one);
        let stream = Stream::of(&home, &id);
        let asked = Instant::now();
        done(&mut one, "pty.kill", &json!({"pty_id": id}));
        let took = asked.elapsed();
        let seen = stream.until("its end", |seen| {
            seen.last().is_some_and(|line| line["ok"] == true)
        });
        assert!(says_its_end(&seen), "round {round}: {seen:#?}");
        assert!(
            took < Duration::from_millis(3_500),
            "round {round}: {took:?}"
        );
    }
}

/// A screen that says `exited` says the end: neither a stream that got one for a new size, nor
/// one opened on an ended PTY, gets an older `pty.exited` after it.
#[test]
fn a_stream_told_of_the_end_by_a_screen_is_not_told_again() {
    let home = TestHome::new();
    home.start();
    let mut one = connect_as(&home, Role::Tui, "one");
    let argv = if cfg!(windows) {
        json!(["cmd", "/q", "/c", "set /p x=ready"])
    } else {
        json!(["sh", "-c", "printf ready; read x"])
    };
    let id = spawn(&mut one, &argv);
    ready(&mut one, &id);
    let stream = Stream::of(&home, &id);
    done(&mut one, "pty.resize", &size(90, 24, &id));
    stream.until("the first screen", |seen| seen.iter().any(is_screen));
    done(&mut one, "pty.resize", &size(100, 24, &id)); // held for 100 ms
    done(&mut one, "pty.write", &json!({"pty_id": id, "text": "\r"}));
    let ended = |e: &Value| e["type"] == "pty.exited" || e["data"]["exited"] == true;
    stream.until("its process ended", |seen| seen.iter().any(ended));
    let late = Stream::of(&home, &id);
    done(&mut one, "pty.kill", &json!({"pty_id": id}));
    for stream in [stream, late] {
        let rest = stream.until("its reply", |seen| {
            seen.last().is_some_and(|line| line["ok"] == true)
        });
        assert!(
            rest.iter().all(|e| e["type"] != "pty.exited"),
            "told again: {rest:#?}"
        );
    }
}

/// A process that outlives its kill takes no stream's last word with it: rlxd says the end
/// itself before the PTY goes, once, whenever that process ends.
#[test]
fn a_pty_whose_process_outlives_its_kill_still_says_its_end_once() {
    let home = TestHome::new().with_env("RLXD_TEST_PTY_OUTLIVES_KILL", "1");
    home.start();
    let mut one = connect_as(&home, Role::Tui, "one");
    let id = echoes(&mut one);
    let stream = Stream::of(&home, &id);
    say(&mut one, &id, "hello");
    stream.until("the word", |seen| printed(seen).contains("hello"));
    done(&mut one, "pty.kill", &json!({"pty_id": id}));
    let seen = stream.until("its end", |seen| {
        seen.last().is_some_and(|line| line["ok"] == true)
    });
    assert!(says_its_end(&seen), "{seen:#?}");
    let end = &seen[seen.len() - 2]["data"];
    if cfg!(windows) {
        assert_eq!((&end["status"], end.get("signal")), (&json!(1), None));
    } else {
        assert_eq!((&end["status"], &end["signal"]), (&json!(137), &json!(9)));
    }
    std::thread::sleep(Duration::from_secs(1)); // its process ends with its terminal
    let run = home.rlxd(&[
        "call",
        "events.subscribe",
        r#"{"topics":["pty"],"since":0,"follow":false}"#,
    ]);
    let ends = run.lines();
    let ends = ends.iter().filter(|e| e["type"] == "pty.exited").count();
    assert_eq!(ends, 1);
}

/// A program that prints faster than its client reads leaves the stream with more to send for
/// ever. What the client asks on that connection is read between batches all the same: a
/// Ctrl-C into a flood is what ends it.
#[test]
fn rlxd_push_a_key_typed_into_a_flood_never_waits_for_the_stream_to_catch_up() {
    let home = TestHome::new();
    home.start();
    let mut one = connect_as(&home, Role::Tui, "one");
    let argv = if cfg!(windows) {
        json!([
            "cmd",
            "/q",
            "/c",
            "for /l %i in (0,0,1) do @echo a flood of words"
        ])
    } else {
        json!(["sh", "-c", "exec yes 'a flood of words'"])
    };
    let id = spawn(&mut one, &argv);
    let mut command = home.command(&["pipe", "--role", "tui"]);
    command.stdin(Stdio::piped()).stdout(Stdio::piped());
    let mut child = launch(&mut command).expect("rlxd starts");
    let mut stdin = child.stdin.take().unwrap();
    let mut ask = |frame: Value| {
        std::io::Write::write_all(&mut stdin, format!("{frame}\n").as_bytes()).unwrap();
    };
    ask(json!({"id": 1, "method": "pty.subscribe",
        "params": {"pty_id": id, "read_only": false}}));
    let lines = std::io::BufRead::lines(std::io::BufReader::new(child.stdout.take().unwrap()));
    let (mut read, mut asked) = (0, None);
    let mut took = None;
    for line in lines {
        read += 1;
        if read % 10 == 0 {
            std::thread::sleep(Duration::from_millis(10)); // a client busy with other things
        }
        if read == 300 {
            ask(json!({"id": 2, "method": "pty.write",
                "params": {"pty_id": id, "keys": ["C-c"]}}));
            asked = Some(Instant::now());
        }
        let Some(since) = asked else { continue };
        if serde_json::from_str::<Value>(&line.unwrap()).unwrap()["id"] == 2 {
            took = Some(since.elapsed());
            break;
        }
        if since.elapsed() > LIMIT {
            break;
        }
    }
    let _ = child.kill();
    let _ = child.wait();
    let took = took.expect("the key was never read");
    assert!(took < Duration::from_secs(3), "{took:?}");
    eventually("the Ctrl-C ended the flood", || {
        listed(&mut one, &id)["exited"] == true
    });
}

/// A client that reads nothing while its PTY ends, and while so much else happens that the
/// bus drops that end, is told it all the same.
#[test]
fn a_stream_too_far_behind_for_its_ptys_end_still_says_it_last() {
    let home = TestHome::new();
    home.start();
    let mut one = connect_as(&home, Role::Tui, "one");
    // More than any OS holds for a client that reads nothing.
    let mut big = (0..400)
        .map(|n| format!("{n:04}{}", "x".repeat(900)))
        .collect::<Vec<_>>()
        .join("\r\n");
    big.push_str("\r\nTHE END\r\n");
    std::fs::write(home.root().join("big.txt"), big).unwrap();
    let argv = if cfg!(windows) {
        json!(["cmd", "/q", "/c", "set /p x=ready& type big.txt& set /p x="])
    } else {
        json!(["sh", "-c", "printf ready; read x; cat big.txt; read x"])
    };
    let params = json!({"argv": argv, "cols": 1000, "rows": 500, "cwd": home.root()});
    let data = done(&mut one, "pty.spawn", &params);
    let id = data["pty_id"].as_str().unwrap();
    ready(&mut one, id);

    let params = PtySubscribeParams::new(id, true).unwrap();
    let mut behind = connect_as(&home, Role::Tui, "behind")
        .subscribe_pty(&params)
        .unwrap();
    let mut next = || match behind.next_frame().unwrap() {
        Next::Event(event) => serde_json::from_str::<Value>(&event.line).unwrap(),
        Next::End(reply) => serde_json::from_str(&reply.line).unwrap(),
    };
    assert_eq!(next()["type"], "pty.snapshot"); // and it reads no more until the end
    done(&mut one, "pty.write", &json!({"pty_id": id, "text": "\r"}));
    eventually("all of it is on the screen", || {
        let screen = done(&mut one, "pty.screen", &json!({"pty_id": id}));
        screen["text"].as_str().unwrap().contains("THE END")
    });
    done(&mut one, "pty.kill", &json!({"pty_id": id}));
    home.emit(12_000); // the bus keeps the last 10,000

    let mut seen = vec![next()];
    while seen.last().unwrap()["ok"] != true {
        seen.push(next());
    }
    assert!(
        says_its_end(&seen),
        "{:?}",
        seen.iter().rev().take(3).collect::<Vec<_>>()
    );
}

#[test]
fn a_claim_sizes_the_pty_and_keeps_a_view_that_only_looks_from_resizing_it() {
    let home = TestHome::new();
    home.start();
    let mut tui = connect_as(&home, Role::Tui, "rlx-tui");
    let mut other = connect_as(&home, Role::Cli, "other");
    let id = echoes(&mut tui);
    assert!(listed(&mut tui, &id).get("size_owner").is_none());
    let looks = |cols: u16| {
        let mut params = size(cols, 24, &id);
        params["unless_owned"] = json!(true);
        params
    };
    // Nobody owns it: a view that only looks sizes it, and owns nothing by that.
    done(&mut other, "pty.resize", &looks(90));
    assert!(listed(&mut tui, &id).get("size_owner").is_none());

    done(&mut tui, "pty.claim_size", &size(100, 30, &id));
    let now = listed(&mut other, &id);
    assert_eq!((&now["cols"], &now["rows"]), (&json!(100), &json!(30)));
    assert_eq!(now["size_owner"], "rlx-tui");
    let screen = done(&mut other, "pty.screen", &json!({"pty_id": id}));
    assert_eq!(screen["size_owner"], "rlx-tui", "a screen says it too");
    let error = refused(&mut other, "pty.resize", &looks(90));
    assert_eq!(error["code"], "size_owned", "{error}");
    assert_eq!(error["detail"], json!({"client": "rlx-tui"}), "{error}");
    assert_eq!(listed(&mut other, &id)["cols"], 100);
    done(&mut tui, "pty.resize", &looks(101)); // its own

    // rlx.app's Fit: a plain resize is made whoever owns the size, and takes it from nobody.
    done(&mut other, "pty.resize", &size(70, 20, &id));
    let fit = listed(&mut tui, &id);
    assert_eq!(
        (&fit["cols"], &fit["size_owner"]),
        (&json!(70), &json!("rlx-tui"))
    );

    // The last to claim it owns it.
    done(&mut other, "pty.claim_size", &size(80, 24, &id));
    assert_eq!(listed(&mut tui, &id)["size_owner"], "other");
    let error = refused(&mut tui, "pty.resize", &looks(100));
    assert_eq!(error["detail"], json!({"client": "other"}), "{error}");
}

#[test]
fn a_claim_ends_with_its_connection_however_that_ends() {
    let home = TestHome::new();
    home.start();
    let mut one = connect_as(&home, Role::Tui, "one");
    let id = echoes(&mut one);
    let nobodys = |one: &mut Connection, what: &str| {
        eventually(what, || listed(one, &id).get("size_owner").is_none());
        let mut looks = size(80, 24, &id);
        looks["unless_owned"] = json!(true);
        done(one, "pty.resize", &looks);
    };

    let mut closes = connect_as(&home, Role::Tui, "closes");
    done(&mut closes, "pty.claim_size", &size(100, 30, &id));
    assert_eq!(listed(&mut one, &id)["size_owner"], "closes");
    drop(closes);
    nobodys(&mut one, "a closed connection owns nothing");

    // A client that is killed (SIGKILL; TerminateProcess on Windows) says nothing.
    let mut command = home.command(&["pipe", "--client", "rlx-tui:1:ssh"]);
    command.stdin(Stdio::piped()).stdout(Stdio::piped());
    let mut child = launch(&mut command).expect("rlxd starts");
    let claim = json!({"id": 1, "method": "pty.claim_size", "params": size(110, 30, &id)});
    let mut stdin = child.stdin.take().unwrap();
    std::io::Write::write_all(&mut stdin, format!("{claim}\n").as_bytes()).unwrap();
    eventually("it owns the size", || {
        listed(&mut one, &id)["size_owner"] == "rlx-tui:1:ssh"
    });
    child.kill().unwrap();
    child.wait().unwrap();
    nobodys(&mut one, "a killed client owns nothing");
    drop(stdin);

    // One that streams the PTY owns it too, until its stream's connection closes.
    let params = PtySubscribeParams::new(&id, false).unwrap();
    let mut stream = connect_as(&home, Role::Tui, "streams")
        .subscribe_pty(&params)
        .unwrap();
    let claim = size(90, 30, &id).as_object().unwrap().clone();
    stream.send("pty.claim_size", claim).unwrap();
    eventually("it owns the size", || {
        listed(&mut one, &id)["size_owner"] == "streams"
    });
    drop(stream);
    nobodys(&mut one, "a closed stream owns nothing");
}

#[test]
fn a_claim_is_refused_where_a_resize_is() {
    let home = TestHome::new();
    home.start();
    let mut one = connect_as(&home, Role::Tui, "one");
    let id = echoes(&mut one);
    let mut remote = connect_as(&home, Role::Remote, "phone");
    let error = refused(&mut remote, "pty.claim_size", &size(90, 24, &id));
    assert_eq!(error["code"], "role_not_allowed", "{error}");
    let nobody = "0".repeat(32);
    let error = refused(&mut one, "pty.claim_size", &size(90, 24, &nobody));
    assert_eq!(error["code"], "unknown_pty", "{error}");
    let error = refused(&mut one, "pty.claim_size", &size(0, 24, &id));
    assert_eq!(error["code"], "invalid_params", "{error}");

    // Its program ended: said so, and not that someone owns the size.
    let argv = if cfg!(windows) {
        json!(["cmd", "/c", "set /p x="])
    } else {
        json!(["sh", "-c", "read x"])
    };
    let over = spawn(&mut one, &argv);
    done(&mut one, "pty.claim_size", &size(90, 24, &over));
    done(
        &mut one,
        "pty.write",
        &json!({"pty_id": over, "text": "\r"}),
    );
    eventually("it ends", || listed(&mut one, &over)["exited"] == true);
    let mut other = connect_as(&home, Role::Tui, "other");
    let mut looks = size(80, 24, &over);
    for method in ["pty.claim_size", "pty.resize"] {
        let error = refused(&mut other, method, &looks);
        assert_eq!(error["code"], "pty_exited", "{method}: {error}");
        looks["unless_owned"] = json!(true);
    }
    assert_eq!(listed(&mut one, &over)["size_owner"], "one");
}

/// A `hello` may name its client with any text at all, and `pty.list` goes on for everyone.
#[test]
fn a_client_of_any_name_may_own_a_size() {
    let home = TestHome::new();
    home.start();
    let mut one = connect_as(&home, Role::Tui, "one");
    let id = echoes(&mut one);
    let long = "x".repeat(500);
    for (name, shown) in [
        ("rlx \u{1b}[31mred\n", "rlx [31mred".to_owned()),
        ("\u{7}", "unnamed".to_owned()),
        (long.as_str(), "x".repeat(128)),
        ("Ava's Mac · 日本", "Ava's Mac · 日本".to_owned()),
    ] {
        let mut named = connect_as(&home, Role::Tui, name);
        done(&mut named, "pty.claim_size", &size(90, 24, &id));
        assert_eq!(listed(&mut one, &id)["size_owner"], shown.as_str());
    }
}

/// `rlxd attach` takes the size when its person opens the PTY or resizes their terminal, and
/// leaves it alone when someone else changes it, such as rlx.app's Fit.
#[cfg(unix)]
#[test]
fn attach_takes_the_size_for_its_persons_acts_and_never_back_from_another() {
    let home = TestHome::new();
    home.start();
    let mut one = connect_as(&home, Role::Tui, "one");
    let inner = echoes(&mut one);
    let root = home.root().to_string_lossy().to_string();
    let argv = [env!("CARGO_BIN_EXE_rlxd"), "attach", &inner];
    let params = json!({"argv": argv, "cols": 100, "rows": 30, "env": {"RLX_HOME": root}});
    let outer = done(&mut one, "pty.spawn", &params)["pty_id"].clone();
    let outer = outer.as_str().unwrap();
    let of = |one: &mut Connection| {
        let now = listed(one, &inner);
        (now["cols"].as_u64().unwrap(), now["size_owner"].clone())
    };
    let attachs = json!("rlxd-attach");
    eventually("attach takes the size", || {
        of(&mut one) == (100, attachs.clone())
    });

    done(&mut one, "pty.resize", &size(70, 20, &inner)); // a Fit
    let deadline = Instant::now() + Duration::from_secs(1);
    while Instant::now() < deadline {
        assert_eq!(of(&mut one), (70, attachs.clone()), "attach took it back");
        std::thread::sleep(Duration::from_millis(20));
    }
    done(
        &mut one,
        "pty.write",
        &json!({"pty_id": outer, "text": "typed\r"}),
    );
    eventually("attach goes on", || {
        let shown = done(&mut one, "pty.screen", &json!({"pty_id": inner}));
        shown["text"].as_str().unwrap().contains("typed")
    });
    assert_eq!(of(&mut one).0, 70);

    done(&mut one, "pty.resize", &size(120, 30, outer)); // their terminal
    eventually("attach takes the size again", || of(&mut one).0 == 120);
    done(&mut one, "pty.kill", &json!({"pty_id": outer}));
    eventually("attach's end ends its claim", || {
        of(&mut one) == (120, Value::Null)
    });
}
