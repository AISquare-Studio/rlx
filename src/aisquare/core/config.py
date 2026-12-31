"""Typed TOML configuration: schema, defaults, load and save.

Two layers. The SYSTEM defaults are the field defaults of the models below and
live nowhere else (:func:`system_defaults` dumps them). The USER's file,
``config.toml``, holds only what the user set: :func:`save_config` writes the keys
that differ from the system defaults, every key the file holds already, and the keys
a setter names, even at today's default (CF1: what the person set is theirs), and
:func:`load_config` lays the file over the defaults, so a key nobody set follows the
system default even after it changes, and one somebody set keeps their value. A key
leaves the file only when it is unset (``unset`` on :func:`save_config`), and
:func:`reset_config` moving the file aside is a reset of every setting.
Unknown keys in the file are ignored so old configs keep loading.
"""

from __future__ import annotations

import codecs
import contextlib
import contextvars
import errno
import math
import os
import re
import shutil
import stat
import tomllib
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Final, Literal, NamedTuple

import tomli_w
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    model_validator,
)

from aisquare.core import paths, role_names
from aisquare.core.atomic import write_replacing
from aisquare.core.paths import despite_windows_contention
from aisquare.models import Pool, RedactionLevel


class CaptureSettings(BaseModel):
    """Prompt capture. ``enabled`` off: the ``UserPromptSubmit`` hook neither stores the
    prompt (``aisquare log``) nor spools it for Explainability (#268); the turn's metrics
    row, without text, and the teammate delta still happen."""

    enabled: bool = True


class ProjectsSettings(BaseModel):
    """Which directories become projects.

    ``capture`` off, the default since 0.8.1: a project exists only once it is added on
    purpose — ``aisquare project onboard``, ``init``, Welcome or ``+`` in ``asq``, a fleet
    spawn, ``team on`` — and a hooked session in any other directory records nothing
    there: no project row, no prompt, no turn row, no board. On, every directory a hooked
    session runs in gets a row, captured and unlisted, as 0.8.0 did (#139).

    Read from the config file alone, like ``[fleet]``: there is no
    ``AISQUARE_PROJECTS_*`` variable.
    """

    capture: bool = False


class RedactionSettings(BaseModel):
    """Settings controlling how captured data is scrubbed."""

    level: RedactionLevel = RedactionLevel.standard


class ExplainabilityTarget(BaseModel):
    """One explainability deployment (stg, prod, …) this machine can point at.

    Every field falls back to the top-level ``[explainability]`` default when
    unset, so a target is usually two lines — except the gateway and proxy of a
    project's own deployment (a destination's, #142), which the machine's never
    stand in for. ``api_key_env`` is a *key source*,
    never a key: the CLI reads the named environment variable at the moment it
    needs it. No path to a secrets file is ever baked into config or source —
    the operator sources their own file into the shell (or exports the var by
    any other means) and the CLI just names what it needs.
    """

    gateway_url: str = ""
    api_key_env: str = "EXPLAINABILITY_API_KEY"
    studio_id: str = ""  # informational; the gateway routes by key + agent name
    proxy_url: str | None = None
    agent_name_template: str | None = None
    roles: list[str] | None = None


class ExplainabilitySettings(BaseModel):
    """Settings for tracing agent sessions through the explainability proxy.

    ``enabled`` is False until the stg pipeline is verified green for this
    team — flipping it on is the only opt-in, and every other safeguard
    (proxy health probe, mode check, pre-existing env detection) fails open:
    a session always launches, at worst untraced with a warning.

    ``targets`` carries one entry per deployment, so moving this machine from
    staging to production is a config edit (or ``aisquare explainability enable
    --target prod``) rather than a code change::

        [explainability]
        enabled = true
        target  = "stg"

        [explainability.targets.stg]
        gateway_url = "https://stg-explainability-api.example"

        [explainability.targets.prod]
        gateway_url = "https://explainability-api.example"
        api_key_env = "EXPLAINABILITY_PROD_API_KEY"

    The selector is deliberately NOT called "profile": ``aisquare --profile``
    already means the top-level config profile, and one word for two unrelated
    selectors is how an operator points production traffic at staging.
    Two independent lanes share this section, and either may run without the
    other. ``enabled`` governs the PROXY lane: model traffic from a launched
    agent, routed via ``ANTHROPIC_BASE_URL``. ``ship`` governs the CLIENT lane:
    the insights the CLI itself holds — human prompts and board events — which
    no proxy can see because they never touch the model API. They meet at the
    gateway, in one Run per session, because both key on the board session id.

    ``ship`` is the single predicate on the primary path, so it carries the
    whole "is this configured" question: it is only ever written True once a
    gateway URL and a usable key both exist. No key or no config therefore
    means nothing is captured at all — not captured-then-discarded.

    The key itself is NOT here. ``config.toml`` is a readable settings file
    people paste into issues; a workspace credential lives in
    ``~/.rlx/explainability-key`` at mode 600, or in
    ``EXPLAINABILITY_API_KEY``.
    """

    enabled: bool = False
    proxy_url: str = "http://127.0.0.1:9090"
    agent_name_template: str = "aisquare-{role}"
    target: str = "stg"
    # Every role the harness can launch, so every identity the fleet can emit is
    # registered (docs/plans/fleet-tui.md §3.3). The first three keep their order:
    # the runbooks quote them as a list.
    roles: list[str] = Field(
        default_factory=lambda: [
            "planner",
            "coder",
            "runner",
            "manager",
            "tester",
            "reviewer",
            "validator",
            "ui-tester",
        ]
    )
    targets: dict[str, ExplainabilityTarget] = Field(default_factory=dict)
    ship: bool = False
    gateway_url: str = ""


class ExperimentSettings(BaseModel):
    """Settings for the Collective Intelligence test bed.

    ``enabled`` is False, and stays False for everyone who has not deliberately
    opted in. That is not caution about a half-built feature: the
    ``prompt_submit`` call runs *synchronously* in front of a developer who has
    just hit enter, so the off state has to cost exactly nothing — no request,
    no connection, no measurable latency. Shipping in that state is what makes
    the client safe to land on ``main`` while the endpoint is still being
    built, instead of accruing on a branch.

    ``url`` is the server's base URL; ``run`` is the ``run_…`` id whose delivery
    descriptor drives this machine's sessions. There is deliberately nothing
    else: which hooks call the server and whether the recall tool is exposed
    are decided by the descriptor the server publishes, not by a flag here —
    a client-side switch would be a second place the experiment's shape lives.
    ``AISQUARE_CI``, ``AISQUARE_CI_URL`` and ``AISQUARE_CI_RUN`` override each
    field from the environment.

    There is deliberately no key field. The bearer token is read from
    ``AISQUARE_CI_KEY`` and nowhere else: ``config.toml`` is a file people
    diff, paste into issues and copy between machines, and a secret that lives
    there leaks by being ordinary.
    """

    enabled: bool = False
    url: str = ""
    run: str = ""


class ExperimentalSettings(BaseModel):
    """``[experimental]`` — features that ship OFF until the owner turns them on.

    ``captain``: the home-level agent (``docs/captain.md``). Off, ``aisquare captain``
    refuses, the fleet UI shows no Start captain or captain view, the bundled ``captain``
    persona is absent and the voice page does not serve. ``AISQUARE_EXPERIMENTAL_CAPTAIN``
    wins over this field either way; ``core.experimental.captain_enabled`` is the one
    reader of both.

    ``remote``: Remote, the fleet on a phone (#46). ``None`` until decided: read then as on
    for a home where Remote was set up before it had a switch, else off
    (``core.experimental.remote_enabled``, the one reader, with
    ``AISQUARE_EXPERIMENTAL_REMOTE``). ``true`` and ``false`` are a choice made, kept by a
    reset as ``[service]`` is, so an off is never turned back on behind the person's back.

    ``kimi``: native Kimi Code CLI agents. Off, agent pickers and account lists omit them and
    an explicit request refuses with how to turn them on. Claude Code accounts on Kimi keys
    are independent of this switch. ``AISQUARE_EXPERIMENTAL_KIMI`` wins either way.

    ``opencode``: native opencode agents, off and on as Kimi Code's are;
    ``AISQUARE_EXPERIMENTAL_OPENCODE`` wins either way.
    """

    captain: bool = False
    remote: bool | None = None
    kimi: bool = False
    opencode: bool = False


class RoleLaunchProfile(BaseModel):
    """One role's launch spec, carried verbatim and never interpreted.

    ``bin`` is the executable, ``env`` the variables to set, ``args`` extra
    arguments appended to the command. Values in ``env`` get ``~`` and ``$VAR``
    expanded at launch so they read exactly like the shell line they replace::

        [team.profiles.coder1]
        bin = "claude"
        args = ["--model", "opus"]

        [team.profiles.coder1.env]
        CLAUDE_CONFIG_DIR  = "$HOME/.claude2"
        CLAUDE_CODE_TMPDIR = "$HOME/.cache/claude2"

    Nothing here knows what any of those variables MEAN, which is the point.
    An earlier cut understood "accounts" and expanded a bare name into a pair
    of directories — one operator's convention baked into a tool with no
    business knowing it, unusable by anyone laid out differently and liable to
    break for its author the day they reorganised. The operator states the
    spec; we carry it.

    ``account`` is the ONE exception, and it is not that cut coming back: it
    names an account the CLI itself owns, of the role's own agent (Claude Code
    or Codex) — a slot number, an alias or the email it is signed in as
    (``aisquare accounts``) — never a path. It is resolved at launch by the one
    account resolver (``services.claude_accounts.choose``), after ``env``, so a
    binding that carries both a hand-written home of its agent
    (``CLAUDE_CONFIG_DIR``, ``CODEX_HOME``) and an ``account`` runs on the
    account. Written by ``team bind <role> --account`` and App settings;
    ``None`` means the role expresses no preference and the project or machine
    default applies (#145).

    ``env_files`` is ``env`` for a value that is a secret: each maps a variable to a FILE
    holding its value, read at every launch (its text, trailing newlines dropped), so
    config.toml, the launch banner and ``team spawn``'s printed command never hold it.
    Still nothing here knows what the variable means. The reviewer's ``GH_TOKEN``, a
    token that cannot write the repository's contents, is what it is for (docs/fleet.md);
    a proxy's key is another. A file that cannot be read, or holds nothing, refuses the
    launch: started without its value, a reviewer would run on this shell's own
    credentials, and a blank one is a different login. A variable named in both maps
    takes the file's value; ``team bind`` keeps them apart.
    """

    agent: str | None = None
    bin: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    env_files: dict[str, str] = Field(default_factory=dict)
    args: list[str] = Field(default_factory=list)
    account: str | None = None

    @property
    def carries_launch(self) -> bool:
        """Whether it binds anything but its account: a writer that takes the account away
        drops the table when this is false, rather than leave an empty one that
        ``launch._declared_roles`` reads as a role the operator declared. A role bound to
        an agent (``team bind --agent``) carries that binding."""
        return bool(self.bin or self.env or self.env_files or self.args or self.agent)


class TeamSettings(BaseModel):
    """Per-role launch settings for ``aisquare team``.

    ``profiles`` maps a role to its full launch spec — see
    :class:`RoleLaunchProfile`. This is the general mechanism: it covers
    parallel agent installs, wrapper scripts, proxies, regions, or any other
    knob, without this file learning about any of them.

    ONE map on purpose. #52 landed a narrower ``bins`` (role → executable)
    beside it — a strict subset of ``profiles.<role>.bin``, so two homes for
    one concept and a precedence rule every reader had to carry. It was
    deleted rather than deprecated because #52 is unreleased: no config file
    anywhere holds a ``bins`` key, and a hand-written one still loads, because
    unknown keys are ignored (see the module docstring).

    Resolution order is flag > env > profile > default; see
    ``aisquare.core.harness.resolve_binary`` and ``resolve_profile``.

    ``brief_blocks`` are the labels a task contract must carry (``objective:`` …), checked
    by ``task add`` (P1 WS-4, #281): a missing one warns, and with ``brief_strict`` it
    refuses the add.
    """

    profiles: dict[str, RoleLaunchProfile] = Field(default_factory=dict)
    brief_blocks: list[str] = Field(
        default_factory=lambda: ["objective", "acceptance", "boundaries"]
    )
    brief_strict: bool = False


CLAUDE_PERMISSION_MODES: tuple[str, ...] = (
    "auto",
    "acceptEdits",
    "bypassPermissions",
    "manual",
    "dontAsk",
    "plan",
)
"""Claude Code's ``--permission-mode`` values (2.1.250): the Settings page offers them,
and ``fleet restart --permission-mode`` takes nothing else, or ``""`` for no flag."""


class FleetRoleSettings(BaseModel):
    """How the fleet launches one role — every field is a DEFAULT the user may change.

    ``permission`` is the role's permission in no agent's vocabulary, one value for every
    agent: ``WRITE:APPROVALS`` (``workspace:auto``, ``read_only:auto``, ``full:never``…,
    ``core.agent_adapters.types.PermissionIntent``), which each agent's adapter maps to
    its own flags (docs/fleet.md has the table). Set, it wins over the agent-specific
    fields below; unset (``None``), they apply as they always did.
    ``permission_mode`` is any Claude Code ``--permission-mode`` value (``auto``,
    ``acceptEdits``, ``bypassPermissions``, ``manual``, ``dontAsk``, ``plan``); the
    empty string means "pass no flag". ``sandbox``, ``approval_policy`` and
    ``approve_for_me`` are Codex's; ``approve_for_me`` unset is Codex's
    ``--approve-for-me`` for every role but a reviewer's seats, unless a sandbox or an
    approval policy is chosen. ``worktree`` puts the agent in its own git
    worktree. Legacy ``extra_args`` belong to Claude Code; ``agent_args`` maps
    an agent ID to additional native arguments for that agent only.
    Precedence: per-spawn flag > this config > built-in. NOT the environment:
    no ``[fleet]`` value is read from an env var (the orchestrator's own knobs
    — ``AISQUARE_TEAM``, ``AISQUARE_MODEL_<ROLE>`` and friends — are a
    different surface, documented in the README).
    """

    permission: str | None = None
    permission_mode: str = "auto"
    sandbox: str | None = None
    approval_policy: str | None = None
    approve_for_me: bool | None = None
    worktree: bool = False
    extra_args: list[str] = Field(default_factory=list)
    """Fleet windows only: ``launch`` and ``team spawn`` never read them (#129 f). The
    tool and skill keys below apply wherever the role starts."""
    agent_args: dict[str, list[str]] = Field(default_factory=dict)
    persona: str | None = None
    """The persona every spawn of this role gets unless ``--persona`` names another
    (docs/plans/spawn-personas.md §3.8). Checked at spawn, not at load: a name the
    project does not have refuses the spawn with this key in the message."""
    remote_control: bool = False
    """Start this role's Claude Code sessions with Claude Code's own Remote Control
    (``--remote-control "<project> · <label>"``), so claude.ai/code and the Claude app can
    continue them (#289). Off for every role by default; ``fleet spawn --remote-control``
    / ``--no-remote-control`` overrides it for one spawn, and a restart replays the choice.
    ``launch`` steps aside, saying why, where Claude Code refuses it."""
    deny_tools: list[str] = Field(default_factory=list)
    """Tools this role launches without, on top of ``[fleet] deny_tools`` and the role's
    own safety list (``harness.RoleProfile.denied_tools``)."""
    allow_tools: list[str] = Field(default_factory=list)
    """Tools taken back out of that set: the only way to give a role a tool its safety list
    denies (the reviewer's ``Edit``). Never a ``--disallowedTools`` on the command line."""
    skill_listing: Literal["full", "names", "off"] = "names"
    """How much of Claude Code's skill listing rides every request: ``full``, ``names``
    (descriptions cut to nothing, every name kept) or ``off`` (the ``Skill`` tool denied)."""
    board_context: Literal["all", "relevant", "none"] = "all"
    """What of the board an agent of this role reads (P1 WS-2, #279): ``all``; ``relevant``
    (its own tasks, what is addressed to it or names it, decisions, and what a manager or a
    person tells everyone — the coder's and the tester's default since 0.10.6: 9% and 4% of
    the lines they were shown before concerned them, MS1); ``none`` (no recent updates at
    start and no per-prompt deltas — the reviewer's default, so it judges a change cold).
    ``fleet spawn --board-context`` overrides it per spawn. A manager reads ``all``."""


#: Tools no fleet role's cycle and no aisquare command uses, each schema paid on every
#: request of every agent (#280): ``[fleet] deny_tools`` by default, for every role.
FLEET_DENY_TOOLS = (
    "Artifact",
    "ArtifactComments",
    "Workflow",
    "ReportFindings",
    "ShareOnboardingGuide",
    "PushNotification",
    "ScheduleWakeup",
    "SendFeedback",
)


def _default_fleet_roles() -> dict[str, FleetRoleSettings]:
    """The six fleet roles and their built-in launch shape (docs/plans/fleet-tui.md §3.6),
    and the role-less agent's (``harness.PLAIN_ROLE``, the Spawn dialog's *(none)*).

    ``agent`` is here so ``config get/set/list fleet.roles.agent.*`` know it as they know
    any role, at the shape spawn gave it when no table named it (``FleetRoleSettings()``).
    A default, not a table ``set`` seeds: seeded, every unrelated ``config set`` wrote it,
    and ``holds_a_setting`` then read the file as holding a setting, which undid #261's
    reset/backup rule (review of #405, M1). At its default it is left out of the file
    (``_with_whole_role_tables``).

    ``ui-tester`` carries no ``extra_args`` here: its ``--chrome`` is the role's own
    default (``harness.ROLE_PROFILES[...].default_args``) and is added by ``launch``
    inside the window, so it applies to a hand-started ui-tester too. The manager keeps
    the full skill listing; every other role gets names only.

    ``reviewer`` carries no ``extra_args`` either: its deny of the tools that edit files
    is the role's own (``harness.RoleProfile.denied_tools``), so ``launch reviewer`` and
    ``team spawn reviewer`` have it too, and an ``extra_args`` the operator sets no longer
    replaces it (#280); it was :data:`REVIEWER_ARGS` from 0.8.0 to 0.8.2. Before that
    it was launched ``--restricted`` as "read-only by construction", and Claude Code's
    ``--restricted`` removes Bash (2.1.296: unless ``--tools`` names it, and then only
    the named tools remain), so the reviewer could run none of ``aisquare task next``,
    ``gh pr diff`` or ``gh pr review`` — every step of its cycle — and no subagent it
    spawned could either, because a subagent's tools come from its session's. It kept
    ``Edit`` and ``Write``, so it was not read-only either. It now keeps the shell and
    is denied the tools that edit files. The shell is NOT read-only: a PR that injects
    ``sed -i``, ``git push`` or ``gh pr merge`` meets only its briefing and the
    ``auto`` mode's per-action classifier (round 25 of #257). No allowlist of commands
    holds it: its inline comments are ``gh api`` POSTs, a prefix a merge shares, and
    verifying a finding runs the PR's own code. What holds against a PR that steers
    it is the credentials it runs with: a ``gh`` token that cannot write contents
    cannot push or merge, and branch protection.
    """
    return {
        "manager": FleetRoleSettings(skill_listing="full"),
        "coder": FleetRoleSettings(worktree=True, board_context="relevant"),
        "tester": FleetRoleSettings(board_context="relevant"),
        "reviewer": FleetRoleSettings(worktree=True, board_context="none"),
        "validator": FleetRoleSettings(),
        "ui-tester": FleetRoleSettings(),
        _plain_role(): FleetRoleSettings(),
    }


def built_in_extra_args(role: str) -> list[str]:
    """The ``extra_args`` ``role`` is born with (:func:`_default_fleet_roles`), which every
    config ``init`` writes holds whether or not anyone chose them; ``[]`` for a role it
    does not name."""
    default = _default_fleet_roles().get(role)
    return list(default.extra_args) if default is not None else []


def _plain_role() -> str:
    """``harness.PLAIN_ROLE``, imported here: harness imports this module back."""
    from aisquare.core.harness import PLAIN_ROLE

    return PLAIN_ROLE


#: The reviewer's built-in ``extra_args`` from 0.8.0 to 0.8.2: Claude Code without the
#: tools that edit files, now the role's own (``harness.RoleProfile.denied_tools``). Still
#: what a 0.6.0/0.7.0 ``--restricted`` is replaced with, and what a launch spec recorded
#: then holds. One token, because the flag takes a variadic list and separate words would
#: go on swallowing whatever plain word came after them on the command line; the names
#: apart by spaces, which Claude Code splits on as it does on commas, because ``config
#: set`` splits a list on commas and ``config get`` joins one with them.
REVIEWER_ARGS = ("--disallowedTools=Edit Write NotebookEdit",)

#: The last release that denies a role only what its ``extra_args`` say, :data:`REVIEWER_ARGS`
#: being the reviewer's default there: what such a release recorded, or reads, lacks the
#: role's own deny (``services.fleet._replayed_args``, ``services.lifecycle``).
LAST_ARGS_ONLY_DENY = "0.8.2"


#: The reviewer's built-in ``extra_args`` in 0.6.0 and 0.7.0, which left it no shell
#: (see ``_default_fleet_roles``). ``aisquare config set`` and the Settings page write
#: every role out in full, so a config file either of them saved holds this list for the
#: reviewer whether or not anyone chose it.
_FORMER_REVIEWER_ARGS = ["--restricted"]

#: The version of the config file's format this build writes, at its top as
#: ``config_version``. A file without one was saved by 0.7.0 or earlier: version 0. Each
#: step of :data:`_MIGRATIONS` brings a file from one version to the next as it loads, and
#: the next save records the version reached, so a step runs once per file: what the file
#: holds after that was written by a build that knew the step, and is kept. Not a setting,
#: and not a field. Version 2 is the first that writes only what the user changed; version
#: 3 the first whose reviewer denies its editing tools as a role, not in ``extra_args``;
#: version 4 the first whose coders and testers read only the board's lines that concern them.
CONFIG_VERSION = 4
_VERSION_KEY = "config_version"
#: The first version that writes only what the user changed (:func:`_migrate`).
_FIRST_SPARSE_VERSION = 2


def replacing_the_former_reviewer_default(args: Sequence[str]) -> list[str]:
    """``args``, or :data:`REVIEWER_ARGS` when they are exactly 0.6.0/0.7.0's reviewer default.

    For what those releases wrote in a config file and nobody chose
    (:func:`_replace_the_former_reviewer_default`): there a longer list was chosen. A
    launch spec is :func:`replacing_the_former_reviewer_default_first`'s.
    """
    return list(REVIEWER_ARGS) if list(args) == _FORMER_REVIEWER_ARGS else list(args)


def replacing_the_former_reviewer_default_first(
    args: Sequence[str], today: Sequence[str]
) -> list[str]:
    """``args`` with 0.6.0/0.7.0's reviewer default replaced by ``today`` where it leads them,
    the rest kept: for a reviewer's launch spec those releases recorded, which a restart
    replays (``services.fleet``). ``today`` is the reviewer's ``extra_args`` in today's
    config, so the restart launches with the role arguments a fresh spawn does: replaced
    by :data:`REVIEWER_ARGS` alone whatever the config said, a reviewer its operator gave
    ``--model opus`` came back without it (round 21).

    A spec records the role's ``extra_args`` followed by the caller's, so a reviewer
    spawned with arguments of its own (``fleet spawn reviewer -- --model opus``) recorded
    ``["--restricted", "--model", "opus"]``. Matched exactly, as a config file is, that
    reviewer came back with no shell on every restart (round 19 of #257).

    The spec alone cannot tell that default from a list the operator wrote in config,
    ``["--restricted", "--model", "opus"]`` too, which loading keeps as written. Today's
    config can: it has been through :func:`_replace_the_former_reviewer_default`, so a
    ``--restricted`` still leading it was chosen, and the spec is replayed as recorded.
    Replaced regardless, a reviewer its operator kept from the shell got one on restart
    while a fresh spawn did not (round 20).

    Nor can it tell the default from a ``--restricted`` the caller gave first (``fleet
    spawn reviewer -- --restricted`` under ``extra_args = []``). So where ``today`` does
    not deny the editing tools, :data:`REVIEWER_ARGS` goes in beside it: replaced by an
    empty ``today`` alone, a reviewer its operator kept locked down came back with Bash,
    Edit and Write (round 22). That errs toward the reviewer without them, which a fresh
    spawn then gives every tool ``today`` does. Whether ``today`` denies them is read off
    the tools it denies (:func:`_denied_tools`), however it spells the list: matched as
    :data:`REVIEWER_ARGS`'s one token, a list given as two words, with commas or with one
    tool more got a second ``--disallowedTools`` beside it (round 23).
    """
    args = list(args)
    if list(today[: len(_FORMER_REVIEWER_ARGS)]) == _FORMER_REVIEWER_ARGS:
        return args
    if args[: len(_FORMER_REVIEWER_ARGS)] == _FORMER_REVIEWER_ARGS:
        denied = _denied_tools(REVIEWER_ARGS) <= _denied_tools(today)
        replacement = list(today) if denied else [*today, *REVIEWER_ARGS]
        return [*replacement, *args[len(_FORMER_REVIEWER_ARGS) :]]
    return args


_DISALLOWED_TOOLS = ("--disallowedTools", "--disallowed-tools")
"""Claude Code's flag for the tools a session may not use, in both its spellings."""


def _denied_tools(args: Sequence[str]) -> set[str]:
    """The tools ``args`` deny Claude Code (:func:`split_denied_tools`)."""
    return split_denied_tools(args)[0]


def split_denied_tools(args: Sequence[str]) -> tuple[set[str], list[str]]:
    """The tools ``args`` deny Claude Code, and ``args`` without saying so.

    Each value of ``--disallowedTools`` (either spelling), given with ``=`` or as the
    words after the flag up to the next option, split on spaces and commas as Claude
    Code splits it: never inside a rule's parentheses (``Bash(kill * -1)`` is one rule, as
    its own help's ``"Bash(git *) Edit"`` is two), so a rule with spaces in it survives the
    fold into one token (PK1). Nothing after a bare ``--`` is an option, so it is kept as it is.
    """
    denied: set[str] = set()
    kept: list[str] = []
    taking = False
    for index, arg in enumerate(args):
        if arg == "--":
            kept.extend(args[index:])
            break
        flag, equals, value = arg.partition("=")
        if flag in _DISALLOWED_TOOLS:
            taking = not equals
            denied.update(split_tool_list(value))
            continue
        if arg.startswith("-"):
            taking = False
        elif taking:
            denied.update(split_tool_list(arg))
            continue
        kept.append(arg)
    denied.discard("")
    return denied, kept


def split_tool_list(value: str) -> list[str]:
    """``value``, a list of tools or rules, split on spaces and commas outside parentheses as
    Claude Code splits its tool lists: ``"Edit,Write Bash(kill * -1)"`` is three."""
    items: list[str] = []
    current: list[str] = []
    depth = 0
    for char in value:
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(depth - 1, 0)
        elif depth == 0 and (char == "," or char.isspace()):
            if current:
                items.append("".join(current))
                current = []
            continue
        current.append(char)
    if current:
        items.append("".join(current))
    return items


def denied_tools_at(args: Sequence[str]) -> int | None:
    """Where ``args``' first ``--disallowedTools`` (either spelling) stands, which is its
    place among what :func:`split_denied_tools` keeps of them too (nothing before it is
    taken): the index its one merged token goes back to, so a line that already carried the
    role's flags keeps them in its own order. ``None`` when none comes before a bare ``--``."""
    for index, arg in enumerate(args):
        if arg == "--":
            return None
        if is_denied_tools_flag(arg):
            return index
    return None


def is_denied_tools_flag(arg: str) -> bool:
    """Whether ``arg`` is a ``--disallowedTools`` token (either spelling, ``=`` or not)."""
    return arg.partition("=")[0] in _DISALLOWED_TOOLS


def _replace_the_former_reviewer_default(data: dict[str, Any]) -> None:
    """A reviewer a 0.6.0 or 0.7.0 save left with exactly ``["--restricted"]`` loads with today's.

    Changing the default alone fixes nothing for a config file that already holds it,
    and every 0.6.0 or 0.7.0 save holds it. Once, not on every load: the step from
    version 0 (:data:`_MIGRATIONS`), so the old list chosen afterwards, with ``config
    set``, is kept like any other. Replaced on every load
    instead, it was impossible to choose: ``config set`` reported it saved, the fleet
    launched without it and the next save erased it (review of #257). A reviewer given
    any other list — ``--restricted`` with more beside it included — keeps that list.
    Read from the file's own data, before the model: a model validator would rewrite
    every ``AppConfig`` built in memory too, ``config set``'s among them.
    """
    fleet = data.get("fleet")
    if not isinstance(fleet, dict):
        return
    roles = fleet.get("roles")
    reviewer = roles.get("reviewer") if isinstance(roles, dict) else None
    if isinstance(reviewer, dict) and isinstance(reviewer.get("extra_args"), list):
        reviewer["extra_args"] = replacing_the_former_reviewer_default(reviewer["extra_args"])


#: Every setting at its system default in version 1 (0.8.0, and the 0.8.1 builds before
#: the layers), as those builds wrote it. Frozen here, never derived from today's models:
#: a later change of a default must not change which of a version-1 file's values the step
#: below takes for unchosen.
_V1_DEFAULTS: dict[str, Any] = {
    "profile": "default",
    "api_url": "https://api.aisquare.studio",
    "default_pool": "project",
    "capture": {"enabled": True},
    "redaction": {"level": "standard"},
    "explainability": {
        "enabled": False,
        "proxy_url": "http://127.0.0.1:9090",
        "agent_name_template": "aisquare-{role}",
        "target": "stg",
        "roles": [
            "planner",
            "coder",
            "runner",
            "manager",
            "tester",
            "reviewer",
            "validator",
            "ui-tester",
        ],
        "targets": {},
        "ship": False,
        "gateway_url": "",
    },
    "team": {"profiles": {}},
    "fleet": {
        "tmux_socket": "asq",
        "escape_key": "f12",
        "max_agents_per_project": 4,
        "worktree_dir": ".aisquare-worktrees",
        "disable_native_agent_teams": True,
        "max_continuations_per_hour": 30,
        "roles": {
            "manager": {"permission_mode": "auto", "worktree": False, "extra_args": []},
            "coder": {"permission_mode": "auto", "worktree": True, "extra_args": []},
            "tester": {"permission_mode": "auto", "worktree": False, "extra_args": []},
            "reviewer": {
                "permission_mode": "auto",
                "worktree": True,
                "extra_args": ["--disallowedTools=Edit Write NotebookEdit"],
            },
            "validator": {"permission_mode": "auto", "worktree": False, "extra_args": []},
            "ui-tester": {"permission_mode": "auto", "worktree": False, "extra_args": []},
        },
    },
    "accounts": {
        "pick": "default",
        "switch_at": 85,
        "on_limit": "wait",
        "wait_if_reset_within_minutes": 15,
    },
    "snapshot": {"max_tokens": 150_000, "ignore": []},
    "experiment": {"enabled": False, "url": "", "run": ""},
}


def _keep_only_what_v1_did_not_write_by_default(data: dict[str, Any]) -> None:
    """A file version 1 saved keeps only the values that differ from that version's defaults.

    Version 1 wrote every setting out, so its file cannot tell a value the user chose
    from one it wrote because it was the default. Taken as written, every such value
    would stay pinned when a default moves on — ``[accounts] pick = "default"`` from
    every 0.8.0 save would keep ``headroom`` from ever becoming the default. So a value
    equal to version 1's default (:data:`_V1_DEFAULTS`) is taken as unchosen and
    follows the system default from now on; one that differs is the user's and stays.
    A user who had chosen exactly the old default gets the new one: the file cannot say
    otherwise. Keys version 1 did not know, and entries the user added to a mapping,
    stay as written. The next save writes what is left (:func:`save_config`).
    """
    kept = _overrides(data, _V1_DEFAULTS)
    data.clear()
    data.update(kept)


def _drop_the_reviewer_default_args(data: dict[str, Any]) -> None:
    """A reviewer whose ``extra_args`` are exactly :data:`REVIEWER_ARGS` loads with today's
    default, none: the deny is the role's own now (``harness.RoleProfile.denied_tools``).

    Version 2 writes every role table whole (:func:`_with_whole_role_tables`), so every
    file it saved holds that list whether anyone chose it or not. Kept, it stayed on the
    command line, where ``allow_tools`` cannot reach: a reviewer given ``Edit`` back would
    still be denied it. Any other list was chosen, and stays as written.
    """
    fleet = data.get("fleet")
    if not isinstance(fleet, dict):
        return
    roles = fleet.get("roles")
    reviewer = roles.get("reviewer") if isinstance(roles, dict) else None
    if isinstance(reviewer, dict) and reviewer.get("extra_args") == list(REVIEWER_ARGS):
        del reviewer["extra_args"]


def _drop_the_former_board_context(data: dict[str, Any]) -> None:
    """A coder or a tester whose ``board_context`` is exactly ``all``, the default until 0.10.6,
    loads with today's, ``relevant`` (MS1, #179).

    Every file with a role table holds that value, as the tables are written whole
    (:func:`_with_whole_role_tables`), and it says nothing of who chose it: kept, the new
    default would reach nobody who ever changed a setting. Once, as every step: ``config set
    fleet.roles.coder.board_context all`` after it is a choice, and stays. ``relevant`` and
    ``none`` were chosen, and stay.
    """
    fleet = data.get("fleet")
    roles = fleet.get("roles") if isinstance(fleet, dict) else None
    for role in ("coder", "tester"):
        table = roles.get(role) if isinstance(roles, dict) else None
        if isinstance(table, dict) and table.get("board_context") == "all":
            del table["board_context"]


#: The steps that bring a config file to :data:`CONFIG_VERSION`, in order: the one at
#: index ``n`` takes a parsed file from version ``n`` to ``n + 1``, in place.
_MIGRATIONS: tuple[Callable[[dict[str, Any]], None], ...] = (
    _replace_the_former_reviewer_default,
    _keep_only_what_v1_did_not_write_by_default,
    _drop_the_reviewer_default_args,
    _drop_the_former_board_context,
)


def _written_whole(data: dict[str, Any]) -> bool:
    """Whether ``data`` is a file a release before the layers saved, every setting written out.

    Such a release keeps a higher ``config_version`` it finds (it does not know the
    version's steps, and must not undo them), so a version-2 file one of them saved again
    — an older install sharing ``~/.rlx``, or a move back and forth — says 2 while
    holding every value that release's defaults gave it. A version cannot record that, nor
    can a marker this build writes: those releases keep a key they do not know. The
    file's keys can. Each of those releases (0.5.0 to 0.8.0: the first to keep a key it does
    not know, and so a version, through its save) wrote every setting it had, whatever its
    value (``model_dump(exclude_none=True)``), and this build writes a key only where the
    person set it (CF1) or in the role tables it writes whole
    (:func:`_with_whole_role_tables`).

    Both, then: every setting all of those releases wrote (:data:`_WRITTEN_BY_EVERY_WHOLE_SAVE`),
    and a value at a default version 1 had and this build keeps. ``profile``, ``api_url``
    and ``default_pool``, the first test, were not enough. A user who set all three away
    from their defaults had every save of theirs read as whole, and an ``accounts.pick =
    "default"`` or ``on_limit = "wait"`` they chose dropped on every load (review of #259,
    round 13). With CF1 a save keeps a key the person set at its default, so the three plus
    one such key (``accounts.switch_at = 85``) misread the same way (review of CF1). Every
    setting version 1 had was too many: 0.5.0 and 0.6.0 wrote 14 and 20 of its 29 (no
    ``[accounts]``, ``[snapshot]`` or ``[experiment]``), and their whole save of a version-3
    file read as this build's own, each of its values the person's from then on (tester of
    CF1). No setup flow writes all of those 14: ``explainability``'s ``agent_name_template``,
    ``roles`` and ``proxy_url`` are set by hand, a target's own going in its table. Compared
    with version 1's defaults as well as this build's, a later build that moves a default
    does not read this build's choice of the new one as a sign of a whole file.
    """
    if not all(_holds_path(data, key) for key in _WRITTEN_BY_EVERY_WHOLE_SAVE):
        return False
    then, today = _flat(_V1_DEFAULTS), _flat(system_defaults())
    return any(
        key in then and key in today and value == then[key] == today[key]
        for key, value in _flat(data).items()
        if not key.startswith("fleet.roles.")
    )


#: The settings every release that saved a file whole and kept its ``config_version`` wrote:
#: 0.5.0's, each in 0.6.0's 20 and in 0.7.0's and 0.8.0's 29 (:data:`_V1_DEFAULTS` outside
#: the role tables), read off each tag's models. Frozen, as :data:`_V1_DEFAULTS` is. An
#: empty table counts as one setting, as ``[team.profiles]`` was written.
_WRITTEN_BY_EVERY_WHOLE_SAVE = (
    "profile",
    "api_url",
    "default_pool",
    "capture.enabled",
    "redaction.level",
    "explainability.enabled",
    "explainability.proxy_url",
    "explainability.agent_name_template",
    "explainability.target",
    "explainability.roles",
    "explainability.targets",
    "explainability.ship",
    "explainability.gateway_url",
    "team.profiles",
)


def _holds_path(data: dict[str, Any], dotted: str) -> bool:
    """Whether ``data`` holds the key at ``dotted``, whatever its value: a table with entries
    in it holds the table's own key too."""
    node: Any = data
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    return True


def _migrate(data: dict[str, Any]) -> None:
    """Bring a parsed config file to :data:`CONFIG_VERSION`, in place: every step of
    :data:`_MIGRATIONS` from the file's own version on. The version is taken out, not
    being a setting.

    A file at version 2 or later that an older release has saved again whole
    (:func:`_written_whole`) takes the version-1 step once more: taken as written, that
    release's defaults — ``pick = "default"``, ``on_limit = "wait"`` — would read as the
    user's own choices from then on (review of #261, M2). The next save writes it sparse.
    """
    version = data.pop(_VERSION_KEY, None)
    if not isinstance(version, int) or isinstance(version, bool) or version < 0:
        version = 0
    for step in _MIGRATIONS[version:]:
        step(data)
    # From the first sparse version on, not from today's: 0.8.1 and 0.8.2 keep the 2 they
    # wrote, and a file one of them saved whole again still says 2 once there is a 3.
    if version >= _FIRST_SPARSE_VERSION and _written_whole(data):
        _keep_only_what_v1_did_not_write_by_default(data)
    _carry_snapshot_ignore(data)
    _carry_retired_models(data)


def _carry_snapshot_ignore(data: dict[str, Any]) -> None:
    """A ``[snapshot] ignore`` list, read as ``[code] ignore`` when that has none.

    The code index (#285) read its extra ignore patterns from ``[snapshot]``, the
    codebase pack's section, which #399 retired with the pack (:data:`RETIRED_SECTIONS`:
    loaded, then dropped at the next save). The patterns outlive the pack: read here,
    they are written under ``[code]`` by that save, so no user setting is lost. A
    ``[code] ignore`` already set wins. Not a version step: a file at any version can
    still hold the section.
    """
    snapshot = data.get("snapshot")
    if not isinstance(snapshot, dict):
        return
    ignore = snapshot.get("ignore")
    if not isinstance(ignore, list) or not ignore:
        return
    code = data.setdefault("code", {})
    if isinstance(code, dict) and "ignore" not in code:
        code["ignore"] = list(ignore)


def _model_settings(data: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any], str]]:
    """Every place a parsed config file names a model, as ``(where, table, key)``: a role's
    ``[fleet.roles.<role>]`` ``extra_args`` and each list of its ``agent_args``, a
    ``[team.profiles.<role>]`` ``args``, an ``[agents.models.<agent>]`` ``model``, its roles'
    too, and an ``[agents.one_model.<agent>]`` one. An argument list is ``table[key]``, as a
    model is; only what is there."""

    def tables(parent: Any, *keys: str) -> Iterator[tuple[str, dict[str, Any]]]:
        found = parent
        for key in keys:
            found = found.get(key) if isinstance(found, dict) else None
        for name, table in found.items() if isinstance(found, dict) else ():
            if isinstance(table, dict):
                yield str(name), table

    for role, table in tables(data, "fleet", "roles"):
        yield f"fleet.roles.{role}.extra_args", table, "extra_args"
        agent_args = table.get("agent_args")
        if isinstance(agent_args, dict):
            for agent in agent_args:
                yield f"fleet.roles.{role}.agent_args.{agent}", agent_args, str(agent)
    for role, table in tables(data, "team", "profiles"):
        yield f"team.profiles.{role}.args", table, "args"
    for agent, table in tables(data, "agents", "models"):
        yield f"agents.models.{agent}.model", table, "model"
        for role, seat in tables(table, "roles"):
            yield f"agents.models.{agent}.roles.{role}.model", seat, "model"
    for agent, table in tables(data, "agents", "one_model"):
        yield f"agents.one_model.{agent}.model", table, "model"


def _current_value(value: Any) -> Any:
    """``value`` (an argument list or a model) with every model in it that its provider
    retired as the one that runs in its place (``claude_kimi.current_args``,
    ``claude_kimi.replacement``); anything else, and a value with none, as it is."""
    if isinstance(value, list) and value and all(isinstance(arg, str) for arg in value):
        from aisquare.core.agent_adapters import claude_kimi

        return claude_kimi.current_args(value)
    if isinstance(value, str) and value.strip():
        from aisquare.core.agent_adapters import claude_kimi

        return claude_kimi.replacement(value) or value
    return value


def _carry_retired_models(data: dict[str, Any]) -> None:
    """Every model a setting names (:func:`_model_settings`) that its provider retired, read as
    the one that runs in its place, in place: Kimi's ``k3`` and ``k3-256k`` as ``k3.1-pro``
    (``claude_kimi.RETIRED``, retired on 2026-12-18). So a role or a binding that still
    names one keeps working, the Spawn dialog never shows it, and the next save writes the
    replacement; until then doctor's *retired models* row says so (:func:`retired_models`).
    Not a version step: a file at any version can name one."""
    for _, table, key in _model_settings(data):
        if key in table:
            table[key] = _current_value(table[key])


def retired_models(path: Path | None = None) -> list[tuple[str, str]]:
    """Each place the config file at ``path`` still names a model its provider retired
    (:func:`_carry_retired_models`), with what it names there, in the file's order. Read from
    the file, since loading reads it as the replacement. Empty for a file that is absent or
    will not parse: the config row says that much itself."""
    target = path or paths.config_path()
    try:
        data = _parse_toml(target.read_bytes())
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return []
    found: list[tuple[str, str]] = []
    for where, table, key in _model_settings(data):
        value = table.get(key)
        if _current_value(value) == value:
            continue
        from aisquare.core.agent_adapters import claude_kimi

        named = claude_kimi.retired_in(value) if isinstance(value, list) else [str(value)]
        found.append((where, ", ".join(named)))
    return found


def _versioned(dumped: dict[str, Any]) -> dict[str, Any]:
    """``dumped`` as a file this build writes: ``config_version`` at its top.

    A higher version, which a newer build wrote and ``_keep_unknown`` kept, stays: that
    build's steps have run on the file, and must not run again on what this one saved.
    """
    kept = dumped.pop(_VERSION_KEY, None)
    newer = isinstance(kept, int) and not isinstance(kept, bool) and kept > CONFIG_VERSION
    return {_VERSION_KEY: kept if newer else CONFIG_VERSION, **dumped}


BUSY_HOLD_DEFAULT_MINUTES = 0.25
"""How long auto admission holds a project, by default (``busy_hold_minutes``): 15 seconds,
the owner's own setting made the default for 0.10.5 (it was 5 minutes). A held spawn may be
tried again 15 s later, when the machine is read again, and the burst guard's window is the
same 15 s. A ``busy_hold_minutes`` in a person's config still sets that window, and a
shorter hold; no hold lasts longer than 15 s (AD1, ``fleet.HELD_SPAWN_WAIT``)."""
BUSY_HOLD_MAX_MINUTES = 365 * 24 * 60
"""The longest hold ``busy_hold_minutes`` takes: a year of minutes."""
BUSY_FLOOR_MAX = 1000
"""The highest ``busy_floor`` and ``busy_burst``: past any fleet a machine runs."""
BUSY_LOAD_PER_CPU_MAX = 1000.0
"""The highest ``busy_load_per_cpu``: past any load a machine survives."""


def _max_agents(value: object) -> object:
    """``max_agents_per_project`` as a file, ``config set`` or a caller gives it: ``"auto"``
    in any case and around any spaces, as App settings' field takes it; anything else is
    left to the number it must be, of at least 1. A boolean is refused: a TOML ``true`` was
    read as 1 (REVIEW-RC092-MI round 2, nit 1)."""
    if isinstance(value, bool):
        raise ValueError('max_agents_per_project is "auto" or a whole number of at least 1')
    if isinstance(value, str):
        text = value.strip()
        return "auto" if text.lower() == "auto" else text
    return value


MaxAgents = Annotated[Annotated[int, Field(ge=1)] | Literal["auto"], BeforeValidator(_max_agents)]
"""``[fleet] max_agents_per_project``: ``"auto"`` or a number of at least 1. Unbounded, a
``config set`` of 0 saved, and every spawn was then refused "already runs 0 agents"."""


class FleetSettings(BaseModel):
    """The fleet: one private tmux server, one session per project, agents as windows.

    ``tmux_socket`` names the private server (``tmux -L``); ``escape_key`` is the
    key that hands focus from an embedded agent pane back to the sidebar;
    ``worktree_dir`` is relative to the repo root and kept out of git through
    ``.git/info/exclude``; ``disable_native_agent_teams`` exports
    ``CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=0`` into fleet launches so a manager
    cannot spawn help the sidebar cannot see; ``max_continuations_per_hour`` caps
    how often the manager's Stop hook may keep it going on new board events, and how
    often any other agent is kept going on, or woken for, a note addressed to it;
    ``deny_tools`` are the Claude Code tools every role launches without
    (:data:`FLEET_DENY_TOOLS` by default), wherever it starts.

    Admission (#283): ``max_agents_total`` caps the live agents across every project,
    the captain excluded (``0``: no budget); ``min_free_mb`` refuses a spawn below that
    much available memory, or at critical memory pressure (``0``: off);
    ``test_gate_mb`` is ``fleet gate``'s floor (``0``: ``min_free_mb``) and
    ``test_gate_wait_minutes`` how long the gate waits for it. The gate also waits for the
    CPU, at ``busy_load_per_cpu`` and ``busy_cpu_psi`` below, and runs anyway when it is still
    busy at that bound (PL9); ``test_gate_workers`` caps a gated pytest's xdist workers
    (``-n auto`` and ``-n N`` above it; ``0``: no cap).

    ``max_agents_per_project`` is a number of at least 1, refused at as it always was, or
    ``"auto"`` (in any case), the default: a spawn is admitted unless the machine is busy,
    and while it is, a spawn into a project that already runs ``busy_floor`` live agents is
    held (refused, ``capacity_busy``) for ``busy_hold_minutes`` and at most 15 seconds,
    without probing again (AD1: an agent's retry is never answered by an older reading); a
    person's press of a spawn button in the app (the Spawn dialog, an agent's *Restart*, the
    two *Adopt*s) reads the machine afresh, and can *Spawn anyway*;
    a project below the floor is always admitted. Auto has no fixed per-project number: on a
    calm machine the only per-project bound is ``busy_burst``, the new agents a project
    above the floor is admitted per ``busy_hold_minutes`` (default 2; ``0`` turns the guard
    off), since the load average moves minutes after a burst of spawns does; one more is
    held as a busy one is (``capacity_busy``), until the oldest of those admits is that old;
    an agent's retry is due within 15 seconds and counted again then, and a person's press
    can *Spawn anyway* past it (AD1).
    Busy is any one of: the 5-minute load average per logical CPU at ``busy_load_per_cpu``,
    Linux's CPU pressure (``some avg60``) at ``busy_cpu_psi`` (``0`` turns either off),
    memory pressure at ``busy_memory``, macOS's thermal pressure at ``busy_thermal``
    (``"off"`` turns either off) — ``core.load``. ``min_free_mb``, ``max_agents_total`` and
    a group's ``max_agents`` refuse in either mode, below the floor too. Each ``busy_*``
    number is finite and bounded (no ``inf``, no ``nan``): the hold lasts at most
    :data:`BUSY_HOLD_MAX_MINUTES`, a year, the floor is 1 to :data:`BUSY_FLOOR_MAX` agents
    (a project below it is always admitted, so at 0 one with no agent at all was held), CPU
    pressure is a percentage, and the load per CPU at most :data:`BUSY_LOAD_PER_CPU_MAX`.
    Unbounded, ``busy_hold_minutes = inf`` saved, and every held spawn then crashed
    computing its retry time instead of refusing.

    Auto-stop (P2-W1b, #283; AS1): with ``auto_stop_finished`` a worker of a role in
    ``auto_stop_roles`` that has finished — its work handed off (its task closed, in review
    as its coder's, or its verdict posted), no claim but on a task in review, nothing
    addressed to it unread, nothing queued for it, an empty input box, nothing of its own
    running — and has sat idle ``auto_stop_idle_minutes`` is stopped, ``actor=auto-stop``,
    and parked: its claims, worktree and session kept, and woken when something is
    addressed to it (by a ``fleet tell``, or a ``note`` or ``task reopen`` command, at once;
    else by the watcher's tick, which wakes nothing with ``[watch] auto_stop`` off). The
    default covers every worker role, coders included (a coder in
    review that is reopened wakes); a manager or the captain is never stopped. Narrow the
    list to keep a role running.

    ``first_prompt`` is how an agent's first message reaches it (P0-W1a, #122):
    ``argv``, Claude Code's own command line (``claude -- "<prompt>"``), for a Claude
    Code agent, and typed into its input box for any other binary; ``type`` types it
    for every agent (``services.delivery``). ``prompt_ack_seconds`` is how long
    ``fleet spawn``, ``restart`` and ``switch`` wait for the agent's
    ``UserPromptSubmit`` to say the first message started a turn, and how long a
    listing gives a first message before it reads the agent ``attention``.

    ``busy_quiet_seconds`` is how long a pane may print nothing while its board row
    says ``working`` before its screen is asked whether Claude Code sits idle at its
    prompt (#123): a turn redraws its spinner every second, so a quiet pane with an
    idle input box is an agent waiting, whatever the row says.

    ``draft_quiet_seconds`` is how long a key typed into an agent's pane in ``asq`` keeps
    every fleet write out of that pane (P0-W2, #276): a nudge, a tell, a typed first
    message, the Remote's paste — beside the input box itself, which none of them types
    into while it holds a draft. ``deliver_notes_at_turn_end`` lets a non-manager agent's
    ``Stop`` hook hand it the notes addressed to it, so a note sent while it worked reaches
    it at the end of that turn instead of waiting for a prompt that may never come. Off, a
    note does not wake an agent that waits either (``team.wake_for_notes``).

    ``quiet_compact_*`` is the manager's quiet-point compaction (P1 WS-4, #281): a manager
    idle at its prompt, with no decision pending and a fresh state file, whose context is
    at least ``quiet_compact_at`` tokens is sent ``/compact`` ``quiet_compact_delay``
    seconds after its turn ended, at most once per ``quiet_compact_cooldown`` minutes, and
    only while its state file is under ``quiet_compact_state_max_age`` minutes old.
    ``quiet_compact_at = 0`` is off (``services.quiet_compact``).
    """

    tmux_socket: str = "asq"
    escape_key: str = "f12"
    max_agents_per_project: MaxAgents = "auto"
    worktree_dir: str = ".aisquare-worktrees"
    disable_native_agent_teams: bool = True
    max_continuations_per_hour: int = 30
    deny_tools: list[str] = Field(default_factory=lambda: list(FLEET_DENY_TOOLS))
    first_prompt: Literal["argv", "type"] = "argv"
    prompt_ack_seconds: float = Field(default=45.0, ge=0)
    busy_quiet_seconds: int = Field(default=30, ge=1)
    draft_quiet_seconds: float = Field(default=10.0, ge=0)
    deliver_notes_at_turn_end: bool = True
    quiet_compact_at: int = Field(default=0, ge=0)
    quiet_compact_delay: float = Field(default=45.0, ge=0)
    quiet_compact_cooldown: float = Field(default=30.0, ge=0)
    quiet_compact_state_max_age: float = Field(default=20.0, ge=0)
    quiet_compact_resume: bool = False
    roles: dict[str, FleetRoleSettings] = Field(default_factory=_default_fleet_roles)
    max_agents_total: int = 0
    min_free_mb: int = 2048
    test_gate_mb: int = 0
    test_gate_wait_minutes: int = 15
    test_gate_workers: int = Field(default=3, ge=0)
    busy_floor: int = Field(default=3, ge=1, le=BUSY_FLOOR_MAX)
    busy_burst: int = Field(default=2, ge=0, le=BUSY_FLOOR_MAX)
    busy_load_per_cpu: float = Field(
        default=1.0, ge=0, le=BUSY_LOAD_PER_CPU_MAX, allow_inf_nan=False
    )
    busy_cpu_psi: float = Field(default=40.0, ge=0, le=100, allow_inf_nan=False)
    busy_memory: Literal["warn", "critical", "off"] = "warn"
    busy_thermal: Literal["moderate", "heavy", "trapping", "sleeping", "off"] = "heavy"
    busy_hold_minutes: float = Field(
        default=BUSY_HOLD_DEFAULT_MINUTES, ge=0, le=BUSY_HOLD_MAX_MINUTES, allow_inf_nan=False
    )
    auto_stop_finished: bool = True
    auto_stop_idle_minutes: float = Field(default=5.0, ge=0)
    auto_stop_roles: list[str] = Field(
        default_factory=lambda: ["coder", "runner", "tester", "reviewer", "validator", "ui-tester"]
    )
    pane_clipboard: Literal["off", "on"] = "off"
    """Whether a program in an agent's pane may set your clipboard (OSC 52, tmux's
    ``set-clipboard``). Off by default: on, any program a pane runs can write it. Applies
    to a server started after the change."""
    revive_killed: bool = True
    """Whether rlx brings back an agent that something outside rlx killed (``services.revive``).
    Off, it stays down until you restart it."""
    continue_after_outage: bool = True
    """Whether rlx types "The network is back. Continue where you left off." into an agent whose
    turn failed because the network was down (``services.net_back``). Off, the agent waits at its
    prompt until you tell it to go on, and rlx follows no outage."""
    kill_guard: bool = True
    """Whether an agent is refused a command that stops processes by name or pattern
    (``core.kill_guard``, and its deny rules). Off, one agent's mistake can end the others. Read
    as an agent starts: one already running keeps what it started with. Its role still tells it to
    stop processes by PID. Only the owner turns it off (``services.settings``), never an agent,
    whose ``config reset`` puts it back on."""
    close_teach_auto_mode: bool = True
    """Whether rlx keeps Claude Code's question "Teach auto mode about your environment?" away
    from its agents, and closes it unanswered where it comes up all the same (Claude Code's own
    switch in an agent's launch settings, ``ClaudeCodeAdapter.tool_policy``). Off, it stays up in
    an agent's window until you answer it."""
    manager_answers_minutes: float = Field(default=10.0, ge=0, allow_inf_nan=False)
    """How long a question in the window of an agent that a manager started is that manager's to
    answer, with a no and how to go on, before you hear of it (``services.questions``). At once
    where no manager can. ``0``: every question is yours at once."""


class AgentModelDefault(BaseModel):
    model: str | None = None
    effort: str | None = None


class AgentModelSettings(AgentModelDefault):
    roles: dict[str, AgentModelDefault] = Field(default_factory=dict)


class OneModelSettings(AgentModelDefault):
    """One model and effort for every agent of one kind (``[agents.one_model.<agent>]``, UM1),
    the tick on the Accounts page: ``on``, every fleet agent of it runs ``model`` at ``effort``
    in every project, managers and the captain included (``services.one_model``); off, each role
    uses its own. ``model`` is a name the agent's list offers (``AgentAdapter.model_list``) or
    any other it takes, ``None`` the one that list starts on; ``effort`` ``None`` is the
    model's default."""

    on: bool = False


class AgentSettings(BaseModel):
    """``models`` are each agent's own model and effort, by role too; ``one_model`` the one
    choice for every agent of a kind, over them while it is on."""

    mcp: bool = False
    default: str | None = None
    models: dict[str, AgentModelSettings] = Field(default_factory=dict)
    one_model: dict[str, OneModelSettings] = Field(default_factory=dict)


class WatchSource(BaseModel):
    """One operator command ``aisquare watch`` runs (``[watch.sources.<name>]``): it prints
    JSON lines ``{"id", "project", "kind", "summary"}``, every ``every_seconds``."""

    command: list[str] = Field(default_factory=list)
    every_seconds: int = Field(default=300, ge=1)


class WatchSettings(BaseModel):
    """``aisquare watch``, the fleet's one non-AI watcher (P2-W2, #284): what a manager
    would otherwise watch with its own turns.

    ``interval_seconds`` is one tick. ``github`` (off by default: it leaves the machine)
    asks GitHub for each project's open pull requests every ``github_every_seconds``,
    with ETags, so an unchanged answer costs no rate limit. ``auto_stop`` runs auto-stop's
    pass each tick (``autostop.reap_finished``, P2-W1b), then wakes each agent it parked that
    something is now addressed to (AS1); off, the tick does neither, and a parked agent wakes
    only when told (``fleet tell``) or at a ``note`` or ``task reopen`` run from the command
    line. On, the tick's pass still stops nothing while ``[fleet] auto_stop_finished`` is off
    (AS1b), where a person's own ``fleet reap --finished`` stops what has finished all the
    same: they asked for it.
    ``sources`` are the operator's own commands.
    """

    interval_seconds: int = Field(default=60, ge=1)
    github: bool = False
    github_every_seconds: int = Field(default=120, ge=1)
    auto_stop: bool = True
    sources: dict[str, WatchSource] = Field(default_factory=dict)


def _limit_gb(value: object) -> object:
    """``[tidy] limit_gb`` as a file, ``config set`` or App settings gives it: ``"auto"`` in
    any case and around any spaces; anything else is left to the number it must be, of at
    least 0. A boolean is refused, as ``max_agents_per_project``'s is: TOML's ``true`` is no
    size."""
    if isinstance(value, bool):
        raise ValueError('limit_gb is "auto" or a number of GB, 0 for no limit')
    if isinstance(value, str):
        text = value.strip()
        return "auto" if text.lower() == "auto" else text
    return value


LimitGb = Annotated[
    Annotated[float, Field(ge=0, allow_inf_nan=False)] | Literal["auto"],
    BeforeValidator(_limit_gb),
]
"""``[tidy] limit_gb`` (OA6): ``"auto"`` or a finite number of GB, ``0`` for no limit."""


class TidySettings(BaseModel):
    """``[tidy]`` — ``rlx tidy``, which frees the disk rlx's ended agents and sessions left
    (the owner's disk tidy, #58).

    ``idle_build_hours``: a LIVE coder that has waited this long with no task in doing loses
    the ``CACHEDIR.TAG`` build output in its worktree (regenerable: its next build is slower,
    not wrong). ``0`` turns that rule off; nothing else here depends on it.

    ``every_minutes``: how often ``aisquare watch`` runs tidy's periodic job (#59), at most:
    the same rules as ``rlx tidy``, one pass at a time on the machine, waking nobody. ``0``
    turns it off; ``rlx tidy`` by hand is unchanged. At most a week (10080), and a number:
    an infinite one would overflow the cadence's clock (reviewer #3894).

    ``limit_gb``: how much rlx's folders may take on disk (OA6, ``services.tidy.limit_bytes``).
    ``"auto"`` is the lower of a tenth of the free space and 25 GB; a number is that many GB;
    ``0`` is no limit. The Doctor's disk row and ``rlx tidy`` say the size against it. Over it,
    the watcher's tidy pass frees what ``rlx tidy`` frees by itself, largest first, down to 80%
    of it, and tells the project's manager what its agents' work still holds; it frees none of
    that work itself. On native Windows it only says the size.
    """

    idle_build_hours: float = Field(default=24, ge=0)
    every_minutes: float = Field(default=60, ge=0, le=10080, allow_inf_nan=False)
    limit_gb: LimitGb = "auto"


class CodeSettings(BaseModel):
    """``[code]`` — the per-project symbol index behind ``aisquare code`` (#285).

    ``enabled`` builds the index when a project is onboarded (``project onboard``,
    ``--refresh``) and lets a session start refresh it in the background; ``false``
    leaves ``aisquare code index`` as the only way to build one. ``max_file_kb``: a
    file larger than this is not indexed (a generated bundle, a vendored blob).

    ``ignore`` is the operator's own list of what the index leaves out, as globs
    (``**/fixtures/**``, ``docs/generated/**``, ``*.snap``). It EXTENDS the built-in
    list (``core.ignore.DEFAULT_IGNORE``: dependency trees, build output, caches, this
    tool's worktrees, and any nested checkout below the root), and git's own ignores
    apply first. On the command line the items are comma-separated::

        aisquare config set code.ignore '**/fixtures/**,docs/generated/**'

    It was ``[snapshot] ignore`` until 0.9.0 removed the codebase pack (#399); a file
    that still holds that value has it read here, and written here at the next save
    (:func:`_carry_snapshot_ignore`).
    """

    enabled: bool = True
    max_file_kb: int = 1024
    ignore: list[str] = Field(default_factory=list)


class PersonaImportSettings(BaseModel):
    """``[persona.import]`` — how ``aisquare persona import`` converts a source that is
    not already a skill (docs/plans/spawn-personas.md §3.9).

    ``engine``: ``auto`` tries the manager engine (headless Claude Code under the
    manager role's binding), then the api engine (the ``anthropic`` SDK,
    ``aisquare-cli[llm]``); ``manager`` or ``api`` forces one; ``off`` refuses every
    conversion, for a machine that must never spend a token by accident.
    ``api_model`` is the api engine's model — the manager engine rides the manager's
    model ladder. No key lives here: the SDK resolves credentials its own way.
    """

    engine: Literal["auto", "manager", "api", "off"] = "auto"
    api_model: str = "claude-opus-5"


class PersonaSettings(BaseModel):
    """``[persona]``. ``import`` is a Python keyword, so the field is ``import_`` and
    the file's key is ``import`` — read and written under that name."""

    model_config = ConfigDict(
        validate_by_name=True, validate_by_alias=True, serialize_by_alias=True
    )

    import_: PersonaImportSettings = Field(default_factory=PersonaImportSettings, alias="import")
    #: The persona block is appended to the agent's system prompt at launch too (Claude
    #: Code: ``--append-system-prompt-file``), beside the session-start briefing that
    #: survives ``/clear``, so it holds over a long session as hook context alone may
    #: not (docs/plans/spawn-personas.md §9, gh #210). ``false`` keeps the briefing
    #: alone and appends nothing — for a session whose system prompt must stay exactly
    #: the binary's own. A binary without a seam this launcher knows (codex, aider) gets
    #: the briefing alone either way, and the launch says so. Owner decision, 2026-09-24.
    system_prompt: bool = True


class AccountsSettings(BaseModel):
    """How the fleet spends several Claude accounts (#146); every field is a changeable default.

    ``pick`` is how a launch chooses an account when nothing names one (no
    ``--account``, no role binding, no project default): ``headroom``, the
    default, reads each enabled, signed-in account's
    usage and weighs those under ``switch_at`` percent of the fuller of their two
    windows (five-hour and weekly) by plan, what is left of the week, the agents
    already on them and the new agent's role, the priority order settling ties
    (``services.claude_accounts.balanced_pick``) — or, when every account is over it,
    takes the one with the most room left; ``default`` takes the machine default
    (#145). With accounts of more than one agent, the first in the order with room says
    which agent a launch that names none runs (with ``prefer``'s default, or ``auto_usage``
    on; ``agent_pick``, there). Usage is the undocumented endpoint Claude Code's own
    ``/usage`` reads (docs/plans/claude-accounts.md §5), so ``headroom`` is best
    effort: an account whose usage cannot be read is skipped with a note, and
    when none can be read the machine default decides as before.

    ``on_limit`` is what the fleet does when an agent's turn ends on a usage
    limit (Claude Code's ``StopFailure`` hook, error ``rate_limit``): ``wait``
    marks the row ``limited`` and wakes the manager, and leaves Claude Code's own
    wait-and-continue-at-reset in place; ``switch``, the default, also hands the
    agent over — ``aisquare fleet switch`` — to an account under ``switch_at``, weighed the
    same way, unless the limit resets within ``wait_if_reset_within_minutes`` (a reset ten
    minutes away is cheaper than a cold start elsewhere). With no other enabled,
    signed-in account to go to, ``switch`` is ``wait``
    (``services.claude_accounts.somewhere_to_hand_over``). ``switch_at`` doubles as
    the line the Accounts page colours red and ``doctor --live`` warns at.

    Both defaults were ``default`` and ``wait`` through 0.8.0; a file those builds
    saved keeps either only where it differs from them (``_V1_DEFAULTS``).

    ``before_limit`` (F2 of #400, off by default) acts BEFORE a limit, where ``on_limit``
    acts after one: when a fleet agent's account reads over ``switch_at`` (not the manager's
    or the captain's), at its next turn end or idle notice — never mid-turn, nor with
    background work its turn left running or a message queued for its next turn —
    ``switch`` hands it over the way ``on_limit`` does, to an account under the line, and
    ``warn`` only says so on the board, once per crossing of the line. The line is
    ``switch_at`` itself, not a second threshold: it is where every pick counts an account
    full, so a lower one would move agents onto accounts barely emptier, and a higher one
    would leave them on accounts no pick would choose. Windows over it that reset within
    ``wait_if_reset_within_minutes`` are waited for, as after a limit, in both modes
    (``services.hooks.check_before_limit``).

    ``prefer`` says which account under ``switch_at`` most coders go to (#277), and a launch
    with no role: ``priority``, the default, the one with the most left by plan and week (its
    name is from when it took the first in the operator's order); ``reset-soonest`` the one
    whose weekly window resets first, so a week's allowance is spent before it lapses rather
    than draining accounts with days still to run. Managers, and a coder whose task another
    waits on, go where the week has longest to run, testers and reviewers where it resets
    soonest, whatever it says (``agent_tier``, there). Where the pick is between agents,
    ``priority`` is the first in the order with room. It applies to a launch's headroom pick
    and to a hand-over's; under ``pick = "default"`` the preferred account, rank 1, decides
    and ``prefer`` is not read. The week is the shared seven-day window's reset, for every
    agent: a family week (Opus, Sonnet) only ever makes an account read fuller.

    ``auto_usage``, off by default, is automatic usage management (OA10, the Accounts page's
    tick): while on, every choice ``prefer`` orders spends first the week that resets soonest,
    for every tier, passing over an account whose five hours are nearly used or filling faster
    than they reset, and a plan too small to take an agent
    (``services.claude_accounts.balanced_pick``'s ``auto``). Which agent a launch that names
    none runs stays the order's (``agent_pick``, there): the tick orders the accounts within
    it. It takes ``prefer``'s place while on (:attr:`order`), and a launch then picks by room
    whatever ``pick`` says (:attr:`by_room`): a launch on the default account spends nothing by
    its reset. ``prefer`` is kept as it was, so turning it off returns to it. A file without it
    (0.10.2's) is off.

    ``cross_agent_handover``, on by default, lets a limit's hand-over cross agents once the
    agent's own other accounts were all read over ``switch_at`` (or it has none): the
    replacement starts FRESH on the first account of another agent under the line, with a
    brief of the work (``services.handoff``), since no conversation moves between agents.
    An own account with room still resumes natively first; off, a hand-over stays on its
    agent as before.

    ``share_trust``, on by default, copies a folder's trust into the account a launch
    runs on when any other account has it, so an agent never waits at Claude Code's
    "trust this folder?" for a folder the human already said yes to on another login.
    ``share_settings``, off by default, keeps every managed account's ``settings.json``
    a link to the plain claude's. Both: ``core.claude_sharing``.

    ``share`` (P2-W7, #198), empty by default, names what every account has in common, by
    the parts each agent declares (``AgentAccounts.share_parts``): for Claude Code ``memory``
    (one auto-memory directory per project under ``~/.rlx/claude-shared/memory``,
    passed to each launch), ``skills``, ``agents``, ``commands`` and ``claude_md``, and
    ``plugins`` (experimental); for Codex ``agents_md`` and ``skills``. A linked part makes
    each managed slot's entry a link to the plain home's, its own kept beside it. A name an
    agent does not declare does nothing for it. ``aisquare accounts share`` turns parts on
    and off; a launch links a slot made since.

    Read from the config file alone, like ``[fleet]``: there is no
    ``AISQUARE_ACCOUNTS_*`` variable, for the same reason that section gives.
    """

    pick: Literal["default", "headroom"] = "headroom"
    switch_at: int = Field(default=85, ge=1, le=100)
    on_limit: Literal["wait", "switch"] = "switch"
    before_limit: Literal["off", "warn", "switch"] = "off"
    wait_if_reset_within_minutes: int = Field(default=15, ge=0)
    prefer: Literal["priority", "reset-soonest"] = "priority"
    auto_usage: bool = False
    cross_agent_handover: bool = True
    share_trust: bool = True
    share_settings: bool = False
    share: list[str] = Field(default_factory=list)

    @property
    def order(self) -> Literal["priority", "reset-soonest", "auto"]:
        """How the accounts under ``switch_at`` are ordered: ``auto`` while :attr:`auto_usage`
        is on, else ``prefer``."""
        return "auto" if self.auto_usage else self.prefer

    @property
    def by_room(self) -> bool:
        """Whether a launch nothing names an account for picks by room (``headroom``):
        ``pick = "headroom"``, or :attr:`auto_usage` on."""
        return self.pick == "headroom" or self.auto_usage


class UpdatesSettings(BaseModel):
    """``[updates]`` — asq's daily release check (``services.updates``).

    ``check`` on, the default: asq asks PyPI at most once a day whether a newer aisquare is
    out and, when one is, offers it under *⚙ Settings*. Off, it never asks. ``aisquare
    upgrade`` asks whenever it is run, whatever this says.
    """

    check: bool = True


TrayIcon = Literal["backslash", "mark"]
"""What the tray shows (``core.glyph.ICONS``)."""
TrayColour = Literal["default", "white", "black", "auto"]
"""What it is drawn in (``core.glyph.COLOURS``)."""


class TraySettings(BaseModel):
    """``[tray]`` — the rlx service's menu bar icon (macOS) or tray icon (Linux), #34: App
    settings ▸ User preferences ▸ *Tray*.

    ``enabled`` on, the default: a running service shows it, where the OS has a place for
    one (macOS's menu bar in the login session; a StatusNotifierItem host on Linux) and the
    ``tray`` extra is installed. Off, the running service takes it down within half a minute
    (``service_tray.TrayPart`` follows the file).

    ``icon``: ``backslash`` (rlx's ``\\``, the default) or ``mark`` (the whole ``r\\x``).
    ``colour``: ``default`` (rlx's blue), ``white``, ``black``, or ``auto``, a template macOS
    paints to match the menu bar (macOS only: a Linux tray draws it in the default's blue).
    The tray redraws as either changes, with no restart (#93): its process follows the file
    (``services.tray``).

    ``terminal``: the terminal app *Open rlx* starts it in; ``""``, the default, the
    person's own, found on each OS as the item is clicked (``core.terminal_app``, #94; macOS:
    the terminal asq last opened in, else the first installed of the common ones; Linux:
    ``$TERMINAL``, ``xdg-terminal-exec``, ``x-terminal-emulator``, GNOME's or KDE's default,
    then the first of the common ones found). Settings shows it as ``Detected: <app>``.
    """

    enabled: bool = True
    icon: TrayIcon = "backslash"
    colour: TrayColour = "default"
    terminal: str = ""

    @model_validator(mode="before")
    @classmethod
    def _template_is_a_colour(cls, data: Any) -> Any:
        """``icon = "template"``, which a release candidate of 0.10.2 offered before there was
        a colour, is the backslash in ``auto`` (#93): read so, it loads, and the next save
        writes it so. ``services.tray.look_of`` reads it the same way."""
        if isinstance(data, dict) and data.get("icon") == "template":
            return {**data, "icon": "backslash", "colour": "auto"}
        return data


SILENCE_OFF: Final = "off"
"""Silence mode off (``[ui] bell`` on): every need rings and draws its needs-you dot."""
SILENCE_CRITICAL: Final = "critical"
"""Silence mode on with *Critical needs still show while silenced* ticked (SM1, ``[ui]
critical_while_silenced``): only a critical need (``services.needs.CRITICAL``) rings and draws
the project's dot; an agent waiting on the person stays silent."""
SILENCE_ALL: Final = "all"
"""Silence mode on, as 0.10.3 had it (OA2): no bell, and no needs-you dot anywhere."""
Silence = Literal["off", "critical", "all"]
"""How silent rlx is (:attr:`UiSettings.silence`): :data:`SILENCE_OFF`,
:data:`SILENCE_CRITICAL` or :data:`SILENCE_ALL`."""


def silence_of(bell: bool, critical_while_silenced: bool) -> Silence:
    """How silent ``[ui] bell`` and ``[ui] critical_while_silenced`` make rlx: off while the
    bell is on, whatever the other says; silenced, critical-only with it ticked (SM1), else
    silence (OA2, the default)."""
    if bell:
        return SILENCE_OFF
    return SILENCE_CRITICAL if critical_while_silenced else SILENCE_ALL


ICON_STYLES: tuple[str, ...] = ("outline", "solid", "symbols", "bar")
"""``[ui] icons``' values: the app's four sets of marks (IC1, ``cli.ui.icons.STYLES``), in App
settings ▸ Display's order."""
DEFAULT_ICON_STYLE = "symbols"
"""The set a fresh home draws, and the one a missing or unknown ``[ui] icons`` reads as: Symbols,
the owner's pick (2026-12-09; Outline was, from 2026-12-07). A file that sets ``icons`` keeps its
own set (CF1). The team's poll picks this one word."""


def icon_style_of(value: object) -> str:
    """``[ui] icons`` as one of :data:`ICON_STYLES`: anything else, a typo or a later release's
    style, is the default, with no error (IC1: a display preference never stops a start)."""
    return value if isinstance(value, str) and value in ICON_STYLES else DEFAULT_ICON_STYLE


MANAGER_LINES: tuple[str, ...] = ("thin", "bracket", "colour")
"""``[ui] manager_line``'s values: the line that joins a manager to its agents in the sidebar, in a
project of several managers (MM2, ``cli.ui.managers.RAILS``), in App settings ▸ Display's order."""
DEFAULT_MANAGER_LINE = "thin"
"""The line a fresh home draws, and the one a missing or unknown ``[ui] manager_line`` reads as:
the thin, faint one, the owner's pick (2026-12-30)."""


def manager_line_of(value: object) -> str:
    """``[ui] manager_line`` as one of :data:`MANAGER_LINES`: anything else is the default, with
    no error, as :func:`icon_style_of` has it."""
    return value if isinstance(value, str) and value in MANAGER_LINES else DEFAULT_MANAGER_LINE


class OwnNames(BaseModel):
    """``[ui.own_names]``: what the person calls each role with *Your own* picked (NT1). Each is
    cleaned as it is read (``core.role_names.clean``); empty, the role keeps its plain name."""

    captain: Annotated[str, BeforeValidator(role_names.clean)] = ""
    bossman: Annotated[str, BeforeValidator(role_names.clean)] = ""
    manager: Annotated[str, BeforeValidator(role_names.clean)] = ""
    coder: Annotated[str, BeforeValidator(role_names.clean)] = ""
    tester: Annotated[str, BeforeValidator(role_names.clean)] = ""
    reviewer: Annotated[str, BeforeValidator(role_names.clean)] = ""


def own_names_of(value: object) -> object:
    """``[ui.own_names]`` as a table: anything else there is none, with no error."""
    return value if isinstance(value, (OwnNames, dict)) else {}


class UiSettings(BaseModel):
    """``[ui]`` — how ``asq`` shows things to the person at it: the *User preferences* tab
    of App settings.

    ``always_show_project_path`` puts each project's directory (``~/work/api``) under its
    name in the sidebar. Off, the default, the directory is shown only when two projects
    share a name, to tell them apart.

    ``confirm_stop`` on, the default: the agent view's Stop and the sidebar's ``x`` ask
    first (the Stop dialog). Off, they stop the agent at once, gracefully (``/exit``, no
    Force), every agent alike, the manager and the captain included. The dialog's *Don't
    ask again* turns it off; *Ask before stopping an agent* under User preferences turns it
    back on. The captain's ``open_stop`` ui action asks whatever this says: it opens the
    dialog and stops nothing.

    ``dont_ask`` (R17): the actions whose box was ticked *Don't ask again* (``stop``,
    ``pause``, ``restart``), which then act on one click, every agent alike. A list of kinds,
    not a switch per kind: a kind it does not name asks, so one a later release adds asks by
    default, and *Ask again before every action* (App settings ▸ User preferences ▸
    Advanced) empties it, kinds this release does not know included. ``confirm_stop`` is
    kept in step for the releases before it (:meth:`_stop_kept_in_step`): ``false`` there
    reads as ``stop`` here, and every write of either says the same of Stop in both.

    The Display tab's switches, each on by default and applied as it is toggled:
    ``show_usage`` (an account's use after each agent: the sidebar's ``#1·42%``, the
    header's ``· 87%``), ``show_agent_marks`` (``✻`` and ``>_`` before the names in a fleet
    of more than one agent), ``show_live_count`` (``r\\x · 3 live`` in the sidebar's title),
    ``fade_unfocused`` (the side without the keyboard drawn faded), ``bell`` (the terminal
    bell when an agent needs its person, and the needs-you mark wherever rlx draws one; off is
    silence mode, OA2, the one switch the bottom bar's toggle and this tab's row both turn,
    :attr:`silenced`), ``critical_while_silenced`` (off by default: while silenced, what rlx
    failed at and a person must act on still rings and draws the project's dot, SM1;
    :attr:`silence`), ``board_autoscroll`` (the board follows its live feed when it opens;
    ``a`` still toggles it) and ``ask_for_star`` (now and then, at a good moment, a calm toast
    asks for a GitHub star on rlx, ``services.star``; off, it never asks and never asks ``gh``
    about it), ``offer_your_week`` (now and then, at a milestone, a calm card says what got done
    in your week and offers to show it, ``services.share.state``; off, it never does: the card's
    own *Don't ask again* turns it off), ``show_whats_new`` (WN1: after an update, the release's
    highlights open once, ``services.whats_new``; off, they never open by themselves) and
    ``show_power_saver_toggle`` (QT1: power saver's quick
    toggle at the end of the sidebar's *Settings* row; off hides it, and power saver itself is
    left as it is).

    ``icons`` (IC1): the look of the app's own marks, one of :data:`ICON_STYLES` (Outline, Solid,
    Symbols, the default, a colour bar), chosen under Display and drawn at once, as a theme
    is; a value it does not know reads as :data:`DEFAULT_ICON_STYLE`.

    ``manager_line`` (MM2): the line beside each manager's group in the sidebar, one of
    :data:`MANAGER_LINES`: ``thin``, the default, ``bracket``, whose ends turn to the manager and
    to its last agent, or ``colour``, a wider bar in each manager's own colour. Chosen under
    Display beside ``icons`` and drawn at once; a value it does not know reads as
    :data:`DEFAULT_MANAGER_LINE`. A project with one manager has no such line, whatever it says.

    ``names`` (NT1): what the roles are called, one of ``core.role_names.CHOICES``: ``plain``, the
    default, a theme, or ``own``, the names in ``own_names``. Dressing alone: the app shows them,
    and each agent is told in one line what its person may call it. Ids, labels, commands, the
    board and files keep the plain ones. A value it does not know reads as ``plain``.

    Read from the config file alone, like ``[fleet]``: there is no ``AISQUARE_UI_*``
    variable. ``asq`` reads it once at start and again when App settings saves, reloads
    or resets, or a box saves *Don't ask again* — not on every refresh tick. Whether an
    action asks is read from the file at each press (``settings.asks_first``), so two asqs
    on one home agree at once. ``bell`` and ``critical_while_silenced`` alone are read again
    with each fleet frame (``settings.silence_setting``): silence, or its critical-only
    choice, turned on in one asq is the other's, and ``board -w``'s, within a tick, before
    that frame can ring.
    """

    always_show_project_path: bool = False
    confirm_stop: bool = True
    dont_ask: list[str] = Field(default_factory=list)
    show_usage: bool = True
    show_agent_marks: bool = True
    show_live_count: bool = True
    fade_unfocused: bool = True
    bell: bool = True
    critical_while_silenced: bool = False
    board_autoscroll: bool = True
    ask_for_star: bool = True
    offer_your_week: bool = True
    show_whats_new: bool = True
    show_power_saver_toggle: bool = True
    icons: Annotated[str, BeforeValidator(icon_style_of)] = DEFAULT_ICON_STYLE
    manager_line: Annotated[str, BeforeValidator(manager_line_of)] = DEFAULT_MANAGER_LINE
    names: Annotated[str, BeforeValidator(role_names.theme_of)] = role_names.PLAIN
    own_names: Annotated[OwnNames, BeforeValidator(own_names_of)] = Field(default_factory=OwnNames)

    @property
    def silenced(self) -> bool:
        """Silence mode (OA2): ``bell`` off. No terminal bell from rlx, and no needs-you mark on
        an agent waiting on the person; with ``critical_while_silenced`` (SM1), a critical need
        still rings and draws the project's dot (:attr:`silence`)."""
        return not self.bell

    @property
    def silence(self) -> Silence:
        """How silent rlx is: :data:`SILENCE_OFF` while ``bell`` is on, whatever
        ``critical_while_silenced`` says; silenced, :data:`SILENCE_CRITICAL` with it ticked,
        else :data:`SILENCE_ALL` (0.10.3's silence, the default)."""
        return silence_of(self.bell, self.critical_while_silenced)

    @model_validator(mode="after")
    def _stop_kept_in_step(self) -> UiSettings:
        """``confirm_stop = false`` (an older release's tick) is ``stop`` in ``dont_ask``, and
        ``stop`` in ``dont_ask`` is ``confirm_stop = false``: either one saying Stop does not
        ask is believed, so a choice made by either release holds in both. Each kind once,
        in the order it was ticked; kinds this release does not know are kept."""
        kinds = list(dict.fromkeys(kind for kind in self.dont_ask if kind))
        if not self.confirm_stop and DONT_ASK_STOP not in kinds:
            kinds.append(DONT_ASK_STOP)
        self.dont_ask = kinds
        self.confirm_stop = DONT_ASK_STOP not in kinds
        return self


DONT_ASK_STOP = "stop"
"""The kind ``[ui] confirm_stop`` stands for in ``dont_ask``: the Stop box's."""


class ServiceSettings(BaseModel):
    """``[service]`` — the rlx service (``rlx service``, S1) and its start at login (S2, #33).

    ``start_at_login`` is the person's choice, absent until one is made: ``rlx init`` and the
    installers add the login item only while it is absent (and for the default home alone),
    and write ``true``; ``rlx service install`` and App settings' *Start rlx at login* write
    ``true``, ``rlx service uninstall`` and the switch turned off ``false``. A login item
    removed in the OS's own settings is never added back while it says ``true``: only an
    explicit install adds it (``services.service_login``).
    """

    start_at_login: bool | None = None


class SharingSettings(BaseModel):
    """``[sharing]`` — opt-in anonymous usage sharing (docs/usage-telemetry.md).

    ``enabled`` is the switch, **off by default**: no usage leaves this machine until it is
    turned on (Settings ▸ Usage & stats, or ``aisquare metrics share on``). Turned on, daily
    counts of usage (tokens, sessions, which commands) are sent to AISquare, never names, paths,
    remotes, prompts or arguments. ``DO_NOT_TRACK=1``, ``AISQUARE_NO_TELEMETRY=1`` and ``CI``
    force it off whatever this says (``core.sharing.forced_off_reason``).

    ``active_ping`` is the switch of the daily active ping (``services.active_ping``), which is
    separate from sharing and sent whether sharing is on or off: on each local day rlx is used,
    one anonymous POST of the date, the version, the OS, the architecture and the install
    method, with no identifier. On unless turned off (Settings ▸ Usage & stats, or
    ``aisquare config set sharing.active_ping false``); the same three variables stop it.

    The installation's random id, its salt for the repository hashes and what has been sent
    are kept beside the other runtime state (``state.json``), not here.
    """

    enabled: bool = False
    active_ping: bool = True


class PercentRange(NamedTuple):
    """Where a power saver limit may sit: ``low`` to ``high`` percent, in steps of ``step``."""

    low: int
    high: int
    step: int

    def kept(self, value: float) -> int:
        """``value`` on the nearest step, inside the range."""
        stepped = self.low + round((value - self.low) / self.step) * self.step
        return int(min(self.high, max(self.low, stepped)))


POWER_SAVER_RANGES: Final[dict[str, PercentRange]] = {
    "cpu_percent": PercentRange(10, 80, 5),
    "memory_percent": PercentRange(20, 80, 5),
}
"""``[power_saver]``'s two limits and where each may sit (PS1)."""


class PowerSaverSettings(BaseModel):
    """``[power_saver]`` — keep rlx to a CPU and memory budget while a person needs the machine
    (PS1, the owner's ask): App settings ▸ User preferences ▸ *Power saver*, the tray's *Power
    saver* item and ``rlx power-saver on|off``.

    ``enabled`` off, the default. On, rlx keeps its agents and itself (``services.power_saver``):
    every agent process at background priority; new spawns held, and ``fleet gate`` one run at
    a time, while rlx is over either limit; a board note to every running manager; and, while
    memory stays over its limit, the agents idle at an empty prompt paused, largest first.

    ``cpu_percent`` (10 to 80, in steps of 5, default 25) and ``memory_percent`` (20 to 80,
    default 35) are shares of the whole machine: the summed CPU of rlx's processes over every
    logical CPU, and their resident memory over the machine's. A value off its range or its step
    (a hand edit, ``config set``) is put on the nearest step inside it, and the change is kept
    in :attr:`clamped`, which every surface says (never silent)."""

    enabled: bool = False
    cpu_percent: int = 25
    memory_percent: int = 35
    _clamped: dict[str, tuple[object, int]] = PrivateAttr(default_factory=dict)

    @model_validator(mode="wrap")
    @classmethod
    def _onto_a_step(cls, data: Any, handler: Any) -> Any:
        """Each limit the file gives put on its range's nearest step, and what it said kept
        beside what is used (:attr:`clamped`). A value that is no number is left for the field
        to refuse, as any other field's is."""
        moved: dict[str, tuple[object, int]] = {}
        if isinstance(data, dict):
            data = dict(data)
            for key, span in POWER_SAVER_RANGES.items():
                said = data.get(key)
                if isinstance(said, bool):  # a switch's value, not a share: refused, not 1
                    raise ValueError(f"{key} is a percentage, not {str(said).lower()}")
                number = _a_number(said)
                if number is None:
                    continue
                kept = span.kept(number)
                if kept != number:
                    moved[key] = (said, kept)
                data[key] = kept
        model = handler(data)
        model._clamped = {**model._clamped, **moved} if moved else model._clamped
        return model

    @property
    def clamped(self) -> dict[str, tuple[object, int]]:
        """Each limit whose value was moved onto its range: what was given, and what is used."""
        return dict(self._clamped)

    def clamp_lines(self) -> list[str]:
        """What :attr:`clamped` says, one line a limit: ``cpu_percent was 95: it is 10 to 80 in
        steps of 5, so 80 is used``."""
        lines = []
        for key, (said, kept) in self._clamped.items():
            span = POWER_SAVER_RANGES[key]
            lines.append(
                f"{key} was {said}: it is {span.low} to {span.high} in steps of {span.step}, "
                f"so {kept} is used"
            )
        return lines


def _a_number(value: object) -> float | None:
    """``value`` as a number when it is one (an int, a float, or a string of one), else
    ``None``; never a bool, and never ``nan`` or an infinity."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


class AppConfig(BaseModel):
    """Root configuration object persisted at ``~/.rlx/config.toml``."""

    profile: str = "default"
    agents: AgentSettings = Field(default_factory=AgentSettings)
    api_url: str = "https://api.aisquare.studio"
    default_pool: Pool = "project"
    capture: CaptureSettings = Field(default_factory=CaptureSettings)
    projects: ProjectsSettings = Field(default_factory=ProjectsSettings)
    redaction: RedactionSettings = Field(default_factory=RedactionSettings)
    explainability: ExplainabilitySettings = Field(default_factory=ExplainabilitySettings)
    team: TeamSettings = Field(default_factory=TeamSettings)
    fleet: FleetSettings = Field(default_factory=FleetSettings)
    accounts: AccountsSettings = Field(default_factory=AccountsSettings)
    updates: UpdatesSettings = Field(default_factory=UpdatesSettings)
    experiment: ExperimentSettings = Field(default_factory=ExperimentSettings)
    experimental: ExperimentalSettings = Field(default_factory=ExperimentalSettings)
    persona: PersonaSettings = Field(default_factory=PersonaSettings)
    watch: WatchSettings = Field(default_factory=WatchSettings)
    tidy: TidySettings = Field(default_factory=TidySettings)
    code: CodeSettings = Field(default_factory=CodeSettings)
    ui: UiSettings = Field(default_factory=UiSettings)
    tray: TraySettings = Field(default_factory=TraySettings)
    sharing: SharingSettings = Field(default_factory=SharingSettings)
    service: ServiceSettings = Field(default_factory=ServiceSettings)
    power_saver: PowerSaverSettings = Field(default_factory=PowerSaverSettings)

    @property
    def called(self) -> role_names.RoleNames:
        """What the roles are called by these settings (``[ui] names``, NT1): the person's own
        names cleaned, and none that is a role of theirs (``[fleet.roles]``)."""
        return role_names.names_of(self.ui.names, self.ui.own_names.model_dump(), self.fleet.roles)


#: Sections an older build read and this one does not, each with why. An unknown section
#: is kept by a save (:func:`_keep_unknown`), since a newer build may read it; these are
#: dropped, since no build from this one on will, and doctor's config row names them
#: until then (:func:`retired_sections`).
RETIRED_SECTIONS: dict[str, str] = {
    "snapshot": "rlx no longer packs a codebase; an ignore list in it moves to [code]",
}


def retired_sections(path: Path | None = None) -> list[str]:
    """The :data:`RETIRED_SECTIONS` the config file at ``path`` still holds, in that order.

    Read from the file, since loading drops them. Empty for a file that is absent or will
    not parse: the config row says that much itself.
    """
    target = path or paths.config_path()
    try:
        data = _parse_toml(target.read_bytes())
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return []
    return [name for name in RETIRED_SECTIONS if name in data]


def _dumped(model: BaseModel) -> dict[str, Any]:
    """``model`` as a config file holds it: without ``None``, which TOML cannot write."""
    return model.model_dump(mode="json", exclude_none=True)


def system_defaults() -> dict[str, Any]:
    """Every setting at its system default, nested as ``config.toml`` would hold it.

    The models' field defaults are the one place a default lives; this is them dumped.
    """
    return _dumped(AppConfig())


def overrides(config: AppConfig) -> dict[str, Any]:
    """What of ``config`` differs from the system defaults. A save writes this, and the keys
    the file holds already or the setter names (:func:`save_config`); :func:`yours` is that."""
    return _overrides(_dumped(config), system_defaults(), config)


Key = tuple[str, ...]
"""A setting by its path through the file's tables: ``("ui", "icons")``. A tuple, not a dotted
string, so a role or a target whose name holds a dot is still one step."""


def key_path(key: str | Sequence[str]) -> Key:
    """``key`` as a :data:`Key`: a dotted string (``"ui.icons"``, as ``config set`` takes it)
    split at its dots; a path already, as it is."""
    return tuple(key.split(".")) if isinstance(key, str) else tuple(key)


def _held(data: dict[str, Any], at: Key = ()) -> frozenset[Key]:
    """Every value ``data`` (a parsed file) holds, by its path. A table is never a setting
    itself, so an empty one holds none."""
    found: set[Key] = set()
    for key, value in data.items():
        if isinstance(value, dict):
            found |= _held(value, (*at, key))
        else:
            found.add((*at, key))
    return frozenset(found)


def _unset_key(data: dict[str, Any], key: Key) -> None:
    """``key`` out of ``data`` (what a save writes), and every table it leaves empty with it:
    an empty ``[team.profiles.<role>]`` would read as a declared role."""
    if not key:
        return
    head, *rest = key
    if not rest:
        data.pop(head, None)
        return
    node = data.get(head)
    if isinstance(node, dict):
        _unset_key(node, tuple(rest))
        if not node:
            del data[head]


def held_keys(path: Path | None = None) -> frozenset[Key]:
    """The settings the user's file at ``path`` (default: the standard location) holds, by
    their path: what the person set, which a save keeps even at today's default (CF1).

    Read as :func:`load_config` reads the file, its steps (:data:`_MIGRATIONS`) taken first: a
    version-1 file holds only what differed from version 1's defaults. Empty for no file;
    raises what reading or parsing it raises."""
    target = Path(os.path.realpath(path or paths.config_path()))
    try:
        raw = despite_windows_contention(target.read_bytes)
    except FileNotFoundError:
        return frozenset()
    data = _parse_toml(raw)
    _migrate(data)
    return _held(data)


def yours(path: Path | None = None) -> dict[str, Any]:
    """What the user's file at ``path`` sets, nested as it holds it, each at the value it
    loads as: every value that differs from the system default, and a key the file holds at
    one (a choice, CF1). Not the role tables a save writes whole for older releases, but what
    of them differs. What ``config list --overrides`` prints."""
    config = load_config(path)
    chosen = frozenset(key for key in held_keys(path) if not written_whole_for_old_builds(key))
    return _overrides(_dumped(config), system_defaults(), config, keep=chosen)


def written_whole_for_old_builds(key: Key) -> bool:
    """Whether ``key`` is in a role table, which every save writes whole whatever the person
    set (:func:`_with_whole_role_tables`): its being in the file says no one chose it."""
    return key[:2] == ("fleet", "roles")


def _overrides(
    values: dict[str, Any],
    defaults: dict[str, Any],
    model: Any = None,
    *,
    keep: frozenset[Key] = frozenset(),
    at: Key = (),
) -> dict[str, Any]:
    """What of ``values`` differs from ``defaults``, table by table, and what ``keep`` names.

    A key at its default is left out, at any depth, and a table left with nothing is
    left out with it; a list is one value, compared whole. But a key at its default that
    ``keep`` names by its path (``at`` is the path to ``values``) stays: one the person set
    (:func:`save_config`, CF1). A key ``defaults`` has no
    entry for stays: a key this build does not know, or an entry the user added to a
    mapping (``[team.profiles.<role>]``, ``[explainability.targets.<name>]``), whose
    being there is itself a setting. Such an entry is kept even when empty, holding
    only what differs from its model's defaults when ``model`` (what ``values`` was
    dumped from) says which model that is; without one, as for a file's own data
    (:func:`_keep_only_what_v1_did_not_write_by_default`), it is kept whole. ``keep``
    does not reach inside such an entry: it has no system default to follow, and a field
    at its model's default there binds nothing (a version-1 file's ``env = {}``).
    """
    kept: dict[str, Any] = {}
    for key, value in values.items():
        sub = model.get(key) if isinstance(model, dict) else getattr(model, key, None)
        if key in defaults:
            default = defaults[key]
            if isinstance(value, dict) and isinstance(default, dict):
                nested = _overrides(value, default, sub, keep=keep, at=(*at, key))
                if nested:
                    kept[key] = nested
            elif value != default or (*at, key) in keep:
                kept[key] = value
        elif isinstance(value, dict) and isinstance(sub, BaseModel):
            try:
                entry_defaults = _dumped(type(sub)())
            except ValidationError:  # a model with a required field: nothing to diff against
                kept[key] = value
            else:
                kept[key] = _overrides(value, entry_defaults, sub)
        else:
            kept[key] = value
    return kept


def _with_whole_role_tables(sparse: dict[str, Any], full: dict[str, Any]) -> dict[str, Any]:
    """``sparse``, with every ``[fleet.roles.<role>]`` table of ``full`` written whole.

    A release before the layers (0.8.0 and earlier) reads the file as it stands, not over
    the defaults. Given one key of one role, it took ``fleet.roles`` to be that role
    alone: the reviewer launched there without ``--disallowedTools`` and every coder in
    the main checkout (review of #261, M2). Whole, every role reads the same in either
    build; everything else stays sparse, where an older build's own defaults apply. The
    price: a later change to a role's default reaches a saved file only through a step
    of :data:`_MIGRATIONS`, as the reviewer's did.
    """
    fleet = full.get("fleet")
    roles = fleet.get("roles") if isinstance(fleet, dict) else None
    if not isinstance(roles, dict) or not roles:
        return sparse
    # The role-less agent's table, at its default, is not written: no build before it
    # was a default reads one (each falls back to ``FleetRoleSettings()``, the same
    # shape), and written, every file a ``config set`` saved carried a role nobody set.
    plain = _plain_role()
    if roles.get(plain) == _dumped(FleetRoleSettings()):
        roles = {role: table for role, table in roles.items() if role != plain}
    roles = _without_defaults_kept_in_code(roles, sparse)
    whole = dict(sparse)
    whole["fleet"] = {**sparse.get("fleet", {}), "roles": roles}
    return whole


#: The role settings a whole table leaves out while at today's default and set by nobody: a
#: default this build changed and an older one reads in a way of its own (MS1 round 2). Written,
#: a coder's and a tester's ``board_context = "relevant"`` stayed after a rollback to 0.10.5, whose
#: narrower ``relevant`` drops what a manager tells everyone and the lines that name the agent
#: (tester-ms1, 15618). Left out, an older build reads its own default, ``all``, and this one
#: reads its own.
_DEFAULTS_KEPT_IN_CODE: frozenset[tuple[str, str]] = frozenset(
    {("coder", "board_context"), ("tester", "board_context")}
)


def _without_defaults_kept_in_code(roles: dict[str, Any], sparse: dict[str, Any]) -> dict[str, Any]:
    """``roles`` (whole tables) less each :data:`_DEFAULTS_KEPT_IN_CODE` setting at its default
    that ``sparse`` (what the person set) does not hold."""
    fleet = sparse.get("fleet")
    chosen = fleet.get("roles") if isinstance(fleet, dict) else None
    defaults = _default_fleet_roles()
    kept = dict(roles)
    for role, key in sorted(_DEFAULTS_KEPT_IN_CODE):
        table = kept.get(role)
        default = defaults.get(role)
        set_here = isinstance(chosen, dict) and key in (chosen.get(role) or {})
        if not isinstance(table, dict) or default is None or set_here:
            continue
        if table.get(key) == getattr(default, key):
            kept[role] = {name: value for name, value in table.items() if name != key}
    return kept


def _flat(values: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """``values`` as dotted keys to their leaf values: ``{"accounts.pick": "headroom", …}``."""
    flat: dict[str, Any] = {}
    for key, value in values.items():
        if isinstance(value, dict) and value:
            flat.update(_flat(value, f"{prefix}{key}."))
        else:
            flat[f"{prefix}{key}"] = value
    return flat


def defaults_a_whole_file_reader_lacks(config: AppConfig) -> list[tuple[str, Any, Any]]:
    """The settings ``config`` takes from a system default that version 1 had otherwise:
    ``(key, today's default, version 1's)`` for each, in the file's order.

    What a release that reads the file without the defaults under it (0.8.0 and earlier)
    reads differently from a file this build saved: the file says nothing of them, so
    that release applies its own default (``accounts.pick``: ``default``, not
    ``headroom``). A value the user set is in the file and reads the same in both.
    """
    today, then, ours = _flat(system_defaults()), _flat(_V1_DEFAULTS), _flat(_dumped(config))
    return [
        (key, value, then[key])
        for key, value in today.items()
        if key in then
        and then[key] != value
        and ours.get(key) == value
        # Written whole (`_with_whole_role_tables`): that release reads the file's value.
        # What the reviewer's empty `extra_args` means there is `lifecycle`'s tools warning.
        and not key.startswith("fleet.roles.")
    ]


def holds_a_setting(path: Path | None = None) -> bool:
    """Whether the file at ``path`` (default: the standard location) holds anything a reset
    would undo: a value that is not the system default, a key this build does not know, or a
    key the person set at its default (CF1: theirs, which the reset takes back to not set).

    Not whether a file is there: every save leaves one, holding at least its
    ``config_version`` and the whole role tables, and a reset of that kept a backup of
    nothing and said the user's settings were in it (review of #261, m8). So the role tables
    count only for what of them differs. A file that cannot be read holds something, and
    resetting it is the repair.
    """
    target = Path(os.path.realpath(path or paths.config_path()))
    try:
        data = _parse_toml(despite_windows_contention(target.read_bytes))
    except FileNotFoundError:
        return False
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return True
    _migrate(data)
    # [service] is not a reset's to undo (``services.settings.reset_settings`` keeps it): a
    # file that holds nothing else holds no setting a reset would undo. Nor is a decided
    # [experimental] remote (#46), which a reset keeps too; a value that is no choice is.
    data.pop("service", None)
    experimental = data.get("experimental")
    if isinstance(experimental, dict) and isinstance(experimental.get("remote"), bool):
        del experimental["remote"]
    return bool(_overrides(data, system_defaults())) or any(
        not written_whole_for_old_builds(key) for key in _held(data)
    )


def _overlay(defaults: Any, layer: Any) -> Any:
    """``layer`` laid over ``defaults``: tables merge key by key, any other value replaces.

    Key by key into a mapping too, which the models' own defaults would not do: a file
    that changes one key of ``[fleet.roles.coder]`` holds that key alone, and validated
    as it stands it would leave the coder with a plain role's defaults and the fleet with
    no other role.
    """
    if not isinstance(defaults, dict) or not isinstance(layer, dict):
        return layer
    return {**defaults, **{key: _overlay(defaults.get(key), v) for key, v in layer.items()}}


def _keep_unknown(existing: Any, dumped: Any, model: Any) -> Any:
    """``dumped``, plus any key in ``existing`` that ``model`` has no field for.

    A build whose model lacks a field discards it on load and cannot write it
    back, so a config written by a NEWER build and then saved by an OLDER one
    loses everything the older one never heard of. Measured on this machine: a
    build with a three-field ``ExplainabilitySettings`` erased ``target``,
    ``roles``, ``ship``, ``gateway_url`` and ``[explainability.targets]`` —
    exit 0, no warning, and because the tracing seam is fail-open the result is
    a green-looking machine with no tracing.

    The model stays AUTHORITATIVE for everything it knows, including absence:
    unsetting a role binding has to actually remove it, so a key the model has
    a field for is taken from ``dumped`` or not at all. Only keys with no
    corresponding field survive from the file. Recursion follows the model, so a
    field added inside an existing section is preserved too — which is the shape
    the harm actually took, all five lost keys being sub-keys of a section both
    builds knew about.

    A field whose value is a MAPPING of sub-models (``targets: dict[str,
    Target]``, ``[team.profiles.<role>]``, ``[fleet.roles.<role>]``) keeps two
    rules apart. Its keys are data, so the model owns WHICH entries exist: a
    removed target or role stays removed, and a stale entry is a stale
    deployment, not an unknown field. But every entry the model kept is still a
    model, and an unknown field INSIDE it survives like any other. The mapping
    used to be replaced wholesale, so any save from this build erased what
    other builds keep in those entries — ``[team.profiles.coder].agent`` (#113),
    ``[fleet.roles.coder].persona`` (#201) — while an unknown top-level section
    beside them survived (final review of #203, store F2). The recursion is
    #201's, so the two builds agree on it. A mapping of plain values has
    nothing to recurse into and is the model's.
    """
    if not isinstance(existing, dict) or not isinstance(dumped, dict):
        return dumped
    if isinstance(model, dict):
        return {
            key: _keep_unknown(existing.get(key), value, model.get(key))
            for key, value in dumped.items()
        }
    fields = getattr(type(model), "model_fields", None)
    if not fields:
        return dumped
    # A field is known by its file key: the alias when it has one (``[persona.import]``
    # is the field ``import_``), else its name.
    by_key = {info.alias or name: name for name, info in fields.items()}
    merged = dict(dumped)
    for key, value in existing.items():
        if key not in by_key:
            merged.setdefault(key, value)
        elif key in dumped:
            merged[key] = _keep_unknown(value, dumped[key], getattr(model, by_key[key], None))
    return merged


_READ_SNAPSHOT: ContextVar[dict[Path, AppConfig | Exception] | None] = ContextVar(
    "config_read_snapshot", default=None
)


@contextmanager
def config_snapshot() -> Iterator[None]:
    """One consistent file read for a diagnostic with multiple independent readers.

    Scoped to the operation; subsequent commands see edits and repaired files.
    Each reader gets its own model, so accidental changes cannot affect peers.
    """
    token = _READ_SNAPSHOT.set({})
    try:
        yield
    finally:
        _READ_SNAPSHOT.reset(token)


#: The byte-order marks UTF-16 opens with, little-endian first: Windows PowerShell
#: 5.1's ``>``, ``Out-File`` and ``Set-Content -Encoding Unicode`` write ``FF FE``.
_UTF16_BOMS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)


def decode_by_bom(raw: bytes, *, errors: str = "strict") -> str:
    """``raw`` decoded by the byte-order mark it opens with: UTF-16 after a UTF-16 mark, else
    UTF-8 with any UTF-8 mark dropped (:func:`_parse_toml` says why). For any text file a
    human may have saved on Windows: ``services.ngrok_tunnel`` reads ngrok's config with it.
    """
    return raw.decode("utf-16" if raw.startswith(_UTF16_BOMS) else "utf-8-sig", errors)


def _parse_toml(raw: bytes) -> dict[str, Any]:
    """The TOML document in ``raw``, decoded by the byte-order mark it opens with.

    ``tomllib`` refuses a leading U+FEFF ("Invalid statement (at line 1,
    column 1)"), so a config saved by Windows PowerShell 5.1's ``Set-Content
    -Encoding UTF8`` or Notepad's "UTF-8 with BOM" made ``load_config`` raise
    for every command, and ``save_config``'s merge read dropped the unknown
    keys it exists to keep. Decoded as ``utf-8-sig``, as ``core.credentials``
    and ``core.state_file`` read theirs; a file without a BOM reads exactly as
    before (review of the #203 store fixes, round 1).

    A file that opens with a UTF-16 mark is decoded as UTF-16. PowerShell 5.1's
    ``>`` and ``Out-File`` write that, and ``load_config`` refused it, so
    ``init --reinit`` could not see the explainability section in it, took it
    for a file with nothing to protect, and replaced it with the defaults
    without the refusal a readable one gets (review of the #203 final-review
    fixes). Read, it is protected like any other, and a save writes it back as
    UTF-8. Anything else that is not UTF-8 still raises ``UnicodeDecodeError``,
    as ``tomllib.load`` did: ``load_config`` reports it, and ``save_config``
    will not write over it unless told to discard it.
    """
    loaded: dict[str, Any] = tomllib.loads(decode_by_bom(raw))
    return loaded


_ONE_LOAD: contextvars.ContextVar[dict[Path, AppConfig] | None] = contextvars.ContextVar(
    "_ONE_LOAD", default=None
)


@contextlib.contextmanager
def one_load() -> Iterator[None]:
    """Within it, :func:`load_config` reads and parses each file once, for readers that only
    read: Welcome's probe, every two seconds, loaded config.toml once for the agent binding
    and again for the coders' folder (round 25 of #257). A load that fails is not kept.
    Never across uses."""
    token = _ONE_LOAD.set({})
    try:
        yield
    finally:
        _ONE_LOAD.reset(token)


_AS_IF: ContextVar[tuple[Path, AppConfig] | None] = ContextVar(
    "aisquare_config_as_if", default=None
)


@contextmanager
def as_if(config: AppConfig, path: Path | None = None) -> Iterator[None]:
    """Within it, :func:`load_config` of ``path`` (the standard file) reads ``config``, never the
    file: a dry run of a change through the code that reads the file. ``team bind`` asks the
    launch's own resolution of the binding it would store before it stores it, so the two
    verdicts are one by construction (#100's reopen 5, B5). Each load is a copy, as ever."""
    token = _AS_IF.set((path or paths.config_path(), config))
    try:
        yield
    finally:
        _AS_IF.reset(token)


_LAST_PARSE: tuple[Path, bytes, AppConfig] | None = None
"""The last file :func:`load_config` parsed: its path, its bytes, and what they validated to,
which no caller that may change it is handed (each gets a copy; ``copy=False`` reads it)."""


def load_config(path: Path | None = None, *, copy: bool = True) -> AppConfig:
    """Load configuration from ``path`` (default: the standard location).

    The file is laid over the system defaults (:func:`_overlay`): what it sets wins, and
    whatever it leaves out is the default. A missing file yields the defaults alone.
    Within :func:`one_load`, a file loaded already is not read again.

    Parsed again only when its bytes change (:func:`_parsed`). ``copy=False`` for a reader
    that only reads, and never changes or saves what it is handed: the kept parse itself,
    not a deep copy of it. ``capture_on()`` copied the whole model for one bool, several
    times a session start and on asq's every refresh tick (review of #259, round 19).

    :func:`one_load` keeps a copy of a ``copy=False`` load, never the kept parse: it hands
    what it keeps to every later load in its block, ``copy=True`` ones too, and a caller
    there that changed its config changed the kept parse, which every later load of the
    same bytes, in any caller, then copied (round 20).
    """
    target = path or paths.config_path()
    imagined = _AS_IF.get()
    if imagined is not None and imagined[0] == target:
        return imagined[1].model_copy(deep=True) if copy else imagined[1]
    snapshot = _READ_SNAPSHOT.get()
    if snapshot is None:
        return _load_config_file(target, copy=copy)
    if target not in snapshot:
        try:
            # Kept for the snapshot's life and handed out only as a copy (below).
            snapshot[target] = _load_config_file(target, copy=False)
        except Exception as exc:
            snapshot[target] = exc
    value = snapshot[target]
    if isinstance(value, Exception):
        import copy as copying

        raise copying.copy(value).with_traceback(None)
    return value.model_copy(deep=True)


def _load_config_file(target: Path, *, copy: bool = True) -> AppConfig:
    loaded = _ONE_LOAD.get()
    if loaded is not None and target in loaded:
        return loaded[target]
    if not target.exists():
        config = AppConfig()
    else:
        config = _parsed(target, despite_windows_contention(target.read_bytes), copy=copy)
    if loaded is not None:
        loaded[target] = config if copy else config.model_copy(deep=True)
    return config


def _parsed(target: Path, raw: bytes, *, copy: bool = True) -> AppConfig:
    """``raw``, the bytes of the config file at ``target``, as an :class:`AppConfig` the caller
    may change: a copy of the last parse when the bytes are that parse's, else parsed,
    migrated and validated, and kept. Without ``copy``, the kept parse, which the caller
    must not change.

    asq's refresh tick asked the file for ``[projects] capture``, the fleet's settings once
    per project, the roles' and the accounts' settings, and each ask read, parsed and
    validated it whole: about 250 µs for a 1.3 KB config, where reading it and copying the
    kept model is about 45 µs (review of #259, round 18). Keyed by the bytes, not by
    ``stat``: a file rewritten in place to the same size within one tick of the kernel's
    coarse clock has the same inode, size and mtime, and Remote's ``remote.json`` measured
    195 same-size rewrites of 200 sharing one
    (:meth:`aisquare.services.remote_server.Runtime.reload_if_changed`). A copy,
    because callers change what they are handed and save it. A file that will not parse
    raises, and nothing is kept: the next load reads it again.
    """
    global _LAST_PARSE
    last = _LAST_PARSE
    if last is not None and last[0] == target and last[1] == raw:
        return last[2].model_copy(deep=True) if copy else last[2]
    data = _parse_toml(raw)
    _migrate(data)
    config = AppConfig.model_validate(_overlay(system_defaults(), data))
    _LAST_PARSE = (target, raw, config.model_copy(deep=True) if copy else config)
    return config


def save_config(
    config: AppConfig,
    path: Path | None = None,
    *,
    discard_unreadable: bool = False,
    chosen: Iterable[str | Sequence[str]] = (),
    unset: Iterable[str | Sequence[str]] = (),
    keep_held: bool = True,
) -> Path:
    """Write ``config`` as TOML to ``path`` (default: the standard location).

    Parent directories are created on demand. Returns the written path.

    **Only what the user set is written**: the file is the user's layer over the defaults,
    so a value nobody set is not in it and follows the default when that changes, and a
    config at every default writes a file with nothing but its ``config_version``. Up to
    version 1 every setting was written out, and nothing could tell a user's choice from a
    default afterwards. What the user set is, each at ``config``'s value for it:

    - a value that differs from the system default (:func:`overrides`);
    - a key the file holds already (:func:`held_keys`), even at today's default: it was
      someone's choice, and pruned, it moved the next time a release changed that default
      (CF1, the owner's rule: what the person set is theirs);
    - a key ``chosen`` names (a dotted ``"ui.icons"`` or a :data:`Key`), even at today's
      default: one the person set in this save, ``config set`` of the default's own value
      among them.

    So a save of one setting writes no untouched default. A key leaves the file only when
    ``unset`` names it, whatever ``config`` holds for it (it then loads as the default):
    ``config unset``, and ctrl+z of the first change ever made to it. :func:`reset_config`
    takes every key out. A key of an entry the user added to a mapping (a role binding)
    follows that entry's own rule (:func:`_overrides`).

    ``keep_held`` off: a start over, ``init --reinit`` writing the defaults over the file.
    The keys the file holds are not kept, so only what differs from the defaults (what the
    reset carries over: the login item's choice, Remote's switch) and what ``chosen`` names
    are written, and nothing the person had set reads as theirs afterwards. Kept, each came
    back at today's default and stayed pinned there (tester of CF1). Keys this build does not
    know are still kept, as they always were.

    **A file already there that cannot be read is not written over** unless
    ``discard_unreadable`` says to: its read error is raised and the file is
    left as it was. The save keeps what the file holds that ``config`` does
    not know (:func:`_keep_unknown`), and a file it cannot read could hold
    anything, a configured explainability section included, which nothing
    would report missing afterwards. ``init --reinit --yes`` is the one caller
    that passes it: the operator asked for the defaults over whatever is
    there. Every other writer loads the file first, and ``load_config``
    raises on the same file.

    ``exclude_none`` because **TOML has no null**: ``tomli_w`` raises
    ``TypeError`` on ``None`` rather than writing anything, so an optional
    field left unset would make the whole file unwritable. Omitting the key is
    also the correct round-trip — it reloads as the model's default, which is
    the ``None`` we dropped.

    **The write is atomic and follows symlinks.** Both are properties callers
    depend on, and both were previously discovered rather than read, which is why
    they are stated here rather than only commented at the code:

    - The new content goes to a temp file beside the destination and arrives by
      ``os.replace``, so a concurrent reader sees the whole old file or the whole
      new one, never a partial document. The parent directory is flushed after
      the rename so the change survives a hard kill.
    - If ``path`` is a SYMLINK, the file it points at is written and the link is
      preserved. ``os.replace`` swaps the NAME it is given, so without resolving
      it would replace the link with a regular file — and severing a dotfiles
      link is silent in the way that costs most: the tracked file keeps its old
      contents, ``git status`` shows nothing, and the next machine sync restores
      settings that stopped being live.

    Following the link means a write needs permission on the REAL file's
    directory. When it does not have it, this raises and the error names the
    resolved path — not the link the caller passed — because otherwise a
    permission error points at a directory that is perfectly writable. Nothing
    is modified on that path: the link and the original file both survive.

    **A BROKEN link is followed too, and its missing directories are created.**
    Measured: a link at a path four levels deep that does not exist yet produces
    all four directories plus the file, exit 0, and the link then resolves. That
    is what makes a dangling link work rather than fail — but FOLLOWING A LINK
    AND CREATING WHAT IT POINTS AT ARE TWO DECISIONS, and only the first is ours
    to take from a link. Following honours intent the user stated; materialising
    a tree they never created invents it, at a location no command named and
    possibly on another filesystem — a broken link into a mounted Windows drive
    would have this function create directories there, silently.

    So a link whose target DIRECTORY is missing raises instead, naming that
    directory and the remedies. A link into a directory that EXISTS is written
    normally: after a fresh clone only the file is missing, nothing is invented,
    and that case keeps working. ``aisquare doctor`` flags a missing target, so
    the state is visible before a write meets it.

    This restriction applies ONLY when a link was followed. An ordinary first
    write still creates ``~/.rlx`` — that path never involved a pointer to
    somewhere else.

    Returns the path the CALLER asked for, not the resolved one: commands echo it
    back to an operator, and where the bytes physically land is not their concern.
    """
    target = path or paths.config_path()
    target.parent.mkdir(parents=True, exist_ok=True)

    written = Path(os.path.realpath(target))
    if written != target and not written.parent.exists():
        # A link was followed and its destination directory is not there. Create
        # it and we would be inventing a tree at a path no command named; the
        # only honest thing left is to say so. The state is already broken from
        # the user's point of view — their link does not resolve — so nothing
        # that works today stops working, which is what makes this refusal
        # affordable on a seam that must not gain failures.
        raise FileNotFoundError(
            errno.ENOENT,
            f"{target} is a symlink to {written}, but its directory "
            f"{written.parent} does not exist. Following the link is deliberate; "
            f"creating a directory tree there is not. Clone or create "
            f"{written.parent}, or repoint the link.",
            str(written.parent),
        )
    written.parent.mkdir(parents=True, exist_ok=True)

    dumped = _dumped(config)
    gone = {key_path(key) for key in unset}
    keep = {key_path(key) for key in chosen}
    if written.exists():
        # Keys this build has never heard of belong to whoever wrote them; see
        # _keep_unknown. A file this read cannot parse or decode is written over
        # only when the caller says to discard it (see the docstring). Reading
        # failed open here: a config we cannot parse is the state a reset repairs.
        # But the reset is the operator's call, and failing open made it for them.
        # A config.toml PowerShell 5.1 saved as UTF-16 was replaced by
        # `init --reinit` with no `--yes`, explainability targets and all,
        # because nothing could read the section that would have refused it
        # (review of the #203 final-review fixes). `init` now refuses that reset
        # without `--yes`, and passes `discard_unreadable` with it.
        #
        # THROUGH THE RETRY, like the rename in `write_replacing` below and
        # `load_config` above. A `PermissionError` IS an `OSError`, so under the
        # NTFS contention this module measures, the fail-open silently skipped
        # the unknown-key preservation — and `_keep_unknown`'s own docstring says
        # what that costs: "exit 0, no warning, and because the tracing seam is
        # fail-open the result is a green-looking machine with no tracing".
        # A file that is busy for 40 microseconds is not one we cannot read.
        try:
            raw = despite_windows_contention(written.read_bytes)
            existing = _parse_toml(raw)
        except FileNotFoundError:
            pass  # gone since `exists()`: nothing is left to keep
        except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
            if not discard_unreadable:
                raise
        else:
            dumped = _keep_unknown(existing, dumped, config)
            for name in RETIRED_SECTIONS:
                dumped.pop(name, None)
            # What the person set, as a load reads it: after the steps, so a version-1
            # file's values at version 1's defaults are no one's choice (unchanged).
            if keep_held:
                held = _parse_toml(raw)
                _migrate(held)
                keep |= _held(held)
    # Kept in full until here: _keep_unknown follows the model into every section, and
    # a section at its defaults may still hold keys this build does not know.
    sparse = _overrides(dumped, system_defaults(), config, keep=frozenset(keep - gone))
    for key in gone:
        _unset_key(sparse, key)
    dumped = _with_whole_role_tables(sparse, dumped)
    # What this writes is this build's, at the version every step has reached (_migrate).
    payload = tomli_w.dumps(_versioned(dumped))

    # Written BESIDE the target and renamed over it, never into the target
    # itself — ``core.atomic.write_replacing``, the durable-replace recipe this
    # function first wrote down and measured: a sibling temp (``os.replace`` is
    # only atomic within one filesystem; a name under /tmp would reintroduce a
    # copy step), fsynced so a crash cannot publish a file whose contents never
    # reached the disk, renamed over the target, then the parent directory
    # synced so the rename itself is durable (fail-open; +2.15 ms median per
    # write on a native disk, affordable because every call site is a typed
    # operator command and none is on the launch, session or heartbeat path).
    # A concurrent reader sees either the whole old file or the whole new one —
    # and the QUIETEST caller is the one a torn write hurt: ``cli/launch.py``
    # treats an unreadable config as "launching untraced" by design. The temp
    # is removed on any failure rather than left next to the file an operator
    # reads. POSIX rename semantics hold because ~/.rlx is a native disk;
    # on a DrvFs /mnt/c or \\wsl.localhost path the guarantee softens, and
    # nothing in this code can tell which kind of path it is on. On NTFS the
    # rename is refused while another process has the config open, even only
    # to read it; ``write_replacing`` retries it through
    # ``paths.despite_windows_contention``, so every file written with that
    # recipe gets the retry, not only this one.
    try:
        # keep_mode: a config the operator tightened to 0600 stays 0600 — the
        # rewrite used to reset it to the umask default. But not a mode its owner
        # cannot read (_a_mode_to_keep).
        write_replacing(written, payload, keep_mode=_a_mode_to_keep(written))
    except OSError as exc:
        if written == target:
            raise
        # A symlink was followed, so the path that failed is NOT the one the
        # caller passed. Unqualified, the operator reads "permission denied" and
        # goes looking at a directory that is perfectly writable — we would have
        # swapped a silent sever for a confusing error and lost either way. The
        # class and errno are preserved so callers matching on either still work.
        detail = (
            f"{exc.strerror or exc} — {target} is a symlink, so the config is "
            f"written through it and this needs write permission on "
            f"{written.parent}, not on the link"
        )
        try:
            raise type(exc)(exc.errno, detail, str(written)) from exc
        except TypeError:  # an OSError subclass with an unusual signature
            raise OSError(exc.errno, detail, str(written)) from exc
    return target


def _a_mode_to_keep(written: Path) -> bool:
    """Whether a rewrite of ``written`` keeps its mode: not one its owner cannot read, which
    only ``init --reinit --yes`` writes over (``discard_unreadable``). Kept, the defaults it
    wrote over a ``chmod 000`` file were as unreadable as that file, so whatever reads them
    next, the login item's choice among them, still could not; and once the mode was fixed, a
    login item the person had taken away was added back (tester of #33, round 4, KEPT-1).
    Written as a new file is, at the umask's mode, they can be read."""
    try:
        return bool(os.stat(written).st_mode & stat.S_IRUSR)
    except OSError:
        return True  # gone since: nothing to keep, and write_replacing knows


#: The UTC stamp a reset's backup is named with: ``config.toml.bak-20261014T031700Z``, the
#: shape ``accounts remove`` names a retired slot with.
_BACKUP_STAMP = "%Y%m%dT%H%M%SZ"


def reset_config(path: Path | None = None, *, by_an_agent: bool = False) -> Path | None:
    """Every setting back to its system default: returns where the user's file went, or ``None``.

    The file at ``path`` (default: the standard location) moves aside to
    ``config.toml.bak-<UTC stamp>`` beside it — a ``-2``, ``-3`` after the stamp when
    that name is taken — and nothing takes its place, so everything loads as the system
    default (:func:`load_config`). Moving it back undoes the reset. Nothing to reset — no
    file, or one that holds no setting (:func:`holds_a_setting`), such as a reset or a
    save of the defaults leaves — returns ``None`` and moves nothing. One that no longer
    parses is reset like any other.

    Through a symlink the file it points at is copied aside and emptied, never the link
    moved: moved, the next save would put a regular file where it was, the severed
    dotfiles link :func:`save_config` takes care never to make.

    But ``[service]``, which the reset leaves in place (:func:`_kept_by_a_reset`): the
    person's choice about the rlx service's login item, not a setting of rlx's. Forgotten,
    the next ``rlx init`` would add back an item they had turned off (the manager's decision
    on #33). And ``[experimental] remote`` once decided, for the same reason: undecided again,
    a home where Remote was set up would read as on, an off undone behind the person's back
    (#46). And, ``by_an_agent``, what is the person's alone, as the file holds it: a reset run
    from a fleet agent's environment leaves ``[power_saver]`` (PS1), ``[agents.one_model]`` (UM1)
    and what the person calls their roles (``[ui] names``, NT1) alone, as ``rlx power-saver`` and
    ``config set`` refuse them there. The new file holds those and ``config_version`` alone.
    """
    target = path or paths.config_path()
    written = Path(os.path.realpath(target))
    if not written.is_file() or not holds_a_setting(target):
        return None
    kept = _kept_by_a_reset(written, by_an_agent=by_an_agent)
    stamp = datetime.now(UTC).strftime(_BACKUP_STAMP)
    backup = target.with_name(f"{target.name}.bak-{stamp}")
    counter = 1
    while backup.exists() or backup.is_symlink():
        counter += 1
        backup = target.with_name(f"{target.name}.bak-{stamp}-{counter}")
    if written == target:
        despite_windows_contention(lambda: os.replace(target, backup))
    else:
        # copy2: the mode too, so a config tightened to 0600 is not copied out readable.
        despite_windows_contention(lambda: shutil.copy2(written, backup))
        write_replacing(written, "", keep_mode=True)
    if kept is not None:
        body = tomli_w.dumps(kept.model_dump(mode="json", exclude_none=True))
        write_replacing(written, body, keep_mode=True)
        with contextlib.suppress(OSError):  # the mode the user's file had, 0600 kept 0600
            written.chmod(stat.S_IMODE(backup.stat().st_mode))
    return backup


class _KeptExperimental(BaseModel):
    """What a reset leaves of ``[experimental]``: Remote's switch, once decided (#46)."""

    remote: bool


class _KeptByAReset(BaseModel):
    """What a reset leaves in ``config.toml``: its version, ``[service]``,
    ``[experimental] remote`` and, from an agent's environment, ``[power_saver]`` and
    ``[agents.one_model]`` and :data:`OWNERS_NAMES`, each only when the file held it."""

    config_version: int = CONFIG_VERSION
    service: ServiceSettings | None = None
    experimental: _KeptExperimental | None = None
    power_saver: dict[str, Any] | None = None
    agents: dict[str, Any] | None = None
    ui: dict[str, Any] | None = None


OWNERS_NAMES: Final = ("names", "own_names")
"""``[ui]``'s keys of what the person calls their roles (NT1): theirs alone to set, as other agents
read them as their person's words."""


def _kept_by_a_reset(written: Path, *, by_an_agent: bool = False) -> _KeptByAReset | None:
    """What of the file at ``written`` a reset leaves in place: its ``[service]`` table's
    ``start_at_login`` and its ``[experimental] remote``, when it holds them, read from its
    text when the file does not parse (:func:`salvaged_start_at_login`,
    :func:`salvaged_remote`): the reset rlx recommends for a broken file must not lose an off
    (tester of #33, round 2). ``by_an_agent``, its ``[power_saver]`` and ``[agents.one_model]``
    tables and its :data:`OWNERS_NAMES` as it holds them, when it parses (one that does not reads
    as both off, and plain names, already). ``None`` when it holds none of them."""
    try:
        raw = despite_windows_contention(written.read_bytes)
    except OSError:
        return None
    saver: dict[str, Any] | None = None
    one_model: dict[str, Any] | None = None
    names: dict[str, Any] = {}
    try:
        data = _parse_toml(raw)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        login, remote = salvaged_start_at_login(raw), salvaged_remote(raw)
    else:
        login = _a_choice(data, "service", "start_at_login")
        remote = _a_choice(data, "experimental", "remote")
        table = data.get("power_saver")
        if by_an_agent and isinstance(table, dict) and table:
            saver = table
        agents = data.get("agents")
        shared = agents.get("one_model") if isinstance(agents, dict) else None
        if by_an_agent and isinstance(shared, dict) and shared:
            one_model = {"one_model": shared}
        shown = data.get("ui")
        if by_an_agent and isinstance(shown, dict):
            names = {key: shown[key] for key in OWNERS_NAMES if key in shown}
    kept = (login, remote, saver, one_model, names or None)
    if all(one is None for one in kept):
        return None
    return _KeptByAReset(
        service=None if login is None else ServiceSettings(start_at_login=login),
        experimental=None if remote is None else _KeptExperimental(remote=remote),
        power_saver=saver,
        agents=one_model,
        ui=names or None,
    )


def _a_choice(data: dict[str, Any], table: str, key: str) -> bool | None:
    """``[table] key`` of a parsed file when it is a ``true`` or ``false``, else ``None``."""
    section = data.get(table)
    if not isinstance(section, dict) or not isinstance(section.get(key), bool):
        return None
    return bool(section[key])


_SERVICE_TABLE = re.compile(r"^\s*\[\s*service\s*\]\s*(?:#.*)?$")
_EXPERIMENTAL_TABLE = re.compile(r"^\s*\[\s*experimental\s*\]\s*(?:#.*)?$")
_A_TABLE = re.compile(r"^\s*\[")
_START_AT_LOGIN = re.compile(r"^\s*start_at_login\s*=\s*(true|false)\s*(?:#.*)?$")
_REMOTE = re.compile(r"^\s*remote\s*=\s*(true|false)\s*(?:#.*)?$")


def salvaged_start_at_login(raw: bytes) -> bool | None:
    """``[service] start_at_login`` read line by line from a ``config.toml`` that does not parse
    as a whole (a syntax error elsewhere, bytes that are not UTF-8): ``None`` when it holds no
    such line. What a reset or ``init --reinit --yes`` of a broken file carries over."""
    return _salvaged(raw, _SERVICE_TABLE, _START_AT_LOGIN)


def salvaged_remote(raw: bytes) -> bool | None:
    """``[experimental] remote`` read as :func:`salvaged_start_at_login` reads its line (#46)."""
    return _salvaged(raw, _EXPERIMENTAL_TABLE, _REMOTE)


def _salvaged(raw: bytes, table: re.Pattern[str], key: re.Pattern[str]) -> bool | None:
    """The ``true`` or ``false`` of the first line matching ``key`` under the table header
    matching ``table``, read line by line; ``None`` when there is none."""
    inside = False
    for line in raw.decode("utf-8", errors="replace").splitlines():
        if table.match(line):
            inside = True
        elif _A_TABLE.match(line):
            inside = False
        elif inside and (found := key.match(line)):
            return found.group(1) == "true"
    return None
