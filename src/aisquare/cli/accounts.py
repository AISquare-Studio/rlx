"""``aisquare accounts`` — the Claude Code and Codex accounts this CLI manages.

Thin over :mod:`aisquare.services.claude_accounts`: parse, call, render. The
commands that report (``list``, ``usage``, ``remove``) honour ``--json``; the
two that hand the terminal to Claude Code (``add``, ``run``) refuse it, because
from that moment stdout is Claude Code's and no single JSON object could be
promised on it.

``run`` is what the c1/c2/c3 shell aliases were: ``aisquare accounts run 2``
replaces this process with ``claude`` on slot 2, extra arguments forwarded.
The fleet UI's sign-in window runs exactly this command, so the environment an
account launches with is decided in one place (``services.claude_accounts.
session_env``).

Codex accounts are slots on the same ladder (``core.claude_accounts``): ``add
--agent codex`` makes one and runs ``codex login`` in it, ``run <slot>`` starts
``codex`` there, and every other command takes a Codex slot as it takes a
Claude one. The defaults are per agent; ``--agent`` names whose a bare
``default --clear`` clears.
"""

from __future__ import annotations

import json
import os
import re
import sys
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal, NoReturn

import typer
from rich.table import Table
from rich.text import Text
from typer.core import TyperCommand, TyperOption

from aisquare.cli.common import expected_config_write_errors, fail, format_reset
from aisquare.cli.fleet import not_interactive_reason
from aisquare.cli.native_args import PassthroughCommand
from aisquare.core import claude_accounts as core
from aisquare.core import claude_sharing, experimental, kimi_accounts
from aisquare.core import program as prog
from aisquare.core.agent_adapters import (
    adapters,
    claude_ergo,
    claude_kimi,
    claude_provided,
    claude_provider,
    default_adapter,
    get_adapter,
    registered,
    requested_adapter,
    stage_mark_of,
)
from aisquare.core.agent_adapters.types import AgentAdapter, held_secrets, stage_mark
from aisquare.core.console import stderr_console, stdout_console
from aisquare.core.spawn import LAUNCH_PID_ENV
from aisquare.core.state import get_state
from aisquare.models import (
    MONTH_WINDOW,
    AccountsOverview,
    ClaudeAccount,
    ClaudeAccountStatus,
    ClaudeIdentity,
    ClaudeUsage,
    ProjectInfo,
)
from aisquare.services import account_provider, project_trust
from aisquare.services import agents as agents_service
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet as fleet_service
from aisquare.services import settings as settings_service


class _Add(TyperCommand):
    """``rlx accounts add``: its help has ``--provider``, and the agent it is for under
    ``--agent``, only while an agent is on whose accounts sign in more than one way
    (``AgentAccounts.sign_ins``), installed or not. Asked as the help is drawn, never at import
    (``test_what_is_drawn_at_import_asks_no_switch``); the option works when given."""

    def format_help(self, ctx: Any, formatter: Any) -> None:
        several = [each for each in adapters() if each.accounts and each.accounts.sign_ins]
        for param in self.params:
            if param.name == "provider" and isinstance(param, TyperOption):
                param.hidden = not several
            elif param.name == "agent" and isinstance(param, TyperOption):
                param.help = whose_account_help(*several)
        super().format_help(ctx, formatter)


app = typer.Typer(
    help="Claude Code, Codex and Kimi Code accounts rlx manages: list, add, remove, run, usage, "
    "default, alias, order, move, disable, enable, trust, settings.",
    no_args_is_help=False,
    invoke_without_command=True,
)

SlotRef = Annotated[
    str, typer.Argument(help="Slot number, alias, or the email the slot is signed in as.")
]
#: A command that takes a slot reads ``-2`` as one: an agent registered after Claude Code and
#: Codex has a negative plain slot (``core.slot_number``), which click took for an option.
SLOT_ARGS: dict[str, Any] = {"ignore_unknown_options": True}
ProjectOpt = Annotated[
    str | None,
    typer.Option(
        "--project",
        "-P",
        help="Act on a PROJECT's default instead of the machine's: a codename, name or id "
        "prefix, or `.` for the project of the current directory.",
        metavar="PROJECT",
    ),
]


def whose_account_help(*also: AgentAdapter) -> str:
    """``--agent``'s help: the default agent, then every other agent with account slots, by
    their ids, a beta one's with its mark (``types.stage_mark``): ``Whose account:
    claude-code (the default), codex or kimi.`` Not one that ships behind a switch
    (``core.has_a_switch``: opencode): it is offered where it is here, on ``aisquare accounts``'
    last line (:func:`_other_agents_choice`), and a help is drawn before anything is looked at.
    ``--agent`` takes it all the same.

    Drawn as this module is imported, so from the agents this build has (``registered``),
    never the ones offered (``adapters``): that walk asks an experimental agent's switch,
    which reads the config, and an import reads no file of a home. ``also`` are the ones behind a
    switch to name where the switches have been asked (:class:`_Add`)."""
    first = default_adapter()
    named = [f"{first.id}{stage_mark(first)} (the default)"]
    named += [
        f"{each.id}{stage_mark(each)}"
        for each in registered()
        if each in also
        or (each.accounts is not None and each is not first and not core.has_a_switch(each.id))
    ]
    return f"Whose account: {' or '.join(filter(None, (', '.join(named[:-1]), named[-1])))}."


def _other_agents_choice(overview: AccountsOverview | None = None) -> str:
    """`` [--agent codex]``: the other agents with account slots ``accounts add`` takes,
    a beta one's with its mark (``types.stage_mark``); ``""`` with none. One that ships behind a
    switch (``core.has_a_switch``: opencode) only where ``overview`` lists its install, which it
    does where the agent is installed or has a slot (decision 103), or is ticked in Settings
    (``core.agents_to_add``)."""
    first = default_adapter()
    offered = overview.installs if overview is not None else {}
    others = [
        f"{each.id}{stage_mark(each)}"
        for each in adapters()
        if each.accounts is not None
        and each is not first
        and (not core.has_a_switch(each.id) or each.id in offered)
    ]
    return f" [--agent {' | '.join(others)}]" if others else ""


AgentOpt = Annotated[
    str | None,
    typer.Option(
        "--agent",
        help=whose_account_help(),
        metavar="AGENT",
    ),
]
RoleOpt = Annotated[
    str | None,
    typer.Option(
        "--role",
        help="Act on a ROLE's binding instead of the machine default (what "
        "`rlx team bind <role> --account` writes).",
        metavar="ROLE",
    ),
]

BrowserOpt = Annotated[
    bool,
    typer.Option(
        "--browser",
        help="Codex: sign in with the browser (`codex login`), not a device code, for a "
        "ChatGPT login that does not allow device codes.",
    ),
]


def staged_kind(row: claude_provider.Provider) -> str:
    """``Amazon Ergo (beta)``: a kind of account on another provider's key as its option's help
    opens, by its name and its stage's mark (``types.stage_mark``), as the app's add menu
    names it."""
    return row.label + row.stage_mark


KimiOpt = Annotated[
    bool,
    typer.Option(
        "--kimi",
        help="With --slot: replace the key of an account that runs Claude Code on a Kimi key. "
        "Asks for the new Kimi Code Console key (hidden) and checks it with Kimi first. For a "
        "new account use --agent kimi.",
    ),
]
ErgoOpt = Annotated[
    bool,
    typer.Option(
        "--ergo",
        help=f"{staged_kind(claude_provider.ERGO_ROW)}: a Claude Code account on Amazon Ergo, "
        "billed to your AWS account. Asks for an Amazon Bedrock API key (hidden; long-term, "
        "from the Bedrock console), checks it with Bedrock, and makes a slot whose Claude Code "
        "runs on Ergo through rlx's own local Bedrock bridge. Again later: replaces that "
        "slot's key in place. "
        f"{claude_ergo.KEY_ADVICE}",
    ),
]
KeyFileOpt = Annotated[
    Path | None,
    typer.Option(
        "--key-file",
        help="--kimi, --ergo: read the key from this file (`-`: from stdin) instead of asking.",
        metavar="PATH",
    ),
]
RegionOpt = Annotated[
    str | None,
    typer.Option(
        "--region",
        help="--agent kimi, and --kimi: global (kimi.ai) or china (kimi.com); --kimi tries both "
        "when not given. --ergo: the AWS Region the Bedrock key was made in (default us-west-2).",
        metavar="REGION",
    ),
]
ProviderOpt = Annotated[
    str | None,
    typer.Option(
        "--provider",
        help="opencode: sign in with a key of this provider (anthropic, openai, opencode-go, …) "
        "and not with an OpenCode account. opencode asks for the key itself.",
        metavar="NAME",
    ),
]
KimiModelOpt = Annotated[
    str | None,
    typer.Option(
        "--model",
        help="--kimi: the model the slot pins from now on: k3.1-pro (256K context) or "
        "k3.1-pro[1m] (1M context, Pro plans and up). --ergo: its inference profile, global "
        "(any commercial Region, the default) or us (US Regions only, 10% more).",
        metavar="MODEL",
    ),
]
KimiSlotOpt = Annotated[
    str | None,
    typer.Option(
        "--slot",
        help="--kimi, --ergo: the account whose key (and region or model) to replace in place.",
        metavar="SLOT",
    ),
]
KimiNewOpt = Annotated[
    bool,
    typer.Option("--new", help="--ergo: add another such account beside the one there is."),
]

BROWSER_STEPS = "finish the sign-in in the browser it opens"
"""What ``accounts add --browser`` asks of the human: the agent's browser sign-in
(``AgentAccounts.browser_sign_in_args``) opens a browser on this machine."""

_DASH = "—"


@app.callback(invoke_without_command=True)
def _group(ctx: typer.Context) -> None:
    """Claude Code, Codex and Kimi Code accounts rlx manages: list, add, remove, run, usage.

    Bare ``rlx accounts`` lists them, offline. Slot 1 is the plain
    ``claude`` of this machine and slot 0 the plain ``codex``; every other slot
    is a directory rlx created with ``add`` and launches with ``run`` (or
    ``rlx launch --account``), numbered on one ladder across the agents.
    """
    if ctx.invoked_subcommand is None:
        list_(usage=False)


def _resolve(ref: str) -> ClaudeAccount:
    try:
        return accounts_service.resolve(ref)
    except accounts_service.AmbiguousAccount as exc:
        # Under --json too, the refusal names both and how to name one (#100's reopen, E).
        fail(str(exc), error="ambiguous_account", ref=ref, detail=str(exc))
    except accounts_service.NoSuchAccount as exc:
        fail(str(exc), error="unknown_account", ref=ref)


def _signed_in_as(described: ClaudeAccountStatus, landed: ClaudeIdentity) -> str:
    """Who an added slot signed in as: who the login landed as, or for an agent whose login
    names nobody, who its profile, asked as the sign-in completed, says (Kimi Code's ``/me``,
    ``AgentAccounts.profile``)."""
    if core.kind(described.account.agent).profile is not None and described.identity is not None:
        return described.identity.email
    return landed.email


def _fail_not_installed(exc: Exception, agent: str = core.AGENT) -> NoReturn:
    """Refused with the agent's install command; Claude Code's error says ``claude`` as it
    always did (``AgentAccounts.legacy_slots``)."""
    accounts = core.kind(agent)
    if isinstance(exc, accounts_service.AgentTooOld):
        fail(str(exc), error="agent_too_old")
    error = "claude_not_installed" if accounts.legacy_slots else "agent_not_installed"
    fail(str(exc), error=error, hint=accounts.install_command)


def _agent(raw: str | None) -> str:
    """``--agent``'s value as an adapter id with account slots (``claude-code`` unless given)."""
    if raw is None:
        return core.AGENT
    try:
        requested_adapter(raw)
    except experimental.ExperimentalAgentOff as exc:
        fail(str(exc), error="usage", ref=raw, hint=str(exc))
    except ValueError:
        pass  # a name no adapter has: refused below, with the agents that have accounts
    agents = core.account_agents()
    if raw not in agents:
        fail(
            f"no accounts for agent {raw!r} — choose {', '.join(agents)}",
            error="usage",
            ref=raw,
        )
    return raw


def _usage_age(usage: ClaudeUsage, *, now: datetime | None = None) -> str:
    """`` · as of 3h ago`` for a reading a session recorded (Codex's), ``""`` when recent."""
    return core.format_age(usage.fetched_at, now=now)


def _percent(value: float | None) -> str:
    return _DASH if value is None else f"{value:.0f}%"


def _usage_cells(usage: ClaudeUsage | None, *, now: datetime | None = None) -> tuple[str, str, str]:
    """``(session used, week used, month used)`` as the table shows them; the reason when there
    is nothing, with what to do about it (``explain_usage``: the fix the Accounts page shows on
    hover). A plan with a week alone (``ClaudeUsage.weekly_only``) reads ``no 5h limit`` in its
    session cell (``NO_SESSION_LIMIT``); a window the plan does not have reads ``—`` (a Kimi
    Code plan's week, every other plan's month: #106). The month cell is shown only where the
    table has a month column (``month_column``).

    The columns say USED in their headers: a bare ``40%`` read as the room left
    to an agent on a fresh install, which then rationed a nearly empty account.

    The reset is ``format_reset``'s string — a distance and a clock time, the
    date when it is not today — shared with the Accounts page so the two
    cannot drift again (#152). ``now`` is for tests; the table reads the clock.
    """
    if usage is None:
        return _DASH, _DASH, _DASH
    if not usage.available:
        return accounts_service.explain_usage(usage), "", ""
    if usage.spend is not None:  # pay per token (an Ergo slot): its dollars, no windows
        mark = "" if usage.spend.counted else " (estimate)"
        return f"{usage.spend.today_said}{mark}", _DASH, f"{usage.spend.month_said}{mark}"
    session = (
        accounts_service.NO_SESSION_LIMIT
        if usage.weekly_only
        else _window_cell(usage.session_percent, usage.session_resets_at, now=now)
    )
    week = _window_cell(usage.week_percent, usage.week_resets_at, now=now)
    # The per-family weeks (#277), each with its own reset: they bind that family alone.
    # One whose reset has passed says so, as a reset session or week does: its figure is
    # for a window that is over, never 'resets now' (tester's pass on #401, (b)). A cached
    # or kept reading has already dropped that figure and kept the reset time
    # (_with_family_weeks, _without_reset_windows), so a family is read from either map:
    # looped over the figures alone, it vanished (TUI-401b (b) at e28697f1, REVIEW-401 n6).
    moment = now or accounts_service._now()
    passed = {f for f, when in usage.family_week_resets_at.items() if when <= moment}
    for family in sorted(set(usage.family_week_percent) | passed):
        resets = usage.family_week_resets_at.get(family)
        if family in passed and resets is not None:
            week += f" · {family} reset {accounts_service.describe_age(resets, now=moment)}"
            continue
        week += f" · {family} {_percent(usage.family_week_percent[family])}"
        if resets is not None:
            week += f" resets {format_reset(resets, now=moment)}"
    month = usage.window(MONTH_WINDOW)
    shown_month = (
        _DASH if month is None else _window_cell(month.used_percent, month.resets_at, now=now)
    )
    return session, week, shown_month


def _windows_cell(usage: ClaudeUsage | None, *, now: datetime | None = None) -> str | None:
    """Each window of a reading whose windows are called otherwise than session and week
    (``ClaudeUsage.own_windows``: an agent of daily per-model quotas), one a line, as the
    session and week cells read: ``gemini-2.5-pro daily 70% · resets … · limits`` for the
    one that limits (``ClaudeUsage.limiting``, the figure the sidebar shows). ``None`` for a
    reading the two columns show whole."""
    if usage is None or not usage.available or not usage.own_windows:
        return None
    limiting = usage.limiting
    lines = []
    for window in usage.own_windows:
        line = f"{window.name} {_percent(window.used_percent)}"
        if window.resets_at is not None:
            line += f" · resets {format_reset(window.resets_at, now=now)}"
        lines.append(line + (" · limits" if window == limiting else ""))
    return "\n".join(lines)


def _window_cell(percent: float | None, resets_at: datetime | None, *, now: datetime | None) -> str:
    """``40% · resets in 3h 10m (18:00)`` — or ``reset 1h ago`` for a kept reading's window
    that has reset since (its figure emptied: the window it described is over; review of
    #408, MAJ-1), never the old figure with ``resets now``."""
    moment = now or accounts_service._now()
    if percent is None and resets_at is not None and resets_at <= moment:
        return f"reset {accounts_service.describe_age(resets_at, now=moment)}"
    cell = _percent(percent)
    if resets_at is not None:
        cell += f" · resets {format_reset(resets_at, now=moment)}"
    return cell


def _short(path: object) -> str:
    text = str(path)
    home = str(core._home())
    return "~" + text[len(home) :] if home and text.startswith(home) else text


def _overview_json(overview: AccountsOverview) -> str:
    """The overview as JSON; an account out of automatic selection carries the command that
    opts it in, as the table's line says it (R1 S10): a provider-backed slot's beside its
    ``provider``'s facts (``provider.enable``), any other's as the row's own ``enable``."""
    data = overview.model_dump(mode="json")
    for row, ref in zip(data["accounts"], _held_out_refs(overview), strict=True):
        if ref is not None:
            (row.get("provider") or row)["enable"] = prog.words("accounts", "enable", ref)
    return json.dumps(data)


def _held_out(status: ClaudeAccountStatus) -> bool:
    """Whether no automatic pick takes the row's account until its owner enables it: a slot on
    another provider's key, by what its ``provider`` says; a Kimi Code one, by its marker
    (``core.auto_selectable``)."""
    if status.provider is not None:
        return not status.provider.automatic
    return not core.auto_selectable(status.account)


def _held_out_refs(overview: AccountsOverview) -> list[str | None]:
    """Per row, how a command names an account that is held out (:func:`_held_out`): its number,
    or ``claude-code:8`` where another agent holds 8, as the table does; ``None`` for every
    other."""
    listed = [status.account for status in overview.accounts]
    return [
        core.ref_among(status.account, listed) if _held_out(status) else None
        for status in overview.accounts
    ]


def _held_out_line(status: ClaudeAccountStatus, ref: str) -> str:
    """What the list says under its table of an account no automatic pick takes, and how to
    enable it: of one an earlier rlx enabled, whose agent's switch was off at the update
    (``core.enabled_before``), why it waits again."""
    agent = status.account.agent
    enable = prog.words("accounts", "enable", ref)
    if core.enabled_before(status.account):
        name = core.agent_label(agent)
        return (
            f"{status.label} on {name} is not enabled: it was in an earlier rlx, whose switch "
            f"for {name} is not on in your config. To let rlx pick it by itself: {enable}; "
            f"--account {ref} uses it now"
        )
    # The kind as every other place names it, a beta one's mark on it.
    kind = status.provider.shown if status.provider else core.agent_label(agent)
    mark = "" if status.provider else stage_mark_of(agent)
    return (
        f"{status.label} on {kind}{mark} is out of automatic selection until you opt it in: "
        f"{enable}; --account {ref}, a role binding or a default use it now"
    )


def _emit_overview(overview: AccountsOverview, *, with_usage: bool) -> None:
    console = stdout_console()
    claude = overview.claude
    # An agent that is not installed is said in the terminal's own ink, with no mark: a fact
    # to read, not an alarm (#6762's AC5). Codex's line is there only once Codex is used.
    if not claude.installed:
        console.print(
            "Claude Code is not installed — install it: "
            f"{core.INSTALL_COMMAND}  (or: {core.INSTALL_ALTERNATIVE})",
            markup=False,
            highlight=False,
        )
    else:
        version = f" {claude.version}" if claude.version else ""
        console.print(Text.assemble(("✓ ", "green"), f"Claude Code{version} · {claude.binary}"))
    # Another agent's line once it is installed or has a slot: a machine without
    # Codex reads exactly as it did.
    agents = {status.account.agent for status in overview.accounts}
    for agent, found in overview.installs.items():
        if core.kind(agent).legacy_slots or not (found.installed or agent in agents):
            continue
        name = core.agent_label(agent) + stage_mark_of(agent)
        if found.installed:
            version = f" {found.version}" if found.version else ""
            console.print(Text.assemble(("✓ ", "green"), f"{name}{version} · {found.binary}"))
        else:
            console.print(
                f"{name} is not installed — install it: {core.kind(agent).install_command}",
                markup=False,
                highlight=False,
            )
    several = len(agents) > 1
    listed = [status.account for status in overview.accounts]
    table = Table(box=None, pad_edge=False, show_edge=False, header_style="bold")
    # Rows arrive in PRIORITY order (services.claude_accounts.list_accounts), so
    # the table reads top-down as "the order the fleet would try them": the first
    # enabled, signed-in row is the machine default, and needs no mark of its own.
    _add_slot_column(table, listed)
    for column in (*(["agent"] if several else []), "label", "signed in as"):
        table.add_column(column)
    for column in ("plan", "hooks"):
        table.add_column(column)
    # An agent's windows of other names have a column of their own, there only when one has.
    windowed = with_usage and any(
        _windows_cell(status.usage) is not None for status in overview.accounts
    )
    months = with_usage and accounts_service.month_column(overview.accounts)
    if with_usage:
        table.add_column("session used")
        table.add_column("week used")
    if months:
        table.add_column("month used")
    if windowed:
        table.add_column("windows used")
    table.add_column("directory", overflow="fold")
    for status in overview.accounts:
        who = Text(status.identity.email) if status.identity else Text("not signed in", style="dim")
        if status.identity and not status.signed_in:
            who = Text(f"{status.identity.email} (token missing)", style="yellow")
        provider = status.provider
        if provider is not None:  # a provider-backed slot: where it runs, where an email
            # would be, and its model, which the plan cell said before it said the tier (#106);
            # the kind by the name the pickers give it, a beta kind's mark after it, dim
            # (0.10.5): Claude Code on Kimi (beta), never Kimi (beta)
            who = Text(provider.label)
            who.append(provider.stage_mark, style="dim")
            who.append(f" · {provider.region} · {provider.model}")
            if not status.signed_in:
                # Why, in its usage's and doctor's words: a file there may hold no one key.
                reason = accounts_service.no_key_reason(status.account)
                who.append(f" ({reason})", style="yellow")
        label = Text(status.label)
        if status.account.disabled:
            label.append(" (disabled)", style="dim")
        elif _held_out(status):
            label.append(" (auto off)", style="dim")
        cells: list[Text | str] = [
            # `codex:5` where two agents' accounts hold 5, as every command names it (#100's
            # reopen 2); a number of one account's reads as it always did.
            core.ref_among(status.account, listed),
            *(
                [core.agent_label(status.account.agent) + stage_mark_of(status.account.agent)]
                if several
                else []
            ),
            label,
            who,
            # A provider-backed slot's plan is its membership's tier (Kimi), or pay per token
            # (Ergo), as every row's is its plan (``claude_provided.plan_label``); its model
            # is beside its region. A Kimi Code CLI login's is its tier on the workspace it is
            # on (#5): `Ultra · Acme`.
            _plan_cell(status),
            Text("✓", style="green") if status.hooks_installed else Text("✗", style="red"),
        ]
        if with_usage:
            session, week, month = _usage_cells(status.usage)
            windows = _windows_cell(status.usage)
            if status.usage is not None and status.usage.available:
                age = (
                    ""
                    if core.kind(status.account.agent).network_usage
                    else _usage_age(status.usage)
                )
                if windows is None:
                    week += age
                else:
                    windows += age
            cells.extend((session, week))
            if months:
                cells.append(month)
            if windowed:
                cells.append(windows or "")
        cells.append(Text(_short(status.account.config_dir), style="dim"))
        table.add_row(*cells)
    console.print(table)
    for status in overview.accounts:
        if status.detail:
            console.print(f"{status.label}: {status.detail}", markup=False, style="yellow")
    for status in overview.accounts:
        if status.refused is not None:
            console.print(_refused_line(status), markup=False, style="yellow")
    for status, ref in zip(overview.accounts, _held_out_refs(overview), strict=True):
        if ref is not None:
            console.print(_held_out_line(status, ref), markup=False, style="dim")
    console.print(
        Text(
            f"add one: {prog.word()} accounts add{_other_agents_choice(overview)} · open one: "
            f"{prog.word()} "
            "accounts run <slot> · the Accounts page in rlx does both",
            style="dim",
        )
    )


def _plan_cell(status: ClaudeAccountStatus) -> str:
    """The plan column: the plan, and the workspace a Kimi Code CLI login is on beside it."""
    if status.workspace is None:
        return status.subscription or _DASH
    return f"{status.subscription or _DASH} · {status.workspace}"


def _refused_line(status: ClaudeAccountStatus) -> str:
    """``account 4: no Kimi Code — <why>. fix: <fix>`` for a login whose workspace has none."""
    refused = status.refused
    if refused is None:
        return ""
    return f"{status.label}: {refused.short} — {refused.why}. fix: {refused.fix}"


_REFRESH_HELP = (
    "Fetch now instead of serving a reading up to five minutes old (the shared usage cache). "
    "An account the usage endpoint rate-limited is not asked again before its wait ends."
)


def _refreshed_line(statuses: list[ClaudeAccountStatus]) -> Text | None:
    """``usage as of 3m ago … --refresh fetches now``, by the Accounts page's rule: the OLDEST
    reading actually read among the rows whose usage can be read
    (``usage_is_readable``), and ``· last try failed just now``, the newest such try, when
    one of them read nothing (an unreachable endpoint, an HTTP error) or a try after its
    reading failed (``last_failed_at``: the cache keeps the figure, and says so).

    ``cached_usage`` stamps a failure with the moment it was found out, and aged with the
    readings it said "usage as of just now" with the endpoint down (review of #261, m5). A
    row that needs a login, or whose token cannot be read, counts in neither half: its own
    cells say why. ``None`` when no row was read or tried.
    """
    # Only readings taken over the network: a Codex account's is what its sessions recorded,
    # and its row says how old that is ("as of").
    tried = [
        status.usage
        for status in statuses
        if status.usage is not None
        and core.kind(status.account.agent).network_usage
        and accounts_service.usage_is_readable(status, status.usage)
    ]
    read = [usage.fetched_at for usage in tried if usage.available and usage.fetched_at]
    failed = [
        when
        for usage in tried
        if (when := usage.last_failed_at if usage.available else usage.fetched_at) is not None
    ]
    if not read and not failed:
        return None
    said = f"usage as of {accounts_service.describe_age(min(read))}" if read else "no usage read"
    if failed:
        said += f" · last try failed {accounts_service.describe_age(max(failed))}"
    # During a wait `--refresh` sends nothing for that account: the hint says so rather than
    # promise a fetch (review of #408, N1).
    moment = accounts_service._now()
    waiting = [
        (status.label, until)
        for status in statuses
        if status.usage is not None
        and status.usage.rate_limited
        and (until := status.usage.rate_limited_until) is not None
        and until > moment
    ]
    if not waiting:
        hint = "--refresh fetches now"
    elif len(waiting) == len(tried):
        first = min(until for _, until in waiting)
        hint = f"{accounts_service.rate_limited_until_text(first)}; --refresh waits too"
    else:
        held = ", ".join(
            f"{label} {accounts_service.rate_limited_until_text(until)}" for label, until in waiting
        )
        hint = f"--refresh fetches now, except {held}"
    return Text(
        f"{said} (percent USED; refreshed at most every 5 min) — {hint}",
        style="dim",
    )


def _say_why(statuses: list[ClaudeAccountStatus]) -> None:
    """Give each row with no usage to show the reading that says why and the fix
    (``usage_problem``, what the Accounts page's '!' says on hover), asked or not: a
    signed-out slot printed ``—`` and ``--json`` said ``"usage": null`` (review of #421)."""
    for status in statuses:
        status.usage = accounts_service.usage_problem(status, status.usage) or status.usage


def _kept_lines(statuses: list[ClaudeAccountStatus]) -> list[Text]:
    """One line per row showing an older reading because the newest try read nothing:
    ``account 2: rate-limited until 14:32 — …; showing the reading from 12m ago; fix: …``
    (F1 of #400). The numbers in the table are that reading's; this says how old, why, and
    what to do about the failed try (``kept_fix_line``, from its cause).

    A row whose figure another process took, because this one's Keychain is locked, says
    so: ``account 2: via the Mac's asq · 2m ago (the login Keychain is locked in this SSH
    session)``, and a kept one ``… showing the reading from 12m ago, via the Mac's asq``."""
    lines: list[Text] = []
    for status in statuses:
        usage = status.usage
        if usage is None or not usage.available:
            continue
        if usage.last_failed_reason is None:
            if (via := accounts_service.describe_via(usage)) is not None:
                lines.append(
                    Text(f"{status.label}: {via} ({accounts_service.locked_reason()})", style="dim")
                )
            continue
        age = (
            f"; showing the reading from {accounts_service.describe_age(usage.fetched_at)}"
            if usage.fetched_at is not None
            else ""
        )
        if age and usage.recorded_elsewhere:
            age += f", {accounts_service.VIA_THE_MAC}"
        fix = accounts_service.kept_fix_line(
            usage, slot=status.account.slot, agent=status.account.agent
        )
        then = f"; {fix}" if fix is not None else ""
        lines.append(Text(f"{status.label}: {usage.last_failed_reason}{age}{then}", style="yellow"))
    return lines


@app.command("list")
def list_(
    usage: Annotated[
        bool,
        typer.Option(
            "--usage",
            help="Also show each signed-in account's session and weekly usage (percent USED), "
            "from the shared five-minute cache.",
        ),
    ] = False,
    refresh: Annotated[bool, typer.Option("--refresh", help=_REFRESH_HELP)] = False,
) -> None:
    """List the accounts: slot, who is signed in, plan, hooks; --usage adds the limits."""
    overview = accounts_service.overview()
    if usage:
        # One concurrent, RECORDING read for every signed-in slot that has no
        # reading younger than five minutes (#146; review of #205, third round):
        # a slow endpoint costs one timeout, not one each.
        signed = [status for status in overview.accounts if status.signed_in]
        # By agent and number (#106): a Codex account in a Claude Code account's number
        # (a 0.9.2 rollback's) shows its own reading.
        readings = accounts_service.usage_by_account(
            [status.account for status in signed], force=refresh
        )
        for status in signed:
            status.usage = readings.get(accounts_service.account_key(status.account))
        accounts_service.reread_plans(signed)
        _say_why(overview.accounts)
    if get_state().json_output:
        typer.echo(_overview_json(overview))
        return
    _emit_overview(overview, with_usage=usage)
    if usage:
        for kept in _kept_lines(overview.accounts):
            stdout_console().print(kept)
    if usage and (line := _refreshed_line(overview.accounts)) is not None:
        stdout_console().print(line)


@app.command("usage", context_settings=SLOT_ARGS)
def usage_(
    slot: Annotated[
        str | None,
        typer.Argument(
            help="Slot number, alias or email (default: every signed-in account, in priority "
            "order)."
        ),
    ] = None,
    refresh: Annotated[bool, typer.Option("--refresh", help=_REFRESH_HELP)] = False,
    summary: Annotated[
        bool,
        typer.Option(
            "--summary",
            help="With --json: an object, {accounts, summary}, the fleet's aggregate beside "
            "the list (plain --json stays the list).",
        ),
    ] = False,
) -> None:
    """Session (5-hour) and weekly usage per signed-in account — percent USED, as /usage shows it.

    40% used is 60% left. A reading is shared for five minutes between this
    command, `list --usage` and rlx's Accounts page; `--refresh` fetches now. A
    Codex account's is what its newest session recorded, read from its home with
    no request — "as of" says how old that reading is. An agent whose windows are
    others (a daily quota per model) shows each by its name under "windows used",
    and which one limits it. The last row, `all`, and the line under the table are
    the fleet's: what is LEFT now and of the week, and the soonest weekly reset.
    While fleet agents run, "agents" is how many run on each account and "share" its
    fair share of them, the figure a launch weighs when it picks an account: its plan
    times what is left of its week, over every account a launch could take.
    """
    # The arranged list, like every other account surface: priority order, the
    # alias as the label, disabled marked — and one concurrent read for all of
    # them (review of #205, third round), skipping what the cache still holds.
    accounts = [_resolve(slot)] if slot is not None else accounts_service.list_accounts()
    statuses = accounts_service.describe_all(accounts)
    asked = [status for status in statuses if status.signed_in or slot is not None]
    # Every figure below is each account's own, by agent and number (#106).
    readings = accounts_service.usage_by_account(
        [status.account for status in asked], force=refresh
    )
    for status in asked:
        status.usage = readings.get(accounts_service.account_key(status.account))
    accounts_service.reread_plans(asked)
    # The fleet's figure and the status-line record come from the readings as taken;
    # `_say_why` then fills the display rows that have none (it never touches `readings`).
    fleet = accounts_service.fleet_headroom_by_account(
        [status.account for status in asked], readings
    )
    accounts_service.write_statusline_fleet(
        fleet, [status.account for status in asked], readings=readings
    )
    _say_why(statuses)
    if get_state().json_output:
        listed = [status.model_dump(mode="json") for status in statuses]
        if summary:
            typer.echo(json.dumps({"accounts": listed, "summary": fleet.model_dump(mode="json")}))
        else:
            typer.echo(json.dumps(listed))
        return
    console = stdout_console()
    labels: list[Text] = []
    for status in statuses:
        label = Text(status.label)  # `describe` put it there, as `_emit_overview` reads it
        if status.account.disabled:
            label.append(" (disabled)", style="dim")
        if not core.kind(status.account.agent).legacy_slots:
            # Another agent's row than Claude Code's says whose it is (Codex's "· codex"), read
            # or not: before its first session a Codex row, signed in as a Claude account's
            # email, read as a third Claude account (live F2 of R16-D, seq 11884).
            label.append(f" · {get_adapter(status.account.agent).binary}", style="dim")
        labels.append(label)
    table = Table(box=None, pad_edge=False, show_edge=False, header_style="bold")
    _add_slot_column(table, [status.account for status in statuses])
    # The label is never squeezed: a narrow terminal shortens the email instead.
    widest = max((len(text.plain) for text in labels), default=5)
    table.add_column("label", no_wrap=True, min_width=widest)
    for column in ("signed in as", "session used", "week used"):
        table.add_column(column)
    # The month (a Kimi Code plan's quota) once a Kimi account is listed, then the plan: the
    # Accounts page's columns, in its order (#106).
    months = accounts_service.month_column(statuses)
    if months:
        table.add_column("month used")
    # An agent's windows of other names (daily per-model quotas) have a column of their own.
    windowed = any(_windows_cell(status.usage) is not None for status in statuses)
    if windowed:
        table.add_column("windows used")
    table.add_column("plan")
    # The fleet's agents on each account and its fair share of them (#35): display only, and
    # only while agents run (with none, every share is nought).
    shares = accounts_service.usage_shares(
        [status.account for status in statuses],
        readings,
        {accounts_service.account_key(status.account): status.subscription for status in statuses},
    )
    fleet_runs = any(agents for agents, _ in shares.values())
    if fleet_runs:
        table.add_column("agents", justify="right")
        table.add_column("share", justify="right")
    for status, label in zip(statuses, labels, strict=True):
        who = Text(status.identity.email) if status.identity else Text("not signed in", style="dim")
        session, week, month = _usage_cells(status.usage)
        windows = _windows_cell(status.usage)
        slots = core.kind(status.account.agent)
        if status.usage and status.usage.available:
            # A reading its sessions recorded says how old it is.
            age = "" if slots.network_usage else _usage_age(status.usage)
            if windows is None:
                week += age
            else:
                windows += age
        row: list[Text | str] = [
            core.ref_among(status.account, [each.account for each in statuses]),
            label,
            who,
            session,
            week,
            *([month] if months else []),
            *([windows or ""] if windowed else []),
            status.subscription or _DASH,
        ]
        agents, share = shares.get(accounts_service.account_key(status.account), (0, None))
        fleet_cells: list[Text | str] = (
            [str(agents), Text(_DASH, style="dim") if share is None else f"{share:.1f}"]
            if fleet_runs
            else []
        )
        table.add_row(*row, *fleet_cells)
    if limits := fleet.limit_by_account:
        # The fleet's row (#287): the mean of the usable accounts, percent USED like the
        # rows above it, so the columns keep one meaning, each account counted as its own
        # (#106). The five-hour figure the column above is headed by, not the window that
        # limits the account (``limit_by_account``, which the headroom line below is worked
        # out from).
        sessions = [
            status.usage.session_percent
            for status in statuses
            if accounts_service.account_key(status.account) in limits
            and status.usage is not None
            and status.usage.session_percent is not None
        ]
        used_now = sum(sessions) / len(sessions) if sessions else sum(limits.values()) / len(limits)
        used_week = (
            f"{round(100 - fleet.week_percent_left)}%"
            if fleet.week_percent_left is not None
            else _DASH
        )
        used_month = [
            monthly.used_percent
            for status in statuses
            if accounts_service.account_key(status.account) in limits
            and status.usage is not None
            and (monthly := status.usage.window(MONTH_WINDOW)) is not None
            and monthly.used_percent is not None
        ]
        # The month's mean over the usable accounts that have one, as the week's is.
        month_mean = f"{round(sum(used_month) / len(used_month))}%" if used_month else _DASH
        table.add_row(
            "all",
            Text(f"{fleet.usable} usable", style="dim"),
            Text(""),
            f"{round(used_now)}%",
            used_week,
            *([month_mean] if months else []),
            *([""] if windowed else []),
            "",
            *([str(sum(agents for agents, _ in shares.values())), ""] if fleet_runs else []),
            style="bold",
        )
    console.print(table)
    sentence = accounts_service.summary_sentence(
        fleet,
        _labels(statuses),
        counted=asked,
        readings=readings,
    )
    if sentence is not None:
        console.print(sentence, markup=False)
    for kept in _kept_lines(asked):
        console.print(kept)
    if (line := _refreshed_line(asked)) is not None:
        console.print(line)


def _labels(statuses: list[ClaudeAccountStatus]) -> dict[accounts_service.AccountKey, str]:
    return {accounts_service.account_key(status.account): status.label for status in statuses}


# --- the Claude Code status line and the sessions it reports (#287, 2c) -----------------------

_STATUSLINE_SAID = {
    "none": "no status line",
    "ours": "asq-statusline",
    "wrapped": "asq-statusline, after your own",
    "foreign": "your own, left alone",
    "unreadable": "settings.json is not a JSON object; left alone",
    "shared": "the same settings.json as",
}


@app.command("statusline")
def statusline_(
    install: Annotated[
        bool, typer.Option("--install", help="Set asq-statusline where no status line is set.")
    ] = False,
    uninstall: Annotated[
        bool,
        typer.Option(
            "--uninstall",
            help="Remove only the status line rlx set (a wrapped one goes back).",
        ),
    ] = False,
    slot: Annotated[
        str | None,
        typer.Option("--slot", help="One account: slot number, alias or email (default: all)."),
    ] = None,
    every: Annotated[bool, typer.Option("--all", help="Every account (the default).")] = False,
    wrap: Annotated[
        bool,
        typer.Option(
            "--wrap",
            help="With --install: where you set your own status line, keep it and print its "
            "line first.",
        ),
    ] = False,
) -> None:
    """Claude Code's status line on each account: `asq-statusline`, opt-in.

    It shows the account's five-hour and weekly use, the fleet's share left and the
    session's context, and keeps a record of each session for `accounts sessions` and
    the usage cache (no prompt is kept). Without --install or --uninstall it says what
    each account has. A status line you set yourself is never replaced: --wrap runs it
    first, and --uninstall puts it back.
    """
    if install and uninstall:
        fail("--install and --uninstall are opposites: pass one", error="usage")
    if wrap and not install:
        fail("--wrap goes with --install", error="usage")
    if slot is not None and every:
        fail("--slot and --all are opposites: pass one", error="usage")
    slots = [_resolve(slot).slot] if slot is not None else None
    action: Literal["status", "install", "uninstall"] = (
        "install" if install else "uninstall" if uninstall else "status"
    )
    sites = accounts_service.statusline_sites(slots, action=action, wrap=wrap)
    if get_state().json_output:
        typer.echo(json.dumps([site.model_dump(mode="json") for site in sites]))
    else:
        console = stdout_console()
        for site in sites:
            line = Text(f"slot {site.slot} · {site.account}: ")
            said = _STATUSLINE_SAID[site.state]
            if site.state == "shared":
                said = f"{said} {site.theirs}"
            line.append(said, style="green" if site.state in {"ours", "wrapped"} else "")
            if site.changed:
                line.append(" (changed now)", style="bold")
            if site.note:
                line.append(f" — {site.note}", style="yellow")
            if site.error:
                line.append(f" — failed: {site.error}", style="red")
            console.print(line)
        if install and any(site.state == "foreign" and not site.note for site in sites):
            console.print(
                "a status line of your own is left as it is; --install --wrap keeps it and "
                "adds ours after it",
                style="dim",
                markup=False,
            )
    if any(site.error for site in sites):
        raise typer.Exit(1)


def _span(value: str) -> timedelta:
    """``--since``: a span, ``45s``, ``15m``, ``2h`` or ``1d``."""
    match = re.fullmatch(r"(\d+)([smhd])", value.strip())
    if match is None:
        raise typer.BadParameter(f"{value!r} is not a span (45s, 15m, 2h, 1d)")
    unit = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}[match.group(2)]
    return timedelta(**{unit: int(match.group(1))})


def _age(seconds: float) -> str:
    if seconds < 60:
        return f"{int(seconds)}s"
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    return f"{int(seconds // 3600)}h"


@app.command("sessions")
def sessions_(
    since: Annotated[
        str,
        typer.Option("--since", help="Sessions that reported within this span: 45s, 15m, 2h, 1d."),
    ] = "15m",
) -> None:
    """Every Claude Code session on this machine that reported in the last --since.

    Hand-launched sessions and ones outside any project too: each session whose account
    carries `asq-statusline` (`accounts statusline --install`). Account, session, cwd,
    model, context and five-hour use, how long ago it reported, and its fleet label when
    a fleet spawn started it. Records are kept a day.
    """
    window = _span(since)
    now = accounts_service._now()
    sessions = accounts_service.statusline_sessions(since=window, now=now)
    if get_state().json_output:
        typer.echo(json.dumps([session.model_dump(mode="json") for session in sessions]))
        return
    console = stdout_console()
    if not sessions:
        console.print(
            f"no session reported in the last {since}: `{prog.word()} accounts statusline` says "
            "which accounts carry the status line",
            markup=False,
        )
        return
    table = Table(box=None, pad_edge=False, show_edge=False, header_style="bold")
    for column in ("account", "session", "cwd", "model", "ctx", "5h", "age", "fleet"):
        table.add_column(column, no_wrap=column in {"account", "session", "age"})
    for session in sessions:
        table.add_row(
            Text(session.account or session.config_dir or "not ours"),
            Text(session.session_id[:8]),
            Text(session.cwd or _DASH),
            Text(session.model or _DASH),
            _percent(session.context_percent),
            _percent(session.session_percent),
            _age((now - session.updated_at).total_seconds()),
            Text(session.fleet_label or ""),
        )
    console.print(table)


# --- arranging: default, alias, order, disable (#145) -----------------------------------------
#
# Every command here is thin over one service call and renders the result; the
# ladder a launch walks — flag, role binding, project default, machine default —
# lives in ``services.claude_accounts.choose`` and nowhere in this file.


def _account_json(account: ClaudeAccount | None) -> dict[str, Any] | None:
    if account is None:
        return None
    payload = account.model_dump(mode="json")
    payload["label"] = core.label(account)
    identity = core.identity(account)
    payload["email"] = identity.email if identity else None
    return payload


def _add_slot_column(table: Table, accounts: Sequence[ClaudeAccount]) -> None:
    """The ``slot`` column. Where two agents' accounts hold a number its cells read
    ``codex:5`` (``core.ref_among``), the name every command takes, which a narrow terminal
    must never cut to ``claude-code…`` (#100's reopen 2); a table of one account per number
    gets the column it always had."""
    refs = [core.ref_among(account, accounts) for account in accounts]
    if any(":" in ref for ref in refs):
        table.add_column("slot", no_wrap=True, min_width=max(len(ref) for ref in refs))
    else:
        table.add_column("slot")


def _who(account: ClaudeAccount) -> str:
    identity = core.identity(account)
    email = f" ({identity.email})" if identity else ""
    legacy = core.kind(account.agent).legacy_slots
    agent = "" if legacy else f" · {core.agent_label(account.agent)}"
    # `codex:5` where two agents' accounts hold 5: the receipt names the one acted on (#100).
    return f"slot {accounts_service.ref_for(account)} · {core.label(account)}{email}{agent}"


def _project_for(ref: str) -> ProjectInfo:
    """``.`` is the project of the current directory; anything else is a fleet project reference."""
    try:
        return fleet_service.resolve_project(None if ref == "." else ref)
    except fleet_service.FleetError as exc:
        fail(str(exc), error="no_such_project", ref=ref)


def _arrangement_failed(exc: Exception) -> NoReturn:
    code = "unknown_account" if isinstance(exc, accounts_service.NoSuchAccount) else "accounts"
    if isinstance(exc, accounts_service.AccountsUnreadable):
        code = "store_unreadable"
    if isinstance(exc, accounts_service.AmbiguousAccount):
        fail(str(exc), error="ambiguous_account", detail=str(exc))
    fail(str(exc), error=code)


def _show_defaults(project: ProjectInfo | None) -> None:
    """The ladder as it stands: machine default, a project's default, every role binding.

    Claude Code's as it always read; another agent's below it once that agent has
    a default of either kind (``--json`` has them under ``agents``).
    """
    machine = accounts_service.machine_default()
    per_project = accounts_service.project_default(project) if project is not None else None
    others = {
        agent: (
            accounts_service.machine_default(agent),
            accounts_service.project_default(project, agent=agent) if project is not None else None,
        )
        for agent in core.account_agents()
        if not core.kind(agent).legacy_slots
    }
    try:
        bindings = settings_service.role_account_bindings()
    except Exception as exc:  # a broken config.toml: say so, show the rest
        bindings = {}
        stderr_console().print(f"role bindings unreadable ({exc})", style="dim")
    if get_state().json_output:
        typer.echo(
            json.dumps(
                {
                    "machine_default": _account_json(machine),
                    "project": project.id if project is not None else None,
                    "project_default": _account_json(per_project),
                    "role_bindings": bindings,
                    "agents": {
                        agent: {
                            "machine_default": _account_json(theirs),
                            "project_default": _account_json(their_project),
                        }
                        for agent, (theirs, their_project) in others.items()
                    },
                }
            )
        )
        return
    console = stdout_console()
    if machine is None:
        # The binary of the agent a launch with nothing else to say runs (`[agents] default`):
        # `claude` as it always read, `codex` for a Codex user.
        shell_has = get_adapter(accounts_service.default_agent()).binary
        console.print(
            "machine default: none — no enabled account is signed in, so launches run on "
            f"whatever {shell_has} the shell has",
            markup=False,
        )
    else:
        console.print(f"machine default: {_who(machine)} · rank {machine.position}", markup=False)
    if project is not None:
        name = project.root.name or project.id
        if per_project is None:
            console.print(f"project {name}: no default of its own", markup=False)
        else:
            console.print(f"project {name}: {_who(per_project)}", markup=False)
    for agent, (theirs, their_project) in others.items():
        if theirs is not None and theirs != machine:
            # The machine default is rank 1, whatever its agent; a launch pinned to this
            # agent takes its own first account in that order.
            console.print(
                f"{core.agent_label(agent)}, when a launch is pinned to it: {_who(theirs)} "
                f"· rank {theirs.position}",
                markup=False,
            )
        if their_project is not None and project is not None:
            console.print(
                f"{core.agent_label(agent)} project {project.root.name or project.id}: "
                f"{_who(their_project)}",
                markup=False,
            )
    if bindings:
        for role in sorted(bindings):
            console.print(f"role {role}: account {bindings[role]}", markup=False)
    console.print(
        Text(
            "a launch picks, in order: --account · the role's binding · the project default · "
            "the machine default (the first enabled, signed-in account in priority order) · "
            "whatever the shell has",
            style="dim",
        )
    )


@app.command("default", context_settings=SLOT_ARGS)
def default(
    ref: Annotated[
        str | None,
        typer.Argument(
            help="Slot number, alias or email to make the default. Omit to show the defaults."
        ),
    ] = None,
    project: ProjectOpt = None,
    role: RoleOpt = None,
    clear: Annotated[
        bool,
        typer.Option(
            "--clear", help="Remove a project's default or a role's binding (not the machine's)."
        ),
    ] = False,
    agent: AgentOpt = None,
) -> None:
    """Choose the account a launch runs under — for the machine, a project, or a role.

    Without a reference it prints the defaults as they stand. With one it sets a
    PROJECT's default (``--project``) or a ROLE's binding (``--role``, the same
    thing ``team bind <role> --account`` writes). The MACHINE default is rank 1
    of the one priority order, across agents — the first enabled, signed-in
    account — so at machine level this is ``accounts move <ref> top``, with one
    difference: a Kimi Code slot named so is also opted in to automatic selection
    (``accounts enable``), which ``move ... top`` leaves as it is.
    A launch resolves them top-down: ``--account`` on the command line, then the
    role's binding, then the project's default, then the machine's; with no
    account signed in it runs on whatever binary of the default agent (``claude``, or
    ``codex`` once ``agents.default`` is codex) the shell already has.

    A project's default is per agent: an account sets its own agent's, and
    ``--clear --project`` clears Claude Code's unless ``--agent codex`` says
    otherwise. A role's binding is checked against the agent the role launches.
    """
    whose = _agent(agent) if agent is not None else None
    if project is not None and role is not None:
        fail("--project and --role are mutually exclusive", error="usage")
    if ref is not None and clear:
        fail("pass an account or --clear, not both", error="usage")
    target = _project_for(project) if project is not None else None
    if ref is None and not clear:
        _show_defaults(
            target if target is not None else _project_for(".") if _has_project() else None
        )
        return
    if role is not None:
        _set_role_default(role, ref, clear=clear)
        return
    try:
        chosen = (
            accounts_service.set_default(None if clear else ref, project=target)
            if whose is None
            else accounts_service.set_default(None if clear else ref, project=target, agent=whose)
        )
    except accounts_service.AccountsError as exc:
        _arrangement_failed(exc)
    level = f"project {target.root.name or target.id}" if target is not None else "machine"
    if get_state().json_output:
        typer.echo(json.dumps({"level": level, "default": _account_json(chosen)}))
        return
    if chosen is None and whose is not None and not core.kind(whose).legacy_slots:
        stdout_console().print(
            f"✓ {level} default cleared for {core.agent_label(whose or core.AGENT)}", markup=False
        )
    elif chosen is None:
        stdout_console().print(f"✓ {level} default cleared", markup=False)
    elif target is None:
        stdout_console().print(
            f"✓ machine default: {_who(chosen)} — moved to rank 1 of the priority order",
            markup=False,
        )
        if core.needs_opt_in(chosen):
            # The owner's opt-in (`set_default`): said, as `accounts enable` would say it.
            provided = claude_provider.provider_of(chosen)
            runs_on = (
                provided.spec.service if provided is not None else core.agent_label(chosen.agent)
            )
            stdout_console().print(
                f"  · it runs on {runs_on}: as the default it is in automatic selection too",
                markup=False,
            )
        if not accounts_service.is_signed_in(chosen):
            # Rank 1 is the default only for an account that can run a launch (review
            # of #406, m1): say so, or the line above promises what the next launch skips.
            stdout_console().print(
                f"  · it is not signed in, so launches skip it until it is: "
                f"{prog.word()} accounts run {accounts_service.ref_for(chosen)}",
                markup=False,
            )
    else:
        stdout_console().print(f"✓ {level} default: {_who(chosen)}", markup=False)
    if chosen is not None:
        _say_missing_hooks(chosen)


def _say_missing_hooks(account: ClaudeAccount) -> None:
    if (missing := accounts_service.hooks_missing_note(account)) is not None:
        stdout_console().print(f"  ⚠ {missing}", markup=False, style="yellow", soft_wrap=True)


def _has_project() -> bool:
    """Whether the current directory resolves to a registered project (never raises)."""
    try:
        fleet_service.resolve_project(None)
    except Exception:
        return False
    return True


def _role_agent(role: str, account: str | None = None) -> str:
    """The agent ``role`` launches with ``--account account`` (its binding's, else the
    account's, else the order's or the default's); Claude Code if unknown."""
    from aisquare.services import agent_launch

    try:
        return agent_launch.resolve(role, account=account, measure=False).adapter.id
    except Exception:
        return core.AGENT


def _set_role_default(role: str, ref: str | None, *, clear: bool) -> None:
    if not clear:
        if ref is None:
            fail("pass an account to bind, or --clear", error="usage")
        try:
            # A bad name is a usage error, not a stored binding — and so is an account
            # of another agent than the one the role launches.
            # Claude Code's roles take any slot, as they did before Codex had slots.
            role_agent = _role_agent(role)
            any_slot = core.kind(role_agent).legacy_slots
            accounts_service.resolve(ref, agent=None if any_slot else role_agent)
        except accounts_service.AccountsError as exc:
            _arrangement_failed(exc)
    with expected_config_write_errors():
        bound = settings_service.bind_role(role, account=ref, clear_account=clear)
    if get_state().json_output:
        typer.echo(json.dumps({"level": f"role {role}", "default": bound.account}))
        return
    if clear:
        stdout_console().print(f"✓ role {role}: account binding cleared", markup=False)
    else:
        stdout_console().print(f"✓ role {role} launches on account {bound.account}", markup=False)


@app.command("alias", context_settings=SLOT_ARGS)
def alias(
    ref: SlotRef,
    name: Annotated[str | None, typer.Argument(help=f"The name: {core.ALIAS_HINT}")] = None,
    clear: Annotated[bool, typer.Option("--clear", help="Remove the slot's alias.")] = False,
) -> None:
    """Name an account (`work`, `"Work laptop"`) so --account and the board can say it.

    Any text up to 64 characters, its case kept and matched without it; quote a
    name with spaces, here and in --account.
    """
    if name is None and not clear:
        fail("pass a name, or --clear", error="usage")
    try:
        account = accounts_service.set_alias(ref, None if clear else name)
    except ValueError as exc:
        fail(str(exc), error="bad_alias")
    except accounts_service.AccountsError as exc:
        _arrangement_failed(exc)
    if get_state().json_output:
        typer.echo(json.dumps({"account": _account_json(account)}))
        return
    named = accounts_service.ref_for(account)  # `codex:5` where 5 is two accounts' (#100)
    if clear:
        stdout_console().print(f"✓ slot {named}: alias cleared", markup=False)
    else:
        stdout_console().print(f"✓ slot {named} is now called {account.alias}", markup=False)


def _emit_order(accounts: list[ClaudeAccount]) -> None:
    if get_state().json_output:
        typer.echo(json.dumps({"order": [_account_json(account) for account in accounts]}))
        return
    console = stdout_console()
    for account in accounts:
        off = "  (disabled)" if account.disabled else ""
        console.print(f"{account.position}. {_who(account)}{off}", markup=False)


@app.command("order", context_settings=SLOT_ARGS)
def order(
    refs: Annotated[
        list[str],
        typer.Argument(help="Accounts first to last (slot, alias or email); the rest follow."),
    ],
) -> None:
    """Set the priority order: it settles ties, and says which agent runs when you name none.

    A new agent starts on an account under `accounts.switch_at` (85% used unless you change
    it), weighed by its plan, what is left of its week and the agent's role, or, with Automatic
    usage management ticked on the Accounts page, by the week that resets soonest; this order
    settles ties. With accounts of more than one agent, the first with room says which agent a
    launch that names none runs (with `accounts.prefer`'s default, or with that tick on). When
    no usage can be read, an agent starts on the first of its own accounts.
    """
    try:
        arranged = accounts_service.reorder(refs)
    except accounts_service.AccountsError as exc:
        _arrangement_failed(exc)
    _emit_order(arranged)


@app.command("move", context_settings=SLOT_ARGS)
def move(
    ref: SlotRef,
    direction: Annotated[str, typer.Argument(help="up, down, top or bottom")],
) -> None:
    """Move one account a step in the priority order."""
    if direction not in ("up", "down", "top", "bottom"):
        fail(f"direction must be up, down, top or bottom, not {direction!r}", error="usage")
    try:
        arranged = accounts_service.move(ref, direction)  # type: ignore[arg-type]
    except accounts_service.AccountsError as exc:
        _arrangement_failed(exc)
    _emit_order(arranged)


def _toggle(ref: str, *, disabled: bool) -> None:
    try:
        account = accounts_service.set_disabled(ref, disabled)
    except accounts_service.AccountsError as exc:
        _arrangement_failed(exc)
    if get_state().json_output:
        typer.echo(json.dumps({"account": _account_json(account)}))
        return
    if disabled:
        stdout_console().print(
            f"✓ {_who(account)} is disabled — never picked automatically; "
            "still usable with --account",
            markup=False,
        )
    else:
        said = f"✓ {_who(account)} is enabled"
        if core.needs_opt_in(account):
            # The enable is the slot's opt-in too.
            said += f" — {claude_provided.enabled_note(account)}"
        stdout_console().print(said, markup=False)
        _say_missing_hooks(account)


@app.command("disable", context_settings=SLOT_ARGS)
def disable(ref: SlotRef) -> None:
    """Keep an account out of automatic selection; naming it with --account still works."""
    _toggle(ref, disabled=True)


@app.command("enable", context_settings=SLOT_ARGS)
def enable(ref: SlotRef) -> None:
    """Put an account back into automatic selection."""
    _toggle(ref, disabled=False)


@app.command("add", cls=_Add)
def add(
    agent: AgentOpt = None,
    browser: BrowserOpt = False,
    kimi: KimiOpt = False,
    ergo: ErgoOpt = False,
    key_file: KeyFileOpt = None,
    region: RegionOpt = None,
    model: KimiModelOpt = None,
    slot: KimiSlotOpt = None,
    new: KimiNewOpt = False,
    provider: ProviderOpt = None,
) -> None:
    """Add an account: a fresh slot, signed in through the agent's own login.

    Claude Code's first session signs in; --agent codex runs codex login in the slot's own
    CODEX_HOME, and --agent kimi runs kimi login in its own KIMI_CODE_HOME. Either way the slot's
    hooks are connected after. --ergo makes a Claude Code slot that runs on Amazon Ergo on
    Bedrock instead, from a Bedrock API key: no session is opened, and --json is honoured.
    """
    key_only = {
        "--key-file": key_file is not None,
        "--region": region is not None,
        "--model": model is not None,
        "--slot": slot is not None,
        "--new": new,
    }
    if kimi and ergo:
        fail("--kimi and --ergo are two kinds of account: one or the other", error="usage")
    if kimi:
        if slot is None or new:
            fail(_no_new_kimi_key(), error="usage")
        _replace_kimi_key(agent, browser, key_file=key_file, region=region, model=model, slot=slot)
        return
    if ergo:
        _add_ergo(
            agent, browser, key_file=key_file, region=region, profile=model, slot=slot, new=new
        )
        return
    # An agent that signs in by region takes --region of its own (Kimi Code's slots).
    regional = [a for a in core.account_agents() if core.kind(a).regions]
    if agent in regional:
        key_only["--region"] = False
    stray = [flag for flag, given in key_only.items() if given]
    if stray:
        also = ""
        if "--region" in stray and regional:
            also = f" (--region also with {' or '.join(f'--agent {a}' for a in regional)})"
        verb = "goes" if len(stray) == 1 else "go"
        fail(f"{', '.join(stray)} {verb} with --ergo or --kimi only{also}", error="usage")
    whose = _agent(agent)
    slots = core.kind(whose)
    if region is not None and region not in slots.regions:
        fail(
            f"--region is {' or '.join(slots.regions)} for {core.agent_label(whose)}",
            error="usage",
            ref=whose,
        )
    if browser and not slots.browser_sign_in_args():
        choosing = [a for a in core.account_agents() if core.kind(a).browser_sign_in_args()]
        fail(
            f"--browser is for {' or '.join(f'--agent {a}' for a in choosing)} only: "
            f"{core.agent_label(whose)} has one sign-in, its own login",
            error="usage",
            ref=whose,
        )
    way = slots.sign_in_for(provider) if provider is not None else None
    if provider is not None and way is None:
        several = [a for a in core.account_agents() if core.kind(a).sign_ins]
        fail(
            f"no provider is called {provider!r}"
            if whose in several
            else f"--provider goes with {' or '.join(f'--agent {a}' for a in several)} only"
            if several
            else f"{core.agent_label(whose)} has one sign-in, its own login: no --provider",
            error="usage",
            ref=whose,
        )
    if get_state().json_output:
        fail(
            "accounts add hands the terminal to Claude Code and has no --json form — "
            f"list accounts with `{prog.word()} --json accounts list`",
            error="no_json_form",
        )
    reason = not_interactive_reason()
    if reason is not None:
        fail(
            f"accounts add needs an interactive terminal ({reason}) — run it in a terminal, "
            "or add the account from rlx → Accounts",
            error="not_a_tty",
            detail=reason,
        )
    try:
        account = accounts_service.begin_sign_in(
            None, agent=whose, region=region, sign_in=way.name if way is not None else None
        )
    except accounts_service.ClaudeNotInstalled as exc:
        _fail_not_installed(exc, whose)
    console = stderr_console()
    adapter = get_adapter(whose)
    own = core.sign_in_of(account)
    sign_in = slots.browser_sign_in_args() if browser else own.args
    if not sign_in:  # it signs in from its own TUI (``AgentAccounts.sign_in_args``)
        console.print(
            f"Slot {account.slot} is ready. {adapter.label} opens now with its own login — "
            f"sign in there, then leave it ({adapter.exit_command}) and this command records "
            "the account."
        )
    else:
        steps = BROWSER_STEPS if browser else own.steps
        console.print(
            f"Slot {account.slot} is ready. `{' '.join((adapter.binary, *sign_in))}` runs now "
            f"in it — {steps}, and this command records the account."
        )
    try:
        status = accounts_service.run_session(account, sign_in)
    except accounts_service.ClaudeNotInstalled as exc:
        accounts_service.abandon_sign_in(account)
        _fail_not_installed(exc, whose)
    except (ValueError, OSError) as exc:  # `by_hand_env`: nothing was opened
        accounts_service.abandon_sign_in(account)
        fail(f"{exc}. Nothing was added.", error="agent_configuration")
    except KeyboardInterrupt:
        # The session guards itself against Ctrl-C; this is the belt to its
        # braces (Windows, a signal that arrived between the two calls): a slot
        # nothing signed into must not outlive the attempt.
        accounts_service.abandon_sign_in(account)
        fail("Sign-in cancelled. Nothing was added.", error="cancelled", exit_code=130)
    landed = accounts_service.sign_in_landed(account)
    if landed is None:
        accounts_service.abandon_sign_in(account)
        how = f"status {status}" if status >= 0 else f"signal {-status}"
        said = (
            f"no sign-in landed in slot {account.slot} ({core.agent_label(whose)} exited with "
            f"{how}) — nothing was added"
        )
        if not browser and slots.browser_sign_in_args():  # its other way, the browser's
            browser_add = f"{prog.word()} accounts add --agent {whose} --browser"
            said += f". {slots.browser_sign_in_hint}: {browser_add}"
        fail(said, error="not_signed_in")
    accounts_service.refresh_profile(account)  # who it is, where the login names nobody
    described = accounts_service.complete_sign_in(account)
    name = core.kind(whose).noun
    who = _signed_in_as(described, landed)
    if described.workspace is not None:  # a Kimi Code CLI login's workspace and plan (#5)
        who += f" · {_plan_cell(described)}"
    console.print(Text.assemble(("✓ ", "green"), f"Added {name} account {account.slot}: {who}"))
    if described.detail:
        console.print(described.detail, markup=False, style="yellow")
    if described.refused is not None:
        console.print(_refused_line(described), markup=False, style="yellow")
    if not described.hooks_installed:
        console.print(
            "  ⚠ rlx's hooks did not install into it — run: "
            + agents_service.config_dir_command("connect", whose, account.config_dir),
            style="yellow",
        )
    # No --agent where the role runs the account's agent: naming an account names its
    # agent unless the role's binding pins another.
    as_role = (
        "coder" if _role_agent("coder", str(account.slot)) == whose else f"coder --agent {whose}"
    )
    console.print(
        f"  open it: {prog.word()} accounts run {account.slot} · "
        f"as a role: {prog.word()} launch {as_role} --account {account.slot}",
        style="dim",
    )
    if not core.auto_selectable(account):  # a Kimi Code CLI slot's (decision 100)
        ref = accounts_service.ref_for(account)
        console.print(
            "  " + claude_kimi.opt_in_hint(account, program=prog.word(), ref=ref), style="dim"
        )


def _read_key(
    key_file: Path | None,
    *,
    flag: str = "--kimi",
    prompt: str = "Kimi Code key (from the Kimi Code Console; input hidden): ",
) -> str:
    """The key (Kimi's unless ``flag`` says another): from ``key_file`` (``-``: stdin), else
    asked for with hidden input on a terminal, with ``prompt``. Never echoed, never printed."""
    if key_file is not None:
        if str(key_file) == "-":
            return sys.stdin.read()
        try:
            return key_file.expanduser().read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            fail(f"the key file {key_file} cannot be read ({exc})", error="key_file")
    reason = not_interactive_reason()
    if reason is not None:
        fail(
            f"accounts add {flag} asks for the key in a terminal ({reason}) — give it with "
            "--key-file PATH (or --key-file - on stdin)",
            error="not_a_tty",
            detail=reason,
        )
    import getpass

    try:
        return getpass.getpass(prompt)
    except (EOFError, KeyboardInterrupt):
        fail("No key given. Nothing was added.", error="cancelled", exit_code=130)


def _no_new_kimi_key() -> str:
    """Why ``accounts add --kimi`` adds nothing (0.10.8): the way to a Kimi Code account, and,
    where an account on a Kimi key is here, the way to replace its key."""
    from aisquare.services import kimi_slots

    said = (
        "rlx adds no new account that runs Claude Code on a Kimi key: add a Kimi Code account "
        f"with {prog.word()} accounts add --agent kimi"
    )
    here = [str(account.slot) for account in kimi_slots.kimi_accounts()]
    if not here:
        return said
    one = len(here) == 1
    whose = f"account {here[0]}" if one else f"one of accounts {', '.join(here)}"
    again = f"{prog.word()} accounts add --kimi --slot {here[0] if one else '<slot>'}"
    return f"{said}, or replace the key of {whose} with {again}"


def _replace_kimi_key(
    agent: str | None,
    browser: bool,
    *,
    key_file: Path | None,
    region: str | None,
    model: str | None,
    slot: str,
) -> None:
    """``accounts add --kimi --slot N``: a new key for an account that runs Claude Code on a Kimi
    key (``services.kimi_slots``)."""
    from aisquare.core.agent_adapters import claude_provider
    from aisquare.services import kimi_slots

    if agent is not None and not claude_provider.hosts(_agent(agent)):
        fail("--kimi is for a Claude Code account's key: it takes no --agent", error="usage")
    if browser:
        fail("--browser is for a Codex sign-in; --kimi signs in with a key", error="usage")
    try:
        kimi_slots.check_choices(region=region, model=model)
    except kimi_slots.KimiError as exc:
        fail(str(exc), error="kimi_failed")
    key = _read_key(key_file)
    console = stderr_console()
    if not get_state().json_output:
        console.print("Checking the key with Kimi…", style="dim")
    try:
        added = kimi_slots.add(key, region=region, model=model, slot=slot)
    except accounts_service.ClaudeNotInstalled as exc:
        _fail_not_installed(exc)
    except kimi_slots.KeyRejected as exc:
        fail(f"{exc}. Nothing was changed.", error="key_rejected")
    except kimi_slots.NoKimiCode as exc:
        fail(f"{exc}. Nothing was changed.", error="no_kimi_code")
    except accounts_service.NoSuchAccount as exc:
        fail(str(exc), error="not_found", ref=slot)
    except (kimi_slots.KimiError, OSError) as exc:
        fail(str(exc), error="kimi_failed")
    _say_added(added, row=claude_provider.KIMI_ROW)


def _say_added(added: Any, *, row: claude_provider.Provider) -> None:
    """What an add or a re-key of a key account (``row``: Kimi's, Amazon Ergo's) says: ``--json``'s
    object, or the line naming the slot and where it runs, its notes, its hooks, how to open
    it, and how to opt it into automatic selection. The kind is named as the pickers name
    it, a beta one's mark on it (``Added Amazon Ergo (beta) account 4``), as the line under it
    names it (:func:`~aisquare.core.agent_adapters.claude_kimi.opt_in_hint`)."""
    from aisquare.services import provider_slots

    console = stderr_console()
    status = added.status
    account = status.account
    provider = status.provider
    if get_state().json_output:
        typer.echo(
            json.dumps(
                {
                    "added": None if added.refreshed else account.slot,
                    "refreshed": account.slot if added.refreshed else None,
                    "slot": account.slot,
                    "config_dir": str(account.config_dir),
                    "provider": provider.model_dump() if provider is not None else None,
                    "hooks_installed": status.hooks_installed,
                    "notes": list(added.notes),
                }
            )
        )
        return
    where = (
        f"{provider.region} · {provider.model} · {provider.base_url}"
        if provider is not None
        else ""
    )
    did = "Replaced the key of" if added.refreshed else "Added"
    kind = provider.shown if provider is not None else row.shown
    console.print(Text.assemble(("✓ ", "green"), f"{did} {kind} account {account.slot} ({where})"))
    if status.detail:
        console.print(status.detail, markup=False, style="yellow")
    for note in added.notes:
        done = isinstance(note, provider_slots.Done)
        console.print(
            f"  {'·' if done else '⚠'} {note}", markup=False, style="dim" if done else "yellow"
        )
    if not status.hooks_installed:
        console.print(
            "  ⚠ rlx's hooks did not install into it — run: "
            + agents_service.config_dir_command("connect", account.agent, account.config_dir),
            style="yellow",
        )
    # Named as a command takes it: `claude-code:5` where a Codex account holds 5 too, where
    # the bare number is refused (H1 tester, #31413).
    ref = accounts_service.ref_for(account)
    console.print(
        f"  open it: {prog.word()} accounts run {ref} · "
        f"as a role: {prog.word()} launch coder --account {ref}",
        style="dim",
    )
    if not core.auto_selectable(account):
        hint = claude_kimi.opt_in_hint(account, program=prog.word(), ref=ref)
        console.print("  " + hint, style="dim")


def _add_ergo(
    agent: str | None,
    browser: bool,
    *,
    key_file: Path | None,
    region: str | None,
    profile: str | None,
    slot: str | None,
    new: bool,
) -> None:
    """``accounts add --ergo``: a Claude Code slot on Amazon Ergo (``services.ergo_slots``)."""
    from aisquare.core.agent_adapters import claude_provider
    from aisquare.services import ergo_slots, provider_bridge

    if agent is not None and not claude_provider.hosts(_agent(agent)):
        fail("--ergo makes a Claude Code account: it takes no --agent", error="usage")
    if browser:
        fail("--browser is for a Codex sign-in; --ergo signs in with a key", error="usage")
    if slot is not None and new:
        fail(
            "--slot replaces an Ergo account's key; --new adds another: one or the other",
            error="usage",
        )
    key = _read_key(
        key_file,
        flag="--ergo",
        prompt="Amazon Bedrock API key (long-term, from the Bedrock console; input hidden): ",
    )
    console = stderr_console()
    if not get_state().json_output:
        console.print("Checking the key with Amazon Bedrock…", style="dim")
    try:
        added = ergo_slots.add(key, region=region, profile=profile, slot=slot, new=new)
    except accounts_service.ClaudeNotInstalled as exc:
        _fail_not_installed(exc)
    except ergo_slots.KeyRejected as exc:
        fail(f"{exc}. Nothing was added.", error="key_rejected")
    except accounts_service.NoSuchAccount as exc:
        fail(str(exc), error="not_found", ref=slot)
    except provider_bridge.BridgeDown as exc:
        fail(str(exc), error="ergo_failed")
    except (ergo_slots.ErgoError, OSError) as exc:
        fail(str(exc), error="ergo_failed")
    _say_added(added, row=claude_provider.ERGO_ROW)


@app.command("remove", context_settings=SLOT_ARGS)
def remove(
    slot: SlotRef,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Remove an account even while fleet agents, or an Ergo account's Claude Code "
            "sessions, run on it (they lose its sign-in).",
        ),
    ] = False,
) -> None:
    """Forget a managed account: its directory is kept beside itself as <n>.removed-<stamp>."""
    account = _resolve(slot)
    identity = core.identity(account)
    notes: list[str] = []
    try:
        moved = accounts_service.remove(account, notes=notes, force=force)
    except accounts_service.SessionsOnSlot as exc:
        fail(str(exc), error="sessions_on_slot", ref=slot)
    except accounts_service.LiveOnSlot as exc:
        fail(str(exc), error="agents_on_slot", ref=slot)
    except accounts_service.AccountsError as exc:
        fail(str(exc), error="not_removable", ref=slot)
    if get_state().json_output:
        typer.echo(
            json.dumps(
                {
                    "removed": account.slot,
                    "email": identity.email if identity else None,
                    "moved_to": str(moved),
                    "notes": notes,
                }
            )
        )
        return
    who = f" ({identity.email})" if identity else ""
    console = stdout_console()
    console.print(
        Text.assemble(
            ("✓ ", "green"),
            f"removed account {account.slot}{who} — its directory is kept at {moved}; "
            "delete it when you are sure",
        )
    )
    for note in notes:
        console.print(f"  · {note}", markup=False)


_TRUST_WORDS = {
    "trusted": "trusted now",
    "already": "already trusted",
    "skipped": "skipped",
    "failed": "NOT trusted",
}


@app.command("trust")
def trust(
    folder: Annotated[
        Path | None,
        typer.Argument(
            help="The folder to trust on every account (default: this one). In a git "
            "checkout its repository is trusted, as the agent's own yes there would.",
            show_default=False,
        ),
    ] = None,
    sync: Annotated[
        bool,
        typer.Option(
            "--sync",
            help="Instead: copy every folder any account trusts into every other account.",
        ),
    ] = False,
) -> None:
    """Trust a folder on every account at once, so no agent stops at the question.

    Claude Code and Codex ask "trust this folder?" once per account, and an agent on an
    account that was never asked waits there for a human. A launch copies the trust from
    any account of its agent that has it (`\\[accounts] share_trust`); this does it now,
    for every account. Only the folder's trust entry is written: in a Claude account's
    .claude.json, as a table appended to a Codex account's config.toml.

    An agent that runs a project's own code and asks nobody starts without that code until
    you trust the project. That yes is a person's alone: this asks you for it, at a terminal
    of your own. In a script, in a window of rlx's or run by an agent it changes nothing on
    those accounts; rlx asks you in its app instead.
    """
    if sync and folder is not None:
        fail("pass a folder, or --sync — not both", error="usage")
    if sync:
        changes, gone = accounts_service.sync_trust(ask=lambda agent: _no_person_here())
        _trust_report(changes, None, gone=gone)
        return
    target = (folder or Path.cwd()).expanduser()
    if not target.is_dir():
        fail(f"{target} is not a folder", error="no_such_folder", ref=str(target))
    scope, changes = accounts_service.trust_everywhere(
        target, ask=lambda agent: _ask_for_a_yes(agent, target)
    )
    _trust_report(changes, scope)


def _no_person_here() -> str | None:
    """Why no person can be asked here about a project's own code; ``None`` where one can."""
    if project_trust.run_by_an_agent():
        return project_trust.ONLY_A_PERSON
    if get_state().json_output:
        reason: str | None = "--json asks nothing"
    else:
        reason = not_interactive_reason()
    if reason is None and project_trust.in_a_window_of_rlx():
        reason = "this is a window of rlx's"
    return None if reason is None else f"{project_trust.ONLY_A_PERSON} ({reason})"


def _ask_for_a_yes(agent: str, folder: Path) -> str | None:
    """Ask the person at this terminal whether ``agent`` may run what ``folder``'s project brings:
    ``None`` for their yes, else why there is none."""
    reason = _no_person_here()
    if reason is not None:
        return reason
    console, label = stdout_console(), get_adapter(agent).label
    parts = project_trust.brings(agent, folder)
    if parts:
        console.print(f"{label} runs or follows this in {folder}:", markup=False)
        for part in parts:
            console.print(
                f"  {project_trust.one_line(part.name)}   {project_trust.one_line(part.what)}",
                markup=False,
                highlight=False,
            )
    else:
        console.print(f"{folder} brings nothing for {label} now.", markup=False)
    console.print(
        "Trust it only if you know who wrote it. What it brings later runs without a question. "
        "So does what turns up in the folders above it, until an agent's next start."
    )
    if typer.confirm(f"May every {label} agent there run it?", default=False):
        return None
    return "you did not say yes"


def _trust_report(
    changes: list[accounts_service.TrustChange],
    scope: claude_sharing.TrustScope | None,
    *,
    gone: int = 0,
) -> None:
    failed = any(change.outcome == "failed" for change in changes)
    if get_state().json_output:
        payload: dict[str, Any] = {
            "accounts": [
                {
                    "slot": change.account.slot,
                    "agent": change.account.agent,
                    "label": core.label(change.account),
                    "outcome": change.outcome,
                    "folders": list(change.folders),
                    "reason": change.reason,
                }
                for change in changes
            ]
        }
        if scope is not None:
            payload["folder"] = str(scope.folder)
            payload["trusted_as"] = scope.key
        else:
            payload["folders_gone"] = gone
        typer.echo(json.dumps(payload))
    else:
        console = stdout_console()
        if scope is not None:
            head = f"{scope.key} on every account that can hold it"
            if scope.key != claude_sharing.project_key(scope.folder):
                head += f" (it covers {scope.folder})"
        else:
            head = "every trusted folder on every account that can hold it"
        unanswered = dict.fromkeys(
            get_adapter(change.account.agent).label
            for change in changes
            if change.outcome == "skipped"
            and core.kind(change.account.agent).project_answers is not None
        )
        mark, style = ("✗ ", "red") if failed else ("✓ ", "green")
        if unanswered:
            head += f", but not for {', '.join(unanswered)}"
            mark, style = mark if failed else "! ", style if failed else "yellow"
        if scope is not None and all(change.outcome == "skipped" for change in changes):
            mark, style, head = "! ", "yellow", f"nothing was trusted: {scope.key}"
        console.print(Text.assemble((mark, style), head))
        for change in changes:
            words = _TRUST_WORDS[change.outcome]
            if scope is None and change.outcome == "trusted":
                words = f"{len(change.folders)} folder(s) trusted now: {', '.join(change.folders)}"
            line = f"  · {core.label(change.account)}: {words}"
            if change.reason:
                line += f" — {change.reason}"
            console.print(line, markup=False, style="red" if change.outcome == "failed" else None)
        if gone:
            console.print(
                f"  · {gone} trusted folder(s) no longer exist — not copied", markup=False
            )
    if failed:
        raise typer.Exit(1)


_SETTINGS_WORDS = {
    "shared": "shares it now",
    "already": "shares it",
    "merged": "has its own, with the plain claude's permissions merged in",
    "kept": "keeps its own",
    "unshared": "has its own copy now",
    "own": "has its own",
    "none": "has none",
    "failed": "FAILED",
}


@app.command("settings")
def settings(
    sync: Annotated[
        bool,
        typer.Option(
            "--sync",
            help="Link every managed account's settings.json to the plain claude's now "
            "(each one's own is kept beside it as settings.json.own-<stamp>); a Kimi or "
            "Ergo account takes the plain claude's permissions into its own instead.",
        ),
    ] = False,
    unshare: Annotated[
        bool,
        typer.Option(
            "--unshare",
            help="Give every linked account its own copy again, as it is now.",
        ),
    ] = False,
) -> None:
    """One settings.json for every account: the plain claude's, which the others link to.

    Bare, it shows what each managed account's settings.json is. Permissions, hooks,
    the model and the status line then change once for all; the logins stay apart —
    .claude.json and .credentials.json are never shared, and a settings.json that sets
    what decides a login (an API key, a token, a cloud provider) is never shared or
    replaced. A Kimi account's own settings.json is one of those: it takes the plain
    claude's permissions (allow, ask, deny, additionalDirectories) into its own instead,
    its own rules winning, and nothing else. `rlx config set accounts.share_settings true`
    relinks (and merges) at each launch.
    """
    if sync and unshare:
        fail("pass --sync or --unshare — not both", error="usage")
    refusal: str | None = None
    try:
        if sync:
            source, changes = accounts_service.share_settings()
        elif unshare:
            source, changes = accounts_service.unshare_settings()
        else:
            source, refusal, changes = accounts_service.settings_overview()
    except accounts_service.AccountsError as exc:
        fail(str(exc), error="not_shareable")
    sharing_on = accounts_service.accounts_settings().share_settings
    failed = any(change.outcome == "failed" for change in changes)
    if get_state().json_output:
        typer.echo(
            json.dumps(
                {
                    "source": str(source),
                    "share_settings": sharing_on,
                    "refusal": refusal,
                    "accounts": [
                        {
                            "slot": change.account.slot,
                            "label": core.label(change.account),
                            "outcome": change.outcome,
                            "kept": None if change.backup is None else str(change.backup),
                            "reason": change.reason,
                        }
                        for change in changes
                    ],
                }
            )
        )
    else:
        console = stdout_console()
        console.print(
            f"the plain claude's settings.json: {source} · relinked at each launch: "
            f"{'on' if sharing_on else 'off'}",
            markup=False,
        )
        if refusal is not None:
            console.print(f"  ⚠ cannot be shared: {refusal}", markup=False, style="yellow")
        if not changes:
            console.print(
                f"  · no managed accounts — `{prog.word()} accounts add` makes one", markup=False
            )
        for change in changes:
            line = f"  · {core.label(change.account)} {_SETTINGS_WORDS[change.outcome]}"
            if change.backup is not None:
                line += f" (its own kept as {change.backup})"
            if change.reason:
                line += f" — {change.reason}"
            console.print(line, markup=False, style="red" if change.outcome == "failed" else None)
    if failed:
        raise typer.Exit(1)


def _parts(value: str | None, flag: str) -> list[str]:
    """``memory,skills`` as parts, or a usage error naming the ones that exist: every part any
    agent's accounts share (``AgentAccounts.share_parts``), in the order they are declared."""
    known = accounts_service.share_part_names()
    if value is None:
        return []
    asked = [part.strip() for part in value.split(",") if part.strip()]
    unknown = [part for part in asked if part not in known]
    if unknown or not asked:
        raise typer.BadParameter(
            f"{', '.join(unknown) or '(none)'} — parts are {', '.join(known)}",
            param_hint=flag,
        )
    return [part for part in known if part in asked]


_PART_WORDS = {
    "linked": "linked to the {plain}'s",
    "already": "already shared",
    "unlinked": "unlinked",
    "restored": "its own restored",
    "refused": "left as it is",
    "failed": "failed",
    "shared": "shared",
    "own": "its own",
    "none": "none",
    "elsewhere": "linked elsewhere (not ours)",
    "merged": "merged",
}


def _part_word(change: accounts_service.PartChange) -> str:
    """What ``change`` did, in words; a link is to the plain home of the account's own agent."""
    plain = core.kind(change.account.agent).plain_label
    return _PART_WORDS[change.outcome].format(plain=plain)


def _share_help() -> str:
    """The ``share`` command's help, from what each agent's adapter declares
    (``AgentAccounts.share_parts``): its parts, the merged one's directory and which are
    experimental. Drawn as this module is imported, so from the agents this build has, as
    :func:`whose_account_help` is; an agent that declares no part is not named."""
    agents = [adapter.id for adapter in registered() if adapter.accounts is not None]
    declared = [
        f"{core.agent_label(agent)}: {', '.join(part.name for part in parts)}"
        for agent in agents
        if (parts := core.kind(agent).share_parts)
    ]
    merged = [
        (part.name, memory.root_name)
        for agent in agents
        for part in core.kind(agent).share_parts
        if part.how == "merge" and (memory := core.kind(agent).memory) is not None
    ]
    experimental = list(
        dict.fromkeys(
            part.name
            for agent in agents
            for part in core.kind(agent).share_parts
            if part.experimental
        )
    )
    paragraphs = [
        "What every account of an agent has in common, by the parts its agent declares.",
        ". ".join(declared) + ".",
    ]
    for name, root in merged:
        paragraphs.append(
            f"`{name}` gives every launch one auto-memory directory per project, under "
            f"~/.rlx/{root}/memory (merged from every account the first time)."
        )
    paragraphs.append(
        "The others make each managed account's entry a link to the plain home's, its own "
        "kept beside it as <entry>.own-<stamp> until --disable puts it back. A part an agent "
        "does not declare is skipped for it; one that is on applies to every agent that "
        "declares it, and --disable <part> is one switch for all of them."
    )
    if experimental:
        names = ", ".join(f"`{name}`" for name in experimental)
        paragraphs.append(
            f"{names} {'is' if len(experimental) == 1 else 'are'} experimental: what it links "
            "can be one account's alone (a login, a plugin store)."
        )
    paragraphs.append(
        "Transcripts are never shared: a session moved to another account resumes by its path."
    )
    return "\n\n".join(paragraphs)


@app.command("share", help=_share_help())
def share(
    enable: Annotated[
        str | None,
        typer.Option(
            "--enable",
            help="Parts to share, comma-separated (`--status` shows each account's).",
            metavar="PARTS",
        ),
    ] = None,
    disable: Annotated[
        str | None,
        typer.Option(
            "--disable", help="Parts to stop sharing; each slot's own comes back.", metavar="PARTS"
        ),
    ] = None,
    status: Annotated[
        bool, typer.Option("--status", help="What every account holds; change nothing.")
    ] = False,
) -> None:
    on = _parts(enable, "--enable")
    off = _parts(disable, "--disable")
    if set(on) & set(off):
        fail("a part can be enabled or disabled, not both", error="usage")
    changes: list[accounts_service.PartChange] = []
    with expected_config_write_errors():
        if on:
            changes += accounts_service.enable_share(on)
        if off:
            changes += accounts_service.disable_share(off)
    held = accounts_service.share_status() if status or not (on or off) else []
    knobs = accounts_service.accounts_settings()
    failed = any(change.outcome == "failed" for change in changes)
    try:
        memory_dir: str | None = str(accounts_service.shared_memory_root())
    except ValueError:  # no agent here has a part that is merged
        memory_dir = None
    if get_state().json_output:
        typer.echo(
            json.dumps(
                {
                    "share": list(knobs.share),
                    "memory_dir": memory_dir,
                    "changes": [change.as_json() for change in changes],
                    "status": [change.as_json() for change in held],
                }
            )
        )
    else:
        console = stdout_console()
        console.print(f"shared: {', '.join(knobs.share) or 'nothing'}", markup=False)
        for change in [*changes, *held]:
            line = f"  · {core.label(change.account)} {change.part}: {_part_word(change)}"
            if change.detail:
                line += f" ({change.detail})"
            style = (
                "red"
                if change.outcome == "failed"
                else ("yellow" if change.outcome in ("refused", "elsewhere") else None)
            )
            console.print(line, markup=False, style=style)
    if failed:
        raise typer.Exit(1)


ListOnlyOpt = Annotated[
    bool,
    typer.Option(
        "--list",
        help="Only say which workspace the login is on and which it may switch to; open nothing.",
    ),
]


def _workspace_rows(found: Sequence[kimi_accounts.Workspace]) -> list[str]:
    rows: list[str] = []
    for each in found:
        kind = "Business workspace" if each.business else "personal workspace"
        state = " (disabled by Kimi)" if each.disabled else ""
        rows.append(f"  {'●' if each.current else '○'} {each.name} · {kind}{state}")
    return rows


def _workspace_json(
    account: ClaudeAccount, profile: kimi_accounts.Profile | None, ref: str
) -> dict[str, Any]:
    refused = kimi_accounts.no_kimi_code(account, ref=ref)
    return {
        "account": _account_json(account),
        "plan": profile.plan if profile is not None else None,
        # ``null`` while unread (``/workspaces`` failed, or answered in a shape Kimi Code's own
        # reader refuses); ``[]`` when Kimi listed none.
        "workspaces": None
        if profile is None or profile.workspaces is None
        else [
            {"kind": w.kind, "name": w.name, "current": w.current, "disabled": w.disabled}
            for w in profile.workspaces
        ],
        "no_kimi_code": None if refused is None else {"why": refused.why, "fix": refused.fix},
    }


def _on_now(account: ClaudeAccount, ref: str) -> kimi_accounts.Profile | None:
    """Read the login's workspaces again (``/me`` and ``/workspaces``, rlx's own reads) and say
    which it is on, on which plan, and whether it has Kimi Code there."""
    accounts_service.refresh_profile(account, force=True)
    profile = kimi_accounts.current_profile(account)
    if profile is None:
        stderr_console().print(
            "Kimi did not say which workspace the login is on (its token may have expired: "
            "a Kimi Code session renews it)",
            markup=False,
            style="yellow",
        )
        return None
    console = stderr_console()
    on = profile.workspace
    if profile.workspaces is None:
        where = "a workspace rlx could not read"
    else:
        where = on.name if on is not None else "a workspace Kimi did not name"
    console.print(
        f"{core.label(account)} ({profile.name}) is on {where} · plan {profile.plan or _DASH}",
        markup=False,
    )
    if profile.workspaces is None:
        console.print(
            "  Kimi did not list this login's workspaces to rlx (its /workspaces read failed, or "
            "answered in a shape Kimi Code's own reader refuses). That says nothing of a "
            "Business seat: Kimi Code's /workspace lists them itself.",
            markup=False,
            style="yellow",
        )
    for row in _workspace_rows(profile.workspaces or ()):
        console.print(row, markup=False)
    refused = kimi_accounts.no_kimi_code(account, ref=ref)
    if refused is not None:
        console.print(
            f"  no Kimi Code — {refused.why}. fix: {refused.fix}", markup=False, style="yellow"
        )
    return profile


@app.command("workspace", context_settings=SLOT_ARGS)
def workspace_(ref: SlotRef, list_only: ListOnlyOpt = False) -> None:
    """Put a Kimi Code login on another workspace: a Kimi Business one, or its personal one.

    A Kimi Code sign-in is for one workspace. Kimi Code's own ``/workspace`` switches it, in a
    session: this opens Kimi Code in the slot's home (the plain one too); type ``/workspace``
    there, pick the workspace, and quit Kimi Code. rlx then says which workspace and plan the
    login is on. ``--list`` (and ``--json``) only say it.
    """
    account = _resolve(ref)
    if core.kind(account.agent).profile is None:  # no profile, no workspace (SlotProfile)
        fail(
            f"{core.label(account)} is {core.with_article(core.agent_label(account.agent))} "
            "account: only a Kimi Code login is on a workspace",
            error="usage",
            ref=ref,
        )
    named = accounts_service.ref_for(account)
    if not kimi_accounts.signed_in(account):
        fail(
            f"{core.label(account)} has no Kimi Code sign-in — sign in first: "
            f"{prog.words('accounts', 'run', named, 'login')}",
            error="not_signed_in",
            ref=ref,
        )
    if get_state().json_output:
        accounts_service.refresh_profile(account, force=True)
        current = kimi_accounts.current_profile(account)
        typer.echo(json.dumps(_workspace_json(account, current, named)))
        return
    before = _on_now(account, named)
    if list_only:
        return
    listed = before.workspaces if before is not None else None
    if listed is not None and not any(w.business for w in listed):
        # Only a list Kimi answered says there is no Business workspace; an unread one opens
        # Kimi Code all the same, whose own /workspace reads the list.
        stderr_console().print(
            "Kimi lists no Kimi Business workspace for this login, so Kimi Code's /workspace has "
            "nothing to switch to. A Business seat comes from the workspace's admin inviting this "
            "Kimi account; sign in with the account the seat is for.",
            markup=False,
        )
        return
    choices = tuple(w.name for w in listed or () if w.business and not w.current and not w.disabled)
    reason = not_interactive_reason()
    if reason is not None:
        fail(
            f"accounts workspace opens Kimi Code and needs an interactive terminal ({reason}) — "
            "run it in a terminal, or open Kimi Code yourself: "
            f"{prog.words('accounts', 'run', named)}, then {kimi_accounts.switch_steps(choices)}",
            error="not_a_tty",
            detail=reason,
        )
    stderr_console().print(
        f"Kimi Code opens now on {core.label(account)}: {kimi_accounts.switch_steps(choices)}. "
        "rlx then reads the workspace it is on.",
        markup=False,
    )
    try:
        accounts_service.run_session(account, ())
    except accounts_service.ClaudeNotInstalled as exc:
        _fail_not_installed(exc, account.agent)
    after = _on_now(account, named)
    if (
        after is not None
        and before is not None
        and after.workspaces is not None
        and before.workspaces is not None
        and after.workspace == before.workspace
    ):
        stderr_console().print(
            f"The login is still on the same workspace — to switch, run this again and "
            f"{kimi_accounts.switch_steps(choices)}",
            markup=False,
            style="dim",
        )


def _exec(binary: str, argv: list[str], env: dict[str, str]) -> None:
    """Replace this process with the agent (indirection so tests can intercept). Recorded
    first, as `rlx launch` records its own, so the home's move does not run under the agent
    on its account (#31; the reviewer's round-3 MAJOR 1)."""
    if sys.platform != "win32":
        from aisquare.core import launchers

        launchers.execing(Path(binary).stem, command="accounts run")
    os.execve(binary, argv, env)


def run(ctx: typer.Context, slot: SlotRef) -> None:
    """Open the agent on one account — what a c1/c2 alias did. Extra arguments go to it.

    ``claude`` on a Claude slot, ``codex`` on a Codex one (``run <n> login --device-auth``
    is the Codex sign-in the Accounts page opens).
    """
    if get_state().json_output:
        fail(
            "accounts run hands the terminal to Claude Code and has no --json form",
            error="no_json_form",
        )
    account = _resolve(slot)
    try:
        binary = accounts_service.startable(account.agent)
    except accounts_service.ClaudeNotInstalled as exc:
        _fail_not_installed(exc, account.agent)
    try:
        core.ready_home(account)
    except (ValueError, OSError) as exc:
        fail(str(exc), error="agent_configuration", ref=slot)
    identity = core.identity(account)
    sign_in = core.sign_in_of(account).args
    unsigned = (
        f"run it with `{' '.join(sign_in)}`"
        if sign_in
        else f"{core.agent_label(account.agent)} will ask"  # its TUI's own sign-in
    )
    who = identity.email if identity else f"not signed in yet — {unsigned}"
    stderr_console().print(
        Text.assemble(
            f"Opening {get_adapter(account.agent).binary} as ",
            (core.label(account), "bold"),
            f" ({who})…",
        ),
    )
    for note in accounts_service.share_for_launch(account=account):
        stderr_console().print(f"accounts: {note}", style="dim")
    try:
        start, env = accounts_service.by_hand(account, [binary, *ctx.args])
    except (ValueError, OSError) as exc:
        fail(str(exc), error="agent_configuration", ref=slot)
    works_in = start.works_in or Path.cwd()
    held_notes = list(start.notes)
    if account.managed and (start.folder is None or start.works_in or start.folder == works_in):
        held_notes += accounts_service.held_back(
            get_adapter(account.agent), works_in, account.config_dir
        )
    for note in held_notes:
        stderr_console().print(f"accounts: {note}", style="dim", markup=False)
    # Its credentials for every command it runs are left out (session_env), as by `rlx launch`.
    from aisquare.services import agent_launch

    adapter = get_adapter(account.agent)
    held = held_secrets(adapter.capabilities.tool_child_secrets, os.environ)
    for note in agent_launch.tool_child_secrets_note(adapter, held):
        stderr_console().print(f"accounts: {note}", style="dim", markup=False)
    # The one provider rewrite `rlx launch` and the fleet run through, keyed on the slot this
    # environment runs on (account_provider.on_provider): both ways, from a Kimi pane onto an
    # Anthropic slot the Kimi session's base URL, model pins and logins stay behind; onto a
    # Kimi slot no Anthropic login or tracing header goes with it, the permission mode whose
    # check is Anthropic's own stands aside, every --model is a Kimi id (or refused here,
    # before anything starts), every --effort on Kimi's scale, and thinking stays on.
    routed = account_provider.in_env(env, account.agent, known=account)
    try:
        # The pane's routing is told by the environment this ran in, whose base URL `env` has
        # lost with the tracing variables (`session_env`): never by a model id alone, which
        # may be an operator's own gateway's alias (#824's review, MINOR 5).
        rewritten = account_provider.on_provider(
            start.argv, env, routed, agent=account.agent, inherited=os.environ
        )
    except claude_kimi.ModelRefused as exc:
        fail(str(exc), error="agent_configuration", ref=slot)
    for note in rewritten.notes:
        stderr_console().print(f"accounts: {note}", style="dim", markup=False)
    # An agent like any rlx starts, whose board commands its slot's rules allow: they read a
    # file they are named only in its tree (`agent_launch.name_tree`, #103), and act only as
    # its own session (`team.scope_to_launch`). So it gets a launch id of its own, as
    # `agent_launch.launch_identity` gives one, which its first hook binds its session to
    # (`core.agent_sessions.bind_launch_session`): with its tree and none, every `--as` and
    # task it named was refused for good (#824's review, MAJOR 1). The agent is exec'd in
    # this process, so its pid is this one, and a tool shell's variables it inherited would
    # read its own hooks as a nested child's (`agent_sessions.own_process`).
    env["AISQUARE_LAUNCH_ID"] = str(uuid.uuid4())
    env[LAUNCH_PID_ENV] = str(os.getpid())
    capabilities = get_adapter(account.agent).capabilities
    for name in (capabilities.tool_shell_env, *capabilities.tool_shell_vars):
        if name is not None:
            env.pop(name, None)
    agent_launch.name_tree(env, works_in)
    binary = agent_launch.go_to(start, binary)
    _exec(binary, rewritten.argv, env)


app.command(
    "run",
    cls=PassthroughCommand,
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)(run)
