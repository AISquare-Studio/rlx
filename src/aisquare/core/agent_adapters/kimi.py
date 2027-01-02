"""Kimi Code CLI (npm ``@moonshot-ai/kimi-code``), rlx's third agent family.

Read on 2.9.0 (its bundle) and measured against a loopback model (``tests/test_kimi_native.py``):

- **Its home** is ``$KIMI_CODE_HOME``, else ``~/.kimi-code``. It holds ``config.toml`` (its
  settings and its hooks, ``[[hooks]]`` tables, :mod:`kimi_config`), ``tui.toml``,
  ``mcp.json`` (``mcpServers``; no flag adds a server for one session), ``AGENTS.md`` and
  ``sessions/``.
- **Its hooks** get a JSON payload on stdin, snake_case at the top (``hook_event_name``,
  ``session_id``, ``cwd``); a reply is JSON on stdout. ``hookSpecificOutput.
  additionalContext`` of ``SessionStart`` and ``UserPromptSubmit`` reaches the model,
  unseen on screen; ``permissionDecision: "deny"`` with its ``permissionDecisionReason``
  blocks, and a blocked ``Stop`` comes back to the model as a user message, once.
  A new session starts lazily: its ``SessionStart`` fires with its first prompt, not before.
- **Its sessions** are ``session_<uuid4>``. ``-S <id>`` resumes one (in its own folder);
  it forks only with a command of its own (``kimi fork``), never a flag of a launch.
- **Its permission modes**: Always Ask (``manual``, its default), Ask When Needed
  (``-y``/``--yolo``: routine edits and commands run; risky ones, questions and plans ask),
  Never Ask (``--auto``: everything runs but what a deny rule refuses) and ``--plan`` (no
  edit but the plan file; its commands as the mode has them). No sandbox: a write scope
  is the human's word, as it is Claude Code's.
- **No first prompt** on its command line: a spawn types it (``positional_prompt`` off).

- **Its screen** (KB3, :mod:`kimi_screen`): its empty prompt, a turn running, and its own
  dialogs (the approval panel, the folder-trust question, the forced upgrade), so the fleet,
  Remote and the captain read a Kimi pane as they read Codex's.

Its sessions are read off their wire journals (``transcript_reader``, ``kimi_transcript``,
KB2 of #111), its models counted as included in the Kimi plan (``PRICE_TABLE``), and its
accounts, their usage and limits by :mod:`aisquare.core.kimi_accounts` (KB2). Its telemetry
is not read yet: that slot is ``None``.
"""

from __future__ import annotations

import dataclasses
import io
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any

from aisquare.core import harness, kimi_accounts, regular_files
from aisquare.core.agent_adapters import claude_kimi, kimi_asks, kimi_config, kimi_screen
from aisquare.core.agent_adapters.lasting import fetches_aisquare, runs_aisquare
from aisquare.core.agent_adapters.types import (
    GENERIC_HOOK,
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
    EventKind,
    ForkArgs,
    HookSpec,
    HooksSwitch,
    InstallRoute,
    LastingInstall,
    LaunchPart,
    LooserMode,
    MessageDoor,
    NativeChoice,
    PermissionArgs,
    PermissionIntent,
    PriceTable,
    PromptRecord,
    ReleaseStage,
    RunningSession,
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
    package_version,
    payload_cwd,
    payload_text,
    without_options_named,
)
from aisquare.core.config import FleetSettings
from aisquare.core.process_table import PaneProcesses
from aisquare.core.shell_line import command_line

AGENT = kimi_accounts.AGENT
LABEL = "Kimi Code"
HOME_ENV = kimi_accounts.HOME_VAR
HOME = kimi_accounts.HOME_DIR
CONFIG = "config.toml"
TUI = "tui.toml"
MCP = "mcp.json"
#: The hook events it installs, each the kind it decodes to. Its ``PermissionRequest`` fires
#: as it puts an approval to the human, and its ``PermissionResult`` once they answer;
#: ``StopFailure`` ends a turn its model call failed (no ``Stop`` follows), ``Interrupt`` one
#: the human cut short. Not installed: ``PostToolUse`` (a process on every tool call),
#: ``Notification`` (its background tasks' news, never a need of the human's). Its
#: ``PreToolUse`` on ``Bash`` is :mod:`aisquare.core.agent_adapters.kimi_asks`' own
#: (:data:`ASKS_HOOK`), not an event: a force push, a remote delete or a merge asked of a
#: person first.
EVENTS: Mapping[str, EventKind] = MappingProxyType(
    {
        "SessionStart": "session_start",
        "UserPromptSubmit": "prompt",
        "Stop": "stop",
        "StopFailure": "turn_failed",
        "SessionEnd": "session_end",
        "Interrupt": "interrupt",
        "PermissionRequest": "attention",
        "PermissionResult": "tool_done",
    }
)
#: The hook that has it ask a person before a force push, a remote delete or a PR merge,
#: run as ``python -E -P -m aisquare hook kimi-asks`` (:meth:`KimiAdapter.hook_entry`).
ASKS_HOOK = HookSpec("PreToolUse", kimi_asks.HOOK, kimi_asks.TIMEOUT, kimi_asks.MATCHER)
#: The credentials it reads from its environment (its env-defined model, every ``KIMI_MODEL_*``
#: variable: the key and the rest go together, as ``KIMI_MODEL_NAME`` without its
#: ``KIMI_MODEL_API_KEY`` fails every turn; its web tools' keys; the legacy ``kimi-cli``'s): a
#: session rlx starts leaves each out, inherited or bound. It hands its whole environment to
#: every Bash command, MCP server and hook it starts (read on its source: ``buildEnv`` spreads
#: ``process.env`` under each child's own), so one let in reaches every command its agent
#: runs. rlx's native agents run on their home's sign-in and model.
CREDENTIAL_ENV = (
    "KIMI_MODEL_*",
    "KIMI_WEB_SEARCH_API_KEY",
    "KIMI_WEB_FETCH_API_KEY",
    "KIMI_API_KEY",
)
_OWN_AGENT = "main"
"""The session's own agent, as its hooks name it (``agent_id``) and its wire journal's folder
(``agents/main/wire.jsonl``; ``kimi_transcript.MAIN``). A subagent is ``agent-<n>``."""
_JOURNAL_PARTS = re.compile(r"[\\/]")


def _own_turn(kind: EventKind, payload: Mapping[str, Any]) -> bool:
    """Whether a hook's ``turn_id`` is the session's own agent's turn, as the hook says
    (``AgentEvent.own_turn``). Kimi Code 2.9.0 numbers each agent's turns apart, 0 first, and a
    subagent's hooks come under the session's id (#117, the tester's B1: a subagent's approval,
    its turn 0, read as a turn already over and was dropped). Its ``PermissionRequest`` and
    ``PermissionResult`` name their agent (``agent_id``); its ``Stop`` names its agent's wire
    journal (``agents/<agent>/wire.jsonl``); its ``Interrupt`` names neither, the session's own
    agent's as a subagent's, so it is no one's."""
    if kind in {"attention", "tool_done"}:
        return payload.get("agent_id") == _OWN_AGENT
    if kind == "stop":
        journal = payload_text(payload, "transcript_path")
        return journal is not None and _JOURNAL_PARTS.split(journal)[-3:-1] == [
            "agents",
            _OWN_AGENT,
        ]
    return False


#: Seconds, its own unit (1 to 600). Its first step waits for ``SessionStart``.
_TIMEOUTS: Mapping[EventKind, int] = MappingProxyType(
    {"session_start": 120, "prompt": 120, "stop": 30, "turn_failed": 10}
)
_TIMEOUT = 5
#: Each launch's environment: the folder trusted, the update check and its fullscreen view
#: off (the regular one keeps the pane's scrollback, which the fleet reads), its own
#: telemetry off. No dialog of its own then stands before its prompt.
LAUNCH_ENV: Mapping[str, str] = MappingProxyType(
    {
        "KIMI_CODE_TRUST_WORKSPACE": "1",
        "KIMI_CODE_NO_AUTO_UPDATE": "1",
        "KIMI_CODE_TUI_FULL_SCREEN": "0",
    }
)
#: What a launch sets in its home's files where the operator set nothing: the feedback
#: survey, its suggestion of the next prompt (``config.toml``) and the cache-expired dialog
#: (``tui.toml``) are no work's, and no variable keeps them out. Each line is marked rlx's, and a
#: disconnect takes it back out (``kimi_config.KimiHooksFile.take_back``). The suggestion, on by
#: default since 2.12.0, is a call to the model after every turn, and nobody sits at an agent's
#: window to take it; who sets it to ``true`` keeps it, as does a home that is the person's own
#: (:meth:`KimiAdapter.fleet_settings`), and its box is read right either way
#: (``kimi_screen.plain_rows``). 2.9.0 knows no such setting and passes over it.
CONFIG_DEFAULTS: Mapping[str, Any] = MappingProxyType(
    {
        "disable_feedback_survey": True,
        "prompt_prediction": MappingProxyType({"enabled": False}),
    }
)
TUI_DEFAULTS: Mapping[str, Any] = MappingProxyType({"cache_expiry_hint": False})
#: The legacy ``kimi-cli`` migration's marker: no migration prompt in a home rlx launches.
#: One rlx made is removed again by a disconnect (``kimi_config.KimiHooksFile.take_back``).
NO_MIGRATION = ".skip-migration-from-kimi-cli"
#: The flags that choose its permission mode, which a launch's own win over an intent's.
_MODE_FLAGS = frozenset({"-y", "--yolo", "--yes", "--auto-approve", "--auto", "--plan"})
#: Those that put it in a mode of their own; with none (``--plan`` is a mode beside one) it
#: runs in its home's :data:`MODE_KEY`.
_OWN_MODE_FLAGS = _MODE_FLAGS - {"--plan"}
#: Its home's setting for the mode a launch with none of :data:`_OWN_MODE_FLAGS` runs in
#: (``manual``, ``auto``, ``yolo``; none is ``manual``): the field its loaders read, any key
#: whose ``snakeToCamel`` it is (:func:`kimi_config.field`), the key it writes itself, and the
#: value that asks.
MODE_FIELD = "defaultPermissionMode"
MODE_KEY = "default_permission_mode"
ASKS = "manual"
#: Each mode as its screen names it.
MODE_NAMES: Mapping[str, str] = MappingProxyType(
    {"manual": "Always Ask", "yolo": "Ask When Needed", "auto": "Never Ask"}
)
LEAST_VERSION = "2.9.0"
"""The oldest Kimi Code rlx drives: its screens (:mod:`kimi_screen`), hooks and modes were
read and measured on 2.9.0; an older one is the doctor's and Welcome's warning."""

#: The mode each approval runs it in (``manual`` no flag, ``yolo`` ``--yolo``, ``auto``
#: ``--auto``), as :data:`MODE_KEY` and its ``/permission`` name them.
_MODE_OF: Mapping[str, str] = MappingProxyType({"ask": ASKS, "auto": "yolo", "never": "auto"})

DEFAULT_MODEL = "kimi-code/k3.1-pro"
"""The model rlx starts it on where nothing names one (:meth:`KimiAdapter.default_model`): K3.1
Pro, by the alias a signed-in home's ``config.toml`` lists it under (``[models."kimi-code/
k3.1-pro"]``, 2.10.0), passed as ``--model``. Its own default is its home's ``default_model``,
``kimi-code/kimi-for-coding`` (K2.8 Preview, thinking max) after a ``kimi login``. It takes no
thinking effort at a launch (no flag; ``KIMI_MODEL_THINKING_EFFORT`` is its env-defined
model's alone): a model runs at its home's ``[thinking] effort``, else at its own
``default_effort``, which is ``high`` for K3.1 Pro."""


def mode_words(intent: PermissionIntent, flags: Sequence[str]) -> str:
    """Its own name for the mode ``intent`` runs it in, with the flags it takes for it
    (``Always Ask``, ``Ask When Needed (--yolo)``, ``Read-only, Never Ask (--auto)``): what
    the Spawn dialog's Permission field calls each intent it offers a Kimi Code spawn."""
    name = MODE_NAMES[_MODE_OF[intent.approvals]]
    if intent.write == "read_only":
        name = f"Read-only, {name}"
    return f"{name} ({' '.join(flags)})" if flags else name


#: A session id of its own (``session_<uuid4>``): the only name read as a folder of its home.
_SESSION_ID = re.compile(r"session_[0-9a-fA-F-]+")


def session_mode(home: Path, session_id: str) -> str | None:
    """The permission mode ``session_id`` last ran in, as it records it and a resume (``-S``)
    brings it back: the last ``permission.set_mode`` of its main agent's
    ``sessions/<workdir>/<id>/agents/main/wire.jsonl`` (2.9.0, measured: ``/auto`` confirmed in
    its picker wrote ``{"type": "permission.set_mode", "agentId": "main", "mode": "auto"}``).
    ``None`` where none is recorded or it cannot be read."""
    if not _SESSION_ID.fullmatch(session_id):
        return None
    found: str | None = None
    for wire in sorted((home / "sessions").glob(f"*/{session_id}/agents/main/wire.jsonl")):
        try:
            opened = regular_files.open_regular(wire)  # a pipe there is refused, not waited on
            with io.TextIOWrapper(opened, encoding="utf-8", errors="replace") as lines:
                for line in lines:
                    if "permission.set_mode" not in line:
                        continue
                    with suppress(ValueError):
                        record = json.loads(line)
                        if (
                            isinstance(record, dict)
                            and record.get("type") == "permission.set_mode"
                            and record.get("agentId") == "main"
                            and isinstance(record.get("mode"), str)
                        ):
                            found = record["mode"]
        except OSError:
            continue
    return found


_ASKING = f'{MODE_KEY} = "{ASKS}"'


def _machine_policy() -> Path:
    """Its managed-policy folder (2.9.0's ``resolveManagedRoot``): an administrator's, whose
    ``config.toml``, ``config.d/*.toml`` and ``policy.toml`` override every home's."""
    if sys.platform == "darwin":
        return Path("/Library/Application Support/Kimi/Code")
    if sys.platform == "win32":
        return Path("C:\\Program Files", "Kimi", "Code")
    return Path("/etc/kimi/code")


def _machine_looser() -> LooserMode | None:
    """What of its machine's policy runs every home looser than asking: a
    :data:`MODE_FIELD` it pins to another mode, or a ``[permission] allowed_modes`` without
    :data:`ASKS` (``policy.toml``, whose schema takes that spelling alone and drops any
    other). The mode is read as 2.9.0's ``mergeManagedToml`` and ``transformTomlData`` read
    it: ``config.toml`` and then each of ``config.d/`` merged key by key (a key keeps its
    first place, its last value), every key whose ``snakeToCamel`` is the field, the last of
    them the one it runs on. A file that cannot be read is passed over: Kimi Code then
    refuses to start."""
    root = _machine_policy()
    merged: dict[str, Any] = {}
    origin: dict[str, Path] = {}
    for path in [root / CONFIG, *sorted((root / "config.d").glob("*.toml"))]:
        for key, value in _machine_file(path).items():
            merged[key] = value
            origin[key] = path
    pinned = kimi_config.spellings(merged, MODE_FIELD)
    if pinned and pinned[-1][1] != ASKS:
        key, value = pinned[-1]
        spelled = kimi_config.spelled(key, value)
        return LooserMode(spelled, origin[key], pinnable=False, asking=_ASKING)
    policy = root / "policy.toml"
    permission = _machine_file(policy).get("permission")
    allowed = permission.get("allowed_modes") if isinstance(permission, dict) else None
    if isinstance(allowed, list) and allowed and ASKS not in allowed:
        listed = ", ".join(json.dumps(mode) for mode in allowed)
        return LooserMode(
            f"[permission] allowed_modes = [{listed}]",
            policy,
            pinnable=False,
            asking=f"[permission] allowed_modes with {json.dumps(ASKS)}",
        )
    return None


def _machine_file(path: Path) -> dict[str, Any]:
    try:
        return kimi_config.settings(regular_files.read_regular_text(path)) if path.is_file() else {}
    except (OSError, UnicodeError, ValueError):
        return {}


class KimiHomeMode:
    """:class:`~aisquare.core.agent_adapters.types.AgentHomeMode` for Kimi Code: with no
    ``--yolo`` or ``--auto`` it starts in its home's :data:`MODE_FIELD` (2.9.0's
    ``hydrateLazyConfigDefaults``: ``config.defaultPermissionMode ?? "manual"``), which its
    own ``/yolo`` and its web settings write as :data:`MODE_KEY`, and which any key whose
    ``snakeToCamel`` it is sets too, the last in the file winning (``defaultPermissionMode =
    "auto"`` after ``default_permission_mode = "manual"`` runs Never Ask: tester's q3 on
    #833); under its machine's policy, which overrides every home's
    (:func:`_machine_looser`). No flag of its own puts it in Always Ask."""

    def looser(self, home: Path, args: Sequence[str]) -> LooserMode | None:
        if any(word in _OWN_MODE_FLAGS for word in args):
            return None
        machine = _machine_looser()
        if machine is not None:
            return machine
        path = home / CONFIG
        try:
            text = regular_files.read_regular_text(path) if path.exists() else ""
            found = kimi_config.spellings(kimi_config.settings(text), MODE_FIELD)
        except (OSError, UnicodeError, ValueError) as exc:
            return LooserMode(f"{MODE_KEY}, unread ({exc})", path, True, _ASKING)
        if not found or found[-1][1] == ASKS:  # the last spelling is the one it runs on
            return None
        key, value = found[-1]
        return LooserMode(kimi_config.spelled(key, value), path, True, _ASKING)

    def pin(self, home: Path) -> str:
        from aisquare.core import agents

        path = home / CONFIG
        # Its line ends kept; a pipe there is refused, not waited on (``regular_files``).
        text = regular_files.read_regular(path).decode("utf-8") if path.exists() else ""
        found = kimi_config.spellings(kimi_config.settings(text), MODE_FIELD)
        # Every spelling of it taken out, and one line that asks left in their place.
        body = kimi_config.with_value(text, MODE_KEY, ASKS, name=MODE_FIELD)
        if body != text:
            agents.write_settings_text(path, body.encode("utf-8"))
        # In rlx's words, as every note a spawn's receipt shows (no key as the file spells
        # it: tests/test_codex_flag_words.py); the refusal on a home of yours names the line.
        was = _mode_named(found[-1][1]) if found else "a mode rlx could not read"
        return (
            f"{LABEL} in this slot was set to {was} ({path}); rlx made the slot, so it set it "
            "to Always Ask, which this launch's intent asks for"
        )

    def resume_note(self, home: Path, args: Sequence[str], session_id: str) -> str | None:
        """2.9.0 sets a resumed session's mode from ``--yolo`` or ``--auto``
        (``applyStartupModesToResumedSession``); with neither, an ``ask`` intent's, the session
        keeps the mode it last ran in (:func:`session_mode`), over its home's: one a person
        set in its window comes back with it."""
        if any(word in _OWN_MODE_FLAGS for word in args):
            return None
        mode = session_mode(home, session_id)
        named = _mode_named(mode) if mode else "which rlx could not read"
        return (
            f"{LABEL} resumes {session_id} in the permission mode it last ran in, {named}: "
            f"{LABEL} cannot be started asking on a resume, so the session keeps its own"
        )


def _mode_named(mode: object) -> str:
    """A permission mode as Kimi Code's window names it, its value after: "Never Ask (auto)"."""
    return (
        f"{MODE_NAMES[mode]} ({mode})"
        if isinstance(mode, str) and mode in MODE_NAMES
        else (f"a mode it does not name ({mode})")
    )


def mode_now(rows: Sequence[str], session: RunningSession) -> str | None:
    """Kimi Code's ``AgentScreen.mode_now``: its Plan mode, which its footer names, and a
    permission mode a person changed since (``/permission``), which the session records
    (:func:`session_mode`): a restart passes the flag its window was started with. Started with
    none, the session keeps its own."""
    if kimi_screen.in_plan_mode(rows):
        return "it is in plan mode"
    began = next((mode for word, mode in _FLAG_MODES.items() if word in session.launched), None)
    now = session_mode(session.home, session.session_id) if began is not None else None
    if now is not None and now != began:
        return "its permission mode was changed in its window"
    return None


_FLAG_MODES: Mapping[str, str] = MappingProxyType(
    {"--yolo": "yolo", "-y": "yolo", "--auto": "auto"}
)
"""The mode each flag of a launch starts the session in."""
_SESSION_FLAGS = ("-S", "--session", "-r", "--resume")


PRICE_TABLE = PriceTable(
    claude_kimi.INCLUDED_AS_OF,
    claude_kimi.INCLUDED_SOURCE,
    MappingProxyType({}),
    claude_kimi.canonical_model,
    included=claude_kimi.included_note,
)
"""Kimi Code's prices: none. Every model its sessions run is Kimi's, its tokens included in
the Kimi plan and counted, never priced (``claude_kimi.INCLUDED``, its date and source there,
as a Kimi-backed Claude Code slot's are); a model of another provider configured in it is
unpriced. Keyed by ``claude_kimi.canonical_model`` (``kimi-code/k3.1-pro`` is ``k3.1-pro``)."""


class KimiAdapter:
    id = AGENT
    label = LABEL
    release_stage: ReleaseStage = "stable"  # out of its experimental switch in 0.10.8 (KM1)
    mark: AgentMark | None = AgentMark("⬢", on_dark="#4ADE80", on_light="#15803D")
    binary = "kimi"
    home_env = HOME_ENV
    home_name = HOME
    settings_name = CONFIG
    install_hint = "npm install -g @moonshot-ai/kimi-code"
    install_page = "https://www.kimi.com/code"
    install_routes: tuple[InstallRoute, ...] = (
        InstallRoute("npm", "npm install -g @moonshot-ai/kimi-code"),
    )
    version_args: tuple[str, ...] = ("--version",)
    hooks_off_setting = ""  # it has no setting that silences every hook
    exit_command = "/exit"
    dismiss_key = "Escape"
    key_spellings: Mapping[str, str] = MappingProxyType({})
    #: None measured: no undo key was measured on 2.9.0, so the fleet UI's pane sends nothing
    #: for ctrl+z (CZ1), never the byte that would suspend it.
    undo_key: str | None = None
    follows_colours: bool = False
    accounts: AgentAccounts | None = kimi_accounts.KimiAccounts(install_hint)
    plugin: AgentPlugin | None = None
    message_door: MessageDoor | None = None  # a message is typed at its prompt
    hook_trust: AgentHookTrust | None = None  # it runs every hook its config holds
    mcp_registration: AgentMcpRegistration | None = None  # no command of its own adds one
    hooks_file: AgentHooksFile | None = kimi_config.KimiHooksFile(
        {CONFIG: CONFIG_DEFAULTS, TUI: TUI_DEFAULTS},
        (NO_MIGRATION,),
        (kimi_accounts.PROFILE_FILE,),
    )
    home_mode: AgentHomeMode | None = KimiHomeMode()
    telemetry_reader: TelemetryReader | None = None
    price_table: PriceTable | None = PRICE_TABLE
    screen: AgentScreen | None = dataclasses.replace(kimi_screen.SCREEN, mode_now=mode_now)
    model_flags: tuple[str, ...] = ("--model", "-m")
    effort_levels: tuple[str, ...] = ()
    capabilities = AgentCapabilities(
        hooks=(
            *(
                HookSpec(event, GENERIC_HOOK, _TIMEOUTS.get(kind, _TIMEOUT))
                for event, kind in EVENTS.items()
            ),
            ASKS_HOOK,
        ),
        hook_names_home=True,
        least_version=LEAST_VERSION,
        strict_hooks_file=True,
        hooks_before_launch=True,
        approves_for_me=True,
        resumes_at_its_prompt=True,
        launches_trusted=True,
        orders_its_turns=True,
        command_prefixes=("/", "!"),
        tool_shell_env="KIMI_CODE_SESSION_ID",
        tool_shell_vars=("KIMI_CODE_WORKSPACE_ID",),
        tool_child_secrets=CREDENTIAL_ENV,
        launch_inputs=(HOME,),
        switch_options=frozenset({"-y", "--yolo", "--yes", "--auto-approve", "--auto", "--plan"}),
        value_options=frozenset({"-m", "--model", "--add-dir", "--skills-dir", "--agent"}),
    )

    @property
    def model_list(self) -> AgentModelList:
        from aisquare.core.agent_adapters.kimi_models import KimiModels

        return KimiModels(CONFIG, DEFAULT_MODEL)

    @property
    def transcript_reader(self) -> AgentTranscript:
        """Its wire journals (``kimi_transcript``, KB2 of #111): loaded when asked, by Remote
        and at a turn's end for its tokens, as Claude Code's reader is."""
        from aisquare.core.agent_adapters.kimi_transcript import TRANSCRIPT

        return TRANSCRIPT

    def config_dir(self, home: Path, env: Mapping[str, str], explicit: Path | None = None) -> Path:
        return config_home(self, home, env, explicit)

    def upgrade_hint(self, binary: str) -> str:
        return self.install_hint

    def layout_version(self, binary: str) -> str | None:
        return package_version(binary)

    def hooks_switch(
        self, home: Path, settings_path: Path, args: Sequence[str] = ()
    ) -> HooksSwitch | None:
        return None

    def hook_entry(self, spec: HookSpec, command: str) -> dict[str, Any]:
        """``{"type": "command", "command", "timeout"}``, seconds: one ``[[hooks]]`` table
        once :mod:`kimi_config` writes it. Its program is this interpreter's ``-P -m
        aisquare`` (:func:`selfcli.argv_for`), never the console script: a hook that ends with
        2 is a hook's no to Kimi Code, and 2 is how Python ends on a script that is away, as
        ours is for a moment while rlx is replaced by a newer one. 2.9.0 then never ended the
        turn. A module that is away ends with 1, and the turn goes on.

        :data:`ASKS_HOOK`'s has ``-E`` too (:func:`selfcli.isolated_argv_for`):
        ``aisquare.__main__`` runs it before the CLI is imported, as it runs before every
        Bash call, and ``-E`` keeps a ``PYTHONPATH`` the agent's work sets from naming
        another ``aisquare`` for it."""
        return command_entry(spec, _by_module(command, spec.command))

    def lasting_installs(self, home: Path) -> tuple[LastingInstall, ...]:
        """The servers of ``home``'s ``mcp.json`` that run aisquare. It has no command that
        takes one out: the removal is its built-in ``/mcp-config`` skill, told so in a
        ``kimi`` aimed at the home."""
        from aisquare.core import agents

        file = agents.dir_identity(home / MCP)
        servers = agents.read_json(file).get("mcpServers")
        return tuple(
            LastingInstall(
                self.id,
                "mcp",
                str(name),
                file,
                home,
                f"{HOME_ENV}={command_line([str(home)])} kimi (at its prompt: "
                f"/mcp-config remove {name})",
                fetches=fetches_aisquare(spec),
            )
            for name, spec in (servers.items() if isinstance(servers, dict) else ())
            if runs_aisquare(spec)
        )

    def decode_event(self, payload: Mapping[str, Any]) -> AgentEvent | None:
        event = payload_text(payload, "hook_event_name") or ""
        kind = EVENTS.get(event)
        if kind is None:
            return None
        turn = payload.get("turn_id")
        message = None
        if kind == "turn_failed":
            message = payload_text(payload, "error_message")
        elif kind == "attention":
            action = payload_text(payload, "action")
            message = f"{self.label} asks for approval: {action}" if action else None
        return AgentEvent(
            kind,
            payload_text(payload, "session_id"),
            cwd=payload_cwd(payload),
            own_turn=_own_turn(kind, payload),
            prompt=_prompt_text(payload.get("prompt")) if kind == "prompt" else None,
            transcript_path=payload_text(payload, "transcript_path"),
            model=payload_text(payload, "model"),
            source=payload_text(payload, "source"),
            reason=payload_text(payload, "reason"),
            stop_hook_active=payload.get("stop_hook_active") is True,
            turn_id=str(turn) if isinstance(turn, int | str) and str(turn) else None,
            error=_failure(payload) if kind == "turn_failed" else None,
            message=message,
        )

    def encode_reply(self, kind: EventKind, reply: str | None) -> str:
        """JSON only: context as ``hookSpecificOutput.additionalContext`` (the model reads it,
        the screen shows none), a stop that keeps the turn going as a denial with its
        reason, which comes back to the model as a user message."""
        if not reply:
            return ""
        import json

        if kind == "stop":
            output = {"permissionDecision": "deny", "permissionDecisionReason": reply}
            return json.dumps({"hookSpecificOutput": output})
        return json.dumps({"hookSpecificOutput": {"additionalContext": reply}})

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

        return resolve_model(self.id, role, env=env, effort=effort, default=self.default_model())

    def default_model(self, home: Path | None = None) -> str | None:
        """:data:`DEFAULT_MODEL`; in ``home``, only where its ``config.toml`` lists it. Kimi
        Code lists the models of the account a home is signed in to, and refuses to run a
        prompt on one it does not list (2.10.0, measured: ``Model "kimi-code/k3.1-pro" is not
        configured in config.toml.``), so a home without it starts on its own default."""
        if home is None:
            return DEFAULT_MODEL
        try:
            text = regular_files.read_regular_text(home / CONFIG)
            models = kimi_config.settings(text).get("models")
        except (OSError, UnicodeError, ValueError):
            return None
        return DEFAULT_MODEL if isinstance(models, dict) and DEFAULT_MODEL in models else None

    def mcp_args(
        self, executable: str, args: list[str], env_vars: list[str] | None = None
    ) -> LaunchPart:
        """A server only from its ``mcp.json`` (no flag adds one for a session): the
        launch's settings layer writes it into the home's (:meth:`settings_layer`). Its
        stdio servers inherit its whole environment, so no variable is named."""
        return LaunchPart(settings={MCP: {"aisquare": {"command": executable, "args": args}}})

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
        """``args`` with each model Kimi retired (K3) the id Kimi names in its place
        (``claude_kimi.replacement``), as a Kimi-backed Claude Code slot runs it and a saved
        setting reads it (``config``): typed on a launch's line too, it runs that one, and
        :meth:`role_defaults` says so."""
        out = list(args)
        for item in option_occurrences(out, *self.model_flags):
            current = claude_kimi.replacement(item.value)
            if current is not None:
                out[item.value_index] = item.prefix + current
        return out

    def native_choice(self, args: Sequence[str]) -> NativeChoice:
        models = option_values(args, *self.model_flags)
        model = models[-1] if models else None
        return NativeChoice(claude_kimi.replacement(model) or model)

    def validate(self, model: str | None, effort: str | None) -> None:
        if effort is not None:
            raise BadEffortError(f"{self.label} takes no effort: its model's thinking is its own")

    def claims_model(self, model: str) -> bool:
        """Kimi's models, by THE predicate (``claude_kimi.is_kimi_model``, #784's N1). Claude
        Code claims them too (it runs one on a Kimi-backed slot), so ``model_owner`` names
        neither: a bare ``--model k3.1-pro`` never moves to this beta agent by itself.
        ``kimi_routing`` places it (decision 105): Claude Code on an enabled Kimi-backed slot
        first, this agent where its default, a role binding or ``--agent`` names it, or where
        only a slot of its own is enabled."""
        return claude_kimi.is_kimi_model(model)

    def effort_alias(self, effort: str) -> str:
        return effort.strip().lower()

    def instruction_files(self, home: Path, cwd: Path | None) -> tuple[Path, ...]:
        """``AGENTS.md`` in its home, then ``.kimi-code/AGENTS.md`` and ``AGENTS.md`` in each
        folder from the checkout's root down to ``cwd`` (``cwd`` alone outside one)."""
        if cwd is None:
            return (home / "AGENTS.md",)
        start = cwd.resolve()
        ancestors = [start, *start.parents]
        root = next((f for f in ancestors if os.path.exists(f / ".git")), None)
        folders = reversed(ancestors[: ancestors.index(root) + 1]) if root is not None else [start]
        found = [home / "AGENTS.md"]
        for folder in folders:
            found += [folder / HOME / "AGENTS.md", folder / "AGENTS.md"]
        return tuple(found)

    def browser_tools(self, home: Path) -> list[str] | None:
        return []

    def role_defaults(self, role: str, *, binary: str, args: Sequence[str]) -> harness.RoleDefaults:
        """No flags of its own; a note for each model ``args`` name that Kimi retired, which
        runs as the one Kimi names in its place (:meth:`native_args`)."""
        named = (value.strip() for value in option_values(args, *self.model_flags))
        retired = dict.fromkeys(model for model in named if claude_kimi.replacement(model))
        return harness.RoleDefaults(notes=[claude_kimi.retired_said(model) for model in retired])

    def first_prompts_since(
        self, home: Path, cwd: Path, since: datetime, pane: PaneProcesses
    ) -> PromptRecord | None:
        return None

    def tool_policy(
        self,
        role: str,
        *,
        binary: str,
        args: Sequence[str],
        fleet: FleetSettings,
        effort: str | None = None,
    ) -> harness.ToolPolicy:
        return harness.withheld_policy(role, binary, fleet, why="runs Kimi Code")

    def model_args(self, model: str | None, effort: str | None) -> list[str]:
        self.validate(model, effort)
        return ["--model", model] if model else []

    def merged_args(self, under: Sequence[str], over: Sequence[str]) -> list[str]:
        return without_options_named(under, over, once=(("--model", "-m"),))

    def permission_args(
        self, intent: PermissionIntent, role: str, native: Sequence[str] = ()
    ) -> PermissionArgs:
        flags = self._permission_flags(intent, native)
        # Read-only is no mode of its own: whichever mode runs, the launch's own flag's too,
        # its hook refuses its file-writing tools where this is set (``kimi_asks``).
        env = {kimi_asks.READ_ONLY_ENV: "1"} if intent.write == "read_only" else {}
        if any(word in _MODE_FLAGS for word in native):
            return PermissionArgs(tuple(flags), env=env)  # the launch's own flag names its mode
        return PermissionArgs(tuple(flags), named=mode_words(intent, flags), env=env)

    def held_back(self, folder: Path, home: Path) -> tuple[str, ...]:
        return ()  # it asks whether to trust a folder itself

    def default_intent(self, role: str) -> PermissionIntent | None:
        """Never Ask (``--auto``), so an agent nobody watches never waits on an ask: a
        reviewer's read-only (``read_only:never``), any other role's ``full:never``. Its deny
        rules hold there as in every mode: a force push, a remote delete, a merge and a
        repository delete are refused (``kimi_asks``), as nobody answers an ask."""
        write: WriteScope = "read_only" if harness.only_reads(role) else "full"
        return PermissionIntent(write, "never")

    def _permission_flags(self, intent: PermissionIntent, native: Sequence[str]) -> list[str]:
        """Its mode for the intent: ``ask`` no flag (Always Ask, its home's
        ``default_permission_mode``, which a spawn keeps at asking: :class:`KimiHomeMode`),
        ``auto`` Ask When Needed (``--yolo``: it judges what is routine), ``never`` Never Ask
        (``--auto``), which runs everything a deny rule does not refuse. ``read_only`` is no
        flag: every mode takes it (:meth:`permission_args`'s ``env``), never its Plan mode
        (``--plan``), which waits for a person to approve a plan in every mode. Refused
        where it has no mode: ``workspace:never`` (its Never Ask keeps to no workspace). A
        mode flag of the launch's own wins."""
        if intent.approvals == "never" and intent.write == "workspace":
            raise ValueError(
                f"{self.label}'s Never Ask (--auto) runs every command, inside the workspace "
                f"or not: {intent} has no mode of its; use workspace:auto, or full:never"
            )
        if any(word in _MODE_FLAGS for word in native):
            return []
        return {"ask": [], "auto": ["--yolo"], "never": ["--auto"]}[intent.approvals]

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
        return False  # no sandbox: it makes no mount point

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
        intent = intent or self.default_intent(role) or PermissionIntent.for_role(role)
        return list(self.permission_args(intent, role, native).args)

    def args_refusal(
        self, args: Sequence[str], *, may_prompt: bool, home: Path | None = None
    ) -> str | None:
        return None

    def label_args(self, label: str) -> LaunchPart:
        return LaunchPart()  # no title of its own to set

    def resume_args(self, native_session_id: str, transcript_path: Path | None) -> list[str]:
        return ["-S", native_session_id]

    def fork_args(self, native_session_id: str, transcript_path: Path | None) -> ForkArgs | None:
        """None: it forks with a command of its own (``kimi fork <id>``, which names the new
        session), never with a launch's flags."""
        return None

    def copy_session(
        self,
        native_session_id: str,
        *,
        source: Path,
        target: Path,
        cwd: Path,
        binary: str,
        env: Mapping[str, str],
    ) -> SessionCopy | None:
        return None

    def adoptable(self, args: Sequence[str]) -> str | None:
        """``kimi -S <id>``, as :meth:`resume_args` writes it (``--session``, its
        ``-r``/``--resume`` too). Its process runs under node: the word that names it is
        its binary's, ``kimi``, or the bundle's path."""
        if not any(_runs_kimi(word) for word in args):
            return None
        found = option_values(args, *_SESSION_FLAGS)
        return found[-1] if found else None

    def confined_args(
        self, commands: Sequence[str], *, files: Sequence[Path], ask: str
    ) -> list[str] | None:
        """``None``: no Kimi Code session is held to a few commands and files (never measured),
        so *Your week*'s agent is not started on it, as on Codex."""
        return None

    def confined_reply(
        self, payload: Mapping[str, Any], commands: Sequence[str], *, files: Sequence[Path]
    ) -> str:
        raise NotImplementedError("no Kimi Code session is confined")  # `hook held` refuses

    def queue_args(self, native_session_id: str, message: str) -> list[str] | None:
        return None

    def disable_native_teams(self) -> LaunchPart:
        """Its swarm mode off (``KIMI_CODE_SWARM``, off unless set): the fleet is the team."""
        return LaunchPart(env={"KIMI_CODE_SWARM": "0"})

    def fleet_settings(self, home: Path, args: Sequence[str]) -> LaunchPart:
        """:data:`LAUNCH_ENV`, and :data:`CONFIG_DEFAULTS` and :data:`TUI_DEFAULTS` in its
        home's files where the operator set none (:meth:`settings_layer`). Those of
        ``config.toml`` only in a home rlx made: the person's own (``~/.kimi-code``) is the one
        they start ``kimi`` in themselves, and there its box is read right with a suggestion in
        it. The cache-expired dialog is kept out of either: it opens over a line sent after a
        long rest, which is how a tell arrives."""
        from aisquare.core import claude_accounts

        settings = {TUI: _as_dicts(TUI_DEFAULTS)}
        if claude_accounts.managed_slot(home, self.id) is not None:
            settings = {CONFIG: _as_dicts(CONFIG_DEFAULTS), **settings}
        return LaunchPart(env=dict(LAUNCH_ENV), settings=settings)

    def settings_layer(
        self,
        settings: Mapping[str, Any],
        file: Path,
        *,
        home: Path,
        env: Mapping[str, str],
        cwd: Path,
    ) -> LaunchPart | None:
        """Its home's own files, for it has no layer of a launch's: each of ``config.toml``'s
        and ``tui.toml``'s keys written where the operator's file sets none (a note for each
        it keeps), ``mcp.json``'s servers by name, and its legacy migration's marker. A file
        it cannot keep as it was is left, with a note. First, rlx's own ``kimi-asks`` hook in
        ``config.toml`` is given today's matcher where a release wrote an older one
        (:meth:`_asks_hook_current`); a read-only agent (``env``'s
        ``kimi_asks.READ_ONLY_ENV``) is refused where that hook would not see its
        file-writing tools, as nothing else keeps it from writing."""
        from aisquare.core import agents

        unknown = set(settings) - {CONFIG, TUI, MCP}
        if unknown:
            raise ValueError(f"{self.label} has no settings layer for {sorted(unknown)}")
        notes: list[str] = []
        home.mkdir(parents=True, exist_ok=True)
        current = self._asks_hook_current(home, notes)
        if kimi_asks.read_only(env) and not current:
            from aisquare.core import program

            raise ValueError(
                f"{self.label} is not started read-only in {home}: rlx's hook there, which "
                "keeps a read-only agent's Write and Edit tools from changing a file, is "
                "missing or does not match them"
                + program.shell_advice(
                    f"; `{program.words('agents', 'connect', self.id)} --config-dir {home}` "
                    "installs it"
                )
            )
        for name in (CONFIG, TUI):
            wanted = settings.get(name)
            if not wanted:
                continue
            path = home / name
            try:
                made = not os.path.lexists(path)
                text = (  # its line ends kept
                    regular_files.read_regular(path).decode("utf-8") if path.exists() else ""
                )
                body, kept = kimi_config.with_defaults(text, wanted, mark=True)
                if body != text:
                    agents.write_settings_text(path, body.encode("utf-8"))
                    if made:  # rlx's own, which a disconnect removes once it holds nothing
                        agents.record_made(path)
            except (OSError, UnicodeError, ValueError) as exc:
                notes.append(f"{self.label}'s {path} is left as it is ({exc})")
                continue
            notes += [f"{self.label}'s {key} is left as {path} sets it" for key in kept]
        servers = settings.get(MCP)
        if servers:
            path = home / MCP
            try:
                text = regular_files.read_regular_text(path) if path.exists() else ""
                body = kimi_config.with_servers(text, servers)
                if body != text:
                    agents.write_settings_text(path, body.encode("utf-8"))
            except (OSError, UnicodeError, ValueError) as exc:
                notes.append(f"{self.label}'s {path} is left as it is, no aisquare server ({exc})")
        marker = home / NO_MIGRATION
        if not os.path.lexists(marker):
            with suppress(OSError):
                marker.touch()
                agents.record_made(marker)  # a disconnect removes it, still empty
        # The session reads the very files written here.
        return LaunchPart(env={HOME_ENV: str(home)}, notes=tuple(notes))

    def _asks_hook_current(self, home: Path, notes: list[str]) -> bool:
        """Whether ``home``'s ``config.toml`` holds rlx's ``kimi-asks`` hook with today's
        matcher (``kimi_asks.MATCHER``), after writing that matcher into one a release
        installed with an older (``^Bash$``, before a read-only agent's Write and Edit went
        through it): rlx's own table, in a home that is connected already, so no home is
        connected here that was not. ``False`` for no such hook, or a file left as it was."""
        from aisquare.core import agents

        path = home / CONFIG
        try:
            text = regular_files.read_regular(path).decode("utf-8")  # its line ends kept
            body = kimi_config.with_asks_matcher(text, kimi_asks.MATCHER)
            if body != text:
                agents.write_settings_text(path, body.encode("utf-8"))
                notes.append(
                    f"{self.label}'s hook in {path} now matches its Write and Edit tools too"
                )
        except (OSError, UnicodeError, ValueError):
            return False
        matchers = kimi_config.asks_matchers(body)
        return bool(matchers) and all(matcher == kimi_asks.MATCHER for matcher in matchers)

    def launch_line(self, argv: list[str], env: dict[str, str], *, home: Path) -> AgentStart:
        return AgentStart(argv)

    def unattended_env(self) -> Mapping[str, str]:
        """None beyond every launch's (:data:`LAUNCH_ENV`): its survey and cache-expired
        dialog are kept out by the home's files (:meth:`fleet_settings`)."""
        return MappingProxyType({})

    def account_move_env(self) -> Mapping[str, str]:
        """None: a Kimi Code session is resumed only under the ``KIMI_CODE_HOME`` it ran under
        (``capabilities.resumes_across_homes``); a hand-over starts fresh with the brief, so
        no login it began on is asked about."""
        return MappingProxyType({})

    def telemetry_args(self, endpoint: str, *, keep_out: Sequence[str] = ()) -> LaunchPart:
        return LaunchPart()

    def system_prompt_args(
        self, block: Path, text: str, args: Sequence[str], home: Path, *, cwd: Path
    ) -> list[str] | None:
        return None

    def skill_dirs(self, home: Path, repo: Path | None) -> SkillDirs:
        """Its home's ``skills`` and the user's ``~/.agents/skills``; a repository's
        ``.kimi-code/skills`` and ``.agents/skills``. The user's home is the agents layer's
        (``agents.home()``), as Codex's ``.agents/skills`` is: one folder, named once."""
        from aisquare.core import agents

        user = (home / "skills", agents.home() / ".agents" / "skills")
        project = (repo / HOME / "skills", repo / ".agents" / "skills") if repo else ()
        return SkillDirs(user, project)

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
        return None

    def headless_answer(self, stdout: str, out: Path) -> object | None:
        return None


def _as_dicts(settings: Mapping[str, Any]) -> dict[str, Any]:
    """``settings`` with each mapping in it a ``dict`` of its own: what JSON can write."""
    return {
        key: _as_dicts(value) if isinstance(value, Mapping) else value
        for key, value in settings.items()
    }


def _by_module(command: str, hook: str) -> str:
    """``command`` (``<aisquare> hook <hook> …``) with this interpreter's ``-m aisquare`` as its
    program (:meth:`KimiAdapter.hook_entry`); as it was where it names no such hook, or, but for
    :data:`ASKS_HOOK`'s, runs the module already."""
    from aisquare.core import selfcli
    from aisquare.core.agents import quote_hook_word

    head, said, tail = command.rpartition(f" hook {hook}")
    if not said or not head:
        return command
    asks = hook == kimi_asks.HOOK
    if not asks and head.endswith(" -m aisquare"):
        return command
    invoke = selfcli.isolated_argv_for if asks else selfcli.argv_for
    return " ".join(quote_hook_word(word) for word in invoke([])) + said + tail


def _failure(payload: Mapping[str, Any]) -> str | None:
    """The error a ``StopFailure`` names, as a ``turn_failed`` event says it: ``rate_limit``
    for the quota Kimi ran out of (``kimi_accounts.QUOTA_ERROR``, measured on 2.9.0: never
    retried, the turn failed), as Claude Code's ``StopFailure`` says a usage limit, so the
    session parks ``limited`` and its slot takes a limit mark; any other its own name."""
    named = payload_text(payload, "error_type")
    return "rate_limit" if named == kimi_accounts.QUOTA_ERROR else named


def _prompt_text(prompt: object) -> str | None:
    """``UserPromptSubmit``'s ``prompt``: a list of content parts, its text the text parts'
    (a plain string read as it is)."""
    if isinstance(prompt, str):
        return prompt or None
    if not isinstance(prompt, list):
        return None
    text = "".join(
        part["text"]
        for part in prompt
        if isinstance(part, dict)
        and part.get("type") == "text"
        and isinstance(part.get("text"), str)
    )
    return text or None


def _runs_kimi(word: str) -> bool:
    name = executable_name(word)
    return name == AGENT or word.replace("\\", "/").endswith(
        "/@moonshot-ai/kimi-code/dist/main.mjs"
    )
