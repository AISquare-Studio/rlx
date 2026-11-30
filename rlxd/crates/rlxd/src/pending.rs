//! Pending candidates (#26, the app-absent policy, hub decision B): each gated call rlxd
//! denies `app_absent` while no app gate client is connected, kept with what it would have
//! done, for the user to approve later in the app or the TUI.
//!
//! - **The seam** is [`PendingSink`]. The runner hands it each candidate under the run's
//!   lock, before the call's deny is written to the ledger, so a deny the hook gets always
//!   has its candidate kept. The ledger entry (`run.get`'s `calls[]`) holds the candidate's
//!   id; its drafted input is read back from the sink for an app-role reader alone.
//! - **[`FileSink`]** is its one implementation now:
//!   `<home>/rlxd/pending-candidates/<run_id>/<candidate_id>.json`, its folders 0700 and
//!   each file 0600, written whole ([`crate::durable::write`]). `space.erase` forgets the
//!   candidates of the runs it erases.
//! - **The 0.10.2 sync** wires the pending store (`pending.*`, task #18): `server.rs`, where
//!   the runner is given its sink, gives it a `BrainSink` instead. That sends each candidate
//!   to the brain as a source notification, `source.app_absent_denied {pending_id, run_id,
//!   job_id, call_id, attempt, tool, input, input_sha256, decided_at, space}` (a new row of
//!   docs/design/0.10.3-pending-api.md's sources: kind `gate_call`, key
//!   `absent:<run_id>:<call_id>`, answered by the app alone), and keeps this `FileSink` as
//!   its outbox until the brain has it, replayed in `source.snapshot` at each brain start.
//!
//! The drafted input is the user's own content: never in rlxd's log, an event, or
//! `run.json`. rlxd never carries a candidate out itself: approving one is the app's act.

use std::io;
use std::path::PathBuf;

use rlxd_client::Home;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::durable;

/// The candidates' folder, under `<home>/rlxd/`.
const DIR: &str = "pending-candidates";

/// A candidate id's prefix.
const PREFIX: &str = "cand_";

/// One call rlxd denied `app_absent`, with what it would have done.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Candidate {
    /// `cand_` and 26 lowercase hex digits ([`new_id`]).
    pub id: String,
    pub run_id: String,
    /// The scheduler job that fired the run.
    pub job_id: Option<String>,
    pub attempt: u64,
    /// Claude Code's `tool_use_id`.
    pub call_id: String,
    pub tool: String,
    /// The call's input as the model drafted it.
    pub input: Value,
    /// Its SHA-256 as RFC 8785 JSON.
    pub input_sha256: String,
    pub space: String,
    /// When rlxd denied it (RFC 3339, UTC).
    pub decided_at: String,
}

/// Where the runner keeps the calls it denies `app_absent` (the module's doc).
pub trait PendingSink: Send + Sync {
    /// Keeps `candidate`, durably: called before its deny is written.
    fn keep(&self, candidate: &Candidate) -> io::Result<()>;

    /// The drafted input of run `run_id`'s candidate `id`, for an app-role reader: `None`
    /// when it is not kept (or `id` is no candidate id).
    fn input_of(&self, run_id: &str, id: &str) -> Option<Value>;

    /// Forgets every candidate of run `run_id`, whose space was erased.
    fn forget_run(&self, run_id: &str);
}

/// A new candidate id: `cand_` and 26 random lowercase hex digits. `None` when the OS
/// gives no randomness.
pub fn new_id() -> Option<String> {
    let mut bytes = [0_u8; 13];
    getrandom::fill(&mut bytes).ok()?;
    let hex: String = bytes.iter().map(|b| format!("{b:02x}")).collect();
    Some(format!("{PREFIX}{hex}"))
}

/// Whether `id` is a candidate id, as [`new_id`] makes them: so it names a file of its
/// own, and nothing else.
pub fn is_id(id: &str) -> bool {
    id.strip_prefix(PREFIX).is_some_and(|hex| {
        hex.len() == 26
            && hex
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    })
}

/// The candidates as files under `<home>/rlxd/pending-candidates/` (the module's doc).
pub struct FileSink {
    dir: PathBuf,
}

impl FileSink {
    /// The candidates of `home`.
    pub fn of(home: &Home) -> Self {
        Self {
            dir: home.rlxd_dir().join(DIR),
        }
    }

    fn run_dir(&self, run_id: &str) -> Option<PathBuf> {
        // A run id is a UUID; anything else names no folder.
        rlxd_proto::RunId::new(run_id.to_owned())
            .ok()
            .map(|id| self.dir.join(id.as_str()))
    }
}

impl PendingSink for FileSink {
    fn keep(&self, candidate: &Candidate) -> io::Result<()> {
        if !is_id(&candidate.id) {
            return Err(io::Error::other("not a candidate id"));
        }
        let dir = self
            .run_dir(&candidate.run_id)
            .ok_or_else(|| io::Error::other("not a run id"))?;
        private_dir(&self.dir)?;
        private_dir(&dir)?;
        let text = serde_json::to_vec_pretty(candidate).map_err(io::Error::other)?;
        durable::write(&dir.join(format!("{}.json", candidate.id)), &text)
    }

    fn input_of(&self, run_id: &str, id: &str) -> Option<Value> {
        if !is_id(id) {
            return None;
        }
        let path = self.run_dir(run_id)?.join(format!("{id}.json"));
        let text = std::fs::read(path).ok()?;
        let candidate: Candidate = serde_json::from_slice(&text).ok()?;
        (candidate.id == id && candidate.run_id == run_id).then_some(candidate.input)
    }

    fn forget_run(&self, run_id: &str) {
        if let Some(dir) = self.run_dir(run_id) {
            let _ = std::fs::remove_dir_all(dir);
        }
    }
}

/// Makes `dir` if it is not there, and makes it its owner's alone (0700 on Unix).
fn private_dir(dir: &std::path::Path) -> io::Result<()> {
    std::fs::create_dir_all(dir)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(dir, std::fs::Permissions::from_mode(0o700))?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    /// A home of its own, removed after.
    struct Dir(PathBuf);

    impl Dir {
        fn new() -> Self {
            static NEXT: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
            let n = NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
            let dir = std::env::temp_dir().join(format!("rlxd-pend-{}-{n}", std::process::id()));
            let _ = std::fs::remove_dir_all(&dir);
            std::fs::create_dir_all(&dir).unwrap();
            Self(dir)
        }
    }

    impl Drop for Dir {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    const RUN: &str = "0f8e2d6c-3b1a-4c5d-9e7f-1a2b3c4d5e6f";

    fn candidate(id: &str) -> Candidate {
        Candidate {
            id: id.to_owned(),
            run_id: RUN.to_owned(),
            job_id: Some("brief".to_owned()),
            attempt: 1,
            call_id: "toolu_01".to_owned(),
            tool: "mcp__claude_ai_Slack__send_message".to_owned(),
            input: json!({"channel": "C01", "text": "hello"}),
            input_sha256: "h".to_owned(),
            space: "default".to_owned(),
            decided_at: "2026-11-29T09:00:00.000Z".to_owned(),
        }
    }

    #[test]
    fn ids_are_new_each_time_and_only_ours_name_a_file() {
        let (a, b) = (new_id().unwrap(), new_id().unwrap());
        assert_ne!(a, b);
        assert!(is_id(&a) && is_id(&b));
        for bad in [
            "",
            "cand_",
            "cand_../../x",
            "cand_ABCDEF0123456789abcdef0123",
            "x_0123456789abcdef0123456789",
            &format!("{a}0"),
        ] {
            assert!(!is_id(bad), "{bad:?}");
        }
    }

    #[test]
    fn a_candidate_is_kept_privately_read_back_and_forgotten_with_its_run() {
        let dir = Dir::new();
        let sink = FileSink::of(&Home::at(&dir.0));
        let id = new_id().unwrap();
        sink.keep(&candidate(&id)).unwrap();
        assert_eq!(
            sink.input_of(RUN, &id),
            Some(json!({"channel": "C01", "text": "hello"}))
        );
        // Another run's, or a path of anything else, reads nothing.
        assert_eq!(
            sink.input_of("1f8e2d6c-3b1a-4c5d-9e7f-1a2b3c4d5e6f", &id),
            None
        );
        assert_eq!(sink.input_of(RUN, "cand_../../connectors"), None);
        assert_eq!(sink.input_of("..", &id), None);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = |p: PathBuf| std::fs::metadata(p).unwrap().permissions().mode() & 0o777;
            let folder = dir.0.join("rlxd").join(DIR);
            assert_eq!(mode(folder.clone()), 0o700);
            assert_eq!(mode(folder.join(RUN)), 0o700);
            assert_eq!(mode(folder.join(RUN).join(format!("{id}.json"))), 0o600);
        }
        sink.forget_run(RUN);
        assert_eq!(sink.input_of(RUN, &id), None);
        // Not ours: refused, nothing written.
        assert!(sink.keep(&candidate("cand_nope")).is_err());
    }
}
