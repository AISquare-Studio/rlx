r"""One registry for supported terminal agents; adding an adapter is registration.

The contract of an adapter is below: the checklist of what a new agent touches, the protocol it
implements (``types.AgentAdapter`` and the classes beside it), and what the conformance suite fails
on. ``tests/test_adapter_contract.py`` holds this text to ``types.py``: every public class there,
and every public member of each, is named in an inline code span here.

## Adding a terminal agent

`src/aisquare/core/agent_adapters/` is the one place a terminal agent (Gemini CLI,
Grok, ...) is implemented. The shared services (hooks, board, launch, fleet, doctor,
Welcome, upgrade and uninstall) ask its adapter and never compare its name:
`tests/test_no_agent_literals.py` fails on an agent's id (`== "codex"`, `in (...,
"claude-code")`, a `match` case) anywhere outside that package, and holds a ratchet on the
rest of the agent-specific shapes there: a comparison with a constant naming an agent
(`AGENT`, `CODEX`, `DEFAULT_AGENT`, `DEFAULT_AGENT_BINARY` and any module constant set to
an agent's id or binary), a call of an `is_default_agent` (the binary-name predicate, gone:
a binary is the agent its name runs, `agent_adapters.adapter_for_binary`, and that agent's
adapter answers), and a string constant that is an agent's binary, one of its variables,
files or folders, or one of its flags. Those words are read off every registered adapter,
and the synthetic ones the suites register, never listed in the test: its `id`, `binary`
and Windows shims, its variables (`home_env`, whose first word is a prefix of its own, its
accounts' and capabilities', those its launch slots set), its files (`home_name`,
`settings_name`, `launch_inputs`, `instruction_files`, its accounts' `dir_name`), and what it
declares in `capabilities.vocabulary`, a `Vocabulary` of the rest: `env_prefixes` (its model
provider's, Claude Code's `ANTHROPIC`), `files` (Claude Code's `.claude.json`, Codex's
`auth.json`) and `flags`. So a new agent's words in a shared module fail with no edit to the
test. The first three are none outside the package. Its
`BASELINE` counts the rest per file; a new one fails with its
`file:line`, and a change that removes one lowers the count (aisquare's own options, prose
naming a variable and a provider's API key are not counted). Keep unsupported capabilities
explicit instead of copying another agent's flags or claiming hookless detection is
integration.

### The files

A new terminal agent's adapter touches these eight files, and no other: no shared module names
an agent, compares with an agent's id or constant, or asks a binary's name
(`tests/test_no_agent_literals.py`), and `tests/test_third_agent_seams.py` holds it with the
synthetic third agent shaped after Gemini CLI (its adapter is a module of `tests/`,
registered in tests alone),
whose launch, hooks, transcript tail and pages, usage and info line, uninstall and Welcome
run through the shared code: every file that names it is one of the eight, or of an optional
route below (the same test scans `src`, `tests`, `.github`, `plugins`, the
marketplaces and every file at the top of the repository).

| # | File | What |
|---|------|------|
| 1 | `src/aisquare/core/agent_adapters/<agent>.py` | A class implementing `AgentAdapter` (`types.py`), with its `AgentCapabilities`. |
| 2 | `src/aisquare/core/agent_adapters/__init__.py` | One line: `register(<Agent>Adapter())`. |
| 3 | `tests/fixtures/agent_events/<id>.json` | `events`: a recorded payload for every hook event it installs, with the `AgentEvent` fields it must decode to; `version_output`/`version`; `hooks_off` (the file and text that switch its hooks off); `lasting`: the `files` of a home that keeps aisquare's MCP server run through uvx (beside one that is not aisquare's) and the `[kind, name, fetches]` its `lasting_installs` must read; with account slots, `accounts`: the files a `login` leaves in a slot's home (in the config dir its accounts' `config_dir` names there), and a `relogin` (the same login after a new sign-in). |
| 4 | `tests/test_adapter_contract.py` | Its row in `EXPECTED_PERMISSIONS` (a coder's and a reviewer's flags), in `EXPECTED_HEADLESS` and `RECORDED_HEADLESS` (its headless call's session and hook switches, and an answer it gave), and in `EXPECTED_TOOLS_OFF` (what leaves its tools-only session no built-in tool). |
| 4a | `tests/fixtures/agent_transcripts/<id>.json` | `moments`: its transcript as it stood at a permission prompt, a question, an interruption and a turn ended on a question (`records`, or the first `lines` of a recorded session file beside it), with what `transcript_reader` must read of each; and `usage`, moments of its token records (`records` or a `rollout`), each with the `models` (requests, tokens by kind, whether priced, the cost), `tools`, `first_edit` and optionally `lookup_calls`, `injected_chars` and `thread_total` its `usage` must read; and `turn_end`, transcripts at a turn end (`records` or a `rollout`'s first `lines`, `turn_end` of them written at the turn end) with the `background` ids its `background_work` must read and whether its `activity_since` reads a turn `begun` since. |
| 4b | `tests/fixtures/agent_screens/<id>.json` | With a `screen` whose `dialog_on_screen` or `screen_prompt` is set only: `dialogs`, its screens at each dialog of its own (`rows`, as `capture-pane -p` gives them) with the `words` `dialog_on_screen` must read of each and, optionally, the `prompt` (`[shape, yes_key, no_key]`) `screen_prompt` must, and `not_dialogs`, screens with none (its empty prompt, a draft, a turn), each with `"ready": true` where `ready_on_screen` (or its default) reads it ready for a typed line; a `modal` on either, where given, is what `modal_on_screen` (or its default) must name on it (`null`: nothing). |
| 5 | `tests/test_<agent>_native.py`, `tests/run_<agent>_native.py` | The opt-in test against the real binary (`AISQUARE_TEST_<AGENT>=1`), as `test_codex_native.py` does for Codex; its CI job is an optional route, below. |

### Optional routes

An agent that takes one of these routes touches that route's files besides the eight, and
nothing else. The synthetic third agent takes none.

| Route | Files |
|-------|-------|
| Its live suite in CI | `.github/workflows/ci.yml`: one job that runs `python -m tests.run_<agent>_native` on a pinned version (Codex's `codex:` job). |
| A plugin (`plugin`, an `AgentPlugin`) | `plugins/<agent>/` (its manifest, its hooks and its copy of the hook launcher); its marketplace, `.agents/plugins/marketplace.json` or `.claude-plugin/marketplace.json`, the one its agent reads; its hook script's line in `.gitattributes`; its install check in `.github/workflows/install.yml`; its tests, `tests/test_<agent>_plugin.py` and `tests/test_<agent>_plugin_route.py`; and its README, in that folder (how it installs, what it carries, how it registers). |
| Installed with aisquare (`install.sh --agent <id>`) | `install.sh`, `install.ps1`, and their cell in `.github/workflows/install.yml`; for `--with chrome-devtools`, also its `mcp_registration` slot, whose commands and survey the shell copy in install.sh is held equal to by the installer's function tests. |
| Named in the prose | `README.md` (the agents it names) and `CHANGELOG.md` (its entry). |

Nothing else, and no new `aisquare hook` subcommand. Its launch is its slots' answers, each a
`LaunchPart` of arguments, environment and settings for its own settings layer
(`settings_layer`), so an agent whose seams are variables and settings files edits no
launch; its transcript is read through its `records`, a record a later line completes
included, on whichever page that line is; its usage is the windows its plan has (`UsageWindow`), whichever limits shown
beside its account; its permissions step `auto` down to `ask` without a reviewer of its own
(`approves_for_me`); its telemetry is its `telemetry_reader`'s; its screen its `screen`'s,
or none. Its `release_stage` (a `ReleaseStage`, `stable`, `beta` or `experimental`) is how far aisquare's
support for it has come: wherever a person chooses or sees an agent (Spawn's agent picker,
the Accounts page and `aisquare accounts`, doctor's agent rows, Welcome, `aisquare agents`,
an `--agent` option's help) a `beta` or `experimental` agent's name carries `stage_mark` (`staged_label`,
`stage_mark_of` by id) and a `stable` one's reads as it did, so leaving beta is that one
line. `stage_mark` takes anything `Staged` (a `release_stage`), so a kind of account on a
beta provider (Kimi Code, Amazon Ergo) wears the same mark. Welcome offers its `install_routes`,
`agents connect <id>` is the doctor's one-click fix for it (`onboarding.KNOWN_FIXES`' one
agent row), `core.agents.install_hooks` writes its `hook_entry`, and upgrade and uninstall
find its homes (the ones it was connected in, its default, its `~/<home_name>*` siblings and
its account slots, each as its accounts' `config_dir`), take its hooks out and name what
its `lasting_installs` keep. The project paths its own start
reads and runs code from (its project settings, hooks, MCP servers: Claude Code's
`.claude` and `.mcp.json`, Codex's `.codex` and `.agents`) go in its
`capabilities.launch_inputs`, and every sandboxed agent's profile holds every registered
agent's read-only at the tops of its trees (`services.store_broker.launch_inputs`), so a
sandboxed Codex in the project cannot plant what the new agent's next start there runs.
The doctor's sandbox rows (`sandbox-install`, `sandbox-path`, `sandbox-hooks`) ask every
agent with `sandboxes_tools`, by its adapter. A `HookSpec` whose command is
`types.GENERIC_HOOK` installs `aisquare hook event --agent <id> --event <native event>`
(plus `--config-dir <home>` with `hook_names_home`), which decodes with the adapter.
Optional slots: numbered login slots (`accounts`, an `AgentAccounts`, below), the plugin route
(`plugin`, an `AgentPlugin`), Remote's reading of its session transcript
(`transcript_reader`, an `AgentTranscript`, below: without one its rows have no card a
transcript decides and an empty Transcript tab), Remote's reading of a dialog of its own that
fires no hook off its screen (`screen`, an `AgentScreen`, its `dialog_on_screen` with 4b), and native telemetry (`capabilities.native_telemetry` with
`telemetry_args` and `telemetry_reader`, a `TelemetryReader`: the receiver in
`services/native_telemetry.py` parses OTLP and asks the reader of the launch's agent what to
keep, so a second telemetry agent edits nothing there).

### The protocol

| Slot | What it answers |
|------|-----------------|
| `id`, `label`, `binary`, `install_hint` | The board's and config's name; what the UI says; the executable (`adapter_for_binary` knows a wrapper by this name). |
| `mark` | Its rows' mark where one table or list holds more than one agent's accounts (`types.AgentMark`: a `glyph` of one-cell, never East-Asian-ambiguous characters, and a colour for a dark theme and one for a light theme, `on_dark` and `on_light`, which `colour(dark)` picks by the theme's darkness, each reading at 3:1 on the surfaces it is drawn on in every built-in theme of its darkness but the two `ansi` ones, which paint the terminal's background): the Accounts page puts it before the name, padded to the widest mark's cells, and the account picker before the agent's name. Claude Code: `✻` in orange. Codex: `>_` in blue. The page, the picker and the sidebar repaint them when the theme changes. `None` keeps the shortest start of its label no other agent's shares (`Fa`). |
| `install_page` | Its own install page (`https://…`), which asq links where it would have named an install command: asq asks a person to type none (R13). Claude Code: `code.claude.com/docs/en/setup`. Codex: `developers.openai.com/codex/cli`. |
| `install_routes` | Every way to install it, best first (`types.InstallRoute`: `how`, the `command`, and the `platforms` it is offered on, every one when empty); at least one. Welcome's step 2 offers those for the platform, and on Windows the first, run inside WSL2 (`first_run.install_routes`). Claude Code: its installer, Homebrew on macOS, npm. Codex: the same three of its own. |
| `home_env`, `home_name`, `config_dir(home, env, explicit)` | The config dir the binary reads: explicit, else `$home_env` (through its accounts' `config_dir`, where the variable names the folder the config dir is in: Gemini CLI's `GEMINI_CLI_HOME`, its `.gemini` inside), else `~/home_name`. |
| `lasting_installs(home)` | What config dir `home` keeps of aisquare's in the agent's own files, which uninstall lists and never edits, each a `types.LastingInstall`: an MCP server that runs aisquare (`mcp`) or the aisquare plugin enabled (`plugin`), the file that records it, the agent's own command that removes it (aimed at that home, and for a project's entry run inside the project), and whether it starts aisquare once the package is gone (`fetches`: a uvx runner, a plugin), which refuses a purge until it is removed; an entry in the project's own file, committed beside its code and read by every session there (Claude Code's `.mcp.json`), is `shared`, with `asked_in` the files of the agent's homes whose sessions start it or ask to. `core.agent_adapters.lasting` reads whether an `{"command", "args"}` entry runs aisquare and fetches it. Claude Code: the `.claude.json` the dir uses (user and local scope) and the `.mcp.json` of each project it lists, `claude mcp remove --scope …`, and its plugin, `claude plugin uninstall`. Codex: `config.toml`'s `[mcp_servers.*]` and `[plugins."aisquare@…"]`, `codex mcp remove` and `codex plugin remove`. |
| `version_args`, `layout_version(binary)` | The arguments that print its version; `types.version_in` reads the output. And the version its install layout names, read off the filesystem with no process started (what `accounts` and the Accounts page show beside the binary; `None` for a layout that names none): Claude Code's native installer's `versions/<version>` target or its npm `package.json`, Codex's `releases/<version>-<target>` or its npm package; `types.package_version` reads an npm install's. |
| `upgrade_hint(binary)` | How the install at `binary` is brought to today's release, for a shell: a command, or the page that says how. `install_hint` for an agent whose installs stand in no other's way (Claude Code, Codex); opencode's names the older package to take out first. |
| `settings_name`, `capabilities.hooks` | The hooks file in that dir, and each event installed with its subcommand, timeout (seconds) and `matcher` (where the agent's hook format narrows an event, Codex's `PreToolUse`). `core.agents.install_hooks`/`remove_hooks` merge it, keeping every foreign entry. |
| `hook_entry(spec, command)` | The handler `install_hooks` writes for `spec`, running `command`, in the agent's own shape and its timeout in its own unit, with the `command` key the shared reader finds; an operator's longer `timeout` is kept. Claude Code and Codex: `types.command_entry`, `{"type": "command", "command": …, "timeout": <seconds>}`; Gemini CLI's would be milliseconds. |
| `hooks_off_setting`, `hooks_switch(home, settings, args)` | The setting that silences every hook, and whether the dir or the launch arguments set it: a `types.HooksSwitch` the adapter builds, its `setting` as the operator writes it and the `path` of the file that sets it (`None`: the launch arguments), which the doctor and Welcome read through `core.agents.hooks_switch`; `None` when nothing does. |
| `hook_trust` | Optional (`None`: it runs every hook its files hold, Claude Code): for an agent that runs a hook only once it is trusted (`capabilities.requires_hook_trust`), how it records that aisquare's own are, a `types.AgentHookTrust`: `record_trust(home, settings_path, settings, written)` makes its record of aisquare's trust exactly the handlers at `written` (each a `types.HookPlace`: the event, group and handler index `core.agents.install_hooks` wrote it at, never a handler picked by what its command reads like), taking back every record aisquare made for a handler not among them (`()` on `agents disconnect` and uninstall) and never writing over or taking back a record of the human's, or raises `types.HookTrustError` (the agent then asks); `trust_in_force(home, settings_path, settings)`, read-only, whether those handlers are still where and as it wrote them, each alone in its group, and trusted, which `integration_readiness` reads as `trusted`; and `trust_left(home)`, read-only, the records of aisquare's the agent's file still holds, a `types.HookTrustLeft` (`file`; `records`, each record as that file names it, which `agents disconnect --json` gives as `trust_left.records`, a key no agent's own word names: review r39 of #113, finding 3; and `record`, the agent's own name for one), which `agents disconnect` and uninstall name, in those terms, where they could not take them back (`core.agents.hook_trust_left`, `core.agents.hook_trust_left_note`; review r38 of #113, finding 3). `capabilities.requires_hook_trust` is set exactly where it is. Codex: `[hooks.state."<hooks.json>:<event>:<group>:<handler>"]` / `trusted_hash` in the home's `config.toml`, the hash Codex 0.164.0 and 0.166.0 give the hook (`codex_config.hook_hash`), keyed by each path Codex may find the file at, written as a hooks file is written, beside its own record of the tables it wrote (`codex_config.TRUST_RECORD`; SMOKE12 O3 and its reopen, seq 10437); its `record` is `[hooks.state] table`. |
| `plugin` | The aisquare plugin route, an `AgentPlugin`, or `None`: `supported()` (its hooks can run on this platform), `installed(config_dir)` (the user-scope install there), `repo_installs(config_dir)` and `repo_install_here(config_dir, cwd)` (project- and local-scope installs), each a `types.PluginInstall` the route builds from the agent's install record (its `config_dir`, the `version` it records or `None`, its `scope`, `user`, `project` or `local`, the `project` a repository install is enabled in, and `trusted`, whether the agent runs its hooks: Codex's not until `/hooks` trusts them), which `core.agents` reads to say whether the plugin covers a session's home or repository; `command(verb, config_dir)` (the agent's own `plugin <verb>` line to paste) and `stands_down_per_event` (its launcher stands down only for the events the hooks file runs). |
| `mcp_registration` | Optional (`None`: its install registers no server): how the agent's own CLI registers an MCP server at user scope and where its config says one is, an `AgentMcpRegistration` (`core/agent_adapters/mcp_servers.py`): `add_args(name, command)` and `remove_args(name)` (the arguments after its binary: Claude Code's `mcp add NAME --scope user COMMAND…`, Codex's `mcp add NAME -- COMMAND…`), and `registered(home, name, package)`, read-only, true for a server of that name or one that runs the package under another. `install.sh --with chrome-devtools` registers it with every agent the run sets up, and spells these commands and this survey in shell, because it runs before aisquare exists; `tests/test_install_script_functions.py` holds the two to each other. A third agent takes the extra by declaring it. |
| `hooks_file` | Optional (`None`: its hooks file is JSON, Claude Code's `settings.json` and Codex's `hooks.json`): for a hooks file of the agent's own format, a `types.AgentHooksFile` that `core.agents` reads and writes it through, by its `settings_name`: `read(text)`, the file's text as the one document the hook writers edit (its other settings as they are, `hooks` an object of each event's `{"matcher"?, "hooks": [handler]}` groups), and `write(text, settings)`, the file's new text from its current one, what it held beside its hooks, comments and order included, kept as it was; each raises `ValueError` for text it cannot read or keep, which the writers refuse as they refuse a JSON file that is not an object; and `take_back(path)`, what else of rlx's the home keeps taken back out as the hooks go (`core.agents.remove_hooks`: `agents disconnect`, uninstall), a file it cannot read or write left as it is. Kimi Code: its `config.toml`'s `[[hooks]]` tables, one handler each (`kimi_config.KimiHooksFile`), and its launch settings in `config.toml` and `tui.toml`, each marked rlx's where a launch wrote it (`kimi_config.LAUNCH_MARK`). |
| `home_mode` | Optional (`None`: a flag puts it in a mode that asks, Claude Code's `--permission-mode manual` and Codex's `--ask-for-approval on-request`): for an agent no flag puts there, a `types.AgentHomeMode` naming the home's setting a launch with no mode flag of its own runs in (Kimi Code's `default_permission_mode`, which its own `/yolo` writes). `looser(home, args)` is a `types.LooserMode` (the `setting` as its file spells it, its `path`, whether it is the home's own, `pinnable`, or a machine's policy, and the `asking` setting) where that would run the launch looser than asking, and `pin(home)` sets the home's own to asking, every spelling the agent reads it by taken out but one (Kimi Code camelizes its keys: `defaultPermissionMode` is `default_permission_mode`, the last in the file winning). `resume_note(home, args, session_id)` is the line a restart's receipt says when the agent brings back the mode a session last ran in rather than the one `args` ask for (Kimi Code's resume with no mode flag), the mode named where it can be read. A spawn, a switch and a restart ask it of the home the window starts in: set to asking in a slot rlx made, with a note, and refused in a home of the user's or under a machine's policy, naming the file and the setting. An `ask` intent never runs looser. |
| `decode_event(payload)` | The payload as an `AgentEvent` of one kind: `session_start`, `prompt`, `stop`, `session_end`, `interrupt`, `attention`, `tool_done`, `turn_failed`, `notification`; `None` for one AISquare ignores. Its `session_id` is the agent's own id for the session (`None`: the payload carries none), beside `cwd` and `transcript_path`; the rest is what the kind uses: `prompt`, and `handed` for one that came in by the agent's message door and not its keyboard (`AgentAdapter.message_door`: with no sender known it is not a person's), `source` (`startup|resume|clear|compact`) for `session_start`, and `at_rest` for a `compact` one that came while no turn ran, where the hook can say so (the session waits after it; any other goes on working), `reason` for `session_end`, `stop_hook_active` (the loop guard) and `permission_mode` (plan mode is no quiet point to compact at) for `stop`, `error`, `message` and `details` for `turn_failed`, and `lifts_at` where the provider says when its limit ends, `message` and `notification_type` for `attention` and `notification`, and `turn_id`, where the agent has one, by which a redelivered prompt or stop answers as it did the first time. Its `model` and `effort` are what the session runs with, wherever the agent records them: Claude Code's payloads carry both; Codex's carry no effort and its `Stop` no model, so its `prompt` and `stop` take them from the rollout's newest `turn_context` (`codex.turn_settings`, measured on 0.162.1). |
| `encode_reply(kind, reply)` | What the hook prints: context for `session_start`/`prompt`, a "keep going" decision for `stop`, `""` for nothing. |
| `model_args`, `resolve_model`, `native_args`, `native_choice`, `validate`, `effort_alias` | Model and reasoning effort: the flags, the configured choice, the native spelling (`native_args`: Codex's takes rlx's `--effort <level>`, a Claude Code binding's or a role's, as its `-c model_reasoning_effort`), what a native argv already chose. `native_choice(args)` is a `types.NativeChoice` the adapter builds: the `model` and `effort` the argv chooses, the last winning, and `effort_index`, where an effort AISquare validates was given (Claude Code's `--effort`, on AISquare's scale), `None` where the native CLI validates its own (Codex's `-c model_reasoning_effort`). `validate(model, effort)` raises `types.BadEffortError` (a `ValueError`; the adapter raises it, as does `services.agent_launch` for an empty `--effort`) for an effort the agent cannot take, which `aisquare launch` and `team` report as `bad_effort`. |
| `default_model(home)` | The model rlx starts the agent on where nothing names one, in place of its own default: the lowest rung, under a launch's own arguments, the spawn's pick, `[agents.models.<agent>]` and the user's last pick (`services.fleet`'s `default` source; `native_models.resolve_model`'s `default`). Kimi Code's is K3.1 Pro (`kimi-code/k3.1-pro`), where its own is its home's `default_model`. Asked again with the config dir the window runs under (`home`) once the account is chosen: `None` there for a model that home cannot run (Kimi Code refuses one its `config.toml` does not list), which the spawn then leaves out, saying so. `None` for an agent that starts on its own default (Claude Code, Codex). |
| `model_list` | An `AgentModelList`: the models the Accounts page offers as *One model for every agent* (`services.one_model`), or `None`, and the page has no row for the agent (opencode's, whose accounts each have models of their own). Its `offers(homes)` are `ModelOffer`s (`name`, `label`, `efforts`) read off the accounts' own folders, never by a request; `start` is what the page shows before anyone has chosen; `efforts(name, homes)` what a typed model takes; `asked(name, home)` the model a launch is given, `None` where the agent starts on it by itself; `can_ask(name, home)` is `False` only where the account's own list lacks it; `meets(name, runs, home)` and `later(model, than)`, whether it is a newer one that the same choice may mean, read what a session reports, and `wrote(transcript, since)` is that report: the model that wrote its newest reply since then, by the agent's own record alone (Claude Code's reply, the `turn_context` of a Codex turn that was answered, Kimi Code's `usage.record`; never a hook's word at a start, where Kimi Code names its home's default), `None` where it says none, which judges nothing; `whole(name, given)` is whether a launch given the model `given` asked for the part of `name` that no session reports (Claude Code's 1M window, `opus[1m]`), `True` where there is none; `refused(error, message)` tells a turn that failed for its model from any other failure; `shown(model, homes)` is how a person reads it. Claude Code's four names mean what its own version says, Codex keeps its list in `models_cache.json`, Kimi Code in its `config.toml`. |
| `model_flags`, `claims_model(model)`, `effort_levels` | Every spelling of its model option (Codex's `-m` beside `--model`), by which `harness.model_arg` reads the model a spawn names whichever agent it is for; where none names one, each agent's own reader (`native_choice`: Codex's `-c model=…`) is asked, and the one model they find is the spawn's. Whether a model name is the agent's own, by its families as much as its price table (Claude Code's ladders' families, `harness.model_family`; Codex's `gpt-*`, `o<digit>*`, `codex-*` and the catalog 0.164.0 bundles, `codex.BUNDLED_MODELS`), which `agent_adapters.model_owner` asks every agent: the one agent that claims a model a launch names keeps the launch on it (`services.agent_launch`'s `model` rung), and a model one agent claims is never another's remembered pick (`services.model_memory`). A Kimi model is Claude Code's (on a Kimi-backed slot) and Kimi Code CLI's alike, so it is no one's: `kimi_routing` places it (decision 105: Claude Code on an enabled Kimi-backed slot first, the beta agent only where named or where only its own slot is enabled, never an Anthropic or a Codex account). And the efforts it takes, lowest first, by its own names: what the Spawn dialog's Effort offers while it follows the agent, and what its pick keeps (Claude Code's `harness.EFFORT_SCALE` and `ultracode`; Codex's `minimal` to `ultra`). |
| `merged_args(under, over)` | A role's (or its binding's) arguments `under` less each option the agent takes once that the spawn's own `over` name, by its own reading (`types.without_options_named`): the spawn's win, and none is passed twice (Codex 0.164.0 does not start on `--model` given twice; each `-c` key is merged too). Claude Code's are left as they are, its model choice replacing the role's `--model` and `--effort` (`services.fleet`). The adapters read their own options as that does, through `types.option_occurrences(args, *options)`, which stops at the native `--` and yields each value as a `types.OptionValue` it builds: the option's `index`, its value's `value_index` (the same where both are one word), the `prefix` before the value in that word (`--opt=`, `-m` for `-mfoo`, `""` for a value of its own) and the `value`. |
| `permission_args(intent, role, native)`, `default_intent(role)` | A `types.PermissionArgs(args, notes, named, env)`: the flags for a `PermissionIntent` (below), less what the `native` arguments already settle, with `store_access` for its write scope, and what the spawn's receipt says of them; `ValueError` for one it cannot express. `env` is what the intent sets in the agent's environment where it has no flag for a part of it, which a fleet spawn carries into the window (Kimi Code's `read_only`: its only read-only flag is a Plan mode that waits for a person, so its `PreToolUse` hook reads `AISQUARE_KIMI_READ_ONLY` and refuses its file-writing tools). `default_intent(role)` is the intent a spawn runs the agent with where neither the role's settings nor the spawn names a permission, for an agent whose own is not every agent's (`PermissionIntent.for_role`): Kimi Code's Never Ask (`full:never`, a reviewer's `read_only:never`); `None` for that one. `named` is the agent's own name for the mode those flags run it in, for an agent whose permission is a mode of its own (Kimi Code's `Ask When Needed (--yolo)`): the Spawn dialog's Permission field then offers it the intents it takes, by those names, in place of Claude Code's modes (`None` for Claude Code and Codex). An agent with no reviewer of its own (`capabilities.approves_for_me` False) runs `auto` approvals as `ask` (`types.stepped_down`), so the built-in `workspace:auto` is not refused for every role, and the receipt and the Settings page's launch line say "<agent> has no reviewer of its own: workspace:auto runs as workspace:ask"; Claude Code's `auto` mode and Codex's `--approve-for-me` are reviewers. `fleet.roles.<role>.permission` and `--permission-mode WRITE:APPROVALS` reach every agent through it (`services.fleet.permission_flags`). |
| `held_back(folder, home)` | What `folder`'s project has of the agent's own settings that a launch on config dir `home` goes without, as nobody trusted the project (`accounts.trust`), each as a person knows it, for the receipt; `()` for an agent that asks its own question about a folder. opencode asks none and runs what a project's settings name: it reads them once a person said yes (`accounts.project_answers`, `opencode_trust`). |
| `store_access(write, store)` | The launch arguments that hold the aisquare store in `store` (`types.store_dir()`) read-only in a session sandboxed at `write`, all of it (`types.store_read_only(store)`), made first by `types.prepare_store` (the sandbox and the store (`core.launch_seal`)). `[]` without `sandboxes_tools` and for a scope run unsandboxed. |
| `sandbox_writes(args, cwd, home)` | What the sandbox of a session launched with `args` in `cwd` may write (a `types.SandboxWrites`: its `writable` roots, the `read_only` paths within them, its `workspace` and `temporary` roots; `root_of(path)` is the most specific root holding a path and `may_write(path)` whether a write there is allowed), read as the agent reads its settings: its config in `home`, the profile `args` select, then `args`, whatever chose the sandbox (`store_access`'s profile, a native flag or setting, the directories added). `None` only where the session runs unsandboxed. `services.store_broker.refuse_inside` refuses a launch whose sandbox may write an aisquare its hooks or broker run, or a directory inside one, from this answer alone; the conformance suite fails an agent with `sandboxes_tools` that answers `None` for a sandboxed scope. |
| `broker_access(args, store, inbox, *, protect=(), writable=())` | `args` with the launch's broker inbox the one writable path under `store` (and its `reports/`, handed in as one more `writable` path: where a sandboxed `asq exec` saves), `protect` (the launch inputs of every tree the launch touches, the other worktrees, the tmux sockets: `services.store_broker.launch_paths`) read-only and `writable` (the agent's own worktree, for a seat that writes its workspace; a manager's own state directory, the one its cycle names, whatever the seat: `services.store_broker.own_state_dir` decides it from the role, never the agent) writable, the rest of `store` read-only whatever `args` recorded, applied by every launch (`services.store_broker.start_for_launch`); `None` where `args` run no sandbox of `store_access`'s. An adapter with `sandboxes_tools` declares one, and the conformance suite fails one that does not. |
| `sandbox_mount_point(path)` | Whether `path`, an empty file at a path its sandbox holds read-only (`broker_access`'s `protect`), is the mount point the agent's sandbox made there on the disk for a command still running, by the agent's own record of it (Codex 0.180.0's registry: `codex_mounts`). A brokered call reads the checkout while that command runs, and such a file is no source file there (`services.store_broker.sandbox_mount_targets`); an empty file no one may write needs no record (bwrap's own, up to Codex 0.179.0). `False` for any file the agent cannot say it made, and for an agent that sandboxes nothing. |
| `fleet_args(role, label, mode, ...)` | A fleet spawn's flags from the role's native permission settings, then `label_args(label)`'s arguments. |
| `args_refusal(args, may_prompt, home=None)` | Why the agent would not start on one list of a fleet launch's (its binding's, its role's, the spawn's own), which `services.fleet` refuses naming the list before a window opens (Codex: a Claude Code flag it has no equivalent for, with why, `codex.FOREIGN_FLAGS`; an `--effort` with no level name; an `--add-dir` with no folder or two); `None` leaves them to the agent's own parser (Claude Code's always). `may_prompt`: a word after the options may be its prompt. `home`: the agent's home once the spawn's account is chosen, asked again there for what only it can say (a Codex `-p <name>` is a profile only where `<name>.config.toml` is in it). |
| `resume_args(native_id, transcript)` | The arguments that resume a session, put first: `fleet restart`, `fleet switch` and Restart resume the native id the first hook bound (Codex: `codex <options> resume <id> -- <continue line>`). |
| `fork_args(native_id, transcript)` | A `types.ForkArgs`: the arguments, put first as `resume_args` are, that start a NEW session carrying this one's conversation (a hand-off's Fork), and `mints_id`, whether the launch names the new session (Claude Code: `--resume <transcript> --fork-session`, beside the `--session-id` the fleet mints) or its first hook does (Codex: `fork <id>`, measured on 0.162.1: a new rollout and thread id, the source's turns carried; opencode, whose own fork stays in the source's folder: `--session <id>` and a flag of rlx's that names the account it is in, for `launch_line` to make a copy from). In the session's own config dir unless `resumes_across_homes`. `None` for an agent that cannot fork: the fork starts fresh with a hand-off prompt, and the receipt says so. |
| `copy_session(native_id, source=, target=, cwd=, binary=, env=)` | For an agent whose session has to be copied to go on in another config dir (opencode): the copy, a `types.SessionCopy` (`native_id`, `transcript`), made while the agent is still where it was, its turn ended; `ValueError` with the reason leaves it there. `None` for one that needs no copy. |
| `adoptable(args)` | The session a process runs, as its command line (`ps`'s words) names it, when the process is the agent's: its native id, or the transcript's path where the agent takes one; `None` for another program's process and for one of the agent's that names none (a fresh start, a resume picked at run time). `fleet adopt` (#290) refuses a conversation such a process still holds (two processes would write one conversation). Claude Code: a word running `claude` and a session flag of its `session_flags` with its value; Codex: `codex [options] resume [options] <id>`, `exec resume` too, past `value_options`. |
| `exit_command` | What `fleet stop` types to end the session so its `SessionEnd` runs. |
| `dismiss_key` | The one tmux key that closes a dialog of the agent's own with its least answer and leaves it at its prompt (every agent: `Escape`; never `Enter`). The automatic usage-limit hand-over presses it once where the screen shows anything but the empty prompt, and types `exit_command` once that prompt is back, as Remote's Switch with `dismiss_dialog` does; a screen the key does not bring back is killed as before. `services.teach_auto_mode` presses it at one question of Claude Code's, and in no other agent's window. |
| `queue_args(native_id, message)` | The arguments that queue a message for a RUNNING session's next turn (Codex: `queue --thread <id> --message <text>`), run with `home_env` set to the session's dir: what `fleet tell` does for a busy agent. `None` for none (a board note). |
| `message_door` | A `types.MessageDoor`, or `None`: `send(place, text, wait=)` hands a running session (a `types.DoorPlace`: `row_id`, `native_id`, `home`) a message through the agent's own process, and a `types.DoorAnswer` says in `took` `yes`, `no` (it never will have it: the board note carries it) or `maybe` (no second copy may follow), with `why`; `interrupt(place, wait=)` ends its turn and `compact(place, keep, wait=)` has it compacted, `keep` in its summary, each answered the same way; `waiting(place)` is what the session took and has not given its agent yet, for the one that goes on in its place (a `types.Waiting`: `kept` by the session for a launch of its own, or `lost` with this one), and `shut(place)` keeps every message out while that happens; `root()` is where it keeps one folder a session, for `rlx tidy`. With one, `fleet tell` to a waiting or a working agent, the manager's wake, upkeep's lines and the quiet compaction are handed over, never typed; `None` where they are typed or queued. |
| `key_spellings` | tmux key names the agent reads under another one, which the fleet UI's pane and Remote's key pad send instead (Codex: `S-Enter` → `C-j`, its newline). |
| `undo_key` | The tmux key that undoes the last edit in the agent's prompt, which the fleet UI's pane sends for ctrl+z (Claude Code: `C-_`); `None` where none was measured, and ctrl+z sends nothing. Never a key that carries `0x1a` (`core.keys.carries_suspend`), the byte that suspends the agent. |
| `follows_colours` | Whether the agent goes from light to dark, and back, with the colours its terminal says it has, while it runs: the fleet UI then names its theme's ground and text to tmux as the pane's (opencode). `False` leaves the pane as it is. |
| `screen` | How its screen is read, an `AgentScreen` (below, after the capabilities): its empty prompt, a turn running, its dialogs and prompts, and the readings derived from them; `None` for an agent whose screen is not read (`types.NO_SCREEN`). |
| `role_defaults(role, binary, args)` | The flags a role needs on this agent wherever it starts (Claude Code's ui-tester `--chrome`), less what `args` says. |
| `first_prompts_since(home, cwd, since, pane)` | The prompts the agent's sessions under `home` that began in `cwd` at or after `since` ran, as typed, from its own record of them, whether or not its hooks ran, as a `PromptRecord(prompts, own)`; what settles a first message no board session has spoken for (`services.fleet`, #295's W1a for an agent whose `SessionStart` comes with its first prompt, Codex's: `agent_adapters/codex_prompts.py`). `None` for an agent whose hooks always say it (Claude Code's `SessionStart` fires at rest, before its first prompt) or that keeps no such record. It runs for every listing while the message is `pending` or `unsent`, so it reads a bounded part of what it reads and keeps what it found against the file's size and modification time. `pane` (`core.process_table.PaneProcesses`) is the row's pane, asked only when there is a prompt to attribute: a record that is named for no process (Codex's rollouts) is the row's when the processes below the pane's pid hold it (`pane.held_below(folder)`), and `own` is `True` for what it kept so; `own=False` is a record that could not tell (`held_below` gave `None`), whose prompts the fleet takes a row for only when they are the message's own words (#24), the row's detail saying so. An agent that cannot tell its sessions apart declares `own=False`. |
| `tool_policy(role, binary, args, fleet, effort)` | How a launch carries the role's deny set and skill listing (`harness.denied_for`): Claude Code's one `--disallowedTools` token (the pattern-kill rules among it, PK1) and one `--settings` with the skill listing and rlx's kill guard hook (`core.kill_guard`), every deny in `args` folded in; or none, with a note (`harness.withheld_policy`), for an agent whose tools its permission decides (Codex, which has no seam for either). |
| `browser_tools(home)` | The browser the agent brings itself, as the doctor's browser-tools line names it (Codex's `browser_use` feature, bundled browser plugin and the Chrome DevTools MCP server its `mcp_registration` finds in `config.toml`); `None` where the doctor finds it another way. |
| `mcp_args`, `label_args`, `disable_native_teams`, `fleet_settings(home, args)`, `settings_layer(settings, file, home, env, cwd)` | The launch slots, each a `types.LaunchPart(args, env, settings, notes)`: what the agent takes on its command line, in its environment, and in its settings layer of this launch, and what the launch prints of it. AISquare's MCP server for this session; the fleet label in its UI (Claude Code's `--name`); what keeps its own sub-agent teams off; what a fleet window's agent launches with to keep a dialog of its own out of a pane the fleet types into, less what the operator's config layers set, an administrator's managed one included, of which a note says so (Codex's `notice.hide_rate_limit_model_nudge=true` and `check_for_update_on_startup=false`, its layers read once, in `codex_config.layers`), asked only in a fleet window (`agent_launch.fleet_settings`). A launch composes them (`agent_launch.compose`): their arguments in order, their environment into the agent's, and their settings, with those a fleet spawn's own slots handed its window (`agent_launch.carry_settings`, the label's and the teams'), merged table by table (`types.merged_settings`) and given by `settings_layer` as the session's one settings layer ABOVE the operator's, where a value their own user or project settings set loses to it: Claude Code's `--settings <file>`, Codex's `-c` pairs, an agent whose seams are settings files a file of the launch's own under the cache that its variable names, of a layer over every settings file of the operator's (Gemini CLI's system settings, `GEMINI_CLI_SYSTEM_SETTINGS_PATH`, not its system defaults, which are under them; the agent writes `file`). The slot runs with the launch's home, environment and directory: such a file stands in for the machine's own of its kind (Gemini CLI's `/etc/gemini-cli/settings.json`, or the one the variable names), which the adapter reads by them and carries in it, an administrator's value kept over AISquare's with a note that says so (`LaunchPart.notes`, which the launch prints). `None` for an agent with no layer, whose slots answer no settings. |
| `instruction_files(home, cwd)` | The instruction files a session of config dir `home` started in `cwd` loads, in the order it loads them: the config dir's, then the project's along `cwd`'s chain, each chosen as the agent chooses among a folder's files on disk, absolute; what a session's start leaves out of the context it injects, a preference such a file holds already. With `cwd` `None`, the config dir's alone, every one it may read there in its precedence (`capabilities.first_context_file_only`: only the first not blank is read), which `agents connect` imports and the doctor shows. Claude Code: its config dir's `CLAUDE.md`, then each folder's `CLAUDE.md`, `CLAUDE.local.md` and `.claude/CLAUDE.md` from `cwd` up to the root (main's rule). Codex, measured on 0.164.0: the first of `$CODEX_HOME`'s `AGENTS.override.md` and `AGENTS.md` that is not blank, then from the git root down to `cwd` (or `cwd` alone outside a repository) each folder's `AGENTS.override.md` where one is there, an empty one too, else its `AGENTS.md`; nothing above the root, never a `CLAUDE.md`. |
| `launch_line(argv, env, home)` | The agent's word on its whole launch, last, its first message on it: an `AgentStart`, the `argv` it is started with, the `folder` its process starts in (`None`: where the launch is) and the `notes` a person reads first, `env` changed in place; `argv` as it is for an agent whose every choice is a flag. opencode's main command takes no model and no permission, so its launch moves them into the one settings document it is given, with its plugin and its session's name, leaves the first message at its message door, for its plugin to send, and starts its window in an empty folder of rlx's, from which its plugin has the session work in the project. `ValueError` refuses the launch, saying why. |
| `unattended_env()` | Environment for every fleet window, whose session nobody may be watching and into which rlx types wakes and messages: it keeps out a prompt of the agent's own which would hold its pane and is no work's. Claude Code: `CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY=1` (its session-rating survey). Codex: none; its dialogs in a running pane are kept out by `fleet_settings`. |
| `account_move_env()` | Environment for every fleet window, whose session rlx may resume on another of the agent's accounts than it began on (`fleet switch`, the usage-limit hand-over, a restart onto another slot): what lets the agent go on in that same session, its id and transcript as they were, where it would stop to ask whose session it is. Claude Code: `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1` (its account prompt, 2.1.339 on, whose highlighted answer is Exit Claude Code). Codex: none; a thread is resumed only under the home it ran under. |
| `tools_only_args(server, command, args, env, *, inherit, home, cwd, launch_args)` | The arguments that leave the session no tool but those of the one MCP server `server` (run as `command` with `args` and `env`, keeping the session's own values of the variables `inherit` names), each allowed without asking, and no other MCP server loaded, the operator's own included: the captain's session, launched from config dir `home` in `cwd` with `launch_args`. `None` for an agent that cannot be confined so, which cannot be the captain; `ValueError` for a server its arguments cannot name. Claude Code: `--strict-mcp-config --mcp-config <the server> --tools "" --allowedTools mcp__<server>__*`, its servers inheriting the whole environment. Codex: `--disable` for each tool feature (`codex.TOOL_FEATURES`), `-c web_search="disabled"`, the server as `-c mcp_servers.<server>.*` with `env_vars` for `inherit` and `default_tools_approval_mode="approve"`, and `-c mcp_servers.<name>.enabled=false` for every other server the launch's config layers name (only those: on a name Codex does not have, it refuses its config), then `codex.TUI_TOOLS_SERVER` named with the server's command and switched off, which keeps the TUI's worktree tools out (0.162.1 and 0.164.0); measured on 0.162.1, the request then offers the server's tools, `request_user_input` (Plan mode only) and the MCP-resource readers. |
| `confined_args(commands, *, files, ask)`, `confined_reply(payload, commands, *, files)` | The arguments that leave the session its shell for `commands` alone (each a command's first words), the reading and writing of `files` alone, and no MCP server of the operator's, whatever the operator's own settings allow, for a session in which what is not allowed is refused, not asked: *Your week*'s agent (`services.share.maker`). The agent runs `ask` (`core.agents.held_command`: `aisquare hook held …`) before each tool call, which prints `confined_reply`: nothing for a call that may go on, else the agent's refusal (`agent_adapters.confined` reads the words). `None` from `confined_args` for an agent that cannot be held so, which is then not started for it. Claude Code: `--strict-mcp-config --tools Bash,Read,Write,Edit --allowedTools "Bash(<command>:*),Edit(//<file>)"` under `--permission-mode dontAsk`, and `ask` as a `PreToolUse` hook of its `--settings`, whose `deny` outranks every `permissions.allow` (2.1.347), with `includeGitInstructions` off, so that nothing of a repository around its folder is in what it is told. |
| `transcript_reader` | An `AgentTranscript` (`types.py`, the shapes and helpers in `agent_adapters/transcripts.py`), which Remote's needs-you scan and Transcript tab ask of the row's agent (`services.transcript.reader_of`), or `None`. Its `speaker` is how a page names the agent's turns (`* <speaker>`); `records(lines, ahead)` turns the `(offset, line)` pairs a backwards walk reads (`transcripts.lines_backwards`) into its records at those offsets, newest first, `None` for a line that is no record of its own, folding a record a later line completes into it (a tool call's result in a later `{"$patch": …}` line, Gemini CLI's), which the Transcript tab's pager reads (`services.transcript.read_page`); `ahead` is the lines after the walk's first, oldest first and read only as far as the reader asks (`transcripts.lines_forward`: the pager's are the newer pages'), where such a reader reads on for a later line of a record on this page, and nothing of it is yielded; `transcripts.one_per_line` is one whole record a line, Claude Code's and Codex's, which read nothing ahead; `tail_facts(file, size, budget, written)` reads the end of the transcript, backwards and within `budget` bytes (`transcripts.lines_backwards`), into a `TranscriptTail`: the calls still waiting for their result, the newest record's kind, the agent's last words, and `cut_at` for a walk that ran out inside the newest model response of a turn still running (Codex's: a rollout's `function_call` without its `function_call_output`, `turn_aborted`, `task_complete`, the response's `token_count` as its end); `page_lines(record, width)` renders one record as the page's lines (`transcripts.YOU`, `speaker_line`, `wrap`, `dim_note`, `question_lines`); `call_asks(tool)` says what a pending call waits on the human for (`question`, its questions in `input["questions"]` as `AskUserQuestion` holds them, `plan`, `subagent` or `tool`); `call_mark(tool)` what its prompt shows of it, to tell several pending calls apart on screen; `answer_keys(kind, options)` the quick answers of a `permission`, `question` or `plan` card on its dialog, each a `types.AnswerKey(label, keys)` the reader builds, the card's label and the tmux key names it sends (every key one of `remote_needs.NEEDS_ANSWER_KEYS`), which Remote's needs-you scan puts on the card (`services.remote_needs`); `reply_since(file, since)` the agent's words since the newest prompt of the human's, which the captain reads back (`""` an answer without words; `None` with no prompt, nothing of the agent's after it yet, or a prompt older than `since`). `usage(file, state)` is the session's token usage, a `types.UsageScan(delta, state, first_edit)`: what the transcript added since `state` (the last scan's own text, stored as it is; `None` from the start), its `delta` a `core.usage.Usage` (each model request's tokens once, by model as the agent's `price_table` names it and priced off it, the tool calls, the characters aisquare's hooks put in front of the model, every sign aisquare reached the session), its `first_edit` a `types.FirstEdit(edited, tokens, weighted, tool_calls)` (`as_dict()` as a usage row stores it); it reads only the complete lines appended since, a rewritten file from its start counting what is newer, and a second call with the state the first returned adds nothing; `None` for an agent whose transcript holds no token record, of which nothing is recorded. `ledger(file, since, until)` is the token ledger's counts of the transcript (`core.ledger.SessionLedger`: requests and their input split, the baseline, peak, mean and latest context, wakes and the no-action ones, the deltas and what they carried, compactions, tool calls), what `metrics ledger` prints for a session of that agent, counted by `core.ledger.Window` under one set of rules (#296's WS-0): Claude Code's is main's reader, moved (`claude_ledger.py`); Codex's reads its rollout's `token_usage_record` lines (fresh input is `input_tokens` less the cached and written), its calls by name, the deltas in its `developer` messages, a wake as the `user` message its Stop's continuation runs, and a `compacted` record as a compaction (`codex_ledger.py`). `context_tokens(file)` is the context now (the last request's input), which the quiet-point compaction weighs, and `compacted_since(file, since)` whether the transcript records a compaction since then (a `compact_boundary`, Codex's `compacted`), its acknowledgement where the compaction's `SessionStart` does not come at the compaction (Codex's comes with the next turn); both read the transcript's tail (`transcripts.latest_in_tail`, `ledger.recorded_since`), widened only while it does not reach what they ask for. `agent_adapters/usage_tally.py` keeps that state for a reader of one record a line (`Tally`: `read`, `request`, `tool`, `scan`). Claude Code's is main's `core.usage.scan`, moved (`claude_usage.py`); Codex's reads its rollout's `token_usage_record` lines, a response's model off its turn's `turn_context` (`codex_usage.py`). `conversations(home)` is each conversation the agent keeps under a config dir, its native id and transcript, by name (Claude Code's `projects/<folder>/<id>.jsonl`, Codex's `sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl`), `compressed(home)` each transcript it keeps there compressed, which no reader reads, by its plain path (Codex's `rollout-….jsonl.zst`, off by default; none of Claude Code's): `metrics stats` and `metrics backfill` say how many sessions are not counted for it, and `opening(file)` the folder it ran in and the first thing the human typed, from the first `transcripts.OPENING_LINES` lines (`transcripts.head_records`): what `fleet adopt` lists, looks a conversation up among and resumes it in (`services.adopt`, #290), on the account whose home holds it; `held_open(args)` says how the process run with `args` (any process's) holds the transcripts the agent writes open (`types.HoldsOpen`), a process being the agent's by what it runs (`types.process_executable`: its first word, or an npm shim's script under `node`) and never by a word in its arguments, each holding what it has open (measured with `lsof`), so a process of the agent's that names no session (`adoptable`) still holds the conversation it has open (`core.process_table`): `session`, for as long as its session lives, itself or as a `clients` process's client (Codex's TUI, with no subcommand or a prompt, `resume` and `fork`, `--remote <ADDR>` whatever else it is given, and its `agents` and `app-server proxy`, each measured connected to the daemon's socket; read up to the prompt and never into it, as `ps` loses quoting, a subcommand's name followed by what could be a prompt's words, past one of its own subcommands, or by one of them alone, reading as a prompt's, so `exec fix it` and `login status` are `session`); `alone`, the same but never a `clients` process's client, named only when it holds the conversation itself (Codex's that runs embedded, an option that runs it so before the prompt, `-c` (`--config`), `-p` (`--profile`), `--search`, `--no-daemon`, `--strict-config` or `--dangerously-bypass-hook-trust`, and no `--remote`, an `exec` or a `review`, and one that runs no thread of the daemon's: its own `app-server`, `exec-server`, `login` and every other subcommand, `execpolicy`, `tcp-tunnel` and `cloud-tasks` too; a subcommand only where nothing after it could be a prompt's and it is not the daemon's own, so `exec --json x` is `alone`, `login status` `session` and `app-server daemon stop -c x` `clients`); `clients`, for the clients it serves and on after they quit (each process of Codex's managed app-server daemon, `codex app-server … --managed-daemon` and `codex app-server daemon pid-update-loop`, run from `<CODEX_HOME>/packages/app-server-daemon/`, where a `codex` started with no arguments runs its thread; off that dir, by their words, those two and one of the daemon's own subcommands followed by options, `app-server daemon stop -c model=…`, read as a subcommand's own is, so a TUI whose prompt is one of the three reads as the daemon, a limit where the socket cannot say, as where it can it is asked all the same), which holds what it has open too (Codex resumes no thread its daemon has open), a client of it that runs named before it (a process of the agent's connected to its socket, `process_table.connected_to`, or where the socket cannot say a `session` one, of any home; never a fleet agent's) and it named only when it holds the conversation itself (its `pid-update-loop`, which holds nothing, never), a process table naming no thread a client shows, so a client of this home's daemon that shows another thread is named too, the same-home limit, and `server_note(run)` what that refusal says of it, `run` the argv that runs the agent on the conversation's account (`aisquare accounts run <slot>`), any command it names written with `shell_line.command_line` (Codex's: its background app-server, how long it keeps a thread after the last client quit, `codex app-server daemon stop` through `run`; `""` for an agent with none); `None`, none, or no process of the agent's (Claude Code's, whose session registry says who runs one). `background_work(file, since)` is the work the session's turns left running in the agent's own process, which an `/exit` would kill (ids, oldest first: Claude Code's background Bash, `Monitor`, background subagent or forked skill, main's `core.transcripts.background_running`; Codex's exec sessions still open, an `exec_command` answered `Process running with session ID <n>` with no `CommandExecution` completed for it since nor a `write_stdin` answered `Process exited`), leaving out what was started before `since` (the process that runs the agent now) and counting a shape it does not know until it ends; `activity_since(file, offset)` whether a turn began after byte `offset`, the transcript's length at a turn end, or is about to (Claude Code's: a prompt, a notice, a queued message taken or not yet taken, main's `core.transcripts.activity_since`; Codex's: a `task_started` or any `response_item`, never its `thread_settings_applied` or a background command's end at the idle prompt), a rewritten file counting as begun; `ended_turn(file)` which turn of the session's own agent is over and how (an `EndedTurn`: its `turn`, as the hooks name it, and `how`), for an agent that `orders_its_turns` and whose hooks do not say it (Kimi Code's `StopFailure` and `Interrupt`), `None` always for the others; the first two raise `OSError` for a file that cannot be read, and are what `[accounts] before_limit` reads before it moves an agent (`services.hooks`), which never moves one of an agent with no reader. `turns(file, state, day_of)` is `usage` cut into the transcript's turns, a `types.TurnsScan(turns, scan)`: each `types.TurnChunk(ended_at, usage)` the work between two of the human's prompts (not the agent's own context, a tool's result or a summary), cut too where `day_of(timestamp)` changes, a stretch with no request carried into the next, and `scan` the whole as `usage` reads the same bytes, its state the one `usage` takes; what the usage sweep records of a session no hook watched (`services.usage_stats`), which a Stop and a sweep read on from each other (Claude Code's main's `scan_turns`, moved; Codex's its rollout cut at each `user` message that is the human's, `agent_adapters.usage_tally.cut_turns` for a reader of one record a line); `None` where `usage` is. `facts(file, start)` is what the transcript says of who steered, for `aisquare outcomes` (#113's 092 row 10: `services.transcript_facts`, which keeps each file's facts and offset beside the agent whose reader read them, and reads a file again from its start under another): `(facts, offset)`, each a `types.TranscriptFact(at, kind, detail)` oldest first, its `kind` a `types.FactKind` (`FACT_PROMPT` with its `types.PromptClass` as `detail`, `FACT_CONTINUATION`, `FACT_INTERRUPT`, `FACT_DENIAL`, `FACT_EDIT` with the file it named), read from byte `start` and only its complete lines, the offset past the last of them or before a record whose fact a later line decides (no fact is found twice); the file is append-only, one record per line: an offset at or above `start` is read as an append, and a rewritten file is read from its start (the offset then below `start`, dropping what was found before), so a format the agent rewrites whole in place returns an offset below `start` each time; a file `related_files(file)` names adds its edits and denials alone; `((), start)` for a file it cannot read or an agent whose transcript says none. `related_files(file)` is the session's other files, which `services.transcript_facts` reads with its transcript, by listing a folder at most (Claude Code's subagents', `<session>/subagents/*.jsonl` by name, `claude_transcript.subagent_files`; `()` for Codex, whose subagent runs a thread and a rollout of its own); a recorded agent this install does not know is read by no reader. `parent_session(file)` is the native id of the session whose subagent wrote a transcript `conversations` lists, `None` for a session's own: the usage sweep reads such a file into that session's row, on from the state it keeps (`services.usage_stats`), so its tokens count once, under the session, as turns of an agent's, and it is never a session of its own, in the sweep or in `aisquare outcomes` (Codex's: a rollout whose `session_meta` says `source` `{"subagent": …}`, its `parent_thread_id`, read off its first 16 KB: 0.166.0's `--approve-for-me` reviewer, `thread_source` `guardian_review`, SMOKE12 F2; `None` for Claude Code, whose subagents' files `conversations` never lists). Claude Code's is main's scan, moved (`claude_transcript.read_fact_lines`: a prompt by `claude_usage._is_prompt`, a `Stop hook feedback:` entry, `[Request interrupted by user]`, a tool result refused, an `Edit`, `Write`, `MultiEdit` or `NotebookEdit` call); Codex's reads its rollout (`codex_transcript._rollout_facts`): a `user` message of the human's, a Stop hook's `<hook_prompt hook_run_id="stop:…">`, a `turn_aborted` `interrupted`, a call answered `aborted by user` that only its approval could hold (an `apply_patch`, a command asking to leave the sandbox, in a function call's JSON arguments or in a code-mode `exec` script, 0.166.0's every call on GPT-6.1-Sol, whose objects ask so or whose one tool is the patch tool, read outside its strings: its turn's abort is no interrupt besides), and each file a completed `FileChange` names. `who_typed(file, said, at, size)` is a `transcripts.Prompted(by_a_person, opened_a_turn)` of a prompt that no write of aisquare's accounts for, whose hook ran at `at` when the file was `size` bytes long and whose words `said` knows: whether a person typed it or the agent's own schedule or another session did, which a prompt hook is not told (MM1), and whether it began a turn or a running one took it in; read when it matters, a little around that place (`transcripts.asked_at`). Claude Code's by its record's `turnOrigin`, `None` (cannot be told) where the file cannot be read; opencode's by the `metadata` of its journal's `queued` record, which a person's own has not, `None` in the same way; Kimi Code's by its journal's `origin.kind`, only a schedule's no person's; `Prompted(True)` for an agent that writes nothing of it (Codex). The sweep lists a home's sessions by `conversations` and counts each under the repository its `opening` names. Claude Code's reads its session JSONL (`claude_transcript.py`, its reply main's `core.transcripts.last_reply`), Codex's its rollout (`codex_transcript.py`, its reply the assistant `message` records after the newest `user` one that is not its own context), Kimi Code's its session's wire journal, `sessions/<wd>/session_<id>/agents/main/wire.jsonl`, with its subagents' `agents/agent-<n>/wire.jsonl` as `related_files` (`kimi_transcript.py`, its tokens `kimi_usage.py`: each `usage.record` once, under the model its turns' ends showed the name to stand for; a dialog pending from its `interaction.request` until its `interaction.resolved`). |
| `price_table` | A `types.PriceTable(as_of, source, prices, canonical)`, or `None`: the list price of each model its sessions run, USD per million tokens (`core.pricing.Price`: input, output, `cache_read` and `cache_write` as multiples of input, and a long prompt's rates over `long_prompt_over`), dated and sourced, keyed by `canonical`'s spelling of a model id (every key its own); `price_for(model)`, `cost_usd(model, tokens, prompt=)` and `weighted_tokens(model, tokens, prompt=)` price one request (`core.pricing.cost_at`, `weighted_at`). `included` (`included_note(model)`) is what the cost of a model a plan includes rather than prices reads, `None` for every other: Claude Code's says `included in the Kimi plan` for a Kimi model (a Kimi-backed slot's, `claude_kimi.INCLUDED`, its source and date there), which is never priced, by its table or any other (`core.pricing.included_in_plan`). `own_list` (`list_of(model, label)`) names the list a model is priced off when it is not the table's own, so a summary cites it: Claude Code's prices an Amazon Ergo profile at Bedrock's list (`core.pricing.ergo_list`), never as Anthropic's. A model it lacks is unpriced, never priced like a neighbour, and so is a request that wrote to the cache at a row with no `cache_write` (`None`: the source lists none). The figure is the API's list price whatever the login pays with. Claude Code: Anthropic's table, `core.pricing.PRICES` by reference. Codex: OpenAI's Standard tier, read 2026-12-12 off developers.openai.com/api/docs/pricing (`codex.PRICES`: the gpt-6, gpt-6.1, gpt-6.2, gpt-6.3 and gpt-5.6 rows with their 30-minute cache write, 1.25x input; gpt-5.5, gpt-5.4 and gpt-5.3-codex with none; the long rates over 272K input tokens). Kimi Code: no row, every Kimi model `included in the Kimi plan` by the Kimi slots' note, date and source (`kimi.PRICE_TABLE`, `claude_kimi.canonical_model` its spelling). `None`: every model of the agent is unpriced and reported apart. `reports(name)`, for an agent whose sessions say what each request cost, is whether `name` is a model as they write it, opencode's `provider/model`: its table lists none, its reader prices each request by its record, and a summary cites that agent for it (`services.metrics.price_lists_with_cost`) |
| `accounts` | Numbered login slots, an `AgentAccounts` (`types.py`), or `None`: the home's variables (`home_env`, `extra_env` each set to the slot's scratch dir, `home_paths` each to a file or folder in the slot's home, `plain_vars` where a launch keeps the shell's own) and the slots' directory name (`dir_name`), the plain slot's number and name (`plain_slot`, `plain_label`; the number is negative for a new agent, as Claude Code's is 1, Codex's 0 and the managed ladder runs from 2, and `--account -2` names it as `--account 3` names slot 3) and home (`plain_home(home, plain)`), `plain_runs` (rlx starts agents on that home, so it is an account once rlx took it on; `False` for opencode, whose plain home is the person's alone: the Accounts page names it and offers an account of rlx's own) with `plain_in_use(home, plain)` (whether the person uses that home at all, by a file its use alone makes), `install_command`, `noun` (what prose calls one of its accounts: a `Claude` account, a `Codex` one), `network_usage` (its `usage` leaves the machine; a local reading is as fresh as the slot's last session, and a listing says how old it is), `legacy_slots` (Claude Code's alone: its slots predate every other agent's, so their arrangement is the store's own `claude_account` table and project key, its plain slot is listed before its home exists, and the listings, `accounts --json` and the doctor's `claude-*` rows name them as they always did; `False` for a new agent, whose slots are keyed by its id), `sign_out` (how a plain home is signed out, as a refusal to remove it says), `shares_settings` (`[accounts] share_settings` links a managed slot's settings to the plain home's: Claude Code's `settings.json`), `share_parts` (what its accounts can share, `[accounts] share` and `accounts share`: a tuple of `SharePart(name, entry, is_dir, how, experimental)`, `name` what the operator writes, `entry` its place in the agent's config dir (`config_dir(slot_dir)`) and `is_dir` whether it is a folder (made empty in the plain home when it has none) or a file (refused when the plain home has none), `how` `"link"` (each managed slot's entry becomes a link to the plain home's, its own kept beside it) or `"merge"` (the slots' own copies merged into one place the first time it is turned on, and `memory` hands it to every launch); `()` shares nothing; Claude Code's are memory, skills, agents, commands, `claude_md` and plugins, Codex's `agents_md` and `skills`, a new agent's whatever its config dir holds, linked by the code every agent's use) and `memory` (a `SharedMemory` for an agent with a `merge` part, else `None`: `root_name` the folder under the aisquare home that keeps the shared copies, `override` the operator's own way of setting it that wins, in the stand-down line's words, `key(cwd)` what the agent files a folder's memory under, `projects(account)` the memory directories a slot holds by key, `apply(args, operator_args, directory)` the launch's arguments with the agent's memory pointed at `directory` (merged into what they already set) or `None` when the operator's line sets it, and `warnings(account)` what is wrong with a slot's memory, for the doctor), `keychain_login` (its login is a macOS Keychain item, Claude Code's, which no pane of a fleet tmux server started from an SSH login can read, as every such pane is in that login's security session: an SSH login starts no server for it, and it is opened in no server an SSH login started, from SSH or at the Mac; `False` for an agent whose login is a file in its home, Codex's `auth.json`: it starts the server from SSH, which is marked so), `plan_units` (capacity units per plan as `subscription` names it, lower case, which the balanced account pick weighs, `services.claude_accounts.balanced_pick`: Claude Code's `max 20x` four, `max 5x` one, `pro` a fifth; a plan it does not name one unit; empty for an agent whose plans are not weighed, Codex's), `reserves_for_person` (that pick keeps 20% of the week of the account the person uses for their own sessions, the status line's, else the agent's first: Claude Code's; `False` for an agent whose accounts are all the fleet's, Codex's), `keychain_item(account)` (asked only of a `keychain_login` agent: the service name of the Keychain item a slot's login is in, as the agent names it, Claude Code's `core.claude_accounts.keychain_service`; it keys the slot's `usage-login:` row, in which a process that can read the item says the login it holds (`core.claude_accounts.item_login`: by `login_fingerprint`, Claude Code's token and its expiry), and from which a process whose Keychain is locked, an SSH login's, serves the Mac's readings, a locked read being a `LoginUnreadable` whose `problem` is `"locked"`; `accounts remove` drops the row; `None` for an agent that names no item, Codex's: no row, its readings served by its fingerprint as a file login's are), `refresh_args()` (the arguments to its binary that renew a slot's stale token quietly and wait, run headless in the slot when a usage read finds the token expired or refused, whether the read is a request (`network_usage`) or off its home: the refresh is claimed for the login the stale reading belongs to, Claude Code's token or another agent's `login_fingerprint`, so a slot with no fingerprint (`None`, or a store that would not say) runs none; the row reads `token_refreshing`, its reason and fix naming the agent, the login is read again, one retry follows a minute later (`refresh_retry_at`) and only then is a log-in asked for; Claude Code's `mcp get` of a server no one can have; `()` for an agent that declares none, Codex's, which renews its own `auth.json`), `launched_account(env, accounts)` (the slot a launch with `env` runs on: its home, `core.claude_accounts.account_in_home`; Claude Code's by the `.claude.json` it reads), `sign_in_args` (the agent's own sign-in command run in a slot, Codex's `login --device-auth`: a URL and a one-time code entered on any device, no localhost callback, so it works over SSH; `()` for an agent that signs in from its own TUI, Claude Code's and Gemini CLI's: a sign-in window starts the binary in the slot with nothing after it, the human signs in there and leaves it with its `exit_command`, and the window waits for `login_fingerprint` to change), `sign_in_steps` (what the human does in that sign-in, as `accounts add` and the sign-in pane say it: Codex's `open the URL it prints, on any device, and enter the code it shows`; `""` for a TUI's), `browser_sign_in_args()` and `browser_sign_in_hint` (its sign-in through a browser on this machine where `sign_in_args` needs none, Codex's `login`, which `accounts add --browser` runs, and what a sign-in that ended with no login says before naming it: where Codex's device-code sign-in is turned on; `()` and `""` for an agent with one sign-in, Claude Code's, for which `--browser` is refused), `sign_ins` and `sign_in_for(name, account)` (the ways to sign in a person chooses from, each a `SignIn(name, label, args, steps)`: opencode's account and the providers' keys, which `accounts add --provider` and the Accounts page's second menu name; the way a slot was signed in, for a *Log in* on it; `()` and `None` for an agent with one), `regions` and `prepare_slot(home, region)` (the regions its sign-in can be pointed at, as `accounts add --region` names them, the first a new slot's unless told, and what readies a new slot's home before its first sign-in: Kimi Code's writes the region marker its `kimi login` reads; `()` and nothing for an agent whose one sign-in serves everywhere, for which `--region` is refused), `by_hand(home, folder, argv, env)` (what a person or rlx starts on an account outside a launch, `accounts run`, a sign-in and its renewal: an `AgentStart` as `launch_line`'s, which also says the folder it `works_in` where that is another than it starts in; opencode's is started as its launches are and holds a project's own code back as they do, with `ValueError` for what cannot be had so; `AgentStart(argv)` for an agent that starts where the person is and asks its own question), `opt_in` (an automatic pick, a hand-over crossing onto it among them, takes an account of it only once the owner opted it in, with `accounts enable` or by naming it the machine's default: `core.claude_accounts.needs_opt_in`, the marker field a Kimi-backed slot's; Kimi Code's, decision 100; a flag and a role binding run it all the same; nor is such an agent offered where it is neither installed nor has a slot, `core.claude_accounts.offered_agents`, decision 103, but in *Add account* while its box in Settings is ticked, `core.claude_accounts.agents_to_add`), `limits_from_errors` (an account whose usage cannot be read now, with no limit mark in force, still has room in a pick, as a Kimi-backed slot has: Kimi Code's, whose idle slot reads `token_expired` until its next session renews the token), `profile` (a `SlotProfile`, what rlx keeps in a slot to say who is signed in when the agent's login names nobody, Kimi Code's `/me` name and plan tier, for display alone, decision 104: `files` (deleted with the slot, never kept in its retired folder), `refresh(account, now=, fetch=, force=)` (asks again when it is missing, old or another login's, or `force`: a sign-in that landed runs it, and `rlx accounts workspace` after the person switched), `workspace(account)` (the workspace its login is on, for display: Kimi Code's personal one or a Kimi Business one), `refused(account, ref=)` (a `PlanRefusal`: the login's plan or workspace has none of the agent, with the fix; such a slot is out of every automatic choice) and `note_turn(account, failure, now=)` (how a turn ended, from the agent's hooks by the home they name: the service's refusal of the plan is kept, a turn that ends clears it); its name keys no usage wait but by its digest and retargets no role binding; `None` for an agent whose login file names its person, Claude Code's and Codex's), `identity`, `signed_in(account, fresh=)`, `subscription`, `pays_per_use(account)` (paid for by use: its reading is what it cost, read off this machine each time and never cached; an Amazon Ergo slot's, an opencode one's on a provider's key), `token_state` (`ok`, `expired`, `missing`, or `unreadable` when the store its login is kept in would not say), `usage(account, now=, fetch=, fresh=)` (`fresh` reads the login again, as `signed_in`'s does, after the agent's quiet refresh of a stale token (`refresh_args`); a `ClaudeUsage` of the windows its plan has, shortest first, each a `models.UsageWindow(name, minutes, used_percent, resets_at)`: Claude Code's five-hour `session` and seven-day `week`, Codex's primary and secondary by length, an agent of daily per-model quotas one a model; `session_percent` and `week_percent` are views of the two so named; the Accounts page and `accounts usage` show those two in their columns, and a reading with a window of another name every window by its name under the row (`ClaudeUsage.own_windows`); the headroom pick, the sidebar's `#slot·%`, the info line, the account picker, those listings (`limits`) and the JSON (`limiting`) go by the window that limits, `ClaudeUsage.limiting`, the pick and the sidebar skipping a reading whose shortest window went unread; a plan without a five-hour window, a Claude Max plan with a weekly limit alone or a Codex business plan, has its week alone (`ClaudeUsage.weekly_only`), is ranked, counted and shown by it, and its session cell reads `no 5h limit`), `limit_from_transcript`, `failed_turn`; `login_fingerprint(account)`, a digest of the login stored in a slot (never a token), which a *Log in* over a login still on disk waits to see change, and which keys an agent of `network_usage`'s readings in the five-minute usage cache (each sample keeps every window, and `doctor --live` has a headroom row for it), `None` with none stored, raising `LoginUnreadable` when the store would not say (its `problem` the Keychain's kind of it: `"locked"` takes the row's login); and `trust`, a `FolderTrust`, or `None` for an agent that asks nothing per folder: `file_name` (the file in a home that holds it), `scope(base)` (the folder and the key a yes there records, from `core.claude_sharing.trust_scope`, in the agent's own rules: its `covering` entries in the order it reads them), `read(account)` (`{key: trusted}`; `False` is a no that no share overrides; `SharingError`, or `NotStartedYet` with nothing to add to yet) and `grant(account, *keys)` (a yes for each, nothing else in the file changed). `types.trusted_by(records, scope)` is the entry that decides. `share_for_launch`, `accounts trust` and `--sync` copy trust only between accounts of one agent. And `project_answers`, a `ProjectAnswers`, or `None` for an agent that asks about a project's own code itself: rlx asks for one that does not, once a project, whichever button starts the agent, and keeps a person's answer in each account (`services.project_trust`, which takes none from an agent), each asked of a `TrustScope`, the folder it works in: `brings(scope)` (each `ProjectPart`: its `name`, `what` it is, and whether it `runs` with the agent), `said(scope, home)` (the answer an account holds, `None` for none), `allow(account, scope)` (a yes, for all `brings` names there), `copy(other, account, key)` (another account's yes as it was given, never over a no), `refuse(account, key)` (a no) and `forget(account, key)` (it is taken back in Settings). And `config_dir(slot_dir)`: the config dir the agent reads in a home its `home_env` names, where a slot's sign-in connects aisquare (`core.claude_accounts.agent_config_dir`) and the uninstall plan finds its hooks: the slot itself for Claude Code and Codex, `<slot>/.gemini` for Gemini CLI. And `transcript_roots(config_dir)`: the folders under a config dir that hold its sessions' transcripts, every one its reader's `conversations` lists there among them (Claude Code's `projects`, Codex's `sessions`; `()` for none): how a transcript's path names the slot it ran on, which the usage sweep and a Stop's first record ask (`services.usage_stats`). |
| `telemetry_args(endpoint, keep_out=)`, `telemetry_reader` | Its OpenTelemetry exporter, with `native_telemetry`, and how the per-launch receiver (started with `--agent <id>`) reads it, a `types.TelemetryReader`: `operator_configured(home, args, cwd)` (an exporter of the operator's own in a config layer of the launch, which is kept and AISquare's tracing is off), `tool_shell_excludes(home, args, cwd)` (the patterns its config keeps out of its tools' shells, which the receiver's header joins; `None` where an override of the operator's own would hand it to every tool), `tool_shell_policy` (how a note names that setting), and `decode(attributes, event)` (what of one log record is kept: model, provider, tokens, timings, `event.name`; never a prompt or a header). Codex's is `codex_config.CodexTelemetry`, its config layers read there. The receiver's `Authorization` is never an argument: it reaches the agent in `OTEL_EXPORTER_OTLP_LOGS_HEADERS`, and `keep_out` (the variable, with the operator's own patterns) is what the agent keeps out of its tools' shells (Codex: `shell_environment_policy.exclude`). |
| `system_prompt_args(block, text, args, home, *, cwd)` | The launch arguments that add a persona's briefing (`text`, which the file `block` holds) to the agent's system prompt beside its own, for a launch with `args` from config dir `home` in `cwd`; `None` where `args` already set that seam or the agent has none, and the session-start hook alone briefs the persona. Claude Code: `--append-system-prompt-file <block>`. Codex: `-c developer_instructions=…`, the operator's own value from its config layers first, then a blank line and `text`, as the `-c` replaces theirs (measured on 0.162.1). |
| `skill_dirs(home, repo)` | Where a session of config dir `home` reads skills (`<name>/SKILL.md` folders), as a `types.SkillDirs`: `user` dirs, and `project` dirs in `repo` (`()` outside one), absolute and in the agent's order. The first of each is where `persona export --skill` writes, and `persona import --list` reads them all. Claude Code: `<home>/skills` and `<repo>/.claude/skills`. Codex: `~/.agents/skills` (read under every Codex home, so one export reaches every account) and `$CODEX_HOME/skills`, then `<repo>/.agents/skills` and `<repo>/.codex/skills` (measured on 0.162.1). |
| `headless_call(schema, out, model, *, home, cwd, version=None)`, `headless_answer(stdout, out)` | One headless turn whose answer is JSON the schema in the file `schema` describes (`persona import --engine manager`), the instructions and source on stdin, run in the manager account's environment from config dir `home` in `cwd`: it keeps no session, runs no tool and no MCP server (the source is untrusted; `ValueError` where they cannot be switched off), its hooks are off where an argument can say so, and `model` is pinned when given. The arguments go through `launch_line` as any launch's do, which may move them elsewhere (opencode's schema and refusals into its settings). `headless_answer` reads the answer from its stdout or from `out`, `None` when there is none. `None` from `headless_call`: no such call, and the engine ladder goes on. Claude Code: `-p --tools "" --max-turns 1 --output-format json --json-schema <text> --no-session-persistence --settings {} --strict-mcp-config`, its envelope's `structured_output`. Codex: `exec --ephemeral --skip-git-repo-check --sandbox read-only --disable hooks` (`-c features.hooks=false` for a Codex before 0.130.0, or one whose `version` is not known) with `tools_only_args`' tool switches and its layers' MCP servers off, then `--output-schema <schema> -o <out> [-m model] -`, the JSON in `out` (measured on 0.162.1: a manager slot's trusted hooks fire under `exec` without `features.hooks=false`). |

`AgentCapabilities` holds the rest as flags, each documented in `types.py` with the
service that reads it: `pid_env` (the variable that hands a hook the agent's own pid,
Claude Code's `CLAUDE_PID`) or `tool_shell_env` (the variable the agent sets in its
tools' shells and never in its own hooks, Codex's `CODEX_THREAD_ID`, with `tool_shell_vars` the rest it sets there, stripped from every tmux client too; `tool_child_secrets` the credentials it hands to every command it runs, which `aisquare launch` leaves out of its environment) — how a fleet row
tells its agent's own process from a nested child, across a `/clear` or a `/resume` —
`process_env` (the variable the agent sets in every process it starts, its hooks included,
Claude Code's `CLAUDECODE`; `None` for Codex, which sets none of its own there: a tell or a
spawn sent where it is set is the agent's, `core.prompt_origin.origin_sender`, as one sent
from a `tool_shell_env` shell is; stripped from every tmux client with `pid_env` and the
tool-shell variables, `core.spawn.agent_identity_env_vars`, so no window of a server started
inside the agent inherits it),
`assigns_session_id` (AISquare names the session at launch) with its `session_flags`, a
`SessionFlags` in the agent's own spelling (Claude Code's: `names` is `--session-id`, which
takes the id a fresh start or a fork is handed, `minted(id)` those two arguments; `resumes`
`--resume`/`-r`, `continues` `--continue`/`-c` and `forks` `--fork-session`, which the
session planner reads as a choice the caller made and a fleet row's recorded arguments go
without), `launch_inputs` (above),
`requires_hook_trust`, `hook_names_home`, `strict_hooks_file`, `hooks_before_launch` (its
hooks reach it from its home alone, Codex's: a fleet spawn, restart or switch installs them,
trusted, into a slot aisquare made, and refuses a home the user owns where they are not
(never connected, or since `agents disconnect`), before anything is stopped; without it a launch writes nothing in its home, Claude Code's),
`stop_reason_as_prompt`,
`session_end_closes_turn` (its `SessionEnd` closes the newest open turn, Codex's, which fires
no `Stop` for a failed turn; without it, Claude Code's, a turn with no `Stop` stays open, as
the store's rule and 0.9.2 keep an interrupted one),
`clamped_hook_events` (the hook events whose timeout the agent clamps at its spec's own value,
Codex's `SessionEnd` and `Interrupt` at 3 s: a reconnect writes the spec's there; without it,
Claude Code's, an operator's longer session end is kept),
`limits_in_transcript` (no turn-failed event: the accounts slot's `limit_from_transcript` and `failed_turn` read it), `ambient_first_run`,
`reads_pane_readiness` (`fleet tell` may type into a pane that looks idle),
`one_press_exits` (the keys, as the agent is sent them past `key_spellings`, that end it with
one press at its empty prompt (its screen's `at_empty_prompt`): Codex's `C-c` and `C-d`; Remote's `send-keys` refuses one
unconfirmed, 409 `one_press_exit`, while the screen shows that prompt or cannot say, as it
refuses every agent a second within 3 s; empty for an agent that asks for a second press,
Claude Code's; each must be a key the pad reaches the agent as),
`starts_at_its_prompt` (its `SessionStart` fires once it is at rest at its prompt,
Claude Code's), `resumes_at_its_prompt` (only a resumed session's `SessionStart` does, a new
one's coming with its first prompt: Kimi Code's), `launches_trusted` (every launch of ours tells it the folder is trusted, so Welcome names no trust question and waits on none: Kimi Code's), `orders_its_turns` (its hooks number its turns and may land out of order: a `tool_done` or an `attention` of a turn already over changes no state, so a `PermissionResult` landing after its turn's `Stop` never leaves the row working; only the session's own agent's turns, by hooks that say so, `AgentEvent.own_turn`, since its subagents number theirs afresh; Kimi Code's), `command_prefixes` (the characters that make a typed line one of its own commands, whose picker the fleet cannot see: no line opening with one, past blanks and unseen characters, is typed into it by any path, refused plainly in `delivery.paste`, the one step every typed message takes; Kimi Code's `/` and `!`; reading its screen does not lift it, since a typed `/auto` is unsafe whatever the screen shows: decision 110), `takes_a_quick_enter` (a typed line's Enter comes 0.1 s after its text is
in the box, as 0.9.2 typed Claude Code's; without it 0.2 s, since Codex reads keys arriving in
one burst as a paste), `resumes_across_homes`, `resume_keeps_system_prompt` (a
resumed session keeps the system prompt `system_prompt_args` gave its first launch and
ignores a new one, Codex's: a restart's receipt says a persona changed since reaches it
through the briefing alone), `exports_home_env`, `own_doctor_check` (the doctor has a dedicated check for it, Claude Code's, which Welcome's step 2 probes it with too; the per-adapter row and the generic probe skip it), `experimental` (an `experimental.AgentSwitch`, `[experimental] <key>` in config.toml, for an agent offered only once its owner turned it on, opencode's; `None` for one always offered), `least_version` (the oldest release of it rlx drives, Kimi Code's 2.9.0: an older one installed is the doctor's `<agent>-version` warning and a line on Welcome's step 2, `types.older_than_least`, its version asked with a passing folder for each variable in `version_folders`, whose folders its binary makes when asked; none for Claude Code and Codex), `runs_others_models` (it runs other agents' models too, and its `claims_model` gives way to theirs and to the default agent a user set: opencode's `provider/model`), `refuses_older` (no spawn, launch or sign-in starts an older one, `core.agents.too_old`: opencode's, whose version 1 is another program under the same name; Kimi Code's is only warned about), `wsl_on_windows` (on Windows it is started inside WSL2 alone, the same gate: opencode), `before_starting` (what a person should know before they start one, beside the Spawn dialog's account: opencode has no sandbox), `model_ladders`,
`model_proxy` (its traffic goes through the explainability proxy, the lane the doctor and
Remote's card judge it by; with `native_telemetry` instead, the card judges its own
telemetry's lane, and with neither it reads untraced), `usage_shared` (its usage is in the
opt-in anonymous usage share, whose consent names Claude Code's alone; an agent without is
counted locally and left out of every shared batch), `remote_control` (it can be started so
that another client continues the session, titled: Claude Code's `--remote-control`, #289; a
launch that asks of an agent without says so and starts it as it was), `positional_prompt` (its first
message on its command line, after `--`) or `prompt_flag` (behind an option of its own, `<flag>=<prompt>`, where its positional argument is something else; `prompt_on_line` is either of the two), `binding_args_first` (a launch keeps 0.9.2's argument
order: the binding's, the role's, the persona's, the line's, the session id last, AISquare's own
flags in front of a literal `--`; otherwise AISquare's lead), `skill_command` (what its user types
to run an exported skill, `{name}` its name: Claude Code's `/{name}`, which `persona export` says),
`compact` (a `CompactCommand(line, instructions)`:
the command that compacts the session at its idle prompt, which the quiet-point compaction types, bare
where text after it would run as a prompt; its acknowledgement is the compaction's `SessionStart`
where that comes at rest, else the transcript's record of it),
`first_context_file_only`, `approves_for_me` (a reviewer of its own decides `auto` approvals; without one `auto` runs as `ask`), `sandbox_permissions`,
`sandboxes_tools` (its tools run in an OS sandbox, which `store_access` must open to
the store), `redraws_while_asking` (its UI redraws while it waits on the human, so an
attention row holds until a hook moves it or its screen's `working_on_screen` reads a turn running),
`hookless_through` (the last aisquare release that writes
none of its hooks, Codex's 0.8.2: an upgrade or move back to it leaves them and says so),
`legacy_fleet_args`, `value_options` (its options that take a value; one that is also a short
option of `aisquare launch`'s, Codex's `-a`, is named in launch's refusal of a value that is
none of launch's), `switch_options`.

Its screen is read through one optional reader, `screen`, an `AgentScreen` (`types.py`): twenty-three parts, each optional, and three readings derived from them where the agent declares nothing more of its own, `AgentScreen.ready` (a typed line lands as a prompt: `ready_on_screen`, else its empty prompt with no turn running on it), `AgentScreen.drawn` (its prompt drawn, busy or not: `prompt_on_screen`, else its empty prompt) and `AgentScreen.modal` (what a line must not go into: `modal_on_screen`, else `dialog_on_screen`'s words, else `screen_prompt`'s question). An adapter with no screen (`screen = None`) reads as `types.NO_SCREEN`, never at its prompt and never ready (`types.screen_of`): the third agent of the suite runs so. Remote reads its empty prompt by `idle_on_screen` and `idle_prompt_mark` alone (`AgentScreen.reads_empty_prompt`, `at_empty_prompt`), never by `ready_on_screen`. The parts: `idle_prompt_mark` (what the last line of the screen starts with at an empty prompt,
Codex's `? for shortcuts`: where a pane its hooks say nothing fresh about is typed into,
and what a pane whose hooks say waiting, or one `fleet stop` would `/exit`, must show too),
`idle_on_screen` (the agent's own reading of that empty prompt, for a layout without the
mark: Codex under `--no-alt-screen`, its empty composer with only its footer below; Remote's
agent actions read the agent's screen by it, a quiet pane at that prompt at rest and anything
drawn over it a dialog they refuse),
`working_on_screen` (whether its screen shows a turn running unblocked: Codex's status
line, right above its composer),
`dialog_on_screen` (what a dialog of its own on its screen asks, the words above its
options, or `None` for a screen with none, a draft and a turn included: Remote's needs-you
scan reads it for a row with no call pending and no bell, and a dialog it reads is a
`permission` card with no quick answers, pushed 30 s after the scan first saw it; Codex's
folder trust and hook review before its first prompt, and its *Switch to gpt-6-luna?* and
*Implement this plan?* after a turn's `Stop`, fire no hook. An agent whose every dialog reaches the board through a hook
leaves it `None`, and its screen is not read for one),
`start_dialog_mark` (what its screen shows at a dialog before its start,
where an Enter answers it, read in any case: Claude Code's `enter to confirm`, which keeps a prompt out
and stops the wait for its start),
`screen_prompt` (the prompt at the bottom of its screen and the keys that answer it, a
`types.ScreenPrompt`, with `whole`, all it shows as one line, which reads the same for the
same prompt redrawn and not for the next: `chooser`, its yes the digit of its first option that says Yes and its
no; `yn`; `trust`, the folder-trust question, and `dialog`, any other of its own, both the
owner's with no keys, and `yes_option`, its first option that says Yes as drawn, the words the
captain tells the owner to choose; `None` for none. The captain asks it of the pane's own agent before
`press` sends a key or a paste types a line: Claude Code's input box, chooser and trust
dialog, `claude_screen.prompt_showing`; Codex's dialogs as `dialog_on_screen` reads them,
its approval view a chooser on its approve key `y` and `Escape`),
`ready_on_screen` (whether its screen shows its prompt drawn with no turn running at it and
nothing over it, so a typed line lands as a prompt, a draft allowed: the captain's word over
a `working` read for its `say`, `press` and `paste`, `AgentScreen.ready`. Claude Code's
input box drawn and idle, `claude_screen.box_idle`; `None` takes its empty prompt,
`idle_on_screen` else `idle_prompt_mark`, with no turn on it by `working_on_screen`, which is
Codex's. Remote never reads it),
`prompt_on_screen` (whether its screen shows its prompt drawn, a turn running at it or not:
all a line to a captain the fleet reads `waiting` needs, `AgentScreen.drawn`, since the rows
above that prompt are the captain's own last reply, and one quoting a busy footer must not
hold its next line out. Claude Code's input box drawn, `claude_screen.box_drawn`; `None` takes
its empty prompt, `idle_on_screen` else `idle_prompt_mark`, which is Codex's),
`modal_on_screen` (what its screen shows that a typed line must not go into, in the owner's
words, or `None`: what the captain's `say` refuses by name, `AgentScreen.modal`. Claude
Code's `claude_screen.modal_showing`, its chooser and trust dialog, the rating survey over its
box, a question of its own right above it (`claude_screen.question_above`) and any other dialog
with an Enter or Esc footer; `None` takes `dialog_on_screen`'s
words, which is Codex's, else `screen_prompt`'s question),
`unhooked_dialog` (what a dialog the agent put up by itself, which no hook tells of, asks,
in the owner's words, or `None`: the fleet reads an agent its hooks say waits or works but
held there as a need, RA9. Claude Code's `claude_screen.raised_dialog`, its auto-mode setup
and a chooser known only by its box or its place over it, never a picker the person opened;
`None`, Codex's,
leaves its screen unread for one after its start),
`picker_on_screen` (whether its screen shows a picker the person opened and is at, which asks
nothing of them: before its first hook the fleet reads every other dialog `modal_on_screen`
names as a need, one it does not know included, RA9b. Claude Code's
`claude_screen.picker_opened`, a panel under its edge or one of the two it draws with none;
`None`, Codex's, has no picker, so each such dialog is a need),
`suspended_on_screen` (whether its screen says it waits to be continued, suspended: what the
fleet UI's pane shows its Resume bar for, CZ1. Claude Code's `claude_screen.suspended_showing`,
its line after a ctrl+z with no input box drawn below it, since as its pane's first process the
kernel discards its own SIGTSTP and `ps` never shows it stopped; `None`, Codex's, leaves that
to a process `ps` shows stopped),
`background_on_screen` (what its screen counts running in the background of its own, each as
it says it, `[]` for none, `None` where the count cannot be read: what auto-stop and the power
saver ask before they stop or pause it, AS1. Claude Code's `claude_screen.background_tasks`,
its footer's `1 shell`, `2 monitors`, `1 background agent`, measured on 2.1.340; `None`,
Codex's, leaves its process tree alone to say what runs),
`input_on_screen` (what its own input holds, as typed, however tall it has grown, `""` empty,
or `None` where none is read: what the dialog guard asks right before the Enter of a line it
pasted, `services.captain.screen.typing_refused`, TL1, where the input holding that text,
`services.delivery.holds`, is no dialog, and `prompt_on_screen` reads a box a few rows tall or
an empty prompt. Its shape alone counts for nothing, as a dialog's chosen option can have it,
and it is never asked before a paste. Claude Code's `claude_screen.input_text`, its box at any
height; Codex's `codex.input_text`, its composer holding text; Kimi Code's
`kimi_screen.input_text`, its box (`paste_chip` its long paste's); `None` reads no input so. Never
`AgentScreen.drawn`: the captain's `say` and the hand-over's look read that, and a draft there
is a person's),
`view_on_screen` (whether its screen has the shape of a view of its own drawn in place of its
input, read by a mark the pane's size does not change: what the same guard asks besides a
menu's shape, whose rows a narrow or short pane wraps and cuts. Codex's
`codex.view_on_screen`, its last chevron; `None`, Claude Code's and Kimi Code's,
leaves a menu's shape alone),
`shown_on_screen` (the rows as captured, escapes kept, as one who cannot see their styles must
read them, a `PaneText`: its `rows`, escapes stripped and what the agent draws in its own
input that nobody typed written out as what it is, and its `unread`, why that could not be
told when it could not; what `fleet
peek` prints and the captain's `read_pane` hands its model, `services.captain.screen.
pane_as_text`, GS1. Claude Code's `claude_screen.shown_rows`, its suggested next prompt, dim or
in its hint colour in its input box, as `(Claude Code suggests: "…", not typed)`, and a hint
there as `(Claude Code's hint: "…", not typed)`, which stripped of their escapes agents read as
the owner's unsent words; Kimi Code's `kimi_screen.shown_rows`, its suggestion as `(Kimi Code
suggests: "…", not typed)`; `None`, Codex's, strips the escapes alone),
`plain_on_screen` (the rows as captured, escapes kept, as the plain rows the readers here take,
what the agent suggests in its own empty input left out: text that only its colour tells from a
draft. Kimi Code's `kimi_screen.plain_rows`, whose suggested next prompt, on by default since its
2.12.0, read as a person's half-typed line and kept every message out; `None` strips the escapes
alone. A caller goes through `AgentScreen.plain`, for rows it captured, or `AgentScreen.rows_now`,
which captures the escapes only for an agent that declares this part),
`unsafe_on_screen` (why no text may be typed into its own input on this screen, in plain words,
or `None` where it may, GS1: Claude Code's `claude_screen.box_unsafe`, its box in its shell
mode, `!` where its prompt mark stands, where typed words run as a shell command, a mark no
reader here knows, Claude Code's agents screen, no box found, or a question of its own right
above the box, which takes the keys; asked where rlx types into an
input it does not see ready, `services.captain.screen.input_unsafe`; `None`, Codex's and
Kimi Code's, reads none),
`doubted_on_screen` (whether what `modal_on_screen` names on this screen may be no dialog at
all, but the owner's draft or a view of the agent's own, GS1: Claude Code's
`claude_screen.dialog_doubted`, its transcript's search row and its box cut short by the pane;
a stop kills no window there and the captain presses no Enter, `services.captain.screen.
dialog_named`; `None`, Codex's and Kimi Code's, doubts nothing),
`composer_on_screen` (what sits in its input box, as typed and joined with a space, `""` for an
empty box, `None` with no box drawn: an agent that declares it has a spawn's first prompt typed
once its empty prompt is drawn (`ready`, no `modal` over it), read back off the box after its
paste, and its Enter pressed again once while the box provably still holds it, then said
plainly (`fleet._type_prompt`, `delivery.deliver_typed`; #117): Kimi Code's
`kimi_screen.composer_text`; `None`, Claude Code's box read by its own module and Codex's by
none, as before; its tells and nudges are typed as before),
`paste_chip` (what its box draws for a long paste in place of the text, read as the paste: Kimi
Code's `[paste #1 +60 lines]`),
`question_on_screen` (the question on its screen that its manager may answer with a no, an
`AskedQuestion`: its `rows` as drawn, what the agent `wants` in one line, `known_by`, all it shows
but what only the drawing changes, so that the same question reads the same, and `no_key`, the key
that says no, `None` where the next message does; `services.questions`: Claude Code's permission
and its *Run anyway?*, `claude_screen.question_asked`, and Codex's approval,
`codex.question_asked`; `None`, Kimi Code's and opencode's: a question of theirs is the person's at
once, as before) and
`mode_now` (why a restart would not bring its session back in the permission mode it is in, in
plain words: a plan mode, or one a person changed in the window; `None` where it would. Read
off its screen and the records of a `RunningSession`: `launched`, its window's whole command,
its `home`, `session_id` and `transcript`, and `since`, when its window was started.
`services.one_model` leaves an agent that would lose its mode as it is, and restarts any other
with its permission as its spawn recorded it. Claude Code's `claude_modes.mode_now`, its footer and then its
transcript; Codex's `codex.mode_now`, its footer and each turn's `turn_context`; Kimi Code's
`kimi.mode_now`, its footer and its session's record; `None` for an agent with no mode to lose).

A `PermissionIntent` is a `write` scope (`read_only`, `workspace`, `full`) and an
`approvals` policy (`ask`, `auto`, `never`), written `workspace:auto`
(`PermissionIntent.parse` reads one, `written` says a value is one). Its `for_role` is the
built-in one: a reviewer's seats are `read_only:auto`, every other role `workspace:auto`;
an explicit native flag still wins. An agent with an intent of its own for a role
(`default_intent`) runs that where nothing names one: Kimi Code's `full:never`, a
reviewer's `read_only:never`.

| Intent | Claude Code | Codex | Kimi Code |
|--------|-------------|-------|-----------|
| `read_only:ask` | `--permission-mode manual --disallowedTools=Edit Write NotebookEdit` | `--ask-for-approval on-request -c approvals_reviewer="user"`, store profile over `:read-only` | none (Always Ask), read-only by `AISQUARE_KIMI_READ_ONLY` in its environment: its hook refuses its Write and Edit tools. Never `--plan`, whose plan waits for a person in every mode |
| `read_only:auto` (reviewer) | `--permission-mode auto --disallowedTools=Edit Write NotebookEdit` | `--ask-for-approval on-request -c approvals_reviewer="auto_review"`, store profile over `:read-only` | `--yolo`, read-only as above |
| `read_only:never` | `--permission-mode dontAsk --disallowedTools=Edit Write NotebookEdit` | `--ask-for-approval never`, store profile over `:read-only` | `--auto`, read-only as above (its reviewer's own) |
| `workspace:ask` | `--permission-mode manual` | `--ask-for-approval on-request -c approvals_reviewer="user"`, store profile over `:workspace` | none: its Always Ask, the home's `default_permission_mode`, which a spawn sets to `"manual"` in a slot rlx made and refuses to launch on in a home of yours set otherwise (`home_mode`) |
| `workspace:auto` (default) | `--permission-mode auto` | `--approve-for-me`, store profile over `:workspace` | `--yolo` (Ask When Needed) |
| `workspace:never` | `--permission-mode dontAsk` | `--ask-for-approval never`, store profile over `:workspace` | refused: its Never Ask keeps to no workspace |
| `full:ask` | `--permission-mode manual` | `--ask-for-approval on-request -c approvals_reviewer="user" --sandbox danger-full-access` | none, as `workspace:ask` |
| `full:auto` | `--permission-mode auto` | refused: `--approve-for-me` runs only in workspace-write | `--yolo` |
| `full:never` | `--permission-mode bypassPermissions` | `--ask-for-approval never --sandbox danger-full-access` | `--auto` (Never Ask; its own for every role but the reviewer's) |

The store profile is the one of the sandbox and the store (`core.launch_seal`).

### What the conformance suite fails on

`tests/test_adapter_contract.py` runs every case for every registered adapter and for
two synthetic ones registered only there: `tests/fake_agent.py` and the third agent
shaped after Gemini CLI, a module of `tests/` beside it. It fails when:

- the fixture file or the `EXPECTED_PERMISSIONS` row is missing;
- it names no `install_routes`, or Welcome would offer none on Linux, macOS or Windows;
- its `lasting_installs` find something in a home that keeps nothing, misread the
  fixture's `lasting` home, name an entry in another home or of another agent, or a
  removal that its own binary does not run;
- an installed event has no recorded payload, or decodes to another kind or other fields;
- the adapters together no longer decode every event kind;
- installing twice doubles a hook, removing leaves the file other than it was before,
  a foreign entry is lost, the installed command is not `hook_args`'s, or a handler is not
  its `hook_entry`;
- the fixture's hooks-off switch does not make a complete install read as not connected;
- the installed command, run as `aisquare hook ...` with the recorded payloads, does not
  put the session on the board under this agent and then mark it `waiting`;
- a reply prints something for nothing, drops the context, or makes a Stop reply the
  bare reason rather than a decision;
- `version_in` misreads its version line, or `config_dir` ignores `home_env` or an
  explicit dir;
- an agent that sandboxes its tools (`sandboxes_tools`) has a write scope whose
  `store_access` does not name the store (a Windows home included, as the agent
  spells it); a permission the fleet maps for it, a role's built-in one included,
  does not carry its `store_access`; or an agent without a sandbox declares any;
- an agent that sandboxes its tools declares no broker (`broker_access` answers
  `None` over a sandboxed permission, or its answer does not name the inbox and the
  store, or leaves a `writable` path it is handed one its `sandbox_writes` may not
  write, or the store one it may), or one without a sandbox declares one;
- an agent that sandboxes its tools answers `sandbox_writes` with `None` for a sandboxed
  scope, or its answer lets the store be written, or writes the workspace under a
  read-only scope or not under a workspace one; or one without a sandbox answers it;
- an agent declares no `launch_inputs`, a name there is not one path component, or the
  profile's protected set (`store_broker.launch_inputs`) leaves one out;
- an agent with account slots does not connect aisquare, at a slot's sign-in, in its
  accounts' `config_dir` of the slot, or `managed_slot` does not map that dir back to the
  slot;
- an agent with account slots has no `accounts` fixture; its `login_fingerprint` is
  `None` for a login, differs between two reads of one login, holds what the login file
  holds, or stays the same after a `relogin` (`claude_accounts.sign_in_landed` must
  answer the new login and not the old); or its `trust` does not carry a yes from one
  account to another at a launch (`share_for_launch`, with the receipt's note), in its
  own `file_name`, the login there kept;
- an intent maps to neither flags nor a refusal with a reason; resume arguments are
  empty; the exit command is not a slash command; the MCP arguments do not name the
  server; nothing keeps native teams off; telemetry arguments come without the
  capability;
- its `system_prompt_args` names neither the block nor its text, or still answers when the
  launch arguments already carry its own answer (the operator's seam wins);
- it keeps a system prompt across a resume (`resume_keeps_system_prompt`) with no seam to
  set one;
- a dir of its `skill_dirs` is relative or named twice, a project dir lies outside the
  repository or a user dir inside it, or outside a repository it names project dirs;
- its `headless_call` holds no schema, lacks the words that keep its session and hooks off
  (`EXPECTED_HEADLESS`), or does not pin a model given it; or its `headless_answer` misreads
  the answer it recorded (`RECORDED_HEADLESS`), or reads one where there is none;
- its `fork_args` are its `resume_args`, name neither the session nor its transcript, or
  mint an id for an agent that does not name its sessions at launch;
- its `tools_only_args` does not name the server, its command, arguments and environment,
  leaves out a switch that turns its built-in tools off (`EXPECTED_TOOLS_OFF`), turns one
  on, or is no more than its `mcp_args`; loads a server the operator keeps where the agent
  reads servers (`EXPECTED_OPERATOR_OFF`), switches its own off, or keeps from its server
  a variable `inherit` names;
- its `unattended_env` names a variable that is not one, or one that says which home,
  process or launch a session is, or one that keeping its native teams off already sets;
- its `account_move_env` names a variable that is not one, or one that says which home,
  process or launch a session is;
- the agent has no `transcript_reader`, or it misreads one of its four recorded moments
  (`tests/fixtures/agent_transcripts/<id>.json`: the pending calls and what each waits
  for, the newest record, the last words, a walk cut short on a small file); the shared
  needs scan, given its facts, makes no permission card on its `answer_keys` or no
  question card on its keys for each option, or a key is one a phone may not send; or a
  page of its transcript does not name the human (`> you`) and the agent
  (`* <speaker>`);
- its `background_work` or `activity_since` misreads one of its recorded turn ends (the
  fixture's `turn_end`: what was left running, whether a turn began since), counts work
  started before `since`, reads a rewritten file as no turn, or answers for a file that
  cannot be read;
- a hand-off brief made from its recorded transcript (`services.handoff`, task #15) is not
  that transcript as its own reader pages it, names neither agent, holds a terminal escape
  or runs past `PROMPT_MAX`; or the synthetic agent's `fleet switch --agent` onto Claude
  Code, or Claude Code's and Codex's onto it, does not start the target fresh with the
  brief as the target's first message (on its command line through the prompt file where it has `positional_prompt`, else typed), its new
  launch record naming the target;
- its `reply_since` misses the last words of its recorded turn that ended on a question,
  answers when that turn's prompt is older than `since`, finds words in a turn interrupted
  before any, or answers for a transcript that is not there;
- a key in its `one_press_exits` is not one a pad key reaches the agent as (past its
  `key_spellings`), or Remote's `send-keys`, with nothing to say the agent is not at its
  empty prompt, sends one of them unasked, refuses a `C-c` or `C-d` it does not declare,
  or refuses without naming the agent (409 `one_press_exit`, its `reason`);
- an agent with `dialog_on_screen` brings no `tests/fixtures/agent_screens/<id>.json`, or
  one without it brings one; it misreads the words of one of its dialogs, or reads a
  dialog on a screen that shows none; or the shared needs scan, given a fresh row (no
  session, no call pending) and one of its dialogs on screen, makes no `permission` card,
  one whose reason names an agent, one with quick answers or one pushed sooner than 30 s,
  or a card for a screen with none. Of an agent without it, the scan reads no screen.
- an agent with `screen_prompt` brings no screens, or reads no prompt on one of its
  dialogs, keys on a `trust` or `dialog` one, a `chooser` or `yn` one without its No, a key
  a quick answer may not send (`remote_needs.NEEDS_ANSWER_KEYS`), another shape or keys than
  a dialog's `prompt` names, or a prompt on a screen with none.
- its screens read ready (`types.screen_ready`) at a dialog of its own, or otherwise than
  their `ready` says; or the default, for an agent with no `ready_on_screen`, reads ready
  where its empty prompt does not show or a turn runs on it.
- its screens name nothing a line must not go into (`types.screen_modal`) at a dialog of
  its own, or otherwise than their `modal` says; or the default, for an agent with no
  `modal_on_screen`, names a dialog by other words than `dialog_on_screen`'s, else
  `screen_prompt`'s question.

The fake adapter was written from this section alone. Besides the cases above it is
spawned through `services.fleet.spawn` with a stub binary, its window's `aisquare
launch` builds its argv, and `fleet stop` types its `/quit`, with no change to any
shared service. Its transcript is a log of its own (`heard`, `said`, `run`, `pick`,
`ran`, `halt`, `over` records), and its dialogs take `y`/`n` and arrows, never digits. A
dialog of its own asks on a `?? ` row and ends its screen on `(y/n)`, which its
`dialog_on_screen` reads, and its `screen_prompt` reads as a yes/no on `y` and `n`.

The third agent's adapter has Gemini CLI's shapes as its docs give them (nothing of it is
installed or measured): `GEMINI_CLI_HOME` names the folder its config dir `.gemini` is in,
its hook timeouts are milliseconds, every hook reply is JSON, and a call's result reaches
its log in a later `$patch` line. Both, through `tests/test_third_agent_seams.py`, are
connected and disconnected in their own handler shape, named by the uninstall plan with
their own removals (a purge their uvx server would undo refused, their account homes
counted), offered by Welcome with their own installers, and found, connected and read by
first run, with no edit to a shared file.
"""  # noqa: E501

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from aisquare.core import experimental
from aisquare.core.agent_adapters.claude_code import ClaudeCodeAdapter
from aisquare.core.agent_adapters.codex import CodexAdapter
from aisquare.core.agent_adapters.kimi import KimiAdapter
from aisquare.core.agent_adapters.opencode import OpencodeAdapter
from aisquare.core.agent_adapters.types import AgentAdapter, AgentMark, executable_name, stage_mark
from aisquare.models import ClaudeAccount

_ADAPTERS: dict[str, AgentAdapter] = {}

#: The agent a launch runs when nothing chooses one, and the one a row or a board
#: session from before adapters (no ``agent`` recorded) ran.
DEFAULT_AGENT = "claude-code"


def register(adapter: AgentAdapter) -> None:
    if adapter.id in _ADAPTERS:
        raise ValueError(f"agent adapter already registered: {adapter.id}")
    _ADAPTERS[adapter.id] = adapter


def unregister(name: str) -> None:
    """Take an adapter out again (a test's synthetic one)."""
    _ADAPTERS.pop(name, None)


_EVERY_AGENT: ContextVar[bool] = ContextVar("aisquare_every_agent", default=False)


@contextmanager
def every_agent() -> Iterator[None]:
    """Within it, an agent whose experimental switch is off is in :func:`adapters`' walk too.
    For a removal alone: ``rlx uninstall`` takes rlx's hooks out of every agent, and counts its
    account homes, whatever its switch says now. They were written while it was on,
    and a hook left behind would call a program that is gone. Nothing that offers an agent
    runs within it."""
    token = _EVERY_AGENT.set(True)
    try:
        yield
    finally:
        _EVERY_AGENT.reset(token)


def _on(adapter: AgentAdapter) -> bool:
    """Whether ``adapter`` is one this install offers: each but one whose experimental switch
    is off (``experimental.agent_enabled``, asked at every call, so a switch turned in
    another shell holds in an app already open), :func:`every_agent` aside.

    The switch decides what a person is offered and may ask for: the walk every picker, listing
    and connect goes by (:func:`adapters`), and a choice of the agent by name
    (:func:`requested_adapter`). It never decides what a thing that already exists is: a
    session that is running, its pane, its hooks, a role's binding and a stored account are
    still the agent's they name (:func:`get_adapter`, :func:`recorded_adapter`). Read by the
    switch instead, a Kimi Code pane was typed into as Claude Code's while Kimi Code had one,
    its ``/`` and ``!`` lines unguarded."""
    return _EVERY_AGENT.get() or switched_on(adapter)


def switched_on(adapter: AgentAdapter) -> bool:
    """Whether ``adapter``'s experimental switch (``capabilities.experimental``) is on, or it
    has none: :func:`_on` without
    :func:`every_agent`. For a removal's words, which run within :func:`every_agent` and still
    name a switched-off agent's folders only where it left one
    (``services.lifecycle.hooks_looked_for``)."""
    switch = adapter.capabilities.experimental
    return switch is None or experimental.agent_enabled(switch)


def switch_environment(adapter: AgentAdapter) -> dict[str, str]:
    """The experimental switch of ``adapter``'s agent as THIS process has it, as the pair its
    fleet window is started with (``experimental.agent_environment`` says why): nothing for an
    agent that has no switch, and nothing while the variable is unset here."""
    switch = adapter.capabilities.experimental
    return {} if switch is None else experimental.agent_environment(switch)


def adapters() -> tuple[AgentAdapter, ...]:
    """Every agent this install offers, in registration order: what each picker, listing,
    connect and doctor walks. Without one whose experimental switch is off (:func:`_on`)."""
    return tuple(adapter for adapter in _ADAPTERS.values() if _on(adapter))


def registered() -> tuple[AgentAdapter, ...]:
    """Every adapter this build has, one whose experimental switch is off too: for a table
    read by an agent's id and built once (``core.agents.HOOKS_OFF_SETTINGS``), never for what
    a person is offered (:func:`adapters`)."""
    return tuple(_ADAPTERS.values())


def get_adapter(name: str) -> AgentAdapter:
    """The adapter registered as ``name``: what a record, a home, a hook or a binding that
    names it goes by, whatever its experimental switch says now (:func:`_on`). ``ValueError``
    for a name no adapter has. A person's choice of an agent to start, add or connect is
    :func:`requested_adapter`'s."""
    adapter = _ADAPTERS.get(name)
    if adapter is None:
        raise ValueError(
            f"unknown terminal agent {name!r}; choose {', '.join(a.id for a in adapters())}"
        )
    return adapter


def requested_adapter(name: str) -> AgentAdapter:
    """The adapter of the agent someone asks for by ``name``: a launch's agent by whatever
    names it (``--agent``, a role's binding, a default), an account to add, a role to bind,
    an agent to connect. :func:`get_adapter`'s, and ``experimental.ExperimentalAgentOff`` (a
    ``ValueError`` too) with how to turn it on for one whose experimental switch is off."""
    adapter = get_adapter(name)
    switch = adapter.capabilities.experimental
    if switch is not None and not _on(adapter):
        raise experimental.ExperimentalAgentOff(experimental.agent_off(switch))
    return adapter


def offered(name: str | None) -> bool:
    """Whether the agent ``name`` is the id of is one this install offers (:func:`_on`;
    :data:`DEFAULT_AGENT` for ``None``): what a listing of things to choose from keeps, where
    it lists by a record's agent (the Spawn dialog's accounts). ``False`` for no adapter's."""
    adapter = _ADAPTERS.get(name or DEFAULT_AGENT)
    return adapter is not None and _on(adapter)


def default_adapter() -> AgentAdapter:
    """:data:`DEFAULT_AGENT`'s adapter: what a launch runs when nothing chooses one, and what
    an unnamed executable (a ``claude2`` binding) and a record from before adapters ran."""
    return get_adapter(DEFAULT_AGENT)


def default_binary() -> str:
    """The executable a launch runs when nothing names one: :data:`DEFAULT_AGENT`'s own."""
    return default_adapter().binary


def recorded_adapter(name: str | None) -> AgentAdapter | None:
    """The adapter a recorded ``agent`` names: :data:`DEFAULT_AGENT`'s for ``None`` (a
    record from before adapters), ``None`` for one this build does not know. One whose
    experimental switch is off is still the record's (:func:`_on`): the session it names runs
    that agent, and is read, typed into and ended as that agent's."""
    return _ADAPTERS.get(name or DEFAULT_AGENT)


def adapter_for_binary(binary: str) -> AgentAdapter | None:
    """The adapter whose ``binary`` is ``binary``'s name (``types.executable_name``: the
    basename, Windows shims included and a trailing separator tolerated), or ``None``: what
    a launch's own flags for an agent go by (a role's ``default_args``, ``--session-id``).

    **A wrapper script literally named ``claude`` is Claude Code**, deliberately:
    ``~/bin/claude`` and ``/opt/wrap/claude`` are the shape operators actually use to add an
    account or a flag to it, a wrapper is indistinguishable from the real thing from here,
    and the cost of being wrong is one unknown flag on a program the operator named after
    it. Anything else (``claude2``, ``claude-next``, ``aider``) is no agent's by name."""
    name = executable_name(binary)
    return next((adapter for adapter in _ADAPTERS.values() if name == adapter.binary), None)


def stage_mark_of(name: str) -> str:
    """The :func:`~aisquare.core.agent_adapters.types.stage_mark` of the agent ``name`` is the
    id of (``" (beta)"``), ``""`` for a stable one and for a name no adapter has: a doctor
    row's or an account's agent, read by its id."""
    adapter = _ADAPTERS.get(name)
    return stage_mark(adapter) if adapter is not None else ""


def mark_of(name: str) -> AgentMark | None:
    """The :class:`~aisquare.core.agent_adapters.types.AgentMark` of the agent ``name`` is the
    id of, ``None`` for one that declares none and for a name no adapter has: an account's
    agent, read by its id."""
    adapter = _ADAPTERS.get(name)
    return adapter.mark if adapter is not None else None


def agents_named() -> str:
    """Every agent by its id, a beta one's with its mark: ``claude-code, codex``. What
    an ``--agent`` option's help lists, so a person choosing an agent sees its stage."""
    return ", ".join(f"{adapter.id}{stage_mark(adapter)}" for adapter in adapters())


def model_owner(model: str | None) -> str | None:
    """The agent whose own model ``model`` is: the one registered agent that claims it
    (``AgentAdapter.claims_model``: Claude Code's ``opus``, ``claude-opus-5-5``; Codex's
    ``gpt-x``, ``o3``, ``codex-mini-latest``). ``None`` for no model, one no agent claims,
    or one two agents claim: a Kimi model (Claude Code's on a Kimi-backed slot, and Kimi Code
    CLI's), which :func:`model_runner` places. An agent that runs the others' models too
    (``capabilities.runs_others_models``) has only those none of them claims."""
    if not model or not model.strip():
        return None
    # Every adapter's claim, one whose experimental switch is off too: whose a model is does
    # not turn on a switch. Asked of the offered alone, a model two agents claim read as the one
    # offered agent's own, and skipped the rung that names the account to enable.
    claims = [adapter for adapter in _ADAPTERS.values() if adapter.claims_model(model)]
    owners = [a for a in claims if not a.capabilities.runs_others_models] or claims
    return owners[0].id if len(owners) == 1 else None


def model_runner(
    model: str | None, *, default: str | None, accounts: Iterable[ClaudeAccount]
) -> str | None:
    """The agent a launch that names ``model`` and no agent runs when two agents claim it
    (:func:`model_owner` names neither): a Kimi model's, by decision 105
    (``kimi_routing.agent_for``: ``ValueError`` where no enabled account runs one). ``None``
    for every other model, whose rung is :func:`model_owner`'s."""
    from aisquare.core.agent_adapters import kimi_routing

    if model is None or not kimi_routing.kimi_model(model):
        return None
    return kimi_routing.agent_for(model, default=default, accounts=accounts)


def model_refusal(adapter: AgentAdapter, model: str | None) -> str | None:
    """Why ``adapter`` cannot run the model a launch names, where two agents claim it and
    ``adapter`` is neither (``kimi_routing.model_refusal``: Codex and a Kimi model); ``None``
    where it can, and for every other model."""
    from aisquare.core.agent_adapters import kimi_routing

    return kimi_routing.model_refusal(adapter, model)


register(ClaudeCodeAdapter())
register(CodexAdapter())
register(KimiAdapter())
register(OpencodeAdapter())
