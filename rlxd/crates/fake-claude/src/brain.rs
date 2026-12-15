//! `fake-claude brain --stdio`: a stand-in for rlx's brain in rlxd's checks of Claude Code's
//! secrets (#52), on every OS. It speaks brain protocol 2 (rlxd-proto's `brain`): a hello,
//! then each request accepted, then answered.
//!
//! - `ping` → `{pid}`.
//! - `secret.set {name, value}`, `secret.delete {name}` and `secret.get {names}` keep their
//!   values in the JSON file `RLXD_TEST_SECRET_STORE` names: the system credential store's
//!   stand-in, which a check puts outside the home, as the real one is. Each call is logged
//!   beside it, in the same name with the extension `.calls`, by its method and names
//!   alone, never a value.
//! - A file of the same name with the extension `.locked` there: every secret call fails
//!   `secret_unavailable`, as a locked Keychain does. No store named: the same, as with no
//!   secret service.
//! - A file of the same name with the extension `.down` there: it exits at once, before
//!   its hello, as a brain that cannot start does, so rlxd has no brain.
//! - The extension `.protocol1` there: its hello says brain protocol 1, as an rlx of an
//!   older release would.
//! - Anything else: `unknown_method`.

use std::collections::BTreeMap;
use std::io::{BufRead, Write};
use std::path::PathBuf;
use std::process::ExitCode;

use serde_json::{Value, json};

/// The variable that names the store's file.
pub const STORE_ENV: &str = "RLXD_TEST_SECRET_STORE";

/// Plays the brain until rlxd closes its stdin.
pub fn play() -> ExitCode {
    if std::env::var_os(STORE_ENV)
        .map(PathBuf::from)
        .is_some_and(|store| store.with_extension("down").exists())
    {
        eprintln!("fake brain: down, as asked");
        return ExitCode::from(1);
    }
    let stdin = std::io::stdin();
    let mut lines = stdin.lock().lines();
    let mut out = std::io::stdout().lock();
    let say = |out: &mut std::io::StdoutLock<'_>, frame: Value| {
        let _ = writeln!(out, "{frame}").and_then(|()| out.flush());
    };
    if lines.next().is_none() {
        return ExitCode::SUCCESS;
    }
    let old = std::env::var_os(STORE_ENV)
        .map(PathBuf::from)
        .is_some_and(|store| store.with_extension("protocol1").exists());
    let protocol = if old { 1 } else { 2 };
    say(
        &mut out,
        json!({"type": "hello", "protocol": protocol, "pid": std::process::id(),
            "rlx_version": "0.0.0"}),
    );
    for line in lines {
        let Ok(line) = line else { break };
        let Ok(frame) = serde_json::from_str::<Value>(&line) else {
            continue;
        };
        if frame["type"] != "request" {
            continue;
        }
        let id = frame["id"].clone();
        say(&mut out, json!({"type": "accepted", "id": id}));
        let method = frame["method"].as_str().unwrap_or_default();
        let reply = match answer(method, &frame["params"]) {
            Ok(result) => json!({"type": "reply", "id": id, "ok": true, "result": result}),
            Err((code, message)) => json!({"type": "reply", "id": id, "ok": false,
                "error": {"code": code, "message": message}}),
        };
        say(&mut out, reply);
    }
    ExitCode::SUCCESS
}

fn answer(method: &str, params: &Value) -> Result<Value, (&'static str, String)> {
    match method {
        "ping" => Ok(json!({"pid": std::process::id()})),
        "secret.set" | "secret.delete" | "secret.get" => secret(method, params),
        other => Err((
            "unknown_method",
            format!("the fake brain has no method {other:?}"),
        )),
    }
}

fn secret(method: &str, params: &Value) -> Result<Value, (&'static str, String)> {
    let unavailable = |why: &str| ("secret_unavailable", why.to_owned());
    let Some(store) = std::env::var_os(STORE_ENV).map(PathBuf::from) else {
        return Err(unavailable(
            "no secret service (the fake brain was given no store)",
        ));
    };
    let mut names: Vec<String> = match method {
        "secret.get" => params["names"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|n| n.as_str().map(str::to_owned))
            .collect(),
        _ => params["name"]
            .as_str()
            .map(str::to_owned)
            .into_iter()
            .collect(),
    };
    names.sort();
    log_call(&store, method, &names);
    if store.with_extension("locked").exists() {
        return Err(unavailable("the store is locked (the fake brain's)"));
    }
    let mut items: BTreeMap<String, String> = std::fs::read(&store)
        .ok()
        .and_then(|bytes| serde_json::from_slice(&bytes).ok())
        .unwrap_or_default();
    let reply = match method {
        "secret.set" => {
            let value = params["value"].as_str().unwrap_or_default().to_owned();
            items.insert(names.first().cloned().unwrap_or_default(), value);
            json!({})
        }
        "secret.delete" => {
            for name in &names {
                items.remove(name);
            }
            json!({})
        }
        _ => {
            let values: BTreeMap<&String, &String> = names
                .iter()
                .filter_map(|name| items.get_key_value(name))
                .collect();
            return Ok(json!({ "values": values }));
        }
    };
    let text = serde_json::to_vec(&items).unwrap_or_default();
    std::fs::write(&store, text).map_err(|e| unavailable(&format!("the store: {e}")))?;
    Ok(reply)
}

/// Logs `method` and `names` beside the store, its extension `.calls`: never a value.
fn log_call(store: &std::path::Path, method: &str, names: &[String]) {
    let calls = store.with_extension("calls");
    if let Ok(mut file) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(calls)
    {
        let _ = writeln!(file, "{}", json!({"method": method, "names": names}));
    }
}
