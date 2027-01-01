"""The Accounts page: the AISquare sign-in on top, the coding agents' accounts under it.

docs/plans/claude-accounts.md. Two halves, one page:

- **AISquare** — the session ``aisquare login`` stores, read through
  ``services.iam``. *Sign in* runs the same device grant the terminal runs,
  as a native card rather than a pane: the one-time code and the link appear
  here, the browser is opened when one can reach the user, and a thread
  worker polls (``services.device_flow``) until the approval lands or *Cancel*
  is pressed. *Sign out* revokes and forgets, as ``aisquare logout`` does. Hidden while
  ``ui.tui_login.TUI_LOGIN`` is off, as it ships: nothing of it is drawn, the stored
  session is not read and no credits are asked for.
- **Coding agent accounts** — ONE table (:data:`LAYOUT`) of every agent's slots, in the
  one priority order a launch that names no agent picks its agent from (owner, PR #113):
  one aligned row per slot that ``services.claude_accounts`` knows, in priority order:
  *↑*/*↓*, the slot, the account behind its agent's two-letter mark (its email, or its alias
  with the email after it), its session, week and month windows (a bar and the percent USED,
  ``no 5h limit`` for a plan with a week alone, and on the cell's second line when it resets,
  the clock time on hover; or ``!`` and why in words across them when there is no reading,
  :data:`PROBLEM_COLUMN`, whose tooltip says the whole of it and what to do), then the plan
  and the row's action (*Log in*; a Kimi or Ergo account's *Replace key*). The month column is
  there only while such an account is listed (``services.claude_accounts.month_column``); an
  Ergo account, paid per token, reads its estimated dollars there and in its session cell. Narrower
  than the whole line (:data:`NARROW_LAYOUT`), the table leaves out the slot and the action,
  which the name's tooltip and the row's ⋯ hold, and fits a 120-column terminal.
  *+ Add Claude Code account* (#106) makes a fresh slot and opens Claude Code's own login in a
  tmux window rendered right here (a ``TerminalPane``); the view polls the slot's
  directory and, the moment Claude Code has written a login into it, records
  the account, installs aisquare's hooks and closes the window. *Log in* on a row does the same for
  that slot when it has no login or its token is missing, expired or rejected
  (:func:`needs_login`) — then the window waits for a NEW login, not the stale
  one on disk. Nothing is typed for the user and nothing is written into
  Claude Code's files. Its ▾ lists every kind of account, installed or not
  (:func:`account_kinds`): Claude Code, Codex, Kimi Code (a Claude Code account on a Kimi Code
  Console key, ``ui.kimi_dialog``) and Amazon Ergo (one on an Amazon Bedrock API key,
  ``ui.provider_dialog``): a key each, no sign-in window. A kind chosen there starts
  its add at once and is the button's own from then on (*+ Add Codex account*), in the next
  start of the app too (:data:`ADD_KIND_KEY`). A kind whose agent is not installed says how to
  install it, calmly, and makes nothing.
- **Codex** — rows in the same table for every Codex slot (slot 0 is the plain
  ``codex``; managed slots share the one ladder), added from the add button's ▾. The usage
  is what the account's own sessions recorded — read offline from its rollouts, never
  over the network — so a row says how old that reading is. Its *Add* (and *Log
  in*) opens ``codex login --device-auth`` in the slot's ``CODEX_HOME`` (``accounts run
  <n> login --device-auth``) in the same watched pane, and the account is recorded, hooks and
  all, the moment ``auth.json`` lands.
- **Arranging** (#145) — each row carries *↑*/*↓* and *Disable*/*Enable*: the
  priority order (one across agents: *↑* moves a Codex account past a Claude one),
  whose first enabled, signed-in row is the machine default a launch picks when nothing
  more specific says (#8 on the board), and whether the slot may be picked at all. The
  name — the alias ``--account``, the board and the row say, any text the operator
  likes — is renamed in place: double-click it (or Enter / F2 on
  the row) and it becomes a field prefilled with it; Enter or leaving the
  field saves (blank clears it), Esc closes it untouched, and a name the
  service refuses keeps the field open to correct. All of them write the
  registry through ``services.claude_accounts`` exactly as ``aisquare accounts
  move|disable|alias`` do; the page lists the slots in priority order.

**The view holds no state that matters** (fleet-tui plan §2). The shell hands
it a fresh ``AccountsOverview`` on every refresh; what the view owns is the
transient — a sign-in in flight, a usage fetch — and the usage numbers, which
are the one thing here that costs a request: they are read through the shared
five-minute cache (``cached_usage``), so an account is asked at most once every
:data:`USAGE_SECONDS` however often the page is opened, and only while it is on
screen; *↻ Refresh usage* asks every account now, and the line beside it says
how old the readings are — the last ones actually READ, and when a later try
failed, that too.

Every visible string is ``rich.text.Text`` built with ``append``: an email,
a path and a server's reason are DATA (CONTRIBUTING: no markup in data).
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import threading
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, NamedTuple

from rich.cells import cell_len
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.geometry import Region
from textual.message import Message
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Button, Checkbox, Input, Static
from textual.worker import Worker, WorkerState

from aisquare.cli.common import format_reset, local_time
from aisquare.cli.ui import adopt_picker, icons, names, tui_login
from aisquare.cli.ui.one_model_block import OneModelBlock
from aisquare.cli.ui.save_model import UNDO_BINDING, SavesAsYouGo
from aisquare.cli.ui.terminal import InPlaceField, TerminalPane
from aisquare.cli.ui.theme import OutlinedCheckbox
from aisquare.cli.ui.ticks import while_running
from aisquare.core import agents as agent_core
from aisquare.core import browser, paths
from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import claude_provider, get_adapter, mark_of, stage_mark_of
from aisquare.core.agent_adapters.claude_provider import ERGO as ERGO_NAME
from aisquare.core.config import FleetSettings, Key
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxError, TmuxServer
from aisquare.models import (
    MONTH_WINDOW,
    SESSION_WINDOW,
    WEEK_WINDOW,
    AccountsOverview,
    ClaudeAccount,
    ClaudeAccountStatus,
    ClaudeIdentity,
    ClaudeInstall,
    ClaudeUsage,
    ProjectInfo,
    SignIn,
    StatuslineSession,
    UsageCause,
    UsageTrend,
)
from aisquare.services import auth as auth_service
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import credits as credits_service
from aisquare.services import destinations, device_flow, iam
from aisquare.services import fleet as fleet_service
from aisquare.services import project as project_service
from aisquare.services import settings as settings_service
from aisquare.services.claude_accounts import AccountKey, AutoPlace, AutoUsage, account_key
from aisquare.services.credits import WorkspaceCredits

if TYPE_CHECKING:
    from aisquare.cli.ui.account_menus import AccountKind

USAGE_SECONDS = accounts_service.USAGE_MAX_AGE_SECONDS
"""How old a usage reading gets before the page asks again: the shared cache's five minutes."""
TICK_SECONDS = 60.0
"""How often the page looks while on screen: the "last refreshed" line, the credits, and
the usage through the cache, which asks an account only once its reading is
:data:`USAGE_SECONDS` old. A tick of :data:`USAGE_SECONDS` against a cache of the same
age drifts: it lands a moment before the reading turns five minutes old, is served it,
and asks five minutes later — ten between readings."""
LOGIN_POLL_SECONDS = 1.0
"""How often a sign-in window's directory is checked for a landed login."""

USAGE_WORKER = "accounts-usage"
CREDITS_WORKER = "workspace-credits"
SIGN_IN_WORKER = "aisquare-sign-in"
SIGN_OUT_WORKER = "aisquare-sign-out"
COMPLETE_WORKER = "claude-complete-sign-in"
LOGIN_OPEN_WORKER = "claude-sign-in-open"
"""Reads the login a *Log in* is opened over (``login_fingerprint``) before its window opens:
on macOS a Keychain read, a subprocess, and never one on the UI thread."""
LOGIN_POLL_WORKER = "claude-sign-in-poll"
"""A sign-in window's poll: whether the login landed (``sign_in_landed``), off the UI thread."""
ABANDON_WORKER = "claude-abandon-sign-in"
"""Settles a fresh slot whose sign-in was cancelled: kept and wired if its login landed after
all (asked afresh), else discarded (``settle_sign_in``)."""
REMOVE_WORKER = "claude-remove"
ARRANGE_WORKER = "claude-arrange"
RENAME_WORKER = "claude-rename"
SESSIONS_WORKER = "machine-sessions"
AUTO_USAGE_WORKER = "accounts-auto-usage"
"""Reads ``[accounts]`` and, while automatic usage management is on, the live fleet: the tick
as the file holds it and the line under it (``read_auto_usage``), off the UI thread."""
AUTO_USAGE_LABEL = "Automatic usage management"
AUTO_USAGE_TIP = (
    "Spends first the allowance that resets soonest, so it is used rather than lost: each "
    "coding agent's account whose week resets next, unless its five hours are nearly used. "
    "Best with several accounts whose weeks reset on different days."
)
"""The tick's tip (OA10)."""
AUTO_ORDER_NOTE = (
    "Automatic usage management sets each agent's order: 1 is used first, the next once it is "
    "full or has its share of agents. — is not used now."
)
"""What the table's order means while the tick is on, in :data:`ORDER_NOTE`'s place, and in no
more rows than it."""
AUTO_ORDER_NOTE_AGENTS = (
    "Your order picks the agent: the first with room. Automatic usage management orders each "
    "agent's accounts, 1 first. — is not used now."
)
""":data:`AUTO_ORDER_NOTE` where the table lists accounts of more than one agent: which one a
launch that names none runs is the person's order's (``claude_accounts.agent_pick``)."""
AUTO_ORDER_MOVE = (
    "Automatic usage management is on, so rlx orders each agent's accounts. Untick it to move one."
)
"""What *↑*/*↓* say while the tick is on: they move nothing."""
ADOPT_LIST_WORKER = adopt_picker.ADOPT_LIST_WORKER
"""Reads the conversations *Adopt a conversation…* offers: ``adopt_picker.AdoptFlow``'s."""
ADOPT_WORKER = adopt_picker.ADOPT_WORKER
"""Adopts the one picked, a fleet spawn, so a writer: ``adopt_picker.AdoptFlow``'s."""
"""Reads the sessions the status line reported (``statusline_sessions``): files and a store."""
SESSIONS_WINDOW = timedelta(minutes=15)
"""How recent a session's report must be for *Sessions on this machine* (#287, 2c)."""


def machine_sessions_text(sessions: Sequence[StatuslineSession], now: datetime) -> Text:
    """*Sessions on this machine*: each Claude Code session whose status line reported in
    :data:`SESSIONS_WINDOW`, as ``accounts sessions`` lists them: its account, short id, cwd,
    model, context and five-hour use, how long ago, and its fleet label. Hand-launched ones
    and ones outside any project too; with none, how to make them report."""
    text = Text("Sessions on this machine", style="bold")
    if not sessions:
        text.append(" — none reported in the last 15 min", style="dim")
        return text
    for session in sessions:
        age = max(int((now - session.updated_at).total_seconds()), 0)
        ago = f"{age}s" if age < 60 else f"{age // 60}m" if age < 3600 else f"{age // 3600}h"
        text.append("\n")
        text.append(session.account or session.config_dir or "not ours", style="bold")
        parts = [session.session_id[:8], session.cwd or "—", session.model or "—"]
        if session.context_percent is not None:
            parts.append(f"ctx {round(session.context_percent)}%")
        if session.session_percent is not None:
            parts.append(f"5h {round(session.session_percent)}%")
        parts.append(f"{ago} ago")
        text.append(" · " + " · ".join(parts))
        if session.fleet_label:
            text.append(f" · {session.fleet_label}", style="cyan")
    return text


_TONES = {"ok": "green", "warn": "yellow", "error": "bold red"}
"""A notice's tone → its style; anything else is dim."""

_BAR_CELLS = 5
_WARN_AT = 50.0
_HOT_AT = 80.0

SessionReader = Callable[[], "iam.Session | None"]


class _RenameWrite(NamedTuple):
    """A *Rename* write in flight: its row's key (``AccountRow.key``), the text the field said
    when Enter sent it, and which opening of that field sent it (``AccountRow.openings``)."""

    key: str
    submitted: str
    opening: int


class _Renamed(NamedTuple):
    """What a *Rename* write reports: the account as the service stored it, and the notice; the
    name it replaced, and whether it was Undo's (M5)."""

    account: ClaudeAccount
    said: str
    previous: str | None = None
    undoing: bool = False


@dataclass
class _Saved:
    """A name this page saved that the frames may not show yet (``AccountsView._settle_saved``)."""

    alias: str | None
    outlived: bool = False
    """A new frame has disagreed once: the read in flight when the write landed."""


class SignOutOutcome(NamedTuple):
    """What *Sign out* did: the keys the CLI had minted (#142), then the session."""

    keys: destinations.MintedKeysForgotten
    session: auth_service.SignedOut


def _sign_out(session: iam.Session) -> SignOutOutcome:
    """*Sign out*, off the UI thread: ``aisquare logout``'s two steps, in its order.

    The ingest keys the CLI minted go with the sign-in that obtained them, as
    ``logout`` takes them, and first: their revoke takes the session's Bearer.
    This button revoked the session alone, so every minted key outlived it —
    in its file, bound, and live on the server (review of #172).
    """
    keys = destinations.forget_minted_keys(session)
    return SignOutOutcome(keys=keys, session=auth_service.sign_out(session))


class AccountsChanged(Message):
    """Something on the page changed what the sidebar summarises — an account added, a sign-in."""


class UsageRead(Message):
    """The page's usage read landed (a tick, or *↻ Refresh usage*): the sidebar's status line
    reads the same cache again now, at no request, rather than at its next minute."""


class SignInLanded(Message):
    """A Claude Code sign-in the page watched landed and was wired: ``slot`` holds it, and
    ``ref`` names it (``codex:5`` where two agents' accounts hold the number). The shell
    goes back to where it was started from, or names the next step (#286). ``held`` is the
    account where no launch takes it by itself until it is enabled (``core.needs_opt_in``):
    that comes first, and the page posts this again, without it, once a frame has it enabled."""

    def __init__(
        self, slot: int, ref: str | None = None, *, held: ClaudeAccount | None = None
    ) -> None:
        self.slot = slot
        self.ref = ref if ref is not None else str(slot)
        self.held = held
        super().__init__()


class SignInAbandoned(Message):
    """A sign-in the page started ended with no login to use — cancelled, its window closed,
    it never opened, or its account was removed before it was enabled: the shell drops where it
    would have gone back to."""


class WelcomeRequested(Message):
    """The next step's *Go to Welcome* (``w``)."""


@dataclass(frozen=True)
class NextStep:
    """The one thing to do after a sign-in that came from nowhere in particular (#286)."""

    text: str
    welcome: bool = False
    """Whether the step is Welcome's: the line offers *Go to Welcome*."""
    enable: SignInLanded | None = None
    """The sign-in whose account is to be enabled first: the line offers *Enable*."""


def enable_step(landed: SignInLanded) -> NextStep:
    """The step after the sign-in of an account that waits to be enabled: without it, *Start
    manager* and *Spawn agent* pass it by. It names the account, as another one's notice may come
    to stand over it. In two lines, which leave room for its button in an 80-column window."""
    return NextStep(
        f"Next: enable slot {landed.ref},\nor rlx never picks it by itself", enable=landed
    )


def next_step(projects: Sequence[ProjectInfo], managed: Collection[str]) -> NextStep:
    """The step after a sign-in, from the shell's frame — derived, never stored.

    ``projects`` are the listed ones, in the sidebar's order; ``managed`` the ids of those
    with a live manager. No project: add one. None of them managed: start the first one's
    manager, which Welcome walks through. Otherwise the fleet is up: spawn an agent, with the
    sidebar's one *Spawn agent* (at the top, under the logo: the dialog asks the project).
    """
    if not projects:
        return NextStep("Next: add a project (+ at the top-left)")
    if not any(project.id in managed for project in projects):
        name = project_service.display_name(projects[0])
        return NextStep(f"Next: open {name} and press Start {names.said('manager')}", welcome=True)
    return NextStep(
        f"Next: {icons.SPAWN_ICON} Spawn agent"
    )  # the sidebar's own action, as it reads


# --- pure helpers (unit-testable without a running app) ----------------------------------


def read_session() -> iam.Session | None:
    """The stored (or environment) AISquare session; ``None`` when absent or unreadable."""
    try:
        return iam.current_session()
    except iam.IamError:
        return None


def aisquare_status_text(session: iam.Session | None) -> Text:
    """``✓ Signed in as me@… · api.aisquare.studio · expires Dec 3, 2026``, or why not."""
    if session is None:
        return Text("Not signed in — sign in to link this machine to your AISquare account.")
    text = Text()
    text.append("✓ ", style="green")
    if session.source == "env":
        text.append(f"token from {iam.TOKEN_ENV_VAR}")
    else:
        text.append("Signed in as ")
        text.append(session.email or session.sub or "you", style="bold")
    text.append(f" · {_host(session.api_url)}", style="dim")
    if session.expires_at is not None:
        text.append(f" · expires {local_time(session.expires_at):%b %d, %Y}", style="dim")
    return text


def grant_text(grant: iam.DeviceAuthorization, *, opened: bool | None) -> Text:
    """The device-flow card while waiting: the code first, then the link, then what happened."""
    text = Text()
    text.append("Your one-time code: ")
    text.append(grant.user_code, style="bold")
    text.append("\nCheck that the browser shows the same code before you approve.\n")
    text.append(grant.verification_uri_complete, style="underline")
    if opened is True:
        text.append("\nOpening your browser… waiting for the approval.", style="dim")
    elif opened is False:
        text.append("\nNo browser opened here — visit the link on any device.", style="dim")
    else:
        text.append("\nWaiting for the approval in the browser.", style="dim")
    return text


def usage_bar(percent: float) -> Text:
    """``▮▮▯▯▯ 12%`` — five cells, coloured by how close the window is to its limit."""
    clamped = max(0.0, min(100.0, percent))
    # Half rounds UP (50 % is three cells, 90 % is five): a bar that under-reads
    # near the limit is the one reading that matters, and Python's round() would
    # give 4.5 → 4.
    filled = math.floor(clamped / 100 * _BAR_CELLS + 0.5)
    style = "green" if clamped < _WARN_AT else "yellow" if clamped < _HOT_AT else "bold red"
    text = Text()
    text.append("▮" * filled + "▯" * (_BAR_CELLS - filled), style=style)
    text.append(f" {clamped:.0f}%", style=style)
    return text


def credits_text(readings: list[WorkspaceCredits], *, now: datetime | None = None) -> Text:
    """One line per destination workspace (#143): ``acme [low]  run today ▮▮▮▮▯ 76% · resets …``.

    The same bars as the Claude rows below — used, not remaining, so the two
    halves of the page read alike — and ``unlimited`` where the API says ``-1``.
    The server's band follows the name when it is not ``ok``: FIRST, because
    the line does not wrap and the page's width cuts what comes last — as a
    suffix it was the part a 140-column terminal never showed (review of
    #173, round 1).
    """
    text = Text(no_wrap=True, overflow="ellipsis")
    for index, reading in enumerate(readings):
        if index:
            text.append("\n")
        text.append(reading.workspace_name, style="bold")
        if reading.state and reading.state != "ok":
            tone = "bold red" if reading.state == "exhausted" else "yellow"
            text.append(f" [{reading.state}]", style=tone)
        text.append("  ")
        if not reading.available:
            text.append(f"credits: {reading.reason or 'unavailable'}", style="dim")
            continue
        spans: list[Text] = []
        for pool in ("run", "build"):
            for span, word in (("daily", "today"), ("monthly", "month")):
                window = reading.window(pool, span)
                if window is None:
                    continue
                # The label is dim, the piece is not: a style handed to
                # ``Text(...)`` covers everything appended after it, and the
                # bar would draw faded beside the Claude rows' bars.
                piece = Text()
                piece.append(f"{pool} {word} ", style="dim")
                percent = window.percent
                if percent is None:  # the API's -1 only; a zero allowance is a full bar
                    piece.append("unlimited", style="dim")
                else:
                    piece.append_text(usage_bar(percent))
                    piece.append(_resets(window.resets_at, now=now), style="dim")
                spans.append(piece)
        if spans:
            text.append_text(Text("  ").join(spans))
        else:
            text.append("no pools reported", style="dim")
    return text


def _read_credits(session: iam.Session) -> list[WorkspaceCredits]:
    """Off the UI thread: every destination workspace of this session's host, one reading each.

    Distinct by workspace — two projects pointed at the same workspace share a
    balance and a request. A forgotten project's destination is read too, as
    ``doctor --live`` reads it: a launch in that root still traces into its
    workspace. Fails open: a store that cannot be read shows no credits line,
    and the rest of the page is untouched.
    """
    if not paths.db_path().exists():
        return []
    try:
        with store_session() as store:
            destinations = store.project_destinations()
    except Exception:
        return []
    readings: list[WorkspaceCredits] = []
    seen: set[int] = set()
    for destination in destinations:
        if destination.workspace_id in seen:
            continue
        reading = credits_service.for_destination(session, destination)
        if reading is None:
            continue  # another host than the session's: not this session's to ask
        seen.add(destination.workspace_id)
        readings.append(reading)
    return readings


def _resets(when: datetime | None, *, now: datetime | None = None) -> str:
    """`` · resets in 3h 10m (18:00)`` — ``cli.common.format_reset``, the one formatter (#152)."""
    return "" if when is None else f" · resets {format_reset(when, now=now)}"


class Column(NamedTuple):
    """One column of the Claude accounts table: its key, its header and its width in cells."""

    key: str
    title: str
    width: int


COLUMNS: tuple[Column, ...] = (
    Column("slot", "#", 2),
    Column("agent", "agent", 2),
    Column("name", "account", 24),
    Column("session", "session used", 16),
    Column("week", "week used", 10),
    Column("month", "month used", 10),
    Column("plan", "plan", 10),
)
"""The table's data columns, left to right; the header and every row are cut from them.

The account is named by its email (the 0.10.2 UX audit's Q1): the name's column says the
alias the operator gave it, else the email it is signed in as, else its built-in name
(``accounts_service.display_name``), and an aliased account's email follows its alias, dim.
So there is no column of its own for the email: 0.10.1's ``signed in as`` said it beside a
name that said ``account 2``.

The ``agent`` cell is not a column of its own: it is the first word of the name's column
(:func:`agent_marks`: ``✻`` and ``>_``, two cells each once padded), whose cells it shares
with the name, and only when the table lists the accounts of more than one agent
(:func:`marks_shown`). So a table of one agent's accounts, a Claude-only machine's, has no
mark; with both agents' the mark takes two cells and a space, and a name longer than the
rest ends in ``…`` with the whole in its tooltip.

**Every row is two lines tall** (the owner's pick on #106, 2026-12-04): each window's cell
says its bar and percent USED on the first line and when it resets on the second, ``↻ 3h 10m``
(:func:`_window_cells`: the distance alone, the clock time on hover, :func:`reset_tooltip`),
so the session, the week and the month of every agent's accounts read alike in three narrow
columns, with no resets columns beside them and no line under a row. A window an account's
plan does not have reads a dim ``—`` (a Kimi Code plan's week, a Claude or Codex plan's
month). The month column is there once a Kimi account is listed
(``accounts_service.month_column``); a machine without one shows the columns it always did.

Fixed widths, so a column starts at the same x on every row whatever its values: a value too
long for its cell ends in ``…`` and never wraps (the whole text is the cell's tooltip). The
session's 16 fit a kept reading's age beside its bar, ``▮▮▮▮▮ 100% · 59m`` (F1 of #400), and
``no 5h limit``; the week's and the month's 10 fit ``▮▮▮▮▮ 100%`` and a reset under it at
most ``↻ 23h 59m`` (``↻ 18d 16h`` for a month's). When there is no reading, why stands across
the usage cells in words (:data:`PROBLEM_COLUMN`, :func:`problem_words`: ``! login expired``),
and its tooltip says the whole reason and what to do (:func:`problem_tooltip`); ``—`` reads as
no usage rather than as an error. The plan's 10 fit ``max 20x`` and ``Kimi Ultra``.

With *↑*/*↓*, the row's action (*Log in*, *Log in again*, *Replace key*) and the arranging
buttons as wide as their labels, a whole line is :func:`line_width` of :data:`LAYOUT`, which a
150-column terminal gives the page beside the default sidebar. Narrower than that, the table
drops to :data:`NARROW_LAYOUT`.
"""

MOVE_COLUMNS: tuple[Column, ...] = (Column("up", "↑", 1), Column("down", "↓", 1))
"""The *↑*/*↓* buttons, the first columns of every line: the order IS the arrangement."""

PLACE_COLUMN = Column("place", "use", 3)
"""An account's place in automatic usage management's order, in *↑*/*↓*'s cells while the tick is
on (``AccountsTable.-auto``): exactly as wide as the two, so nothing beside it moves. Not in
:data:`LAYOUT`, as it is one or the other."""

WINDOWS: tuple[str, ...] = (SESSION_WINDOW, WEEK_WINDOW, MONTH_WINDOW)
"""The windows the table has a column each for, in its order: the keys of their cells."""

_SESSION, _WEEK, _MONTH = (column for column in COLUMNS if column.key in WINDOWS)

PROBLEM_COLUMN = Column("problem", "", _SESSION.width + 1 + _WEEK.width + 1 + _MONTH.width)
"""The one cell a row with no usage to show has in place of its usage cells, exactly as wide
as them and the cells between them: ``!`` and why in words (:func:`problem_words`), whose
tooltip says the whole reason and the fix (``services.claude_accounts.usage_problem``). Two
cells narrower where the table has no month column (:func:`problem_width`). Not in
:data:`LAYOUT`: the header keeps every usage column. On a narrow table its fix (*Log in*,
*Replace key*) stands inside it, at its end (:data:`FIX_ACTIONS`): the row's own action column
is folded into its ⋯ there."""


def problem_width(*, months: bool) -> int:
    """How wide :data:`PROBLEM_COLUMN` is in a table with (or without) a month column."""
    return PROBLEM_COLUMN.width if months else PROBLEM_COLUMN.width - _MONTH.width - 1


PROBLEM_MARK = "!"
"""What a row with no usage to show reads across its usage cells first, then why in words
(:func:`problem_words`); the whole reason and the fix are its tooltip."""

NO_KEY_WORDS = "no key found"
"""A key slot's (a Kimi or Ergo account's) words for a missing or broken key file, where an
account that signs in says "no login found"."""

PROVIDER_PROBLEM_WORDS: dict[tuple[str, UsageCause], str] = {
    ("ergo", UsageCause.key_refused): "Bedrock refused the key",
}
"""A provider's own words for a cause :data:`PROBLEM_WORDS` words as Kimi's, by its name
(``claude_provider.PROVIDERS``) and the cause."""

PROBLEM_WORDS: dict[UsageCause, str] = {
    UsageCause.not_signed_in: "not signed in",
    UsageCause.token_missing: "no login found",
    UsageCause.token_expired: "login expired",
    UsageCause.token_rejected: "login rejected",
    UsageCause.token_refreshing: "refreshing the login",
    UsageCause.keychain_locked: "Keychain locked",
    UsageCause.keychain_locked_ssh: "Keychain locked (SSH)",
    UsageCause.keychain_refused: "Keychain refused rlx",
    UsageCause.keychain_timeout: "Keychain did not answer",
    UsageCause.keychain_failed: "Keychain read failed",
    UsageCause.rate_limited: "rate-limited",
    UsageCause.unreachable: "usage server unreachable",
    UsageCause.tls_bundle: "TLS bundle unreadable",
    UsageCause.tls_cert: "certificate not trusted",
    UsageCause.http_error: "usage server error",
    UsageCause.bad_answer: "unexpected usage answer",
    UsageCause.read_failed: "usage read failed",
    UsageCause.not_reported: "Kimi: no usage figures",
    UsageCause.key_refused: "Kimi refused the key",
    # 25 cells: with "! " it fits the 27 the cell has where no row has a month window.
    UsageCause.plan_refused: "Kimi plan lacks Kimi Code",
    UsageCause.turned_away: "Kimi: could not be read",
}
"""Why a row has no usage, in the words its usage cells have room for (the 0.10.2 UX audit's
Q19: a lone ``!`` said nothing until hovered, and a terminal over SSH or on a phone has no
hover). Each fits :data:`PROBLEM_COLUMN` after ``! `` whole; the reason as the reading says
it, and the fix, are the cells' tooltip (:func:`problem_tooltip`)."""

NO_READING_YET = "no reading yet"
"""What a signed-in account reads across its usage cells while its agent has recorded no
reading on it yet (:func:`awaits_first_reading`): dim, why on hover. Not the ``!`` of a
problem: nothing is wrong with the login, and logging in again would not bring a reading
(the live mixed run, LIVE PASS 11884 F4)."""


def awaits_first_reading(status: ClaudeAccountStatus, usage: ClaudeUsage | None) -> bool:
    """Whether the row is a signed-in account whose agent has recorded no reading on it yet:
    an agent whose readings are what its own sessions recorded (``AgentAccounts.network_usage``
    False, Codex's), whose reader found none, and so said no reading with no cause. Every
    other problem ``services.claude_accounts.usage_problem`` names has a cause and keeps the
    ``!``: a login that is missing, incomplete or expired, and a reading that failed. Never
    Claude Code's: its readings are asked of a server, and one that is not there has a
    cause."""
    problem = accounts_service.usage_problem(status, usage)
    return (
        problem is not None
        and problem.cause is None
        and not core.kind(status.account.agent).network_usage
    )


LOGIN_COLUMN = Column("login", "", 12)
"""The row's action, after its plan: *Log in* where the login needs it (:func:`needs_login`),
*Log in again* — the same flow as a secondary action — on a row that reads fine
(:func:`offers_login_again`), and on a Kimi-backed slot *Replace key*, the Kimi box opened on
that account (:func:`row_action`), never a sign-in it does not have."""

MORE_COLUMN = Column("more", "", 1)
"""The narrow table's ⋯: the row's action and its arranging buttons, in one menu
(``ui.account_menus.AccountRowMenu``), so the names keep their whole column."""

LAYOUT: tuple[Column, ...] = (
    *MOVE_COLUMNS,
    *(column for column in COLUMNS if column.key != "agent"),
    LOGIN_COLUMN,
)
"""Every column of a line as laid out: *↑*/*↓*, then :data:`COLUMNS` (the agent's mark is the
name's first word) — the account, its session, week and month, its plan — and the row's action
(:data:`LOGIN_COLUMN`); then the arranging buttons (:data:`_ACTIONS`)."""

NARROW_HIDDEN: tuple[str, ...] = ("slot", LOGIN_COLUMN.key)
"""The columns a narrow table leaves out (:data:`NARROW_LAYOUT`): the number, which the name's
tooltip says, and the row's action, which its ⋯ holds with the arranging buttons (the owner's
pick on #106: names stay whole). A row whose usage cannot be read keeps its fix in view, at the
end of the words that say why (:data:`PROBLEM_COLUMN`)."""

NARROW_LAYOUT: tuple[Column, ...] = (
    *(column for column in LAYOUT if column.key not in NARROW_HIDDEN),
    MORE_COLUMN,
)
"""The line where the page is narrower than the whole line: *↑*/*↓*, the account (as wide as in
the whole one), its usage or why not, its plan, then ⋯. :func:`line_width` of it fits the 83
cells a 120-column terminal gives the page beside the default sidebar."""


def agent_marks(dark: bool = True) -> dict[str, Text]:
    """Each agent with account slots by its mark: the first word of the name's column, shown
    only while the table lists the accounts of more than one agent (:func:`marks_shown`).

    The adapter's own (``AgentAdapter.mark``), the mark its TUI shows in a colour of its own:
    ``✻`` for Claude Code, ``>_`` for Codex, which read apart by shape with no colour too
    (the owner, 2026-11-13: ``Cl`` and ``Co`` were hard to tell apart). An agent that declares
    none keeps what every agent's rows had: the shortest start of its label, two characters
    at least, that no other agent's label starts with (``Fa`` for a Fake Agent), dim. Each is
    padded with spaces to the widest's cells, by Rich's ``cell_len`` (``✻`` is one, ``>_``
    two), so the names after the marks start in one column. The full label is the mark's
    tooltip. ``dark``: the theme's darkness, which of the mark's two colours it takes
    (``AgentMark.colour``)."""
    labels = {agent: core.agent_label(agent) for agent in core.account_agents()}
    marks: dict[str, Text] = {}
    for agent, label in labels.items():
        own = mark_of(agent)
        if own is not None:
            marks[agent] = Text(own.glyph, style=own.colour(dark))
            continue
        others = [other.lower() for each, other in labels.items() if each != agent]
        size = 2
        while size < len(label) and any(other.startswith(label[:size].lower()) for other in others):
            size += 1
        marks[agent] = Text(label[:size], style="dim")
    widest = max((mark.cell_len for mark in marks.values()), default=0)
    for mark in marks.values():
        mark.pad_right(widest - mark.cell_len)
    return marks


def agent_mark(agent: str, dark: bool = True) -> Text:
    """``agent``'s mark as :func:`agent_marks` pads it, in its colour for a theme of that
    darkness; an agent no adapter has (an account of a later release's) by the first two
    characters of its id, dim, padded alike."""
    marks = agent_marks(dark)
    if agent in marks:
        return marks[agent]
    mark = Text(agent[:2], style="dim")
    mark.pad_right(max((each.cell_len for each in marks.values()), default=0) - mark.cell_len)
    return mark


MARKED_NAME_TITLE = "agent account"
"""The name column's header when the rows carry their agent's mark (:func:`marks_shown`)."""


def marks_shown(statuses: Iterable[ClaudeAccountStatus]) -> bool:
    """Whether the table marks each row with its agent: only when the accounts it lists are
    of more than one agent. With one agent's the mark says nothing, and the three cells it
    takes (two and a space) are the name's, which keeps the 12 a Claude-only machine's names
    have in 0.9.2 (the ui-tester at 874aeff6, r23 of #113)."""
    return len({status.account.agent for status in statuses}) > 1


def shared_slots(statuses: Iterable[ClaudeAccountStatus]) -> set[int]:
    """The numbers two agents' accounts hold among ``statuses``: 0.9.2, used after this
    release, numbers its own by Claude Code's alone (#100)."""
    accounts = [status.account for status in statuses]
    return {held[0].slot for held in accounts_service.shared_numbers(accounts)}


def row_key(account: ClaudeAccount, *, shared: bool) -> str:
    """What a row's widget ids end in: its number, or ``5-codex`` where two agents' accounts
    hold 5. By number alone, a page that listed both raised Textual's DuplicateIds (#100's
    reopen, failure 7)."""
    return f"{account.slot}-{account.agent}" if shared else str(account.slot)


def row_ref(account: ClaudeAccount, *, shared: bool) -> str:
    """How a row's commands name its account: its number, or ``codex:5`` where two agents'
    accounts hold 5, which a bare number is refused for (``accounts_service.ref_for``)."""
    return core.qualified_ref(account) if shared else str(account.slot)


def offers_login_again(status: ClaudeAccountStatus, usage: ClaudeUsage | None) -> bool:
    """Whether the row offers *Log in again*: signed in and not already offering *Log in*.

    The same sign-in flow (``begin_claude_sign_in``), for a person who wants a fresh login
    on a slot that reads fine — another login, or a token they distrust. Not a cure for a
    rate limit: the 429 reason says so itself (F1 of #400).
    """
    return status.signed_in and status.identity is not None and not needs_login(status, usage)


REPLACE_KEY = "Replace key"
"""A provider-backed slot's action (#106): its provider's box, opened on that account
(``ui.kimi_dialog.KimiAddScreen``'s, ``ui.provider_dialog.ErgoAddScreen``'s ``replacing``). It
has a key, never a sign-in: *Log in* opened Claude Code's own login in a slot that has no
Anthropic account."""


def row_action(status: ClaudeAccountStatus, usage: ClaudeUsage | None) -> str | None:
    """The row's action, as its button (or its ⋯) says it: :data:`REPLACE_KEY` on a
    provider-backed slot, *Log in* where the login needs it (:func:`needs_login`), *Log in
    again* on any other signed-in row (:func:`offers_login_again`); ``None`` where none
    applies."""
    if status.provider is not None:
        return REPLACE_KEY
    if needs_login(status, usage):
        return "Log in"
    return "Log in again" if offers_login_again(status, usage) else None


KEY_FIXES: frozenset[UsageCause] = frozenset({UsageCause.key_refused, UsageCause.token_missing})
"""Why a provider-backed slot has no reading that a new key cures: its provider refused its
key, or the slot has none (or a key file that is no key)."""


def fix_needed(status: ClaudeAccountStatus, usage: ClaudeUsage | None) -> bool:
    """Whether the row's action is the fix for what keeps it from a reading: *Log in* where the
    login needs it, *Replace key* where its provider refused the slot's key or it has none.
    Such a row keeps its action in view on a narrow table (:data:`PROBLEM_COLUMN`), and it is
    primary."""
    if status.provider is None:
        return needs_login(status, usage)
    problem = accounts_service.usage_problem(status, usage)
    return not status.signed_in or (problem is not None and problem.cause in KEY_FIXES)


ORDER_NOTE = (
    "In priority order, every agent's: a launch that names no agent runs the agent of the "
    "first account with room. ↑/↓ move an account past any other."
)
"""What the table's order means, said above it (owner, PR #113)."""


def place_text(place: AutoPlace | None) -> Text:
    """An account's place while automatic usage management is on: ``1``, or a dim ``—`` for one
    it does not use now (or whose place is not read yet)."""
    if place is None or place.place is None:
        return Text("—", style="dim")
    return Text(str(place.place), style="bold" if place.place == 1 else "")


def place_tooltip(place: AutoPlace | None) -> str | None:
    """What an account's place means, or why it has none."""
    if place is None:
        return None
    if place.place is None:
        return f"Not used now: {place.why}"
    if place.place == 1:
        return "Used first"
    return "Used when the lower numbers have no room, or have their share of agents"


def needs_login(status: ClaudeAccountStatus, usage: ClaudeUsage | None) -> bool:
    """Whether the row offers *Log in*: no login, no token, an expired one, or one refused (401).

    An expired or rejected token still counts as signed in (``signed_in`` is "a login is
    recorded"), so the old *Sign in* button never showed for the two states a person most
    often has to fix by hand. Neither is offered while Claude Code is refreshing the token
    (``awaits_refresh``): only once that and its retry did not take does the reading say so.
    """
    if not status.signed_in:
        return True
    if status.token_state == "expired" and not accounts_service.awaits_refresh(status, usage):
        return True
    return usage is not None and usage.needs_login


VIA_MARK = "Mac"
"""The session cell's mark for a reading this asq did not take (its Keychain is locked, an
SSH session): the Mac's asq did. ``▮▮▮▮▮ 100% · Mac`` fills the cell's 16; :func:`via_tooltip`
says the rest."""


def _window_cells(
    usage: ClaudeUsage | None, window: str, *, now: datetime | None, clock: bool = True
) -> tuple[Text, Text]:
    """One window's two parts (``session``, ``week`` or ``month``): its bar and percent USED,
    and its reset.

    ``…`` while a reading is owed, ``—`` when the reading has no such window (a Kimi Code plan's
    week, a Claude Code plan's month) or none to show. ``clock=False`` is the reset's distance
    alone, ``in 6d 12h``, what the cell's second line has room for. The session of a plan with
    a week alone (``ClaudeUsage.weekly_only``) reads ``no 5h limit`` (``NO_SESSION_LIMIT``)
    with no reset, the marks of a kept or borrowed reading after it.
    """
    if usage is None:
        return Text("…", style="dim"), Text()
    found = usage.window(window)
    percent = found.used_percent if found is not None else None
    resets_at = found.resets_at if found is not None else None
    moment = now or accounts_service._now()
    if usage.available and percent is None and resets_at is not None and resets_at <= moment:
        # A kept reading's window that has reset since: its figure is over (review of #408,
        # MAJ-1), so it reads as reset, never as the old bar with "now".
        age = accounts_service.describe_age(resets_at, now=moment)
        # The row's cell has room for "reset"; its age is the tooltip (reset_tooltip).
        return Text("reset", style="dim"), Text(f"reset {age}" if clock else "reset", style="dim")
    unlimited = window == SESSION_WINDOW and usage.weekly_only
    if unlimited:
        bar = Text(accounts_service.NO_SESSION_LIMIT, style="dim")
    elif not usage.available or percent is None:
        return Text("—", style="dim"), Text()
    else:
        bar = usage_bar(percent)
    if window == SESSION_WINDOW and (kept := kept_age(usage, now=moment)) is not None:
        bar.append(f" · {kept}", style="yellow")
    elif window == SESSION_WINDOW and usage.recorded_elsewhere:
        bar.append(f" · {VIA_MARK}", style="dim")  # not read here: the tooltip says whose
    if unlimited:
        return bar, Text()
    return bar, Text(format_reset(resets_at, now=moment, clock=clock), style="dim")


RESET_MARK = "↻"
"""What a window cell's second line starts with: ``↻ 3h 10m``, when the window resets."""


def window_cell(usage: ClaudeUsage | None, window: str, *, now: datetime | None = None) -> Text:
    """A window's cell as the table shows it, two lines: ``▮▮▯▯▯ 40%`` over ``↻ 3h 10m`` (the
    owner's pick on #106), its reset's distance with no ``in``; the first line alone where the
    window has no reset to say (``—``, ``…``, ``no 5h limit``, a reset window's ``reset``)."""
    return _two_lines(*_window_cells(usage, window, now=now, clock=False))


def via_tooltip(usage: ClaudeUsage | None, *, now: datetime | None = None) -> str | None:
    """``via the Mac's asq · 2m ago — the login Keychain is locked in this SSH session``: whose
    reading a live figure is, when this asq did not take it; ``None`` for one it did."""
    if usage is None or kept_age(usage, now=now) is not None:
        return None
    via = accounts_service.describe_via(usage, now=now)
    return None if via is None else f"{via} — {accounts_service.locked_reason()}"


def kept_age(usage: ClaudeUsage, *, now: datetime | None = None) -> str | None:
    """``12m`` — how old a kept reading is (the last good figure a failed read shows, F1 of
    #400), for the session cell; ``None`` for a live one. The full ``reading from 12m ago ·
    <why>`` is the cell's tooltip (:func:`kept_tooltip`)."""
    if not usage.available or usage.last_failed_reason is None or usage.fetched_at is None:
        return None
    age = accounts_service.describe_age(usage.fetched_at, now=now)
    return "now" if age == "just now" else age.removesuffix(" ago")


def wait_said(usage: ClaudeUsage, *, now: datetime | None = None) -> str | None:
    """A rate limit's wait as of ``now``, from its end time: ``rate-limited until 14:32 —
    logging in again does not clear it``, or that it has ended; ``None`` when ``usage``
    names no wait. Never the reason string frozen at the read, which after a short
    Retry-After named a time already past until the page's next tick, a minute on
    (TUI-401b check 5 at e28697f1; review of #401, m1; 55d1bc78 did this for the CLI)."""
    if not usage.rate_limited or usage.rate_limited_until is None:
        return None
    if usage.rate_limited_until > (now or accounts_service._now()):
        return accounts_service.backoff_reason(usage.rate_limited_until)
    return "the rate limit has ended — the next read asks again"


def kept_tooltip(
    usage: ClaudeUsage | None,
    *,
    slot: int | None = None,
    now: datetime | None = None,
    agent: str | None = None,
) -> str | None:
    """``reading from 12m ago · rate-limited until 14:32 — logging in again does not clear
    it``: why the session cell shows an older figure, or ``None`` for a live one. Then, on
    its own line, the failed try's fix (``kept_fix_line``, in the slot's ``agent``'s words),
    as the ``!`` says it for a row with nothing kept."""
    if usage is None or kept_age(usage, now=now) is None or usage.fetched_at is None:
        return None
    age = accounts_service.describe_age(usage.fetched_at, now=now)
    if usage.recorded_elsewhere:
        age += f", {accounts_service.VIA_THE_MAC}"
    why = wait_said(usage, now=now) or usage.last_failed_reason
    said = f"reading from {age} · {why}"
    fix = accounts_service.kept_fix_line(usage, slot=slot, agent=agent)
    return said if fix is None else f"{said}\n{fix}"


DISABLED_WORD = "disabled"
"""What a disabled account's name cell says on its second line (:func:`name_text`)."""

BETA_MEANS = "it works, it is new, and it may change"
"""What a beta kind of account is, for a person: the name's hover on its row says it."""

EXPERIMENTAL_MEANS = "it is off until you turn it on, and it may change or go"
"""What an experimental agent's account is, for a person (native Kimi Code's, behind
``[experimental] kimi``): the name's hover on its row says it."""


def stage_word(status: ClaudeAccountStatus) -> str:
    """``beta`` for an account of a kind rlx ships as beta (a Kimi Code or Amazon Ergo
    account: its provider row's ``release_stage``), ``experimental`` for an experimental
    agent's (native Kimi Code's: its adapter's, ``stage_mark_of``), ``""`` for a stable kind's
    (Claude Code's, Codex's)."""
    provider = status.provider
    found = claude_provider.provider_row(provider.name) if provider is not None else None
    if found is not None:
        return found.release_stage if found.release_stage != "stable" else ""
    return stage_mark_of(status.account.agent).strip().removeprefix("(").removesuffix(")")


def name_text(status: ClaudeAccountStatus) -> Text:
    """The name's cell: ``me@example.com``, or ``work`` and the email after it, dim; a slot
    signed in as no one by its built-in name, ``account 3`` (``accounts_service.display_name``).
    Cyan, dim while the account is disabled, and :data:`DISABLED_WORD` under it, dim: in words,
    at every width. At #824's head a disabled row said so by its dimmed name alone wherever the
    table is narrow (120 columns and less), its *Enable* folded into its ⋯ (K1T, seq 8711;
    K2b's addendum 3); the row is two lines tall, so the name is never cut for it.

    An account of a beta kind (Kimi Code, Amazon Ergo: :func:`stage_word`) says ``beta`` on
    that line too, dim, after ``disabled`` where both are said: the word the add menu's
    ``(beta)`` says, where a mark after the name would be cut. An experimental agent's account
    (native Kimi Code's) says ``experimental`` there, in the same way.

    A provider's slot with no alias is named by its kind, as ``display_name`` names it for
    every surface: ``Amazon Ergo``, never ``Amazon Bedrock key`` (the key it signs in with,
    RP3c tester, seq 12455); ``Kimi Code key`` says it already."""
    account = status.account
    text = Text(
        accounts_service.display_name(account, status.identity),
        style="dim cyan" if account.disabled else "cyan",
    )
    email = status.identity.email if status.identity is not None else None
    if account.alias and email:
        text.append(f" {email}", style="dim")
    under = [DISABLED_WORD] if account.disabled else []
    under += [word] if (word := stage_word(status)) else []
    if under:
        text.append("\n" + " · ".join(under), style="dim")
    return text


def problem_words(
    status: ClaudeAccountStatus, usage: ClaudeUsage | None, *, now: datetime | None = None
) -> Text:
    """``! login expired``: why the row has no usage, across its usage cells
    (:data:`PROBLEM_WORDS`); a rate limit says until when, as of ``now``; another agent's
    login it lacks is "login incomplete", as its tooltip says. A reading whose cause is not
    one of the table's says its own reason, cut to the cells. Empty for a row that shows
    usage."""
    problem = accounts_service.usage_problem(status, usage)
    if problem is None:
        return Text()
    cause = problem.cause
    if cause is UsageCause.rate_limited and problem.rate_limited_until is not None:
        until = problem.rate_limited_until
        moment = now or accounts_service._now()
        words = (
            accounts_service.rate_limited_until_text(until)
            if until > moment
            else "rate limit ended"
        )
    elif cause is UsageCause.token_missing and status.provider is not None:
        words = NO_KEY_WORDS  # a key slot: a key is what it lacks, never a login (#106)
    elif cause is UsageCause.token_missing and not core.kind(status.account.agent).network_usage:
        words = "login incomplete"
    elif cause is not None:
        provider = status.provider.name if status.provider is not None else ""
        words = PROVIDER_PROBLEM_WORDS.get((provider, cause), PROBLEM_WORDS[cause])
    else:
        words = problem.reason or "usage unavailable"
    text = Text(f"{PROBLEM_MARK} ", style="bold yellow")
    text.append(words, style="yellow")
    return text


def account_cells(
    status: ClaudeAccountStatus,
    usage: ClaudeUsage | None,
    *,
    now: datetime | None = None,
    dark: bool = True,
) -> dict[str, Text]:
    """One slot's cells, keyed like :data:`COLUMNS`: ``2``, ``work me@…``, then each window's
    two lines (:func:`window_cell`: ``▮▯▯▯▯ 12%`` over ``↻ 3h 10m``, ``—`` for a window the
    plan does not have), and ``max 5x`` (each reset's clock time is its cell's tooltip,
    :func:`reset_tooltip`).

    The name is the account's email (the 0.10.2 UX audit's Q1), or the alias the operator
    gave it with the email after it, dim (:func:`name_text`); one with neither says its
    built-in name. With no reading to show — no login, a missing, expired or rejected
    token, why the usage cannot be read (``usage_problem``) — the session cell says why in
    words (:func:`problem_words`: ``! login expired``) and the other window cells are empty,
    never ``—``: the row shows the words across them (:data:`PROBLEM_COLUMN`), and
    :func:`problem_tooltip` says the whole reason and the fix. A signed-in account its agent
    has recorded no reading on yet reads :data:`NO_READING_YET` there instead, dim, with the
    same tooltip (:func:`awaits_first_reading`).
    ``usage`` is ``None`` while a reading is owed (``…``).

    Another agent's row (Codex's) says how old its reading is (:func:`reading_age`), on its
    session's first line: it is what the account's own sessions recorded, as fresh as its last
    turn, never asked of a server; and a login it lacks is "incomplete", never a token to
    refresh.
    """
    account = status.account
    # Asked with its token (Claude Code's): a missing token, and no age to its reading.
    tokened = core.kind(account.agent).network_usage
    cells = {column.key: Text() for column in COLUMNS}
    cells["slot"] = Text(str(account.slot), style="bold", justify="right")
    cells["agent"] = agent_mark(account.agent, dark)  # the theme's darkness picks its colour
    cells["name"] = name_text(status)
    if status.identity is not None and status.workspace is not None:
        cells["plan"] = workspace_plan_cell(status.subscription, status.workspace)
    elif status.identity is not None and status.subscription:
        cells["plan"] = plan_cell(status.subscription)
    problem = accounts_service.usage_problem(status, usage) is not None
    spend = usage.spend if usage is not None and usage.available else None
    if status.identity is not None and not problem and spend is not None:
        # Paid per token: its dollars, where a plan's windows go.
        under = NO_LIMIT if spend.counted else f"{SPEND_MARK} estimate"
        cells[SESSION_WINDOW] = spend_cell(spend.today_said, under)
        cells["week"] = Text("—", style="dim")
        cells[MONTH_WINDOW] = spend_cell(spend.month_said, "this month")
    elif status.identity is not None and not problem:
        age = (
            reading_age(usage, now=now).removeprefix(" · as of ").removesuffix(" ago")
            if not tokened and usage is not None and usage.available
            else ""
        )
        for window in WINDOWS:
            if window == SESSION_WINDOW and age:
                # A reading a session recorded, as old as its last turn: said beside its bar,
                # as a kept reading's age is (the full line is the cell's tooltip).
                bar, reset = _window_cells(usage, window, now=now, clock=False)
                bar.append(f" · {age}", style="dim")
                cells[window] = _two_lines(bar, reset)
            else:
                cells[window] = window_cell(usage, window, now=now)
    elif problem:
        # No bars or resets for a login that cannot be read, whatever an older reading said.
        cells[SESSION_WINDOW] = (
            Text(NO_READING_YET, style="dim")
            if awaits_first_reading(status, usage)
            else problem_words(status, usage, now=now)
        )
    for text in cells.values():
        text.no_wrap = True
        text.overflow = "ellipsis"
    return cells


def plan_cell(plan: str) -> Text:
    """The plan cell: ``max 5x``, and a plan wider than its column on two lines, as many of its
    words on the first as fit and the rest under them (``Kimi`` / ``Allegretto``): the row is
    two lines tall, so a Kimi tier past ``Ultra`` reads whole rather than cut (the tester on
    #106). A word wider than the column is still cut, its whole in the tooltip. A plan in two
    parts (``Amazon Ergo · pay per token``, ``claude_ergo.PLAN``) that two lines cannot hold
    shows its first, the provider (``Amazon`` / ``Ergo``), and the tooltip the whole."""
    width = next(column.width for column in COLUMNS if column.key == "plan")
    head, dot, _ = plan.partition(PLAN_PARTS)
    if dot and cell_len(plan) > 2 * width:
        plan = head
    words = plan.split()
    if cell_len(plan) <= width or len(words) < 2:
        return Text(plan, style="dim")
    first = words[0]
    rest = words[1:]
    while rest and cell_len(f"{first} {rest[0]}") <= width:
        first = f"{first} {rest.pop(0)}"
    return Text(f"{first}\n{' '.join(rest)}", style="dim") if rest else Text(plan, style="dim")


PLAN_PARTS = " · "
"""What parts a plan in two (``Amazon Ergo · pay per token``): :func:`plan_cell` keeps the first."""


SPEND_MARK = "≈"
"""What a pay-per-token row's session cell says under its dollars: ``≈ estimate``, its
transcripts priced at the list price, never the provider's bill (the cell's tooltip says how,
:func:`spend_tooltip`)."""

NO_LIMIT = "no limit to show"
"""What it says there where the agent counted the dollars itself (``UsageSpend.counted``)."""


def spend_cell(figure: str, under: str) -> Text:
    """A pay-per-token row's cell (an Ergo slot's): ``$0.42 today`` over ``≈ estimate``, or
    ``$3.10`` over ``this month``."""
    cell = Text(figure)
    cell.append(f"\n{under}", style="dim")
    return cell


def spend_tooltip(usage: ClaudeUsage | None) -> str | None:
    """``$0.42 today · $3.10 this month — an estimate: …``: a pay-per-token row's dollars and
    how they were reckoned; ``None`` for any other reading."""
    spend = usage.spend if usage is not None else None
    if spend is None:
        return None
    said = f"{spend.said} — {spend.basis}"
    if spend.unpriced:
        said += f" ({spend.unpriced} request(s) of a model with no price left out)"
    return said


def workspace_plan_cell(plan: str | None, workspace: str) -> Text:
    """A Kimi Code CLI login's plan cell (#5): its tier, and under it the workspace it is on
    (``Ultra`` / ``Acme Studio``), the personal one as ``Personal``. The row is two lines tall,
    so each has one line of the column: a tier or a workspace wider than it ends in ``…``
    (``Acme Stud…``), and the cell's tooltip says both whole (:func:`plan_tooltip`), as the
    name's does."""
    return Text(f"{plan or '—'}\n{workspace}", style="dim")


def plan_tooltip(status: ClaudeAccountStatus) -> Text | None:
    """The plan cell's hover for a Kimi Code CLI login on a workspace: ``Ultra · workspace Acme
    Studio``, whole, and the login's lack of Kimi Code with its fix (``status.refused``);
    ``None`` for every other row, whose cell says its plan whole. A ``Text``, never markup: the
    workspace's name is its admin's to choose, and a tooltip given a ``str`` reads it as markup
    (``Acme [/dev]`` would raise ``MarkupError``, ``[Research]`` would vanish)."""
    if status.workspace is None:
        return None
    said = f"{status.subscription or '—'} · workspace {status.workspace}"
    refused = status.refused
    if refused is not None:
        said += f"\n{refused.short}: {refused.why}\nfix: {refused.fix}"
    return Text(said)


def _two_lines(bar: Text, reset: Text) -> Text:
    """``bar`` over ``↻`` and ``reset``'s distance, as :func:`window_cell` lays a cell out."""
    distance = reset.plain
    if not distance or distance == "reset":
        return bar
    cell = bar.copy()
    cell.append("\n")
    cell.append(f"{RESET_MARK} {distance.removeprefix('in ')}", style="dim")
    return cell


def windows_text(
    status: ClaudeAccountStatus,
    usage: ClaudeUsage | None,
    *,
    now: datetime | None = None,
    layout: Sequence[Column] = LAYOUT,
) -> Text | None:
    """The line under a row whose reading has windows called otherwise than session and week
    (``ClaudeUsage.own_windows``: an agent of daily per-model quotas): each window a line,
    by its name, its bar and percent USED and its reset, starting under the session column
    of ``layout`` (the table's: :data:`LAYOUT`, or :data:`NARROW_LAYOUT`), and ``limits``
    beside the one that limits (``ClaudeUsage.limiting``, the figure the sidebar and the
    info line show). ``None`` for a row the two columns show whole."""
    if not status.signed_in or usage is None or not usage.available or not usage.own_windows:
        return None
    keys = [column.key for column in layout]
    indent = " " * sum(column.width + 1 for column in layout[: keys.index(_SESSION.key)])
    widest = max(len(window.name) for window in usage.own_windows)
    limiting = usage.limiting
    lines: list[Text] = []
    for window in usage.own_windows:
        line = Text(indent + window.name.ljust(widest) + " ", style="dim")
        if window.used_percent is None:
            line.append("—", style="dim")
        else:
            line.append_text(usage_bar(window.used_percent))
        line.append(_resets(window.resets_at, now=now), style="dim")
        if window == limiting:
            line.append(" · limits", style="bold")
        lines.append(line)
    return Text("\n", no_wrap=True).join(lines)


def reading_age(usage: ClaudeUsage, *, now: datetime | None = None) -> str:
    """`` · as of 3h ago`` for a reading a session recorded a while back; ``""`` when recent."""
    return core.format_age(usage.fetched_at, now=now)


def reset_tooltip(
    usage: ClaudeUsage | None, window: str, *, now: datetime | None = None
) -> str | None:
    """A window cell's hover: the whole reset of ``window`` (``session``, ``week`` or
    ``month``), the clock time too, ``in 6d 12h (Tue 02:00)``, where the cell's second line has
    room for the distance alone (:func:`window_cell`); ``None`` when there is no reset to show."""
    return _window_cells(usage, window, now=now)[1].plain or None


def problem_tooltip(
    status: ClaudeAccountStatus, usage: ClaudeUsage | None, *, now: datetime | None = None
) -> str | None:
    """``the login Keychain is locked`` over ``fix: unlock the login keychain …``: what the
    row's ``!`` says on hover, from ``usage_problem`` alone — or ``None`` when the row shows
    a reading or ``…``. A backed-off account with no kept reading says its wait as of
    ``now`` (:func:`wait_said`; review of #401, m1), never the reason frozen at the read.

    Another agent's login it lacks is "incomplete", never a token to refresh (its adapter
    asks no server for usage: ``AgentAccounts.network_usage``)."""
    problem = accounts_service.usage_problem(status, usage)
    if problem is None:
        return None
    said = wait_said(problem, now=now) or problem.reason or "unavailable"
    if (
        problem.cause is UsageCause.token_missing
        and not core.kind(status.account.agent).network_usage
    ):
        said = "login incomplete"
    return f"{said}\n{accounts_service.fix_line(problem)}"


def hover_text(said: str | None) -> Text | None:
    """``said`` as a row's hover shows it: a ``Text``, never a ``str``. Textual's tooltip reads
    a ``str`` as markup, and these words are not rlx's own: a problem's reason relays what the
    provider said (Kimi's refusal, #958), and the name's hover the alias its owner typed. So
    the marker for a key Kimi echoed, ``[the key]``, was read as a style tag and vanished, and
    words holding ``[/…]`` raised ``MarkupError`` on hover, which took asq down (review of
    #958, item 2). ``None`` stays ``None``: no hover."""
    return None if said is None else Text(said)


def _sign_in_opens(agent: str) -> str:
    """What a *Log in* window opens, for its tooltip: the agent's sign-in, or the agent itself
    where it signs in from its TUI, with what to type there if it does not ask
    (``AgentAccounts.relogin``). Never the command line: asq names none (R13)."""
    accounts = core.kind(agent)
    if accounts.sign_in_args():
        return f"{core.agent_label(agent)}'s sign-in opens below"
    asks = f"; type {accounts.relogin} if it does not ask" if accounts.relogin else ""
    return f"{core.agent_label(agent)} opens below{asks}"


def _sign_in_prompt(account: ClaudeAccount) -> str:
    """The sign-in pane's header, after "Logging in to …": the agent's sign-in command and
    what the human does in it (``core.sign_in_of``: Codex's device code, a provider's key)."""
    agent = account.agent
    accounts = core.kind(agent)
    own = core.sign_in_of(account)
    if own.args:
        return f" — {core.agent_label(agent)}'s sign-in runs in this pane: {own.steps}."
    if accounts.relogin:
        return f" — type {accounts.relogin} if {core.agent_label(agent)} does not prompt you."
    return f" — sign in to {core.agent_label(agent)} in this pane."


def other_agents() -> tuple[str, ...]:
    """The agents with account slots besides Claude Code (``AgentAccounts.legacy_slots``,
    whose entry is the add menu's first and default)."""
    return tuple(agent for agent in core.account_agents() if not core.kind(agent).legacy_slots)


def install_hint(agent: str) -> str:
    """``install it from https://developers.openai.com/codex/cli``: the agent's own install page
    (``AgentAdapter.install_page``), never a command to type: asq names none (R13)."""
    return f"install it from {get_adapter(agent).install_page}"


def install_words(agent: str, found: ClaudeInstall | None) -> tuple[bool, str]:
    """Whether ``agent`` is installed, and what the add menu says of it: ``0.162.1 ·
    /usr/bin/codex``, or ``not installed · install it from …`` (:func:`install_hint`), in the
    page's own ink: an agent not installed is a fact to read, not an alarm (#6762's AC5), as
    its section's title said it before #106."""
    elsewhere = agent_core.only_in_wsl(agent)
    if elsewhere is not None:  # installing it here would not help
        return False, elsewhere
    if found is None or not found.installed:
        return False, f"not installed · {install_hint(agent)}"
    if found.too_old is not None:  # as a sign-in there is refused
        adapter = get_adapter(agent)
        least = adapter.capabilities.least_version
        return False, f"{found.version} is too old, rlx drives {least} · {adapter.install_page}"
    return True, " · ".join(part for part in (found.version, found.binary) if part)


ADD_KIND_KEY = "accounts.add_kind"
"""``ui_state`` key for the kind of account the page's add button adds: the one last chosen from
its ▾ (an agent's id, or one of ``account_menus.KEY_KINDS``), no row until one is."""


def _remembered_add_kind() -> str | None:
    """The kind last chosen from the add button's ▾, as it was kept (``account_menus.kept_kind``:
    a Kimi-key choice rc/0.10.5 kept as ``kimi`` is the key's); ``None`` when there is none, or
    the store cannot say."""
    from aisquare.cli.ui.account_menus import kept_kind

    try:
        with store_session() as store:
            word = store.ui_state(ADD_KIND_KEY)
    except Exception:
        return None
    return None if word is None else kept_kind(word)


def _remember_add_kind(kind: str) -> None:
    """Keep ``kind`` for the next start, as ``account_menus.kept_as`` keeps it; a store that will
    not take it costs the memory, never the choice."""
    from aisquare.cli.ui.account_menus import kept_as

    try:
        with store_session() as store:
            store.set_ui_state(ADD_KIND_KEY, kept_as(kind))
    except Exception:
        return


def add_label(name: str) -> str:
    """``+ Add Claude Code account``: the add button's words, by the name of the kind it adds."""
    return f"+ Add {name} account"


NATIVE = "native"
"""What the add menu writes after the name of an agent that bears a Claude Code provider's name
(Kimi Code's), told apart from the entry that runs Claude Code on that provider's key: in one
parenthesis with its release stage, *Kimi Code (native, experimental)* (:func:`native_mark`)."""


def native_mark(agent: str) -> str:
    """``" (native, experimental)"``: :data:`NATIVE` and ``agent``'s release stage in one
    parenthesis, the add menu's mark after Kimi Code's name (``AccountKind.stage``, dim, where a
    beta kind's ``(beta)`` is), and ``" (native)"`` once the agent is stable, whose stage mark
    is none (``types.stage_mark``). Two parentheses read as two asides (the manager, #861)."""
    stage = stage_mark_of(agent).strip().removeprefix("(").removesuffix(")")
    return f" ({', '.join(word for word in (NATIVE, stage) if word)})"


def account_kinds(
    overview: AccountsOverview | None, *, dark: bool = True, chosen: str | None = None
) -> list[AccountKind]:
    """Every kind of account the add button's ▾ adds (#106), in its order: Claude Code, each
    other agent with account slots (Codex, Kimi Code), Kimi — Claude Code on a Kimi Code Console
    key — and Amazon Ergo — Claude Code on an Amazon Bedrock API key —, each installed when
    Claude Code is. Each by its agent's mark and its name with its release stage
    (``types.stage_mark``, ``AccountKind.stage``: Kimi Code's and Amazon Ergo's ``(beta)``, the
    provider row's ``release_stage``), and what is installed or how to install it. An agent
    whose name is that provider's too (``claude_provider.LABEL``: Kimi Code the agent) reads
    ``(native, experimental)`` after it, as its mark (:func:`native_mark`), and the Kimi-key
    entry then reads ``claude_provider.MENU_NAME``, so the two Kimi entries are told apart
    (#112); with no native entry listed it reads as before.

    Every kind is listed, installed or not: Codex's *Add* hid until Codex was installed, and
    the owner asked where Codex was. An opt-in agent (``AgentAccounts.opt_in``, Kimi Code's) is
    the exception, listed only where the frame offers it (its ``installs``,
    ``core.agents_to_add``: installed or with a slot here, decision 103, and only with
    ``experimental.kimi`` on), so a machine without it reads as before; one with a box in
    Settings is listed while that is ticked, installed or not. Before the page's
    first frame (``overview`` ``None``) what is installed is not known yet: every other kind
    reads as installed, with nothing said of it, as *+ Add* was enabled until a frame said
    otherwise, and an opt-in agent is not listed.

    One is the default, the button's own (``AccountKind.default``): ``chosen``, the kind last
    chosen from the ▾, or Claude Code where that is none, not installed, or no longer listed."""
    from aisquare.cli.ui.account_menus import ERGO, KIMI_KEY, AccountKind

    unread = ClaudeInstall(installed=True)  # no frame yet: nothing known, nothing refused
    claude = overview.claude if overview is not None else unread
    installs = overview.installs if overview is not None else {}
    marks = agent_marks(dark)
    kinds: list[AccountKind] = []
    ready, said = install_words(core.AGENT, claude)
    claude_mark = marks.get(core.AGENT, Text())
    kinds.append(AccountKind(core.AGENT, claude_mark, core.agent_label(core.AGENT), said, ready))
    for agent in other_agents():
        if core.kind(agent).opt_in and agent not in installs:
            continue  # decision 103: offered only where installed, with a slot or ticked
        found = installs.get(agent) if overview is not None else unread
        installed, words = install_words(agent, found)
        mark = marks.get(agent, Text())
        name = core.agent_label(agent)
        # The agent the Kimi-key entry below is not: its parenthesis says so (native_mark).
        stage = native_mark(agent) if name == claude_provider.LABEL else stage_mark_of(agent)
        kinds.append(AccountKind(agent, mark, name, words or "installed", installed, stage=stage))
    # Past Claude Code's own entry, the first: an agent's named Kimi Code is the native one.
    native = any(each.name == claude_provider.LABEL for each in kinds[1:])
    if not ready:
        kimi = f"needs Claude Code · {install_hint(core.AGENT)}"
    elif native:
        kimi = "a Kimi Code Console key"  # its name says Claude Code on it
    else:
        kimi = "Claude Code on a Kimi Code Console key"
    kimi_name = claude_provider.MENU_NAME if native else claude_provider.LABEL
    stage = claude_provider.KIMI_ROW.stage_mark
    kinds.append(AccountKind(KIMI_KEY, claude_mark, kimi_name, kimi, ready, stage=stage))
    ergo = (
        "Claude Code on an Amazon Bedrock API key"
        if ready
        else f"needs Claude Code · {install_hint(core.AGENT)}"
    )
    stage = claude_provider.ERGO_ROW.stage_mark
    kinds.append(
        AccountKind(ERGO, claude_mark, claude_provider.ERGO_LABEL, ergo, ready, stage=stage)
    )
    at = next((i for i, each in enumerate(kinds) if each.kind == chosen and each.installed), 0)
    own = kinds[at]
    words = " · ".join(filter(None, (own.detail, "the default"))) if own.installed else own.detail
    kinds[at] = own._replace(default=True, detail=words)
    return kinds


def _host(url: str) -> str:
    return url.split("://", 1)[-1].rstrip("/")


# --- transient state -------------------------------------------------------------------------


@dataclass
class _ClaudeLogin:
    """A sign-in window that is open right now (Claude Code's own, or ``codex login``)."""

    account: ClaudeAccount
    pane_id: str
    server: TmuxServer
    fresh: bool
    """True when *Add* created the slot for this sign-in — an abandoned one is discarded."""
    since: str | None = None
    """The stored login as the window opened (``login_fingerprint``), for a log-in over an
    expired or rejected token: the window waits for a different one, not that one."""
    poll_failed: bool = False
    """A poll of this window raised, and the page has said so: once, as each tick fails the
    same way (:meth:`AccountsView._login_polled`)."""


def _complete_landed(account: ClaudeAccount) -> ClaudeAccountStatus:
    """A sign-in that landed, completed off the UI thread: who it is asked first where the
    agent's login names nobody (``refresh_profile``: Kimi Code's ``/me``), then wired."""
    accounts_service.refresh_profile(account)
    return accounts_service.complete_sign_in(account)


def _poll_sign_in(login: _ClaudeLogin) -> tuple[_ClaudeLogin, ClaudeIdentity | Exception | None]:
    """Whether ``login``'s sign-in landed, off the UI thread: the window it was asked for,
    with the identity, ``None`` for not yet, or what the read raised. Caught here, so that a
    failure names its window as an answer does (:meth:`AccountsView._login_polled`)."""
    try:
        return login, accounts_service.sign_in_landed(login.account, since=login.since)
    except Exception as exc:
        return login, exc


def _hooks_did_not_install(error: object, agent: str = core.AGENT) -> str:
    """What the page says of a slot signed in whose hooks did not install: after its sign-in
    (``complete_sign_in``), or after a cancel that found its login landed (``settle_sign_in``).
    ``agent`` is the slot's, whose ``agents connect`` the line names."""
    return (
        f"⚠ signed in, but rlx's hooks did not install: {error} — "
        f"Settings ▸ Doctor offers to connect {core.agent_label(agent)}"
    )


# --- widgets -----------------------------------------------------------------------------------


def _column_css() -> str:
    """Every column's width, for the header and the rows alike: one rule per column; what the
    narrow table leaves out (:data:`NARROW_HIDDEN`, the arranging buttons) and the ⋯ it shows;
    and the month column and the problem cell's width where the table has no month."""
    full = [
        f"AccountsTable .col-{column.key} {{ width: {column.width}; }}"
        for column in (*LAYOUT, PROBLEM_COLUMN, MORE_COLUMN)
    ]
    full.append(f"AccountsTable .auto-place {{ width: {PLACE_COLUMN.width}; }}")
    rules = [
        f"AccountsTable .col-{MORE_COLUMN.key} {{ display: none; }}",
        *(f"AccountsTable.-narrow .col-{key} {{ display: none; }}" for key in NARROW_HIDDEN),
        "AccountsTable.-narrow .account-actions { display: none; }",
        f"AccountsTable.-narrow .col-{MORE_COLUMN.key} {{ display: block; }}",
        "AccountsTable.-narrow AccountRow.-fix .problem-fix { display: block; }",
        *(f"AccountsTable.-auto .col-{column.key} {{ display: none; }}" for column in MOVE_COLUMNS),
        "AccountsTable.-auto .auto-place { display: block; }",
        f"AccountsTable.-no-month .col-{_MONTH.key} {{ display: none; }}",
        f"AccountsTable.-no-month .col-{PROBLEM_COLUMN.key} {{ "
        f"width: {problem_width(months=False)}; }}",
    ]
    return "\n".join([*full, *rules])


_ACTIONS: tuple[tuple[str, str, int], ...] = (
    ("toggle", "Disable", 7),
    ("remove", "Remove", 6),
)
"""The arranging buttons at the end of a line, left to right: id stem, label and width,
each as wide as its longest label (*Enable* is one shorter): ``AccountRow.on_mount`` sets
the row's buttons' ``line_pad`` to 0, as Button's own CSS pads a label by a cell each side.
*↑*/*↓* and the row's action are not among them: they have columns of their own
(:data:`LAYOUT`). A narrow table folds them into the row's ⋯ (:data:`MORE_COLUMN`)."""


def line_width(layout: Sequence[Column], *, months: bool = True) -> int:
    """How many cells a line of ``layout`` takes, each column with the one cell after it: the
    arranging buttons too where the layout has them (:data:`LAYOUT`'s; :data:`NARROW_LAYOUT`
    folds them into its ⋯), and the month column only where the table has one."""
    width = sum(column.width + 1 for column in layout if months or column is not _MONTH)
    if MORE_COLUMN in layout:
        return width
    return width + sum(button + 1 for *_, button in _ACTIONS)


FULL_WIDTH = line_width(LAYOUT)
"""A whole line of :data:`LAYOUT` with a month column (110 cells; 99 without): the page is at
least this wide from a 147-column terminal with the default sidebar."""
NARROW_WIDTH = line_width(NARROW_LAYOUT)
"""A whole line of :data:`NARROW_LAYOUT` with a month column (81 cells): within the 83 a
120-column terminal gives the page beside the default sidebar."""


class AccountsTable(Vertical):
    """The accounts table, every agent's in the one priority order: a header line, then
    one :class:`AccountRow` per slot, its agent the first word of its name's column.

    Where the page has room for a whole line (:func:`line_width` of :data:`LAYOUT`) the whole
    table shows. Narrower, it drops to :data:`NARROW_LAYOUT`, which a 120-column terminal shows
    whole (the 0.10.2 UX audit's Q19; #106: the names keep their width, and each row's buttons
    fold into its ⋯). Narrower still it scrolls sideways as one, so the header stays over its
    columns and the buttons stay reachable at any width (a focused button is scrolled into
    view). The month column is there while :attr:`months` (``accounts_service.month_column``).
    """

    DEFAULT_CSS = """
    AccountsTable { height: auto; overflow-x: auto; overflow-y: hidden; }
    AccountsTable #account-rows { width: auto; height: auto; }
    AccountsTable .cell { height: 1; margin: 0 1 0 0; text-wrap: nowrap; text-overflow: ellipsis; }
    AccountsTable .account-actions { width: auto; height: 1; }
    AccountsTable .auto-place { display: none; height: 1; margin: 0 1 0 0; }
    """ + _column_css()

    def __init__(self, *children: Widget, id: str | None = None) -> None:
        super().__init__(*children, id=id)
        self.months = True
        """Whether the table has a month column (:meth:`show_months`)."""

    @property
    def narrow(self) -> bool:
        """Whether the table is laid out as :data:`NARROW_LAYOUT`."""
        return self.has_class("-narrow")

    def show_months(self, months: bool) -> None:
        """Give the table its month column, or take it away, and lay it out for its width."""
        if months == self.months:
            return
        self.months = months
        self.set_class(not months, "-no-month")
        if self.size.width:
            self._lay_out(self.size.width)

    def on_resize(self, event: events.Resize) -> None:
        """Lay the table out for the width it has: the whole line where it fits, else the
        narrow one. A horizontal scrollbar changes the table's height alone, never this."""
        self._lay_out(event.size.width)

    def _lay_out(self, width: int) -> None:
        narrow = width < line_width(LAYOUT, months=self.months)
        if narrow == self.narrow:
            return
        self.set_class(narrow, "-narrow")
        for row in self.query(AccountRow):
            row.relayout()


class OwnHome(Horizontal):
    """The line under the table for a home of the person's own that rlx starts no agent on
    (``AccountsOverview.own``: their own opencode), and the button that makes an account for
    agents beside it."""

    DEFAULT_CSS = """
    OwnHome { height: 2; margin: 1 0; }
    OwnHome Static { width: auto; margin: 0 1 0 0; }
    OwnHome .own-home-mark { display: none; }
    OwnHome.-marked .own-home-mark { display: block; }
    OwnHome .own-home-name { margin: 0 3 0 0; }
    """

    def __init__(self, account: ClaudeAccount) -> None:
        super().__init__(id=f"own-home-{account.agent}")
        self.account = account

    def compose(self) -> ComposeResult:
        yield Static(classes="own-home-mark")
        said = Text(core.kind(self.account.agent).plain_label, style="cyan")
        said.append("\nnot used for agents", style="dim")
        yield Static(said, classes="own-home-name")
        add = Button("Make an rlx account", classes="own-home-add", compact=True)
        add.tooltip = "an account of its own for agents; yours stays as it is"
        yield add

    def on_mount(self) -> None:
        self.watch(self.app, "theme", self._paint_mark)

    def _paint_mark(self) -> None:
        mark = agent_mark(self.account.agent, self.app.current_theme.dark)
        self.query_one(".own-home-mark", Static).update(mark)


class AccountsHeader(Horizontal):
    """The table's header line, cut from :data:`LAYOUT` like every row."""

    DEFAULT_CSS = """
    AccountsHeader { width: auto; height: 1; text-style: bold; color: $text-muted; }
    """

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self.marked = False
        """Whether the rows carry their agent's mark: the name column then says so."""

    def _title(self, column: Column) -> Text:
        title = MARKED_NAME_TITLE if column.key == "name" and self.marked else column.title
        return Text(title, no_wrap=True)

    def compose(self) -> ComposeResult:
        yield Static(self._title(PLACE_COLUMN), classes="auto-place")
        for column in (*LAYOUT, MORE_COLUMN):
            yield Static(self._title(column), classes=f"cell col-{column.key}")

    def mark(self, marked: bool) -> None:
        """Say whether the rows are marked with their agent (:func:`marks_shown`)."""
        self.marked = marked
        if self.is_mounted:
            name = next(column for column in LAYOUT if column.key == "name")
            self.query_one(".col-name", Static).update(self._title(name))


class AliasInput(InPlaceField, Input):
    """The name cell's field: Enter submits (``Input.Submitted``), Esc posts ``Cancelled``,
    and leaving it — a press anywhere outside it too (:class:`InPlaceField`) — posts
    ``Left``: focus-out saves, as Enter does."""

    BINDINGS: ClassVar = [Binding("escape", "cancel_rename", "cancel", show=False)]

    class Cancelled(Message):
        """Esc in the field: close it and write nothing."""

        def __init__(self, field: AliasInput) -> None:
            super().__init__()
            self.field = field

    class Left(Message):
        """The field lost the focus while open."""

        def __init__(self, field: AliasInput) -> None:
            super().__init__()
            self.field = field

    def action_cancel_rename(self) -> None:
        self.post_message(self.Cancelled(self))

    def on_blur(self) -> None:
        self.post_message(self.Left(self))


class NameCell(Static):
    """The name, where a double click renames the slot in place."""

    ALLOW_SELECT = False

    def on_click(self, event: events.Click) -> None:
        if event.button == 1 and event.chain >= 2:
            event.prevent_default()  # Textual's own multi-click would select the text
            event.stop()
            row = next((node for node in self.ancestors if isinstance(node, AccountRow)), None)
            if row is not None:
                row.post_message(AccountRow.RenameRequested(row.key))


class AccountRow(Vertical, can_focus=True):
    """One slot as a table row, two lines tall: its cells (:data:`LAYOUT`), then its arranging
    buttons, and under them each of its windows when they are called otherwise
    (:func:`windows_text`).

    *↑*/*↓*, first, move it in the priority order (the end stops are disabled; while automatic
    usage management is on, its place in that order stands there instead, :attr:`place`) —
    the first enabled, signed-in row is the machine default; after its plan, the row's action
    (:func:`row_action`): *Log in* when the slot has no login or its token is missing, expired
    or rejected (:func:`needs_login`), *Log in again* — the same sign-in, as a secondary
    action — on any other signed-in row (:func:`offers_login_again`), *Replace key* on a
    Kimi-backed slot; *Disable*/*Enable* take it out of
    or back into automatic selection; *Remove* shows when the CLI owns the
    directory. A button that does not apply keeps its place, so the buttons stay
    in columns too. On a narrow table they fold into the row's ⋯, and a row whose usage
    cannot be read keeps its fix in view, after the words that say why (:func:`fix_needed`).
    Every button is a command (``aisquare accounts
    move|disable|enable|run|remove``), and the row shows what the shell's
    next frame says rather than guessing.

    The name is renamed in place: double-click it, or press Enter or F2 on the
    row, and it becomes a field prefilled with the name. Enter or leaving the
    field saves (``aisquare accounts alias``; blank clears it back to the
    built-in name), Esc closes it untouched, and a name the service refuses
    keeps the field open to correct. A frame never touches what is being typed.
    """

    DEFAULT_CSS = """
    AccountRow { width: auto; height: auto; }
    AccountRow .account-line { width: auto; height: 2; }
    AccountRow Static.cell { height: 2; }
    AccountRow .col-name { height: 2; }
    AccountRow .col-problem { height: 2; layout: horizontal; }
    AccountRow .problem-words { width: 1fr; height: 2; text-wrap: nowrap; text-overflow: ellipsis; }
    AccountRow .problem-fix { display: none; width: auto; margin: 0; }
    AccountRow .-covered { display: none; }
    AccountRow .account-windows { width: auto; height: auto; }
    AccountRow:focus { background: $boost; }
    AccountRow:focus-within { background: $boost; }
    AccountRow .col-name { layout: horizontal; }
    AccountRow NameCell { width: 1fr; height: 2; text-wrap: nowrap; text-overflow: ellipsis; }
    AccountRow .account-agent { width: auto; height: 1; margin: 0 1 0 0; text-wrap: nowrap; }
    AccountRow AliasInput { width: 1fr; height: 1; }
    AccountRow Button { height: 1; min-width: 1; margin: 0 1 0 0; }
    """

    BINDINGS: ClassVar = [
        Binding("enter", "rename", "rename", show=False),
        Binding("f2", "rename", "rename", show=False),
    ]

    class RenameRequested(Message):
        """Double-click on the name, or Enter / F2 on the row: open its field."""

        def __init__(self, key: str) -> None:
            super().__init__()
            self.key = key

    def __init__(
        self, status: ClaudeAccountStatus, *, shared: bool = False, id: str | None = None
    ) -> None:
        super().__init__(id=id)
        self.status = status
        self.shared = shared
        """Whether another agent's account holds this row's number (:func:`row_key`)."""
        self.usage: ClaudeUsage | None = None
        self.trend: UsageTrend | None = None
        self._wait_ends: asyncio.TimerHandle | None = None
        self.first = True
        self.last = True
        self.marked = False
        """Whether the row shows its agent's mark before its name (:func:`marks_shown`)."""
        self.place: AutoPlace | None = None
        """Its place while automatic usage management is on; ``None`` while it is off."""
        self.openings = 0
        """How often the name's field has opened: a write closes only the opening it came from."""
        self.prefill = ""
        """What the field said when it opened: leaving it so is no change, and writes nothing."""

    @property
    def slot(self) -> int:
        return self.status.account.slot

    @property
    def key(self) -> str:
        """What the row's widget ids end in (:func:`row_key`)."""
        return row_key(self.status.account, shared=self.shared)

    @property
    def ref(self) -> str:
        """How the row's commands name its account (:func:`row_ref`)."""
        return row_ref(self.status.account, shared=self.shared)

    def compose(self) -> ComposeResult:
        with Horizontal(classes="account-line"):
            yield Static(id=f"account-place-{self.key}", classes="auto-place")
            yield from self._cells()
            with Horizontal(classes="account-actions"):
                for stem, label, width in _ACTIONS:
                    button = Button(label, id=f"account-{stem}-{self.key}", compact=True)
                    button.styles.width = width
                    yield button
            more = Button(
                "⋯",
                id=f"account-more-{self.key}",
                classes=f"cell col-{MORE_COLUMN.key}",
                compact=True,
            )
            more.tooltip = "this account's actions"
            yield more
        windows = Static(id=f"account-windows-{self.key}", classes="account-windows")
        windows.display = False
        yield windows

    def _cells(self) -> ComposeResult:
        for column in LAYOUT:
            classes = f"cell col-{column.key}"
            if column in MOVE_COLUMNS:
                button = Button(
                    column.title,
                    id=f"account-{column.key}-{self.key}",
                    classes=classes,
                    compact=True,
                )
                yield button
                continue
            if column is LOGIN_COLUMN:
                yield Button(
                    "Log in",
                    id=f"account-login-{self.key}",
                    classes=classes,
                    variant="primary",
                    compact=True,
                )
                continue
            if column.key != "name":
                yield Static(classes=classes, id=f"account-cell-{column.key}-{self.key}")
                if column is _MONTH:
                    # Why there is no usage, across every usage column, then its fix (shown on
                    # a narrow table alone, where the row's action column is folded away).
                    problem = Horizontal(
                        classes=f"cell col-{PROBLEM_COLUMN.key}",
                        id=f"account-problem-{self.key}",
                    )
                    problem.display = False
                    with problem:
                        words = Static(
                            classes="problem-words",
                            id=f"account-cell-{PROBLEM_COLUMN.key}-{self.key}",
                        )
                        words.display = False
                        yield words
                        yield Button(
                            "Log in",
                            id=f"account-fix-{self.key}",
                            classes="problem-fix",
                            variant="primary",
                            compact=True,
                        )
                continue
            with Horizontal(classes=classes):
                yield Static(classes="account-agent", id=f"account-cell-agent-{self.key}")
                name = NameCell(id=f"account-name-{self.key}")
                name.tooltip = "double-click (or Enter / F2) to rename"
                yield name
                field = AliasInput(
                    placeholder=core.ALIAS_HINT,
                    id=f"account-alias-{self.key}",
                    classes="account-alias",
                    max_length=core.ALIAS_MAX,
                    compact=True,
                )
                field.tooltip = f"{core.ALIAS_HINT} · Enter saves, empty clears, Esc cancels"
                field.display = False
                yield field

    def on_mount(self) -> None:
        for button in self.query(Button):
            # Each button is as wide as its label (:data:`COLUMNS`), so no cell of padding
            # either side: Button's own ``line-pad: 1`` drew *Disable* as ``Disab``. Set
            # here, since Textual's CSS parser refuses ``line-pad: 0``.
            button.styles.line_pad = 0
        self._paint()
        # The mark's colour is the theme's darkness's (``AgentMark.colour``): drawn again
        # when the theme changes, as a person browses themes with the picker open.
        self.app.theme_changed_signal.subscribe(self, lambda _theme: self._paint())

    def action_rename(self) -> None:
        self.post_message(self.RenameRequested(self.key))

    @property
    def alias_field(self) -> AliasInput:
        return self.query_one(AliasInput)

    @property
    def renaming(self) -> bool:
        """Whether the name's field is open on this row."""
        return self.alias_field.display

    def open_rename(self, on_its_way: str | None = None) -> None:
        """Open the field over the name, prefilled with its alias (empty with none), focused.

        ``on_its_way`` is the name a write still in flight is saving, and it
        wins: the frame's name predates that write, and a field reopened
        before it lands said the old name — an Enter taken as "confirm" then
        undid the name just saved (review of #258, round 3). Already open, it
        only takes the focus back: what was typed is kept.
        """
        field = self.alias_field
        if not field.display:
            self.openings += 1
            # The alias, or nothing to edit where there is none: the cell says the account's
            # email, which no alias may contain ('@' reads as an email), so the field opens
            # empty under its hint rather than offer it (the 0.10.2 UX audit's Q1). A blank on
            # its way clears the name: none is what it will have.
            alias = self.status.account.alias if on_its_way is None else on_its_way.strip()
            field.value = alias or ""
            self.prefill = field.value
            self.query_one(NameCell).display = False
            self.cell("agent").display = False  # the field covers the whole name column
            field.display = True
        field.focus()

    def unchanged(self, typed: str) -> bool:
        """Whether ``typed`` leaves the name as the field found it: nothing to write."""
        name = typed.strip()
        return name == self.prefill.strip() or (not name and self.status.account.alias is None)

    def close_rename(self) -> None:
        """Close the field; if it held the focus, the row gets it back.

        Only then: a write can finish after the user has gone to the sidebar or
        another page, and pulling the focus back to this row took it from
        wherever they had moved it (review of #258).
        """
        field = self.alias_field
        had_focus = field.has_focus
        field.display = False
        field.value = ""
        self.query_one(NameCell).display = True
        self.cell("agent").display = self.marked
        if had_focus:
            self.focus()

    def show(
        self,
        status: ClaudeAccountStatus,
        usage: ClaudeUsage | None,
        *,
        first: bool | None = None,
        last: bool | None = None,
        trend: UsageTrend | None = None,
        marked: bool | None = None,
        place: AutoPlace | None = None,
    ) -> None:
        self.status = status
        self.place = place
        self.usage = usage
        self.trend = trend
        if first is not None:
            self.first = first
        if last is not None:
            self.last = last
        if marked is not None:
            self.marked = marked
        if self.is_mounted:
            self._paint()

    def _repaint_when_the_wait_ends(self) -> None:
        """Paint again the moment the shown rate limit ends: the page re-reads once a
        minute, and until then the tooltip kept the wait it was painted with.

        The loop's own timer, not a Textual one (as the release dialog's deadline is): on
        Windows a pending Textual timer holds a thread of asyncio's default executor for
        its whole interval, and a wait runs up to 30 min, or 6 h with a Retry-After. Two
        rows in a wait starved every other timer in asq, toasts and the page's re-read
        included, and quitting waited for the waits (review of #401, MAJOR-1).
        """
        self._forget_the_wait()
        usage = self.usage
        if usage is None or not usage.rate_limited or usage.rate_limited_until is None:
            return
        left = (usage.rate_limited_until - accounts_service._now()).total_seconds()
        if left > 0:
            # Posted to the row, so the repaint runs on its message queue like any other.
            self._wait_ends = asyncio.get_running_loop().call_later(
                left + 0.05, self.call_later, self._paint
            )

    def _forget_the_wait(self) -> None:
        if self._wait_ends is not None:
            self._wait_ends.cancel()
            self._wait_ends = None

    def on_unmount(self) -> None:
        self._forget_the_wait()

    @property
    def narrow(self) -> bool:
        """Whether the row's table is laid out as :data:`NARROW_LAYOUT`."""
        table = next((node for node in self.ancestors if isinstance(node, AccountsTable)), None)
        return table is not None and table.narrow

    def relayout(self) -> None:
        """The table changed its layout: draw again what depends on it (the windows' line)."""
        if self.is_mounted:
            self._paint()

    def cell(self, key: str) -> Static:
        """The cell of column ``key`` (``name`` is the label the field covers while open)."""
        if key == "name":
            return self.query_one(NameCell)
        return self.query_one(f"#account-cell-{key}-{self.key}", Static)

    def _paint(self) -> None:
        account = self.status.account
        cells = account_cells(self.status, self.usage, dark=self.app.current_theme.dark)
        self.cell("agent").display = self.marked and not self.renaming  # the field covers it
        self._repaint_when_the_wait_ends()
        for column in COLUMNS:
            cell = self.cell(column.key)
            cell.update(cells[column.key])
            if column.key == "name" or column.key in WINDOWS:
                # The whole value, for the cell that cut it short with an ellipsis, and a
                # window's whole reset. As text, never markup: the name's says the alias and a
                # Kimi workspace, whose name its admin chooses (plan_tooltip), and a kept
                # reading's says why the newer try failed (hover_text).
                cell.tooltip = hover_text(self._cell_tooltip(column.key, cells[column.key]))
            elif column.key == "agent":
                cell.tooltip = core.agent_label(account.agent) + stage_mark_of(account.agent)
            elif column.key == "plan":
                cell.tooltip = plan_tooltip(self.status)  # a Kimi Code CLI login's, whole (#5)
        # No usage to show: why in words across the usage cells, the whole and the fix on hover.
        why = problem_tooltip(self.status, self.usage)
        problem = self.cell(PROBLEM_COLUMN.key)
        problem.update(cells[SESSION_WINDOW] if why is not None else Text())
        # The provider's own words, and a Kimi Code CLI login's refusal names its workspace,
        # whose name its admin chooses (plan_tooltip): never markup.
        problem.tooltip = hover_text(why)
        problem.display = why is not None
        self.query_one(f"#account-problem-{self.key}", Horizontal).display = why is not None
        for key in WINDOWS:
            # A class, not ``display``: an inline display would beat the table's rule that
            # hides the month column where it has none (``AccountsTable.show_months``).
            self.cell(key).set_class(why is not None, "-covered")
        layout = NARROW_LAYOUT if self.narrow else LAYOUT
        windows = windows_text(self.status, self.usage, layout=layout)
        line = self.query_one(f"#account-windows-{self.key}", Static)
        line.update(windows or "")
        line.display = windows is not None
        action = row_action(self.status, self.usage)
        fix = fix_needed(self.status, self.usage)
        tooltip = self._action_tooltip(action, fix)
        login = self.query_one(f"#account-login-{self.key}", Button)
        login.label = action or "Log in"
        login.variant = "primary" if fix else "default"
        login.tooltip = tooltip
        self._offer(login, action is not None)
        # On a narrow table the fix stays in view after the words that say why (the row's
        # action column is folded into its ⋯ there).
        inline = self.query_one(f"#account-fix-{self.key}", Button)
        inline.label = action or "Log in"
        inline.tooltip = tooltip
        self.set_class(why is not None and fix and action is not None, "-fix")
        place = self.query_one(f"#account-place-{self.key}", Static)
        place.update(place_text(self.place))
        place.tooltip = hover_text(place_tooltip(self.place))
        self.query_one(f"#account-up-{self.key}", Button).disabled = self.first
        self.query_one(f"#account-down-{self.key}", Button).disabled = self.last
        toggle = self.query_one(f"#account-toggle-{self.key}", Button)
        # A Kimi-backed slot not yet opted in is held out as a disabled one is: Enable lets
        # the automatic pick take it (`core.auto_selectable`).
        toggle.label = self.toggle_label
        toggle.variant = "warning" if self.toggle_label == "Enable" else "default"
        self._offer(self.query_one(f"#account-remove-{self.key}", Button), account.managed)

    @property
    def _provider_short(self) -> str:
        """``Kimi``, ``Ergo``: the row's provider in a word, or its agent."""
        provider = self.status.provider
        if provider is not None:
            return provider.short
        return core.agent_noun(self.status.account.agent)

    @property
    def toggle_label(self) -> str:
        """*Enable* for a slot no automatic pick takes (disabled, or a Kimi slot not opted in),
        else *Disable*: the arranging button's label, and its ⋯ entry's."""
        account = self.status.account
        held = account.disabled or not core.auto_selectable(account)
        return "Enable" if held else "Disable"

    def menu_entries(self) -> list[tuple[str, str]]:
        """The row's ⋯ (a narrow table's): its action, *Disable*/*Enable*, and *Remove* where
        the CLI owns the slot's folder, each as ``(what, label)``: ``login``, ``toggle``,
        ``remove``, as the row's buttons' ids say them."""
        entries: list[tuple[str, str]] = []
        if (action := row_action(self.status, self.usage)) is not None:
            entries.append(("login", action))
        entries.append(("toggle", self.toggle_label))
        if self.status.account.managed:
            entries.append(("remove", "Remove"))
        return entries

    def _action_tooltip(self, action: str | None, fix: bool) -> str:
        account = self.status.account
        if action == REPLACE_KEY:
            short = self.status.provider.short if self.status.provider else "Kimi"
            said = f"replace this {short} account's key: the {short} box opens on it"
            return said if fix else f"{said} (a rotated key, or another membership's)"
        said = f"log in again: {_sign_in_opens(account.agent)}"
        if not fix and core.kind(account.agent).network_usage:
            said += " — a rate limit is not cleared by it"
        return said + accounts_service.shared_login_note(account)  # a named home's (#90)

    def _cell_tooltip(self, key: str, text: Text) -> str | None:
        """A cell's hover: its whole value, and what the narrow table leaves out of the row
        (:data:`NARROW_HIDDEN`): the number and the plan on the name's; and on a window's
        cell, its whole reset, clock time and all."""
        if key == "name":
            account = self.status.account
            disabled = (
                " (disabled: never picked automatically)"
                if account.disabled
                else f" ({self._provider_short}: picked only where a spawn, a preset or a "
                "default names it, until you press Enable)"
                if not core.auto_selectable(account)
                else ""
            )
            name = text.plain.split("\n", 1)[0]  # its first line: the second, disabled or a stage
            said = f"{name}{disabled} — double-click (or Enter / F2) to rename"
            plan = f" · {self.status.subscription}" if self.status.subscription else ""
            if self.status.workspace is not None:
                plan += f" · workspace {self.status.workspace}"
            refused = self.status.refused
            if refused is not None:
                plan += f"\n{refused.short}: {refused.why}\nfix: {refused.fix}"
            provider = self.status.provider
            model = f" · {provider.model}" if provider is not None else ""
            found = claude_provider.provider_row(provider.name) if provider is not None else None
            stage = stage_word(self.status)
            beta = f"\n{found.label} is in {stage}: {BETA_MEANS}" if found and stage else ""
            if stage and found is None:  # an agent's own account: its adapter's stage
                label = core.agent_label(self.status.account.agent)
                means = EXPERIMENTAL_MEANS if stage == "experimental" else BETA_MEANS
                beta = f"\n{label} is {stage}: {means}"
            return f"{said}\nslot {self.ref}{plan}{model}{beta}"
        if key in (SESSION_WINDOW, MONTH_WINDOW) and (spent := spend_tooltip(self.usage)):
            return spent  # pay per token: its dollars and how they were reckoned
        if key == "plan" and PLAN_PARTS in (self.status.subscription or ""):
            return self.status.subscription  # the cell shows its first part (plan_cell)
        lines = [text.plain.split("\n", 1)[0]] if text.plain else []
        reset = reset_tooltip(self.usage, key) if key in WINDOWS else None
        if reset is not None:
            lines.append(reset if reset.startswith("reset") else f"resets {reset}")
        if key == SESSION_WINDOW:
            kept = kept_tooltip(self.usage, slot=self.slot, agent=self.status.account.agent)
            if kept is not None:
                lines.append(kept)  # why the bar is an older reading (F1 of #400)
            if (via := via_tooltip(self.usage)) is not None:
                lines.append(via)  # whose reading it is, when this asq could not take it
            pace = accounts_service.describe_trend(self.trend)
            if pace:
                lines.append(pace)  # where the session window is heading (#146)
        return "\n".join(lines) or None

    @staticmethod
    def _offer(button: Button, offered: bool) -> None:
        """Show ``button`` or leave its place empty — never collapse it, so columns stay put."""
        button.visible = offered
        button.disabled = not offered


class AccountsView(SavesAsYouGo, Vertical):
    """The page. ``show`` paints an overview; the buttons run the flows in the module docstring."""

    DEFAULT_CSS = """
    AccountsView { padding: 1 2; }
    AccountsView #accounts-body { height: 1fr; scrollbar-gutter: stable; }
    AccountsView #own-homes { height: auto; }
    AccountsView .section-title { height: auto; margin-top: 1; }
    AccountsView #aisquare-status { height: auto; margin-top: 1; }
    AccountsView #aisquare-code { height: auto; margin-top: 1; }
    AccountsView .actions { height: auto; margin-top: 1; }
    AccountsView .actions Button { margin: 0 1 0 0; }
    AccountsView #aisquare-outcome { width: 1fr; height: auto; min-height: 3; }
    AccountsView #aisquare-outcome { content-align: left middle; }
    AccountsView #accounts-table { margin-top: 1; }
    AccountsView #accounts-order { height: auto; color: $text-muted; }
    AccountsView #usage-bar Button { margin: 0 2 0 0; }
    AccountsView #usage-bar #claude-add { margin: 0 1 0 0; }
    AccountsView #usage-bar #accounts-add-kinds { min-width: 3; }
    AccountsView #usage-age { width: auto; height: 1; color: $text-muted; }
    AccountsView #auto-usage { margin-top: 1; }
    AccountsView #auto-usage-line { height: auto; color: $text-muted; padding-left: 4; }
    AccountsView #accounts-notice { height: auto; margin-top: 1; }
    AccountsView #accounts-next-row { height: auto; }
    AccountsView #accounts-next { width: auto; height: auto; padding-top: 1; }
    AccountsView #accounts-next-enable { margin: 1 0 0 2; min-width: 10; }
    AccountsView #accounts-next-welcome { margin-left: 2; }
    AccountsView #login-box { height: 1fr; min-height: 12; border-top: solid $primary; }
    AccountsView #login-header { height: auto; padding: 0 1; }
    AccountsView #login-pane { height: 1fr; }
    AccountsView #login-actions { height: auto; padding: 0 1; }
    """

    BINDINGS: ClassVar = [Binding("w", "go_welcome", "welcome", show=False), UNDO_BINDING]

    def __init__(
        self,
        *,
        escape_key: str | None = None,
        server: TmuxServer | None = None,
        session_reader: SessionReader = read_session,
        sign_in_cwd: Path | None = None,
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self._adopt = adopt_picker.AdoptFlow(self, self._notice)
        """*Adopt a conversation…*: its flow, said on this page's notice line."""
        self.escape_key = escape_key or fleet_service.settings().escape_key
        self._server = server
        self._read_session = session_reader
        self.sign_in_cwd = sign_in_cwd
        self._aisquare_login = tui_login.TUI_LOGIN
        """Whether this page has the AISquare section. Off, :attr:`session` stays ``None``,
        which is what keeps the credits unread (:meth:`refresh_credits`)."""
        self.overview: AccountsOverview | None = None
        self._step: NextStep | None = None
        """The step :meth:`show_next_step` shows, until a notice takes its place. One that offers
        *Enable* stays until its account is enabled or gone (:meth:`_settle_enable`)."""
        self._missing: str | None = None
        """The agent the notice shown says is not installed, until a frame has it installed."""
        self.session: iam.Session | None = None
        self._credits_for: iam.Session | None = None
        """The session the credits line was drawn (or emptied) for."""
        self.usage: dict[AccountKey, ClaudeUsage] = {}
        """Each account's reading, by agent and number: a Codex account in a Claude Code
        account's number (a 0.9.2 rollback's) shows its own (#106)."""
        self.trends: dict[AccountKey, UsageTrend | None] = {}
        self._read_at: dict[AccountKey, datetime] = {}
        """When each account's usage was last READ: a failed try replaces its reading, not
        this."""
        self._asked: set[AccountKey] = set()
        """The signed-in accounts a usage reading has been started for (``show``)."""
        self.login: _ClaudeLogin | None = None
        self._login_opening: ClaudeAccount | None = None
        """The slot a *Log in* is reading the stored login of, before its window opens."""
        self._login_poll: Worker[Any] | None = None
        """The sign-in window's poll in flight, or the last one."""
        self._abandoning: str | None = None
        """Why the fresh slot being settled (:data:`ABANDON_WORKER`) was given up: kept beside
        the worker, as one that raises hands back no result to carry it."""
        self._abandoning_then = ""
        """What follows its notice when nothing landed (``_abandon_login``'s ``then``)."""
        self._login_timer: Timer | None = None
        self._usage_timer: Timer | None = None
        self._usage_worker: Worker[Any] | None = None
        """The usage read in flight, or the last one."""
        self._usage_owed = False
        """A read was asked for while one ran: read once more after it."""
        self._usage_forced = False
        """The read in flight is *↻ Refresh usage*'s, which asks every slot: "refreshing…"."""
        self._cancel_sign_in: threading.Event | None = None
        self._add_kind: str | None = None
        """The kind last chosen from the add button's ▾ (:data:`ADD_KIND_KEY`): what the button
        adds, while it can (:meth:`_own_kind`)."""
        self._arranging = threading.Lock()  # one registry write at a time (arrange_accounts)
        self._renames: dict[Worker[Any], _RenameWrite] = {}
        """*Rename* writes sent and not yet reported, by worker (``rename_account``)."""
        self._saved: dict[tuple[str, int], _Saved] = {}
        """Names *Rename* saved, by agent and slot, until the frames have caught up
        (``_settle_saved``)."""
        self._completing = core.AGENT
        """The agent of the slot whose hooks the last sign-in is wiring (``_complete_finished``)."""
        self._on_screen = False
        self._auto_usage: bool | None = None
        """Automatic usage management as the file held it at the last read or save; ``None``
        before the first read, the tick disabled meanwhile."""
        self._places: Mapping[AccountKey, AutoPlace] = {}
        """Each account's place while it is on, as last read; empty while it is off."""

    # --- layout ------------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        self._add_kind = _remembered_add_kind()  # before the button is drawn: its words say it
        with VerticalScroll(id="accounts-body"):
            if self._aisquare_login:
                yield Static(Text("AISquare", style="bold"), classes="section-title")
                yield Static(aisquare_status_text(None), id="aisquare-status")
                yield Static("", id="aisquare-credits")
                yield Static("", id="aisquare-code")
                with Horizontal(classes="actions", id="aisquare-actions"):
                    yield Button("Sign in", id="aisquare-sign-in", variant="primary")
                    yield Button("Sign out", id="aisquare-sign-out")
                    yield Button("Cancel", id="aisquare-cancel", variant="warning")
                    yield Static("", id="aisquare-outcome")
            yield Static(
                Text("Coding agent accounts", style="bold"),
                id="accounts-title",
                classes="section-title",
            )
            yield Static(Text(ORDER_NOTE), id="accounts-order")
            with Horizontal(classes="actions", id="usage-bar"):
                # One add button (#106): the kind it names (``_paint_add``); its ▾ lists every
                # kind there is, an agent not installed with how to install it.
                yield Button("", id="claude-add", variant="primary", compact=True)
                kinds = Button("▾", id="accounts-add-kinds", variant="primary", compact=True)
                kinds.tooltip = "add another kind of account, and keep it on the button"
                yield kinds
                refresh = Button("↻ Refresh usage", id="usage-refresh", compact=True)
                refresh.tooltip = "ask every account now — otherwise at most once every 5 minutes"
                yield refresh
                yield Static(Text("last refreshed never", style="dim"), id="usage-age")
            yield Static("", id="fleet-summary")
            yield OutlinedCheckbox(
                AUTO_USAGE_LABEL,
                False,
                id="auto-usage",
                tooltip=AUTO_USAGE_TIP,
                compact=True,
                disabled=True,
            )
            yield Static("", id="auto-usage-line")
            yield OneModelBlock()
            with AccountsTable(id="accounts-table"):
                yield AccountsHeader(id="accounts-header")
                yield Vertical(id="account-rows")
            yield Vertical(id="own-homes")
            yield Static("", id="machine-sessions")
            with Horizontal(classes="actions", id="sessions-actions"):
                yield Button("Adopt a conversation…", id="sessions-adopt", compact=True)
            yield Static("", id="accounts-notice")
            with Horizontal(id="accounts-next-row"):
                yield Static("", id="accounts-next")
                yield Button("Enable", id="accounts-next-enable", variant="primary", compact=True)
                yield Button("Go to Welcome (w)", id="accounts-next-welcome", compact=True)
        with Vertical(id="login-box"):
            yield Static("", id="login-header")
            yield TerminalPane(None, escape_key=self.escape_key, id="login-pane")
            with Horizontal(id="login-actions"):
                yield Button("Cancel sign-in", id="login-cancel", variant="warning")

    def on_mount(self) -> None:
        if self._aisquare_login:
            self.query_one("#aisquare-code", Static).display = False
            self.query_one("#aisquare-cancel", Button).display = False
        self.query_one("#login-box", Vertical).display = False
        self.query_one("#accounts-next-row", Horizontal).display = False
        self._paint_aisquare()
        self._paint_add()
        if self.overview is not None:
            self._paint_claude(self.overview)
        self._usage_timer = self.set_interval(TICK_SECONDS, self.refresh_readings)

    def on_show(self) -> None:
        """The page is opened: read it, and each account's Keychain item once more, which no
        tick does by itself (``core.forget_keychain_reads``): a login signed in or out
        elsewhere, or a Keychain unlocked since the last read, shows here."""
        self._on_screen = True
        core.forget_keychain_reads()
        self.refresh_readings()
        self.read_auto_usage()  # the file may have changed meanwhile (App settings)
        self.query_one(OneModelBlock).watched = True
        self.query_one(OneModelBlock).read_rows_again(self._kinds_signed_in())

    def on_hide(self) -> None:
        self._on_screen = False
        self.query_one(OneModelBlock).watched = False

    def _kinds_signed_in(self) -> list[str]:
        """The agents with an account signed in, for the one model of every agent: not one whose
        accounts all run another company's models, which keep their own."""
        listed = self.overview.accounts if self.overview is not None else []
        own = (each.account.agent for each in listed if each.signed_in and each.provider is None)
        return list(dict.fromkeys(own))

    def on_unmount(self) -> None:
        """The page is leaving (``q``, usually): nothing transient may outlive it.

        Textual cancelling a thread worker does not stop its callable, so the
        device flow's own cancel flag is set — the wait returns within half a
        second and stores nothing. A Claude sign-in window is closed and its
        slot settled the way a poll would have: recorded if the login landed in
        the meantime, discarded if it was fresh and did not. No widget is
        touched here; they are being torn down under us. The one read made here
        rather than in a worker (on macOS a Keychain read): nothing is left on
        screen to keep answering, and a worker would not outlive the quit.
        """
        for timer in (self._login_timer, self._usage_timer):
            if timer is not None:
                timer.stop()
        if self._cancel_sign_in is not None:
            self._cancel_sign_in.set()
        self._settle_login_quietly()

    def _settle_login_quietly(self) -> None:
        login = self.login
        self.login = None
        if login is None:
            return
        with contextlib.suppress(TmuxError):
            login.server.kill_window(login.pane_id)
        with contextlib.suppress(Exception):
            if accounts_service.sign_in_landed(login.account, since=login.since) is not None:
                accounts_service.complete_sign_in(login.account)
            elif login.fresh:
                accounts_service.abandon_sign_in(login.account)

    def server(self, config: FleetSettings | None = None) -> TmuxServer:
        """The server given to the page, else the fleet's as ``config`` names it now."""
        return self._server if self._server is not None else fleet_service.server(config)

    # --- data in ----------------------------------------------------------------------------

    def show(self, overview: AccountsOverview) -> None:
        """A fresh frame from the shell: paint it, and re-read the AISquare session beside it.

        A session that changed since the last frame — a ``login`` or ``logout``
        in another terminal — re-reads the credits under the card at once
        rather than on the next minute tick: they are that session's.

        A frame that brings a signed-in slot the page has not asked about reads
        the usage too, when the page is on screen. Only ``on_show`` and the minute
        tick asked, so such a row said ``usage: …`` for up to a minute: the first
        frame, when the ``Show`` was handled before it (the shell hands the page
        its first frame after the switch to the page has been awaited), and a
        later frame with a slot just signed in, by ``+ Add`` here or in another
        terminal (review of #252). Keyed on the slots ASKED, not answered: this
        runs on every shell tick, and a reading that failed leaves its slots out
        of ``usage``, so keying on answers would ask again every tick. Off screen
        this does nothing, and ``on_show`` reads as before.
        """
        if overview is not self.overview:  # the shell re-hands its last frame on a click
            self._settle_saved(overview)
        listed = self._standing(self.overview)
        self.overview = overview
        previous = self.session
        if self._aisquare_login:
            self.session = self._read_session()
        if not self.is_mounted:
            return
        self._paint_aisquare()
        self._paint_claude(overview)
        if (
            self._missing is not None
            and install_words(self._missing, overview.installs.get(self._missing))[0]
        ):
            self._notice(f"{core.agent_label(self._missing)} is installed now: add the account")
        self._settle_enable(overview)
        if self.session != previous:
            self.refresh_credits()
        signed_in = {account_key(each.account) for each in overview.accounts if each.signed_in}
        self._asked &= signed_in  # one that left or signed out is asked again on its return
        if signed_in - self._asked:
            self.refresh_usage()
        if self._auto_usage and self._standing(overview) != listed:
            self.read_auto_usage()  # one added, disabled, removed or signed out: places anew
        block = self.query_one(OneModelBlock)
        if tuple(self._kinds_signed_in()) != block.kinds:
            block.read_rows_again(self._kinds_signed_in())

    @staticmethod
    def _standing(overview: AccountsOverview | None) -> list[tuple[ClaudeAccount, bool]]:
        """What of a frame an account's place depends on, beside its usage."""
        return [(s.account, s.signed_in) for s in overview.accounts] if overview else []

    def _env_token(self) -> bool:
        """Whether ``AISQUARE_TOKEN`` is what aisquare is using — not a session this page owns."""
        return self.session is not None and self.session.source == "env"

    def _paint_aisquare(self) -> None:
        if not self._aisquare_login:
            return
        busy = self._cancel_sign_in is not None
        self.query_one("#aisquare-status", Static).update(aisquare_status_text(self.session))
        signed_in = self.session is not None
        env_token = self._env_token()
        sign_in = self.query_one("#aisquare-sign-in", Button)
        sign_in.display = not busy
        sign_in.label = "Sign in again" if signed_in else "Sign in"
        # The same refusal `aisquare login` makes (`env_token_set`): a browser
        # sign-in would store a session the variable keeps overriding, and
        # retire the one on file for nothing.
        sign_in.disabled = env_token
        sign_out = self.query_one("#aisquare-sign-out", Button)
        sign_out.display = signed_in and not busy
        sign_out.disabled = env_token
        hint = (
            f"the token comes from {iam.TOKEN_ENV_VAR}, set where rlx started; off while it is"
            if env_token
            else None
        )
        sign_in.tooltip = hint
        sign_out.tooltip = hint

    def _settle_saved(self, frame: AccountsOverview) -> None:
        """Weigh a new frame against the names *Rename* saved that the frames have not shown.

        A saved name is the service's answer (``set_alias`` returns the stored
        account), and the row says it from the moment the write lands: the row
        that kept the frame's older name prefilled *Rename* with it, and an
        Enter taken as "confirm" put the old name back (review of #258, round 4).

        One frame read BEFORE a write can still arrive AFTER it: the shell's
        read in flight when the write landed (``FleetApp.refresh_accounts``
        reads one at a time and owes one more). Every read after that one
        starts after the write. So a saved name stands over the first new frame
        that disagrees and yields to the next: by then the frame is the
        registry's word, another terminal's rename included. A frame that
        agrees, or that no longer has the slot, settles it at once.
        """
        aliases = {
            (status.account.agent, status.account.slot): status.account.alias
            for status in frame.accounts
        }
        for whose, saved in list(self._saved.items()):
            if whose not in aliases or aliases[whose] == saved.alias or saved.outlived:
                del self._saved[whose]
            else:
                saved.outlived = True

    def _as_saved(self, status: ClaudeAccountStatus) -> ClaudeAccountStatus:
        """``status`` as the row shows it: with the name *Rename* saved, while one stands."""
        saved = self._saved.get((status.account.agent, status.account.slot))
        if saved is None or saved.alias == status.account.alias:
            return status
        account = status.account.model_copy(update={"alias": saved.alias})
        return status.model_copy(update={"account": account, "label": core.label(account)})

    def _own_kind(self) -> AccountKind:
        """The kind the add button adds, as the ▾ marks it: the one last chosen there, or Claude
        Code where that one cannot be added now (:func:`account_kinds`)."""
        kinds = account_kinds(self.overview, chosen=self._add_kind)
        return next(entry for entry in kinds if entry.default)

    def _paint_add(self) -> None:
        """The add button's words: the kind it adds, and on hover that kind with its stage's
        mark (``Amazon Ergo (beta)``, as the ▾ names it) and that ▾ changes it."""
        own = self._own_kind()
        add = self.query_one("#claude-add", Button)
        if str(add.label) != (words := add_label(own.name)):
            add.label = words
            add.refresh(layout=True)  # Textual repaints a new label in the old one's width
        add.tooltip = f"add a new {own.shown} account · ▾ changes which kind this button adds"

    def _paint_claude(self, overview: AccountsOverview) -> None:
        self._paint_add()
        table = self.query_one("#accounts-table", AccountsTable)
        table.show_months(accounts_service.month_column(overview.accounts))
        self._paint_rows(
            self.query_one("#account-rows", Vertical), self._in_order(overview.accounts)
        )
        self._paint_own(overview.own, marked=marks_shown(overview.accounts))
        self._paint_fleet_summary(overview)

    def _paint_own(self, homes: Sequence[ClaudeAccount], *, marked: bool) -> None:
        """A line for each home of the person's own that no agent is started on."""
        holder = self.query_one("#own-homes", Vertical)
        lines = {line.account.agent: line for line in holder.query(OwnHome)}
        for account in homes:
            if (line := lines.pop(account.agent, None)) is None:
                holder.mount(line := OwnHome(account))
            line.set_class(marked, "-marked")
        for gone in lines.values():
            gone.remove()

    def _in_order(self, statuses: Sequence[ClaudeAccountStatus]) -> list[ClaudeAccountStatus]:
        """``statuses`` as the table lists them: in the priority order they come in, or while
        automatic usage management is on in its own, each agent's together (they are numbered
        apart), those it does not use now last."""
        if not self._places:
            return list(statuses)
        agents = list(dict.fromkeys(status.account.agent for status in statuses))
        last = AutoPlace(None)

        def place(status: ClaudeAccountStatus) -> tuple[int, float]:
            found = self._places.get(account_key(status.account), last)
            return agents.index(status.account.agent), found.place or math.inf

        return sorted(statuses, key=place)

    def _paint_rows(self, holder: Vertical, statuses: list[ClaudeAccountStatus]) -> None:
        """Every agent's rows into the one table, in the one priority order; ↑/↓ end stops
        at its ends."""
        existing = {row.key: row for row in holder.query(AccountRow)}
        count = len(statuses)
        marked = marks_shown(statuses)
        shared = shared_slots(statuses)
        self.query_one("#accounts-header", AccountsHeader).mark(marked)
        for index, frame_status in enumerate(statuses):
            status = self._as_saved(frame_status)
            slot = status.account.slot
            whose = account_key(status.account)
            key = row_key(status.account, shared=slot in shared)
            row = existing.pop(key, None)
            first, last = index == 0, index == count - 1
            if row is None:
                row = AccountRow(status, shared=slot in shared, id=f"account-row-{key}")
                row.usage = self.usage.get(whose)
                row.trend = self.trends.get(whose)
                row.first, row.last, row.marked = first, last, marked
                row.place = self._places.get(whose)
                if index < len(holder.children):
                    holder.mount(row, before=index)
                else:
                    holder.mount(row)
            else:
                row.show(
                    status,
                    self.usage.get(whose),
                    first=first,
                    last=last,
                    trend=self.trends.get(whose),
                    marked=marked,
                    place=self._places.get(whose),
                )
                if index < len(holder.children) and holder.children[index] is not row:
                    holder.move_child(row, before=index)
        listed = {account_key(status.account) for status in statuses}
        for stale in existing.values():
            gone = account_key(stale.status.account)
            if gone not in listed:  # a row re-keyed as its number came to be shared keeps them
                self.usage.pop(gone, None)
                self.trends.pop(gone, None)  # a re-used slot must not inherit a projection
                self._read_at.pop(gone, None)
            stale.remove()

    def _paint_fleet_summary(self, overview: AccountsOverview | None = None) -> None:
        """The fleet in one line under the usage bar (#287), from the readings this page holds:
        ``All 3 Claude Code accounts: 58% left now · week: 1.8 of 3 accounts left · next
        weekly reset …``, named for what it counts (#106). Pure
        arithmetic on what was already read (``fleet_headroom_by_account``); empty with no
        reading."""
        frame = overview if overview is not None else self.overview
        statuses = frame.accounts if frame is not None else []
        summary = accounts_service.fleet_headroom_by_account(
            [status.account for status in statuses], self.usage
        )
        # Named as the rows name them, each account its own (#106).
        labels = accounts_service.display_labels_by_account(statuses)
        sentence = accounts_service.summary_sentence(
            summary,
            labels,
            # The signed-in accounts, as `accounts usage` counts them: a slot with no login
            # is no account the line could have read.
            counted=[status for status in statuses if status.signed_in],
            readings=self.usage,
        )
        self.query_one("#fleet-summary", Static).update(Text(sentence or "", style="bold"))

    # --- automatic usage management (OA10) -----------------------------------------------------

    def read_auto_usage(self) -> None:
        """Read the tick as the file holds it, and its line on the readings this page shows
        (``read_auto_usage``), off the UI thread; a read under way gives way to this one."""
        if not self.is_mounted:
            return
        statuses = list(self.overview.accounts) if self.overview is not None else []
        readings = dict(self.usage)
        self.run_worker(
            lambda: accounts_service.read_auto_usage(statuses, readings),
            name=AUTO_USAGE_WORKER,
            group=AUTO_USAGE_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )

    def _show_auto_usage(self, found: AutoUsage) -> None:
        """The tick as ``found`` holds it, its line under it, and the table in its order: on,
        each account's place where *↑*/*↓* were; off, the arrows and the priority order. Set
        here, the tick's change saves nothing."""
        settings = found.settings
        self._auto_usage = settings.auto_usage
        box = self.query_one("#auto-usage", Checkbox)
        if box.value != settings.auto_usage:
            with box.prevent(Checkbox.Changed):
                box.value = settings.auto_usage
        box.disabled = False
        self.query_one("#auto-usage-line", Static).update(Text(found.line))
        table = self.query_one("#accounts-table", AccountsTable)
        if not (settings.auto_usage or table.has_class("-auto")):
            return
        self._places = found.places
        table.set_class(settings.auto_usage, "-auto")
        agents = {agent for agent, _slot in found.places}
        on = AUTO_ORDER_NOTE_AGENTS if len(agents) > 1 else AUTO_ORDER_NOTE
        note = on if settings.auto_usage else ORDER_NOTE
        self.query_one("#accounts-order", Static).update(Text(note))
        if self.overview is not None:
            self._paint_claude(self.overview)

    @on(Checkbox.Changed, "#auto-usage")
    def _auto_usage_ticked(self, event: Checkbox.Changed) -> None:
        """The tick, saved alone at once, with Undo; its line read again. One set to what the
        file already holds writes nothing."""
        event.stop()
        if self._auto_usage is None or event.value == self._auto_usage:
            return
        held = settings_service.held_keys()
        if not self._save_auto_usage(event.value):
            return
        back, added = not event.value, settings_service.added_since(held)
        self.kept(
            f"{AUTO_USAGE_LABEL.lower()}: {'on' if event.value else 'off'}",
            lambda: self._save_auto_usage(back, unset=added),
        )

    def _save_auto_usage(self, on: bool, *, unset: Collection[Key] = ()) -> bool:
        """Save the tick as ``on``, shown, and read its line again; whether the file took it. One
        the file would not take goes back, and a toast says why. ``unset``: an Undo's
        (``settings.added_since``)."""
        box = self.query_one("#auto-usage", Checkbox)
        try:
            settings = settings_service.set_auto_usage(on, unset=unset)
        except Exception as exc:  # an unreadable file is not written over
            with box.prevent(Checkbox.Changed):
                box.value = bool(self._auto_usage)
            self.notify(f"not saved: {exc}", severity="warning", timeout=8, markup=False)
            return False
        self._auto_usage = settings.auto_usage
        if box.value != on:
            with box.prevent(Checkbox.Changed):
                box.value = on
        self.read_auto_usage()
        return True

    def _ref_of(self, account: ClaudeAccount) -> str:
        """How a command names ``account``: its row's ref, else as the last frame lists it."""
        row = self.row_for(account)
        if row is not None:
            return row.ref
        listed = self.overview.accounts if self.overview is not None else []
        return accounts_service.ref_for(account, [status.account for status in listed])

    def _name_of(self, account: ClaudeAccount) -> str:
        """What the page calls ``account``: its row's name (the alias, which a plain
        directory record does not carry), else the built-in one."""
        row = self.row_for(account)
        return row.status.label if row is not None else core.label(account)

    def rows(self) -> list[AccountRow]:
        return list(self.query(AccountRow))

    def row_of(self, key: int | str) -> AccountRow | None:
        """The row whose key (:func:`row_key`) is ``key``: its number, unless shared."""
        return next((row for row in self.rows() if row.key == str(key)), None)

    def row_for(self, account: ClaudeAccount) -> AccountRow | None:
        """``account``'s row: the one of its agent and number."""
        return next(
            (
                row
                for row in self.rows()
                if (row.status.account.agent, row.slot) == (account.agent, account.slot)
            ),
            None,
        )

    @staticmethod
    def _row_holding(widget: Widget) -> AccountRow | None:
        """The row a button or field is in: its ids end in a key that may hold dashes."""
        return next((node for node in widget.ancestors if isinstance(node, AccountRow)), None)

    def _notice(self, text: str, tone: str = "dim") -> None:
        self.query_one("#accounts-notice", Static).update(Text(text, style=_TONES.get(tone, "dim")))
        self._missing = None
        if not self.offers_enable:
            self._drop_step()  # said since

    def _aisquare_notice(self, text: str, tone: str = "dim") -> None:
        """What the AISquare *Sign in* or *Sign out* came to, beside its buttons.

        Not at the page's foot, where the coding agents' notices go: that was 28 rows under
        the button, so at 80x24 a failed sign-in (a 429, a 503) changed nothing on screen
        (the 0.10.1 release's exploratory test, 2026-11-18)."""
        self.query_one("#aisquare-outcome", Static).update(
            Text(text, style=_TONES.get(tone, "dim"))
        )

    def show_next_step(self, step: NextStep) -> None:
        """Under the notice of a sign-in that landed: the one step after it (#286), unless an
        earlier one's account waits to be enabled still.

        One that offers *Enable* is scrolled to, and stays in view whatever comes above it until
        the person scrolls: it is at the page's foot, below the edge of a small window. It does
        not take the keyboard: an Enter meant for the sign-in that just closed would enable the
        account."""
        if step.enable is None and self.offers_enable:
            return
        self._step = step
        self.query_one("#accounts-next", Static).update(Text(step.text, style="bold"))
        self.query_one("#accounts-next-enable", Button).display = step.enable is not None
        self.query_one("#accounts-next-welcome", Button).display = step.welcome
        self.query_one("#accounts-next-row", Horizontal).display = True
        self.query_one("#accounts-body", VerticalScroll).anchor(step.enable is not None)

    @property
    def offers_enable(self) -> bool:
        """Whether the step shown is to enable the account of a sign-in that landed."""
        return self._step is not None and self._step.enable is not None

    def _drop_step(self) -> None:
        self._step = None
        self.query_one("#accounts-next-row", Horizontal).display = False
        self.query_one("#accounts-body", VerticalScroll).anchor(False)

    def _settle_enable(self, overview: AccountsOverview) -> None:
        """A step that offers *Enable* is over once ``overview`` has its account enabled, by
        whatever way, and the one after its sign-in follows; or once the account is gone."""
        landed = self._step.enable if self._step is not None else None
        if landed is None or landed.held is None:
            return
        key = account_key(landed.held)
        now = next((s.account for s in overview.accounts if account_key(s.account) == key), None)
        if now is None:
            self._drop_step()
            self.post_message(SignInAbandoned())
        elif core.auto_selectable(now) and not now.disabled:
            self._drop_step()
            self.post_message(SignInLanded(landed.slot, landed.ref))

    def next_step_shown(self) -> str | None:
        """The next step's text while it is shown, else ``None`` (what a test reads)."""
        if not self.query_one("#accounts-next-row", Horizontal).display:
            return None
        visual = self.query_one("#accounts-next", Static).visual
        return getattr(visual, "plain", None)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "go_welcome":
            button = self.query_one("#accounts-next-welcome", Button)
            return bool(self.query_one("#accounts-next-row", Horizontal).display and button.display)
        return True

    @on(Button.Pressed, "#accounts-next-enable")
    def _enable_the_new_one(self) -> None:
        landed = self._step.enable if self._step is not None else None
        if landed is not None and landed.held is not None:
            self._take_out_of_picks(landed.ref, landed.held, False)

    @on(Button.Pressed, "#accounts-next-welcome")
    def action_go_welcome(self) -> None:
        self.post_message(WelcomeRequested())

    # --- usage (the one thing here that costs a request) ---------------------------------------

    @while_running
    def refresh_readings(self) -> None:
        """The page's minute tick (and its ``on_show``): the Claude slots' usage, through the
        cache, and the workspaces' credits — and the "last refreshed" line, which ages.

        Two refreshes side by side, not one riding the other's tail: each has
        its own reason to stop short (no signed-in Claude slot; no AISquare
        session), and the credits used to inherit the usage refresh's — a
        user signed in to AISquare with no Claude slot signed in never saw
        them (review of #173, round 1).
        """
        self.refresh_usage()
        self.refresh_credits()
        self._paint_usage_age()

    def refresh_usage(self, *, force: bool = False) -> None:
        """Read every signed-in slot's usage off the UI thread, if the page is on screen.

        Through the shared five-minute cache (``cached_usage_with_trends``): a
        slot is asked only when its newest reading is :data:`USAGE_SECONDS` old,
        so opening the page, its minute tick and a frame with a new slot cost no
        request while the readings are fresh. ``force`` is *↻ Refresh usage*: it
        asks every slot now, and takes over from a read already running. A read
        asked for while one runs is owed, and made once that one ends.

        Every signed-in slot, not only those with a readable token: the service
        answers an unreadable (a locked Keychain) or expired token with its reason and
        no request, and that reason is what the row must show instead of a
        ``usage: …`` that never resolves.
        """
        if not self._on_screen or self.overview is None:
            return
        self.run_worker(
            lambda: accounts_service.statusline_sessions(since=SESSIONS_WINDOW),
            name=SESSIONS_WORKER,
            group=SESSIONS_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )
        accounts = [status.account for status in self.overview.accounts if status.signed_in]
        if not accounts:
            return
        if not force and self._usage_running():
            self._usage_owed = True
            return
        self._asked.update(account_key(account) for account in accounts)
        self._usage_forced = force
        # Each reading fetched is RECORDED (#146), and the trends are read from that
        # history in one store open: a store that cannot be written costs the trends;
        # the readings still paint.
        self._usage_worker = self.run_worker(
            lambda: accounts_service.cached_usage_with_trends(accounts, force=force),
            name=USAGE_WORKER,
            group=USAGE_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )
        self._paint_usage_age()

    def _usage_running(self) -> bool:
        return self._usage_worker is not None and not self._usage_worker.is_finished

    @on(Button.Pressed, "#usage-refresh")
    def _refresh_usage_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.refresh_usage(force=True)

    def _paint_usage_age(self) -> None:
        """``last refreshed 3m ago`` — the OLDEST reading the usable rows hold that was
        actually read; ``never`` before the first. A usable row whose latest try read nothing
        (an unreachable endpoint, an HTTP error), or whose figure a later try failed to
        renew (``last_failed_at``: the cache keeps the figure on the row), adds ``· last try
        failed just now``, the newest such try: a failure is never passed off as a refresh,
        nor hidden by the figure before it. ``refreshing…`` — and *↻ Refresh usage* off —
        while a read that asks runs: the button's, or the first; a tick's read is the
        cache's, and the line stays as it is through it.

        A row that needs a login (signed out, its token expired or refused) or whose token
        this CLI cannot read (missing, a locked Keychain) counts in neither half
        (``usage_is_readable``, the CLI's rule too): its own usage cells say so, and an account
        left expired would otherwise say "failed" every tick. A locked row showing what the
        Mac's asq took (``recorded_elsewhere``) is said apart, as every surface says it:
        ``via the Mac's asq · 2m ago``, the oldest such reading.
        """
        # A tick's read is the cache's: it asks nothing while the readings are fresh, and
        # said "refreshing…" (the button off) every minute for no request. Said for a read
        # that asks — *↻ Refresh usage*'s, or the first, with nothing read yet.
        running = self._usage_running()
        # Only readings taken over the network refresh: a Codex row's is what its sessions
        # recorded, as old as its last turn, and says so on the row (``reading_age``).
        keys = [
            key
            for row in self.rows()
            if core.kind(row.status.account.agent).network_usage
            and accounts_service.usage_is_readable(
                row.status, self.usage.get(key := account_key(row.status.account))
            )
        ]
        read = [self._read_at[key] for key in keys if key in self._read_at]
        failed = [
            when
            for key in keys
            if (reading := self.usage.get(key)) is not None
            and (when := reading.last_failed_at if reading.available else reading.fetched_at)
            is not None
        ]
        via = [
            when
            for row in self.rows()
            if (reading := self.usage.get(account_key(row.status.account))) is not None
            and reading.recorded_elsewhere
            and not reading.kept
            and (when := reading.fetched_at) is not None
        ]
        refreshing = running and (self._usage_forced or not (read or via))
        self.query_one("#usage-refresh", Button).disabled = refreshing
        if refreshing:
            said = "refreshing…"
        else:
            parts: list[str] = []
            if read or failed or not via:
                age = accounts_service.describe_age(min(read)) if read else "never"
                parts.append(f"last refreshed {age}")
                if failed:
                    parts.append(f"last try failed {accounts_service.describe_age(max(failed))}")
            if via:
                parts.append(
                    f"{accounts_service.VIA_THE_MAC} · {accounts_service.describe_age(min(via))}"
                )
            said = " · ".join(parts)
        self.query_one("#usage-age", Static).update(Text(said, style="dim"))

    def refresh_credits(self) -> None:
        """The destination workspaces' credits (#143), off the UI thread, for this session.

        Called on the minute tick and whenever the session changes (a sign-in
        or sign-out here, or a frame that read a different one). A session
        other than the one the line was drawn for — none, or another sign-in —
        empties the line at once and cancels a reading still in flight for the
        previous one, on screen or not: the page keeps its line while hidden,
        and showing it again must not put the last session's bars under this
        session's card (review of #173, round 2). The new session's are read
        when the page is on screen.
        """
        session = self.session
        if session != self._credits_for:
            self.workers.cancel_group(self, CREDITS_WORKER)
            self.query_one("#aisquare-credits", Static).update("")
            self._credits_for = session
        if session is None or not self._on_screen:
            return
        self.run_worker(
            lambda: (session, _read_credits(session)),
            name=CREDITS_WORKER,
            group=CREDITS_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )

    def _show_credits(self, session: iam.Session, readings: list[WorkspaceCredits]) -> None:
        if session != self.session:
            return  # read for a session that has since gone or changed; not this card's
        self.query_one("#aisquare-credits", Static).update(credits_text(readings))

    def _show_usage(self, fetched: dict[AccountKey, tuple[ClaudeUsage, UsageTrend | None]]) -> None:
        for key, (usage, trend) in fetched.items():
            self.usage[key] = usage
            self.trends[key] = trend
            if usage.available and usage.fetched_at is not None:
                self._read_at[key] = usage.fetched_at
        for row in self.rows():
            if (key := account_key(row.status.account)) in fetched:
                usage, trend = fetched[key]
                row.show(row.status, usage, trend=trend, place=row.place)
        self._paint_fleet_summary()
        self.read_auto_usage()

    # --- AISquare: the device flow as a card ------------------------------------------------------

    @on(Button.Pressed, "#aisquare-sign-in")
    def _start_sign_in(self) -> None:
        if self._cancel_sign_in is not None:
            return
        if self._env_token():
            self._aisquare_notice(
                f"{iam.TOKEN_ENV_VAR} is set where rlx started, so rlx is using that token: "
                "the browser sign-in is off while it is.",
                "warn",
            )
            return
        cancel = threading.Event()
        self._cancel_sign_in = cancel
        self._aisquare_notice("")
        code = self.query_one("#aisquare-code", Static)
        code.update(Text("Contacting the identity provider…", style="dim"))
        code.display = True
        self.query_one("#aisquare-cancel", Button).display = True
        self._paint_aisquare()
        self.run_worker(
            lambda: self._device_flow(cancel),
            name=SIGN_IN_WORKER,
            group=SIGN_IN_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )

    def _device_flow(self, cancel: threading.Event) -> iam.Session:
        """Runs in a thread: discovery, the grant, the browser, the wait, the stored session."""
        api_url = iam.resolve_api_url()
        endpoints = iam.discover(api_url)
        grant = iam.start_device_authorization(endpoints)
        self.app.call_from_thread(self._show_grant, grant, None)
        # The helper owns the decision: an explicit BROWSER wins over the
        # headless heuristics (an SSH session with a bridge browser configured),
        # exactly as the terminal sign-in lets it.
        opened = browser.open_url(grant.verification_uri_complete)
        self.app.call_from_thread(self._show_grant, grant, opened)
        token = device_flow.wait_for_token(endpoints, grant, cancelled=cancel.is_set)
        # The commit checks the flag once more after the userinfo request, the
        # last thing before the session is written: nothing is stored past a Cancel.
        return device_flow.commit_sign_in(
            api_url, endpoints, token, client_id=grant.client_id, cancelled=cancel.is_set
        )

    def _show_grant(self, grant: iam.DeviceAuthorization, opened: bool | None) -> None:
        self.query_one("#aisquare-code", Static).update(grant_text(grant, opened=opened))

    @on(Button.Pressed, "#aisquare-cancel")
    def _cancel_aisquare_sign_in(self) -> None:
        if self._cancel_sign_in is not None:
            self._cancel_sign_in.set()

    def _sign_in_finished(self, worker: Worker[Any], state: WorkerState) -> None:
        self._cancel_sign_in = None
        self.query_one("#aisquare-code", Static).display = False
        self.query_one("#aisquare-cancel", Button).display = False
        if state is WorkerState.SUCCESS and isinstance(worker.result, iam.Session):
            self.session = worker.result
            who = self.session.email or self.session.sub or "you"
            if self.session.unrestricted:
                # The service warns on stderr, which Textual captures while it runs.
                self._aisquare_notice(
                    f"✓ Signed in to AISquare as {who}, but {iam.unrestricted_warning()}", "warn"
                )
            else:
                self._aisquare_notice(f"✓ Signed in to AISquare as {who}", "ok")
            self.post_message(AccountsChanged())
            self.refresh_credits()  # the new session's workspaces, not a minute from now
        elif state is WorkerState.ERROR:
            error = worker.error
            if isinstance(error, iam.IamError) and error.code == "cancelled":
                self._aisquare_notice("Sign-in cancelled. Nothing was stored.")
            elif isinstance(error, iam.IamError):
                self._aisquare_notice(f"✗ {error.message}", "error")
            else:
                self._aisquare_notice(f"✗ sign-in failed: {type(error).__name__}: {error}", "error")
        self._paint_aisquare()

    @on(Button.Pressed, "#aisquare-sign-out")
    def _start_sign_out(self) -> None:
        session = self.session
        if session is None or session.source == "env":
            return
        self.query_one("#aisquare-sign-out", Button).disabled = True
        self.run_worker(
            lambda: _sign_out(session),
            name=SIGN_OUT_WORKER,
            group=SIGN_OUT_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )

    def _sign_out_finished(self, worker: Worker[Any], state: WorkerState) -> None:
        self.session = self._read_session()
        if state is WorkerState.SUCCESS and isinstance(worker.result, SignOutOutcome):
            outcome = worker.result.session
            said = "✓ Signed out of AISquare" + (
                "" if outcome.revoked else " (locally — the server could not be reached to revoke)"
            )
            tone = "ok"
            if not outcome.restricted:
                # As for a sign-in: the service warns on stderr, which Textual captures.
                said, tone = f"{said}, but {iam.unrestricted_warning(signed_out=True)}", "warn"
            owed = worker.result.keys.revocations.owed
            if owed:
                said = f"{said}; {destinations.describe_owed(owed)} — {destinations.revoke_retry()}"
                tone = "warn"
            self._aisquare_notice(said, tone)
            self.post_message(AccountsChanged())
        elif state is WorkerState.ERROR:
            self._aisquare_notice(f"✗ sign-out failed: {worker.error}", "error")
        self._paint_aisquare()
        self.refresh_credits()

    # --- Claude Code: a sign-in window, watched --------------------------------------------------

    @on(Button.Pressed, "#claude-add")
    def _add_own_kind(self, event: Button.Pressed) -> None:
        """*+ Add … account*: an account of the kind the button names (:meth:`_own_kind`)."""
        event.stop()
        self.add_account(self._own_kind().kind, near=event.button.region)

    @on(Button.Pressed, "#accounts-add-kinds")
    def _add_account_kinds(self, event: Button.Pressed) -> None:
        """The add button's ▾: every kind of account, under the button (#106). The one chosen is
        added at once, and is the button's own from then on: unless nothing was started."""
        event.stop()
        from aisquare.cli.ui.account_menus import AddAccountMenu

        near = event.button.region

        # A name no other function has, as ``row_menu_closed`` below.
        def add_menu_closed(kind: str | None) -> None:
            if kind is None or not self.add_account(kind, near=near):
                return
            self._add_kind = kind
            _remember_add_kind(kind)
            self._paint_add()

        def kinds_in(overview: AccountsOverview) -> list[AccountKind]:
            self.show(overview)  # what is chosen there is added by this page's frame
            return account_kinds(overview, chosen=self._add_kind)

        kinds = account_kinds(self.overview, chosen=self._add_kind)
        self.app.push_screen(AddAccountMenu(near, kinds, kinds_in=kinds_in), add_menu_closed)

    @on(Button.Pressed, ".own-home-add")
    def _add_beside_own(self, event: Button.Pressed) -> None:
        """*Make an rlx account*, beside a home of the person's own (:class:`OwnHome`)."""
        event.stop()
        if isinstance(line := event.button.parent, OwnHome):
            self.add_account(line.account.agent, near=event.button.region)

    def add_account(self, kind: str, *, near: Region) -> bool:
        """Add an account of ``kind`` (an agent's id, or one of ``account_menus.KEY_KINDS``):
        its sign-in below, its provider's box, or first, under ``near``, which of its ways to
        sign in; whether any opened. One whose agent is not installed says how to install it, one
        that rlx does not start why, and makes nothing, as a sign-in refused while another is open
        does."""
        from aisquare.cli.ui.account_menus import ERGO, KEY_KINDS
        from aisquare.core.agent_adapters import claude_provider

        entry = next((each for each in account_kinds(self.overview) if each.kind == kind), None)
        if entry is not None and not entry.installed:
            # A fact to read, not an alarm: the page's own dim ink (AC5 of #6762; K1R of #824,
            # MINOR 4), never a warning's yellow.
            needs = core.AGENT if kind in KEY_KINDS else kind
            found = self.overview.installs.get(needs) if self.overview is not None else None
            too_old = found.too_old if found is not None and found.installed else None
            self._notice(
                agent_core.only_in_wsl(needs)
                or too_old
                or f"{core.agent_label(needs)} is not installed — {install_hint(needs)}, then "
                "add the account again"
            )
            self._missing = needs if found is None or not found.installed else None
            return False
        if kind in KEY_KINDS:
            self.open_key_box(ERGO_NAME if kind == ERGO else claude_provider.KIMI)
            return True
        if ways := core.kind(kind).sign_ins:
            return not self._sign_in_is_open() and self._ask_how(kind, ways, near)
        before = self.login
        self.begin_claude_sign_in(None, agent=kind)  # a fresh slot of that agent's
        return self.login is not None and self.login is not before

    def begin_new_account(self, agent: str | None) -> None:
        """A new account of ``agent`` (Claude Code's for ``None``) asked for elsewhere, the
        picker or Welcome: its sign-in, or first which of its ways, once this page is drawn."""
        ways = core.kind(agent).sign_ins if agent is not None else ()
        if agent is None or not ways:
            self.begin_claude_sign_in(None, agent=agent)
        elif not self._sign_in_is_open():
            self.call_after_refresh(lambda: self._ask_how(agent, ways, self.region))

    def _ask_how(self, agent: str, ways: Sequence[SignIn], near: Region) -> bool:
        """The menu of ``ways`` to sign a new account of ``agent`` in, under ``near``: the one
        chosen opens below."""
        from aisquare.cli.ui.account_menus import SignInMenu

        # A name no other function has, as ``row_menu_closed`` below.
        def sign_in_menu_closed(way: str | None) -> None:
            if way is not None:
                self.begin_claude_sign_in(None, agent=agent, sign_in=way)
            else:
                self.post_message(SignInAbandoned())

        self.app.push_screen(SignInMenu(near, ways), sign_in_menu_closed)
        return True

    def _sign_in_is_open(self) -> bool:
        """Whether a sign-in is open below already, which the page then says."""
        opening = self.login.account if self.login is not None else self._login_opening
        if opening is None:
            return False
        self._notice(f"a sign-in for {self._name_of(opening)} is already open below", "warn")
        return True

    def open_kimi(self, replacing: int | None = None) -> None:
        """The Kimi box (``ui.kimi_dialog``): a Claude Code account on a Kimi Code subscription,
        a key and no sign-in window; ``replacing`` opens it on that Kimi account's re-key, a
        row's *Replace key*."""
        from aisquare.cli.ui.kimi_dialog import KimiAddScreen, added_words, kimi_slots_listed

        def answered(added: object) -> None:
            if added is None:
                return
            self._notice(added_words(added), "ok")  # type: ignore[arg-type]
            self.post_message(AccountsChanged())

        existing = None if self.overview is None else kimi_slots_listed(self.overview.accounts)
        self.app.push_screen(KimiAddScreen(existing, replacing=replacing), answered)

    def open_ergo(self, replacing: int | None = None) -> None:
        """The Amazon Ergo box (``ui.provider_dialog.ErgoAddScreen``): a Claude Code account on
        an Amazon Bedrock API key, its AWS Region and inference profile, and no sign-in window;
        ``replacing`` opens it on that Ergo account's re-key, a row's *Replace key*."""
        from aisquare.cli.ui.provider_dialog import ErgoAddScreen, added_words, slots_listed

        def answered(added: object) -> None:
            if added is None:
                return
            self._notice(added_words(added), "ok")  # type: ignore[arg-type]
            self.post_message(AccountsChanged())

        existing = (
            None if self.overview is None else slots_listed(self.overview.accounts, ERGO_NAME)
        )
        self.app.push_screen(ErgoAddScreen(existing, replacing=replacing), answered)

    def open_key_box(self, provider: str, replacing: int | None = None) -> None:
        """The box of ``provider`` (a ``claude_provider.PROVIDERS`` name): Kimi's or Ergo's."""
        if provider == ERGO_NAME:
            self.open_ergo(replacing)
        else:
            self.open_kimi(replacing)

    _ROW_BUTTONS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("account-login-", "login"),
        ("account-fix-", "login"),
        ("account-remove-", "remove"),
        ("account-up-", "up"),
        ("account-down-", "down"),
        ("account-toggle-", "toggle"),
    )
    """Each row button's id stem and what it does (:meth:`act_on_row`); a narrow row's fix
    (``account-fix-``) is its action, beside the words that say why."""

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id or ""
        row = self._row_holding(event.button)
        if row is None or not button_id.startswith("account-"):
            return
        if button_id.startswith("account-more-"):
            event.stop()
            self._open_row_menu(row, event.button)
            return
        for stem, what in self._ROW_BUTTONS:
            if button_id.startswith(stem):
                event.stop()
                self.act_on_row(row, what)
                return

    def _open_row_menu(self, row: AccountRow, button: Button) -> None:
        """A narrow row's ⋯: its action and its arranging buttons, in one menu."""
        from aisquare.cli.ui.account_menus import AccountRowMenu

        # A name no other function has: tests/test_config_writes_stay_in_the_cli.py links calls
        # by bare name, and a `chosen` the hook paths call would reach act_on_row through it.
        def row_menu_closed(what: str | None) -> None:
            if what is not None and row.is_mounted:
                self.act_on_row(row, what)

        self.app.push_screen(AccountRowMenu(button.region, row.menu_entries()), row_menu_closed)

    def act_on_row(self, row: AccountRow, what: str) -> None:
        """What a row's button (or its ⋯ entry) does: ``login`` (its action: *Log in*, *Log in
        again*, or a Kimi slot's *Replace key*), ``remove``, ``up``/``down``, ``toggle``."""
        ref = row.ref  # the number, or `codex:5` where two agents' accounts hold 5 (#100)
        if what == "login":
            if (provided := row.status.provider) is not None:
                self.open_key_box(provided.name, replacing=row.slot)
            else:
                self.begin_claude_sign_in(ref)
        elif what == "remove":
            self.remove_claude_account(ref)
        elif what in ("up", "down") and self._auto_usage:
            self._notice(AUTO_ORDER_MOVE)
        elif what in ("up", "down"):
            direction: accounts_service.Direction = "up" if what == "up" else "down"
            self.arrange_accounts(
                lambda: accounts_service.move(ref, direction),
                done=f"✓ slot {ref} moved {direction} in the priority order",
            )
        elif what == "toggle":
            held = row.status.account.disabled or not core.auto_selectable(row.status.account)
            self._take_out_of_picks(ref, row.status.account, not held)

    def _take_out_of_picks(self, ref: str, account: ClaudeAccount, disabling: bool) -> None:
        """*Disable* the account ``ref`` names, or *Enable* it, by its row or by the step after
        its sign-in."""
        outcome = "disabled — never picked automatically" if disabling else "enabled"
        if not disabling:
            from aisquare.core.agent_adapters import claude_provided

            if core.needs_opt_in(account):  # as `accounts enable` says
                outcome += f" — {claude_provided.enabled_note(account)}"
        self.arrange_accounts(
            lambda: accounts_service.set_disabled(ref, disabling),
            done=f"✓ slot {ref} {outcome}",
        )

    # --- arranging (#145): order, disabled ----------------------------------------------

    def arrange_accounts(self, change: Callable[[], object], *, done: str) -> None:
        """Run one registry write off the UI thread, then let the shell re-read the page.

        The write is a local SQLite statement, but the store's busy timeout is
        seconds, not milliseconds, and a wedged ``context.db`` must not freeze
        the UI — so it runs as a thread worker like *Remove* does. The row is
        NOT updated optimistically: the shell's next frame (``AccountsChanged``)
        is what the page shows, so what the operator sees is what was written.

        ``done`` travels WITH the work, as the worker's result: kept on the page,
        a second click overwrote it before the first worker reported — a thread
        worker ``exclusive`` cancels still finishes — and the notice named the
        wrong action (review of #205, fourth round).

        One write at a time, and every one reported. ``exclusive`` cancelled the
        earlier worker on paper only, since a thread cannot be stopped: two
        quick ▲ clicks ran two read-then-write ``move`` calls at once and one
        step was lost, and the cancelled worker's notice never showed (review of
        the #205 fold, round 1). The lock takes the writes in turn instead, and
        each worker reports its own ``done``.
        """

        def work() -> str:
            with self._arranging:
                change()
            return done

        self.run_worker(
            work,
            name=ARRANGE_WORKER,
            group=ARRANGE_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _arrange_finished(self, worker: Worker[Any], state: WorkerState) -> None:
        if state is WorkerState.SUCCESS and isinstance(worker.result, str):
            self._notice(worker.result, "ok")
        elif state is WorkerState.ERROR:
            self._notice(f"✗ {worker.error}", "error")
        self.post_message(AccountsChanged())

    # --- naming: the alias `aisquare accounts alias` sets ---------------------------------------

    @on(AccountRow.RenameRequested)
    def _rename_requested(self, event: AccountRow.RenameRequested) -> None:
        event.stop()
        self.open_rename(event.key)

    def open_rename(self, key: int | str) -> None:
        """Open the name's field on the row keyed ``key`` (:func:`row_key`: its number, unless
        shared); another row's closes unsaved: one at a time."""
        key = str(key)
        for row in self.rows():
            if row.key != key and row.renaming:
                row.close_rename()
        target = self.row_of(key)
        if target is not None:
            on_its_way = [write.submitted for write in self._renames.values() if write.key == key]
            target.open_rename(on_its_way[-1] if on_its_way else None)  # the latest sent

    @on(Input.Submitted, ".account-alias")
    def _rename_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        row = self._row_holding(event.input)
        if row is not None:
            self.commit_rename(row.key, event.value)

    @on(AliasInput.Left)
    def _rename_left(self, event: AliasInput.Left) -> None:
        """Focus-out saves, as Enter does — once, and only while the field is still open.

        Not when the terminal itself lost the focus (Textual blurs the focused widget
        then and gives it back on return), and not for the text an Enter already sent:
        that write's own result closes the field.
        """
        event.stop()
        row = self._row_holding(event.field)
        if row is None or not row.renaming or not self.app.app_focus:
            return
        sent = [
            write.submitted
            for write in self._renames.values()
            if write.key == row.key and write.opening == row.openings
        ]
        if sent and sent[-1] == event.field.value:
            return
        self.commit_rename(row.key, event.field.value)

    def commit_rename(self, key: int | str, typed: str) -> None:
        """Save what the field says — or, when that is the name it opened with, just close it."""
        row = self.row_of(key)
        if row is not None and row.unchanged(typed):
            row.close_rename()
            return
        self.rename_account(key, typed)

    @on(AliasInput.Cancelled)
    def _rename_cancelled(self, event: AliasInput.Cancelled) -> None:
        event.stop()
        row = self._row_holding(event.field)
        if row is None:
            return
        row.close_rename()
        if any(write.key == row.key for write in self._renames.values()):
            # Esc closes the field; it cannot stop a write already sent, so it must not
            # say nothing changed — that write's own notice follows (review of #258).
            self._notice(
                f"slot {row.ref}: field closed — the name already sent is still being saved; "
                "its result follows"
            )
        else:
            self._notice(f"slot {row.ref}: rename cancelled — nothing changed")

    def rename_account(self, key: int | str, typed: str, *, undoing: bool = False) -> None:
        """Name the row keyed ``key`` ``typed`` (blank: unname it) off the UI thread, as
        ``accounts alias`` does.

        The service judges the name — :func:`core.normalise_alias`'s rules, and
        whether another slot has it — so nothing is checked here. A refusal is
        the worker's error: the notice says it and the field stays open with
        what was typed, to be corrected. The write takes the arranging lock, so
        it waits its turn behind a *↑* or *↓* still writing. On success
        the row says the name the service stored at once, and the page re-reads
        as an arrangement does; :meth:`_settle_saved` decides when the frames
        have the last word again.

        The write is kept in :attr:`_renames` until it reports, with what the
        field said when it was sent and which opening of the field sent it. So
        success closes the field only while it is that opening and still says
        that: text typed after Enter, while the write waited, is the next name,
        and closing on it threw it away unsaved; a second Enter saves it. A field
        closed and reopened meanwhile is the user's new edit, prefilled with the
        name on its way, and stays open. And Esc meanwhile does not claim
        nothing changed (review of #258).
        """
        alias = typed.strip() or None
        key = str(key)
        named = self.row_of(key)
        ref = named.ref if named is not None else key  # `codex:5` where 5 is shared (#100)
        previous = named.status.account.alias if named is not None else None

        def work() -> _Renamed:
            with self._arranging:
                account = accounts_service.set_alias(ref, alias)
            if alias is None:
                return _Renamed(account, f"✓ slot {ref}: alias cleared", previous, undoing)
            return _Renamed(
                account, f"✓ slot {ref} is now called {account.alias}", previous, undoing
            )

        worker = self.run_worker(
            work,
            name=RENAME_WORKER,
            group=RENAME_WORKER,
            thread=True,
            exit_on_error=False,
        )
        # Before the worker can report: its state change is handled on this thread.
        row = self.row_of(key)
        self._renames[worker] = _RenameWrite(key, typed, row.openings if row is not None else 0)

    def _rename_finished(self, worker: Worker[Any], state: WorkerState) -> None:
        write = self._renames.pop(worker, None)
        if state is WorkerState.SUCCESS and isinstance(worker.result, _Renamed):
            stored = worker.result.account
            self._notice(worker.result.said, "ok")
            if not worker.result.undoing and write is not None:
                # Kept as every settings change is (M5): ctrl+z names the slot as it was.
                back, key = worker.result.previous or "", write.key
                self.kept(
                    f"slot {stored.slot}'s name",
                    lambda: self.rename_account(key, back, undoing=True),
                )
            self._saved[(stored.agent, stored.slot)] = _Saved(stored.alias)
            if self.overview is not None:
                self._paint_claude(self.overview)  # the label and the next prefill say it now
            row = self.row_of(write.key) if write is not None else None
            # Closed only if it is the opening that sent the write and still says what it
            # saved: anything typed since, or a field reopened since, is the next edit.
            sent_from_here = (
                write is not None
                and row is not None
                and row.openings == write.opening
                and row.alias_field.value == write.submitted
            )
            if row is not None and row.renaming and sent_from_here:
                row.close_rename()
        elif state is WorkerState.ERROR:
            self._notice(f"✗ {worker.error}", "error")
            row = self.row_of(write.key) if write is not None else None
            # Refused, the field stays open to correct — while the user is still in it.
            # A name saved by leaving the field is not left open behind them, unfocused.
            if (
                write is not None
                and row is not None
                and row.renaming
                and row.openings == write.opening
                and not row.alias_field.has_focus
            ):
                row.close_rename()
        self.post_message(AccountsChanged())

    def begin_claude_sign_in(
        self, slot: int | str | None, *, agent: str | None = None, sign_in: str | None = None
    ) -> None:
        """Open Claude Code on ``slot`` (a fresh slot when ``None``; ``codex:5`` names one of two
        agents' accounts in one number) in a pane, watched.

        ``agent`` is whose fresh slot ``None`` makes, Claude Code's when ``None``: ``codex``
        opens ``codex login --device-auth`` in a new Codex slot. An existing slot is its own
        agent's, whatever is passed. ``sign_in`` names a fresh slot's way to sign in, of an
        agent with several (``AgentAccounts.sign_ins``).

        *Add* and *Log in* both come here. A slot still holding a login — an
        expired or rejected token, a Codex ``auth.json`` ``codex login`` replaces — is
        watched for a DIFFERENT login (``login_fingerprint``, the slot's agent's): the
        stale one is a signed-in directory, and the window closed at the first poll,
        before Claude Code had refreshed it or ``codex login`` had written. That
        login is read before the window opens (a Claude Code starting there may
        refresh the token at once, which is the new login), off the UI thread
        (:data:`LOGIN_OPEN_WORKER`): on macOS it is a Keychain read.
        """
        if self._sign_in_is_open():
            return
        try:
            account = accounts_service.begin_sign_in(
                slot, agent=agent or core.AGENT, sign_in=sign_in
            )
        except accounts_service.AccountsError as exc:
            self._notice(f"✗ {exc}", "error")
            self.post_message(SignInAbandoned())
            return
        if slot is None:
            self._open_login_window(account, fresh=True, since=None)
            return
        self._login_opening = account
        self.run_worker(
            lambda: (account, accounts_service.login_fingerprint(account)),
            name=LOGIN_OPEN_WORKER,
            group=LOGIN_OPEN_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _login_read(self, worker: Worker[Any], state: WorkerState) -> None:
        """The login a *Log in* opens over was read: open its window now. One that could not
        be read (a locked Keychain) opens none: the window could not tell the login already
        stored from a new one, and would close on it at the first poll as signed in."""
        account, self._login_opening = self._login_opening, None
        if account is None:
            return
        if state is not WorkerState.SUCCESS or not isinstance(worker.result, tuple):
            error = worker.error
            why = (
                str(error)
                if isinstance(error, accounts_service.LoginUnreadable)
                else f"it could not be read ({error or 'cancelled'})"
            )
            self._notice(f"✗ {self._name_of(account)}: no log-in opened — {why}", "error")
            self.post_message(SignInAbandoned())
            return
        self._open_login_window(account, fresh=False, since=worker.result[1])

    def _open_login_window(self, account: ClaudeAccount, *, fresh: bool, since: str | None) -> None:
        try:
            # One read of [fleet] for the server and for the check before a server starts
            # there. A server kept from the page's first sign-in kept the socket of that day,
            # while the check read today's (review of #259, round 5).
            config = fleet_service.settings()
            server = self.server(config)
            window = accounts_service.open_sign_in_window(
                account, server, cwd=self.sign_in_cwd, config=config
            )
        except (TmuxError, fleet_service.FleetError) as exc:
            if fresh:
                accounts_service.abandon_sign_in(account)
            self._notice(f"✗ could not open a sign-in window: {exc}", "error")
            self.post_message(SignInAbandoned())
            return
        self.login = _ClaudeLogin(account, window.pane_id, server, fresh, since)
        header = Text()
        header.append(f"Logging in to {self._name_of(account)}", style="bold")
        prompt = _sign_in_prompt(account)
        header.append(
            f"{prompt} This pane closes by itself once the login is recorded; "
            f"{self.escape_key.upper()} hands focus back to the sidebar.",
            style="dim",
        )
        self.query_one("#login-header", Static).update(header)
        box = self.query_one("#login-box", Vertical)
        box.display = True
        pane = self.query_one("#login-pane", TerminalPane)
        pane.server = server
        pane.label = f"the sign-in for {self._name_of(account)}"
        pane.attach(window.pane_id)
        pane.focus()
        self._notice(f"{self._name_of(account)}: waiting for the log-in below…")
        self._login_timer = self.set_interval(LOGIN_POLL_SECONDS, self._poll_login)

    @while_running
    def _poll_login(self) -> None:
        """The timer's tick: ask whether the login landed, off the UI thread (on macOS the
        token is a Keychain read). One poll at a time; a tick while one runs is skipped."""
        login = self.login
        if login is None or (self._login_poll is not None and not self._login_poll.is_finished):
            return
        self._login_poll = self.run_worker(
            lambda: _poll_sign_in(login),
            name=LOGIN_POLL_WORKER,
            group=LOGIN_POLL_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _login_polled(self, worker: Worker[Any], state: WorkerState) -> None:
        """A poll answered: close the window on a landed login, or once Claude Code has gone.
        An answer for a window closed meanwhile is nobody's.

        A poll that raised (a ``.claude.json`` it may not read, or one half written) is said,
        once a window: read as "not landed" without a word, a user who had signed in watched
        "waiting for the log-in below…" until they cancelled (review of #259, round 16). Said
        of the window it was asked for, which the failure names as an answer does
        (:func:`_poll_sign_in`): a failed worker named none, and a poll asked for a window
        cancelled since was blamed on the one open when it failed (round 17)."""
        result = worker.result if state is WorkerState.SUCCESS else None
        polled, answer = result if isinstance(result, tuple) else (None, None)
        login = self.login
        if login is None or (polled is not None and polled is not login):
            return
        if isinstance(answer, ClaudeIdentity):
            self._finish_login(answer.email)
            return
        if isinstance(answer, Exception) and not login.poll_failed:
            login.poll_failed = True
            self._notice(
                f"⚠ {self._name_of(login.account)}: could not tell whether the log-in landed "
                f"({answer}) — still waiting; finish it below, or Cancel",
                "warn",
            )
        facts = login.server.pane_facts(login.pane_id)
        if facts is None or facts.dead:
            name = core.agent_label(login.account.agent)
            self._abandon_login(
                f"{name} closed before a sign-in landed", then=self._browser_hint(login)
            )

    def _browser_hint(self, login: _ClaudeLogin) -> str:
        """What a sign-in whose agent closed with no login adds: where its sign-in is turned
        on, and the command that signs in with the browser instead
        (``AgentAccounts.browser_sign_in_args``): ``accounts add --browser`` for a new slot,
        the browser's sign-in run on the slot for a *Log in*. ``""`` for an agent with one
        sign-in (Claude Code's)."""
        accounts = core.kind(login.account.agent)
        if not accounts.browser_sign_in_args():
            return ""
        # The hint alone: the browser's sign-in is a command to type, which asq names none of.
        return accounts.browser_sign_in_hint

    def _close_login_window(self) -> _ClaudeLogin | None:
        login = self.login
        self.login = None
        if self._login_timer is not None:
            self._login_timer.stop()
            self._login_timer = None
        if login is not None:
            # Already gone is the state we want, so a refusal is not a failure.
            with contextlib.suppress(TmuxError):
                login.server.kill_window(login.pane_id)
        pane = self.query_one("#login-pane", TerminalPane)
        pane.attach(None)
        self.query_one("#login-box", Vertical).display = False
        return login

    def _finish_login(self, email: str) -> None:
        login = self._close_login_window()
        if login is None:
            return
        account = login.account
        self._completing = account.agent
        # The reading taken over the old token (expired, rejected) is not this login's:
        # the row says "reading usage…" until the next frame asks again (``show``).
        self.usage.pop(account_key(account), None)
        self._asked.discard(account_key(account))
        row = self.row_for(account)
        if row is not None:
            row.show(row.status, None, trend=row.trend)
        then = " — wiring its hooks…" if core.takes_hooks(account.agent) else ""
        if login.fresh:
            name = core.kind(account.agent).noun
            self._notice(f"✓ Added {name} account {account.slot}: {email}{then}", "ok")
        else:
            self._notice(f"✓ {self._name_of(account)} signed in as {email}{then}", "ok")
        self.run_worker(
            lambda: _complete_landed(account),
            name=COMPLETE_WORKER,
            group=COMPLETE_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _complete_finished(self, worker: Worker[Any], state: WorkerState) -> None:
        if state is WorkerState.SUCCESS and isinstance(worker.result, ClaudeAccountStatus):
            status = worker.result
            name = self._name_of(status.account)  # the record handed back carries no alias
            who = status.identity.email if status.identity else name
            hooks = " · hooks installed" if status.hooks_installed else " · hooks NOT installed"
            if not core.takes_hooks(status.account.agent):
                hooks = ""
            self._notice(f"✓ {name}: {who}{hooks}", "ok" if status.hooks_installed else "warn")
            if status.detail:
                self._notice(status.detail, "warn")
            account = status.account
            waits = core.needs_opt_in(account) and not core.auto_selectable(account)
            self.post_message(
                SignInLanded(account.slot, self._ref_of(account), held=account if waits else None)
            )
        elif state is WorkerState.ERROR:
            self._notice(_hooks_did_not_install(worker.error, self._completing), "warn")
            self.post_message(SignInAbandoned())
        self.post_message(AccountsChanged())

    def _abandon_login(self, reason: str, *, then: str = "") -> None:
        """Close the window; a fresh slot is settled off the UI thread (:data:`ABANDON_WORKER`):
        a login that landed after the last poll keeps it, wired, and nothing is deleted.
        ``then`` follows the notice that nothing landed (:meth:`_browser_hint`)."""
        login = self._close_login_window()
        if login is None:
            return
        after = f". {then}" if then else ""
        if not login.fresh:
            self._notice(f"sign-in cancelled — {reason}; nothing changed{after}", "warn")
            self.post_message(SignInAbandoned())
            self.post_message(AccountsChanged())
            return
        account = login.account
        self._abandoning = reason
        self._abandoning_then = after
        self._completing = account.agent  # a login that landed after all is wired as its agent's
        self.run_worker(
            lambda: (account, accounts_service.settle_sign_in(account)),
            name=ABANDON_WORKER,
            group=ABANDON_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _abandon_finished(self, worker: Worker[Any], state: WorkerState) -> None:
        """The fresh slot of a cancelled sign-in, settled. A worker that raised said "nothing
        changed" with no reason, of a slot whose login had landed and was kept: one whose
        hooks then failed reads as ``_complete_finished`` reads it, and any other failure
        says the slot was left as it is (review of #259, round 16)."""
        reason, self._abandoning = self._abandoning or "cancelled", None
        after, self._abandoning_then = self._abandoning_then, ""
        result = worker.result if state is WorkerState.SUCCESS else None
        settled = result[1] if isinstance(result, tuple) else None
        if isinstance(result, tuple) and isinstance(settled, ClaudeAccountStatus):
            account = result[0]
            who = settled.identity.email if settled.identity else self._name_of(account)
            self._notice(f"✓ {self._name_of(account)}: the login had landed — kept as {who}", "ok")
        elif isinstance(worker.error, accounts_service.LandedNotWired):
            self._notice(_hooks_did_not_install(worker.error, self._completing), "warn")
        elif state is WorkerState.ERROR:
            self._notice(
                f"✗ sign-in cancelled — {reason}; whether its login landed could not be told "
                f"({worker.error}), so the new slot is left as it is",
                "error",
            )
        else:
            what = "the new slot was discarded" if settled is True else "nothing changed"
            self._notice(f"sign-in cancelled — {reason}; {what}{after}", "warn")
        # Cancelled, so nothing is reopened, even a login that landed and was kept.
        self.post_message(SignInAbandoned())
        self.post_message(AccountsChanged())

    @on(Button.Pressed, "#login-cancel")
    def _cancel_login(self) -> None:
        self._abandon_login("cancelled")

    def remove_claude_account(self, slot: int | str) -> None:
        """*Remove* on the row ``slot`` names: its number, or ``codex:5`` where shared."""
        try:
            account = accounts_service.account_named(slot)
        except accounts_service.AccountsError as exc:
            self._notice(f"✗ {exc}", "error")
            return
        if account is None:
            self._notice(f"✗ no account in slot {slot} any more", "error")
            return
        login = self.login.account if self.login is not None else None
        if login is not None and (login.agent, login.slot) == (account.agent, account.slot):
            self._notice("✗ finish or cancel the sign-in below first", "error")
            return

        def remove_with_notes() -> tuple[Path, list[str]]:
            notes: list[str] = []  # what happened to bindings that named the slot
            return accounts_service.remove(account, notes=notes), notes

        self.run_worker(
            remove_with_notes,
            name=REMOVE_WORKER,
            group=REMOVE_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _remove_finished(self, worker: Worker[Any], state: WorkerState) -> None:
        if state is WorkerState.SUCCESS and isinstance(worker.result, tuple):
            moved, notes = worker.result
            line = f"✓ removed — its directory is kept at {moved}; delete it when sure"
            if (
                notes
            ):  # a role binding re-pointed or cleared: the operator must hear it (third round)
                line += " · " + " · ".join(notes)
            self._notice(line, "warn" if notes else "ok")
        elif state is WorkerState.ERROR:
            self._notice(f"✗ {worker.error}", "error")
        self.post_message(AccountsChanged())

    # --- adopting a conversation (#290) ---------------------------------------------------------

    @on(Button.Pressed, "#sessions-adopt")
    def _adopt_pressed(self, event: Button.Pressed) -> None:
        """``fleet adopt --list`` as a picker, then the adoption, the page's notice line
        saying each step (``adopt_picker.AdoptFlow``)."""
        event.stop()
        self._adopt.begin_adoption()

    # --- worker results -----------------------------------------------------------------------

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.state not in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            return
        worker, state = event.worker, event.state
        if worker.name == USAGE_WORKER:
            if state is WorkerState.SUCCESS and isinstance(worker.result, dict):
                self._show_usage(worker.result)
                self.post_message(UsageRead())
            if worker is self._usage_worker:
                self._paint_usage_age()
                if self._usage_owed:
                    self._usage_owed = False
                    self.refresh_usage()
        elif worker.name == CREDITS_WORKER:
            if state is WorkerState.SUCCESS and isinstance(worker.result, tuple):
                self._show_credits(*worker.result)
        elif self._adopt.adoption_answered(worker, state):
            pass  # the list read, or the adoption: said on the notice line
        elif worker.name == AUTO_USAGE_WORKER:
            if state is WorkerState.SUCCESS and isinstance(worker.result, AutoUsage):
                self._show_auto_usage(worker.result)
        elif worker.name == SESSIONS_WORKER:
            if state is WorkerState.SUCCESS and isinstance(worker.result, list):
                self.query_one("#machine-sessions", Static).update(
                    machine_sessions_text(worker.result, accounts_service._now())
                )
        elif worker.name == SIGN_IN_WORKER:
            self._sign_in_finished(worker, state)
        elif worker.name == SIGN_OUT_WORKER:
            self._sign_out_finished(worker, state)
        elif worker.name == COMPLETE_WORKER:
            self._complete_finished(worker, state)
        elif worker.name == LOGIN_OPEN_WORKER:
            self._login_read(worker, state)
        elif worker.name == LOGIN_POLL_WORKER:
            self._login_polled(worker, state)
        elif worker.name == ABANDON_WORKER:
            self._abandon_finished(worker, state)
        elif worker.name == REMOVE_WORKER:
            self._remove_finished(worker, state)
        elif worker.name == ARRANGE_WORKER:
            self._arrange_finished(worker, state)
        elif worker.name == RENAME_WORKER:
            self._rename_finished(worker, state)
