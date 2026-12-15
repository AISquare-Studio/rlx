//! What the daemon's tests share: a fresh home each, the `rlxd` binary run in it with a
//! time limit, and the checked-in schemas.
#![allow(dead_code)]

use std::ffi::{OsStr, OsString};
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{Mutex, OnceLock, PoisonError, mpsc};
use std::thread;
use std::time::{Duration, Instant};

use rlxd_client::Home;
use rlxd_proto::daemon_kinds;
use serde_json::Value;

pub mod runs;

/// How long one `rlxd` command may take before the test fails.
const COMMAND_LIMIT: Duration = Duration::from_secs(60);

/// How long a command's stdout and stderr may stay open after it exits. Only a process it
/// started and left running can hold them, and none may: one that did would keep the test
/// waiting for as long as it ran.
const OUTPUT_LIMIT: Duration = Duration::from_secs(20);

/// Held while a test starts a command. To start one, Rust makes its pipes, and on macOS
/// marks them close-on-exec only after it has made them: a command another thread starts
/// in between inherits them, and the rlxd it starts with them, holding the first
/// command's output open. Starting one command at a time, none inherits another's pipes.
/// It is held too while a test writes a program it will start ([`place`]), so that no
/// command inherits that program open for writing.
static SPAWNING: Mutex<()> = Mutex::new(());

/// Starts `command`, as no other thread of the test starts one ([`SPAWNING`]).
pub fn launch(command: &mut Command) -> std::io::Result<Child> {
    let _alone = SPAWNING.lock().unwrap_or_else(PoisonError::into_inner);
    command.spawn()
}

/// A new pipe, made as no command starts ([`SPAWNING`]), so none inherits it.
pub fn pipe() -> (std::io::PipeReader, std::io::PipeWriter) {
    let _alone = SPAWNING.lock().unwrap_or_else(PoisonError::into_inner);
    std::io::pipe().expect("a pipe")
}

/// Puts a program holding `contents` at `path`, for a command to start ([`place`]).
#[cfg(unix)]
pub fn put_executable(path: &Path, contents: &str) {
    place(path, |partial| std::fs::write(partial, contents));
}

/// Puts a copy of the program `from` at `to`, for a command to start ([`place`]).
#[cfg(unix)]
pub fn copy_executable(from: &Path, to: &Path) {
    place(to, |partial| std::fs::copy(from, partial).map(drop));
}

/// Makes a program at `path` with `make`, as no command starts ([`SPAWNING`]): under a
/// temporary name beside it, then made executable, synced, closed and renamed into place.
///
/// On Linux a program can't start while any process has it open for writing: "Text file
/// busy" (ETXTBSY), as in runs 45843894810 and 45872911004. A command another thread
/// starts while the file is open inherits that descriptor, and holds it until its own
/// program runs. Here none starts while the file is open, and [`launch`] returns only once
/// its command's program runs, which closes what it inherited. The rename means a
/// half-written program is never at `path`, and an old one there is replaced, not
/// written over.
#[cfg(unix)]
fn place(path: &Path, make: impl FnOnce(&Path) -> std::io::Result<()>) {
    use std::os::unix::fs::PermissionsExt;
    static PLACED: AtomicU32 = AtomicU32::new(0);
    let name = path.file_name().expect("a file name").to_string_lossy();
    let partial = path.with_file_name(format!(
        ".{name}.{}.{}.partial",
        std::process::id(),
        PLACED.fetch_add(1, Ordering::Relaxed)
    ));
    let _alone = SPAWNING.lock().unwrap_or_else(PoisonError::into_inner);
    let placed = make(&partial)
        .and_then(|()| std::fs::set_permissions(&partial, std::fs::Permissions::from_mode(0o755)))
        .and_then(|()| std::fs::File::open(&partial)?.sync_all())
        .and_then(|()| std::fs::rename(&partial, path));
    if let Err(e) = placed {
        let _ = std::fs::remove_file(&partial);
        panic!("cannot put the program {}: {e}", path.display());
    }
}

/// A fresh home, under the system's temporary folder with a short name so the socket's
/// path fits the OS's limit. Dropping it stops its rlxd and removes it.
pub struct TestHome {
    root: PathBuf,
    claude: Option<PathBuf>,
    rlx: Option<PathBuf>,
    envs: Vec<(String, String)>,
    binary: Option<PathBuf>,
}

/// What one `rlxd` command did.
#[derive(Debug)]
pub struct Run {
    pub status: ExitStatus,
    pub stdout: String,
    pub stderr: String,
}

impl Run {
    pub fn code(&self) -> Option<i32> {
        self.status.code()
    }

    /// stdout, one JSON document.
    pub fn json(&self) -> Value {
        serde_json::from_str(self.stdout.trim())
            .unwrap_or_else(|e| panic!("stdout is not one JSON document ({e}): {self:?}"))
    }

    /// The error code of the envelope on stdout.
    pub fn error_code(&self) -> String {
        let envelope = self.json();
        assert_eq!(envelope["ok"], false, "{self:?}");
        envelope["error"]["code"]
            .as_str()
            .unwrap_or_else(|| panic!("no error code: {self:?}"))
            .to_owned()
    }

    /// The `data` of the `ok: true` envelope on stdout.
    pub fn data(&self) -> Value {
        let envelope = self.json();
        assert_eq!(envelope["ok"], true, "{self:?}");
        envelope["data"].clone()
    }

    /// stdout, one JSON document per line: `rlxd events`' events.
    pub fn lines(&self) -> Vec<Value> {
        self.stdout
            .lines()
            .map(|line| {
                serde_json::from_str(line)
                    .unwrap_or_else(|e| panic!("a line is not JSON ({e}): {line:?} in {self:?}"))
            })
            .collect()
    }

    /// The error code of the envelope on stderr, `rlxd events`' one line of JSON.
    pub fn stderr_code(&self) -> String {
        let envelope: Value = serde_json::from_str(self.stderr.trim())
            .unwrap_or_else(|e| panic!("stderr is not one JSON document ({e}): {self:?}"));
        assert_eq!(envelope["ok"], false, "{self:?}");
        envelope["error"]["code"].as_str().unwrap().to_owned()
    }
}

static NEXT: AtomicU32 = AtomicU32::new(0);

/// rlx's config in every test home (`config.toml` in `AISQUARE_HOME`, which rlx reads
/// whoever starts it): no rlx run there sends its daily active ping, nor reaches the API
/// (#83). That ping is a detached process in a session of its own, outside anything a test
/// holds. It posts to the API and then writes `state.json` in the home, after the test has
/// removed it. The config is the switch that reaches every rlx in the home: rlxd passes no
/// `DO_NOT_TRACK` to what it starts. Its `api_url` is a closed port on this machine, so a
/// ping that started all the same would reach nothing. An rlx without the ping ignores
/// the key.
const RLX_CONFIG: &str = "# rlxd's tests (#83): no rlx in a test home sends the active ping, \
                          or reaches the API.\n\
                          api_url = \"http://127.0.0.1:9\"\n\n[sharing]\nactive_ping = false\n";

impl TestHome {
    /// A new home, holding only rlx's config ([`RLX_CONFIG`]). Its rlxd finds no Claude
    /// Code unless [`TestHome::with_claude`] names one, and no rlx to run as its brain
    /// unless [`TestHome::with_rlx`] does.
    pub fn new() -> Self {
        let n = NEXT.fetch_add(1, Ordering::Relaxed);
        let root = std::env::temp_dir().join(format!("rlxd-{}-{n}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        std::fs::write(root.join("config.toml"), RLX_CONFIG).unwrap();
        Self {
            root,
            claude: None,
            rlx: None,
            envs: Vec::new(),
            binary: None,
        }
    }

    /// This home, its rlxd running `program` as `rlx`: its brain is `program brain --stdio`.
    pub fn with_rlx(mut self, program: PathBuf) -> Self {
        self.rlx = Some(program);
        self
    }

    /// This home, every `rlxd` in it run with `name` set to `value`.
    pub fn with_env(mut self, name: &str, value: &str) -> Self {
        self.envs.push((name.to_owned(), value.to_owned()));
        self
    }

    /// Sets `name` to `value` for every `rlxd` run in this home from now on, replacing
    /// what it was: for a restart with another environment.
    pub fn set_env(&mut self, name: &str, value: &str) {
        self.envs.retain(|(each, _)| each != name);
        self.envs.push((name.to_owned(), value.to_owned()));
    }

    /// Stops setting `name` for the `rlxd`s run in this home from now on: they inherit
    /// the test's own, for a restart with another environment.
    pub fn remove_env(&mut self, name: &str) {
        self.envs.retain(|(each, _)| each != name);
    }

    /// This home, its rlxd given a `HOME` and `USERPROFILE` of its own in the home
    /// (`user-home`, whose `.claude` is the Claude Code config a child takes: rlxd passes
    /// no `CLAUDE_CONFIG_DIR` of its own, #48), so a `claude` it starts reads none of the
    /// user's: for a test whose rlxd looks for `claude` on a `PATH` (the stub).
    pub fn with_own_user(self) -> Self {
        let user = self.root.join("user-home");
        let config = self.root.join("user-home").join(".claude");
        std::fs::create_dir_all(&user).unwrap();
        std::fs::create_dir_all(&config).unwrap();
        let user = user.display().to_string();
        self.with_env("HOME", &user).with_env("USERPROFILE", &user)
    }

    /// This home, run by the rlxd at `binary` rather than this test build's.
    pub fn with_binary(mut self, binary: PathBuf) -> Self {
        self.binary = Some(binary);
        self
    }

    /// This home, its rlxd running `program` as Claude Code.
    /// The `claude` the next rlxd started runs (`RLXD_CLAUDE_BIN`).
    pub fn set_claude(&mut self, program: PathBuf) {
        self.claude = Some(program);
    }

    pub fn with_claude(mut self, program: PathBuf) -> Self {
        self.claude = Some(program);
        self
    }

    pub fn root(&self) -> &Path {
        &self.root
    }

    /// `rlxd args…` in this home.
    pub fn rlxd(&self, args: &[&str]) -> Run {
        self.rlxd_with_stdin(args, None)
    }

    /// `program args…` in this home, run to its end.
    /// `program args…` (a `call gate.pair`) in this home, as rlx's app pairs: when rlxd
    /// leaves the pairing pending (#57 part 3), the user on the host confirms it with the
    /// code the app shows (the pending line on its stderr), over the socket as `rlxd gate
    /// approve` does. Its run, once paired or refused. A pairing rlxd needs no confirm for
    /// runs as [`TestHome::run_of`] would.
    #[allow(dead_code)]
    pub fn pair_confirmed(&self, program: &Path, args: &[&str]) -> Run {
        let pairing = self.start_pairing(program, args);
        if let Some((request_id, code)) = &pairing.pending {
            let answer =
                serde_json::json!({"request_id": request_id, "approve": true, "code": code});
            let confirmed = self.rlxd(&["call", "gate.pair_answer", &answer.to_string()]);
            assert_eq!(
                confirmed.code(),
                Some(0),
                "the host's confirm: {confirmed:?}"
            );
        }
        pairing.finish()
    }

    /// `program args…` (a `call gate.pair`) started in this home: once it says its pairing
    /// is pending (#57 part 3), with that request's id and code, or once it ends.
    #[allow(dead_code)]
    pub fn start_pairing(&self, program: &Path, args: &[&str]) -> Pairing {
        let mut command = self.command_of(program, args);
        command
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        let mut child = launch(&mut command).expect("the app starts");
        let stdout = read_all(child.stdout.take().unwrap());
        let pipe = child.stderr.take().unwrap();
        let (said, lines) = mpsc::channel::<String>();
        thread::spawn(move || {
            for line in BufReader::new(pipe).lines().map_while(Result::ok) {
                if said.send(line).is_err() {
                    break;
                }
            }
        });
        let mut stderr = String::new();
        let mut pending = None;
        let deadline = Instant::now() + COMMAND_LIMIT;
        while let Ok(line) = lines.recv_timeout(deadline.saturating_duration_since(Instant::now()))
        {
            stderr.push_str(&line);
            stderr.push('\n');
            pending = pending_of(&line);
            if pending.is_some() {
                break;
            }
        }
        Pairing {
            child,
            stdout,
            lines,
            stderr,
            pending,
        }
    }

    pub fn run_of(&self, program: &Path, args: &[&str]) -> Run {
        let mut command = self.command_of(program, args);
        command.stdin(Stdio::null());
        run(command, None)
    }

    /// `rlxd args…` in this home, started and left running, with its stdout and stderr
    /// piped: [`finish`] waits for it.
    pub fn spawn(&self, args: &[&str]) -> Child {
        let mut command = self.command(args);
        command
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        launch(&mut command).expect("rlxd starts")
    }

    /// `rlxd call debug.emit {count}`, which must succeed: the seqs of the first and the
    /// last event it published.
    pub fn emit(&self, count: u64) -> (u64, u64) {
        let params = format!(r#"{{"count":{count}}}"#);
        let run = self.rlxd(&["call", "debug.emit", &params]);
        assert_eq!(run.code(), Some(0), "{run:?}");
        let data = run.data();
        (
            data["first"].as_u64().unwrap(),
            data["last"].as_u64().unwrap(),
        )
    }

    /// `program args…` in this home, from `cwd`, with `stdin` on its stdin and `envs` set:
    /// stdout as bytes, for a hook's, which must match byte for byte.
    pub fn run_bytes(
        &self,
        program: &Path,
        args: &[&str],
        cwd: &Path,
        stdin: &[u8],
        envs: &[(&str, &str)],
    ) -> (Option<i32>, Vec<u8>, String) {
        let mut command = self.command_of(program, args);
        command
            .current_dir(cwd)
            .envs(envs.iter().copied())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        let mut child = launch(&mut command).expect("the program starts");
        let mut input = child.stdin.take().unwrap();
        let bytes = stdin.to_vec();
        let writer = thread::spawn(move || {
            let _ = input.write_all(&bytes);
        });
        let output = wait_output(child);
        let _ = writer.join();
        (
            output.status.code(),
            output.stdout,
            String::from_utf8_lossy(&output.stderr).into_owned(),
        )
    }

    /// `rlxd args…` in this home, with `stdin` on its stdin.
    pub fn rlxd_with_stdin(&self, args: &[&str], stdin: Option<&str>) -> Run {
        for line in stdin.unwrap_or_default().lines() {
            if let Ok(value) = serde_json::from_str::<Value>(line) {
                self.refuse_a_real_claude_on(&value, "its stdin");
            }
        }
        let mut command = self.command(args);
        command.stdin(if stdin.is_some() {
            Stdio::piped()
        } else {
            Stdio::null()
        });
        run(command, stdin)
    }

    /// The `rlxd` command, in this home: `AISQUARE_HOME` names it and `RLX_HOME` is
    /// unset, so neither a developer's home nor CI's is touched, and no agent's variables
    /// are passed on.
    pub fn command(&self, args: &[&str]) -> Command {
        let binary = self.binary.clone().unwrap_or_else(rlxd_binary);
        self.command_of(&binary, args)
    }

    /// `program args…` in this home, as [`TestHome::command`] runs `rlxd`: for a copy of
    /// rlxd, such as a signed helper, or a wrapper that runs it.
    ///
    /// No test may ever start a real Claude Code (it would read the developer's sign-in):
    /// rlxd's own `PATH` has the stub's folder first ([`stub_claude_dir`]) and no folder
    /// that holds a real `claude`, so an rlxd started with `RLXD_CLAUDE_BIN` unset finds
    /// the stub. And the test fails here, before anything starts, when what it gives rlxd
    /// would let it start a real one ([`TestHome::refuse_a_real_claude`]).
    pub fn command_of(&self, program: &Path, args: &[&str]) -> Command {
        self.refuse_a_real_claude(args);
        let path = self
            .envs
            .iter()
            .rev()
            .find(|(name, _)| name.eq_ignore_ascii_case("PATH"))
            .map(|(_, value)| OsString::from(value))
            .or_else(|| std::env::var_os("PATH"))
            .unwrap_or_default();
        let mut command = Command::new(program);
        // Not the identity of an agent the tests run under (its role, fleet agent, config
        // dir, tmux pane): rlx's hooks would act on it.
        for (name, _) in std::env::vars_os() {
            let name = name.to_string_lossy();
            if name.starts_with("AISQUARE_")
                || name.starts_with("CLAUDE")
                || name.starts_with("CODEX_")
                || name.starts_with("TMUX")
            {
                command.env_remove(name.as_ref());
            }
        }
        command
            .args(args)
            .envs(self.envs.iter().map(|(k, v)| (k, v)))
            .env("PATH", self.rlxd_path(&path))
            .env("AISQUARE_HOME", &self.root)
            // Claude Code's managed settings, for space.erase's downloads-mirror check
            // (task #58): the test home's, never this machine's.
            .env("RLXD_TEST_MANAGED_ROOT", self.root.join("managed"))
            .env_remove("RLX_HOME")
            .env(
                "RLXD_CLAUDE_BIN",
                self.claude
                    .clone()
                    .unwrap_or_else(|| self.root.join("no-claude")),
            )
            .env(
                "RLXD_RLX_BIN",
                self.rlx.clone().unwrap_or_else(|| self.root.join("no-rlx")),
            );
        command
    }

    /// rlxd's own `PATH`, from `base`: the stub's folder first ([`stub_claude_dir`]), then
    /// `base` without the folders that hold a real `claude`.
    pub fn rlxd_path(&self, base: &OsStr) -> OsString {
        let mut dirs = vec![stub_claude_dir().to_path_buf()];
        dirs.extend(std::env::split_paths(base).filter(|dir| self.real_claude_in(dir).is_none()));
        std::env::join_paths(dirs).expect("a PATH")
    }

    /// The test's own `PATH`, without the folders that hold a real `claude`: for a test
    /// that gives the app's `PATH` more than its own folders.
    pub fn path_without_real_claude(&self) -> Vec<PathBuf> {
        std::env::split_paths(&std::env::var_os("PATH").unwrap_or_default())
            .filter(|dir| self.real_claude_in(dir).is_none())
            .collect()
    }

    /// A `claude` rlxd could find in `dir` that no test made: `dir` is absolute (rlxd skips
    /// relative entries), outside this home and the stub's folder, and holds one.
    pub fn real_claude_in(&self, dir: &Path) -> Option<PathBuf> {
        if !dir.is_absolute() || self.made_by_tests(dir) {
            return None;
        }
        claude_names()
            .iter()
            .map(|name| dir.join(name))
            .find(|program| program.is_file())
    }

    /// Whether `path` is the tests': in this home, the stub's folder, or the fixtures.
    fn made_by_tests(&self, path: &Path) -> bool {
        path.starts_with(&self.root)
            || path.starts_with(stub_claude_dir())
            || path.starts_with(workspace().join("tests").join("fixtures"))
    }

    /// Fails the test if an rlxd started with `args` in this home could start a real
    /// Claude Code: through `RLXD_CLAUDE_BIN` ([`TestHome::with_claude`]) naming a program
    /// no test made, or an app `PATH` with a folder holding a real `claude`, in `args`
    /// (`env.set`'s params, `--env`) or in the home's `rlxd/env.json`.
    pub fn refuse_a_real_claude(&self, args: &[&str]) {
        if thread::panicking() || args == ["stop"] {
            // `stop`, as a drop guard runs it, starts nothing.
            return;
        }
        if let Some(program) = &self.claude
            && program.exists()
            && !self.made_by_tests(program)
        {
            panic!(
                "this test would have rlxd start {} as Claude Code: RLXD_CLAUDE_BIN must \
                 name a stub the test made (no test may start a real claude)",
                program.display()
            );
        }
        for arg in args {
            if let Ok(value) = serde_json::from_str::<Value>(arg) {
                self.refuse_a_real_claude_on(&value, "its arguments");
            }
        }
        let stored = self.root.join("rlxd").join("env.json");
        if let Some(value) = std::fs::read_to_string(&stored)
            .ok()
            .and_then(|text| serde_json::from_str::<Value>(&text).ok())
        {
            self.refuse_a_real_claude_on(&value, "rlxd/env.json");
        }
    }

    /// Fails the test if `value` holds a `PATH` with a folder that holds a real `claude`.
    fn refuse_a_real_claude_on(&self, value: &Value, whence: &str) {
        match value {
            Value::Object(object) => {
                for (key, value) in object {
                    match value.as_str() {
                        Some(path) if key == "PATH" => {
                            for dir in std::env::split_paths(path) {
                                if let Some(real) = self.real_claude_in(&dir) {
                                    panic!(
                                        "this test would have rlxd start a real Claude Code, \
                                         {}, on the app's PATH in {whence}: give the app only \
                                         folders the test made (no test may start a real claude)",
                                        real.display()
                                    );
                                }
                            }
                        }
                        _ => self.refuse_a_real_claude_on(value, whence),
                    }
                }
            }
            Value::Array(items) => {
                for item in items {
                    self.refuse_a_real_claude_on(item, whence);
                }
            }
            _ => {}
        }
    }

    /// `rlxd serve --detach`, which must succeed.
    pub fn start(&self) -> Value {
        self.start_with(&[])
    }

    /// `rlxd serve --detach --gate-dev-mode`, which must succeed.
    pub fn start_dev(&self) -> Value {
        self.start_with(&["--gate-dev-mode"])
    }

    /// `rlxd serve --detach flags…`, which must succeed.
    pub fn start_with(&self, flags: &[&str]) -> Value {
        let mut args = vec!["serve", "--detach"];
        args.extend_from_slice(flags);
        let run = self.rlxd(&args);
        assert_eq!(run.code(), Some(0), "{run:?}");
        run.data()
    }

    /// `rlxd stop`, which must succeed.
    pub fn stop(&self) {
        let run = self.rlxd(&["stop"]);
        assert_eq!(run.code(), Some(0), "{run:?}");
    }

    /// Waits, once this home's rlxd was killed ([`kill_hard`]) or has crashed, until another
    /// can start: its socket is refused (`rlxd call status` exits 3), and the OS has let its
    /// `run/rlxd.lock` go. The socket can be refused before the lock goes, as the process
    /// ends; a start in that gap is `already_running` (#81).
    pub fn wait_until_gone(&self) {
        eventually("the killed rlxd's socket is refused", || {
            self.rlxd(&["call", "status"]).code() == Some(3)
        });
        let lock = Home::at(self.root()).lock();
        eventually("the OS let the killed rlxd's lock go", || !lock_held(&lock));
    }

    /// rlxd's log, as it is now.
    pub fn log(&self) -> String {
        std::fs::read_to_string(self.root.join("rlxd").join("logs").join("rlxd.log"))
            .unwrap_or_default()
    }

    /// The waits of `child` ("brain" or "service") before each start again, in ms and in
    /// order, as rlxd's log keeps them. `status` says only the one it is in: a slow
    /// machine that asks now and then misses a short one.
    pub fn waits(&self, child: &str) -> Vec<u64> {
        let of = format!("{child}: ");
        self.log()
            .lines()
            .filter(|line| line.contains(&of))
            .filter_map(|line| {
                line.rsplit_once("; starting it again in ")?
                    .1
                    .strip_suffix(" ms")
            })
            .filter_map(|ms| ms.parse().ok())
            .collect()
    }

    /// Writes a gate.json holding one device, "planted", of `route`, whose credential is
    /// `credential`: as any process of the user's could.
    pub fn plant(&self, route: &str, credential: &str) {
        use sha2::{Digest, Sha256};
        let sha256: String = Sha256::digest(credential.as_bytes())
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        let gate = serde_json::json!({"version": 1, "devices": [{
            "device": "planted", "route": route, "sha256": sha256,
            "created": "2026-11-26T00:00:00.000Z",
        }]});
        std::fs::create_dir_all(self.root.join("rlxd")).unwrap();
        std::fs::write(self.gate_json(), gate.to_string()).unwrap();
    }

    /// `<home>/rlxd/gate.json`.
    pub fn gate_json(&self) -> PathBuf {
        self.root.join("rlxd").join("gate.json")
    }

    /// The test client's kept credential, `<home>/test-gate-credential`.
    pub fn test_credential(&self) -> Option<String> {
        std::fs::read_to_string(self.root.join("test-gate-credential"))
            .ok()
            .map(|text| text.trim().to_owned())
    }

    /// The shared client token.
    pub fn token(&self) -> String {
        std::fs::read_to_string(self.root.join("rlxd").join("token"))
            .unwrap()
            .trim()
            .to_owned()
    }

    /// `rlxd call status`'s `clients.app`.
    pub fn app_clients(&self) -> u64 {
        self.status()["clients"]["app"].as_u64().unwrap()
    }

    /// `rlxd call status`'s data, which must be `ok`.
    pub fn status(&self) -> Value {
        let run = self.rlxd(&["call", "status"]);
        assert_eq!(run.code(), Some(0), "{run:?}");
        run.data()
    }
}

impl Drop for TestHome {
    fn drop(&mut self) {
        stop_for_good(self.command(&["stop"]), &Home::at(&self.root));
        // Nothing the test started outlives it in this home (#83), such as a detached
        // child of something it ran, which would write into the home once it was removed.
        let left = processes_in(&self.root);
        if !left.is_empty() {
            for pid in &left {
                kill(*pid);
            }
            eprintln!(
                "killed what still ran with {} as its home: {left:?}",
                self.root.display()
            );
            let deadline = Instant::now() + Duration::from_secs(5);
            while !processes_in(&self.root).is_empty() && Instant::now() < deadline {
                thread::sleep(Duration::from_millis(50));
            }
        }
        let deadline = Instant::now() + Duration::from_secs(5);
        while std::fs::remove_dir_all(&self.root).is_err() && self.root.exists() {
            if Instant::now() > deadline {
                break;
            }
            thread::sleep(Duration::from_millis(50));
        }
    }
}

/// Runs `command` to its end, failing the test if it takes longer than
/// [`COMMAND_LIMIT`], or its output stays open [`OUTPUT_LIMIT`] after it ends.
pub fn run(command: Command, stdin: Option<&str>) -> Run {
    run_or_say(command, stdin).unwrap_or_else(|failure| panic!("{failure}"))
}

/// [`run`], what goes wrong said rather than failing the test: for a drop guard, which
/// must not panic.
fn run_or_say(mut command: Command, stdin: Option<&str>) -> Result<Run, String> {
    command.stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut child = launch(&mut command).map_err(|e| format!("{command:?} did not start: {e}"))?;
    if let Some(text) = stdin {
        let mut pipe = child.stdin.take().unwrap();
        pipe.write_all(text.as_bytes())
            .map_err(|e| format!("cannot write to {command:?}'s stdin: {e}"))?;
    }
    end(child)
}

/// Appends one byte to the file at `path`: the same program to the OS that runs it, and
/// another to a hash of its file, as an unsigned_user pin is on Windows and Linux (#57
/// part 3).
#[allow(dead_code)]
pub fn append_a_byte(path: &Path) {
    let mut file = std::fs::OpenOptions::new().append(true).open(path).unwrap();
    file.write_all(b"\0").unwrap();
}

/// A `call gate.pair` started in a home ([`TestHome::start_pairing`]).
#[allow(dead_code)]
pub struct Pairing {
    child: Child,
    stdout: mpsc::Receiver<String>,
    lines: mpsc::Receiver<String>,
    stderr: String,
    /// The pending request's id and code, when it said them.
    pub pending: Option<(String, String)>,
}

#[allow(dead_code)]
impl Pairing {
    /// Its run, once it ends.
    pub fn finish(mut self) -> Run {
        let status =
            wait(&mut self.child, COMMAND_LIMIT).unwrap_or_else(|failure| panic!("{failure}"));
        while let Ok(line) = self.lines.recv_timeout(OUTPUT_LIMIT) {
            self.stderr.push_str(&line);
            self.stderr.push('\n');
        }
        let stdout = self
            .stdout
            .recv_timeout(OUTPUT_LIMIT)
            .expect("the app's stdout closes once it ends");
        Run {
            status,
            stdout,
            stderr: self.stderr,
        }
    }
}

/// A pending pairing's request id and code, from the line `rlxd call gate.pair` says them
/// in on its stderr (#57 part 3).
#[allow(dead_code)]
pub fn pending_of(line: &str) -> Option<(String, String)> {
    let rest = line.strip_prefix("gate.pair: pending request ")?;
    let (request_id, rest) = rest.split_once(", code ")?;
    let (code, _) = rest.split_once(':')?;
    Some((request_id.to_owned(), code.to_owned()))
}

/// Waits for `child`, started with its stdout and stderr piped, to end, failing the test if
/// it takes longer than [`COMMAND_LIMIT`], or its output stays open [`OUTPUT_LIMIT`]
/// after it ends.
pub fn finish(child: Child) -> Run {
    end(child).unwrap_or_else(|failure| panic!("{failure}"))
}

/// [`finish`], for a command that may run up to `limit`, such as an `rlxd events
/// --follow` with a `--timeout` past [`COMMAND_LIMIT`].
#[allow(dead_code)]
pub fn finish_within(child: Child, limit: Duration) -> Run {
    end_within(child, limit).unwrap_or_else(|failure| panic!("{failure}"))
}

fn end(child: Child) -> Result<Run, String> {
    end_within(child, COMMAND_LIMIT)
}

fn end_within(mut child: Child, limit: Duration) -> Result<Run, String> {
    let stdout = read_all(child.stdout.take().unwrap());
    let stderr = read_all(child.stderr.take().unwrap());
    let status = wait(&mut child, limit)?;
    let deadline = Instant::now() + OUTPUT_LIMIT;
    let rest = |output: mpsc::Receiver<String>, name: &str| {
        output
            .recv_timeout(deadline.saturating_duration_since(Instant::now()))
            .map_err(|_| {
                format!(
                    "the command exited ({status}), but its {name} was still open {} s \
                     later: a process it started holds it",
                    OUTPUT_LIMIT.as_secs()
                )
            })
    };
    Ok(Run {
        status,
        stdout: rest(stdout, "stdout")?,
        stderr: rest(stderr, "stderr")?,
    })
}

/// `child`'s end and all its output, failing the test past [`COMMAND_LIMIT`].
fn wait_output(child: Child) -> std::process::Output {
    let (done, output) = mpsc::channel();
    thread::spawn(move || {
        let _ = done.send(child.wait_with_output());
    });
    output
        .recv_timeout(COMMAND_LIMIT)
        .expect("the program ended in time")
        .expect("its output was read")
}

/// All of `pipe`, once every process holding it open has let it go.
fn read_all(mut pipe: impl Read + Send + 'static) -> mpsc::Receiver<String> {
    let (read, text) = mpsc::channel();
    thread::spawn(move || {
        let mut text = String::new();
        let _ = pipe.read_to_string(&mut text);
        let _ = read.send(text);
    });
    text
}

fn wait(child: &mut Child, limit: Duration) -> Result<ExitStatus, String> {
    let deadline = Instant::now() + limit;
    loop {
        match child.try_wait() {
            Ok(Some(status)) => return Ok(status),
            Ok(None) if Instant::now() <= deadline => thread::sleep(Duration::from_millis(10)),
            Ok(None) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(format!("rlxd ran longer than {} s", limit.as_secs()));
            }
            Err(e) => return Err(format!("cannot wait for rlxd: {e}")),
        }
    }
}

/// Stops the rlxd of `home` with `stop`, an `rlxd stop` in it, then kills hard any rlxd
/// still running for it: one a stop could not stop still holds its registry record's
/// lock. So a test's rlxd never outlives the test, however the test ended. For drop
/// guards: it fails no test, and prints what went wrong.
pub fn stop_for_good(stop: Command, home: &Home) {
    if let Err(failure) = run_or_say(stop, None) {
        eprintln!("rlxd stop for {}: {failure}", home.root().display());
    }
    let live = rlxd::registry::read(home)
        .map(|roll| roll.live)
        .unwrap_or_default();
    for record in live.iter().filter(|r| r.kind == daemon_kinds::RLXD) {
        let killed = kill(u64::from(record.pid));
        eprintln!(
            "rlxd {} still ran for {} after a stop: killed: {killed}",
            record.pid,
            home.root().display()
        );
    }
}

/// Waits up to 10 s for `done`.
pub fn eventually(what: &str, mut done: impl FnMut() -> bool) {
    let deadline = Instant::now() + Duration::from_secs(10);
    while !done() {
        assert!(Instant::now() < deadline, "never: {what}");
        thread::sleep(Duration::from_millis(25));
    }
}

/// [`eventually`], whose failure says `seen()` too, asked at the deadline: what the test
/// sees then, so a failure in CI says why without a rerun.
pub fn eventually_or(what: &str, mut done: impl FnMut() -> bool, seen: impl FnOnce() -> String) {
    let deadline = Instant::now() + Duration::from_secs(10);
    while !done() {
        if Instant::now() >= deadline {
            panic!("never: {what}\n{}", seen());
        }
        thread::sleep(Duration::from_millis(25));
    }
}

/// `rlxd/`, the workspace, without `..` in the path: cmd.exe runs a batch file named
/// by such a path badly.
pub fn workspace() -> PathBuf {
    let crate_dir = Path::new(env!("CARGO_MANIFEST_DIR"));
    crate_dir
        .parent()
        .and_then(Path::parent)
        .unwrap()
        .to_path_buf()
}

/// `rlxd/schemas/v1/<name>`.
pub fn schema(name: &str) -> jsonschema::Validator {
    let path = workspace().join("schemas").join("v1").join(name);
    let text = std::fs::read_to_string(&path).unwrap_or_else(|e| panic!("{}: {e}", path.display()));
    let schema: Value = serde_json::from_str(&text).unwrap();
    jsonschema::options()
        .should_validate_formats(true)
        .build(&schema)
        .unwrap()
}

/// Fails unless `instance` is valid against the schema `name`.
pub fn assert_valid(name: &str, instance: &Value) {
    let validator = schema(name);
    let errors: Vec<String> = validator
        .iter_errors(instance)
        .map(|e| e.to_string())
        .collect();
    assert!(errors.is_empty(), "{name}: {errors:?}\n{instance}");
}

/// `rlxd/tests/fixtures/fake-brain/<scenario>`, as this OS runs it: the batch file on
/// Windows.
pub fn fake_brain(scenario: &str) -> PathBuf {
    let name = if cfg!(windows) {
        format!("{scenario}.cmd")
    } else {
        scenario.to_owned()
    };
    workspace()
        .join("tests")
        .join("fixtures")
        .join("fake-brain")
        .join(name)
}

/// The checkout's own `rlx`, for a real brain: `RLXD_RLX_BIN` when the test runs with it
/// set, else the `rlx` that `uv run` finds in the repository's environment. `None`, and
/// the test skips, when neither is there and the run does not require it:
/// `RLXD_INTEROP_REQUIRED`, which rlxd.yml sets, makes a missing one fail.
pub fn real_rlx() -> Option<PathBuf> {
    if let Some(named) = std::env::var_os("RLXD_RLX_BIN").filter(|v| !v.is_empty()) {
        return Some(PathBuf::from(named));
    }
    let required = std::env::var_os("RLXD_INTEROP_REQUIRED").is_some_and(|v| !v.is_empty());
    let found = Command::new("uv")
        .args([
            "run",
            "--quiet",
            "python",
            "-c",
            "import shutil, sys; sys.stdout.write(shutil.which('rlx') or '')",
        ])
        .current_dir(workspace().parent().unwrap())
        .stdin(Stdio::null())
        .stderr(Stdio::inherit())
        .output()
        .ok()
        .filter(|output| output.status.success())
        .map(|output| String::from_utf8_lossy(&output.stdout).trim().to_owned())
        .filter(|path| !path.is_empty())
        .map(PathBuf::from);
    if found.is_none() {
        assert!(
            !required,
            "no rlx: RLXD_INTEROP_REQUIRED is set, so `uv run` must find the checkout's rlx"
        );
        eprintln!("skipped: no rlx (set RLXD_RLX_BIN, or run where `uv run` works)");
    }
    found
}

/// rlxd-hook, built from this tree: the executable cargo reports, so a test of the rlxd
/// package runs the rlxd-hook of the same sources. Set `CARGO_BUILD_JOBS` to bound it.
pub fn rlxd_hook() -> PathBuf {
    static BUILT: std::sync::OnceLock<PathBuf> = std::sync::OnceLock::new();
    BUILT
        .get_or_init(|| {
            let cargo = std::env::var_os("CARGO").unwrap_or_else(|| "cargo".into());
            let output = Command::new(cargo)
                .args([
                    "build",
                    "--locked",
                    "--package",
                    "rlxd-hook",
                    "--bin",
                    "rlxd-hook",
                    "--message-format=json-render-diagnostics",
                ])
                .current_dir(workspace())
                .stdin(Stdio::null())
                .stderr(Stdio::inherit())
                .output()
                .expect("cargo runs");
            assert!(output.status.success(), "cargo build -p rlxd-hook failed");
            String::from_utf8_lossy(&output.stdout)
                .lines()
                .filter_map(|line| serde_json::from_str::<Value>(line).ok())
                .filter(|message| message["reason"] == "compiler-artifact")
                .filter(|message| message["target"]["name"] == "rlxd-hook")
                .find_map(|message| message["executable"].as_str().map(PathBuf::from))
                .expect("cargo names the rlxd-hook executable it built")
        })
        .clone()
}

/// Whether process `pid` is running.
pub fn alive(pid: u64) -> bool {
    if cfg!(windows) {
        let output = Command::new("tasklist")
            .args(["/FI", &format!("PID eq {pid}"), "/NH", "/FO", "CSV"])
            .stdin(Stdio::null())
            .output()
            .expect("tasklist runs");
        String::from_utf8_lossy(&output.stdout).contains(&format!("\"{pid}\""))
    } else {
        Command::new("kill")
            .args(["-0", &pid.to_string()])
            .stdin(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .is_ok_and(|status| status.success())
    }
}

/// The names of a `claude` rlxd could find in a folder of a `PATH`, on this OS.
fn claude_names() -> &'static [&'static str] {
    if cfg!(windows) {
        &[
            "claude",
            "claude.exe",
            "claude.com",
            "claude.cmd",
            "claude.bat",
        ]
    } else {
        &["claude"]
    }
}

/// The folder of the stand-in `claude` first on every test rlxd's own `PATH`
/// ([`TestHome::command_of`]): fake-claude, which answers `--version` and
/// `auth status --json` as `probe@example.com`, and plays no run. One per test process, in
/// Cargo's scratch folder for tests, where it can be linked rather than copied (the
/// binary's volume); those of test processes that have ended are removed.
pub fn stub_claude_dir() -> &'static Path {
    static DIR: OnceLock<PathBuf> = OnceLock::new();
    DIR.get_or_init(|| {
        let scratch = Path::new(env!("CARGO_TARGET_TMPDIR"));
        let own = std::process::id();
        for entry in std::fs::read_dir(scratch).into_iter().flatten().flatten() {
            let ended = entry
                .file_name()
                .to_string_lossy()
                .strip_prefix("stub-claude-")
                .and_then(|pid| pid.parse::<u32>().ok())
                .is_some_and(|pid| pid != own && !alive(u64::from(pid)));
            if ended {
                let _ = std::fs::remove_dir_all(entry.path());
            }
        }
        let dir = scratch.join(format!("stub-claude-{own}"));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let stub = dir.join(if cfg!(windows) {
            "claude.exe"
        } else {
            "claude"
        });
        place_fake_claude(&stub);
        dir
    })
}

/// fake-claude copied to `path`: a file of its own, never a hard link (#69). Every hard
/// link of it is the one file the build made, so each test that links or removes one
/// changes that file (its link count and change time) while another test's fake-claude
/// may be starting from it; macOS's Gatekeeper, checking that start, may then reject it
/// and kill it with SIGKILL (syspolicyd: "Terminating process due to Gatekeeper
/// rejection"). A copy is a file no other test touches. It also keeps rlxd's binary
/// identity, which reads the change time (#58), still for the test's own file.
pub fn place_fake_claude(path: &Path) {
    std::fs::copy(fake_claude_binary(), path)
        .unwrap_or_else(|e| panic!("fake-claude copied to {}: {e}", path.display()));
}

/// The rlxd this test build runs: `CARGO_BIN_EXE_rlxd` in rlxd's own tests, else
/// [`test_binaries`]'.
pub fn rlxd_binary() -> PathBuf {
    option_env!("CARGO_BIN_EXE_rlxd").map_or_else(|| test_binaries().rlxd.clone(), PathBuf::from)
}

/// fake-claude, the stand-in for Claude Code: `CARGO_BIN_EXE_fake-claude` in rlxd's own
/// tests, else [`test_binaries`]'.
pub fn fake_claude_binary() -> PathBuf {
    option_env!("CARGO_BIN_EXE_fake-claude")
        .map_or_else(|| test_binaries().fake_claude.clone(), PathBuf::from)
}

/// The features rlxd's dev-dependency on itself turns on, so the binary its tests run has
/// them: the debug methods, gate dev mode and fake-claude.
pub const TEST_FEATURES: &str = "debug-methods,gate-dev-mode,fake-claude";

/// What `cargo build -p rlxd --bins --features` [`TEST_FEATURES`] made: [`test_binaries`].
pub struct TestBinaries {
    /// The rlxd executable cargo reports.
    pub rlxd: PathBuf,
    /// The fake-claude executable cargo reports.
    pub fake_claude: PathBuf,
}

/// rlxd's binaries as its own tests run them, for the tests of another package that share
/// this harness: rlxd-client's contract suite (handoff 0.11.0, 7.1). Cargo sets
/// `CARGO_BIN_EXE_*` only for a package's own binaries, so these are built, with
/// [`TEST_FEATURES`], in the workspace's own target folder: where `cargo test` has built
/// them already, cargo finds them fresh. Set `CARGO_BUILD_JOBS` to bound it.
///
/// Built ONCE per test process, before its first rlxd starts, the first caller building
/// while the others wait: each `cargo build` links `target/debug/rlxd` afresh, which would
/// pull it from under a running rlxd ([`release_build`]).
pub fn test_binaries() -> &'static TestBinaries {
    static BUILT: OnceLock<TestBinaries> = OnceLock::new();
    BUILT.get_or_init(|| {
        let built = cargo_build(&["--package", "rlxd", "--bins", "--features", TEST_FEATURES]);
        let named = |wanted: &str| {
            built
                .iter()
                .find_map(|(name, executable)| (name == wanted).then(|| executable.clone()))
                .unwrap_or_else(|| panic!("cargo names the {wanted} executable it built"))
        };
        TestBinaries {
            rlxd: named("rlxd"),
            fake_claude: named("fake-claude"),
        }
    })
}

/// `cargo build --locked args…` in the workspace, which must succeed: each executable it
/// made, by its target's name.
fn cargo_build(args: &[&str]) -> Vec<(String, PathBuf)> {
    cargo_build_with(args, &[])
}

/// [`cargo_build`], with `envs` set for cargo and the compiler.
fn cargo_build_with(args: &[&str], envs: &[(&str, &str)]) -> Vec<(String, PathBuf)> {
    let cargo = std::env::var_os("CARGO").unwrap_or_else(|| "cargo".into());
    let output = Command::new(cargo)
        .args(["build", "--locked"])
        .args(args)
        .envs(envs.iter().copied())
        .arg("--message-format=json-render-diagnostics")
        .current_dir(workspace())
        .stdin(Stdio::null())
        .stderr(Stdio::inherit())
        .output()
        .expect("cargo runs");
    assert!(output.status.success(), "cargo build {args:?} failed");
    String::from_utf8_lossy(&output.stdout)
        .lines()
        .filter_map(|line| serde_json::from_str::<Value>(line).ok())
        .filter(|message| message["reason"] == "compiler-artifact")
        .filter_map(|message| {
            let name = message["target"]["name"].as_str()?.to_owned();
            let executable = message["executable"].as_str()?;
            Some((name, PathBuf::from(executable)))
        })
        .collect()
}

/// `rlxd/tests/fixtures/fake-claude/<scenario>`.
pub fn fake_claude(scenario: &str) -> PathBuf {
    workspace()
        .join("tests")
        .join("fixtures")
        .join("fake-claude")
        .join(scenario)
}

/// The processes, but this one, whose environment names `home` as theirs
/// (`AISQUARE_HOME` or `RLX_HOME`): what a test left running there (#83). Linux reads
/// `/proc/<pid>/environ`, and macOS the environment `ps -E` shows, each for this user's
/// processes. macOS shows none for its own protected binaries, such as `/bin/sleep`.
#[cfg(any(target_os = "linux", target_os = "macos"))]
pub fn processes_in(home: &Path) -> Vec<u64> {
    let marks = [
        format!("AISQUARE_HOME={}", home.display()),
        format!("RLX_HOME={}", home.display()),
    ];
    let me = u64::from(std::process::id());
    let mut found = Vec::new();
    #[cfg(target_os = "linux")]
    for entry in std::fs::read_dir("/proc").into_iter().flatten().flatten() {
        let Some(pid) = entry
            .file_name()
            .to_str()
            .and_then(|n| n.parse::<u64>().ok())
        else {
            continue;
        };
        let Ok(environ) = std::fs::read(entry.path().join("environ")) else {
            continue;
        };
        if environ
            .split(|b| *b == 0)
            .any(|var| marks.iter().any(|mark| var == mark.as_bytes()))
        {
            found.push(pid);
        }
    }
    #[cfg(target_os = "macos")]
    if let Ok(output) = Command::new("ps")
        .args(["-axEww", "-o", "pid=,command="])
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
    {
        for line in String::from_utf8_lossy(&output.stdout).lines() {
            let Some((pid, rest)) = line.trim_start().split_once(' ') else {
                continue;
            };
            let named = rest
                .split(' ')
                .any(|word| marks.iter().any(|mark| word == mark));
            if let Some(pid) = pid.parse::<u64>().ok().filter(|_| named) {
                found.push(pid);
            }
        }
    }
    found.retain(|pid| *pid != me);
    found
}

/// [`processes_in`] where no cheap way reads another process's environment (Windows):
/// none is looked for.
#[cfg(not(any(target_os = "linux", target_os = "macos")))]
pub fn processes_in(_home: &Path) -> Vec<u64> {
    Vec::new()
}

/// Kills the process `pid` as `kill -9` does: no chance to clean up.
pub fn kill_hard(pid: u64) {
    assert!(kill(pid), "kill {pid}");
}

/// Whether another process holds the lock file at `path`, probed as Python's registry
/// probes it: taken without waiting, and let go at once.
pub fn lock_held(path: &Path) -> bool {
    let file = std::fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open(path)
        .unwrap_or_else(|e| panic!("{}: {e}", path.display()));
    match file.try_lock() {
        Ok(()) => {
            file.unlock().unwrap();
            false
        }
        Err(std::fs::TryLockError::WouldBlock) => true,
        Err(std::fs::TryLockError::Error(e)) => panic!("{}: {e}", path.display()),
    }
}

/// [`kill_hard`], and whether it could.
fn kill(pid: u64) -> bool {
    let mut command = if cfg!(windows) {
        let mut taskkill = Command::new("taskkill");
        taskkill
            .args(["/F", "/PID", &pid.to_string()])
            .stdout(Stdio::null());
        taskkill
    } else {
        let mut kill = Command::new("kill");
        kill.args(["-9", &pid.to_string()]);
        kill
    };
    launch(&mut command)
        .and_then(|mut child| child.wait())
        .is_ok_and(|status| status.success())
}

/// What `cargo build --release -p rlxd --bins` made: [`release_build`].
pub struct ReleaseBuild {
    /// The rlxd executable cargo reports, in the workspace's own target folder.
    pub rlxd: PathBuf,
    /// Every binary of rlxd's package the build made, by name.
    pub binaries: Vec<String>,
    /// Every executable the build made, rlxd's package's and rlxd-hook's: what a release
    /// ships.
    pub executables: Vec<PathBuf>,
}

/// rlxd's binaries and rlxd-hook's, built as a release builds them (`cargo build --release`): without the
/// features that only rlxd's dev-dependency on itself turns on for the tests,
/// `debug-methods`, `gate-dev-mode` and `fake-claude`. In the workspace's own target
/// folder, so rlxd.yml's later `cargo build --release` finds it done. Set
/// `CARGO_BUILD_JOBS` to bound it.
///
/// Built ONCE per test process, the first caller building while the others wait. Each
/// `cargo build` links `target/release/rlxd` afresh, removing it first, even when nothing
/// changed, so a build while another test runs that rlxd pulls it from under it: its
/// `serve --detach` could not start its own path again (ENOENT, #2568), and on Windows a
/// running rlxd.exe cannot be removed.
pub fn release_build() -> &'static ReleaseBuild {
    static BUILT: std::sync::OnceLock<ReleaseBuild> = std::sync::OnceLock::new();
    BUILT.get_or_init(|| {
        let built = cargo_build(&[
            "--release",
            "--package",
            "rlxd",
            "--package",
            "rlxd-hook",
            "--bins",
        ]);
        let rlxd = built
            .iter()
            .find_map(|(name, executable)| (name == "rlxd").then(|| executable.clone()))
            .expect("cargo names the rlxd executable it built");
        assert!(
            built.iter().any(|(name, _)| name == "rlxd-hook"),
            "cargo names the rlxd-hook executable it built: {built:?}"
        );
        ReleaseBuild {
            rlxd,
            binaries: built
                .iter()
                .filter(|(name, _)| name != "rlxd-hook")
                .map(|(name, _)| name.clone())
                .collect(),
            executables: built
                .into_iter()
                .map(|(_, executable)| executable)
                .collect(),
        }
    })
}

/// A release build of rlxd made with `envs`, the build-time values rlx's app's signer is
/// given in (#57: `RLXD_MACOS_TEAM_ID`, `RLXD_WINDOWS_SIGNER_SUBJECT` and `_ISSUER`), in
/// a target folder of its own (`<target>/signer-set`), so the shared one's release build
/// isn't rebuilt each time the values change.
pub fn signer_set_rlxd(envs: &[(&str, &str)]) -> PathBuf {
    let target = std::env::var_os("CARGO_TARGET_DIR")
        .map_or_else(|| workspace().join("target"), PathBuf::from)
        .join("signer-set");
    let target = target.display().to_string();
    let built = cargo_build_with(
        &[
            "--release",
            "--package",
            "rlxd",
            "--bins",
            "--target-dir",
            &target,
        ],
        envs,
    );
    built
        .into_iter()
        .find_map(|(name, executable)| (name == "rlxd").then_some(executable))
        .expect("cargo names the rlxd executable it built")
}

/// The rlxd of [`release_build`].
///
/// Under `cargo test --release` that is the path of this test build's rlxd too, which it
/// then replaces: a test calls this before it runs or copies `CARGO_BIN_EXE_rlxd`.
pub fn release_rlxd() -> PathBuf {
    release_build().rlxd.clone()
}
