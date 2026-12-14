//! #90: every part of rlxd's protocol v1 that rlx.app's developer app uses, pinned, so
//! none changes under it without this file saying which. The list, and the rlx commands'
//! half of it, is `tests/test_dev_app_contract.py`, whose guard names each test here.
//!
//! ```sh
//! cargo test --manifest-path rlxd/Cargo.toml -p rlxd-client --test dev_app_contract
//! ```
//!
//! - **As rlx.app calls it.** Through rlxd-client, as a `tui` named `rlx.app`, with the
//!   params rlx.app sends, each held to its JSON: a builder that sent something else
//!   would change what rlxd is asked.
//! - **As rlx.app reads it.** By the same types' fields (`PtyInfo`, `PtyScreen`), so one
//!   renamed or given another type doesn't compile here either, and by the reply's own
//!   keys, which an rlx.app built before the change reads.
//! - **A pin that fails is a change to a contract.** Tell the rlx-app manager before
//!   changing what it holds.
//!
//! The harness is rlxd's (`crates/rlxd/tests/common`), as `contract.rs` has it: a temp
//! home and an rlxd of its own for each test, and no real Claude.

#[path = "../../rlxd/tests/common/mod.rs"]
mod common;

use std::path::Path;

use common::{TestHome, eventually};
use rlxd_client::proto::{
    HelloParams, MAX_PTY_WRITE, PROTOCOL_VERSION, PtyInfo, PtyResizeParams, PtyScreen,
    PtyScreenParams, PtySubscribeParams, Role, b64,
};
use rlxd_client::{Connection, Home, MAX_LINE, Next, Reply};
use serde_json::{Value, json};

/// How many lines of history rlx.app asks for.
const SCROLLBACK: u32 = 2000;

fn started() -> TestHome {
    let home = TestHome::new();
    home.start();
    home
}

/// rlx.app's `hello`, as it builds it.
fn app_hello(home: &TestHome) -> HelloParams {
    HelloParams::new(home.token(), "rlx.app", "0.1.0", Role::Tui).unwrap()
}

/// One of rlx.app's connections: it opens one for its calls, and one for each view.
fn app(home: &TestHome) -> Connection {
    let mut connection = Connection::open(&Home::at(home.root())).unwrap();
    let reply = connection.hello(&app_hello(home)).unwrap();
    assert!(reply.is_ok(), "hello: {}", reply.line);
    connection
}

fn ask(connection: &mut Connection, method: &str, params: &Value) -> Reply {
    connection
        .request(method, params.as_object().cloned().unwrap())
        .unwrap_or_else(|e| panic!("{method}: {e}"))
}

/// The `data` of a call that must be `ok`.
fn data(connection: &mut Connection, method: &str, params: &Value) -> Value {
    let reply = ask(connection, method, params);
    assert!(reply.is_ok(), "{method} {params}: {}", reply.line);
    line(&reply)["data"].clone()
}

/// The `error` of a call that must be refused as `code`.
fn refused(reply: &Reply, code: &str) -> Value {
    let said = line(reply);
    assert_eq!(said["ok"], false, "{said}");
    assert_eq!(said["error"]["code"], code, "{said}");
    assert!(said["error"]["message"].is_string(), "{said}");
    said["error"].clone()
}

fn line(reply: &Reply) -> Value {
    serde_json::from_str(&reply.line).unwrap()
}

/// `found` has every one of `keys`, named when one is gone.
fn has(surface: &str, found: &Value, keys: &[&str]) {
    let gone: Vec<_> = keys.iter().filter(|k| found.get(**k).is_none()).collect();
    assert!(
        gone.is_empty(),
        "rlx.app reads {surface}'s {gone:?}: {found:#}"
    );
}

/// A program that shows what is typed into it, and runs until it is killed.
fn echoes() -> Value {
    if cfg!(windows) {
        json!(["cmd"])
    } else {
        json!(["cat"])
    }
}

/// A program that prints `ready ` and ends, exit 0.
fn ends() -> Value {
    if cfg!(windows) {
        json!(["cmd", "/c", "echo ready "])
    } else {
        json!(["sh", "-c", "printf 'ready \\n'"])
    }
}

/// A PTY for rlx.app to look at, as rlx's own agents' are: its id.
fn pty(connection: &mut Connection, argv: &Value) -> String {
    let spawned = data(
        connection,
        "pty.spawn",
        &json!({"argv": argv, "cols": 80, "rows": 24}),
    );
    spawned["pty_id"].as_str().unwrap().to_owned()
}

fn screen_params(id: &str) -> Value {
    let params = PtyScreenParams::new(id)
        .unwrap()
        .with_scrollback(SCROLLBACK)
        .with_keep_trailing_spaces(true)
        .with_include_modes(true);
    serde_json::to_value(&params).unwrap()
}

fn subscribe_params(id: &str) -> PtySubscribeParams {
    PtySubscribeParams::new(id, false)
        .unwrap()
        .with_keep_trailing_spaces(true)
        .with_include_modes(true)
}

/// `pty.screen` as rlx.app asks for it: its reply's own keys, and as [`PtyScreen`].
fn screen(connection: &mut Connection, id: &str) -> (Value, PtyScreen) {
    let shown = data(connection, "pty.screen", &screen_params(id));
    let read = serde_json::from_value(shown.clone()).unwrap();
    (shown, read)
}

fn shows(connection: &mut Connection, id: &str, text: &str) {
    eventually(&format!("the screen shows {text:?}"), || {
        screen(connection, id).1.text.contains(text)
    });
}

#[test]
fn hello() {
    let home = started();
    let says = app_hello(&home);
    assert_eq!(
        serde_json::to_value(&says).unwrap(),
        json!({
            "token": home.token(),
            "protocol_version": 1,
            "client": "rlx.app",
            "client_version": "0.1.0",
            "role": "tui",
            "capabilities": [],
        })
    );
    let mut connection = Connection::open(&Home::at(home.root())).unwrap();
    let reply = line(&connection.hello(&says).unwrap());
    assert_eq!(reply["schema_version"], 1, "{reply}");
    assert_eq!(reply["data"]["protocol_version"], 1, "{reply}");
}

#[test]
fn a_hello_that_is_refused() {
    let home = started();
    let says = |change: &dyn Fn(&mut Value)| {
        let mut params = serde_json::to_value(app_hello(&home)).unwrap();
        change(&mut params);
        let mut connection = Connection::open(&Home::at(home.root())).unwrap();
        ask(&mut connection, "hello", &params)
    };
    refused(
        &says(&|p| p["token"] = json!("0".repeat(64))),
        "unauthorized",
    );
    let other = refused(
        &says(&|p| p["protocol_version"] = json!(2)),
        "incompatible_protocol",
    );
    assert_eq!(other["detail"]["supported"], json!([1]), "{other}");
    // Any other first frame is unauthorized too (handoff 7.2), whatever is wrong with it:
    // invalid_params and invalid_request are a call's ([`the_codes_a_view_handles`]).
    refused(&says(&|p| p["role"] = json!("nobody")), "unauthorized");
}

#[test]
fn status() {
    let home = started();
    data(&mut app(&home), "status", &json!({}));
}

#[test]
fn pty_list() {
    let home = started();
    let mut app = app(&home);
    let id = pty(&mut app, &echoes());
    let listed = data(&mut app, "pty.list", &json!({}));
    has("pty.list", &listed, &["ptys"]);
    let [ours] = listed["ptys"].as_array().unwrap().as_slice() else {
        panic!("one PTY: {listed:#}")
    };
    has("pty.list's ptys[]", ours, &["pty_id", "cols", "rows"]);
    let ours: PtyInfo = serde_json::from_value(ours.clone()).unwrap();
    assert_eq!((ours.pty_id, ours.cols, ours.rows), (id, 80, 24));
}

#[test]
fn pty_screen() {
    let home = started();
    let mut app = app(&home);
    let live = pty(&mut app, &echoes());
    let (shown, read) = screen(&mut app, &live);
    let always = [
        "text",
        "cursor",
        "cols",
        "rows",
        "alternate",
        "history",
        "seq",
        "exited",
    ];
    has("pty.screen", &shown, &always);
    has(
        "pty.screen's cursor",
        &shown["cursor"],
        &["x", "y", "visible"],
    );
    let _: (u16, u16, bool) = (read.cursor.x, read.cursor.y, read.cursor.visible);
    let _: (u32, u64) = (read.history, read.seq);
    assert_eq!((read.cols, read.rows), (80, 24));
    assert_eq!((read.alternate, read.exited), (false, false));
    // Said only once there is one: the app reads each as absent until then.
    assert_eq!((read.status, read.signal, read.error), (None, None, None));

    let over = pty(&mut app, &ends());
    eventually("its program ended", || screen(&mut app, &over).1.exited);
    let (shown, _) = screen(&mut app, &over);
    assert_eq!(shown["status"], 0, "{shown:#}");
    #[cfg(unix)]
    {
        let killed = pty(&mut app, &json!(["sh", "-c", "kill -9 $$"]));
        eventually("a signal ended it", || screen(&mut app, &killed).1.exited);
        let (shown, _) = screen(&mut app, &killed);
        assert_eq!(
            (&shown["status"], &shown["signal"]),
            (&json!(137), &json!(9))
        );
    }
}

#[test]
fn the_screens_two_flags() {
    let home = started();
    let mut app = app(&home);
    let id = pty(&mut app, &ends());
    assert_eq!(
        screen_params(&id),
        json!({
            "pty_id": id,
            "scrollback": 2000,
            "keep_trailing_spaces": true,
            "include_modes": true,
        })
    );
    assert_eq!(
        serde_json::to_value(subscribe_params(&id)).unwrap(),
        json!({
            "pty_id": id,
            "read_only": false,
            "keep_trailing_spaces": true,
            "include_modes": true,
        })
    );
    shows(&mut app, &id, "ready");
    let (shown, _) = screen(&mut app, &id);
    has("pty.screen", &shown, &["modes", "main_screen"]);
    let kept = |shown: &Value| shown["text"].as_str().unwrap().starts_with("ready ");
    assert!(kept(&shown), "its trailing space is kept: {shown:#}");
    let plain = data(&mut app, "pty.screen", &json!({ "pty_id": id }));
    assert!(!kept(&plain) && plain.get("modes").is_none(), "{plain:#}");
    let mut view = self::app(&home)
        .subscribe_pty(&subscribe_params(&id))
        .unwrap();
    let Next::Event(first) = view.next_frame().unwrap() else {
        panic!("the screen comes first")
    };
    let first: Value = serde_json::from_str(&first.line).unwrap();
    has("pty.snapshot", &first["data"], &["modes", "main_screen"]);
    assert!(kept(&first["data"]), "{first:#}");
}

#[test]
fn pty_subscribe() {
    let home = started();
    let mut calls = app(&home);
    let id = pty(&mut calls, &echoes());
    let mut view = app(&home).subscribe_pty(&subscribe_params(&id)).unwrap();
    let mut seen: Vec<Value> = Vec::new();
    let mut printed = Vec::new();
    let end = loop {
        match view.next_frame().unwrap() {
            Next::Event(event) => {
                let event: Value = serde_json::from_str(&event.line).unwrap();
                let envelope = ["schema_version", "seq", "time", "topic", "type", "data"];
                has("an event", &event, &envelope);
                assert_eq!(event["data"]["pty_id"], id.as_str(), "{event:#}");
                if seen.is_empty() {
                    data(
                        &mut calls,
                        "pty.write",
                        &json!({"pty_id": id, "text": "typed"}),
                    );
                }
                if event["type"] == "pty.output" {
                    let bytes = event["data"]["bytes_b64"].as_str().unwrap();
                    printed.extend(b64::decode(bytes).expect("standard base64"));
                    if String::from_utf8_lossy(&printed).contains("typed") {
                        ask(&mut calls, "pty.kill", &json!({ "pty_id": id }));
                    }
                }
                seen.push(event);
            }
            Next::End(reply) => break reply,
        }
    };
    assert!(end.is_ok(), "{}", end.line);
    assert_eq!(seen[0]["type"], "pty.snapshot", "{:#}", seen[0]);
    let shown: PtyScreen = serde_json::from_value(seen[0]["data"].clone()).unwrap();
    assert_eq!((shown.cols, shown.rows), (80, 24));
    let exited = seen.last().unwrap();
    assert_eq!(exited["type"], "pty.exited", "{exited:#}");
    has("pty.exited", &exited["data"], &["pty_id", "status"]);
}

#[test]
fn pty_write_and_resize() {
    let home = started();
    let mut app = app(&home);
    let id = pty(&mut app, &echoes());
    // The whole of what rlx.app sends: 10 to 1000 columns, 4 to 1000 rows.
    for (cols, rows) in [(10, 4), (1000, 1000), (100, 30)] {
        let params = PtyResizeParams::new(&id, cols, rows).unwrap();
        let params = serde_json::to_value(&params).unwrap();
        assert_eq!(params, json!({"pty_id": id, "cols": cols, "rows": rows}));
        data(&mut app, "pty.resize", &params);
        let (_, read) = screen(&mut app, &id);
        assert_eq!((read.cols, read.rows), (cols, rows));
    }
    for (input, then) in [
        (json!({"text": "by text"}), "by text"),
        (json!({"paste": "by paste"}), "by paste"),
        (json!({"keys": ["z"]}), "by pastez"),
    ] {
        let mut params = input;
        params["pty_id"] = json!(id);
        data(&mut app, "pty.write", &params);
        shows(&mut app, &id, then);
    }
    // tmux's names for keys, the one that ends the program last.
    for key in ["Enter", "Escape", "Up", "M-x", "BTab", "F5", "C-c"] {
        data(&mut app, "pty.write", &json!({"pty_id": id, "keys": [key]}));
    }
}

/// What rlx.app agreed for the size of a PTY that rlx's TUI shows too (#89, 2026-12-14): its
/// *Fit*, a plain `pty.resize`, always works and is never `size_owned`; the view it has open
/// is told a new size, whoever gave it, by a fresh `pty.snapshot`; and `pty.list` names who
/// sizes it, beside Fit.
#[test]
fn a_ptys_size_and_who_owns_it() {
    let home = started();
    let mut app = app(&home);
    let id = pty(&mut app, &echoes());
    let mut view = self::app(&home)
        .subscribe_pty(&subscribe_params(&id))
        .unwrap();
    let mut shown = || loop {
        match view.next_frame().unwrap() {
            Next::Event(event) => {
                let event: Value = serde_json::from_str(&event.line).unwrap();
                if event["type"] == "pty.snapshot" {
                    let screen: PtyScreen = serde_json::from_value(event["data"].clone()).unwrap();
                    assert!(screen.modes.is_some(), "as the view asked: {event:#}");
                    return (screen.cols, screen.rows);
                }
            }
            Next::End(reply) => panic!("the view ended: {}", reply.line),
        }
    };
    assert_eq!(shown(), (80, 24));
    let owner = |app: &mut Connection| {
        let list = data(app, "pty.list", &json!({}));
        let info: PtyInfo = serde_json::from_value(list["ptys"][0].clone()).unwrap();
        info.size_owner
    };
    assert_eq!(owner(&mut app), None);

    // rlx's TUI opens the agent: it claims the size, and the app's view follows.
    let mut tui = Connection::open(&Home::at(home.root())).unwrap();
    let hello = HelloParams::new(home.token(), "rlx-tui", "0.11.0", Role::Tui).unwrap();
    assert!(tui.hello(&hello).unwrap().is_ok());
    let size = |cols: u16, rows: u16| json!({"pty_id": id, "cols": cols, "rows": rows});
    data(&mut tui, "pty.claim_size", &size(120, 40));
    assert_eq!(shown(), (120, 40));
    assert_eq!(owner(&mut app).as_deref(), Some("rlx-tui"));

    // Fit: made all the same, told to every view, and the TUI's claim stands.
    let fit = serde_json::to_value(PtyResizeParams::new(&id, 100, 30).unwrap()).unwrap();
    assert_eq!(fit, size(100, 30));
    data(&mut app, "pty.resize", &fit);
    assert_eq!(shown(), (100, 30));
    assert_eq!(owner(&mut app).as_deref(), Some("rlx-tui"));
    drop(tui);
    eventually("a TUI that closed owns nothing", || {
        owner(&mut app).is_none()
    });
}

#[test]
fn the_codes_a_view_handles() {
    let home = started();
    let mut app = app(&home);
    let nobody = "0".repeat(32);
    refused(
        &ask(&mut app, "pty.screen", &screen_params(&nobody)),
        "unknown_pty",
    );
    let write = |id: &str, text: &str| json!({"pty_id": id, "text": text});
    refused(
        &ask(&mut app, "pty.write", &write(&nobody, "x")),
        "unknown_pty",
    );
    refused(&ask(&mut app, "pty.no_such", &json!({})), "unknown_method");
    refused(&ask(&mut app, "pty.screen", &json!({})), "invalid_params");
    app.send_line("not a request").unwrap();
    refused(&app.read_reply().unwrap(), "invalid_request");

    let over = pty(&mut app, &ends());
    eventually("its program ended", || screen(&mut app, &over).1.exited);
    refused(
        &ask(&mut app, "pty.write", &write(&over, "x")),
        "pty_exited",
    );

    let live = pty(&mut app, &echoes());
    let long = "x".repeat(MAX_PTY_WRITE + 1);
    let error = refused(
        &ask(&mut app, "pty.write", &write(&live, &long)),
        "write_too_large",
    );
    let sizes = json!({"max": MAX_PTY_WRITE, "bytes": MAX_PTY_WRITE + 1});
    assert_eq!(error["detail"], sizes, "{error}");
}

#[test]
fn where_rlxd_is_found() {
    let home = started();
    let at = Home::at(home.root());
    assert_eq!(at.token(), home.root().join("rlxd").join("token"));
    let token = std::fs::read_to_string(at.token()).unwrap();
    assert_eq!(token.trim(), home.token());
    let pipe = at.pipe_name();
    let hash = pipe.strip_prefix(r"\\.\pipe\rlxd-").unwrap();
    assert!(is_hash(hash), "{pipe}");
    #[cfg(unix)]
    {
        use std::os::fd::AsFd;
        use std::os::unix::net::UnixStream;

        use rlxd_client::unix;

        let root = std::fs::canonicalize(home.root()).unwrap();
        assert_eq!(at.socket(), root.join("run").join("rlxd.sock"));
        // What rlx.app checks of the server before it sends the token.
        unix::check_sticky(Path::new("/tmp")).unwrap();
        let run = std::fs::symlink_metadata(at.run_dir()).unwrap();
        assert!(unix::is_private_dir(&run) && unix::is_owned(&run));
        let stream = UnixStream::connect(at.socket()).unwrap();
        assert_eq!(unix::peer_uid(stream.as_fd()).unwrap(), unix::uid());

        let long = Home::at(home.root().join("a".repeat(120)));
        let short = long.socket();
        let folder = format!("/tmp/rlxd-{}", unix::uid());
        assert_eq!(short.parent(), Some(Path::new(&folder)));
        let name = short.file_name().unwrap().to_str().unwrap();
        assert!(is_hash(name.strip_suffix(".sock").unwrap()), "{name}");
    }
    #[cfg(windows)]
    {
        use rlxd_client::windows::{Sid, pipe_server_user};

        let _ = Path::new(&pipe);
        let stream = std::fs::OpenOptions::new()
            .read(true)
            .write(true)
            .open(&pipe)
            .unwrap();
        assert!(pipe_server_user(&stream).unwrap() == Sid::current_user().unwrap());
    }
}

/// 16 hex digits, lower case.
fn is_hash(name: &str) -> bool {
    name.len() == 16
        && name
            .chars()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
}

#[test]
fn the_constants() {
    assert_eq!(PROTOCOL_VERSION, 1);
    assert_eq!(MAX_PTY_WRITE, 128 * 1024);
    assert_eq!(MAX_LINE, 16 * 1024 * 1024);
}
