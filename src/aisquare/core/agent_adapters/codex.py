"""Codex CLI integration, tested on 0.164.0 and 0.162.1; native hooks keep the real terminal UI."""

import json
import math
import os
import re
import stat
import sys
import tomllib
from collections.abc import Mapping, Sequence
from contextlib import suppress
from datetime import datetime
from itertools import takewhile
from pathlib import Path
from types import MappingProxyType
from typing import Any

from aisquare.core import harness
from aisquare.core import program as prog
from aisquare.core.agent_adapters import codex_config, codex_mounts
from aisquare.core.agent_adapters.codex_shared import SHARE_PARTS
from aisquare.core.agent_adapters.mcp_servers import DEVTOOLS_NAME, DEVTOOLS_PACKAGE, CodexMcp
from aisquare.core.agent_adapters.transcripts import record_time
from aisquare.core.agent_adapters.types import (
    ROLES_IN_SETTINGS,
    AgentCapabilities,
    AgentEvent,
    AgentMark,
    AgentModelList,
    AgentScreen,
    AgentStart,
    AgentTranscript,
    AskedQuestion,
    BadEffortError,
    CompactCommand,
    EventKind,
    ForkArgs,
    HookPlace,
    HookSpec,
    HooksSwitch,
    HookTrustError,
    HookTrustLeft,
    InstallRoute,
    LastingInstall,
    LaunchPart,
    MessageDoor,
    NativeChoice,
    PermissionArgs,
    PermissionIntent,
    PluginInstall,
    PriceTable,
    PromptRecord,
    ReleaseStage,
    RunningSession,
    SandboxWrites,
    ScreenPrompt,
    SessionCopy,
    SkillDirs,
    TelemetryReader,
    Vocabulary,
    WriteScope,
    _before_separator,
    block_reply,
    command_entry,
    config_assignment,
    config_home,
    executable_name,
    is_config_assignment,
    option_occurrences,
    option_values,
    package_version,
    payload_cwd,
    payload_text,
    rewrite_option_values,
    store_dir,
    store_read_only,
    without_options_named,
)
from aisquare.core.codex_accounts import CodexAccounts, _records_from_end, approvals_reviewer
from aisquare.core.config import FleetSettings
from aisquare.core.paths import expand_user
from aisquare.core.pricing import Price
from aisquare.core.process_table import PaneProcesses

#: ``model_reasoning_effort`` levels Codex names (0.162.1). Which of them a model
#: takes is Codex's to say, so another level is passed through with a note.
REASONING_EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max", "ultra")
#: The one shared effort name Codex lacks: ``ultracode`` is Claude Code's ``max``
#: plus workflow orchestration, of which Codex takes the level alone.
EFFORT_ALIASES = {"ultracode": "max"}
#: ``approval_policy`` values the CLI takes: ``untrusted`` is gone, ``on-failure``
#: deprecated, and the granular table is config-only.
APPROVAL_POLICIES = ("on-request", "never")
#: Options that settle the sandbox or approvals, which ``--approve-for-me`` cannot
#: be combined with (Codex refuses the launch).
_APPROVAL_SWITCHES = frozenset(
    {"--approve-for-me", "--dangerously-bypass-approvals-and-sandbox", "--yolo"}
)
#: rlx's own effort flag (Claude Code's), which Codex takes as ``-c model_reasoning_effort``
#: (:meth:`CodexAdapter.native_args`).
EFFORT_FLAG = harness.EFFORT_FLAG
_NO_TOOL_LISTS = "Codex has no tool lists; its sandbox and approvals decide what its tools may do"
_BROWSER = "Codex's browser is its own browser_use feature, not Chrome"
_SESSIONS = "Codex resumes and forks with its own commands, which rlx's Restart and Fork give it"
_SYSTEM_PROMPT = (
    "Codex's developer_instructions replace its instructions, rlx's persona among them, rather "
    "than add to them"
)
_MCP_SERVERS = "Codex's MCP servers are its config's mcp_servers table"
_REMOTE_CONTROL = "Codex has no Remote Control"
_SETTINGS = "Codex's settings are its config.toml, a --profile and -c key=value"
_PRINT_MODE = (
    "Codex runs without a window only as its exec command, which a fleet window never runs"
)
#: Claude Code's flags (its adapter's ``capabilities``) that Codex has no equivalent for, or
#: one it reads differently, each with why (:meth:`CodexAdapter.args_refusal`). Its
#: ``--effort`` is mapped (:data:`EFFORT_FLAG`); ``--model``/``-m`` and one ``--add-dir``
#: folder are Codex's too, with the same meaning; ``-c`` and ``-p`` are :data:`SHARED_SHORT`.
FOREIGN_FLAGS: Mapping[str, str] = MappingProxyType(
    {
        "--allowedTools": _NO_TOOL_LISTS,
        "--allowed-tools": _NO_TOOL_LISTS,
        "--disallowedTools": _NO_TOOL_LISTS,
        "--disallowed-tools": _NO_TOOL_LISTS,
        "--tools": _NO_TOOL_LISTS,
        "--permission-mode": (
            "Codex's permissions are the role's sandbox and approval_policy settings"
        ),
        "--dangerously-skip-permissions": (
            "Codex's nearest, --dangerously-bypass-approvals-and-sandbox, drops its sandbox too; "
            "choose that in the role's sandbox and approval_policy settings"
        ),
        "--chrome": _BROWSER,
        "--no-chrome": _BROWSER,
        "--resume": _SESSIONS,
        "-r": _SESSIONS,
        "--continue": _SESSIONS,
        "--session-id": _SESSIONS,
        "--fork-session": _SESSIONS,
        "--append-system-prompt": _SYSTEM_PROMPT,
        "--append-system-prompt-file": _SYSTEM_PROMPT,
        "--system-prompt": _SYSTEM_PROMPT,
        "--mcp-config": _MCP_SERVERS,
        "--strict-mcp-config": _MCP_SERVERS,
        "--settings": _SETTINGS,
        "--setting-sources": _SETTINGS,
        "--name": "Codex shows no session name",
        "--remote-control": _REMOTE_CONTROL,
        "--rc": _REMOTE_CONTROL,
        "--verbose": "Codex has no verbose switch",
        "--print": _PRINT_MODE,
        "--output-format": _PRINT_MODE,
        "--input-format": _PRINT_MODE,
        "--json-schema": _PRINT_MODE,
        "--max-turns": _PRINT_MODE,
        "--no-session-persistence": _PRINT_MODE,
        "--bare": _PRINT_MODE,
    }
)
#: Where the app chooses what Codex's permissions are: the role's Sandbox and Approval rows.
IN_THE_ROLES = f"choose the role's sandbox and approval in {ROLES_IN_SETTINGS}"
#: Each reason of :data:`FOREIGN_FLAGS` as the app and the phone say it (R13; validator #5592,
#: gap 3): the flag the person typed is named, Codex's own flags and its settings' keys never
#: are, and the permission flags say where in rlx the sandbox and approval are chosen.
APP_REASONS: Mapping[str, str] = MappingProxyType(
    {
        _NO_TOOL_LISTS: f"Codex has no tool lists; its sandbox and approval decide what its "
        f"tools may do: {IN_THE_ROLES}",
        FOREIGN_FLAGS["--permission-mode"]: "Codex has a sandbox and an approval policy "
        f"instead: {IN_THE_ROLES}",
        FOREIGN_FLAGS["--dangerously-skip-permissions"]: "Codex's nearest, a full-access sandbox "
        f"that never asks, drops its sandbox too: {IN_THE_ROLES}",
        _BROWSER: "Codex has a browser of its own, not Chrome",
        _SESSIONS: "Codex resumes and forks its own way, which rlx's Restart and Fork do for it",
        _SYSTEM_PROMPT: "a system prompt replaces Codex's instructions, rlx's persona among "
        "them, rather than adding to them",
        _MCP_SERVERS: "Codex's MCP servers are set in Codex's own settings",
        _SETTINGS: "Codex's settings are its own config and profiles",
        _REMOTE_CONTROL: _REMOTE_CONTROL,
        FOREIGN_FLAGS["--name"]: FOREIGN_FLAGS["--name"],
        FOREIGN_FLAGS["--verbose"]: FOREIGN_FLAGS["--verbose"],
        _PRINT_MODE: "Codex answers without a window only in a way a fleet window never runs",
    }
)
#: The short spellings Claude Code and Codex share, each Claude Code's switch and the value that
#: makes it Codex's option: ``-c key=value`` is Codex's config and ``-p <name>`` its profile;
#: given none, the word is Claude Code's ``--continue`` or ``--print``.
SHARED_SHORT: Mapping[str, str] = MappingProxyType({"-c": "--continue", "-p": "--print"})
#: A Codex profile's name: a word after ``-p`` with spaces or quotes is a prompt, a flag none.
_PROFILE_NAME = re.compile(r"\w[\w.-]*")
#: Its model option's spellings (``CodexAdapter.model_flags``).
MODEL_FLAGS = ("--model", "-m")
#: The options with a value Codex refuses given twice, each with its spellings: 0.164.0 does
#: not start on ``-m a --model b`` ("error: the argument '--model <MODEL>' cannot be used
#: multiple times"), nor on any of these doubled (measured). ``-c``, ``--enable``,
#: ``--disable``, ``--add-dir`` and ``--image`` repeat.
TAKEN_ONCE = (
    MODEL_FLAGS,
    ("--profile", "-p"),
    ("--sandbox", "-s"),
    ("--ask-for-approval", "-a"),
    ("--cd", "-C"),
    ("--local-provider",),
    ("--remote",),
    ("--remote-auth-token-env",),
)
#: The switches Codex refuses given twice (0.164.0, measured: ``--search --search``), each
#: with its spellings.
SWITCHED_ONCE = (
    ("--oss",),
    ("--strict-config",),
    ("--approve-for-me",),
    ("--dangerously-bypass-approvals-and-sandbox", "--yolo"),
    ("--dangerously-bypass-hook-trust",),
    ("--worktree",),
    ("--search",),
    ("--no-alt-screen",),
    ("--no-daemon",),
)
#: The features whose tools :meth:`CodexAdapter.tools_only_args` switches off (with
#: ``web_search="disabled"``), by their names in ``codex features list``. Measured on 0.162.1:
#: ``exec`` offers ``exec_command``, ``write_stdin``, ``request_user_input``, ``view_image``,
#: the multi-agent and goal tools and ``web_search``; with these off, the request offers
#: ``request_user_input``, which no feature switches off and which says it is only
#: available in Plan mode, and, beside an MCP server, Codex's three readers of MCP
#: resources (``list_mcp_resources``, ``list_mcp_resource_templates``, ``read_mcp_resource``).
#: ``worktrees`` is the TUI's (:data:`TUI_TOOLS_SERVER`): it switches that off on 0.162.1, and
#: on 0.164.0, where the feature is "removed" and always on, it is accepted and does nothing.
#: ``unified_exec`` is accepted and stays on from 0.164.0 (only Codex's managed requirements
#: switch it off); its ``exec_command`` and ``write_stdin`` come only with ``shell_tool``.
TOOL_FEATURES = (
    "shell_tool",
    "unified_exec",
    "view_image",
    "multi_agent",
    "goals",
    "apps",
    "plugins",
    "browser_use",
    "computer_use",
    "sleep_tool",
    "tool_suggest",
    "skill_search",
    "in_app_browser",
    "image_generation",
    "worktrees",
)
#: The MCP server Codex's TUI starts for itself, whose tools every TUI session is offered as
#: ``mcp__codex_worktrees`` (``create_worktree``, ``list_worktrees``, …; ``exec`` offers none).
#: A server of that name in the config "owns the TUI tools namespace", and the TUI starts
#: none: one switched off leaves it no tool, measured on 0.162.1 and on 0.164.0, where
#: ``--disable worktrees`` leaves it in and ``enabled=false`` alone is refused ("invalid
#: transport", the name being no layer's).
TUI_TOOLS_SERVER = "codex_worktrees"
#: Every tool feature switched off (:data:`TOOL_FEATURES`), and web search.
_TOOLS_OFF = (
    *(arg for feature in TOOL_FEATURES for arg in ("--disable", feature)),
    "-c",
    'web_search="disabled"',
)
#: The first release rlx gives ``--disable hooks``: Codex ends on a feature it does not know, and
#: up to 0.128.0 this one was ``codex_hooks`` (its ``features/src/lib.rs``; ``hooks`` at 0.129.0,
#: whose pre-releases are left out).
_HOOKS_FEATURE_FROM = (0, 130, 0)


def _release(version: str | None) -> tuple[int, ...]:
    """``version``'s three numbers (``0.177.4``, ``0.178.0-alpha.1``), ``()`` for one that is not
    known, which is before every release."""
    found = re.match(r"(\d+)\.(\d+)\.(\d+)", version or "")
    return tuple(map(int, found.groups())) if found is not None else ()


#: A ``-c`` key splits on every dot, so an MCP server's name in one is a bare TOML key.
_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")
#: aisquare's Codex plugin (``plugins/codex``), by the name ``codex plugin add
#: aisquare@<marketplace>`` takes and ``config.toml`` keys it under, ``[plugins."aisquare@
#: aisquare-cli"]`` from this repository's marketplace (``.agents/plugins/marketplace.json``).
PLUGIN = "aisquare"
PLUGIN_MARKETPLACE = "aisquare-cli"
#: The last aisquare release with no Codex hooks: an install of it, or of one before it,
#: has none to write, and its ``agents refresh-hooks codex`` fails. 0.9.2's (6a77e650) lists
#: Codex as "detected only: no hooks yet" (``planned="0.10"``) and answers "codex is not
#: installed on this machine", which ended a move back to it rc 1 (#105's reopen 2).
LAST_WITHOUT_HOOKS = "0.9.2"
#: Codex's own installer, as ``install.sh --agent codex`` runs it (its ``CODEX_INSTALLER_URL``).
INSTALL_COMMAND = "curl -fsSL https://chatgpt.com/codex/install.sh | sh"
#: Codex's Homebrew cask, offered on macOS after its installer.
BREW_COMMAND = "brew install --cask codex"
#: Where in the plugin Codex reads its hooks, which keys their trust (``[hooks.state]``).
PLUGIN_HOOKS = "hooks/hooks.json"
#: ``codex plugin`` has add, list and remove: no disable (``enabled = false`` is the
#: ``/plugins`` toggle) and no uninstall, so each verb that stops it is ``remove``.
_PLUGIN_VERBS = {"disable": "remove", "uninstall": "remove", "install": "add"}


class CodexPlugin:
    """aisquare's Codex plugin (``plugins/codex``), as Codex 0.162.1 installs it (measured):
    enabled in a Codex home's ``config.toml``, copied into its ``plugins/cache``, and run
    only once ``/hooks`` trusts its hooks. A plugin belongs to one Codex home, at no other
    scope. Read-only; never raises."""

    #: Its launcher stands down beside ANY aisquare hook in hooks.json whose program can
    #: start, every event sharing one command there: a partial hooks.json is not covered.
    stands_down_per_event = False

    def supported(self) -> bool:
        from aisquare.core import agents

        return agents.plugin_route_supported()

    def installed(self, config_dir: Path | None) -> PluginInstall | None:
        """The plugin where the home's ``config.toml`` enables it and ``codex plugin add``
        installed it, else ``None``.

        Enabled is a ``[plugins."aisquare@<marketplace>"]`` table without ``enabled =
        false``; installed is its folder in ``plugins/cache/<marketplace>/aisquare/
        <version>/``, whose manifest names the version. Both, because an enabled table
        with nothing installed runs nothing (Codex keeps one version there and removes the
        one it replaces). Trusted is each of its hooks holding a ``trusted_hash`` in
        ``[hooks.state]``, which ``/hooks`` writes: Codex skips a plugin's hooks until then.
        A hash for an older definition reads as trusted here; Codex asks again only when
        ``hooks.json`` itself changes, and keeps the trust across a version that does not.
        """
        home = _codex_home(config_dir)
        found = _enabled_install(home)
        if found is None:
            return None
        plugin_id, root, config = found
        return PluginInstall(
            home, _manifest_version(root) or root.name, trusted=_plugin_trusted(config, plugin_id)
        )

    def repo_installs(self, config_dir: Path | None) -> list[PluginInstall]:
        return []  # a Codex plugin is installed in a home, never for one repository

    def repo_install_here(self, config_dir: Path | None, cwd: Path | None) -> PluginInstall | None:
        return None

    def command(
        self, verb: str, config_dir: Path, *, scope: str = "user", project: Path | None = None
    ) -> str:
        """``codex plugin <verb> aisquare@<marketplace>``, aimed at ``config_dir`` as
        ``aisquare uninstall`` aims it (:func:`_aimed`). ``disable`` and ``uninstall`` are
        ``remove`` (:data:`_PLUGIN_VERBS`)."""
        found = _enabled_install(config_dir)
        plugin_id = found[0] if found is not None else f"{PLUGIN}@{PLUGIN_MARKETPLACE}"
        return _aimed(["codex", "plugin", _PLUGIN_VERBS.get(verb, verb), plugin_id], config_dir)


#: Each write scope of a :class:`PermissionIntent` in ``--sandbox``'s words, and back.
_SANDBOXES = {
    "read_only": "read-only",
    "workspace": "workspace-write",
    "full": "danger-full-access",
}
_SCOPES: dict[str, WriteScope] = {"read-only": "read_only", "workspace-write": "workspace"}
#: The permission profile (``[permissions.<name>]``, chosen by ``default_permissions``) a
#: fleet launch defines for its sandbox: Codex's built-in profile for the write scope with
#: the aisquare store added (:meth:`CodexAdapter.store_access`).
PERMISSION_PROFILE = "aisquare"

#: What a fleet window's Codex launches with (:meth:`CodexAdapter.fleet_settings`), each
#: unless a config layer of the operator's sets its key.
FLEET_SETTINGS = ("notice.hide_rate_limit_model_nudge=true", "check_for_update_on_startup=false")
#: What a fleet window's Codex runs without: its shared background server. Every fleet launch
#: gives ``-c`` overrides, which that server cannot take, so Codex runs embedded all the same;
#: unasked, 0.166.0 says so in every pane ("⚠ 1 warning": "Running without the shared
#: background server: command-line configuration overrides … requires embedded mode"), and
#: asked, it says nothing (SMOKE12 O4 of #113). 0.164.0 takes it too, before or after
#: ``resume <id>`` and ``fork <id>``. Codex refuses it beside ``--remote``.
NO_DAEMON = "--no-daemon"
_REMOTE_OPTIONS = ("--remote", "--remote-auth-token-env")
_BUILT_IN_PROFILES = {"read_only": ":read-only", "workspace": ":workspace"}
#: ``-c`` keys (and their tables) that choose the sandbox: given natively, the sandbox is
#: the operator's, and Codex refuses ``sandbox_mode`` beside ``default_permissions``.
_SANDBOX_SETTINGS = (
    "sandbox_mode",
    "sandbox_workspace_write",
    "default_permissions",
    "permission_profile",
)


def _filesystem(read: Sequence[Path], write: Sequence[Path]) -> str:
    """A ``[permissions.<name>].filesystem`` table as a ``-c`` value: ``read`` read-only,
    ``write`` writable, each path a TOML string (a Windows one's backslashes escaped)."""
    entries = {**dict.fromkeys(read, "read"), **dict.fromkeys(write, "write")}
    body = ", ".join(f"{json.dumps(str(path))} = {json.dumps(at)}" for path, at in entries.items())
    return f"{{{body}}}"


def _filesystem_table(value: object) -> dict[str, str]:
    """A ``-c permissions.<name>.filesystem=`` value as ``{path: "read" | "write"}``;
    ``{}`` for one that is absent or does not parse."""
    if not isinstance(value, str):
        return {}
    try:
        parsed = tomllib.loads(f"t = {value}")["t"]
    except (tomllib.TOMLDecodeError, RecursionError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(path): str(at) for path, at in parsed.items() if isinstance(at, str)}


#: Who answers an approval request (``approvals_reviewer``): the human, or Codex's
#: automatic reviewer (``--approve-for-me``; its old name ``guardian_subagent`` is
#: recorded as this one).
REVIEWERS = {"ask": "user", "auto": "auto_review"}
#: The hook events AISquare installs (``capabilities.hooks``) and decodes.
#: OpenAI's Standard-tier list prices for the models Codex runs, read 2026-12-12 off
#: https://developers.openai.com/api/docs/pricing (:func:`_openai`): every row again, the day
#: after gpt-6.3-astra came out (2026-12-11), which Codex 0.177.3 made its default model. It
#: is the one new row, at gpt-6.2-astra's prices; every other row was as read on 2026-12-01,
#: when gpt-5.6-sol's promotional price had ended (2026-11-30: from $4.00 in, $20.00 out,
#: $8.00 and $30.00 long, to $5.00, $30.00, $10.00 and $45.00).
PRICES_AS_OF = "2026-12-12"
PRICES_SOURCE = (
    "OpenAI API list prices, Standard tier: https://developers.openai.com/api/docs/pricing "
    "(read 2026-12-12)"
)
#: The page's short context: ≤272K input tokens.
_SHORT_CONTEXT = 272_000


def _openai(
    input: float,
    output: float,
    cached: float,
    long: tuple[float, float] | None = None,
    *,
    writes: bool = True,
) -> Price:
    """A row as the page states it, USD per million tokens: input, output and cached input,
    and the long context's input and output (over :data:`_SHORT_CONTEXT`; its cached input
    is the same multiple). A cache write is the 30-minute one, 1.25x input (the 12-hour one
    is 2.5x, a TTL Codex's records do not tell apart); ``writes=False`` where the page lists
    none (``-``, or no such column), and a request that wrote to the cache is unpriced."""
    long_input, long_output = long if long is not None else (None, None)
    return Price(
        input,
        output,
        cache_read=cached / input,
        cache_write=1.25 if writes else None,
        long_prompt_over=_SHORT_CONTEXT if long is not None else None,
        long_input=long_input,
        long_output=long_output,
    )


PRICES: Mapping[str, Price] = MappingProxyType(
    {
        "gpt-6.3-astra": _openai(8.00, 40.00, 0.40, (16.00, 60.00)),
        "gpt-6.2-sol": _openai(2.00, 10.00, 0.10, (4.00, 15.00)),
        "gpt-6.2-astra": _openai(8.00, 40.00, 0.40, (16.00, 60.00)),
        "gpt-6.1-sol": _openai(2.00, 10.00, 0.10, (4.00, 15.00)),
        "gpt-6.1-terra": _openai(1.00, 5.00, 0.05, (2.00, 7.50)),
        "gpt-6-luna": _openai(0.10, 0.50, 0.01, (0.20, 0.75)),
        "gpt-6-sol": _openai(2.00, 10.00, 0.20, (4.00, 15.00)),
        "gpt-6-astra": _openai(10.00, 50.00, 1.00, (20.00, 75.00)),
        "gpt-5.6-sol": _openai(5.00, 30.00, 0.50, (10.00, 45.00)),
        "gpt-5.6-terra": _openai(2.00, 12.00, 0.20, (4.00, 18.00)),
        "gpt-5.6-luna": _openai(0.20, 1.20, 0.02, (0.40, 1.80)),
        "gpt-5.5": _openai(5.00, 30.00, 0.50, (10.00, 45.00), writes=False),
        "gpt-5.4": _openai(2.50, 15.00, 0.25, (5.00, 22.50), writes=False),
        "gpt-5.3-codex": _openai(1.75, 14.00, 0.175, writes=False),
    }
)
#: A dated snapshot's suffix (``gpt-5.4-2026-03-05``), priced as its model.
_SNAPSHOT = re.compile(r"-\d{4}-\d{2}-\d{2}$")


def canonical_model(model: str) -> str:
    """``model`` as :data:`PRICES` keys it: lower case, no provider prefix (``openai/``), no
    snapshot date."""
    return _SNAPSHOT.sub("", model.strip().lower().rpartition("/")[2])


PRICE_TABLE = PriceTable(PRICES_AS_OF, PRICES_SOURCE, PRICES, canonical_model)

#: The model catalog Codex 0.164.0 bundles (its ``models.json``: each entry's ``slug``, read
#: off the native binary), each in :data:`OPENAI_FAMILIES` too; :data:`PRICES` lists none of
#: ``codex-auto-review`` and the two ``gpt-daybreak`` ones.
BUNDLED_MODELS = frozenset(
    {
        "codex-auto-review",
        "gpt-5.5",
        "gpt-5.6-luna",
        "gpt-5.6-sol",
        "gpt-5.6-terra",
        "gpt-6-astra",
        "gpt-6-luna",
        "gpt-6-sol",
        "gpt-6.1-sol",
        "gpt-daybreak-blue-latest",
        "gpt-daybreak-red-latest",
    }
)
#: The model names that are OpenAI's, which Codex runs and no other agent does: ``gpt-*``
#: (``gpt-x``, ``gpt-5.4-mini``, ``gpt-5.1-codex-max``), ``o<digit>*`` (``o3``,
#: ``o4-mini``) and ``codex-*`` (``codex-mini-latest``), as :func:`canonical_model` spells
#: them (SMOKE11, 11: ``--model gpt-x`` ran on Claude Code, and became its pick).
OPENAI_FAMILIES = re.compile(r"(?:gpt-|o\d|codex-)")


_EVENTS = {
    "SessionStart": "session_start",
    "UserPromptSubmit": "prompt",
    "Stop": "stop",
    "SessionEnd": "session_end",
    "Interrupt": "interrupt",
    "PermissionRequest": "attention",
    "PreToolUse": "attention",
    "PostToolUse": "tool_done",
}

#: Codex's status line while a turn runs: its spinner, a header (``Working``, or the one a
#: reasoning summary gives it), the time it has run and ``esc to interrupt``, then whatever
#: it adds (`` · 1 background terminal running · …``). Measured on 0.162.1. The spinner is
#: ``•`` in a terminal that reports truecolor (``COLORTERM``), and blinks ``•``/``◦``
#: otherwise, as in a window whose spawner had no ``COLORTERM`` to pass on (headless, SSH,
#: cron): measured under tmux, the glyph alternated on reads 0.3 s apart (review r4 of
#: #113, finding 7). And with no spinner at all, the header at the margin: 0.166.0 on the
#: macOS CI runner, after a human allowed a command (CI 42126902230, R7), which read the
#: agent asking still. Never indented: the approval view's own rows are, the command it
#: asks about among them, which can hold these very words.
_STATUS_LINE = re.compile(
    r"(?:[•◦] )?[^\s•◦].* \(\d+[hms](?: \d+[hms])* • esc to interrupt\)(?: · .*)?"
)
#: What starts Codex's composer row, and every user prompt in its transcript above it:
#: U+203A and a space.
_CHEVRON = "\u203a "
#: The header of the follow-ups queued during a turn, which Codex draws between its
#: status line and its composer, each one under it on a ``↳`` row (0.162.1).
_QUEUED = "• Queued follow-up input"
#: What starts a row Codex draws under its status line about it: a hint
#: (``└ Tip: …``, measured on 0.162.1 signed in with ChatGPT).
_DETAIL = "  \u2514 "
#: What starts a queued follow-up's row under its header.
_QUEUED_ROW = "  \u21b3 "
#: What starts the rows a detail or a follow-up wraps onto, and the queue's own hint.
_WRAPPED = "    "
#: The rule 0.174.0 draws right above its composer and right under it, at the margin, the
#: pane's width: the composer's border (``Borders::TOP | BOTTOM``, grey), drawn where the
#: composer has no background of its own (its ``chat_composer.rs``). Taken from CI's screen
#: (job 144820207496, ubuntu under tmux), where the status line sat above the upper one. A
#: composer with a background of its own draws none, as every release before 0.174.0 did.
_RULE = re.compile("─+")


IDLE_PROMPT_MARK = "? for shortcuts"
"""The hint Codex's footer ends its screen with at an empty prompt, in its alternate screen
(the default): a draft in the composer, or a dialog, takes its place (0.162.1)."""
#: The hint 0.167.0's footer draws before :data:`IDLE_PROMPT_MARK` on that same last row,
#: ``← for agents · ? for shortcuts`` (U+2190): the key to its agent command center, a list
#: of its tasks whose own footer (``? help  esc back  ↑/↓ move  enter open  n new``) is no
#: prompt. 0.164.0 and 0.166.0 draw the mark alone (measured under tmux, 120x40).
_AGENTS_HINT = "\u2190 for agents · "
#: What ends that screen in place of :data:`IDLE_PROMPT_MARK` once one Esc was pressed at the
#: empty prompt of a session with a turn behind it, until the next key: the same prompt, where
#: a typed line and its Enter land as one. A second Esc opens its transcript, where Enter
#: rewinds (``Browsing transcript · … ↵ rewind · esc back``). Never drawn over a draft
#: (0.162.1, measured under tmux).
_ESC_AGAIN = "esc again to edit previous message"
#: What Codex's empty composer reads: its placeholder, the same in every session, and the
#: one a follow-up shows (0.162.1).
_PLACEHOLDERS = frozenset({"Ask Codex to do anything", "Ask a follow-up question"})
#: What starts the last row of its alternate screen at its empty prompt: the footer's hint,
#: 0.167.0's or before it, or the row one Esc leaves there.
_IDLE_ENDS = (IDLE_PROMPT_MARK, _AGENTS_HINT + IDLE_PROMPT_MARK, _ESC_AGAIN)


def idle_on_screen(rows: Sequence[str]) -> bool:
    """Whether ``rows``, Codex's visible screen, show it at its EMPTY prompt with nothing
    drawn over it (``AgentCapabilities.idle_on_screen``).

    Measured on 0.162.1 under tmux. In its alternate screen (the default) the last row is
    the footer's :data:`IDLE_PROMPT_MARK`, 0.167.0's after its :data:`_AGENTS_HINT` (and in
    either, ``⚠ 2 warnings · f2 to view`` at the row's far end while it has any), which a
    draft in the composer, or any dialog, replaces, or, after one Esc there, its ``esc again
    to edit previous message`` (:data:`_ESC_AGAIN`), the prompt all the same (Remote's
    Interrupt & tell sends that Esc before its line, and so does a phone's key pad). In the
    terminal's own (``--no-alt-screen``) the footer has no such hint: the last chevron row
    (U+203A) is then the empty composer's placeholder with the footer alone under it
    (``<model> <effort> · <directory>``, 0.167.0's ending ``· ← for agents``). A dialog's
    last chevron row is its chosen option, its other options and its key hint under it
    (``1. Switch to gpt-6-luna`` … ``enter select · esc back``, after a turn near the limit;
    the folder-trust and hook-review dialogs), and a draft replaces the placeholder. A turn
    running keeps both layouts' empty prompt, its status line above the composer. 0.164.0's
    and 0.166.0's screens read as 0.162.1's (measured in both layouts, 120x40). 0.174.0 draws
    its composer between two rules (:data:`_RULE`): the one under it is the composer's own,
    no footer row.
    """
    lines = [row.rstrip() for row in rows if row.strip()]
    if not lines:
        return False
    if lines[-1].strip().startswith(_IDLE_ENDS):
        return True
    composer = next(
        (index for index in range(len(lines) - 1, -1, -1) if lines[index].startswith(_CHEVRON)),
        None,
    )
    if composer is None or lines[composer][len(_CHEVRON) :].strip() not in _PLACEHOLDERS:
        return False
    footer = lines[composer + 1 :]
    if footer and _RULE.fullmatch(footer[0]):
        footer = footer[1:]
    return len(footer) == 1 and footer[0].startswith("  ")


_ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
#: Every escape a captured row can carry (CSI, OSC, the two-byte ones): Codex draws its
#: composer and footer styled, and :func:`input_text` is handed the rows as captured.
#: What starts a row Codex draws at the far end of its footer's, under it: its warnings
#: (``⚠ 2 warnings · f2 to view``, 0.162.1).
_WARNINGS = "\u26a0 "


def input_text(lines: Sequence[str]) -> str | None:
    """What Codex's composer holds, as typed, however many rows it has grown to (``""`` for its
    placeholder), or ``None`` when no composer is drawn last on the screen
    (``AgentScreen.input_on_screen``, TL1): read for the text rlx just pasted, before its Enter,
    which :func:`idle_on_screen` alone (an EMPTY composer) cannot see. Read as a menu, the
    composer's mark row and the rows under it, indented alike, were "a menu of choices rlx
    can't name", and rlx's own message was never sent (review of #940, round 2).

    Only the text it holds tells it from a dialog: a dialog's chosen option is a chevron row
    too, with indented rows under it, and its key hint, wrapped in a narrow pane, or never
    drawn ("Chat stopped as a precaution", 0.174.0), names no key on the last row (round 3).
    So the dialog guard asks whether this holds the text just pasted, never whether it is
    drawn (``services.captain.screen.typing_refused``).

    Measured on 0.162.1 and 0.167.0 (``a draft``, ``a draft that starts 1.``): the last chevron
    row (U+203A) holds the draft's first line, the rows it wraps or breaks onto sit under it
    indented two, then 0.174.0's rule under the composer (:data:`_RULE`), then the footer's row
    (``<model> <effort> · <directory>``), and at the end its warnings, or at an empty prompt its
    ``? for shortcuts`` row. Nothing under the chevron row starts at the margin but a rule, and
    a rule indented two is the text's own, as a message that quotes a pane of 0.174.0 has. A
    turn's status line sits above the composer, never under it. Its status row
    (:data:`_STATUS_ROW`) ends the composer: what follows it is never read. A composer holding
    more rows than it shows draws ``↑`` and ``↓`` at its rows' right edge (:data:`_SCROLLED`),
    read off; its first row shown can be a blank one of the text, the chevron alone on it. Rows
    past a footer of another shape, in some modes, are the caller's to drop
    (``services.captain.screen.INPUT_HINT_ROWS``)."""
    shown = [row for row in (_ESCAPES.sub("", line).rstrip() for line in lines) if row.strip()]
    composer = next(
        (at for at in range(len(shown) - 1, -1, -1) if f"{shown[at]} ".startswith(_CHEVRON)),
        None,
    )
    if composer is None:
        return None
    under = shown[composer + 1 :]
    status = next(
        (index for index in range(len(under) - 1, -1, -1) if _STATUS_ROW.match(under[index])), None
    )
    if status is not None:
        if any(row.lstrip().startswith(_CHEVRON) for row in under[status:]):
            return None  # a view is drawn past it: this composer is not the last one drawn
        under = under[:status]  # what Codex draws past its status row is not the composer's
    if any(not row.startswith("  ") and not _RULE.fullmatch(row) for row in under):
        return None
    if status is None:
        while under and under[-1].strip().startswith((_WARNINGS, *_IDLE_ENDS)):
            under.pop()
    if under and _RULE.fullmatch(under[-1]):
        under.pop()
    if any(_RULE.fullmatch(row) for row in under):
        return None
    first = _SCROLLED.sub("", shown[composer][len(_CHEVRON) :]).strip()
    if not under and first in _PLACEHOLDERS:
        return ""
    return " ".join([first, *(_SCROLLED.sub("", row).strip() for row in under)]).strip() or None


#: Codex's marks at the right edge of its composer's rows once it holds more rows than it
#: shows (U+2191 on the first one shown, U+2193 on the last, its "hidden rows" in
#: ``chat_composer.rs``): at two thirds of the pane, 500 characters at 50x22, 1000 at 80x24.
#: :func:`input_text` reads them off every row, a text's own arrow there with them, so the text
#: is compared without either (``services.delivery.holds``).
_SCROLLED = re.compile(r"\s*[\u2191\u2193]$")
#: Codex's status row, the composer's own footer: ``<model>[ <effort>] · <where>``, and
#: whatever it adds after a dot (``local-fixture default · /work/repo``, 0.162.1;
#: ``gpt-5.4 high · feature-branch``, ``MODEL · ~/project · Context 20% used``, 0.166.0's
#: snapshots; ``· ← for agents`` under ``--no-alt-screen``, 0.167.0). The last row of that shape
#: under the composer ends it: what Codex draws past it (its hints, its mode, its warnings) is
#: never the composer's. Codex draws none in some layouts (0.166.0's ``draft_composer``: a
#: right-aligned ``100% context left`` alone), and a dialog's key hint can have its shape
#: (``enter continue · esc use session ·``): the dialog guard asks for our text either way.
_STATUS_ROW = re.compile(r"^  [^\s\u00b7]+(?: [^\s\u00b7]+)? \u00b7 \S")


def view_on_screen(rows: Sequence[str]) -> bool:
    """Whether the last chevron (U+203A) on ``rows``, Codex's visible screen, is a view's and not
    its composer's (``AgentScreen.view_on_screen``): a view of Codex's own is drawn where the
    composer was, whatever the pane's size.

    Codex draws its composer's chevron at the margin, the text after it (``chat_composer.rs``).
    A view draws one too, on the option it has chosen (``1. Yes, proceed (y)``, at the margin;
    a question's options two in) or before an input of its own, indented (a question's notes,
    ``Add notes``; a freeform question's). How many rows its options and its key hint wrap onto,
    and which of them a short pane cuts, depends on the pane (``tests/codex_views.py`` lays them
    out as Codex does); the last chevron does not. The first row the composer shows of a scrolled
    text can start ``7. `` as well, and a row of that text under it with a chevron, as a message
    that quotes a prompt has: Codex marks that first row (:data:`_SCROLLED`).

    A draft that starts ``1. `` has this shape too, as does one whole on the screen that quotes a
    prompt, so the dialog guard asks it only of what is not our own text
    (``services.captain.screen.typing_refused``)."""
    last = next((at for at in _from_the_end(rows) if rows[at].lstrip().startswith(_CHEVRON)), None)
    if last is None:
        return False
    if rows[last].startswith(_CHEVRON):
        chosen = _CHOSEN.match(rows[last]) is not None
        return chosen and _SCROLLED.search(rows[last].rstrip()) is None
    return not _in_a_scrolled_composer(rows, last)


def _from_the_end(rows: Sequence[str]) -> range:
    return range(len(rows) - 1, -1, -1)


def _in_a_scrolled_composer(rows: Sequence[str], at: int) -> bool:
    """Whether the indented row ``at`` is one of the text Codex's composer holds, scrolled: the
    chevron row at the margin above it carries Codex's mark (:data:`_SCROLLED`), and the composer
    does not end between them, at a row at the margin (a rule, a message's first) or at the last
    status row on the screen, which a row of the text can look like."""
    own = next((i for i in range(at - 1, -1, -1) if rows[i].startswith(_CHEVRON)), None)
    if own is None or _SCROLLED.search(rows[own].rstrip()) is None:
        return False
    if any(row.strip() and not row.startswith("  ") for row in rows[own + 1 : at]):
        return False
    status = next((i for i in _from_the_end(rows) if _STATUS_ROW.match(rows[i])), None)
    return status is None or not own < status < at


def working_on_screen(rows: Sequence[str]) -> bool:
    """Whether ``rows``, Codex's visible screen, show its status line where Codex draws it
    while a turn runs unblocked (``AgentCapabilities.working_on_screen``).

    Measured on 0.162.1 under tmux, from the composer (the last row that starts with
    Codex's chevron, U+203A) up, blank rows apart: the follow-ups queued for the turn,
    when there are any (their header, then ``↳`` rows and the rows they wrap onto); then
    any rows Codex draws under its status line about it (``└ Tip: …``, wrapped onto rows
    indented four); then the status line, found by its shape: its header, the time it
    has run and ``esc to interrupt`` (review r3 of #113, finding 6; its Tip row, the
    tester's smoke 3). Nothing else may sit between them. In the approval view the last
    chevron row is the option chosen (``1. Yes, proceed (y)``), with the view's own rows
    above it, every one indented two and none of them a ``└`` or ``↳`` row's shape alone:
    the command awaiting approval, which can hold the status line's very words, among
    them, cut to ``[… N lines]`` in a short pane. The transcript, an agent's output and
    its ``• Running <command>`` included, sits above both. So the words count only in
    that place, never anywhere else on the screen. 0.174.0 draws a rule right above its
    composer (:data:`_RULE`, its border; taken from CI's screen): one such row at the margin
    is the composer's, and the rest is read above it.
    """
    lines = [row.rstrip() for row in rows if row.strip()]
    composer = next(
        (index for index in range(len(lines) - 1, -1, -1) if lines[index].startswith(_CHEVRON)),
        None,
    )
    if composer is None:
        return False
    above = composer - 1
    if above >= 0 and _RULE.fullmatch(lines[above]):
        above -= 1
    above = _past(lines, above, head=_QUEUED, rows=(_QUEUED_ROW, _WRAPPED))
    above = _past(lines, above, head=_DETAIL, rows=(_WRAPPED,), head_indented=True)
    return above >= 0 and _STATUS_LINE.fullmatch(lines[above]) is not None


#: The key hint every dialog of Codex's own ends its screen with: ``enter continue · esc
#: quit`` (folder trust), ``enter confirm · esc skip`` (hook review), ``enter select · esc
#: back`` (``Switch to gpt-6-luna``, ``Implement this plan?``), ``Press enter to confirm or
#: esc to cancel`` (an approval), ``… | enter to submit answer | esc to interrupt`` (a
#: question). The footer under a draft names neither key, and the transcript browser's has
#: ``↵ rewind · esc back`` (0.162.1, measured under tmux).
_DIALOG_KEYS = re.compile(r"\benter\b.*\besc\b", re.IGNORECASE)
#: The option a dialog has chosen, U+203A and a space before it (``1. Trust and continue``
#: after them), at the margin or, in a question's view, indented.
_CHOSEN = re.compile(r"\s*\u203a \d{1,2}\. ")
#: A dialog's first option, chosen or not.
_FIRST_OPTION = re.compile(r"\s*(?:\u203a )?1\. ")


def dialog_on_screen(rows: Sequence[str]) -> str | None:
    """What a dialog of Codex's own on ``rows``, its visible screen, asks: the words right
    above its options (``AgentCapabilities.dialog_on_screen``); ``None`` when no dialog is up.

    Measured on 0.162.1 under tmux: each of its dialogs ends the screen with its key hint
    (:data:`_DIALOG_KEYS`), and its last chevron row (U+203A) is then the option it has
    chosen, not the composer: the folder-trust question Codex asks in a git checkout no
    trust covers, its hook review, the ``Switch to gpt-6-luna for lower credit usage?``
    it opens after a turn's ``Stop`` near the limit, ``Implement this plan?`` after a
    Plan-mode turn's, and its approval and question views.
    A draft in the composer holds the last chevron row with the footer under it (a draft
    that starts ``1. `` too), a turn draws its status line above the composer, and the
    transcript after a second Esc ends on ``↵ rewind · esc back``: none of them is one.
    The words are the rows above the first option, past the blank rows between, up to the
    next blank row or a row at the margin (a prompt or the agent's words in the transcript
    above): ``Trust this folder? Codex can read, edit, and run files here, …``, ``Hooks need
    review 8 hooks are new or changed. …``, ``Approaching rate limits Switch to gpt-6-luna
    for lower credit usage?``, ``Implement this plan?``."""
    found = _dialog(rows)
    return found[0] if found is not None else None


#: The question Codex's folder-trust dialog opens with, in a git checkout no trust covers.
_TRUST_QUESTION = "Trust this folder?"
#: The key hint of Codex's approval view alone (a command, an edit, a permission), whose
#: options take their digit and Esc says No (0.162.1, measured under tmux).
_APPROVAL_KEYS = re.compile(r"\bPress enter to confirm or esc to cancel\b")
#: A dialog's option: its digit and its label, the chosen one behind U+203A.
_OPTION = re.compile(r"\s*(?:\u203a )?(\d{1,2})\. (.*)")
#: The key an approval option's label ends with, the one that picks it: ``(y)``, ``(p)``,
#: ``(esc)``.
_SHORTCUT = re.compile(r"\s*\((?:[a-z]|esc)\)$", re.IGNORECASE)
#: An approval option that is a plain one-time Yes, its whole label with its key dropped
#: (:data:`_SHORTCUT`): ``Yes, proceed``, or ``Yes``. The only option the captain's yes
#: presses, as Claude Code's (``claude_screen.ONE_CALL_YES``; CC2, from the review of CC1).
#: Any other Yes is the person's, one Codex has not drawn yet too: its ``Yes, and don't ask
#: again for commands that start with `<prefix>` (p)`` approves this call and every later
#: one that starts the same (measured on 0.162.1 and 0.167.0, codex.json's approval views).
_ONE_CALL_YES = re.compile(r"yes(?:, proceed)?", re.IGNORECASE)
#: Codex's approve key: the default binding of ``approval.approve`` (codex-rs
#: tui/src/keymap.rs:2004 at rust-v0.167.0), which its plain ``Yes, proceed`` draws as
#: ``(y)``. Codex binds it to that option's decision (approval_overlay.rs:875), so it
#: approves this one call whatever rows the view draws, where a digit picks whatever option
#: the view has at that number. The captain's yes sends it (CC2, the manager's ruling).
_APPROVE_KEY = "y"
#: The first words of the title of each approval view whose one-time Yes is ``Yes, proceed``
#: (a command, input to a terminal, an edit: approval_overlay.rs:266-303 at rust-v0.167.0),
#: at a row's start. A title a narrow pane wraps keeps them; one cut off the top has none,
#: and then there is no yes.
_APPROVAL_TITLE = re.compile(r"\s*Would you like to (?:run|send|make)\b")
#: The title of its network host's view, the one other approval view that draws options of
#: :data:`_RUN_SEND_EDIT_OPTION` (a permissions grant's and a form's are all their own), whose
#: approve key answers something else: at a row's start, as Codex draws a title, the rows a
#: narrow pane wraps it onto joined. With it on the screen there is no yes (CC3).
_NETWORK_TITLE = re.compile(r"Do you want to approve network access\b")
#: Every option Codex draws on those views, its key dropped (:data:`_SHORTCUT`): a command's
#: and a terminal's (exec_options, approval_overlay.rs:859-941 at rust-v0.167.0, with no
#: network host) and an edit's (patch_options, :1042-1060). A view showing any other option (a
#: permissions, network or form view, whose approve key answers other than a one-time Yes, or
#: a label a narrow pane cuts off) has no yes (CC2's review).
_RUN_SEND_EDIT_OPTION = re.compile(
    r"Yes, proceed"
    r"|Yes, and don't ask again for commands that start with `.+`"
    r"|Yes, and don't ask again for this command in this session"
    r"|Yes, and allow these permissions for this session"
    r"|Yes, and don't ask again for these files"
    r"|No, continue without running it"
    r"|No, and tell Codex what to do differently"
)


def _approval_options(region: Sequence[str]) -> tuple[list[tuple[str, str]], bool]:
    """The options of an approval view's ``region`` (its rows, stripped, from :func:`_dialog`),
    and whether they are a whole chooser.

    Options are read only from option 1 down: the ``1.`` row nearest above the chosen one
    (:data:`_FIRST_OPTION`, where :func:`_dialog` finds it), never the dialog's words above it.
    Each is its digit and its whole label, the rows a narrow pane wraps it onto joined (a 60x8
    pane: ``2. Yes, and don't ask again for commands that start with`` over the command and
    its ``(p)``), up to the next option or the key hint on the last row. They are whole when
    their digits run 1..n with exactly one chosen, as Claude Code's chooser must
    (``claude_screen.prompt_showing``); anything else has no yes (CC2's review)."""
    rows = region[:-1]
    chosen = [at for at, row in enumerate(rows) if _CHOSEN.match(row)]
    if not chosen:
        return [], False
    first = next((at for at in range(chosen[-1], -1, -1) if _FIRST_OPTION.match(rows[at])), None)
    if first is None:
        return [], False
    options: list[tuple[str, list[str]]] = []
    for row in rows[first:]:
        match = _OPTION.match(row)
        if match is not None:
            options.append((match.group(1), [match.group(2).strip()]))
        else:
            options[-1][1].append(row.strip())
    digits = [digit for digit, _ in options]
    whole = digits == [str(n) for n in range(1, len(digits) + 1)] and (
        sum(1 for row in rows[first:] if _CHOSEN.match(row)) == 1
    )
    return [(digit, " ".join(label)) for digit, label in options], whole


def _one_call_yes(label: str) -> bool:
    """Whether an approval option's whole ``label`` is a plain one-time Yes
    (:data:`_ONE_CALL_YES`)."""
    return _ONE_CALL_YES.fullmatch(_SHORTCUT.sub("", label.strip())) is not None


def _approval_yes(rows: Sequence[str], region: Sequence[str]) -> str | None:
    """The key the captain's yes sends at the approval view on ``rows`` (``region``, its rows
    from :func:`_dialog`): Codex's approve key (:data:`_APPROVE_KEY`), or ``None``.

    Only on a view read whole from its title down: the topmost row that opens an approval
    view's title (:data:`_APPROVAL_TITLE`), no network view's title on the screen
    (:data:`_NETWORK_TITLE`), and under it exactly one chosen row and exactly one ``1.`` row;
    its options a whole 1..n run (:func:`_approval_options`), each one Codex draws on such a
    view (:data:`_RUN_SEND_EDIT_OPTION`); its first plain one-time Yes (:func:`_one_call_yes`)
    drawn with the approve key's hint, ``(y)``, and no other option with it. Anything else is
    no yes, and the person answers it."""
    title = next((at for at, row in enumerate(rows) if _APPROVAL_TITLE.match(row)), None)
    if title is None or any(
        _NETWORK_TITLE.match(" ".join(" ".join(rows[at : at + 4]).split()))
        for at in range(len(rows))
    ):
        return None
    below = rows[title:]
    if sum(1 for row in below if _CHOSEN.match(row)) != 1:
        return None
    if sum(1 for row in below if _FIRST_OPTION.match(row)) != 1:
        return None
    labels, whole_run = _approval_options(region)
    drawn = (_SHORTCUT.sub("", label.strip()) for _, label in labels)
    if not all(_RUN_SEND_EDIT_OPTION.fullmatch(label) for label in drawn):
        return None
    plain = [label for _, label in labels if _one_call_yes(label)]
    hinted = [label for _, label in labels if label.endswith(f"({_APPROVE_KEY})")]
    if not whole_run or not plain or hinted != plain[:1]:
        return None
    return _APPROVE_KEY


def screen_prompt(rows: Sequence[str]) -> ScreenPrompt | None:
    """The prompt a dialog of Codex's own on ``rows`` shows (``AgentCapabilities.
    screen_prompt``), read where :func:`dialog_on_screen` reads one; ``None`` with none up.

    Measured on 0.162.1 under tmux: its folder-trust question (``Trust this folder?``) is
    ``trust``, the owner's to answer. Its approval view (``Would you like to run the following
    command?`` and the rest that end on ``Press enter to confirm or esc to cancel``) is a
    ``chooser``: its yes is Codex's approve key ``y``, the one its ``1. Yes, proceed (y)``
    draws, and only on a view read whole from its title down (:func:`_approval_yes`; never
    ``Yes, and don't ask again …``: with no plain one-time Yes there is no yes), and Esc
    answers No (``3. No, and tell Codex what to do differently (esc)``). Every other (the
    hook review, ``Switch to gpt-6-luna for lower credit usage?``, ``Implement this plan?``, a
    question's view) is a ``dialog`` whose keys are the owner's. ``whole`` is the dialog from
    its words down, the highlight dropped."""
    found = _dialog(rows)
    if found is None:
        return None
    words, region = found
    whole = " ".join(" ".join(region).replace(_CHEVRON.strip(), " ").split())
    if words.startswith(_TRUST_QUESTION):
        options = [match for match in map(_OPTION.match, region) if match is not None]
        yes = next((m.group(2).strip() for m in options if m.group(2).startswith("Yes")), None)
        return ScreenPrompt("trust", words, None, None, whole, yes)
    if _APPROVAL_KEYS.search(region[-1]):
        labels, _ = _approval_options(region)
        # Its first option that says Yes, as drawn, a plain one or not: a question asked of
        # the person all the same (fleet's ``_asked_of_the_person``), as Claude Code's is.
        said = next((label for _, label in labels if label.startswith("Yes")), None)
        return ScreenPrompt("chooser", words, _approval_yes(rows, region), "Escape", whole, said)
    return ScreenPrompt("dialog", words, None, None, whole)


def question_asked(rows: Sequence[str]) -> AskedQuestion | None:
    """Codex's approval view on ``rows``, which Esc answers with a no (``AgentScreen.
    question_on_screen``, QM1), from its title down: the reason it gives stands above the command,
    a blank row between them."""
    lines = [row.rstrip() for row in rows]
    prompt = screen_prompt(lines)
    if prompt is None or prompt.shape != "chooser" or prompt.no_key is None:
        return None
    titled = [
        at
        for at, row in enumerate(lines)
        if _APPROVAL_TITLE.match(row) or _NETWORK_TITLE.match(row.strip())
    ]
    if not titled:
        return None
    shown = tuple(row for row in lines[titled[-1] :] if row.strip())
    options = next((at for at, row in enumerate(shown) if _FIRST_OPTION.match(row)), len(shown))
    asks = shown[:options]
    command = next((at for at, row in enumerate(asks) if row.lstrip().startswith("$ ")), 0)
    said = " ".join(" ".join(shown).replace(_CHEVRON.strip(), " ").split())
    return AskedQuestion(shown, " ".join(" ".join(asks[command:]).split()), said, prompt.no_key)


def _dialog(rows: Sequence[str]) -> tuple[str, list[str]] | None:
    """A dialog of Codex's own on ``rows`` (:func:`dialog_on_screen`): its words, and its rows
    from them down to its key hint, each stripped, blank rows dropped; ``None`` with none."""
    lines = [row.rstrip() for row in rows]
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines or _DIALOG_KEYS.search(lines[-1]) is None:
        return None
    chosen = next(
        (
            index
            for index in range(len(lines) - 1, -1, -1)
            if lines[index].lstrip().startswith(_CHEVRON)
        ),
        None,
    )
    if chosen is None or _CHOSEN.match(lines[chosen]) is None:
        return None
    first = next(
        (index for index in range(chosen, -1, -1) if _FIRST_OPTION.match(lines[index])), chosen
    )
    top = first - 1
    while top >= 0 and not lines[top].strip():
        top -= 1
    words: list[str] = []
    while top >= 0 and lines[top].strip() and lines[top].startswith(" "):
        words.insert(0, lines[top].strip())
        top -= 1
    return " ".join(words), [line.strip() for line in lines[top + 1 :] if line.strip()]


def _past(
    lines: list[str],
    index: int,
    *,
    head: str,
    rows: tuple[str, ...],
    head_indented: bool = False,
) -> int:
    """The index above the block that ends at ``index`` (``rows`` under ``head``), or
    ``index`` itself when no such block ends there. A ``head_indented`` block may be its
    head alone; the other needs a row under it."""
    top = index
    while top >= 0 and lines[top].startswith(rows):
        top -= 1
    if top < 0 or not lines[top].startswith(head):
        return index
    if not head_indented and top == index:
        return index
    return top - 1


class CodexHookTrust:
    """Codex's record of a human's yes to a hook, ``[hooks.state]`` in its home's
    ``config.toml``, kept for the hooks ``core.agents.install_hooks`` wrote
    (``AgentAdapter.hook_trust``; ``codex_config.sync_hook_trust``). Each handler is keyed by
    each path Codex may know the file by: its real path, which a ``CODEX_HOME`` resolves to,
    and ``$HOME/.codex/hooks.json`` as it is spelt, which Codex takes with no ``CODEX_HOME``
    (the plain home's launch, ``env -u CODEX_HOME``), where that is this file through a link.
    A handler whose hash is not known here is left to Codex's question (SMOKE12 O3)."""

    def record_trust(
        self,
        home: Path,
        settings_path: Path,
        settings: Mapping[str, Any],
        written: Sequence[HookPlace],
    ) -> list[str]:
        spelt = _hooks_file_spellings(settings_path)
        hooks = settings.get("hooks")
        places: list[codex_config.TrustPlace] = []
        for at in written:
            try:
                group = hooks[at.event][at.group]  # type: ignore[index]
                handler = group["hooks"][at.handler]
            except (KeyError, IndexError, TypeError):
                raise HookTrustError(f"no handler of its hooks.json is at {at}") from None
            digest = (
                codex_config.hook_hash(at.event, group, handler)
                if isinstance(group, dict) and isinstance(handler, dict)
                else None
            )
            places.append(
                codex_config.TrustPlace(
                    f"{at.event}:{at.group}:{at.handler}",
                    digest,
                    tuple(codex_config.hook_key(f, at.event, at.group, at.handler) for f in spelt),
                )
            )
        return codex_config.sync_hook_trust(home, places)

    def trust_in_force(self, home: Path, settings_path: Path, settings: Mapping[str, Any]) -> bool:
        try:
            return codex_config.hook_trust_in_force(
                home, settings, _hooks_file_spellings(settings_path)
            )
        except Exception:
            return False

    def trust_left(self, home: Path) -> HookTrustLeft | None:
        try:
            found = codex_config.trust_left(home)
        except Exception:
            return None
        if found is None:
            return None
        file, tables = found
        return HookTrustLeft(file, records=tables, record="[hooks.state] table")


def _hooks_file_spellings(settings_path: Path) -> list[str]:
    """Each path Codex may find ``settings_path`` at (:class:`CodexHookTrust`)."""
    from aisquare.core import agents

    real = os.path.realpath(settings_path)
    plain = agents.home() / CodexAdapter.home_name / CodexAdapter.settings_name
    spelt = [str(settings_path), real]
    if os.path.realpath(plain) == real:
        spelt.append(str(plain))
    return list(dict.fromkeys(spelt))


class CodexAdapter:
    id = "codex"
    label = "Codex"
    #: Beta in 0.10.0, its first release; stable from 0.10.1, no complaint heard (the owner,
    #: 2026-11-17: its "(beta)" is dropped silently). The one line that took the marks away.
    release_stage: ReleaseStage = "stable"
    #: >_, the mark of its own header, in a blue that reads apart from Claude Code's orange
    #: (the pair colour-blind eyes tell apart), lighter on a dark theme and darker on a light
    #: one, at 3:1 or more on every surface it is drawn on (``types.AgentMark``).
    mark: AgentMark | None = AgentMark(">_", on_dark="#6BA1F8", on_light="#0B5EE7")
    binary = "codex"
    home_env = "CODEX_HOME"
    home_name = ".codex"
    settings_name = "hooks.json"
    install_hint = "npm install -g @openai/codex"
    install_page = "https://developers.openai.com/codex/cli"
    #: Its own installer first (the layout the Accounts page reads first), npm last.
    install_routes: tuple[InstallRoute, ...] = (
        InstallRoute("installer", INSTALL_COMMAND),
        InstallRoute("Homebrew", BREW_COMMAND, frozenset({"darwin"})),
        InstallRoute("npm", install_hint),
    )
    version_args: tuple[str, ...] = ("--version",)
    hooks_off_setting = "`features.hooks = false`"
    #: Typed, then its Enter 0.2 s later: the paste-burst guard ate an Enter sent with it.
    exit_command = "/exit"
    #: Its dialogs' ``esc back``: Esc leaves the ``Switch to gpt-6-luna?`` offer on the
    #: current model and answers an approval No, back at the prompt (0.162.1).
    dismiss_key = "Escape"
    #: Measured on 0.162.1 under tmux 3.7c: shift+enter submits the prompt (it arrives
    #: as Enter), ctrl+J inserts the newline. Esc interrupts a turn and shift+tab cycles
    #: Default/Plan mode, as their names are sent. Alt+enter (macOS Option+Enter) is sent
    #: as that measured newline too, never as ``ESC CR``, which was not. Its word moves
    #: take ctrl and alt on an arrow as they are.
    key_spellings: Mapping[str, str] = MappingProxyType({"S-Enter": "C-j", "M-Enter": "C-j"})
    #: None measured: its source binds an undo to alt+z and F7 off Windows, a binding no
    #: release measured here has, and it keeps ctrl+z for suspending itself. So the fleet
    #: UI's pane sends nothing for ctrl+z (CZ1), never the byte that would suspend it.
    undo_key: str | None = None
    follows_colours: bool = False
    accounts = CodexAccounts(SHARE_PARTS)
    plugin = CodexPlugin()
    message_door: MessageDoor | None = None  # a message is typed at its prompt, or queued
    hook_trust = CodexHookTrust()
    mcp_registration = CodexMcp()
    hooks_file = None  # a JSON hooks file
    home_mode = None  # a flag puts it in a mode that asks
    model_flags: tuple[str, ...] = MODEL_FLAGS
    effort_levels: tuple[str, ...] = REASONING_EFFORTS
    # No ``unhooked_dialog``: its dialogs after a turn (Switch to a cheaper model, Implement
    # this plan) are the person's to answer when they look, no need and no bell (RA9b, #7780).
    screen: AgentScreen | None = AgentScreen(
        idle_prompt_mark=IDLE_PROMPT_MARK,
        idle_on_screen=idle_on_screen,
        working_on_screen=working_on_screen,
        dialog_on_screen=dialog_on_screen,
        screen_prompt=screen_prompt,
        input_on_screen=input_text,
        view_on_screen=view_on_screen,
        question_on_screen=question_asked,
        mode_now=lambda rows, session: mode_now(rows, session),
    )
    capabilities = AgentCapabilities(
        approves_for_me=True,
        launch_inputs=(".codex", ".agents"),
        vocabulary=Vocabulary(
            env_prefixes=("OPENAI",),
            files=("auth.json",),
            flags=(
                "--sandbox",
                "--ask-for-approval",
                "--approve-for-me",
                "--add-dir",
                "--output-schema",
                "--dangerously-bypass-approvals-and-sandbox",
                "--dangerously-bypass-hook-trust",
                "--skip-git-repo-check",
                "--ephemeral",
            ),
        ),
        hooks=(
            HookSpec("SessionStart", "codex", 120),
            HookSpec("UserPromptSubmit", "codex", 120),
            HookSpec("Stop", "codex", 30),
            HookSpec("SessionEnd", "codex", 3),
            HookSpec("Interrupt", "codex", 3),
            HookSpec("PermissionRequest", "codex", 3),
            HookSpec("PreToolUse", "codex", 3, "request_user_input"),
            HookSpec("PostToolUse", "codex", 3),
        ),
        requires_hook_trust=True,
        hookless_through=LAST_WITHOUT_HOOKS,
        hook_names_home=True,
        strict_hooks_file=True,
        # Its hooks are its home's `hooks.json` alone: started without, it runs blind.
        hooks_before_launch=True,
        stop_reason_as_prompt=True,
        session_end_closes_turn=True,
        # Codex defaults SessionEnd and Interrupt to 1 s and clamps them at 3 (the spec's):
        # a longer timeout there buys nothing, so a reconnect writes the spec's (RLX R20).
        clamped_hook_events=codex_config._SHORT_EVENTS,
        limits_in_transcript=True,
        native_telemetry=True,
        positional_prompt=True,
        # A bare `/compact` at its idle prompt compacts (a `compacted` rollout record; its
        # `SessionStart` source `compact` fires with the next turn, not at the compaction);
        # `/compact <text>` runs as a prompt instead (measured on 0.164.0, #17).
        compact=CompactCommand("/compact", instructions=False),
        one_press_exits=frozenset({"C-c", "C-d"}),
        first_context_file_only=True,
        sandbox_permissions=True,
        sandboxes_tools=True,
        redraws_while_asking=True,
        # No `process_env`: its hooks get no variable of its own (0.164.0 native, `env` in
        # each hook under `codex exec`); its tools' shells are `tool_shell_env`'s.
        tool_shell_env="CODEX_THREAD_ID",
        # `RUN env` in a `codex exec` tool shell: 0.162.1 set these beside CODEX_THREAD_ID and
        # CODEX_HOME, 0.164.0 (npm) CODEX_TOOL_CALL_ID and its two package variables too.
        tool_shell_vars=(
            "CODEX_SESSION_ID",
            "CODEX_TOOL_CALL_ID",
            "CODEX_CI",
            "CODEX_SANDBOX_NETWORK_DISABLED",
            "CODEX_PERMISSION_PROFILE",
            "CODEX_APPLY_PATCH_PRESERVE_LINE_ENDINGS",
            "CODEX_VERSION",
            "CODEX_MANAGED_BY_NPM",
            "CODEX_MANAGED_PACKAGE_ROOT",
        ),
        # `codex exec resume <id> -c developer_instructions=Y` kept the thread's first X
        # and dropped Y; a later resume without -c still carried X (0.162.1).
        resume_keeps_system_prompt=True,
        # -c and -a as well. `launch` and `fleet spawn` own both, as 0.9.2's window launch did
        # (#105): -a is their --account, so Codex's own is spelled --ask-for-approval or given
        # after --; -c is their binary, and -c KEY=VALUE stays Codex's by its shape.
        value_options=frozenset(
            {
                "--model",
                "-m",
                "--config",
                "-c",
                "--add-dir",
                "--cd",
                "-C",
                "--image",
                "-i",
                "--profile",
                "-p",
                "--sandbox",
                "-s",
                "--ask-for-approval",
                "-a",
                "--enable",
                "--disable",
                "--local-provider",
                "--remote",
                "--remote-auth-token-env",
                "--color",
                "--output-schema",
                "--output-last-message",
                "-o",
            }
        ),
        switch_options=frozenset(
            {
                "--no-alt-screen",
                "--yolo",
                "--search",
                "--oss",
                "--json",
                "--approve-for-me",
                "--dangerously-bypass-approvals-and-sandbox",
                "--dangerously-bypass-hook-trust",
                "--no-daemon",
                "--strict-config",
                "--skip-git-repo-check",
                "--ephemeral",
                "--ignore-user-config",
                "--ignore-rules",
            }
        ),
    )

    @property
    def telemetry_reader(self) -> TelemetryReader:
        from aisquare.core.agent_adapters.codex_config import CodexTelemetry

        return CodexTelemetry()

    price_table: PriceTable | None = PRICE_TABLE

    @property
    def model_list(self) -> AgentModelList:
        from aisquare.core.agent_adapters.codex_models import CodexModels

        # Its lowest level is one the picker shows for no model: a launch may still name it.
        return CodexModels(REASONING_EFFORTS[1:], canonical_model)

    @property
    def transcript_reader(self) -> AgentTranscript:
        # Loaded when asked: by Remote, and at a turn's end for its token usage (`usage`), where
        # the reader and rich's cell widths cost a Stop hook about 5 ms.
        from aisquare.core.agent_adapters.codex_transcript import CodexTranscript

        return CodexTranscript()

    def config_dir(self, home: Path, env: Mapping[str, str], explicit: Path | None = None) -> Path:
        return config_home(self, home, env, explicit)

    def upgrade_hint(self, binary: str) -> str:
        return self.install_hint

    def layout_version(self, binary: str) -> str | None:
        """From the install layout: the standalone installer links ``…/releases/<version>-
        <target>/bin/codex``; npm's ``@openai/codex`` has a ``package.json`` above its
        ``bin``. Neither: ``None``."""
        try:
            resolved = Path(binary).resolve()
        except (OSError, RuntimeError):
            return None
        match = re.search(r"/releases/(\d+\.\d+\.\d+[^/-]*)", resolved.as_posix())
        if match:
            return match.group(1)
        return package_version(str(resolved))

    def hooks_switch(
        self, home: Path, settings_path: Path, args: Sequence[str] = ()
    ) -> HooksSwitch | None:
        """``hooks = false`` under ``[features]``, or its deprecated alias ``codex_hooks``,
        in ``config.toml``, in the profile ``-p`` layers on it, or in ``args`` (``-c
        features.hooks=false``, ``--disable hooks``), a later layer winning and the
        canonical key winning over the alias wherever either is set, as Codex 0.162.1
        merges them."""
        user = home / "config.toml"
        layers: list[tuple[dict[str, Any], Path | None, str]] = [(_toml_features(user), user, "")]
        profile = next(reversed(option_values(args, "-p", "--profile")), None)
        if profile and Path(profile).name == profile and profile not in {".", ".."}:
            selected = home / f"{profile}.config.toml"
            layers.append((_toml_features(selected), selected, ""))
        for item in option_occurrences(args, "-c", "--config", "--enable", "--disable"):
            option = item.prefix.rstrip("=") or args[item.index]
            spelled = f"{option} {item.value}"
            if option in {"--enable", "--disable"}:
                layers.append(({item.value: option == "--enable"}, None, spelled))
                continue
            key, separator, raw = item.value.partition("=")
            if separator and key.strip().startswith("features."):
                try:
                    value = tomllib.loads("value=" + raw)["value"]
                except (ValueError, RecursionError):
                    continue  # Codex reads it as a string, which no feature switch takes
                layers.append(({key.strip().removeprefix("features."): value}, None, spelled))
        decided: dict[str, tuple[bool, Path | None, str]] = {}
        for features, path, spelled in layers:
            for key in ("hooks", "codex_hooks"):
                if isinstance(features.get(key), bool):
                    decided[key] = (features[key], path, spelled)
        key = "hooks" if "hooks" in decided else "codex_hooks"
        if key not in decided or decided[key][0]:
            return None
        _, path, spelled = decided[key]
        if path is None:
            return HooksSwitch(f"`{spelled}`")
        return HooksSwitch(f"`{key} = false` under [features]", path)

    def hook_entry(self, spec: HookSpec, command: str) -> dict[str, Any]:
        """``{"type": "command", "command": …, "timeout": <seconds>}`` in a ``hooks.json``
        group (:func:`command_entry`), as Claude Code's ``settings.json`` writes one."""
        return command_entry(spec, command)

    def lasting_installs(self, home: Path) -> tuple[LastingInstall, ...]:
        """What ``home``'s ``config.toml`` keeps of aisquare's: each ``[mcp_servers.<name>]``
        whose ``command`` and ``args`` run aisquare, and the aisquare plugin, a ``[plugins.
        "aisquare@<marketplace>"]`` table without ``enabled = false``, each with the
        ``codex`` command that removes it (:func:`_aimed`). ``config.toml`` is Codex's own
        file, which a running Codex rewrites too (trust, plugins), so it is never edited
        here. A launch's ``-c mcp_servers.aisquare…`` (:meth:`mcp_args`) is written nowhere:
        there is nothing of it to find."""
        from aisquare.core import agents
        from aisquare.core.agent_adapters.lasting import fetches_aisquare, runs_aisquare

        path = agents.dir_identity(home / "config.toml")
        config = codex_config.read_layer(path)
        servers = config.get("mcp_servers")
        plugins = config.get("plugins")
        found = [
            LastingInstall(
                self.id,
                "mcp",
                str(name),
                path,
                home,
                _aimed(["codex", "mcp", "remove", str(name)], home),
                fetches=fetches_aisquare(spec),
            )
            for name, spec in (servers.items() if isinstance(servers, dict) else ())
            if runs_aisquare(spec)
        ]
        found += [
            LastingInstall(
                self.id,
                "plugin",
                str(plugin_id),
                path,
                home,
                _aimed(["codex", "plugin", "remove", str(plugin_id)], home),
                fetches=True,
            )
            for plugin_id, table in (plugins.items() if isinstance(plugins, dict) else ())
            if str(plugin_id).partition("@")[0] == PLUGIN
            and isinstance(table, dict)
            and table.get("enabled", True) is not False
        ]
        return tuple(found)

    def decode_event(self, payload: Mapping[str, Any]) -> AgentEvent | None:
        """Codex's command hook protocol: one ``aisquare hook codex`` for every event,
        named by ``hook_event_name``. A payload without a session id, or with one past
        256 characters, is not one of ours.

        A ``PermissionRequest`` is ``attention`` only when the human answers it: Codex
        fires it for its automatic reviewer's requests too (``--approve-for-me``, no
        prompt in the pane) with the same payload, so the session's rollout says which
        (:func:`~aisquare.core.codex_accounts.approvals_reviewer`); one it cannot read
        rings the bell, as a request nobody answers is worse than a false one.
        Measured on 0.162.1: PreToolUse comes before it, and PostToolUse (allowed),
        Interrupt (Esc) or Stop after.

        A ``prompt`` and a ``stop`` carry the model and the reasoning effort the rollout's
        newest turn ran with (:func:`turn_settings`): Codex's hooks carry no effort, and its
        ``Stop`` no model (0.162.1). A model the payload names wins."""
        native = payload_text(payload, "session_id")
        event = payload_text(payload, "hook_event_name")
        kind = _EVENTS.get(event or "")
        if not native or len(native) > 256 or kind is None:
            return None
        if event == "PreToolUse" and payload.get("tool_name") != "request_user_input":
            return None
        transcript = payload_text(payload, "transcript_path")
        if (
            event == "PermissionRequest"
            and transcript is not None
            and approvals_reviewer(Path(transcript)) == REVIEWERS["auto"]
        ):
            return None
        asks = "your approval" if event == "PermissionRequest" else "user input"
        model, effort = payload_text(payload, "model"), None
        if kind in ("prompt", "stop") and transcript is not None:
            ran, effort = turn_settings(Path(transcript))
            model = model or ran
        return AgentEvent(
            kind,  # type: ignore[arg-type]
            native,
            cwd=payload_cwd(payload),
            prompt=payload_text(payload, "prompt") if kind == "prompt" else None,
            transcript_path=payload_text(payload, "transcript_path"),
            model=model,
            effort=effort,
            source=payload_text(payload, "source") if kind == "session_start" else None,
            stop_hook_active=bool(payload.get("stop_hook_active")),
            turn_id=payload_text(payload, "turn_id"),
            message=f"{self.label} needs {asks}" if kind == "attention" else None,
        )

    def encode_reply(self, kind: EventKind, reply: str | None) -> str:
        """Context is plain stdout; a Stop that keeps the turn going is the ``block``
        decision, as JSON on exit 0."""
        if not reply:
            return ""
        return block_reply(reply) if kind == "stop" else reply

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

        # Resolve preferences first; only the effective AISquare-owned value is
        # validated by model_args after native overrides have been applied.
        result = resolve_model(self.id, role, env=env, effort=effort)
        level = self.effort_alias(result.effort)
        notes = []
        if level != result.effort.strip().lower():
            notes.append(f"Codex maps {result.effort!r} to native reasoning effort {level!r}.")
        elif level and level not in REASONING_EFFORTS:
            notes.append(
                f"Codex reasoning effort {level!r} is not one rlx knows "
                f"({', '.join(REASONING_EFFORTS)}); it is passed on for Codex to validate."
            )
        return result.model_copy(update={"effort": level, "notes": notes})

    @staticmethod
    def effort_alias(effort: str) -> str:
        normalized = effort.strip().lower()
        return EFFORT_ALIASES.get(normalized, normalized)

    def native_choice(self, args: Sequence[str]) -> NativeChoice:
        """``-c model=…``/``-c model_reasoning_effort=…``, and ``--model``/``-m`` over both.
        The effort is a native config value, Codex's to validate: no ``effort_index``. rlx's
        ``--effort`` is read as the ``-c model_reasoning_effort`` it becomes (:meth:`native_args`),
        the last of the two winning."""
        model = effort = None
        for item in option_occurrences(args, "-c", "--config", EFFORT_FLAG):
            if args[item.index].partition("=")[0] == EFFORT_FLAG:
                effort = item.value.strip().lower()
                continue
            parsed = config_assignment(item.value)
            if parsed is None:
                continue
            key, native = parsed
            if key == "model":
                model = native
            elif key == "model_reasoning_effort":
                effort = native
        models = option_values(args, *MODEL_FLAGS)
        return NativeChoice(models[-1] if models else model, effort)

    def native_args(self, args: list[str]) -> list[str]:
        """``args`` with each rlx ``--effort <level>`` before Codex's ``--`` (a Claude Code
        binding's, a role's) as Codex's ``-c model_reasoning_effort="<level>"`` in its place,
        the level through :meth:`reasoning_effort` (``ultracode`` is ``max``; a value that is
        no level name raises :class:`BadEffortError`), and an effort alias given natively made
        native."""

        def level(value: str) -> str:
            native = self.reasoning_effort(value)
            if native is None:
                raise BadEffortError(
                    f"{EFFORT_FLAG} requires a reasoning level, not an empty value"
                )
            return native

        args = list(args)
        for item in reversed(list(option_occurrences(args, EFFORT_FLAG))):
            args[item.index : item.value_index + 1] = [
                "-c",
                f'model_reasoning_effort="{level(item.value)}"',
            ]

        def config(value: str) -> str:
            parsed = config_assignment(value)
            if parsed is not None:
                key, effort = parsed
                if (
                    key == "model_reasoning_effort"
                    and self.effort_alias(effort) != effort.strip().lower()
                ):
                    return key + '="' + self.effort_alias(effort) + '"'
                if key in {"model", "model_reasoning_effort"}:
                    return key + "=" + value.partition("=")[2]
            return value

        return rewrite_option_values(args, config, "-c", "--config")

    def mcp_args(
        self,
        executable: str,
        args: list[str],
        env_vars: list[str] | None = None,
    ) -> LaunchPart:
        return LaunchPart(
            (
                "-c",
                f"mcp_servers.aisquare.command={json.dumps(executable)}",
                "-c",
                f"mcp_servers.aisquare.args={json.dumps(args)}",
                "-c",
                f"mcp_servers.aisquare.env_vars={json.dumps(env_vars or [])}",
                "-c",
                "mcp_servers.aisquare.required=false",
            )
        )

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
        """Every tool feature off (:data:`TOOL_FEATURES`, ``web_search="disabled"``), then
        the server as ``-c mcp_servers.<server>.*``, :meth:`mcp_args`' shape, with
        ``default_tools_approval_mode="approve"``, and every other server its config layers
        name for this launch switched off. Measured on 0.162.1 through these arguments: the
        request offered the server's tools, ``request_user_input`` and the MCP-resource
        readers, and ``exec`` ran a call of the server's tool unasked, which without that key
        it declined ("MCP tool call requires approval, but approval policy is never").

        Codex has no ``--strict-mcp-config``: an operator's ``mcp_servers`` table loads beside
        the server (a ``-c mcp_servers={…}`` inline table merges into it, measured), so each
        server :func:`_mcp_servers` finds in this launch's layers gets ``-c mcp_servers.
        <name>.enabled=false`` (measured: with one in ``home``'s ``config.toml`` and one in a
        trusted project's ``.codex/config.toml``, the request carried the server's tools
        alone). Only the layers' own: ``enabled=false`` on a name no layer defines makes
        Codex refuse its config ("invalid transport", measured). A Codex MCP server starts
        with ``HOME``, ``LC_CTYPE``, ``PATH`` and its ``env`` table alone (measured), so the
        names in ``inherit`` go in as its ``env_vars``, which hands it the session's values.
        ``ValueError`` for a server name, the server's or an operator's, that is not a bare
        TOML key, which a ``-c`` key cannot hold.

        Last, the TUI's own server (:data:`TUI_TOOLS_SERVER`) is named, with the server's
        command, and switched off: with the features above off, the TUI still offered its
        worktree tools beside the server's (SMOKE8 8b, 0.162.1 and 0.164.0)."""
        mine = (server, TUI_TOOLS_SERVER)
        others = [name for name in _mcp_servers(home, launch_args, cwd) if name not in mine]
        table = f"mcp_servers.{_bare_key(server)}"
        off = _servers_off(others)
        pairs = ", ".join(f"{json.dumps(name)} = {_toml_string(v)}" for name, v in env.items())
        return [
            *_TOOLS_OFF,
            "-c",
            f"{table}.command={_toml_string(command)}",
            "-c",
            f"{table}.args=[{', '.join(map(_toml_string, args))}]",
            "-c",
            f"{table}.env={{{pairs}}}",
            "-c",
            f"{table}.env_vars=[{', '.join(map(_toml_string, inherit))}]",
            "-c",
            f'{table}.default_tools_approval_mode="approve"',
            *off,
            "-c",
            f"mcp_servers.{TUI_TOOLS_SERVER}.command={_toml_string(command)}",
            "-c",
            f"mcp_servers.{TUI_TOOLS_SERVER}.enabled=false",
        ]

    def instruction_files(self, home: Path, cwd: Path | None) -> tuple[Path, ...]:
        """Measured on 0.164.0 (SCOPE #113 main-274, N4, and again for the blank and empty
        files and a folder outside git): in ``$CODEX_HOME``, the first of
        ``AGENTS.override.md`` and ``AGENTS.md`` that reads and is not blank; then, from the
        git root (the nearest folder up from ``cwd`` holding ``.git``, the filesystem's root
        aside) down to ``cwd``, or in ``cwd`` alone outside a repository, each folder's
        ``AGENTS.override.md`` where it is there, an empty one included, which leaves that
        folder's ``AGENTS.md`` unread, else its ``AGENTS.md``. Nothing above the git root, and
        never a ``CLAUDE.md``. Codex's defaults: no ``project_root_markers`` or
        ``project_doc_fallback_filenames`` of the operator's, and at most
        ``project_doc_max_bytes`` (32 KiB) of the project's files. ``cwd`` ``None``: both
        of the config dir's, the override first."""
        own = tuple(home / name for name in _INSTRUCTIONS)
        if cwd is None:
            return own
        loaded = next((path for path in own if _not_blank(path)), None)
        return (*((loaded,) if loaded is not None else ()), *_project_instructions(cwd))

    def browser_tools(self, home: Path) -> list[str] | None:
        """Codex's own browser, as ``config.toml`` in ``home`` has it: the ``browser_use``
        feature (stable and on unless ``[features] browser_use = false``, 0.162.1), each
        enabled ``browser@<marketplace>`` plugin (``browser@openai-bundled``), and the Chrome
        DevTools MCP server ``install.sh --with chrome-devtools`` registers (``codex mcp add``)."""
        config = codex_config.read_layer(home / "config.toml")
        features = config.get("features")
        found = []
        if not (isinstance(features, dict) and features.get("browser_use") is False):
            found.append("the browser_use feature")
        plugins = config.get("plugins")
        for plugin_id, table in plugins.items() if isinstance(plugins, dict) else ():
            if str(plugin_id).partition("@")[0] != "browser":
                continue
            if isinstance(table, dict) and table.get("enabled", True) is not False:
                found.append(f"the {plugin_id} plugin")
        if self.mcp_registration.registered(home, DEVTOOLS_NAME, DEVTOOLS_PACKAGE):
            found.append(f"the {DEVTOOLS_NAME} MCP server")
        return found

    def validate(self, model: str | None, effort: str | None) -> None:
        self.reasoning_effort(effort)

    def claims_model(self, model: str) -> bool:
        """OpenAI's families (:data:`OPENAI_FAMILIES`), the catalog it bundles
        (:data:`BUNDLED_MODELS`) and its price table's models (:data:`PRICES`): ``gpt-x`` is
        Codex's whether or not it is priced."""
        name = canonical_model(model)
        return (
            OPENAI_FAMILIES.match(name) is not None
            or name in BUNDLED_MODELS
            or PRICE_TABLE.price_for(model) is not None
        )

    def role_defaults(self, role: str, *, binary: str, args: Sequence[str]) -> harness.RoleDefaults:
        """None: the ui-tester's browser is Codex's ``browser_use`` feature (stable and on
        in 0.162.1) and its bundled browser plugin, read by ``aisquare doctor``
        (:meth:`browser_tools`), not a flag; Claude Code's ``--chrome`` is not Codex's."""
        return harness.RoleDefaults()

    def first_prompts_since(
        self, home: Path, cwd: Path, since: datetime, pane: PaneProcesses
    ) -> PromptRecord | None:
        """Its rollouts' ``user`` messages (``codex_prompts``): Codex fires its first hook only
        with its first prompt, and none at all with its hooks untrusted, so its rollout is what
        says a first message ran. A rollout is named for no process, so it is the row's when the
        pane's processes hold it open (measured on 0.164.0): another agent's, begun in the same
        folder on the same home, is not."""
        from aisquare.core.agent_adapters.codex_prompts import prompts_since

        return prompts_since(home, cwd, since, pane)

    def tool_policy(
        self,
        role: str,
        *,
        binary: str,
        args: Sequence[str],
        fleet: FleetSettings,
        effort: str | None = None,
    ) -> harness.ToolPolicy:
        """Withheld, with a note: Codex has no tool deny list and no skill-listing setting;
        what its tools may do is its sandbox's and approvals' (the role's ``permission``,
        :meth:`permission_args`)."""
        return harness.withheld_policy(
            role,
            binary,
            fleet,
            why=f"runs {self.label}, whose tools are its sandbox's and approvals'",
        )

    def model_args(self, model: str | None, effort: str | None) -> list[str]:
        effort = self.reasoning_effort(effort)
        return (["--model", model] if model else []) + (
            ["-c", f'model_reasoning_effort="{effort}"'] if effort else []
        )

    def merged_args(self, under: Sequence[str], over: Sequence[str]) -> list[str]:
        """``under`` less each option of :data:`TAKEN_ONCE` and :data:`SWITCHED_ONCE` that
        ``over`` names, which Codex would not start on given twice, and each ``-c`` key
        ``over`` sets (``model_reasoning_effort`` among them), whose last Codex runs: one
        option once, ``over``'s. A model ``over`` names either way (``--model``, ``-c
        model=…``) takes both of ``under``'s: :meth:`native_choice` reads the two as one
        choice, the flag over the key."""
        return without_options_named(
            under,
            over,
            once=TAKEN_ONCE,
            switches=SWITCHED_ONCE,
            keyed=("-c", "--config"),
            same={"model": MODEL_FLAGS},
        )

    @staticmethod
    def reasoning_effort(effort: str | None) -> str | None:
        """The level for ``model_reasoning_effort``: a known one, or any level-shaped name.

        Levels depend on the model (Codex's config reference), so a name AISquare does
        not know is Codex's to accept or refuse. One that is not a name at all cannot
        be one and would not survive the TOML value it is written into.
        """
        if effort is None or not effort.strip():
            return None
        normalized = CodexAdapter.effort_alias(effort)
        if not re.fullmatch(r"[a-z][a-z0-9_-]*", normalized):
            raise BadEffortError(
                f"Codex reasoning effort must be a level name such as "
                f"{', '.join(REASONING_EFFORTS)}, not {effort!r}"
            )
        return normalized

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
        """The fleet's sandbox and approval flags for ``role``, from its settings in Codex's
        words.

        With none chosen (``sandbox``, ``approval`` and ``approve_for_me`` unset), the
        role's built-in permission (``PermissionIntent.for_role``, :meth:`permission_args`):
        ``--approve-for-me`` (Codex's automatic reviewer, in the workspace-write sandbox),
        the analogue of Claude Code's ``auto`` mode, and for a reviewer's seats the
        read-only sandbox with that same reviewer. Codex refuses ``--approve-for-me``
        beside ``--sandbox`` or ``--ask-for-approval``, so a chosen sandbox or policy runs
        without it (``approve_for_me = true`` beside one is refused). A chosen sandbox is
        the store's profile for it (:meth:`store_access`; ``danger-full-access`` is
        ``--sandbox``), and ``on-request`` without ``--approve-for-me`` is the human's to
        answer (``approvals_reviewer="user"``). What the ``native`` arguments already
        choose is not given a second time.
        """
        # Native modes are deliberately distinct from Claude's approval vocabulary. In the app
        # and on the phone, each refusal says where in rlx to choose, never a flag or a key
        # (R13; manager #5646 on #86).
        if sandbox is not None and permission_mode is not None:
            # Where the app or the phone meets it, a Restart replayed the mode the agent was
            # started with (``LaunchSpec.permission_mode``), and its role has a sandbox since:
            # the Spawn dialog never passes a mode for Codex (tester #5701).
            # A Restart, Fresh or not, replays that mode; the phone has no Spawn (manager #5876,
            # nit 4).
            role_sandbox = f" ({sandbox})" if sandbox else ""
            together = (
                f"this agent was started with a permission of its own ({permission_mode}), and "
                f"its role now has a sandbox{role_sandbox}, which Codex cannot take together: to "
                "restart it as it was, set the role's sandbox back to Role default in "
                f"{ROLES_IN_SETTINGS}, which changes it for every agent of the role; to run it "
                "on the role's sandbox, stop it and spawn it again"
            )
            raise ValueError(
                prog.shell_advice(
                    "Use --sandbox for Codex, without --permission-mode",
                    app=f"{together} (that starts a new conversation)",
                    phone=f"{together} on the machine (that starts a new conversation)",
                )
            )
        sandbox = sandbox if sandbox is not None else permission_mode
        if sandbox is not None and sandbox not in {
            "",
            "read-only",
            "workspace-write",
            "danger-full-access",
        }:
            raise ValueError(
                prog.shell_advice(
                    "Codex permission mode must be read-only, workspace-write, or "
                    "danger-full-access; Claude permission modes cannot be reused",
                    app="Codex's sandbox is read-only, workspace-write or danger-full-access, "
                    f"never a Claude Code permission mode: {IN_THE_ROLES}",
                )
            )
        if approval is not None and approval not in APPROVAL_POLICIES:
            raise ValueError(
                f"Codex approval policy must be {' or '.join(APPROVAL_POLICIES)}, not {approval!r}"
                + prog.shell_advice("", app=f": {IN_THE_ROLES}")
            )
        if approve_for_me is None and sandbox is None and approval is None:
            return list(self.permission_args(PermissionIntent.for_role(role), role, native).args)
        reviewer = harness.only_reads(role)
        native_sandbox, native_approval = _native_approvals(native)
        if approve_for_me:
            clash = (
                f"--sandbox {sandbox}"
                if sandbox not in (None, "", "workspace-write")
                else f"--ask-for-approval {approval}"
                if approval is not None
                else native_sandbox or native_approval
            )
            if clash is not None:
                chosen = (
                    f"the {sandbox} sandbox"
                    if sandbox not in (None, "", "workspace-write")
                    else f"approval {approval}"
                    if approval is not None
                    else "the sandbox or approval its own args give"
                )
                raise ValueError(
                    prog.shell_advice(
                        f"Codex --approve-for-me reviews approvals in the workspace-write sandbox "
                        f"and cannot run with {clash}; set fleet.roles.{role}.approve_for_me = "
                        "false to use it",
                        app="Codex's approve for me reviews approvals only in the workspace-write "
                        f"sandbox, so it cannot run with {chosen}: turn approve for me off for "
                        f"{role}, or choose another sandbox and approval, in {ROLES_IN_SETTINGS}",
                    )
                )
            return ["--approve-for-me", *self._sandbox("workspace", native)]
        if sandbox is None:
            sandbox = "read-only" if reviewer else "workspace-write"
        if approval is None and reviewer:
            approval = "on-request"
        return [
            *(["--ask-for-approval", approval] if approval and native_approval is None else []),
            *(self._reviewer("ask", native) if approval != "never" else []),
            *(self._sandbox(_SCOPES.get(sandbox, "full"), native) if sandbox else []),
        ]

    def args_refusal(
        self, args: Sequence[str], *, may_prompt: bool, home: Path | None = None
    ) -> str | None:
        """Up to Codex's ``--``: a flag of :data:`FOREIGN_FLAGS`, with why, and a short one of
        :data:`SHARED_SHORT` without Codex's value (Claude Code's), ``-p <name>`` included where
        ``home`` holds no ``<name>.config.toml`` (none asked while ``home`` is ``None``); an
        ``--effort``
        :meth:`native_args` cannot make Codex's (no level, or no level name); an ``--add-dir``
        with no folder, and unless ``may_prompt`` a word after its folder, which Codex would
        read as its prompt. Every other option is Codex's to refuse.

        In the app and on the phone (``prog.shell_advice``), a Claude Code flag's refusal names
        the flag given and why in :data:`APP_REASONS`' words: no flag of Codex's, no key of a
        setting (R13; validator #5592, gap 3). At a shell, byte for byte what it was."""
        head = _before_separator(args)
        for at, arg in enumerate(head):
            name, inline, folder = arg.partition("=")
            if arg in SHARED_SHORT:
                given = head[at + 1] if at + 1 < len(head) else None
                if arg == "-c" and (given is None or not is_config_assignment(given)):
                    return prog.shell_advice(
                        "-c without key=value is Claude Code's --continue, which Codex has no "
                        f"equivalent for: {FOREIGN_FLAGS['--continue']}",
                        app="-c with no setting after it is Claude Code's continue, which Codex "
                        f"has no equivalent for: {APP_REASONS[FOREIGN_FLAGS['--continue']]}",
                    )
                if arg == "-p" and (given is None or not _PROFILE_NAME.fullmatch(given)):
                    return prog.shell_advice(
                        "-p without a profile name is Claude Code's --print, which Codex has no "
                        f"equivalent for: {FOREIGN_FLAGS['--print']}; Codex's is "
                        "--profile <name>",
                        app="-p with no profile name is Claude Code's print mode, which Codex "
                        f"has no equivalent for: {APP_REASONS[FOREIGN_FLAGS['--print']]}",
                    )
                if (
                    arg == "-p"
                    and home is not None
                    and not (home / f"{given}.config.toml").is_file()
                ):
                    return prog.shell_advice(
                        f"-p {given} names no Codex profile (no {given}.config.toml in its Codex "
                        "home), so it is Claude Code's --print, which Codex has no equivalent "
                        f"for: {FOREIGN_FLAGS['--print']}; Codex's is --profile <name>",
                        app=f"-p {given} names no profile in its Codex home, so it is Claude "
                        "Code's print mode, which Codex has no equivalent for: "
                        f"{APP_REASONS[FOREIGN_FLAGS['--print']]}",
                    )
                continue
            if name in FOREIGN_FLAGS:
                why = FOREIGN_FLAGS[name]
                return prog.shell_advice(
                    f"{name} is a Claude Code flag Codex has no equivalent for: {why}",
                    app=f"{name} is a Claude Code flag Codex has no equivalent for: "
                    f"{APP_REASONS[why]}",
                )
            if name == EFFORT_FLAG:
                given = folder if inline else head[at + 1] if at + 1 < len(head) else ""
                try:
                    if self.reasoning_effort("" if given.startswith("-") else given) is None:
                        return f"{EFFORT_FLAG} is given no level"
                except BadEffortError as exc:
                    return str(exc)
                continue
            if name != "--add-dir":
                continue
            if not inline:
                folder = head[at + 1] if at + 1 < len(head) else "-"
            if not folder or (folder.startswith("-") and not inline):
                return "--add-dir is given no folder"
            following = head[at + 1 :] if inline else head[at + 2 :]
            more_folders = list(takewhile(lambda word: not word.startswith("-"), following))
            if more_folders and not may_prompt:
                one_each = " ".join(f"--add-dir {path}" for path in (folder, *more_folders))
                return (
                    f"--add-dir takes one folder, and Codex would read {more_folders[0]!r} as "
                    f"its prompt: write {one_each}"
                )
        return None

    def default_model(self, home: Path | None = None) -> str | None:
        return None  # its own default

    def held_back(self, folder: Path, home: Path) -> tuple[str, ...]:
        return ()  # it asks whether to trust a folder itself

    def default_intent(self, role: str) -> PermissionIntent | None:
        return None  # every agent's (``PermissionIntent.for_role``)

    def permission_args(
        self, intent: PermissionIntent, role: str, native: Sequence[str] = ()
    ) -> PermissionArgs:
        """:meth:`_permission_flags`: it reviews ``auto`` itself (``approves_for_me``)."""
        return PermissionArgs(tuple(self._permission_flags(intent, role, native)))

    def _permission_flags(
        self, intent: PermissionIntent, role: str, native: Sequence[str] = ()
    ) -> list[str]:
        """The write scope is the sandbox, the approvals who answers what it does not
        allow (measured on 0.162.1):

        - ``read_only`` and ``workspace`` are the store's profile (:meth:`store_access`),
          never ``--sandbox``, which would replace it; ``full`` is ``--sandbox
          danger-full-access``.
        - ``auto`` is Codex's automatic reviewer: ``--approve-for-me`` in the workspace,
          ``on-request`` with ``approvals_reviewer="auto_review"`` read-only (a reviewer's
          seats); ``full:auto`` is refused, as ``--approve-for-me`` runs only in
          workspace-write.
        - ``ask`` is ``on-request`` with ``approvals_reviewer="user"``: the human answers,
          on a resumed thread too, which keeps the reviewer it ran under otherwise, and
          whatever config.toml names.
        - ``never`` is ``--ask-for-approval never``.

        What ``native`` already chooses wins and is not given twice: ``--approve-for-me``
        cannot sit beside a native sandbox or policy (Codex refuses the launch), so it is
        left to them, and a native sandbox or reviewer is the operator's
        (:meth:`_sandbox`)."""
        if intent.approvals == "auto" and intent.write == "full":
            raise ValueError(
                "Codex reviews approvals automatically only in the workspace-write sandbox; "
                + prog.shell_advice(
                    "use full:ask or full:never",
                    app=f"choose full:ask or full:never as the role's permission in "
                    f"{ROLES_IN_SETTINGS}",
                )
            )
        native_sandbox, native_approval = _native_approvals(native)
        sandbox = self._sandbox(intent.write, native)
        if intent.approvals == "auto" and intent.write == "workspace":
            return sandbox if native_sandbox or native_approval else ["--approve-for-me", *sandbox]
        approval = "never" if intent.approvals == "never" else "on-request"
        return [
            *(["--ask-for-approval", approval] if native_approval is None else []),
            *(self._reviewer(intent.approvals, native) if approval != "never" else []),
            *sandbox,
        ]

    def store_access(self, write: WriteScope, store: Path) -> list[str]:
        """``-c`` settings that run the session under the profile :data:`PERMISSION_PROFILE`:
        Codex's built-in one for ``write`` (``:read-only``, ``:workspace``) with ``store``
        read-only within it, all of it (:func:`store_read_only`), the more specific path
        winning over a writable one around it (the workspace, ``/tmp``). Each launch adds
        its broker's inbox, the one path there its sandbox may write (:meth:`broker_access`),
        with its reports and a manager's own state directory beside it.
        ``full`` runs unsandboxed: nothing to add. Never a path denied reading (``none``):
        with one, Codex reads its own instructions through its sandbox helper, and where
        bwrap cannot bring up loopback (a GitHub runner) the session did not start (CI on
        ca6d43ea).

        Measured on 0.162.1, with the store outside ``/tmp``: from a sandboxed command
        the store's database reads and does not write (``attempt to write a readonly
        database``), and no file there can be made or changed; ``aisquare note`` and
        ``aisquare task claim`` succeed on their first, sandboxed attempt through the
        broker in the TUI and ``exec``. The profile holds beside ``--approve-for-me`` and
        over a ``sandbox_mode`` in config.toml, and gives way to ``--sandbox`` and to a pick
        in Codex's own ``/permissions``, which drops it until the next launch. Codex's
        guards in the workspace (``.git``, ``.codex``, ``.agents``) still hold.
        """
        if write == "full":
            return []
        profile = f"permissions.{PERMISSION_PROFILE}"
        return [
            "-c",
            f"default_permissions={json.dumps(PERMISSION_PROFILE)}",
            "-c",
            f"{profile}.extends={json.dumps(_BUILT_IN_PROFILES[write])}",
            "-c",
            f"{profile}.filesystem={_filesystem(store_read_only(store), ())}",
        ]

    def sandbox_writes(
        self, args: Sequence[str], cwd: Path, home: Path | None = None
    ) -> SandboxWrites | None:
        """What Codex's sandbox may write for a session with ``args`` in ``cwd``, read as
        Codex layers its settings (``codex_config.layers``): the system's config,
        ``config.toml`` in ``home`` (its Codex home; ``None`` is this shell's), the profile
        ``-p`` selects (``<name>.config.toml`` beside it), the administrator's managed config
        over them, then ``args`` (review r13 of #113, finding 6; r14, finding 9; r15, finding
        4). ``None`` with no sandbox (``--sandbox danger-full-access``, ``sandbox_mode =
        "danger-full-access"``, the bypass flags). The sandbox is ``--sandbox``, else a
        ``-c sandbox_mode``, else the store's profile in ``args`` (which holds over a
        ``sandbox_mode`` in the files,
        measured on 0.162.1), else the files' ``sandbox_mode``. The workspace is ``-C``/
        ``--cd``'s directory, else ``cwd``. Measured on 0.162.1: ``read-only`` (the store's
        profile over ``:read-only``, or ``--sandbox read-only``) writes nothing but the
        profile's ``write`` paths, ``/tmp`` included; ``workspace-write`` (over
        ``:workspace``, ``--sandbox workspace-write``, ``--approve-for-me``, or no sandbox
        named: Codex's own default may be it, so it is taken as it) writes the workspace,
        ``/tmp`` and ``$TMPDIR``, with each ``--add-dir`` and every layer's
        ``sandbox_workspace_write.writable_roots`` (a table key or an inline table: all of
        them, the more writable reading). The profile's ``read`` paths are read-only
        within its writable ones, the more specific winning."""
        if any(arg in ("--dangerously-bypass-approvals-and-sandbox", "--yolo") for arg in args):
            return None
        codex_home = home if home is not None else _codex_home(None)
        files = codex_config.layers(codex_home, args)  # the managed one the files' last word
        settings: dict[str, str] = {}
        for value in option_values(args, "-c", "--config"):
            parsed = config_assignment(value)
            if parsed is not None:
                settings[parsed[0]] = value.partition("=")[2].strip()
        modes = option_values(args, "--sandbox", "-s")
        mode = modes[-1] if modes else None
        if mode is None and "sandbox_mode" in settings:
            mode = settings["sandbox_mode"].strip().strip("\"'")
        table = _filesystem_table(settings.get(f"permissions.{PERMISSION_PROFILE}.filesystem"))
        if mode is None and "default_permissions" in settings:
            extends = settings.get(f"permissions.{PERMISSION_PROFILE}.extends", "")
            mode = "read-only" if "read-only" in extends else "workspace-write"
        if mode is None:
            for layer in reversed(files):
                if isinstance(layer.get("sandbox_mode"), str):
                    mode = layer["sandbox_mode"]
                    break
        if mode == "danger-full-access":
            return None
        dirs = option_values(args, "-C", "--cd")
        workspace = (cwd / dirs[-1]) if dirs else cwd
        written = [Path(path) for path, at in table.items() if at == "write"]
        read = tuple(Path(path) for path, at in table.items() if at == "read")
        temporary = [
            Path("/tmp"),
            *([Path(os.environ["TMPDIR"])] if os.environ.get("TMPDIR") else []),
        ]
        if mode == "read-only":
            return SandboxWrites(tuple(written), read, None, ())
        listed: list[object] = []
        for layer in files:
            nested = layer.get("sandbox_workspace_write")
            if isinstance(nested, dict) and isinstance(nested.get("writable_roots"), list):
                listed += nested["writable_roots"]
        for key, wrapped in (
            ("sandbox_workspace_write.writable_roots", "v = {}"),
            ("sandbox_workspace_write", "v = {}"),
        ):
            if key not in settings:
                continue
            with suppress(tomllib.TOMLDecodeError, RecursionError, TypeError):
                found = tomllib.loads(wrapped.format(settings[key]))["v"]
                if isinstance(found, dict):
                    found = found.get("writable_roots", [])
                if isinstance(found, list):
                    listed += found
        added = [cwd / d for d in option_values(args, "--add-dir")]
        # `~olduser` names no home here: read as written, never a RuntimeError, which
        # cost the launch its store profile through the broker's catch-all (r14, 7).
        added += [cwd / expand_user(Path(item)) for item in listed if isinstance(item, str)]
        roots = [workspace, *temporary, *added, *written]
        return SandboxWrites(tuple(roots), read, workspace, tuple(temporary))

    def broker_access(
        self,
        args: Sequence[str],
        store: Path,
        inbox: Path,
        *,
        protect: Sequence[Path] = (),
        writable: Sequence[Path] = (),
    ) -> list[str] | None:
        """``args`` with every ``-c permissions.aisquare.filesystem=…`` (the store's
        profile, :meth:`store_access`) replaced by the store and ``protect`` read-only and
        ``inbox`` and ``writable`` writable: what the profile holds is this rule's,
        whatever a recorded launch spec said (one from before it had the store writable).
        ``None`` when ``args`` set no such table: the session runs unsandboxed or in a
        sandbox the operator chose. One ``-c`` cannot add a path to the table: Codex
        splits a ``-c`` key on every dot, and a home's path has them (``~/.rlx``).

        Measured on 0.162.1: a ``read`` path inside the writable workspace (or ``/tmp``)
        refuses every write under it, a path that does not exist yet included, which
        then cannot be made; nothing is left on the host where it was absent. Codex
        itself keeps ``.git`` and ``.agents`` read-only in the workspace."""
        key = f"permissions.{PERMISSION_PROFILE}.filesystem"
        table = _filesystem((*store_read_only(store), *protect), (inbox, *writable))
        found = False

        def rewrite(value: str) -> str:
            nonlocal found
            assigned, separator, _ = value.partition("=")
            if not separator or assigned.strip() != key:
                return value
            found = True
            return f"{key}={table}"

        rewritten = rewrite_option_values(args, rewrite, "-c", "--config")
        return rewritten if found else None

    def sandbox_mount_point(self, path: Path) -> bool:
        """From 0.180.0 its Linux sandbox makes the mount point of each missing read-only
        path itself, writable by its owner, and keeps a record of it
        (:func:`codex_mounts.mount_point`); up to 0.179.0 bwrap made it, no one's to write,
        which needs no record (``core.source_revision.mount_targets``)."""
        return codex_mounts.mount_point(path)

    def _sandbox(self, write: WriteScope, native: Sequence[str]) -> list[str]:
        """The sandbox for ``write``, unless ``native`` chose one: a native ``--sandbox``
        replaces any profile (the store is then the operator's to reach) and a sandbox
        setting (``-c sandbox_mode=…``) cannot sit beside one, while ``--approve-for-me``
        runs in the workspace's, the store with it."""
        chosen, _ = _native_approvals(native)
        if _native_setting(native, _SANDBOX_SETTINGS):
            return []
        if chosen == "--approve-for-me":
            return self.store_access("workspace", store_dir())
        if chosen is not None:
            return []
        if write == "full":
            return ["--sandbox", _SANDBOXES["full"]]
        return self.store_access(write, store_dir())

    @staticmethod
    def _reviewer(approvals: str, native: Sequence[str]) -> list[str]:
        """``approvals_reviewer`` for ``ask`` or ``auto``, unless ``native`` chose one, or
        chose a switch that settles it (``--approve-for-me``, ``--yolo``)."""
        chosen, _ = _native_approvals(native)
        if chosen in _APPROVAL_SWITCHES or _native_setting(native, ("approvals_reviewer",)):
            return []
        return ["-c", f"approvals_reviewer={json.dumps(REVIEWERS[approvals])}"]

    def label_args(self, label: str) -> LaunchPart:
        return LaunchPart()

    def resume_args(self, native_session_id: str, transcript_path: Path | None) -> list[str]:
        """``codex resume <SESSION_ID>``: the thread by its id, any options after it."""
        return ["resume", native_session_id]

    def fork_args(self, native_session_id: str, transcript_path: Path | None) -> ForkArgs | None:
        """``codex fork <SESSION_ID> -C .``: measured on 0.162.1, ``codex exec fork <id> "…"``
        wrote a new rollout, a new thread id, whose request carried the source's user turns.
        The new id comes from its first hook. A thread forks only within its own home, as it
        resumes (``resumes_across_homes`` is False).

        ``-C .`` is the fork's own directory, the one its window starts in (its worktree):
        started anywhere but the source's last cwd, a bare ``fork`` opens ``Working directory
        · fork``, whose highlight and Esc both run the fork in the SOURCE's tree, and waits
        there with no hook (SMOKE8 of #113). Measured on 0.162.1 and 0.164.0: with ``-C`` (a
        path or ``.``, before ``fork`` or after its id) neither opens it, even under a
        ``resume_cwd = "session"`` its "Always use session directory" saved, and the fork
        runs in that directory with the source's turns and its own line."""
        return ForkArgs(("fork", native_session_id, "-C", "."), mints_id=False)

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
        """``codex [options] resume [options] <thread id>``, ``exec resume`` as well: the first
        word after ``resume`` that is neither an option nor an option's value
        (``capabilities.value_options``). Its npm wrapper (``node …/bin/codex resume <id>``)
        and the native binary it starts both name it. ``resume --last``, a bare ``resume``
        (its picker) and a ``fork`` (whose source goes on unheld) name none, nor does what
        follows ``--``, a prompt."""
        start = next(
            (at for at, word in enumerate(args) if executable_name(word) == self.binary), None
        )
        if start is None:
            return None
        words = iter(args[start + 1 :])
        resumes = False
        for word in words:
            if word in ("--", "--last"):
                return None
            if word.startswith("-"):
                if "=" not in word and word in self.capabilities.value_options:
                    next(words, None)  # its value
                continue
            if resumes:
                return word
            if word == "resume":
                resumes = True
            elif word != "exec":
                return None  # another subcommand, or a prompt
        return None

    def confined_args(
        self, commands: Sequence[str], *, files: Sequence[Path], ask: str
    ) -> list[str] | None:
        return None  # its sandbox bounds folders and the network, not which commands run

    def confined_reply(
        self, payload: Mapping[str, Any], commands: Sequence[str], *, files: Sequence[Path]
    ) -> str:
        raise NotImplementedError("no Codex session is confined")

    def queue_args(self, native_session_id: str, message: str) -> list[str] | None:
        """``codex queue --thread <id> --message=<text>``: measured on 0.162.1 against an
        interactive TUI session busy with a turn, the message ran as its next turn. The
        text is joined to its option, as ``--message <text>`` parses one that starts with
        ``-`` (``--no-verify was wrong``, ``- [ ] step``) as an option of its own and the
        queue exits with "unexpected argument" (measured)."""
        return ["queue", "--thread", native_session_id, f"--message={message}"]

    def disable_native_teams(self) -> LaunchPart:
        return LaunchPart(("-c", "agents.enabled=false"))

    def fleet_settings(self, home: Path, args: Sequence[str]) -> LaunchPart:
        """``-c`` for each of :data:`FLEET_SETTINGS` no config layer of the operator's sets
        (``codex_config.operator_sets``: their overrides in ``args``, the system and user
        config of ``home``, its ``-p`` profile, the administrator's managed config; a layer
        that cannot be read may set it, and is left to): ``notice.
        hide_rate_limit_model_nudge=true`` keeps its ``Switch to gpt-6-luna for lower credit
        usage?`` dialog, opened past a turn near the five-hour limit while its hooks say
        waiting, out of a pane the fleet types into (measured on 0.162.1), and
        ``check_for_update_on_startup=false`` its ``Update available`` dialog out of a
        starting pane: an npm-installed 0.162.1 opened it once 0.163.0 was out (CI on
        72a88fc0), its first choice, which an Enter picks, running ``npm install -g
        @openai/codex``. A ``-c`` is over the managed config too, so one the administrator
        set is left as they set it, with a note that says so (review r18 of #113, 14).

        And :data:`NO_DAEMON` after them, unless ``args`` ask for it or for a ``--remote`` server
        (which Codex refuses it beside): a fleet launch's ``-c`` already keeps Codex off its
        shared background server, and saying so keeps 0.166.0's "requires embedded mode"
        warning out of the pane (measured on 0.166.0 and 0.164.0 in tmux, SMOKE12 O4)."""
        given: list[str] = []
        notes: list[str] = []
        managed = codex_config.read_layer(codex_config.MANAGED_CONFIG)
        for setting in FLEET_SETTINGS:
            key, _, value = setting.partition("=")
            try:
                if codex_config.operator_sets(home, list(args), key):
                    if codex_config.sets(managed, key):
                        notes.append(
                            f"{self.label}'s {key} is left as the administrator's "
                            f"{codex_config.MANAGED_CONFIG} sets it, not {value}"
                        )
                    continue
            except codex_config.NativeConfigError:
                continue
            given += ["-c", setting]
        if not any(_given(args, option) for option in (NO_DAEMON, *_REMOTE_OPTIONS)):
            given.append(NO_DAEMON)
        return LaunchPart(tuple(given), notes=tuple(notes))

    def settings_layer(
        self,
        settings: Mapping[str, Any],
        file: Path,
        *,
        home: Path,
        env: Mapping[str, str],
        cwd: Path,
    ) -> LaunchPart | None:
        """Its ``-c`` overrides, the top layer of its config, one a leaf (``a.b=<TOML>``):
        no file. Each value is the TOML Codex parses back as it was (:func:`_toml_value`),
        and ``ValueError`` refuses what a ``-c`` cannot say: a ``None`` (TOML has none) and
        a key that is not bare, which Codex would split on its dots into another path. None
        of its slots answers settings today; they spell their ``-c``."""
        return LaunchPart(
            tuple(
                arg
                for key, value in _leaves(settings)
                for arg in ("-c", f"{key}={_toml_value(value)}")
            )
        )

    def launch_line(self, argv: list[str], env: dict[str, str], *, home: Path) -> AgentStart:
        return AgentStart(argv)

    def unattended_env(self) -> Mapping[str, str]:
        """None: the dialogs Codex opens in a running pane are kept out by
        :meth:`fleet_settings` (its model-switch offer and update notice)."""
        return MappingProxyType({})

    def account_move_env(self) -> Mapping[str, str]:
        """None: a Codex thread is resumed only under the ``CODEX_HOME`` it ran under
        (``capabilities.resumes_across_homes``), so no login it began on is asked about."""
        return MappingProxyType({})

    def system_prompt_args(
        self, block: Path, text: str, args: Sequence[str], home: Path, *, cwd: Path
    ) -> list[str] | None:
        """``-c developer_instructions=<text>``: measured on 0.162.1 with a loopback provider
        (``exec`` and the TUI alike), the value is the first part of the request's second
        developer message, after Codex's own base prompt and before its skills list.
        ``model_instructions_file`` would REPLACE that base prompt, so it is not the seam.

        The ``-c`` replaces the operator's own ``developer_instructions`` (measured: theirs
        was then absent from the request), so the value is theirs, from every config layer of
        a session from ``home`` in ``cwd``, a trusted project's included
        (:func:`_developer_instructions`; review r17 of #113, finding 7), a blank line, then
        ``text``. ``None`` where
        ``args`` set ``developer_instructions`` themselves. A thread keeps the value of its
        first turn across ``codex resume`` and ignores a new one
        (``capabilities.resume_keeps_system_prompt``)."""
        for item in option_occurrences(args, "-c", "--config"):
            parsed = config_assignment(item.value)
            if parsed is not None and parsed[0] == "developer_instructions":
                return None
        own = _developer_instructions(home, args, cwd)
        value = f"{own.rstrip()}\n\n{text}" if own and own.strip() else text
        return ["-c", f"developer_instructions={_toml_string(value)}"]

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
        """``exec --ephemeral --skip-git-repo-check --sandbox read-only <no hooks>
        <no tools> --output-schema <schema> -o <out> [-m <model>] -``, measured on 0.162.1
        with a loopback provider: the request carries the schema as its strict
        ``json_schema`` text format, ``out`` holds the final JSON, no rollout is written, and
        ``-`` reads the prompt from stdin. ``features.hooks=false`` because the hooks a
        manager slot trusted fire under ``exec`` (``--ignore-user-config`` does not stop
        them), and with it none did: as ``--disable hooks``, which Codex makes the same setting
        of, where ``version`` has a feature of that name (:data:`_HOOKS_FEATURE_FROM`), else as
        the ``-c`` that Codex deprecated in 0.175.0.

        No tools, as Claude Code's ``--tools ""`` call has none: its stdin frames an
        untrusted source (review r17 of #113, finding 4). Every tool feature is off and web
        search (:meth:`tools_only_args`' switches), and every MCP server the config layers
        name for a session from ``home`` in ``cwd`` is switched off (:func:`_mcp_servers`,
        :data:`TUI_TOOLS_SERVER` too where a layer names it). Measured on 0.162.1 and 0.164.0
        with an MCP server in ``home``'s ``config.toml``: without them the request offered
        ``exec_command``, the multi-agent and goal tools, ``web_search`` and the server's
        tool; with them, ``request_user_input`` alone, which no feature switches off (M11).
        ``ValueError`` for a server name that is not a bare TOML key, which a ``-c`` key
        cannot hold."""
        return [
            "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            *(
                ["--disable", "hooks"]
                if _release(version) >= _HOOKS_FEATURE_FROM
                else ["-c", "features.hooks=false"]
            ),
            *_TOOLS_OFF,
            *_servers_off(_mcp_servers(home, [], cwd)),
            "--output-schema",
            str(schema),
            "-o",
            str(out),
            *(["-m", model] if model else []),
            "-",
        ]

    def headless_answer(self, stdout: str, out: Path) -> object | None:
        """``out`` read as JSON: ``-o`` writes the final message there, which
        ``--output-schema`` made the JSON."""
        try:
            if not out.is_file():  # a FIFO would block the read
                return None
            answer: object = json.loads(out.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return None
        return answer

    def skill_dirs(self, home: Path, repo: Path | None) -> SkillDirs:
        """Measured on 0.162.1, the request's skills list named a ``SKILL.md`` from each of
        ``$HOME/.agents/skills``, ``$CODEX_HOME/skills``, ``<repo>/.agents/skills`` and
        ``<repo>/.codex/skills`` (and its own ``$CODEX_HOME/skills/.system``). The user's
        ``.agents/skills`` comes first: every Codex home reads it, so one export there
        reaches every account."""
        from aisquare.core import agents

        return SkillDirs(
            (agents.home() / ".agents" / "skills", home / "skills"),
            (repo / ".agents" / "skills", repo / ".codex" / "skills") if repo is not None else (),
        )

    def telemetry_args(self, endpoint: str, *, keep_out: Sequence[str] = ()) -> LaunchPart:
        """Codex's own OTLP/HTTP log exporter (asynchronous; no model routing or auth
        change), without the user's prompts. Its headers come from the launch environment:
        0.162.1's exporter sends OTLP's ``OTEL_EXPORTER_OTLP_LOGS_HEADERS`` (measured).
        ``keep_out`` is the tools' shells' ``shell_environment_policy.exclude``, which
        keeps a variable from every command the agent runs while Codex's own process and
        its exporter keep it (measured on 0.162.1)."""
        config = "otel.exporter.otlp-http"
        excluded = ("-c", f"shell_environment_policy.exclude={json.dumps(list(keep_out))}")
        return LaunchPart(
            (
                "-c",
                f"{config}.endpoint={json.dumps(endpoint)}",
                "-c",
                f'{config}.protocol="json"',
                "-c",
                "otel.log_user_prompt=false",
                *(excluded if keep_out else ()),
            )
        )


#: The instruction files of one folder, in Codex's precedence: the override replaces the other.
_INSTRUCTIONS = ("AGENTS.override.md", "AGENTS.md")


def _not_blank(path: Path) -> bool:
    """Whether ``path`` reads as text that is not blank, as Codex reads its home's files."""
    try:
        return bool(path.read_text(encoding="utf-8").strip())
    except (OSError, UnicodeError):
        return False


def _there(path: Path) -> bool:
    """Whether ``path`` is a file or a link, as Codex looks for a folder's instruction file
    (``symlink_metadata``): a folder of that name is passed over."""
    try:
        mode = path.lstat().st_mode
    except OSError:
        return False
    return stat.S_ISREG(mode) or stat.S_ISLNK(mode)


def _project_instructions(cwd: Path) -> list[Path]:
    """The project's instruction files a session in ``cwd`` loads
    (:meth:`CodexAdapter.instruction_files`): one per folder from the git root down."""
    try:
        start = cwd.resolve()
    except (OSError, RuntimeError):
        start = cwd.absolute()
    ancestors = [start, *start.parents]
    # `.git` by `metadata`, a link followed; the filesystem's root, which has no parent, never.
    root = next((f for f in ancestors if f != f.parent and os.path.exists(f / ".git")), None)
    folders = reversed(ancestors[: ancestors.index(root) + 1]) if root is not None else [start]
    return [
        found
        for folder in folders
        if (found := next((folder / n for n in _INSTRUCTIONS if _there(folder / n)), None))
    ]


def _leaves(settings: Mapping[str, Any], prefix: str = "") -> list[tuple[str, Any]]:
    """Each leaf of ``settings``, by its dotted key, as a ``-c`` override names it, an empty
    table one too. ``ValueError`` for a key that is not bare: Codex splits a ``-c`` key on
    every dot and reads no quotes, so ``my.server`` would name another path."""
    found: list[tuple[str, Any]] = []
    for key, value in settings.items():
        if not isinstance(key, str) or not _BARE_KEY.fullmatch(key):
            raise ValueError(f"a Codex -c key is bare keys joined by dots, not {key!r}")
        dotted = f"{prefix}{key}"
        if isinstance(value, Mapping) and value:
            found += _leaves(value, f"{dotted}.")
        else:
            found.append((dotted, value))
    return found


def _toml_value(value: object) -> str:
    """``value``, a leaf of a settings document, as the TOML value a ``-c`` override parses
    back as it was (Codex parses ``_x_ = <value>``, and takes one that does not parse as a
    bare string): a string as :func:`_toml_string`, a list as an array, a mapping as an
    inline table (an array of tables included). ``ValueError`` for ``None``, which TOML has
    no value for, and for what a JSON document does not hold."""
    if value is None:
        raise ValueError("a Codex -c value is TOML, which has no null")
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        if not -(2**63) <= value < 2**63:
            raise ValueError(f"a TOML integer is 64-bit, not {value}")
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        return repr(value) if math.isfinite(value) else ("inf" if value > 0 else "-inf")
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, Mapping):
        pairs = (f"{_inline_key(key)} = {_toml_value(item)}" for key, item in value.items())
        return "{" + ", ".join(pairs) + "}"
    if isinstance(value, list | tuple):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    raise ValueError(f"a Codex -c value is TOML, not {type(value).__name__}")


def _inline_key(key: object) -> str:
    """``key`` of an inline table: bare where it may be, else quoted (TOML parses this one,
    where Codex's own key splitting does not reach)."""
    if not isinstance(key, str):
        raise ValueError(f"a TOML key is a string, not {key!r}")
    return key if _BARE_KEY.fullmatch(key) else _toml_string(key)


def _toml_features(path: Path) -> dict[str, Any]:
    """``path``'s ``[features]`` table; ``{}`` when there is none or it cannot be read."""
    try:
        if not path.is_file():  # a FIFO would block the read
            return {}
        with path.open("rb") as handle:
            features = tomllib.load(handle).get("features")
    except (OSError, ValueError, RecursionError):
        return {}
    return features if isinstance(features, dict) else {}


def turn_settings(path: Path) -> tuple[str | None, str | None]:
    """The model and the reasoning effort the rollout at ``path`` says its newest turn ran
    with: its newest ``turn_context``, which opens each turn (measured on 0.162.1:
    ``"model"``, and ``"effort"`` from ``model_reasoning_effort``, absent with none), read
    back from the end as :func:`~aisquare.core.codex_accounts.approvals_reviewer` reads who
    answers approvals. ``(None, None)`` when the rollout cannot be read or holds none; a
    field that is not a non-empty string is ``None``."""
    for record in _records_from_end(path):
        if record.get("type") != "turn_context":
            continue
        context = record.get("payload")
        if not isinstance(context, dict):
            return None, None
        model, effort = context.get("model"), context.get("effort")
        return (
            model if isinstance(model, str) and model else None,
            effort if isinstance(effort, str) and effort else None,
        )
    return None, None


_PLAN_ROW = re.compile(r"(?:^|\s{2}|\u00b7 )Plan mode(?: \([^)]*\))?(?: \u00b7 .*)?$")
"""Codex's footer in Plan mode: ``Plan mode (⇧tab to cycle)``, at the end of its row."""
_ASKING = ("approval_policy", "approvals_reviewer", "sandbox_policy")


def mode_now(rows: Sequence[str], session: RunningSession) -> str | None:
    """Codex's ``AgentScreen.mode_now``: Plan mode, which its footer names, and approvals or a
    sandbox that a person changed since its window was started (``/approvals``), which each
    turn's ``turn_context`` records: a restart passes what the spawn recorded."""
    shown = [row for row in (_ESCAPES.sub("", line).rstrip() for line in rows) if row.strip()]
    if any(_PLAN_ROW.search(row) for row in shown[-2:]):
        return "it is in plan mode"
    if session.transcript is None:
        return None
    asked: list[object] = []
    for record in _records_from_end(session.transcript):  # the newest first
        context = record.get("payload")
        if record.get("type") != "turn_context" or not isinstance(context, dict):
            continue
        at = record_time(record)
        if at is None or at < session.since:
            break
        asked.append({key: context.get(key) for key in _ASKING})
    if asked and asked[0] != asked[-1]:
        return "its permission mode was changed in its window"
    return None


def _toml_string(value: str) -> str:
    """``value`` as a TOML basic string, for a ``-c`` value: JSON's escapes are TOML's, and
    what JSON leaves bare and TOML refuses (DEL) is escaped too. Text beyond ASCII stays as
    written: JSON's ``\\ud83d\\ude00`` pairs for one character are no TOML escape."""
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _developer_instructions(home: Path, args: Sequence[str], cwd: Path) -> str | None:
    """The operator's own ``developer_instructions``, as Codex layers its config for a session
    launched with ``args`` from ``home`` in ``cwd`` (``codex_config.layers``), the last that
    sets it a string winning; ``None`` when none does."""
    found = None
    for table in codex_config.layers(home, args, cwd):
        value = table.get("developer_instructions")
        if isinstance(value, str):
            found = value
    return found


def _mcp_servers(home: Path, args: Sequence[str], cwd: Path) -> list[str]:
    """The MCP servers Codex's config hands a session launched with ``args`` from ``home`` in
    ``cwd``, by name, in the order its layers first name them: every ``mcp_servers`` table of
    its config layers (``codex_config.layers``), then its ``-c`` overrides in ``args``
    (``mcp_servers.<name>.…``, or a whole ``mcp_servers`` inline table)."""
    names: dict[str, None] = {}
    for table in codex_config.layers(home, args, cwd):
        servers = table.get("mcp_servers")
        if isinstance(servers, dict):
            names.update(
                dict.fromkeys(name for name, it in servers.items() if isinstance(it, dict))
            )
    for item in option_occurrences(args, "-c", "--config"):
        key, sep, value = item.value.partition("=")
        path = key.strip().split(".")
        if not sep or path[0] != "mcp_servers":
            continue
        if len(path) > 1:
            names[path[1]] = None
            continue
        with suppress(ValueError, RecursionError):
            servers = tomllib.loads(f"servers = {value}")["servers"]
            if isinstance(servers, dict):
                names.update(dict.fromkeys(servers))
    return list(names)


def _bare_key(name: str) -> str:
    """``name``, an MCP server's, which a ``-c`` key splits on every dot: ``ValueError`` for
    one that is not a bare TOML key."""
    if not _BARE_KEY.fullmatch(name):
        raise ValueError(f"an MCP server's name in a Codex -c key is a bare key, not {name!r}")
    return name


def _servers_off(names: Sequence[str]) -> list[str]:
    """``-c mcp_servers.<name>.enabled=false`` for each of ``names``, which must be ones a
    config layer defines (Codex refuses its config over one no layer does, "invalid
    transport"). ``ValueError`` for a name that is not a bare key (:func:`_bare_key`)."""
    return [arg for name in names for arg in ("-c", f"mcp_servers.{_bare_key(name)}.enabled=false")]


def _aimed(argv: list[str], home: Path) -> str:
    """``argv`` (a ``codex`` command) as one line that acts on Codex home ``home``.

    ``codex`` reads ``$CODEX_HOME``, else ``~/.codex``: nothing is added for the home this
    shell's ``codex`` already reads, ``env -u CODEX_HOME`` for ``~/.codex`` from a shell
    that names another, and the variable otherwise, as ``claude_installs.mcp_removal`` aims
    ``claude``. Native Windows has neither form, so there the variable it needs is said
    after it.
    """
    from aisquare.core import agents
    from aisquare.core.shell_line import command_line

    command = command_line(argv)
    ambient = os.environ.get(CodexAdapter.home_env, "").strip()
    default = agents.dir_identity(agents.home() / CodexAdapter.home_name)
    here = agents.dir_identity(Path(ambient)) if ambient else default
    there = agents.dir_identity(home)
    if there == here:
        return command
    if sys.platform == "win32":
        need = "unset" if there == default else f"set to {home}"
        return f"{command} (run it with {CodexAdapter.home_env} {need})"
    if there == default:
        return f"env -u {CodexAdapter.home_env} {command}"
    return f"{CodexAdapter.home_env}={command_line([str(home)])} {command}"


def _codex_home(config_dir: Path | None) -> Path:
    """The Codex home ``config_dir`` names, as ``agents connect codex`` resolves it; the one
    a session from this shell reads when ``None``."""
    from aisquare.core import agents

    spec = agents.spec(CodexAdapter.id, config_dir)
    return spec.home if spec is not None else Path(config_dir or ".")


def _enabled_install(home: Path) -> tuple[str, Path, dict[str, Any]] | None:
    """``(plugin id, installed copy, config.toml's table)`` for the first ``aisquare@
    <marketplace>`` that ``home`` enables and has a copy of, else ``None``."""
    config = codex_config.read_layer(home / "config.toml")
    tables = config.get("plugins")
    if not isinstance(tables, dict):
        return None
    for plugin_id, table in tables.items():
        name, _, marketplace = str(plugin_id).partition("@")
        if name != PLUGIN or not marketplace or Path(marketplace).name != marketplace:
            continue
        if not isinstance(table, dict) or table.get("enabled", True) is False:
            continue
        root = _installed_root(home / "plugins" / "cache" / marketplace / name)
        if root is not None:
            return str(plugin_id), root, config
    return None


def _plugin_trusted(config: Mapping[str, Any], plugin_id: str) -> bool:
    """Whether ``[hooks.state]`` trusts each hook the plugin's ``hooks.json`` holds: one
    group of one handler per event, keyed ``<plugin id>:hooks/hooks.json:<event in snake
    case>:0:0`` (tests/test_codex_plugin.py holds the file to that shape)."""
    hooks = config.get("hooks")
    states = hooks.get("state") if isinstance(hooks, dict) else None
    if not isinstance(states, dict):
        return False
    for spec in CodexAdapter.capabilities.hooks:
        event = re.sub(r"(?<!^)(?=[A-Z])", "_", spec.event).lower()
        state = states.get(f"{plugin_id}:{PLUGIN_HOOKS}:{event}:0:0")
        trusted = state.get("trusted_hash") if isinstance(state, dict) else None
        if not isinstance(trusted, str) or not trusted:
            return False
    return True


def _manifest(root: Path) -> Path:
    return root / ".codex-plugin" / "plugin.json"


def _installed_root(plugin_dir: Path) -> Path | None:
    """The installed copy under ``plugin_dir`` (one folder per version): the one whose
    manifest was written last, should an older one be left beside it."""
    try:
        roots = [root for root in plugin_dir.iterdir() if _manifest(root).is_file()]
    except OSError:
        return None
    try:
        return max(roots, key=lambda root: _manifest(root).stat().st_mtime, default=None)
    except OSError:
        return roots[0]


def _manifest_version(root: Path) -> str | None:
    try:
        data = json.loads(_manifest(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    version = data.get("version") if isinstance(data, dict) else None
    return version if isinstance(version, str) and version else None


def _native_approvals(args: Sequence[str]) -> tuple[str | None, str | None]:
    """The options in ``args`` (up to Codex's own ``--``) that choose the sandbox and
    the approval policy, as written; a switch such as ``--approve-for-me`` chooses both."""
    for arg in args:
        if arg == "--":
            break
        if arg in _APPROVAL_SWITCHES:
            return arg, arg
    sandbox = approval = None
    for option in ("--sandbox", "-s"):
        for value in option_values(args, option):
            sandbox = sandbox or f"{option} {value}"
    for option in ("--ask-for-approval", "-a"):
        for value in option_values(args, option):
            approval = approval or f"{option} {value}"
    return sandbox, approval


def _native_setting(args: Sequence[str], keys: Sequence[str]) -> str | None:
    """The first ``-c`` in ``args`` that sets one of ``keys`` or a key of its table, as
    written, else ``None``."""
    for item in option_occurrences(args, "-c", "--config"):
        key = item.value.partition("=")[0].strip()
        if any(key == name or key.startswith(f"{name}.") for name in keys):
            return item.value
    return None


def _given(args: Sequence[str], option: str) -> bool:
    """Whether ``args`` give ``option`` (``--x``, or ``--x=<value>``) before Codex's own
    ``--``, after which every word is the prompt's."""
    for arg in args:
        if arg == "--":
            return False
        if arg == option or arg.startswith(f"{option}="):
            return True
    return False
