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
//! - **Claude Code's storage-v5 backend**, below. Each of these paths has a twin in it
//!   (key namespaces `transcript`, `fileHistory`, `task`, `log`, `userConfigDir`): when a
//!   backend is handed to a session, writes go through it, not the path.
//!
//! # The storage-v5 backend (task #58; the hub's four conditions of 2026-11-30)
//!
//! Where a build was read and **builds no backend, whatever its runtime config**, every
//! namespace's data goes through the direct file access above, which the rows erase. That
//! is proven per (version, platform) in [`NO_BACKEND`], for every build of the pair Claude
//! Code publishes: the npm platform package's binary; the native installer's binary
//! (`downloads.claude.ai/claude-code-releases/<version>/<platform>/claude`), which is the
//! npm one byte for byte when its manifest's SHA-256 is the npm binary's, since the
//! installer and the updater install nothing else; and, on macOS, the `claude.app` bundle
//! the updater may install instead (behind `CLAUDE_CODE_NATIVE_APP_BUNDLE` or the remote
//! flag `tengu_purring_aurora`), whose binary is read itself. The npm wrapper,
//! `@anthropic-ai/claude-code`, downloads nothing: its `install.cjs` links or copies the
//! platform package's binary, and its `cli-wrapper.cjs` runs it. All read as bytes by
//! `rlxd/tests/probes/erase_evidence.py`, never run; its `storage_v5_evidence.json` holds
//! each build's SHA-256, its embedded module graph's, and the chunks below. 2.1.332's
//! darwin-arm64 build, quoted exactly (each version minifies the names anew):
//!
//! - **V1, the only factory is a stub.** `tryCreateV5Backend` is `function nFs(){if(!ne())
//!   return;return}` (chunk-31e0rwxb.js, exported by chunk-cpz1zvhg.js): nothing, on
//!   every path.
//! - **V2, the env pin builds with it alone.** `pinStorageV5FromEnv` is `function
//!   dea(e=nFs){let o=s.CLAUDE_CODE_HOVER_REST;if(o===void 0)return;if(tFs(o)!=="pinned")
//!   return;return{backend:ne()?e():void 0,configHome:Ua()}}`, and every call passes no
//!   factory (the CLI's `pinStorageV5FromEnv()`, init's `dea()`). `adoptStorageV5EnvPin`
//!   hands on only the pin's own backend (`function cea(e){let o=ne()?e.backend:void 0;
//!   …return o}`).
//! - **V3, the remote flag only chooses among stubs.** The start-up chooser, `function
//!   qX(e){if(tFs(s.CLAUDE_CODE_HOVER_REST??w("tengu_hover_rest",!1)),e===void 0)return
//!   ne()?nFs():void 0;return cea(e)}` (chunk-4sqhnxqj.js), reads the flag and the env var
//!   only to record a decision; it returns the stub's result or a pin's backend. Their
//!   only other reads: a child Claude Code starts with `CLAUDE_CODE_HOVER_REST=1` while the
//!   flag is on (so pins the same stub), env-name lists, and messages.
//! - **V4, no backend exists to be handed in.** `statMeta`, which every user of a backend
//!   calls (43 calls), is defined nowhere. `listEntries` is defined only by the node-fs
//!   wrapper over paths and the skills and plugins sync manifest, and named by a cache
//!   that wraps a backend already made. No other module (scripts, preludes, compressed
//!   libraries, text, native addons) names any of them, nor does Bun's runtime outside the
//!   module graph.
//! - **V5 (supporting).** Its own words: "not handing it on, so this process keeps today's
//!   direct file access".
//! - **V6, the native updater installs only what the manifests name.** It downloads from
//!   `https://downloads.claude.ai/claude-code-releases` and refuses a binary whose SHA-256
//!   isn't the manifest's (`Checksum mismatch: expected …`); from 2.1.319, when it installs
//!   the app bundle, an archive whose SHA-256 isn't (`archive_checksum`). The one other
//!   base any of them takes is an organization's `downloadsMirrorUrl`, from 2.1.331, which
//!   must be FedStart's (chunk-z969em9y.js, chunk-t6vcmx11.js); before, the base is a
//!   constant.
//!
//! A check that can't be located, a hash that doesn't match, or a build not read leaves the
//! pair out of [`NO_BACKEND`]: never absent by default. The public changelog
//! (github.com/anthropics/claude-code, `CHANGELOG.md`, read 2026-11-30) says nothing of a
//! storage backend, "v5" or hover rest in any section from 2.1.318 to 2.1.332.
//!
//! **At erase time** ([`backend_absent`]): the versions are the run's own, from each
//! process's `system/init`, a missed try's too (never the installed one, never `PATH`), and
//! the platforms are this rlxd's [`family`]: every platform a Claude Code on this machine
//! may be (Rosetta, musl, x64 on Windows on Arm). Every (version, platform) of it must be
//! in [`NO_BACKEND`]. Otherwise `space.erase` names [`STORAGE_UNVERIFIED`] and is not
//! complete; and so it does when any of these holds (the manager's rulings on #5816):
//!
//! - a start ran a binary the evidence did not read for the version its init named
//!   ([`binaries_proven`], the manager's ruling on #5848; the hub's condition (2), "cover
//!   the build that actually ran"). rlxd records the SHA-256 of the file each start
//!   executed (`run.json`'s `claude_binaries`, [`super::binary`]), and only a hash that is
//!   a row's npm binary (the native installer's too) or app-bundle binary proves it,
//!   whatever installed it: a mirror, an updater under another config directory. A start
//!   with no hash (it could not be read, or changed meanwhile) or a record from before
//!   proves nothing;
//! - a run started a Claude Code whose init never named a version (its record's
//!   `unversioned_starts`, counted durably once the process is spawned; a record from
//!   before can't tell, and counts as such). That run's files beyond its transcript stay
//!   too, and it is named in `skipped_unverified`;
//! - a run record rlxd could not read is in the home: its space can't be told;
//! - a downloads mirror may have served Claude Code ([`super::mirror`]): the run's
//!   server-managed settings or this machine's managed settings name `downloadsMirrorUrl`
//!   or a policy helper, or can't be read.
//!
//! [`MEMORY`] is named unless the space's memory is vouched for (#68, the hub's ruling of
//! 2026-11-30): every start of every run had Claude Code's auto-memory off by
//! [`MEMORY_SWITCH`], set in its environment and its `--settings` env, in a build whose row
//! proves the switch ([`NoBackend::memory_switch`]); rlxd read the space's memory the same
//! before and after each start, with no other Claude Code writing in its project folder
//! meanwhile ([`super::observe`]); and at erase time no memory folder is there, the space
//! is in no git work tree, and no settings source names memory
//! ([`super::mirror::memory_why`]). A `connectors.call` start, whose version and memory
//! rlxd never reads, proves nothing.
//!
//! **The switch, per build** (the hub's static standard: the evidence file's `memory`, with
//! its chunks per pair; here 2.1.332 darwin-arm64's), each read on the pair's npm binary,
//! the native and bundle builds counting by their equal module graphs:
//! - M1, the gate: `$g()` (chunk-0sar3p2s.js) reads `process.env.CLAUDE_CODE_DISABLE_AUTO_MEMORY`
//!   before any setting the gate itself reads, truthy is `"off"`, and nothing else in the
//!   build says `"forced_on"`; `GCe()` is false on `"off"`, and the memory gate `iS()` is
//!   `GCe()` behind one more check that can only turn it off. `process.env` is not rlxd's
//!   alone: a settings `env` block writes it (E1-E3).
//! - M3, the hosted path: `nYt()` is null unless `CLAUDE_CODE_POST_TURN_MEMORY`, which
//!   rlxd's env allowlist never passes and 2.1.332 drops from every settings `env`; and
//!   extractMemories (chunk-770p4m4d.js) skips unless that path is on or `iS()` is. Other
//!   memory variables, `CLAUDE_MEMORY_STORES` among them, can still come in through a
//!   settings `env`: rlxd vouches for nothing when a source names one (below).
//! - E1-E3, the settings `env` (the tester's B1 on #718): `applyConfigEnvironmentVariables`
//!   (chunk-scg7n2rz.js) assigns the legacy global config's env first (`.config.json`
//!   when it is not empty, else `.claude.json`), then each enabled
//!   source's env in turn onto `process.env`; the sources (`Jr()`, chunk-0m2ek6rp.js) keep
//!   the fixed order user, project, local, flagSettings (rlxd's `--settings`), policy;
//!   and the switch's name is in no drop set (its every occurrence is the gate's, the
//!   telemetry's or the env schema's). So rlxd's `--settings` env wins over the space's
//!   project settings and the legacy env, and only a policy source comes after it. That
//!   its value survives each filter of that layer is not pinned; it need not be, since
//!   rlxd vouches for nothing when the legacy env, the space's settings or a policy source
//!   names a memory variable, and then only rlxd's environment and its `--settings` set the
//!   switch, both to `1`.
//! - S1-S8, each gated subsystem's check, located by a string of its own: the memory prompt
//!   (`memory_load_prompt`, chunk-9aesj5mt.js), extractMemories' local path, the recall
//!   selector (`memory_recall_select`), the memory files loaded at start
//!   (`memory_files_started`), the unsaved memory sync (`sync_unsaved`), agent memory (all
//!   chunk-yc52gktf.js), the team memory store (`hasTeamStore`, chunk-9aesj5mt.js) and
//!   auto-dream (chunk-vc4hmg5m.js).
//! - M4 (supporting): the `tengu_memdir_disabled` telemetry names `disabled_by_env_var`.
//!
//! Not proven statically: that no other code writes the memory folder (M2; 40 of the
//! memory path's 50 callers are not gated directly). Each run's observation stands for it.
//!
//! **What this does not cover.** A version or platform not read (before 2.1.318, after the
//! latest read, and outside the darwin family before 2.1.332) is left to the flag. Not
//! covered, and not detected: a mirror setting removed after an install from it, and a
//! backend built generically (a `Proxy` answering any method), which V1-V3 show no source
//! of in the read builds. Each
//! module's Bun bytecode is compiled from the source read here, and every name above in
//! the graph outside a module's source (the bytecode) is counted with it.

/// The keys of Claude Code's storage-v5 backend that may hold a session's data where rlxd
/// has not verified it is on disk: `space.erase` names them in `storage_backend_unverified`
/// whenever a run of the space is not [`backend_absent`], and so never claims a full erase
/// then (the hub's ruling (b) on #50, #4875; task #58). Each is the twin, in the bundle, of
/// a path above: `transcript` the transcripts and subagents' (`it.transcript(…)`),
/// `fileHistory` file-history's (`it.fileHistory(…)`), `task` the task lists'
/// (`it.task(…)`), `log` the debug log's (`it.log(sid, "debug")`), `userConfigDir`
/// session-env's (`it.userConfigDir("session-env", …)`).
pub const STORAGE_UNVERIFIED: &[&str] =
    &["transcript", "fileHistory", "task", "log", "userConfigDir"];

/// Claude Code's memory, which `space.erase` names in `storage_backend_unverified` whenever
/// the space had a run, so never claims a full erase then (the manager's ruling on #5816).
/// Its auto-memory is `projects/<folder>/memory/` beside the space's transcripts unless
/// `autoMemoryDirectory` moves it ("When unset, defaults to
/// ~/.claude/projects/<sanitized-cwd>/memory/", 2.1.332's settings schema); rlxd leaves it,
/// since a user's own project memory may share that folder. 2.1.332 also ships a memory
/// store with a team and a user memory sync that pulls from and pushes to a server
/// (darwin-arm64's chunk-a43z2hyg.js: `v5MemoryBase`, "multi-store-sync"). Auto-memory is on
/// unless turned off. rlxd turns it off for its runs ([`MEMORY_SWITCH`], #68) unless the
/// space keeps it, and leaves `memory` out only when every start of every run had it off
/// on a build whose row proves the switch, rlxd saw it leave the space's memory as it was
/// with no other Claude Code writing beside it ([`memory_off_proven`]), and no memory of
/// the space is there; otherwise no run's memory can be ruled out.
pub const MEMORY: &str = "memory";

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

/// How rlxd turns Claude Code's auto-memory off for a run (#68): this variable in its
/// environment, set last. The evidence proves, per build, that it turns the gate and each
/// gated subsystem off ([`NoBackend::memory_switch`]).
pub const MEMORY_SWITCH: (&str, &str) = ("CLAUDE_CODE_DISABLE_AUTO_MEMORY", "1");

/// What a start records when rlxd turned its memory off ([`MEMORY_SWITCH`]).
pub const MEMORY_OFF: &str = "off: CLAUDE_CODE_DISABLE_AUTO_MEMORY=1";

/// What a start records when its space keeps Claude Code's memory (`policy.claude_memory`).
pub const MEMORY_ON: &str = "on";

/// Every platform Claude Code publishes a build for, as its npm packages and the native
/// installer name it: what [`family`] and [`NO_BACKEND`] name, which the tests pin.
#[allow(dead_code)]
pub const PLATFORMS: [&str; 8] = [
    "darwin-arm64",
    "darwin-x64",
    "linux-x64",
    "linux-arm64",
    "linux-x64-musl",
    "linux-arm64-musl",
    "win32-x64",
    "win32-arm64",
];

/// One (version, platform) every published build of which was read and builds no
/// storage-v5 backend, whatever its runtime config (task #58). The hashes are the
/// evidence's anchor, for people and the tests, never for the erase itself.
#[allow(dead_code)]
pub struct NoBackend {
    /// The version, exactly, as `system/init`'s `claude_code_version` names it.
    pub version: &'static str,
    /// One of [`PLATFORMS`].
    pub platform: &'static str,
    /// The SHA-256 of the npm platform package, `@anthropic-ai/claude-code-<platform>`.
    pub package_sha256: &'static str,
    /// The SHA-256 of the binary in it, which the native installer's manifest names too:
    /// the native build is this same file.
    pub binary_sha256: &'static str,
    /// The switch the evidence proved turns Claude Code's auto-memory off in this build
    /// (#68, the hub's static standard: M1, M3, each gated subsystem's check located, and
    /// E1-E3, how a settings env reaches the gate; the evidence file's `memory`):
    /// [`MEMORY_SWITCH`]'s name, or `None` where it is not
    /// proven. A run's own observation of the memory folder is the other half
    /// ([`super::observe`]).
    pub memory_switch: Option<&'static str>,
    /// The macOS app bundle's archive and the binary in it, each read: `None` where no
    /// bundle is published.
    pub app_bundle: Option<(&'static str, &'static str)>,
}

/// The (version, platform) pairs read, by version then platform: for task #58, every
/// platform of 2.1.332 and the darwin family of every version from 2.1.318.
pub const NO_BACKEND: &[NoBackend] = &[
    NoBackend {
        version: "2.1.318",
        platform: "darwin-arm64",
        package_sha256: "02a686b84bbd96a6fd33263770e784aa5a959c6287e669e298667f23e75a96ba",
        binary_sha256: "677a2ea7bf576cedd20e191d973914ed8a41796f53a63b1923381ddc4d5b5e7d",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "2d8d81d68faeee59165d30c2e266885f6a05ed17d9314e2ede6901d46fab64da",
            "3d9385bf4a937910236a38682bc37681d7ec0ce7c0b7a32e6db6164a8b268d9c",
        )),
    },
    NoBackend {
        version: "2.1.318",
        platform: "darwin-x64",
        package_sha256: "073a6d16915bd46cfb88c9f6f3a2b9fd55b7a791a0f087cfa8fd4f730cbf7782",
        binary_sha256: "ee9c8577a528aa8efa478bf552b17efa40bb58aa4981d2913c13d383a4d409a4",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "37553552f8e1495a18faec8e4b2984ea1111aec0519462ab3f8a29605c3b7963",
            "837ea516f0cac2991dd1167ca44fb5732063536b60a45368c029bb9670dab6b7",
        )),
    },
    NoBackend {
        version: "2.1.319",
        platform: "darwin-arm64",
        package_sha256: "15d4176d3186db97836842e2c903c4a8d614246d8cb19b7bef2e5a2a4ed86e16",
        binary_sha256: "1f53587e92dee8e089fa349188a4cda64fa34ace6e7b0ca2ee278ddaa3cc2ebd",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "604ca06d6a5bb0b844644ec45230cb0f111e0add43070cb3b960254524b9c31a",
            "26e356c64d52581ffbabee34f9df8ef2d62afd9dfb1ac53f45758e87ec9937a0",
        )),
    },
    NoBackend {
        version: "2.1.319",
        platform: "darwin-x64",
        package_sha256: "2fc9458395d7136871e81274d668b543c188b911bcaa05002c6915a378676f0c",
        binary_sha256: "af6f1f5510ae98d56a155bf8f007aa9d5b44efccc9c10c8e10ef35039e95a940",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "ef9da45c0f87263ebac1313e017afc02e6278167ca2d09fcea63884b733d9cde",
            "5a719fcbb984eb3cc636a8d522b91dddc1b285deae2adc12eca9916457bf1460",
        )),
    },
    NoBackend {
        version: "2.1.321",
        platform: "darwin-arm64",
        package_sha256: "c2a561c2f090d2875d5b7bfac7c65c9050db3416559e7f8b40979b3ca615d5a3",
        binary_sha256: "abc9feeeca8091d51b623291e044cf0528c2f6b74e0c1d6ef671d52c73f7cd3c",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "ddbdf2b334e13d8bcd8f7957cbeaa6ebaa5be64e4859e63f9e362bbfee23d4e8",
            "f309b01144b4a1c59b3deee5c033809725c3007686dd4ae254b64a49aa5a5f10",
        )),
    },
    NoBackend {
        version: "2.1.321",
        platform: "darwin-x64",
        package_sha256: "222a0feda4dde2ee3079c4d9b6f432872f385c11deb4e1f387c2e4ed5cd72a4a",
        binary_sha256: "f4e04d8726ee1343999679ad745eca2f6d263c2941f132b1fdca4283ee6d5f02",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "f6694539ba77354bb19bc9bf26dbebbb50ae1388dfc27b90e6ec795cad1b76cc",
            "b1c791c4c8c848a47213163f32c761207e04c80b6c730a549c8aa5f4c3f386c6",
        )),
    },
    NoBackend {
        version: "2.1.322",
        platform: "darwin-arm64",
        package_sha256: "906bde9402dfe0d2a38e931f582b7c831addef31b02b4dfa5bf05047075f4768",
        binary_sha256: "a9d237949db816a0b7afd88a9a8e1df36b3a597a30f5a41d1c0539eb180a3450",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "605c046b1336f2f2735b1a586dc0ec0bb5723aa1b8dca8bb1ac3801a2fe1f3f8",
            "b6edc138b007f72f9265a67d45ba229c77d0efa17e3c3ead7af23a843936091a",
        )),
    },
    NoBackend {
        version: "2.1.322",
        platform: "darwin-x64",
        package_sha256: "ac5c3908e0b91048911310fe82d4113789b44919decbd84847fd730fc4266b7a",
        binary_sha256: "b513d15117cbf1bb05095dab41963fd394ff40de1fa99dcc6d7d1033bf292e9b",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "3bcc655bd03ba12a4426f0565162d5912b2a814700a04aed7456d12500d3d705",
            "97aabc3b5e9965e0d77daa1956712100d14d160776f7d2047243f9a6ea5ec0b8",
        )),
    },
    NoBackend {
        version: "2.1.323",
        platform: "darwin-arm64",
        package_sha256: "e4913b878ee31ae62891bd3a8fc6631fef8919681ede0fcedef4e0153b0b6ddc",
        binary_sha256: "5432918d904a9b6afef7bb79d20df24d76052eabc1f41bceb84091d21f8889a7",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "a5f13aba4b80632e135ba16cdc4447e09e6bda8b50ef161e56425e1814ddcd6a",
            "80460a3a79d255a11591b03caa57ba1566ff4d4ad796b8dafd1702f230dca205",
        )),
    },
    NoBackend {
        version: "2.1.323",
        platform: "darwin-x64",
        package_sha256: "364586b74fe0107fcb06167ea2773a5073789fd75f22bfd3df775114528f109f",
        binary_sha256: "d68f8e14d65a1784391775cc1aadaf0f217ae5155813a9f91526e846018a25c4",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "67b9e2580ee4409ed0cd96a0abc025ad780957dde929673d77d8df14bc13cc46",
            "3820e9d4d0cb16d2ff6f0710f644317fc1d7dee5bf5bee31e9b62d6e07f04d4a",
        )),
    },
    NoBackend {
        version: "2.1.324",
        platform: "darwin-arm64",
        package_sha256: "d3b37ca7dba8d01ba3ca8603a9bacd2e875fc61e548dd5faab05d7be102b6fbe",
        binary_sha256: "4f91ea2cc07280b01768fc581fdb9209420e040aed1765120ff8a01daa7c0a74",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "6c80e65135b6ebab602ce18be3f2a2c28902bbb02bb6e1222c539800727c6675",
            "75d10815ccd780327a9e42e804eda7bf591696e762a184ce2a42192566866da5",
        )),
    },
    NoBackend {
        version: "2.1.324",
        platform: "darwin-x64",
        package_sha256: "f78d277c43b474777afa25b9ec193f56526d873a3d34804d471dc4ef3bf3dee2",
        binary_sha256: "b02d5345916f2c8ec78ef05084c8904c40445d8c46ab1a9518b6c29f92e1b54c",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "01a935c91f393edf73f6e279cfae9af368d2ad12c2e04b073f1fde4dd11d42a3",
            "c56e8e21ac44099d8ba41cb70530d115cf4f00cdf5dc2c5bddb34e3ddadb6457",
        )),
    },
    NoBackend {
        version: "2.1.325",
        platform: "darwin-arm64",
        package_sha256: "7f498c560491eb4a4f7b60b44e7598ad0226761bf163c3d7b113e59d064668ac",
        binary_sha256: "84590fefe6338be9087f5814b61f9a54c5f21524163a4c127cb5a808e31009f2",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "485fdac4332e02d74388bf7824d4bcc82207e7ded75c151869324ab0ab5d8ba8",
            "25fc2449e6a110a26e4bfa43a056ff5e7d4847d5cb6500a8c7b11bf93a130234",
        )),
    },
    NoBackend {
        version: "2.1.325",
        platform: "darwin-x64",
        package_sha256: "1616dfc240c2445f568cabb875a80e49e967f6feb303a41de022129434d96f30",
        binary_sha256: "af9760c59f947044e2a0d5072343de563f31efb68bd18ccee4f43c5240570de7",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "75357a81506001c34829251a40912ed73c33b8bb05e6822c6cd217c436c0257e",
            "7f69f2b88b060cf0baa406f9f353b6bb033ed1ea8fe3c73aa287470ff998d13d",
        )),
    },
    NoBackend {
        version: "2.1.326",
        platform: "darwin-arm64",
        package_sha256: "bda994b80919b5df9588b81c98b8f8a08aa4ca6ba605efda74679ed8571e8136",
        binary_sha256: "e214ad76dcc0e846b03be28ed1c2734aacd4e27acb527cb7f8a9e2bed644e837",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "c4434d650cb33999939847a668017baf105911f3345d7e63df3dbd22de596ca2",
            "3b18c0188336273cde9733380a3ef36b7d64456f7f94d9f136a16769625c5565",
        )),
    },
    NoBackend {
        version: "2.1.326",
        platform: "darwin-x64",
        package_sha256: "acf630622c93c5c2fffba532d540fa88f8f8ec04dbb0e60fc8639f28aa6ab1d3",
        binary_sha256: "bd8e26290f93353590b831600a7ced02d625018fbaa2a82d8817368d3e2d2f82",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "657e649501ff044ed1e8d9f4f321dd1c20e3be6949d8472eba3db29cdf5b9a8d",
            "4cfa3197f48aa8b1e4d1eea65e4fa947c98d6062543b09879017f682b873518b",
        )),
    },
    NoBackend {
        version: "2.1.327",
        platform: "darwin-arm64",
        package_sha256: "c32373eba8c96c7671f0595eee9503a77fdabd4136aa87d9c389da86214e66ef",
        binary_sha256: "76d48205c926c8a6978cfc2171b631bcd01e20bbadd085638bb2ec57bea91c5b",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "12b8ad19c8e569093a03dc4ff3de9d93efee384810c05f7e79f2b3b6b2c56aba",
            "0b73478d897d2a204e69275d9ec8eb8d6f36da346f98d0efc3991747563c0915",
        )),
    },
    NoBackend {
        version: "2.1.327",
        platform: "darwin-x64",
        package_sha256: "abb83465cbcdd42fc3c84ff12bf775adab08c3f1fe0fa692c096e3297d360b93",
        binary_sha256: "1fe75c05df7be824af1ed80ff9ccdf2be991f3a2212b97e05fc9a3bff2f39ef9",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "d69384a537eef9bc463326f6a2cab8d6d82debbe9f2b3f8e8ffdb11e670334c1",
            "ddaba06ce752a630ab8a305a81ff078b3788be0abae8f8e31347c0689eed8a0a",
        )),
    },
    NoBackend {
        version: "2.1.328",
        platform: "darwin-arm64",
        package_sha256: "df0047f7602ca25c4ad59e9ad885e818e39fa691daa8852229f8f79a7cc3afcf",
        binary_sha256: "e85547190ef8cd983033ba61b17194045a6fea00035da349efeabed86badacc9",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "c141a31688d6f65741f837ff72ee5e50e55d414b3a2953802b1b1929d8684a07",
            "0310b0d1cb5d05de2af609ff033518000be6b0f01ffdf40103f2664a1f2ce566",
        )),
    },
    NoBackend {
        version: "2.1.328",
        platform: "darwin-x64",
        package_sha256: "967284caafb22908320f1e1e95de76699f20846af3359df3d215d5bb7d0adaa3",
        binary_sha256: "bf40a5555c01e6afe6c028fbe0782f93580f4f0835fd5d13022e039ec76507e1",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "5cca01867d63d5ddd68c1d5e3c24e26b936fa523801e4ebf48de19ae0c6e013e",
            "88443fc3d6f333bb325c6041234660596db3bb233cd701d805420d65de363a9c",
        )),
    },
    NoBackend {
        version: "2.1.329",
        platform: "darwin-arm64",
        package_sha256: "705b53d7138e476686708921e321b4603a7973823362bd079b0400e54756df39",
        binary_sha256: "8c1729568b19cdadedd0a978bf692f9f279ef554c8a333c4e132b94fd8725550",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "b02863af557379fdc924d8daf2e740f5892316620015563c07545a459b5316a3",
            "5667c6ac24ca879f114f3fa6a5be25764b6721017d7e12b797df3f0ad534388d",
        )),
    },
    NoBackend {
        version: "2.1.329",
        platform: "darwin-x64",
        package_sha256: "ea36a30eefe805fa05fcb6b8d84865ce6fd1d47b6aa8d9d019cd5ba829c28b33",
        binary_sha256: "681ae87ba919ea16761d522ca25afa4639914bda6d5cf89a6ac4898406856db1",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "ec1b97edc24ed9bbd8de4103800f4fdd537ca875baf9edadb40f54f0b30067c3",
            "011cb1a919a150b1b4d339ac4d5e77e1d32222c53a28e041d6c884da59a61fde",
        )),
    },
    NoBackend {
        version: "2.1.330",
        platform: "darwin-arm64",
        package_sha256: "b8c91d706567b670e4f2b6112199c5db3125ca237ac214e6143e7094bd0cb33b",
        binary_sha256: "f7c5093b9dd6560d08af28bc27b123fb55091deae3180ac39df199522da86815",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "4262a1273231dc7d7ada7914750fa9b5c724548cff6b2ae4a8d49ce55ac2456f",
            "85f06ea3639ee5eaa55e766712c235f11c58e1e02e2a74cd08db8ab2c8efe943",
        )),
    },
    NoBackend {
        version: "2.1.330",
        platform: "darwin-x64",
        package_sha256: "f874e5f5ca6189b2a611ab25ecb9b15d7e527f1dc006787f81b71c699d0c83a8",
        binary_sha256: "bbed99bb8a39bb3f94389c5c99d3d02cb75f3f983b5d1bc40b1b0d1efca84713",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "e206fbf8b125309a3b93d67ca06752dbd895c10114c37cedffb24ac7f1401161",
            "a6bef8a2f560a641321532fdbcb1097c57c5b274e874ccaef07c471f3a7fa905",
        )),
    },
    NoBackend {
        version: "2.1.331",
        platform: "darwin-arm64",
        package_sha256: "17154cb399700e76b7bbc74af4948b75a7c716843773a5a5eb4b502366c7fbbf",
        binary_sha256: "4874591dc39bff1188921b82cbeb8a44e3a33b0f92c888b3d43639b9344101f7",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "5cdc5c10ac5c5038e87da4cf2511b1ca38b1697cd6298b653f1ae43de57e25d4",
            "b76a8345f6c00c407c2de237d7c1dc920d95390fcfb94e614a4a71e455686691",
        )),
    },
    NoBackend {
        version: "2.1.331",
        platform: "darwin-x64",
        package_sha256: "f58a0289ddbab84947990033e1b27c55a8001b134c49b7e27a661c0bdeb1fb32",
        binary_sha256: "b5248771cfdcdb2907f7382b748590c976439daffb4bb1f32f2888fc12a06eba",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "5864df22ce05cb199764549973927a0a69c2d44a35e0adf349323a1d674d4aef",
            "ff730798a23dad7d6ad493e30aba53d6c76934dda6521d8c4c581dc600fe9b31",
        )),
    },
    NoBackend {
        version: "2.1.332",
        platform: "darwin-arm64",
        package_sha256: "5595da3b4ae283732a85a8588c5f8c6bc50ad39d0dd3de678c4d6307dd9a079d",
        binary_sha256: "5b8214f8f082f3187420b27b4063b9b4f4d9412cd66ea436d6d1966ad582700f",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "06a778666111d240be4c669fed0708b6a8f2f510b2f3f31da9b674ce5076a2b7",
            "2ab5fbc13d151104ec3ebb53ad2b862b4dd75443b5ba0ec6248288c39be4d603",
        )),
    },
    NoBackend {
        version: "2.1.332",
        platform: "darwin-x64",
        package_sha256: "c4ca1282b0d7bf9cc550268e37fa5d4c2bd19e39c61715cc7466eb5c41d5015a",
        binary_sha256: "3ceb285194091d45b150561ac5d58ab5a58cddcdc6d086f883039a652c037cfa",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: Some((
            "0cea28a126c9adb8aa85aa2ba041f0b182624c40cc6f0c8d65d5940b9b8e8232",
            "b220a0221844f8c5d9387908a4794e70cad58fc334f1467ec3e62db15be6be28",
        )),
    },
    NoBackend {
        version: "2.1.332",
        platform: "linux-x64",
        package_sha256: "1c89f2f1e0bee93742cff8de9181fc07c702ce0651f1492bb3b97487d3a84af1",
        binary_sha256: "a2df1f41bb00250992926420d0063f89b127cb81abdd284dbefb80c50ff1d026",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: None,
    },
    NoBackend {
        version: "2.1.332",
        platform: "linux-arm64",
        package_sha256: "171a15f1192f411094f606a6602d11617e20d69984733ded2a79e85d9f5cc236",
        binary_sha256: "50c305fcb8912851ce774429131d94ed6f84edbe3d8d0ed7a59dade5d893acc0",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: None,
    },
    NoBackend {
        version: "2.1.332",
        platform: "linux-x64-musl",
        package_sha256: "58665225171bf037406decce027e97242741136c58b53411da8de3647ab47eb3",
        binary_sha256: "81f466623d672aed9504ad29b8bb2f240b24f3cc05c255054649250720a1900f",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: None,
    },
    NoBackend {
        version: "2.1.332",
        platform: "linux-arm64-musl",
        package_sha256: "dfab66c0dd4e017e9edf69aa2a84aadcb21fc22df9af2b1c802caa7ec5e7222a",
        binary_sha256: "122dd3751257a9e769d8c08b19d16e45f3e86c43a09e18d7182fc01c81143246",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: None,
    },
    NoBackend {
        version: "2.1.332",
        platform: "win32-x64",
        package_sha256: "69362d15b1d9817a1b346b65be57e901ce581a1119a2cf1cf9ca448b62ed1f66",
        binary_sha256: "e6652f9170a07df45f1db3e0520f1df0f7b385181ff74f70f49398a67b5fd320",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: None,
    },
    NoBackend {
        version: "2.1.332",
        platform: "win32-arm64",
        package_sha256: "570f78856f4c3dc5479ef1259c0028c808496901004b7f6d70872902b9be185a",
        binary_sha256: "3e5f5a60279364592f2be7b35a7812f8474e5c8ac809203ceb0a4b12bcd02f32",
        memory_switch: Some("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
        app_bundle: None,
    },
];

/// The platforms a Claude Code that rlxd starts on this machine may be built for: its own
/// OS and architecture, and what may run there besides (an x64 build under Rosetta, a
/// musl build, x64 on Windows on Arm). Empty where Claude Code publishes no build.
pub fn family() -> &'static [&'static str] {
    if cfg!(target_os = "macos") {
        &["darwin-arm64", "darwin-x64"]
    } else if cfg!(all(target_os = "linux", target_arch = "x86_64")) {
        &["linux-x64", "linux-x64-musl"]
    } else if cfg!(all(target_os = "linux", target_arch = "aarch64")) {
        &["linux-arm64", "linux-arm64-musl"]
    } else if cfg!(target_os = "windows") {
        &["win32-x64", "win32-arm64"]
    } else {
        &[]
    }
}

/// Whether a run whose attempts ran Claude Code `versions` (each attempt's own
/// `system/init`) left nothing in a storage-v5 backend: every version, on every platform
/// of this machine's [`family`], is in [`NO_BACKEND`]. `false` when no version was
/// recorded.
pub fn backend_absent(versions: &[String]) -> bool {
    backend_absent_on(versions, family())
}

/// Whether the binary whose SHA-256 is `sha256`, a start of Claude Code `version` ran, is
/// a build the evidence read for that version on one of `family`'s platforms (task #58,
/// the hub's condition (2)): the npm binary, which is the native installer's too, or the
/// app bundle's.
pub fn binary_proven_on(version: &str, sha256: &str, family: &[&str]) -> bool {
    NO_BACKEND.iter().any(|row| {
        row.version == version
            && family.contains(&row.platform)
            && (row.binary_sha256 == sha256
                || row.app_bundle.is_some_and(|(_, binary)| binary == sha256))
    }) || test_rows("RLXD_TEST_PROVEN_BINARIES", version, sha256)
}

/// Whether every Claude Code process a run started ran a build [`binary_proven_on`] this
/// machine's [`family`]: each hashed, each with its version. `false` for a record from
/// before (`None`).
pub fn binaries_proven(starts: Option<&[super::store::BinaryStart]>) -> bool {
    starts.is_some_and(|starts| {
        starts
            .iter()
            .all(|start| match (&start.version, &start.sha256) {
                (Some(version), Some(sha256)) => binary_proven_on(version, sha256, family()),
                _ => false,
            })
    })
}

/// Test builds only: `<name>=<version>=<sha256>[,…]` adds rows for a fixture's binary, as
/// if the evidence had read it: `RLXD_TEST_PROVEN_BINARIES` for the storage backend,
/// `RLXD_TEST_MEMORY_PROVEN` for the memory switch. A release build has none.
#[cfg(feature = "debug-methods")]
fn test_rows(name: &str, version: &str, sha256: &str) -> bool {
    std::env::var(name).is_ok_and(|rows| {
        rows.split(',')
            .filter_map(|row| row.split_once('='))
            .any(|(v, s)| v == version && s == sha256)
    })
}

#[cfg(not(feature = "debug-methods"))]
fn test_rows(_name: &str, _version: &str, _sha256: &str) -> bool {
    false
}

/// Whether the binary whose SHA-256 is `sha256`, a start of Claude Code `version` ran, is
/// a build in which [`MEMORY_SWITCH`] is proven to turn every auto-memory write off
/// (#68), on one of `family`'s platforms.
pub fn memory_proven_on(version: &str, sha256: &str, family: &[&str]) -> bool {
    NO_BACKEND.iter().any(|row| {
        row.version == version
            && family.contains(&row.platform)
            && row.memory_switch == Some(MEMORY_SWITCH.0)
            && (row.binary_sha256 == sha256
                || row.app_bundle.is_some_and(|(_, binary)| binary == sha256))
    }) || test_rows("RLXD_TEST_MEMORY_PROVEN", version, sha256)
}

/// Whether every Claude Code process a run started had its memory off by
/// [`MEMORY_SWITCH`], in a build [`memory_proven_on`] this machine's [`family`], and left
/// the space's memory as it was, with no other Claude Code writing there meanwhile, as
/// rlxd saw it ([`super::observe::unchanged`], the hub's per-run observation). `false` for
/// a record from before (`None`), or a start that kept it on.
pub fn memory_off_proven(starts: Option<&[super::store::BinaryStart]>) -> bool {
    starts.is_some_and(|starts| {
        starts.iter().all(|start| {
            start.memory.as_deref() == Some(MEMORY_OFF)
                && match (&start.version, &start.sha256) {
                    (Some(version), Some(sha256)) => memory_proven_on(version, sha256, family()),
                    _ => false,
                }
                && super::observe::unchanged(start)
        })
    })
}

/// [`backend_absent`] for the platforms `family`.
pub fn backend_absent_on(versions: &[String], family: &[&str]) -> bool {
    !versions.is_empty()
        && !family.is_empty()
        && versions.iter().all(|version| {
            family.iter().all(|platform| {
                NO_BACKEND
                    .iter()
                    .any(|row| row.version == version && row.platform == *platform)
            })
        })
}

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

    const DARWIN: &[&str] = &["darwin-arm64", "darwin-x64"];
    const LINUX: &[&str] = &["linux-x64", "linux-x64-musl"];
    const WINDOWS: &[&str] = &["win32-x64", "win32-arm64"];

    #[test]
    fn only_versions_read_on_every_platform_of_the_family_built_no_backend() {
        for family in [
            DARWIN,
            LINUX,
            WINDOWS,
            &["linux-arm64", "linux-arm64-musl"][..],
        ] {
            assert!(
                backend_absent_on(&versions(&["2.1.332"]), family),
                "{family:?}"
            );
        }
        assert!(backend_absent_on(
            &versions(&["2.1.318", "2.1.332"]),
            DARWIN
        ));
        assert!(
            !backend_absent_on(&versions(&["2.1.318"]), LINUX),
            "2.1.318 was read for darwin alone"
        );
        assert!(
            !backend_absent_on(&versions(&["2.1.318"]), &["darwin-arm64", "linux-x64"]),
            "every member of the family"
        );
        assert!(
            !backend_absent_on(&versions(&["2.1.332", "2.1.333"]), DARWIN),
            "one attempt on a version not read"
        );
        assert!(!backend_absent_on(&versions(&["2.1.317"]), DARWIN));
        assert!(!backend_absent_on(&[], DARWIN), "no version recorded");
        assert!(
            !backend_absent_on(&versions(&["2.1.332"]), &[]),
            "no platform"
        );
        assert!(
            !backend_absent_on(&versions(&["2.1.332 "]), DARWIN),
            "exact only"
        );
        for prefix in ["2.1.3", "2.1.33", "2.1"] {
            assert!(!backend_absent_on(&versions(&[prefix]), DARWIN), "{prefix}");
            assert!(evidenced(&versions(&[prefix])).is_none(), "{prefix}");
        }
    }

    #[test]
    fn only_a_build_the_evidence_read_for_that_version_proves_a_start() {
        let arm = "5b8214f8f082f3187420b27b4063b9b4f4d9412cd66ea436d6d1966ad582700f";
        assert!(binary_proven_on("2.1.332", arm, DARWIN));
        assert!(
            !binary_proven_on("2.1.331", arm, DARWIN),
            "another version's"
        );
        assert!(
            !binary_proven_on("2.1.332", arm, LINUX),
            "another platform's"
        );
        assert!(
            !binary_proven_on("2.1.332", &"0".repeat(64), DARWIN),
            "unread"
        );
        let bundle = NO_BACKEND
            .iter()
            .find(|row| row.version == "2.1.332" && row.platform == "darwin-arm64")
            .and_then(|row| row.app_bundle)
            .unwrap()
            .1;
        assert!(
            binary_proven_on("2.1.332", bundle, DARWIN),
            "the app bundle's"
        );
        let start =
            |sha256: Option<&str>, version: Option<&str>| super::super::store::BinaryStart {
                sha256: sha256.map(str::to_owned),
                version: version.map(str::to_owned),
                ..Default::default()
            };
        assert!(!binaries_proven(None), "a record from before");
        assert!(binaries_proven(Some(&[])), "no Claude Code started");
        assert!(
            !binaries_proven(Some(&[start(None, Some("2.1.332"))])),
            "no hash"
        );
        assert!(
            !binaries_proven(Some(&[start(Some(arm), None)])),
            "no version"
        );
    }

    #[test]
    fn this_machines_family_is_its_published_platforms() {
        let family = family();
        assert!(family.iter().all(|p| PLATFORMS.contains(p)), "{family:?}");
        if cfg!(any(target_os = "macos", target_os = "windows"))
            || cfg!(all(
                target_os = "linux",
                any(target_arch = "x86_64", target_arch = "aarch64")
            ))
        {
            assert_eq!(family.len(), 2, "{family:?}");
        }
    }

    /// The pairs read for task #58, pinned: the hub's fourth condition.
    #[test]
    fn the_pairs_read_are_every_platform_of_2_1_332_and_darwin_from_2_1_318() {
        assert_eq!(
            PLATFORMS,
            [
                "darwin-arm64",
                "darwin-x64",
                "linux-x64",
                "linux-arm64",
                "linux-x64-musl",
                "linux-arm64-musl",
                "win32-x64",
                "win32-arm64"
            ]
        );
        let darwin_versions = [
            "2.1.318", "2.1.319", "2.1.321", "2.1.322", "2.1.323", "2.1.324", "2.1.325", "2.1.326",
            "2.1.327", "2.1.328", "2.1.329", "2.1.330", "2.1.331",
        ];
        let mut expected: Vec<(&str, &str)> = darwin_versions
            .iter()
            .flat_map(|v| DARWIN.iter().map(move |p| (*v, *p)))
            .collect();
        expected.extend(PLATFORMS.iter().map(|p| ("2.1.332", *p)));
        let mut read: Vec<(&str, &str)> =
            NO_BACKEND.iter().map(|r| (r.version, r.platform)).collect();
        read.sort_unstable();
        expected.sort_unstable();
        assert_eq!(read, expected);
        for row in NO_BACKEND {
            assert!(
                ROWS.iter().any(|layout| layout.version == row.version),
                "{} has no file layout row",
                row.version
            );
            assert_eq!(
                row.app_bundle.is_some(),
                row.platform.starts_with("darwin"),
                "{} {}",
                row.version,
                row.platform
            );
        }
    }

    /// Each row is the evidence file's, hash for hash, and the file names no other pair
    /// absent.
    #[test]
    fn every_row_is_the_evidence_files_and_its_builds_are_one_module_graph() {
        let evidence: serde_json::Value = serde_json::from_str(include_str!(
            "../../../../tests/probes/storage_v5_evidence.json"
        ))
        .unwrap();
        let pairs = evidence["pairs"].as_array().unwrap();
        let absent: Vec<&serde_json::Value> =
            pairs.iter().filter(|p| p["verdict"] == "absent").collect();
        assert_eq!(absent.len(), NO_BACKEND.len());
        for row in NO_BACKEND {
            let pair = absent
                .iter()
                .find(|p| p["version"] == row.version && p["platform"] == row.platform)
                .unwrap_or_else(|| panic!("{} {} is not absent there", row.version, row.platform));
            let at = format!("{} {}", row.version, row.platform);
            assert_eq!(pair["package_tgz_sha256"], row.package_sha256, "{at}");
            assert_eq!(pair["npm"]["sha256"], row.binary_sha256, "{at}");
            assert_eq!(pair["native"]["kind"], "same_file", "{at}");
            assert_eq!(pair["native"]["checksum"], row.binary_sha256, "{at}");
            // The memory switch (#68): proven on the npm binary read, the same file.
            let memory = &pair["memory"];
            match row.memory_switch {
                Some(switch) => {
                    assert_eq!(switch, MEMORY_SWITCH.0, "{at}");
                    assert_eq!(memory["verdict"], "proven", "{at}");
                    assert_eq!(memory["switch"], switch, "{at}");
                    assert_eq!(memory["why"], serde_json::json!([]), "{at}");
                    for check in [
                        "M1", "M3", "S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "E1", "E2",
                    ] {
                        assert!(memory["chunks"][check].is_string(), "{at} {check}");
                    }
                    // E3 is a check of the whole build, in no one chunk.
                    assert!(memory["chunks"]["E3"].is_null(), "{at}");
                }
                None => assert_ne!(memory["verdict"], "proven", "{at}"),
            }
            assert!(evidence["wrappers"][row.version]["ok"] == true, "{at}");
            match row.app_bundle {
                Some((archive, binary)) => {
                    let bundle = &pair["app_bundle"];
                    assert_eq!(bundle["archive_sha256"], archive, "{at}");
                    let binaries = bundle["binaries"].as_array().unwrap();
                    assert_eq!(binaries.len(), 1, "{at}");
                    assert_eq!(binaries[0]["sha256"], binary, "{at}");
                    // The bundle's binary is signed apart, but carries the same program.
                    assert_eq!(
                        binaries[0]["graph_sha256"], pair["npm"]["graph_sha256"],
                        "{at}"
                    );
                }
                None => assert_eq!(pair["app_bundle"]["kind"], "not_published", "{at}"),
            }
        }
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
