"""opencode (``opencode.ai``), rlx's fourth agent family, experimental.

Read on 2.7.0 (its source and docs) and seen live against a loopback model:

- **Nothing is installed** in a home of its. Each launch brings a small plugin of rlx's, named in
  the launch's own settings (:mod:`opencode_launch`), which runs rlx's hook command for each
  event; so it has no hooks file and no hook to trust.
- **Its home** is ``$OPENCODE_CONFIG_DIR``, an account's folder of rlx's making, which holds its
  sign-ins, sessions and settings. The person's own ``~/.config/opencode`` is never launched on.
- **Its sessions** are ``ses_<uuid4>``, named by the launch, begun by their first prompt.
- **A message** goes through the plugin (:mod:`opencode_door`) and is never typed: with a
  permission question open, a pasted line is dropped and its Enter approves the command.
- **No sandbox**: what it may do is a list of rules (:mod:`opencode_permissions`).

Its main command takes no model and no effort. ``--model`` and ``--effort`` on a launch are rlx's
own words, which :meth:`OpencodeAdapter.launch_line` takes off the line and into the settings.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from textwrap import shorten
from types import MappingProxyType
from typing import Any, Literal

from aisquare.core import experimental, harness
from aisquare.core.agent_adapters import (
    opencode_accounts,
    opencode_copy,
    opencode_door,
    opencode_headless,
    opencode_launch,
    opencode_managed,
    opencode_permissions,
    opencode_screen,
    opencode_sessions,
    opencode_start,
    opencode_transcript,
    opencode_trust,
)
from aisquare.core.agent_adapters.lasting import fetches_aisquare, runs_aisquare
from aisquare.core.agent_adapters.types import (
    AgentAccounts,
    AgentCapabilities,
    AgentEvent,
    AgentHomeMode,
    AgentHooksFile,
    AgentHookTrust,
    AgentMark,
    AgentMcpRegistration,
    AgentModelList,
    AgentPlugin,
    AgentScreen,
    AgentStart,
    AgentTranscript,
    BadEffortError,
    CompactCommand,
    EventKind,
    ForkArgs,
    HookSpec,
    HooksSwitch,
    InstallRoute,
    LastingInstall,
    LaunchPart,
    MessageDoor,
    NativeChoice,
    PermissionArgs,
    PermissionIntent,
    PriceTable,
    PromptRecord,
    ReleaseStage,
    SandboxWrites,
    SessionCopy,
    SkillDirs,
    TelemetryReader,
    WriteScope,
    command_entry,
    config_home,
    executable_name,
    option_occurrences,
    option_values,
    package_name,
    package_version,
    payload_cwd,
    payload_text,
    stepped_down,
    without_options_named,
)
from aisquare.core.config import FleetSettings
from aisquare.core.process_table import PaneProcesses

AGENT = opencode_launch.AGENT
LEAST_VERSION = "2.7.0"
"""The oldest opencode rlx drives: its plugin interface and settings were read and seen there."""
KINDS: frozenset[EventKind] = frozenset(
    {
        "session_start",
        "prompt",
        "stop",
        "turn_failed",
        "interrupt",
        "attention",
        "tool_done",
        "session_end",
    }
)
"""The events rlx's plugin sends, each by rlx's own name for it."""
_LIMITS = frozenset(
    f"provider.{name}"
    for name in (
        "quota",
        "rate-limit",
        "free-limit",
        "chatgpt-limit",
        "chatgpt-workspace-limit",
        "go-limit",
        "budget-limit",
        "model-budget-limit",
    )
)
"""opencode's own names for the error of an account that has run out (2.7.0's
``to-session-error.ts``); its other errors are never read as a limit."""
_LONGEST_LIMIT = timedelta(days=31)  # a wait past a month is no limit's end
_HANDED: Mapping[str, Literal["tell", "spawn"]] = {"tell": "tell", "spawn": "spawn"}
_NO_MODEL = "provider.no-route"
"""Its name for a model, or a variant of it, that the account does not have or cannot use: it
starts all the same, and the first turn fails (2.7.0, seen)."""
_HOMEBREW = frozenset({"darwin"})
_NPM = "npm install -g @opencode/cli"
_TAP = "anomalyco/tap/opencode-v2"
_INSTALLER = "curl -fsSL https://opencode.ai/v2/install | bash"
MIGRATE_PAGE = "https://opencode.ai/docs/migrate-v1"
_ONCE = (opencode_launch.MODEL_FLAGS, opencode_launch.EFFORT_FLAGS)


class OpencodeAdapter:
    id = AGENT
    label = "opencode"
    release_stage: ReleaseStage = "experimental"
    mark: AgentMark | None = AgentMark("◩", on_dark="#C4A7F5", on_light="#6D28D9")
    binary = "opencode"
    home_env = opencode_launch.HOME_VAR
    home_name = ".config/opencode"
    settings_name = "opencode.json"
    install_hint = _NPM
    install_page = "https://opencode.ai"
    install_routes: tuple[InstallRoute, ...] = (
        InstallRoute("installer", _INSTALLER),
        InstallRoute("Homebrew", f"brew install {_TAP}", _HOMEBREW),
        InstallRoute("npm", _NPM),
    )
    version_args: tuple[str, ...] = ("--version",)
    hooks_off_setting = ""
    exit_command = "/exit"
    dismiss_key = "Escape"
    key_spellings: Mapping[str, str] = MappingProxyType({})
    undo_key: str | None = None  # none measured
    follows_colours: bool = True  # by tmux 3.6's reports
    accounts: AgentAccounts | None = opencode_accounts.OpencodeAccounts(install_hint)
    plugin: AgentPlugin | None = None
    message_door: MessageDoor | None = opencode_door.DOOR
    hook_trust: AgentHookTrust | None = None
    mcp_registration: AgentMcpRegistration | None = None
    hooks_file: AgentHooksFile | None = None
    home_mode: AgentHomeMode | None = None  # a launch's settings are above the home's
    telemetry_reader: TelemetryReader | None = None
    model_list: AgentModelList | None = None  # each account has models of its own providers'
    transcript_reader: AgentTranscript | None = opencode_transcript.TRANSCRIPT
    price_table: PriceTable | None = opencode_transcript.PRICES
    screen: AgentScreen | None = opencode_screen.SCREEN
    model_flags: tuple[str, ...] = opencode_launch.MODEL_FLAGS
    effort_levels: tuple[str, ...] = ()  # each model's own (its variants)
    capabilities = AgentCapabilities(
        hooks=(),
        experimental=experimental.OPENCODE,
        runs_others_models=True,
        least_version=LEAST_VERSION,
        refuses_older=True,  # opencode 1 has other settings, plugins and sessions
        wsl_on_windows=True,
        version_folders=("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"),
        session_end_closes_turn=True,
        resumes_at_its_prompt=True,
        orders_its_turns=True,
        redraws_while_asking=True,  # its spinner, under a permission question too
        before_starting="opencode has no sandbox: its commands run with your rights.",
        resumes_across_homes=True,  # as a copy (`opencode_sessions`)
        compact=CompactCommand("/compact", instructions=False),  # its door takes them
        command_prefixes=("/", "!"),
        prompt_flag=opencode_start.PROMPT_FLAGS[0],  # which its launch leaves at the door
        tool_shell_env="OPENCODE_SESSION_ID",
        exports_home_env=False,
        launch_inputs=(".opencode", "opencode.json", "opencode.jsonc"),
        one_press_exits=frozenset({"C-c", "C-d"}),
        value_options=frozenset(
            {
                "--model",
                "--effort",
                "--session",
                "-s",
                "--prompt",
                "-p",
                "--server",
                "--log-level",
                opencode_launch.FORK_FLAG,
            }
        ),
        switch_options=frozenset({"--standalone", "--auto", "--continue", "-c", "--print-logs"}),
    )

    def config_dir(self, home: Path, env: Mapping[str, str], explicit: Path | None = None) -> Path:
        return config_home(self, home, env, explicit)

    def layout_version(self, binary: str) -> str | None:
        return package_version(binary)

    def upgrade_hint(self, binary: str) -> str:
        """opencode came as other packages before, each with the same command: npm puts none
        over another's (``EEXIST``), and Homebrew's own formula stays behind the tap's. So the
        old one goes first, as opencode's page on moving from version 1 says; its installer
        replaces its own."""
        try:
            real = Path(binary).resolve().as_posix()
        except (OSError, RuntimeError):
            return MIGRATE_PAGE
        if "/.opencode/bin/" in real:
            return _INSTALLER
        formula = re.search(r"/Cellar/([\w.@+-]+)/", real)
        if formula is not None:
            if formula[1] == _TAP.rpartition("/")[2]:
                return f"brew upgrade {formula[1]}"
            return f"brew uninstall {formula[1]} && brew install {_TAP}"
        package = package_name(binary) or ""
        if "/lib/node_modules/" in real and re.fullmatch(r"(@[\w.-]+/)?[\w.-]+", package):
            old = package != _NPM.rpartition(" ")[2]
            return f"npm uninstall -g {package} && {_NPM}" if old else _NPM
        return MIGRATE_PAGE

    def hooks_switch(
        self, home: Path, settings_path: Path, args: Sequence[str] = ()
    ) -> HooksSwitch | None:
        """An administrator's policy that keeps rlx's plugin out: opencode then starts without
        it, and rlx would neither see nor guide the agent."""
        return opencode_managed.keeps_out(str(opencode_copy.place(home)))

    def hook_entry(self, spec: HookSpec, command: str) -> dict[str, Any]:
        return command_entry(spec, command)

    def lasting_installs(self, home: Path) -> tuple[LastingInstall, ...]:
        """The servers of ``home``'s settings that run aisquare. opencode adds one with a
        command (``opencode mcp add``) and has none that takes one out (2.7.0)."""
        return tuple(
            LastingInstall(
                self.id,
                "mcp",
                name,
                file,
                home,
                f"take {name} out of mcp in {file}",
                fetches=fetches_aisquare(server),
            )
            for file, name, server in opencode_trust.home_servers(home)
            if runs_aisquare(server)
        )

    def decode_event(self, payload: Mapping[str, Any]) -> AgentEvent | None:
        """What ``opencode_plugin/index.js`` sends: rlx's own names, each turn numbered by the
        time it began."""
        kind = next((k for k in KINDS if k == payload.get("hook_event_name")), None)
        if kind is None:
            return None
        turn = payload.get("turn_id")
        message = payload_text(payload, "message")
        if kind == "attention":
            message = _asked(payload)
        return AgentEvent(
            kind,
            payload_text(payload, "session_id"),
            cwd=payload_cwd(payload),
            own_turn=True,  # the plugin counts the launch's own turns alone
            prompt=payload_text(payload, "prompt"),
            handed=_HANDED.get(payload_text(payload, "handed") or ""),
            transcript_path=payload_text(payload, "transcript_path"),
            source=payload_text(payload, "source"),
            at_rest=payload.get("at_rest") is True,
            reason=payload_text(payload, "reason"),
            stop_hook_active=payload.get("stop_hook_active") is True,
            turn_id=str(turn) if isinstance(turn, int) and turn else None,
            error=_failure(payload) if kind == "turn_failed" else None,
            message=message,
            notification_type=_NO_DIALOG.get(str(payload.get("asks"))),
            lifts_at=_lifts_at(payload) if kind == "turn_failed" else None,
        )

    def encode_reply(self, kind: EventKind, reply: str | None) -> str:
        """What the plugin reads: ``again``, words that keep a finished turn going, or
        ``context``, the start pack and the board's news."""
        if not reply:
            return ""
        return json.dumps({"again" if kind == "stop" else "context": reply})

    def resolve_model(
        self,
        role: str,
        *,
        binary: str,
        env: dict[str, str],
        probe: bool | None,
        refresh: bool,
        effort: str | None,
    ) -> harness.ModelResolution:
        from aisquare.core.agent_adapters.native_models import resolve_model

        return resolve_model(self.id, role, env=env, effort=effort)

    def default_model(self, home: Path | None = None) -> str | None:
        return None  # the account's own

    def mcp_args(
        self, executable: str, args: list[str], env_vars: list[str] | None = None
    ) -> LaunchPart:
        """A server in the launch's settings; it inherits opencode's whole environment."""
        server = {"type": "local", "command": [executable, *args]}
        return LaunchPart(settings={"mcp": {"servers": {opencode_launch.SERVER: server}}})

    def tools_only_args(
        self,
        server: str,
        command: str,
        args: list[str],
        env: dict[str, str],
        *,
        inherit: Sequence[str],
        home: Path,
        cwd: Path,
        launch_args: Sequence[str],
    ) -> list[str] | None:
        return None

    def native_args(self, args: list[str]) -> list[str]:
        return list(args)

    def native_choice(self, args: Sequence[str]) -> NativeChoice:
        models = option_values(args, *opencode_launch.MODEL_FLAGS)
        efforts = list(option_occurrences(args, *opencode_launch.EFFORT_FLAGS))
        return NativeChoice(
            models[-1] if models else None,
            efforts[-1].value if efforts else None,
            efforts[-1].index if efforts else None,
        )

    def validate(self, model: str | None, effort: str | None) -> None:
        """An effort is one of its model's own variants, so any word may be one; opencode names
        the ones there are when it is not."""
        if effort is not None and (not effort.strip() or "#" in effort):
            raise BadEffortError(f"{effort!r} is not a variant of an {self.label} model")

    def claims_model(self, model: str) -> bool:
        """``provider/model``, as it writes every model, once a person turned it on. Another
        agent's own in that form stays that agent's (``runs_others_models``)."""
        provider, _, name = model.partition("/")
        return bool(provider and name) and experimental.agent_enabled(experimental.OPENCODE)

    def effort_alias(self, effort: str) -> str:
        return effort.strip()

    def instruction_files(self, home: Path, cwd: Path | None) -> tuple[Path, ...]:
        """``AGENTS.md`` in its home, and the project's (``opencode_trust.instructions``)."""
        return (home / "AGENTS.md", *(opencode_trust.instructions(cwd) if cwd else ()))

    def browser_tools(self, home: Path) -> list[str] | None:
        return []

    def role_defaults(self, role: str, *, binary: str, args: Sequence[str]) -> harness.RoleDefaults:
        return harness.RoleDefaults()

    def first_prompts_since(
        self, home: Path, cwd: Path, since: datetime, pane: PaneProcesses
    ) -> PromptRecord | None:
        return opencode_transcript.first_prompts(home, cwd, since)

    def tool_policy(
        self,
        role: str,
        *,
        binary: str,
        args: Sequence[str],
        fleet: FleetSettings,
        effort: str | None = None,
    ) -> harness.ToolPolicy:
        return harness.withheld_policy(role, binary, fleet, why="runs opencode")

    def model_args(self, model: str | None, effort: str | None) -> list[str]:
        self.validate(model, effort)
        return (["--model", model] if model else []) + (["--effort", effort] if effort else [])

    def merged_args(self, under: Sequence[str], over: Sequence[str]) -> list[str]:
        return without_options_named(under, over, once=_ONCE)

    def permission_args(
        self, intent: PermissionIntent, role: str, native: Sequence[str] = ()
    ) -> PermissionArgs:
        """Rules in the launch's settings, so no flag: the intent goes to the window's launch in
        its environment, ``auto`` as ``ask`` (:func:`stepped_down`)."""
        intent, notes = stepped_down(self.capabilities, self.label, intent)
        env = {opencode_permissions.INTENT_ENV: str(intent)}
        return PermissionArgs((), notes, named=opencode_permissions.named(intent), env=env)

    def held_back(self, folder: Path, home: Path) -> tuple[str, ...]:
        return opencode_trust.held_back(folder, home)

    def default_intent(self, role: str) -> PermissionIntent | None:
        return opencode_permissions.default_intent(role)

    def store_access(self, write: WriteScope, store: Path) -> list[str]:
        return []  # no sandbox: its tools run as the user

    def sandbox_writes(
        self, args: Sequence[str], cwd: Path, home: Path | None = None
    ) -> SandboxWrites | None:
        return None

    def broker_access(
        self,
        args: Sequence[str],
        store: Path,
        inbox: Path,
        *,
        protect: Sequence[Path] = (),
        writable: Sequence[Path] = (),
    ) -> list[str] | None:
        return None

    def sandbox_mount_point(self, path: Path) -> bool:
        return False

    def fleet_args(
        self,
        role: str,
        label: str,
        permission_mode: str | None,
        *,
        sandbox: str | None = None,
        approval: str | None = None,
        approve_for_me: bool | None = None,
        native: Sequence[str] = (),
    ) -> list[str]:
        if sandbox or approval or approve_for_me:
            raise ValueError(f"{self.label} takes a permission intent, not a sandbox")
        intent = PermissionIntent.parse(permission_mode) if permission_mode else None
        intent = intent or opencode_permissions.default_intent(role)
        return list(self.permission_args(intent, role, native).args)

    def args_refusal(
        self, args: Sequence[str], *, may_prompt: bool, home: Path | None = None
    ) -> str | None:
        return None

    def label_args(self, label: str) -> LaunchPart:
        return LaunchPart()

    def resume_args(self, native_session_id: str, transcript_path: Path | None) -> list[str]:
        return ["--session", native_session_id]

    def fork_args(self, native_session_id: str, transcript_path: Path | None) -> ForkArgs | None:
        """A copy the launch makes (:mod:`opencode_sessions`), on its own account or another; none
        without its journal, which says whose it is. Its plugin tells the copy's id."""
        whose = opencode_sessions.home_of(transcript_path)
        if whose is None:
            return None
        session = self.resume_args(native_session_id, transcript_path)
        return ForkArgs((*session, opencode_launch.FORK_FLAG, str(whose)), mints_id=False)

    def copy_session(
        self,
        native_session_id: str,
        *,
        source: Path,
        target: Path,
        cwd: Path,
        binary: str,
        env: Mapping[str, str],
    ) -> SessionCopy:
        new = opencode_launch.copied(
            native_session_id, source, target, cwd=cwd, binary=binary, env=env
        )
        return SessionCopy(new, opencode_sessions.journal(target, new))

    def adoptable(self, args: Sequence[str]) -> str | None:
        if not any(executable_name(word) == self.binary for word in args):
            return None
        if option_values(args, opencode_launch.FORK_FLAG):
            return None  # still being copied: the one it is of goes on unheld
        found = option_values(args, *opencode_start.SESSION_FLAGS)
        return found[-1] if found else None

    def confined_args(
        self, commands: Sequence[str], *, files: Sequence[Path], ask: str
    ) -> list[str] | None:
        return None

    def confined_reply(
        self, payload: Mapping[str, Any], commands: Sequence[str], *, files: Sequence[Path]
    ) -> str:
        raise NotImplementedError("no opencode session is confined")

    def queue_args(self, native_session_id: str, message: str) -> list[str] | None:
        return None  # its door takes a message at work too

    def disable_native_teams(self) -> LaunchPart:
        return LaunchPart()  # it has none: a session's subagents are its own (2.7.0)

    def fleet_settings(self, home: Path, args: Sequence[str]) -> LaunchPart:
        return LaunchPart()  # every launch's settings are the fleet's too

    def settings_layer(
        self,
        settings: Mapping[str, Any],
        file: Path,
        *,
        home: Path,
        env: Mapping[str, str],
        cwd: Path,
    ) -> LaunchPart | None:
        """For :meth:`launch_line`, which puts them into the launch's one settings document."""
        return LaunchPart(env={opencode_launch.LAYER_ENV: json.dumps(settings)})

    def launch_line(self, argv: list[str], env: dict[str, str], *, home: Path) -> AgentStart:
        if home == config_home(self, Path.home(), {}):
            raise ValueError(
                f"{home} is your own opencode, which rlx starts no agent on: "
                f"{self.home_env} names the folder of an account of rlx's"
            )
        if argv[1:2] == [opencode_headless.COMMAND]:
            return opencode_headless.finish(argv, env, home=home)
        return opencode_launch.finish(argv, env, home=home)

    def unattended_env(self) -> Mapping[str, str]:
        return MappingProxyType({})

    def account_move_env(self) -> Mapping[str, str]:
        return MappingProxyType({})  # another account is another database

    def telemetry_args(self, endpoint: str, *, keep_out: Sequence[str] = ()) -> LaunchPart:
        return LaunchPart()

    def system_prompt_args(
        self, block: Path, text: str, args: Sequence[str], home: Path, *, cwd: Path
    ) -> list[str] | None:
        return None  # an agent's own system text would replace opencode's

    def skill_dirs(self, home: Path, repo: Path | None) -> SkillDirs:
        project = (repo / ".opencode" / "skills",) if repo else ()
        return SkillDirs((home / "skills",), project)

    def headless_call(
        self,
        schema: Path,
        out: Path,
        model: str | None,
        *,
        home: Path,
        cwd: Path,
        version: str | None = None,
    ) -> list[str] | None:
        """For :meth:`launch_line`, which puts the schema into the run's settings."""
        return opencode_headless.call(schema, model)

    def headless_answer(self, stdout: str, out: Path) -> object | None:
        return opencode_headless.answer(stdout)


_NO_DIALOG = {"settings": "new_settings", "plugin": "unchecked"}
"""What needs the person with nothing on the screen to answer (``services.team.NO_DIALOG``)."""


def _asked(payload: Mapping[str, Any]) -> str:
    named = payload.get("resources")
    what = [str(item) for item in named] if isinstance(named, list) else []
    if payload.get("asks") == "settings":
        return f"opencode now follows {', '.join(what)} too, which your yes was not for"
    if payload.get("asks") == "plugin":
        return (
            "opencode took rlx's plugin out, so rlx no longer checks this agent's commands or "
            "reaches it: restart the agent"
        )
    if payload.get("asks") == "refused":
        why = payload_text(payload, "why") or "no reason given"
        begins = shorten(" ".join(what), 80, placeholder=" …")
        return f"opencode refused a message rlx gave it ({why}): {begins}"
    if payload.get("asks") != "permission":
        return "opencode asks a question"
    action = payload_text(payload, "action") or "a tool"
    return f"opencode asks for approval: {action}{': ' if what else ''}{', '.join(what)}"


def _lifts_at(payload: Mapping[str, Any]) -> datetime | None:
    wait = payload.get("lifts_in_ms")
    if type(wait) is not int or not 0 < wait <= _LONGEST_LIMIT / timedelta(milliseconds=1):
        return None
    return datetime.now(tz=UTC) + timedelta(milliseconds=wait)


def _failure(payload: Mapping[str, Any]) -> str | None:
    named = payload_text(payload, "error")
    if named == _NO_MODEL:
        return "model_unavailable"
    return "rate_limit" if named in _LIMITS else named
