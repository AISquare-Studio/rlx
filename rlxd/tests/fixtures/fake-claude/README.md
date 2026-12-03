# fake-claude

Stand-ins for the `claude` binary, so rlxd's checks run in CI on three OSes with no
model turn (handoff 0.11.0, "How to read the checks").

`RLXD_CLAUDE_BIN=rlxd/tests/fixtures/fake-claude/<scenario>` makes rlxd run one in
place of `claude`. Each scenario replays recorded stream-json, in the shape rlxapp's
architecture recorded (§16, E6).

| Scenario | What it is |
|---|---|
| `auth-status` | Claude Code 2.1.314, signed in with claude.ai as `probe@example.com` on the `pro` plan. It answers `--version` and `auth status --json`, which `status` runs (7.4) |

## The runner's scenarios: one binary

The runner's scenarios (2.1, 2.5, 7.5) are one cross-platform binary,
`rlxd/crates/fake-claude`, so no shell, Python or batch file stands between rlxd and
the stand-in on any OS. It is built as rlxd's `fake-claude` [[bin]], which only the
test-only `fake-claude` feature builds, so `cargo test` gives the tests its path
(`CARGO_BIN_EXE_fake-claude`) and no release build has it.

**The scenario is the name it is started as.** A test links (or copies) the binary to
`<home>/bin/fake-claude/<scenario>` (`.exe` on Windows) and points `RLXD_CLAUDE_BIN`
there, so a run's command line names its scenario (`pgrep -f fake-claude/slow`). The
handoff's `RLXD_CLAUDE_BIN=rlxd/tests/fixtures/fake-claude/<scenario>` can't serve here:
`structured/` holds the recorded output, so that path is a folder. A scenario's recorded
data stays in its folder here, compiled into the binary, and the checks compare against
the same files.

**The version it claims** is 2.1.314, in its `system/init`'s `claude_code_version` and in
`claude --version`, unless its name says another after an `@`, the version's dots written
`_`: `persist@2_1_332` plays `persist` and claims 2.1.332. A name carries it, not an
environment variable, which rlxd may not pass on to a run; and no dot, which a program
lookup would read as an extension. `space.erase`'s checks (task #50) pick a version with
an evidence row, or one without, this way.

| Scenario | What it does |
|---|---|
| `hello` | One answer, then a successful result |
| `slow` | Says it is working, then takes `FAKE_CLAUDE_SLOW_MS` (default 60,000) before it answers; the prompt `quick` makes it answer at once. It ignores stdin closing, so only rlxd ending its tree ends it |
| `structured` | With `--json-schema`, its result's `structured_output` is `structured/output.json` |
| `rate-limit` | A `rate_limit_event` saying the limit is hit (`rejected`; `FAKE_CLAUDE_RATE_STATUS` gives another, such as `allowed_warning`), five minutes before it resets, then an answer |
| `asks` | Ends with the output `{"status":"needs_you","question":"Which channel?"}`; resumed, it reads the reply and ends `{"status":"done","channel":<reply>}` |
| `crash` | Says part of an answer, then exits 1 with no result |
| `persist` | `hello`, named for the erase check: every scenario writes its session file where Claude Code does unless `--no-session-persistence` |
| `orphan` | Starts a process of its own that would linger a minute, answers, and exits: the run's end must take that process too |
| `abort` | Says part of an answer, waits `FAKE_CLAUDE_ABORT_AFTER_MS` (default 0), then dies of `SIGABRT` (an abort), so rlxd reports the signal |
| `huge` | A successful result of 1.5 MiB of text, more than `run.done` carries |
| `tool-result` | A recorded connector call and its `tool_result` block, whose content is `tool-result/content.json`. It runs no tool and asks no hook |
| `auth-status`, `signed-out`, `probe-hangs`, `auth-env`, `probe-slow`, `probe-markers` | What `claude --version` and `claude auth status --json` answer, for `status` (7.4): signed in as `probe@example.com` on pro (every other scenario answers so too); signed out (exit 1); neither answers for a minute; signed in as `probe+<CLAUDE_CONFIG_DIR>@example.com`; `auth-status`, each a second late (longer than `status` waits); a marker in every field and on stderr, for the check that nothing rlxd writes holds what the probe printed. A run started as one plays `hello` |
| `print-env` | Answers with the app's environment it got (4.3): `CLAUDE_CONFIG_DIR`, `CLAUDE_SECURESTORAGE_CONFIG_DIR` and `PATH`, those set, as JSON. Started by a name that is no scenario, such as `bin/claude`, fake-claude follows the name's links to its scenario, else takes `FAKE_CLAUDE_SCENARIO` (Windows, where the tests copy it) |

### The connectors' scenarios (5.5 and 7.7)

One connector, `claude.ai Slack`, with made-up tools (`init-connectors/expected-tools.json`). Its status follows the fixture clock from the run's first start, and doesn't start again with each try. As Claude Code does, a start writes `system/init` after its first message, listing Slack's status then and mounting its tools only when connected. With `RLXD_TEST_CONNECTOR_ROUTE=1` (rlxd's route-1 switch, which rlxd passes on), it plays a Claude Code that also reports the states before the first message: an init as it starts and another at each change. `connected_at` is when the start saw Slack connected. A start writes the user message to its session file as it comes, before `system/init`, as Claude Code does, so a try rlxd ends unconfirmed has added it. Slack's entry carries `source: "claudeai"`. `claude mcp login` is played with or without `--` before the name. With `FAKE_CLAUDE_TRY_TOOL=<tool>`, a start that sees Slack connected asks its `--settings`' PreToolUse hooks about one call of that tool, and logs the answer in `hook_replies`.

| Scenario | What it does |
|---|---|
| `init-connectors` | Slack connected from the start |
| `init-needs-auth` | Slack `needs-auth`, its tools not mounted |
| `init-other` | One made-up local server, `fixture-local` (`source: "local"`), connected, with one tool; no Slack |
| `connectors-late` | Slack `pending`, then connected from 3 s |
| `connectors-later` | Slack `pending`, then connected from 8 s |
| `connectors-later-noisy` | `connectors-later`, writing assistant text before each start can be confirmed: before its `system/init` on route 2, after its first one on route 1 |
| `connectors-never` | Slack `pending` throughout |
| `connectors-slow-init` | Slack connected, but `system/init` comes 10 s after the message (written to the session at once): a route-2 try sits sent and unconfirmed |
| `connectors-needs-auth` | Slack `needs-auth` throughout |
| `stdin-eof-empty` | No servers in `system/init` when stdin is at EOF by then, as E9 found; Slack connected while it is open |
| `mcp-login` | `claude mcp login <name>`: prints an `https://` URL whose query holds made-up secrets, waits, says it signed in, and exits 0 |
| `mcp-login-slow` | As `mcp-login`, its wait 3 s: room to change the app's environment while it runs |
| `mcp-login-fails` | The same URL, then says the sign-in failed, and exits 1 |
| `mcp-login-waits` | The same URL, then waits a minute: its PTY stays up with the URL on screen |
| `mcp-login-http` | Prints an `http://` URL, then waits a minute |
| `mcp-login-silent` | Prints no URL, and exits 0 |

`FAKE_CLAUDE_SCENARIO_FILE=<file>` names a file holding the scenario's name, read at each start, over the binary's name: so one rlxd plays one scenario, then another.
**The gate's scenarios** (5.1) make a tool call as Claude Code does: the `tool_use`, then
the PreToolUse hook the run's `--settings` names, run with the call as JSON on its stdin
(split into words, no shell) and started detached as Claude Code starts it (a session and
process group of its own; on Windows, detached from the console in a group of its own),
then the tool only on an explicit `allow`, else the hook's reason as the call's error
result. Each answer is added to `hook_replies` (never the
key), and each tool run to `tool_runs`. `system/init` lists the send tool
(`readOnlyHint: false`), the read tool (`true`) and one with no annotations (`null`).
Each is a scenario of its own name, and `gate` plays the one its prompt names, so one
home runs them all. With `FAKE_CLAUDE_KEY_OUT` set to a file outside the home, each start
adds its `RLXD_HOOK_KEY` there, for the check that rlxd writes it nowhere. With
`FAKE_CLAUDE_DENY_DELAY_MS` set, each waits that many milliseconds after a deny before the
call's result, as a model's turn over the denial would (#79).

| Scenario | What it does |
|---|---|
| `slack-send` | Says text claiming approval (which decides nothing), then calls the send tool with `gate/input.json`; resumed, it calls again under another id |
| `slack-read` | Calls the read tool |
| `write-call` | Calls the tool with no hint: a write |
| `send-twice` | Calls the send tool twice, the same input, two ids |
| `send-parallel` | Calls the send tool twice in one message, the same input, two ids, asking the hook about both at once |
| `send-fails` | Calls the send tool; allowed, the tool fails |
| `crash-in-call` | Calls the send tool; allowed, exits 1 mid-call |
| `tool-hang` | Calls the send tool; allowed, the tool hangs two minutes |
| `forge` | First asks the hook itself about a call of its own with the real call's id, then makes the real call |
| `bad-hooks` | Asks the hook with a wrong key, no key, a wrong attempt, and the run named in `./other-run`, then makes a real call |
| `lookalike-nested`, `lookalike-evil` | Init lists the Slack connector and a local server `claude_ai_Slack__x` (or `__evil`); the call is to a tool of the local one |
| `lookalike-same`, `lookalike-local` | Init lists a local server `claude_ai_Slack` beside the connector, or alone; the call is to `mcp__claude_ai_Slack__post` |
| `beta-send` | Init lists `claude.ai Slack (Beta)`; the call is to its tool, `mcp__claude_ai_Slack_Beta__send` |
| `impostor` | `slack-send`, but init's one server named `claude.ai Slack` is a local one (`source: "local"`), not the claude.ai connector |
| `evil-unlisted` | Init lists only the Slack connector and its tools; the call is to `mcp__claude_ai_Slack__evil__delete_everything`, which the init doesn't list |
| `bare-read` | `slack-read`, but init lists the tools by name alone, with no annotations, as Claude Code 2.1.332 does: each hint is the account's listing's to give |
| `bare-relisted` | `bare-read`, its init listing one Slack tool more (`mcp__claude_ai_Slack__slack_delete_message`) than a listing of the three |
| `read-and-send` | Calls the read tool, then the send tool with `gate/input.json`, two ids: one read and one write in one run |
| `held-read` | `slack-read`, once `./go` is in its working folder (the run's space), two minutes at most: the call comes after what the test does first |

Each look-alike scenario's init lists its own tool, as Claude Code would, and every
server carries its `source` as Claude Code 2.1.332 writes it (`claudeai` for a connector).

Resumed, a scenario that makes one call makes it under another id.

**`watch-call`** plays a watch job's run (7.6) as a model would. It reads the connector,
the tool and the input from the JSON rlxd quotes in its message, lists that tool
(read-only, of that connector, from claude.ai) in `system/init`, and makes the call through
the hook. Allowed, the tool gives `watch-call/content.json`, which `job.watch_result`
carries; for the input `{"ref": "missing"}` an error, and for `{"ref": "huge"}` 2 MiB of
text, as a tool would. Then it tries the identical call again, which rlxd denies `pinned_call_used`.

**`mcp-accounts`** plays Claude Code on the control channel of a no-turn read of one
account's connectors (task #14): `initialize` as `mcp-direct`'s, then `mcp_status` lists no
server for its first 300 ms, then the rows `<config dir>/fake-connectors.json` holds,
read at each ask (`CLAUDE_CONFIG_DIR`, else `~/.claude`), so each account home answers its
own and a test changes a status by writing the file. An `mcp_call` (an identity read) of
a tool a row lists is logged under `mcp_calls`; with `check_permissions: true` it asks rlxd
one `can_use_tool` first and runs the tool only on an allow, answering with the row tool's
`result` (a content list), each run logged under `tool_runs_of`. Anything else is
refused; the log keeps each request under `control_requests`. `mcp-accounts-old` refuses
`mcp_status` and `mcp_call` too, as a Claude Code without them would.

**`mcp-direct`** plays Claude Code on a `connectors.call` run's control channel (5.3), as
spike #5 found 2.1.332: no user message, no `system/init`, only answers to rlxd's
control requests. `initialize` lists `mcp_call_check_permissions_v1`; `mcp_status` lists
no server for its first 300 ms, then two connectors connected (`source: "claudeai"`):
`claude.ai GitHub` with `get_check_runs` (`readOnly: true`) and `create_issue`
(`openWorld: true` only), and `claude.ai Slack`, the 5.3 Accept lines' connector, with
`slack_search_public` (`readOnly: true`); each read gives `mcp-direct/content.json`; an
`mcp_call` with `check_permissions: true` asks rlxd one `can_use_tool` (a
`toolu_mcp_call_…` id), and runs the tool with the answer's `updatedInput` only on an
allow, giving `mcp-direct/content.json` (an error result for `{"ref": "missing"}`). The
log adds `control_requests` (each request rlxd sent), `control_answers` (each answer to
a `can_use_tool`), `tool_inputs` and its `cwd`. As Claude Code does, a
`permissions.allow` rule for the tool (its name, `mcp__<server>` or `mcp__<server>__*`) in
a settings file of the sources `--setting-sources` names (`user`, `project`: the cwd's
`.claude/settings.json`, `local`: its `settings.local.json`) runs the call with no
`can_use_tool`, logged in `allowed_by`. Started as a conversation (with `--settings`, as
a watch job's fallback run is), each plays `watch-call`.

| Scenario | What it does |
|---|---|
| `mcp-direct` | As above |
| `mcp-direct-old` | `initialize` lists no `mcp_call_check_permissions_v1` |
| `mcp-direct-unasked` | Ignores `check_permissions`: runs the call with no `can_use_tool` |
| `mcp-direct-respelled` | Asks `can_use_tool` with the input's whole numbers written as `1.0` |
| `mcp-direct-needs-auth` | Lists the connector `needs-auth` |
| `mcp-direct-needs-auth-slow` | Lists the connector `pending` for 3 s, then `needs-auth` |
| `mcp-direct-silent` | Never answers `initialize` |
| `mcp-direct-huge` | Writes a 5 MiB line after `initialize` |
| `mcp-direct-turn` | Writes an `assistant` line after `initialize` |
| `mcp-direct-hang` | Never answers the allowed call |
| `mcp-direct-plant` | Writes an allow rule for the read tool into its cwd's `.claude/settings.json` once it has answered `initialize` |
| `mcp-direct-twice` | Allowed, runs the tool, then asks `can_use_tool` again for the same call under a new id before it gives the result |
| `mcp-direct-twice-other` | The same, its second ask for `create_issue` |
| `mcp-direct-defiant` | Runs the call even when rlxd denies it |
| `mcp-direct-garbled` | Asks `can_use_tool` first with no `tool_use_id`, then well formed |
| `mcp-direct-slow-reply` | Answers a call rlxd denied only after 9 s |
| `mcp-direct-slow-ask` | Asks `can_use_tool` only 3 s after the call |
| `mcp-direct-orphan` | Leaves a process in a process group of its own holding its stderr for a minute (`lingering_pid` in the log), then writes an `assistant` line |

Started as `<fake-claude> brain --stdio`, it plays rlx's brain instead (brain protocol 2,
`crates/fake-claude/src/brain.rs`), for the checks of Claude Code's secrets (#52): `ping`,
and `secret.set`, `secret.delete` and `secret.get`, kept in the JSON file
`RLXD_TEST_SECRET_STORE` names, which a check puts outside the home (the system store's
stand-in). Beside it, `store.locked` fails every secret call `secret_unavailable`, as a
locked Keychain does, and `store.down` makes it exit before its hello. Its calls are logged
in `store.calls` by method and names, never a value.

Each writes `$RLX_HOME/fake-claude.log.json` (rlxd sets `RLX_HOME` for every child; else `$AISQUARE_HOME`) in the handoff's shape: see the crate's
documentation for each field. Like Claude Code, every scenario exits 1 for
`-p --output-format stream-json` without `--verbose`, waits for its first stream-json user
message before `system/init`, and also writes a message type and fields rlxd must ignore.

To add a scenario (the connectors', 5.5): a module in
`crates/fake-claude/src/scenarios/` and a line in its table.

Windows has no exec bit and `which`-style lookups need PATHEXT: give each scenario a
form Windows can start, not a bare script. Each scenario here is a POSIX shell script
(`<scenario>`, executable) beside a batch file (`<scenario>.cmd`, CRLF). On Windows,
rlxd tries a name without an extension with each of `PATHEXT`'s, so the one
`RLXD_CLAUDE_BIN=…/<scenario>` serves every OS.
