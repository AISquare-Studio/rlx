//! Where Claude Code keeps one session's files, per version: what `space.erase` may take
//! besides a run's transcript (hub #2519, ruled in #4436; task #50, contract
//! t-rlxd-erase-evidence.md).
//!
//! **Never a guess.** A version is here only once its own published code was read and
//! says where it writes each path. A run on any other version keeps those files, and
//! `space.erase` names it in `skipped_unverified`.
//!
//! **Keyed on the session alone** (the hub's conditions of 2026-11-29). Each path is one
//! session's: its session id, which for an rlxd run is the `run_id`
//! (`--session-id <run_id>`, then `--resume <run_id>`, `argv.rs`), joined below the config
//! directory the run ran on (`CLAUDE_CONFIG_DIR`, else `~/.claude`: `RunInner::home`, as
//! the transcript is). Never a whole folder, never another session's files, and never
//! outside that run's own config directory.
//!
//! # The evidence
//!
//! Each version's `@anthropic-ai/claude-code-linux-x64` package, from npm, is a Bun
//! single-file binary: the npm package `@anthropic-ai/claude-code` itself holds only a
//! wrapper. Its JavaScript was read out of the binary, which was never run, and each
//! function was found in its Bun module (its `/$bunfs/root/chunk-*.js`, from the binary's
//! own module table). The row holds the package's SHA-256, so the read can be repeated
//! byte for byte. The names below are 2.1.332's; each version minifies them anew, while
//! the code is the same in every row (each version's chunks are in the table after).
//!
//! `C` is the config directory: `rt()`, `CLAUDE_CONFIG_DIR` else `~/.claude`. `sid` is
//! the session id: `B()`.
//!
//! | Path | Where the code writes it (2.1.332, quoted exactly) |
//! |---|---|
//! | `C/file-history/<sid>/<backup>` | `function $D(e,n){Z2n(e,n);let o=rt();return FD(o,"file-history",n\|\|B(),e)}`, chunk-bqhgd24a.js: an edited file's backup, for the session's rewind |
//! | `C/tasks/<listId>/<taskId>.json` | `function x0(e){return ce(rt(),"tasks",ej(e))}`, chunk-j4k181gr.js, the list id being `ck()`, below. The to-do list lives here; `todos/` is no longer written |
//! | `C/debug/<sid>.txt` | `` defaultLogPath(e=this.deps.sessionId()){return J(this.deps.configHomeDir(),"debug",`${e}.txt`)} ``, chunk-625sh1p3.js, unless `CLAUDE_CODE_DEBUG_LOGS_DIR` moves it |
//! | `C/session-env/<sid>/` | `async function tyo(a=B()){let e=g(rt(),"session-env",a);return await se().mkdir(e),e}`, chunk-ky56btmg.js: the session's environment scripts, which may hold environment values |
//! | `C/projects/<folder>/<sid>/subagents/agent-<id>.jsonl` | `function Q6t(){return s(zie(),B(),"subagents")}`, chunk-xmfn040z.js, `zie()` the project folder |
//! | `C/projects/<folder>/<sid>/tool-results/` | `function H0s(e,r,a){let o=r!==null&&P9t(r,Co)!==void 0?r:U6e()??lR(a());return f(o,e,dne)}` with `var dne="tool-results"`, chunk-vhw4w89d.js: `o` the project folder, `e` the session id |
//!
//! The task list's id, `ck()` (chunk-j4k181gr.js), quoted exactly:
//!
//! ```text
//! function ck(){if(s.CLAUDE_CODE_TASK_LIST_ID)return s.CLAUDE_CODE_TASK_LIST_ID;let{sessionListId:e,leaderTeamName:n}=Br().taskList,o=GB();if(o)return e??o.teamName;return Pf()||e||n||MKt(B())}
//! ```
//!
//! That is `CLAUDE_CODE_TASK_LIST_ID`, else a team's name (`Pf()`), else the session's
//! list id, else its leader team's, else `MKt(B())`: an own task list id
//! (`ure()?.ownTaskListId`), else the session id.
//!
//! Every published version from 2.1.318 to 2.1.332, the latest when this was read, was read
//! (`rlxd/tests/probes/erase_evidence.py`, which records each package's SHA-256 in [`ROWS`]),
//! and each holds every function above, in these chunks (`chunk-<name>.js`). There is no
//! 2.1.320: npm has no such version of either package (`npm view` answers 404), and none is
//! in the registry's publish times, which go from 2.1.319 (2026-11-06) to 2.1.321
//! (2026-11-09). A version that is not here, 2.1.320 included, is never guessed at.
//!
//! | Version | `file-history` | `tasks`, list id | `debug` | `session-env` | `subagents` | `tool-results` | own purge |
//! |---|---|---|---|---|---|---|---|
//! | 2.1.318 | 5xgkngpb | 3xs5443t | 6hadbefe | rmva59md | 807vb177 | 85eyj5gy | 75v47sk5 |
//! | 2.1.319 | cb08yhhh | 53bxng5p | b45tqsft | 00afx45r | 86fvbpvy | 4t7c90s9 | wdv0975w |
//! | 2.1.321 | k1v82tgn | mvhc377w | r0eqp7x1 | tmh2vbkt | fd5gtbch | 6318vpgn | a8vnsy9k |
//! | 2.1.322 | 3xz9wh62 | fe2209st | 11ym7rjw | 5qatvg8k | 8qc5wsqv | a3hv1nqm | dsvj72fy |
//! | 2.1.323 | 579w43z0 | 5brb6ves | jw9em5g5 | 89s2anhx | 2xmxx0dx | 97mcg86r | w2rspfav |
//! | 2.1.324 | n58b5ep8 | nazmmxsa | 5w0yejy0 | 7n3teyzd | rkv4rqqv | 5n56tjn7 | 0j8e6ew5 |
//! | 2.1.325 | zaxe68t4 | 97p9g3pm | ray9kegj | hvajg0pw | cp79cjnw | zqyejbr0 | 6zxpda0h |
//! | 2.1.326 | vxkwc9rn | 5tzre6qt | mtwmec91 | wfdg985h | 6w3ce9xw | 1ex05z5c | 7tfvf0ma |
//! | 2.1.327 | 92sgmkq8 | y6kwd1vc | 61d20cpb | xca0hm2z | pv6tkb2b | 8yjfygad | sckjemd3 |
//! | 2.1.328 | k90mh50x | fjcbmpe6 | efc6hq73 | 5b1nw3w4 | 1a1v9w4d | z3gqaszz | 440p919k |
//! | 2.1.329 | a7bwp4ee | ym1pk7y0 | vvp3y14f | gr667vdk | 4wmmckpr | zx8608hr | 3ddxt82g |
//! | 2.1.330 | qy3296yg | dnbfcd33 | eqxesk0h | 9frhde6a | fgz89188 | pk3v4rrm | v7qgzjt0 |
//! | 2.1.331 | hp8k9543 | 9nhys74b | fqh15qmd | 943qty53 | 0ekx3sdp | gsc76a6x | zk6ng05c |
//! | 2.1.332 | bqhgd24a | j4k181gr | 625sh1p3 | ky56btmg | xmfn040z | vhw4w89d | bwahfctp |
//!
//! Claude Code's own project purge agrees (2.1.332, chunk-bwahfctp.js): for each session
//! of a project, it removes exactly "tasks for session", "debug log for session" and
//! "file edit history for session", besides the project's transcripts. **`todos/` is not
//! written** by any of these versions: the name is only in deny-read rules
//! (`Read(~/.claude/todos/**)`) and lists of known names, and no code joins a path into
//! it. So `todos/<sid>*.json` is not erased: a version whose code writes it would add it to
//! its row.
//!
//! **What is not erased, and why.**
//! - `tasks/<listId>/` where the list id is not the session's: a team's list, or one
//!   `CLAUDE_CODE_TASK_LIST_ID` named. rlxd starts every run from a cleared environment,
//!   with no `CLAUDE_CODE_TASK_LIST_ID` (#48), and no run is in a team, so a run's list is
//!   its session's. One that is not belongs to more than that run, and stays.
//! - A debug log `CLAUDE_CODE_DEBUG_LOGS_DIR` moved: rlxd passes no such variable.
//! - **File layout only.** Each of these paths also has a twin in Claude Code's
//!   storage-v5 backend (key namespaces `fileHistory`, `task`, `log`, `userConfigDir`).
//!   When that backend is handed to a session, writes go through it, not the path. Its
//!   key-to-path mapping was not found in the bundle. Claude Code's own purge names the
//!   same paths in both modes, which suggests one layout, but that is not proof. So every
//!   row here is the file layout only, and `space.erase` says so: some data may remain in
//!   Claude Code's own storage ([`STORAGE_UNVERIFIED`]), and its reply is never a full
//!   erase while the space had a run (the hub's ruling (b), #4875; task #58 maps them).

/// The keys of Claude Code's storage-v5 backend that may hold a session's data where rlxd
/// has not verified it is on disk: `space.erase` names them in `storage_backend_unverified`
/// whenever the space had a run, and so never claims a full erase (the hub's ruling (b) on
/// #50, #4875; mapping them is task #58). Each is the twin, in the bundle, of a path above:
/// `transcript` the transcripts and subagents' (`it.transcript(…)`), `fileHistory`
/// file-history's (`it.fileHistory(…)`), `task` the task lists' (`it.task(…)`), `log` the
/// debug log's (`it.log(sid, "debug")`), `userConfigDir` session-env's
/// (`it.userConfigDir("session-env", …)`).
pub const STORAGE_UNVERIFIED: &[&str] =
    &["transcript", "fileHistory", "task", "log", "userConfigDir"];

/// One of a session's files or folders that `space.erase` may take, keyed on its session
/// id.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SessionPath {
    /// `projects/<folder>/<sid>/`: its subagent transcripts and tool results, beside its
    /// transcript.
    SessionDir,
    /// `file-history/<sid>/`: the backups of the files it edited.
    FileHistory,
    /// `tasks/<sid>/`: its task list, the to-do list's home since `todos/`.
    Tasks,
    /// `session-env/<sid>/`: its environment scripts.
    SessionEnv,
    /// `debug/<sid>.txt`: its debug log.
    Debug,
}

impl SessionPath {
    /// The paths directly below the config directory, in their own folders.
    pub const IN_CONFIG_HOME: [Self; 4] = [
        Self::FileHistory,
        Self::Tasks,
        Self::SessionEnv,
        Self::Debug,
    ];

    /// The config directory's folder it is in. `SessionDir` is in the project folder,
    /// which the transcript's erase holds.
    pub fn folder(self) -> &'static str {
        match self {
            Self::SessionDir => "projects",
            Self::FileHistory => "file-history",
            Self::Tasks => "tasks",
            Self::SessionEnv => "session-env",
            Self::Debug => "debug",
        }
    }

    /// Its name in that folder, for the session `session`: the session id itself, or for
    /// the debug log, `<sid>.txt`.
    pub fn entry(self, session: &std::ffi::OsStr) -> std::ffi::OsString {
        match self {
            Self::Debug => {
                let mut name = session.to_os_string();
                name.push(".txt");
                name
            }
            _ => session.to_os_string(),
        }
    }
}

/// Every path above: what each row below evidences.
const ALL: &[SessionPath] = &[
    SessionPath::SessionDir,
    SessionPath::FileHistory,
    SessionPath::Tasks,
    SessionPath::SessionEnv,
    SessionPath::Debug,
];

/// One Claude Code version whose code was read.
pub struct Row {
    /// Its version, exactly, as `system/init`'s `claude_code_version` names it.
    pub version: &'static str,
    /// The SHA-256 of the `@anthropic-ai/claude-code-linux-x64` package it was read from:
    /// the evidence's anchor, for people and the tests, never for the erase itself.
    #[allow(dead_code)]
    pub package_sha256: &'static str,
    /// The session paths its code writes, keyed on the session id.
    pub paths: &'static [SessionPath],
}

/// The versions read, oldest first.
pub const ROWS: &[Row] = &[
    Row {
        version: "2.1.318",
        package_sha256: "2a4d5e3bd0f5bd2959bb1955bd99ea97f57af162681991dcae00fee82f9d554f",
        paths: ALL,
    },
    Row {
        version: "2.1.319",
        package_sha256: "9b7b53954b8ffb886fafeefe9ef1e0e9e5c15e8aaf2f54d65ba64d0cca795dc7",
        paths: ALL,
    },
    Row {
        version: "2.1.321",
        package_sha256: "249f294c2f6bfc1e6503f0780b610e880f7e9d7ae15ab34dd4ebdf23adf7664a",
        paths: ALL,
    },
    Row {
        version: "2.1.322",
        package_sha256: "3cc175d82980c20ab66057d345bd2d913244f8cf1791d10722a1225214b57219",
        paths: ALL,
    },
    Row {
        version: "2.1.323",
        package_sha256: "d12423fbd90e7239c073e87179f6996aa69130359fa311022a49ae98f0ebcce2",
        paths: ALL,
    },
    Row {
        version: "2.1.324",
        package_sha256: "cd8908e39871c2278832cef9d52ceec49f16802f7c3f88c713f69411ad548eb8",
        paths: ALL,
    },
    Row {
        version: "2.1.325",
        package_sha256: "e8735d37521f49c31d65c3dcd8c0c8babe6d1f5f72c2066346b3ae88d32ac31d",
        paths: ALL,
    },
    Row {
        version: "2.1.326",
        package_sha256: "113a6b58f9ee5a94b8bb841252070f60ff5f295b3d28c7f40b480a5b54f5579b",
        paths: ALL,
    },
    Row {
        version: "2.1.327",
        package_sha256: "689e2d16ad7beaeff567cb996b0046db47d33e25e3a3806b169080e6646437bc",
        paths: ALL,
    },
    Row {
        version: "2.1.328",
        package_sha256: "07720965fa82398410797c7086410d039c03582a3bce82e2674a7fa8fb93edcb",
        paths: ALL,
    },
    Row {
        version: "2.1.329",
        package_sha256: "a74d6c8441a19b2d2f44c1f5735b37dc0a34b2d4f224f8333d08ce03cf2060bb",
        paths: ALL,
    },
    Row {
        version: "2.1.330",
        package_sha256: "40ff30c5768723958032132065e6fcdd1e2dc3a2b3ff9a0bf36c6620ef1c40ef",
        paths: ALL,
    },
    Row {
        version: "2.1.331",
        package_sha256: "29aadf516e6d2779ee18e728d88499e89863c82aa12ab0372e472a22e6da2a26",
        paths: ALL,
    },
    Row {
        version: "2.1.332",
        package_sha256: "1c89f2f1e0bee93742cff8de9181fc07c702ce0651f1492bb3b97487d3a84af1",
        paths: ALL,
    },
];

/// The session paths a run on `versions` may lose: those every one of its versions' rows
/// names. `None` when there are no versions, or one has no row: nothing beyond the
/// transcript goes then.
pub fn evidenced(versions: &[String]) -> Option<Vec<SessionPath>> {
    if versions.is_empty() {
        return None;
    }
    let rows: Vec<&Row> = versions
        .iter()
        .map(|version| ROWS.iter().find(|row| row.version == version))
        .collect::<Option<_>>()?;
    Some(
        ALL.iter()
            .copied()
            .filter(|path| rows.iter().all(|row| row.paths.contains(path)))
            .collect(),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn versions(list: &[&str]) -> Vec<String> {
        list.iter().map(|v| (*v).to_owned()).collect()
    }

    #[test]
    fn only_versions_with_a_row_lose_more_than_the_transcript() {
        assert_eq!(evidenced(&versions(&["2.1.332"])).unwrap(), ALL);
        assert_eq!(
            evidenced(&versions(&["2.1.318", "2.1.332"])).unwrap(),
            ALL,
            "every attempt's version"
        );
        assert!(evidenced(&versions(&["2.1.299"])).is_none());
        assert!(
            evidenced(&versions(&["2.1.332", "2.1.299"])).is_none(),
            "one unverified attempt keeps them all"
        );
        assert!(evidenced(&[]).is_none(), "no version known");
        assert!(evidenced(&versions(&["2.1.332 "])).is_none(), "exact only");
    }

    #[test]
    fn rows_are_exact_versions_with_their_package_hash() {
        for row in ROWS {
            assert!(
                row.version.split('.').all(|n| n.parse::<u32>().is_ok()),
                "{}",
                row.version
            );
            assert!(row.package_sha256.len() >= 16, "{}", row.version);
        }
        let mut versions: Vec<&str> = ROWS.iter().map(|r| r.version).collect();
        versions.dedup();
        assert_eq!(versions.len(), ROWS.len());
    }

    #[test]
    fn a_debug_log_is_the_session_id_dot_txt_and_folders_the_id() {
        let sid = std::ffi::OsStr::new("1b4e28ba-2fa1-11d2-883f-0016d3cca427");
        assert_eq!(
            SessionPath::Debug.entry(sid),
            "1b4e28ba-2fa1-11d2-883f-0016d3cca427.txt"
        );
        assert_eq!(SessionPath::Tasks.entry(sid), sid);
        assert_eq!(SessionPath::FileHistory.folder(), "file-history");
    }
}
