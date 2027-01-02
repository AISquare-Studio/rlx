"""The Agent view: the agent info line, Stop and Restart, over the agent's pane.

The info line (:func:`info_line`) is the one the Manager tab shows too: who the
agent is, its state, the account it runs on with that account's session use, the
model and effort it runs, its pane while it has one, and the persona it runs as — one
builder, so the two never drift apart again. It is a one-line :class:`rich.text.Text`
built from a :class:`FleetAgentStatus`; every field is DATA and is appended as text, never as
markup, so a label or a model name with brackets in it reaches the screen intact
(tests/test_console_markup.py's rule). The shell calls
:meth:`AgentView.refresh_status` on its poll, and :meth:`AgentView.show_usage`
when its slow headroom read lands; a changed ``pane_id`` (a restart) re-attaches
the pane.

**Stop** and **Restart** are the actions §4.2 promised. Stop only posts
:class:`StopAgent`, and the shell opens the dialog (``cli/ui/stop.py``),
which owns the service call — one confirmation, *Force* included, over the
same ``services.fleet.stop`` the CLI runs. With ``[ui] confirm_stop`` off (the
dialog's *Don't ask again*) the shell opens no dialog and stops the agent at
once, gracefully (``FleetApp._stop_at_once``). It shows where
``sidebar.STOP_STATES`` says: while the agent HAS a process (``ALIVE_STATES``,
the constant the card's "agents alive" chip counts by), and on a ◌ exited
row, whose dead window `remain-on-exit` kept for the last screen (#138) — Stop
there removes it and the row leaves the listing. A ✗ lost row offers no Stop:
it is ``fleet reap``'s business. **Restart** (#138) runs the service off the
UI thread; the shell's next frame is what repaints, never an optimistic guess.

**Pause** (R17) sits before Stop while the agent has a process, and a paused row shows
**Resume** in its place, with Restart hidden (restarting a paused row IS its resume): ``[ Pause
][ Stop ][ Restart ]``, paused ``[ Resume ][ Stop ]``, and ``[ Restart ]`` alone for one that runs
in a window these files know nothing of (``FleetAgentStatus.runs_unlisted``). Pause is
``fleet_service.pause_agent``, pinned to the row: it exits the agent and keeps its task, worktree
and session. The captain's row offers none: the captain is run by its own switch. Pause and
Restart ask first in the box
every agent action shares (``cli/ui/confirm_action.py``), unless its *Don't ask again* was
ticked for that kind; Resume never asks, as it loses nothing. An agent's ⋯ menu in the sidebar
runs the same presses (:meth:`AgentView.act`) when this view is open. A paused agent has no
pane to show, and its view says so in words where the pane was (:func:`pane_words`).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from rich.cells import cell_len
from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.dom import DOMNode
from textual.message import Message
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Button, Static
from textual.worker import Worker, WorkerState

from aisquare.cli import fleet as fleet_cli
from aisquare.cli.ui import icons, names
from aisquare.cli.ui.busy_hold import offer_spawn_anyway
from aisquare.cli.ui.click_guard import GuardedButton
from aisquare.cli.ui.confirm_action import PAUSE, RESTART, ConfirmActionScreen, ask_first
from aisquare.cli.ui.managers import keeps_running
from aisquare.cli.ui.project_code import ask_and_press_again
from aisquare.cli.ui.sidebar import (
    BADGE_KEEP,
    STATE_CHIP,
    SUSPENDED_WORD,
    StopAgent,
    may_stop,
    persona_badge,
    row_name,
    says_suspended,
    used_percent_text,
)
from aisquare.cli.ui.suspended_bar import SuspendedBar
from aisquare.cli.ui.terminal import PANE_GONE, TerminalPane
from aisquare.cli.ui.theme import needs_you_style, rich_ink, role_ink, silenced
from aisquare.cli.ui.ticks import whole
from aisquare.core import claude_accounts as accounts_core
from aisquare.core.agent_adapters import recorded_adapter
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxServer
from aisquare.models import FleetAgent, FleetAgentStatus, TeamTask
from aisquare.services import account_provider
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet as fleet_service
from aisquare.services import needs as needs_model
from aisquare.services import team as team_service
from aisquare.services.claude_accounts import AccountKey

SEPARATOR = "  "
LABELS_TTL = 30.0
"""How long a view keeps the slot labels before asking the registry again."""
LABELS_WORKER = "agent-account-labels"
TASK_WORKER = "agent-task"
"""Reads the task the agent is on (:func:`agent_task`): a store read, off the UI thread."""
OFFER_WORKER = "agent-move-offer"
"""Reads where Move would take a limited agent (:func:`move_offer`): usage reads."""
MOVE_WORKER = "agent-move"
"""Moves a limited agent to the account offered (``fleet_service.switch``)."""
OFFER_TTL = 60.0
"""How long a view keeps a limited agent's offer before asking again: the accounts' room
moves, and the usage cache it reads through is five minutes deep."""
ROOM_REPAINT = 1.0
"""How often the line that says when another account is free again (:data:`NO_ROOM_YET`) is
read again while it shows, and redrawn when its distance moved (once a minute): by a timer that
runs only then (:meth:`AgentView._paint_room`). A second, and not the minute itself: a timer's
sleep outlives its stop by what is left of it, and holds the view that started it until then
(``test_ui_unmount_agent_views``)."""


def account_text(status: FleetAgentStatus, labels: Mapping[int, str] | None = None) -> str:
    """Which Claude account the agent runs under, or ``""`` when nothing says.

    The slot the spawn RESOLVED to comes first (``FleetAgent.account_slot``,
    #145): it is known before the agent has said a word, and it is what the
    operator chose. Failing that, the config directory the session's first
    hook reported (``TeamSession.account``) — the right answer for an agent
    started by hand or before #145 — through the same label the board uses.
    ``labels`` (``services.claude_accounts.display_labels``) names the slot the
    way the Accounts page does — the alias, else the email it is signed in as
    (the 0.10.2 UX audit's Q1) — so one account is not ``me@example.com`` there
    and ``account 2`` here (review of #205, finding 10); without them the
    built-in name is used.
    """
    slot = status.agent.account_slot
    if slot is not None:
        return fleet_cli.slot_label(slot, labels)
    if status.session is not None and status.session.account:
        return team_service.account_label(status.session.account, labels) or ""
    return ""


LABEL_STYLE = "bold"
DETAIL_STYLE = "italic"
"""Not dim: the ``◌`` and ``·`` chips it can follow are."""
TASK_STYLE = "magenta"
"""The agent's task, ``#14 Agent view…``: a colour no neighbour has."""
MODEL_STYLE = "dim cyan"
EFFORT_STYLE = "cyan"
ACCOUNT_STYLE = "blue"
AGENT_STYLE = "dim"
"""The agent's name, shown beside another agent's accounts (``info_line``'s ``named``)."""
TASK_KEEP = 32
"""The cells the task keeps at most, ``#14 Agent view: move a limited…``: the rest is cut
with ``…``, so the model and its effort after it still show on a row with room for them."""


LABEL_KEEP = 6
"""The label characters a line too narrow for its row keeps before its ``…``: below that the
label stays at this and the line is cut at its end as any other (the owner's ruling 3)."""


def info_line(
    status: FleetAgentStatus,
    labels: Mapping[int, str] | None = None,
    usage: Mapping[AccountKey, float] | None = None,
    *,
    width: int | None = None,
    named: bool = False,
    task: str | None = None,
    mark_style: str | None = None,
    role_style: str | None = None,
    word: str | None = None,
    short: str | None = None,
) -> Text:
    """``□ coder-auth  ▶ working  dev · 87%  #14 Agent view…  claude-opus-5-5 high · skeptic``
    — one agent at a glance.

    The Agent view's header and the Manager tab's first line, both:
    ``<icon> <label>  <chip> <state>[(exit)]  <account> · <pct>%  [#N title]  <model> <effort>
    [detail][ · <persona>]``. The role icon (one cell, in ``role_style``: the role's ink,
    ``theme.role_ink``, IC1) and the label; the state chip (``◌ exited(N)``
    once it ended); the account (:func:`account_text`, its NAME alone — no ``#slot``) with its
    five-hour window percent USED from ``usage`` (agent and number → percent, the slow headroom
    read's: ``claude_accounts.limit_by_account``); the agent's ``task`` (:func:`task_words`,
    ``#14`` and its title, cut to :data:`TASK_KEEP` cells: the 0.10.2 UX audit's M2); the
    model and the effort the session reported (``TeamSession.effort``, left out while
    unknown); and the state's detail. No role word, working directory, tmux command or pane
    id: the sidebar row says the role, and a ``%4`` is tmux's name for the pane, nobody's
    (the audit's Q2).

    The order is the owner's, ruled on #267: a line too long for its row is cut at its end,
    so what matters most at a glance comes first. The account and its use right after the
    state — in a 90-column terminal the Agent view's line gets about 38 cells, and a model
    name before them pushed them off. The task after them: what the agent is on, before what
    it runs on. The detail last: it has no bound (the folder-trust prompt's names a command
    and a path), so it is what gives way first.

    ``named``: the agent (``claude-code``, ``codex``) follows its account and use, and only
    while accounts of more than one agent are listed (``views.accounts.marks_shown``, the
    test the Accounts page marks its rows by: :attr:`FleetApp.agents_named`). A Claude-only
    machine's line is 0.9.2's, cell for cell: the name before the state cut the label to
    :data:`LABEL_KEEP` and then the account and its use at 38 and 45 cells (C1 of #120).
    After the account it is outside what a narrow row keeps whole, so it gives way before
    the account and its use do.

    The persona (``sidebar.persona_badge``, the sidebar row's own) comes last, and is the
    first thing a narrow row drops (the owner's decision D4 on #267's m1): with ``width``, a
    badge that does not fit is cut, and dropped once fewer than :data:`BADGE_KEEP` cells
    are left for it, as a sidebar row cuts and drops its own, so a line never ends in a
    bare ``·``; a line that does not fit even without it drops it whole.

    ``word`` stands for the state's own while it works or waits: a manager told to wrap up says
    ``wrapping up``, and what it waits for. One that needs the person, or has ended, says that.
    A narrow row keeps it whole, before the account and its use; ``short`` stands for it where
    it does not fit beside the whole label.

    ``width`` is the row's, once it has one (:class:`InfoLine`). A line wider than it gives
    way in its LABEL first, as the sidebar's rows do: the label is ellipsised so that
    ``<icon> <label…>  <chip> <state>  <account> · <pct>%`` and the ``…`` that cuts the rest
    fit — a spawned agent's ``coder-01m5d34v`` pushed ``work · 42%`` off 37 cells. It keeps
    :data:`LABEL_KEEP` characters at least; a row too narrow even then is cut at its end
    (``plain claude · 42%`` does not fit beside ``coder-…`` there). A line that fits keeps
    its whole label.

    Each field is a style of its own and no two neighbours share one, so each reads apart
    at a glance; every one is appended as data. ``mark_style``: the needs-you mark's, in its
    theme's ink (``theme.needs_you_style``, OA3), else the sidebar's ``STATE_CHIP`` style.
    """
    label = Text(row_name(status.agent), style=LABEL_STYLE)
    fields = (labels, usage, named, task, mark_style, role_style, word)
    text, essential = _info_line(status, label, *fields)
    if short and width is not None and essential + (text.cell_len > essential) > width:
        fields = (*fields[:-1], short)
        text, essential = _info_line(status, label, *fields)
    badge = persona_badge(status)
    if width is None or text.cell_len + badge.cell_len <= width:
        text.append_text(badge)
        return text
    if text.cell_len <= width:  # the persona alone does not fit: cut it, or drop it
        left = width - text.cell_len
        if badge and left >= BADGE_KEEP:
            badge.truncate(left, overflow="ellipsis")
            text.append_text(badge)
        return text
    # Too wide without the persona too: it is gone already, and the label gives way next.
    # The label's room: the row, less what must stay whole after it, less one cell for the
    # ``…`` that cuts the rest when there is a rest (the task, the model, the detail).
    rest = 1 if text.cell_len > essential else 0
    room = width - rest - (essential - label.cell_len)
    if label.cell_len > room:
        label = Text(names.cut(label.plain, max(room, LABEL_KEEP + 1)), style=LABEL_STYLE)
        text, _ = _info_line(status, label, *fields)
    return text


def _info_line(
    status: FleetAgentStatus,
    label: Text,
    labels: Mapping[int, str] | None,
    usage: Mapping[AccountKey, float] | None,
    named: bool = False,
    task: str | None = None,
    mark_style: str | None = None,
    role_style: str | None = None,
    said: str | None = None,
) -> tuple[Text, int]:
    """:func:`info_line` with ``label`` as given, and the cells up to the end of what a narrow
    row keeps whole: the label, the state, and the account with its use. The task, and the
    agent's name when ``named``, come after them and are not counted in them."""
    agent = status.agent
    session = status.session
    chip, chip_style = STATE_CHIP.get(status.state, ("·", "dim"))
    says = bool(said) and status.state in ("working", "waiting")
    word: str = said if said and says else status.state
    if status.state == "attention" and mark_style is not None:
        chip_style = mark_style
    if says_suspended(status):
        # As its sidebar row says it (CZ1), from the same test: never "waiting" beside it.
        chip, chip_style = icons.SUSPENDED_ICON, STATE_CHIP["paused"][1]
        word = SUSPENDED_WORD
    text = Text(no_wrap=True, overflow="ellipsis")
    text.append(icons.role_icon(agent.role), style=role_style or "")
    text.append(" ")
    text.append_text(label)
    text.append(SEPARATOR)
    exited = status.state == "exited" and agent.exit_status is not None
    code = f"({agent.exit_status})" if exited else ""
    if status.done:
        # Parked by auto-stop once it finished (AS1): no pause of the person's, so not "paused".
        text.append(f"{icons.DONE_ICON} done", style="dim")
    else:
        text.append(f"{chip} {word}{code}", style=chip_style)
    essential = text.cell_len
    account = account_text(status, labels)
    if account:
        text.append(SEPARATOR)
        text.append(account, style=ACCOUNT_STYLE)
        # By agent and number (#106): a Codex agent in a Claude Code account's number (a 0.9.2
        # rollback's) shows its own account's use.
        whose = accounts_service.agent_account(agent)
        percent = (usage or {}).get(whose) if whose is not None else None
        if percent is not None:
            text.append(" · ", style="dim")
            text.append_text(used_percent_text(percent))
    if not says:
        essential = text.cell_len
    if task:
        title = Text(task, style=TASK_STYLE)
        title.truncate(TASK_KEEP, overflow="ellipsis")
        text.append(SEPARATOR)
        text.append_text(title)
    if named and agent.agent:
        text.append(SEPARATOR)
        text.append(agent.agent, style=AGENT_STYLE)
    if session is not None and session.model:
        text.append(SEPARATOR)
        text.append(session.model, style=MODEL_STYLE)
    if session is not None and session.effort:
        text.append(" " if session.model else SEPARATOR)
        text.append(session.effort, style=EFFORT_STYLE)
    # An exited row's detail is its exit code, which the chip has already said. A paused row's
    # (``fleet.PAUSED_DETAIL``) names the command that resumes it, at a shell; here the view says
    # it in the app's words (``PAUSED_WORDS``: Resume brings it back), so the header has none.
    paused = status.state == "paused"
    if (
        status.detail
        and not paused
        and not (exited and status.detail == f"exit {agent.exit_status}")
    ):
        text.append(SEPARATOR)
        text.append(status.detail, style=DETAIL_STYLE)
    return text, essential


def task_words(task: TeamTask | None) -> str | None:
    """``#14 Agent view: move a limited agent`` — the task as the header says it: its number
    on the board and its title (never its id, which is the agents'), or ``None`` for none."""
    if task is None:
        return None
    return f"#{task.number} {task.title}" if task.number is not None else task.title


_HELD_ORDER: tuple[str, ...] = ("doing", "blocked", "review")
"""The claimed tasks a header names, the first found first: the one being worked on."""


def agent_task(status: FleetAgentStatus) -> TeamTask | None:
    """The task ``status``'s agent is on (the 0.10.2 UX audit's M2): the one its session has
    claimed and is doing, else one it holds blocked or in review, else the task it was spawned
    for (``FleetAgent.task_id``). ``None`` with none, or a store that cannot be read: a header
    is a courtesy. A store read, so off the UI thread (:class:`AgentTask`).

    The tasks are the row's board's (``fleet.board_of_row``), the one its sessions claim on:
    under a hub, or for a project rooted in a sub-folder or at a linked worktree, that is not
    the fleet project's own."""
    agent = status.agent
    # The id its claims carry: the session's, else the row's own (minted before the launch),
    # for a row listed before its session registered.
    session = status.session.id if status.session is not None else agent.session_id
    try:
        with store_session() as store:
            tasks = store.team_tasks(fleet_service.board_of_row(agent))
    except Exception:
        return None
    held = [
        task
        for task in tasks
        if session is not None and task.claimed_by == session and task.status in _HELD_ORDER
    ]
    if held:
        return min(held, key=lambda task: _HELD_ORDER.index(task.status))
    return next((task for task in tasks if task.id == agent.task_id), None)


class AgentTask:
    """The task a view's header names, read OFF the UI thread as :class:`SlotLabels` reads the
    labels: at most one read per :data:`LABELS_TTL` for the same row and session, at once for
    another."""

    def __init__(self) -> None:
        self.words: str | None = None
        self._asked: tuple[str, str | None, float] | None = None

    def ask(self, node: Widget, status: FleetAgentStatus) -> None:
        """Read ``status``'s task in a thread worker of ``node``'s, unless one was asked lately."""
        session = status.session.id if status.session is not None else None
        now = time.monotonic()
        if self._asked is not None:
            row, said, at = self._asked
            if (row, said) == (status.agent.id, session) and now - at < LABELS_TTL:
                return
        self._asked = (status.agent.id, session, now)
        node.run_worker(
            lambda: agent_task(status),
            name=TASK_WORKER,
            group=TASK_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )

    def answered(self, event: Worker.StateChanged) -> bool:
        """Take what a read of :meth:`ask`'s answered; whether the words changed."""
        if event.worker.group != TASK_WORKER or event.state is not WorkerState.SUCCESS:
            return False
        result = event.worker.result
        words = task_words(result if isinstance(result, TeamTask) else None)
        if words == self.words:
            return False
        self.words = words
        return True


@dataclass(frozen=True)
class MoveOffer:
    """Where *Move* takes a limited agent (the 0.10.2 UX audit's M1): the account of its own
    agent with the most room, as ``fleet switch`` picks it (:func:`move_offer`), named as a
    person reads it, and the room it has left."""

    ref: str
    """How ``fleet_service.switch`` names it (``to``): ``<agent>:<slot>``, that account alone."""
    name: str
    """Its alias, else its email, told from any other of that name
    (``accounts_service.name_apart``)."""
    left: float | None
    """Percent left in the window that limits it, ``None`` when it could not be read."""

    def words(self) -> str:
        """``Move to me@example.com (80% left)``."""
        room = f" ({self.left:.0f}% left)" if self.left is not None else ""
        return f"Move to {self.name}{room}"


def parked(status: FleetAgentStatus) -> bool:
    """Whether the view offers *Move* (and *Wait*) for ``status``: its agent is limited, or its
    hand-over failed (``FleetAgentStatus.handover_failed``). A failed hand-over with no reset
    reads ``limited`` only while its session is fresh (``fleet._derive``: ``_STALE_AFTER``),
    and such a row stands for hours; after that it reads ``waiting`` or ``working`` from tmux,
    still flagged and drawn ⊘, and the lane still says to open it to move it (review of #787,
    M1). The switch takes such a row as it takes a limited one."""
    return status.state == "limited" or status.handover_failed


def move_offer(status: FleetAgentStatus) -> MoveOffer | None:
    """Where *Move* would take ``status``'s agent, or ``None``: it is not parked
    (:func:`parked`), or no other account of its agent can take it. Off the UI thread: the
    accounts' usage is read, through the five-minute cache.

    The pick is the switch's own (``accounts_service.choose_for_handover``: headroom first,
    the account it is on left out, its session's model family counted where the agent's
    models are laddered), so the account named is the one *Move* passes to the switch as
    ``to``, and the switch takes no other. Reading through the cache, and not live as the
    switch reads without ``to``, is what keeps a header from asking every account every
    minute."""
    agent = status.agent
    if not parked(status):
        return None
    kind = agent.agent or accounts_core.AGENT
    session = status.session
    # The switch's own family (``fleet.switch``): with no model on record, every family's
    # week counts, so *Move* never offers an account whose Opus week is spent to an agent
    # that may run Opus (``accounts_service.UNKNOWN_FAMILY``).
    family = accounts_service.session_family(
        agent.agent, session.model if session is not None else None
    )
    # The account it leaves, read as the switch reads it: the row's slot, else its session's
    # config dir's, so a row its spawn put on no account is not offered the one it is on.
    leaving = accounts_service.leaving_slot(
        agent.account_slot, session.account if session is not None else None
    )
    try:
        # Never an account the lane's words do not count (disabled, or not signed in), so a
        # role binding or a project default on one is skipped here as it is there
        # (``accounts_service.kept_from_a_move``, review of #787, m1).
        kept = accounts_service.kept_from_a_move(leaving, agent=kind)
        choice = accounts_service.choose_for_handover(
            role=agent.role,
            project=fleet_service.project_of(agent),
            exclude=sorted(kept),
            agent=kind,
            family=family,
            max_age=accounts_service.USAGE_MAX_AGE_SECONDS,
            ran_on=account_provider.ran_on(agent.launch_spec),
        )
    except Exception:
        return None
    account = choice.account
    if account is None:
        return None
    reading = accounts_service.cached_usage([account]).get(account.slot)
    used = (
        accounts_service.headroom_percent(reading, family)
        if reading is not None and reading.available
        else None
    )
    return MoveOffer(
        ref=accounts_core.qualified_ref(account),
        name=accounts_service.name_apart(account),
        left=None if used is None else max(0.0, 100.0 - used),
    )


NO_ROOM_YET = "No other account can take it yet: one is free {when}, and Move shows here then."
"""What the view of a failed hand-over says where *Move* would be while every other account of
its agent is at a limit it named (:func:`no_room_words`): when the first is free again."""
NO_ROOM = (
    "No other account can take it, so it waits at its limit. Add, enable or sign in another "
    "account on the Accounts page, and Move shows here."
)
"""What the view of a failed hand-over says where *Move* would be when its agent has no other
account enabled and signed in (:func:`no_room_words`): why, what happens next, and what
would offer *Move*."""


def no_room_words(status: FleetAgentStatus, *, now: datetime | None = None) -> str | None:
    """The line the view of a failed hand-over (``FleetAgentStatus.handover_failed``) shows in
    place of *Move* when no other account can take it (``handover_no_room``, RA16): its
    :data:`NO_ROOM_YET` while a limit shuts them all, its :data:`NO_ROOM` when there is none;
    ``None`` for any other row, and once the soonest of those limits has lifted. The needs-you
    lane's row says the same of it (``needs.handover_said``), from the same row."""
    if not (status.handover_failed and status.handover_no_room):
        return None
    at = status.handover_room_at
    if at is None:
        return NO_ROOM
    moment = now or datetime.now(tz=UTC)
    if at <= moment:
        return None
    return NO_ROOM_YET.format(when=accounts_core.format_reset(at, now=moment))


def move_agent(
    agent: FleetAgent, offer: MoveOffer, press: fleet_service.PersonsPress
) -> fleet_service.SwitchReceipt:
    """*Move*: ``agent`` onto ``offer``'s account, the switch ``fleet switch --to`` runs,
    pinned to THIS row (``agent_id``) as Stop and Restart are. It stops and starts the agent,
    so it runs on a thread worker (:func:`start_move`)."""
    return fleet_service.switch(
        fleet_service.project_of(agent),
        agent.label,
        to=offer.ref,
        agent_id=agent.id,
        press=press,
    )


def start_move(
    node: Widget | App[Any],
    agent: FleetAgent,
    offer: MoveOffer,
    press: fleet_service.PersonsPress | None = None,
) -> Worker[Any]:
    """Run :func:`move_agent` on a thread worker of ``node``, as a person's ``press``."""
    pressed = press if press is not None else fleet_service.PersonsPress(via=RESTART_VIA)
    return node.run_worker(
        lambda: move_agent(agent, offer, pressed),
        name=MOVE_WORKER,
        description=_place(agent.tmux_socket, agent.pane_id),
        group=f"{MOVE_WORKER}-{agent.id}",
        exclusive=True,
        thread=True,
        exit_on_error=False,  # a refusal is an answer to show, not a crash
    )


def not_moved(agent: FleetAgent, error: BaseException | None) -> str:
    """``coder-auth not moved: <why>``, in the switch's own words for a refusal."""
    why = str(error) if isinstance(error, fleet_service.FleetError) else repr(error)
    return f"{agent.label} not moved: {why}"


def said_moved(node: Widget | App[Any], agent: FleetAgent, event: Worker.StateChanged) -> None:
    """A move that did not go, toasted from ``node``. One that went is the shell's to say,
    with the switch's notes, as a restart's is (:meth:`AgentRestarted.headline`)."""
    if event.state is WorkerState.ERROR:
        said = not_moved(agent, event.worker.error)
        node.notify(said, severity="error", timeout=8, markup=False)


def moving(app: App[Any], agent: FleetAgent) -> bool:
    """Whether a *Move* of ``agent``'s row still runs, from its view or its menu: one at a
    time, a second press does nothing."""
    group = f"{MOVE_WORKER}-{agent.id}"
    return any(worker.group == group and not worker.is_finished for worker in app.workers)


def _place(socket: str, pane_id: str | None) -> str:
    return f"{socket} {pane_id}"


def moving_pane(app: App[Any], socket: str, pane_id: str | None) -> bool:
    """Whether a *Move* is replacing the agent at ``pane_id``: its own toast says how it went."""
    at = _place(socket, pane_id)
    return any(
        worker.name == MOVE_WORKER and worker.description == at and not worker.is_finished
        for worker in app.workers
    )


def open_view(root: DOMNode, agent_id: str) -> AgentView | None:
    """The view of agent ``agent_id``'s row open at ``root`` or under it: the one on screen when
    there are two, as while a project with no manager shows an agent whose own view is open
    behind it (``views.project.ManagerTab.beside``). The press greys the buttons the person
    sees."""
    views = [
        view
        for view in (root, *root.query(AgentView))
        if isinstance(view, AgentView) and view.status.agent.id == agent_id and whole(view)
    ]
    return next((view for view in views if view.is_on_screen), next(iter(views), None))


def from_menu(
    app: App[Any], status: FleetAgentStatus, choice: str, offer: MoveOffer | None
) -> None:
    """An agent ⋯ menu's *Move* or *Wait* on a limited agent (``agent_menu``), handed over by
    the shell's menu answer: the open view's own press when the agent's view is open
    (:meth:`AgentView.act`, to the menu's ``offer``); with none, *Move* runs here, on a
    worker of the app's, and is said as from the view: :class:`AgentRestarted` for one that
    went (the headline and the switch's notes), the refusal for one that did not, the question
    about the project's own code for one that waits for it. *Wait* calls nothing either way."""
    if choice not in (MOVE, WAIT):
        return
    view = open_view(app, status.agent.id)
    if view is not None:
        view.act(choice, offer)
        return
    agent = status.agent
    if choice == MOVE and offer is not None:
        _move_from_menu(app, agent, offer, fleet_service.PersonsPress(via=RESTART_VIA))


def _move_from_menu(
    app: App[Any], agent: FleetAgent, offer: MoveOffer, press: fleet_service.PersonsPress
) -> None:
    if moving(app, agent):
        return

    def move_and_say() -> None:
        try:
            receipt = move_agent(agent, offer, press)
        except fleet_service.ProjectAsked as asked:
            app.call_from_thread(
                ask_and_press_again,
                app,
                asked,
                lambda again: _move_from_menu(app, agent, offer, again),
            )
            return
        except Exception as exc:
            said = not_moved(agent, exc)
            app.call_from_thread(app.notify, said, severity="error", timeout=8, markup=False)
            return
        app.call_from_thread(app.post_message, AgentRestarted(receipt, moved_to=offer.name))
        refresh = getattr(app, "refresh_data", None)
        if callable(refresh):
            app.call_from_thread(refresh)

    app.run_worker(
        move_and_say,
        name=MOVE_WORKER,
        description=_place(agent.tmux_socket, agent.pane_id),
        group=f"{MOVE_WORKER}-{agent.id}",
        exclusive=True,
        thread=True,
        exit_on_error=False,
    )


class InfoLine(Static):
    """A header that paints :func:`info_line` fitted to its own width, and again on a resize.

    The Agent view's header and the Manager tab's both: one widget, so the two give way
    alike. :meth:`show_text` paints anything else (the Manager tab's no-manager prose), and
    a resize leaves that as it is.
    """

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._line: (
            tuple[
                FleetAgentStatus,
                Mapping[int, str],
                Mapping[AccountKey, float],
                bool,
                str | None,
                str | None,
                str | None,
            ]
            | None
        ) = None
        self._painted: tuple[object, ...] | None = None

    def on_mount(self) -> None:
        # The needs-you mark is in its theme's ink (OA3): a theme change paints the line again.
        self.app.theme_changed_signal.subscribe(self, lambda _theme: self._paint(layout=False))

    def show_line(
        self,
        status: FleetAgentStatus,
        labels: Mapping[int, str],
        usage: Mapping[AccountKey, float],
        *,
        named: bool = False,
        task: str | None = None,
        word: str | None = None,
        short: str | None = None,
    ) -> None:
        """Paint ``status``'s info line, and keep it fitted to the width from here on;
        ``named``, ``task``, ``word`` and ``short`` as :func:`info_line` takes them."""
        self._line = (status, labels, usage, named, task, word, short)
        self._paint()

    def show_text(self, text: Text) -> None:
        """Paint ``text`` as it is; a resize does not touch it."""
        self._line = self._painted = None
        self.update(text)

    def on_resize(self) -> None:
        self._paint(layout=False)

    def show_silence(self) -> None:
        """The line again, for a silence mode (OA2) it was not drawn in."""
        self._paint(layout=False)

    def _paint(self, *, layout: bool = True) -> None:
        if self._line is None:
            return
        width = self.content_size.width or None
        mark_style = needs_you_style(self.app)
        role_style = rich_ink(role_ink(self.app.current_theme, self._line[0].agent.role))
        quiet = silenced(self)
        called = names.drawn()
        wanted = (*self._line, width, mark_style, role_style, icons.drawn(), quiet, called)
        if wanted != self._painted:
            # Another name for its role (NT1) is another width.
            layout = layout or self._painted is None or self._painted[-1] != called
            self._painted = wanted
            status, labels, usage, named, task, word, short = self._line
            # Silence mode (OA2): the state it waits at, with no needs-you mark.
            (status,) = needs_model.drawn([status], silenced=quiet)
            self.update(
                info_line(
                    status,
                    labels,
                    usage,
                    width=width,
                    named=named,
                    task=task,
                    mark_style=mark_style,
                    role_style=role_style,
                    word=word,
                    short=short,
                ),
                layout=layout,
            )


class SlotLabels:
    """The names a view gives accounts (``accounts_service.display_labels``: the alias, else
    the email, the 0.10.2 UX audit's Q1), asked of the registry OFF the UI thread.

    A store open is a blocking call with a busy timeout of seconds — the Accounts page
    runs its writes as thread workers for exactly that reason — so a view never opens it
    on the event loop: it paints the last good map (the built-in names before the first
    answer) and repaints when the worker answers (review of #205, second round). The
    Agent view and the Manager tab each hold one; at most one read per ``LABELS_TTL``.
    """

    def __init__(self) -> None:
        self.labels: Mapping[int, str] = {}
        self._asked_at: float | None = None

    def ask(self, node: Widget) -> None:
        """Read the labels in a thread worker of ``node``'s, unless one was asked lately."""
        now = time.monotonic()
        if self._asked_at is not None and now - self._asked_at < LABELS_TTL:
            return
        self._asked_at = now
        node.run_worker(
            accounts_service.display_labels,  # by email, as the Accounts page names them (Q1)
            name=LABELS_WORKER,
            group=LABELS_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )

    def answered(self, event: Worker.StateChanged) -> bool:
        """Take the map a read of :meth:`ask`'s answered; whether there is one to paint."""
        if event.worker.group != LABELS_WORKER or event.state is not WorkerState.SUCCESS:
            return False
        result = event.worker.result
        if not isinstance(result, dict):
            return False
        self.labels = result
        return True


def key_spellings(status: FleetAgentStatus | None) -> Mapping[str, str]:
    """The key names the agent in ``status``'s pane reads its own way
    (``AgentAdapter.key_spellings``); none for a row this install has no adapter for."""
    adapter = recorded_adapter(status.agent.agent) if status is not None else None
    return adapter.key_spellings if adapter is not None else {}


def undo_key(status: FleetAgentStatus | None) -> str | None:
    """The key that undoes the last edit in the prompt of the agent in ``status``'s pane
    (``AgentAdapter.undo_key``), which its pane sends for ctrl+z; ``None`` for an agent with
    none and for a row this install has no adapter for, where ctrl+z sends nothing."""
    adapter = recorded_adapter(status.agent.agent) if status is not None else None
    return adapter.undo_key if adapter is not None else None


def suspended_screen(status: FleetAgentStatus | None) -> Callable[[Sequence[str]], bool] | None:
    """How the screen of the agent in ``status``'s pane says it waits to be continued
    (``AgentScreen.suspended_on_screen``, CZ1); ``None`` for an agent whose screen says none,
    and for a row this install has no adapter for."""
    adapter = recorded_adapter(status.agent.agent) if status is not None else None
    screen = adapter.screen if adapter is not None else None
    return screen.suspended_on_screen if screen is not None else None


def follows_colours(status: FleetAgentStatus | None) -> bool:
    """Whether the agent in ``status``'s pane goes from light to dark with its terminal
    (``AgentAdapter.follows_colours``)."""
    adapter = recorded_adapter(status.agent.agent) if status is not None else None
    return adapter is not None and adapter.follows_colours


def tell_pane(pane: TerminalPane, status: FleetAgentStatus | None) -> None:
    """What an agent's pane takes from the row it shows, at each status: its agent's key
    spellings and undo key, whether it goes by the pane's colours, how its screen says it is
    suspended, and whether the listing found it, or a program it runs, stopped (CZ1). The Agent
    view's pane and the manager's alike."""
    pane.key_spellings = key_spellings(status)
    pane.undo_key = undo_key(status)
    pane.suspended_screen = suspended_screen(status)
    pane.follow_colours(follows_colours(status))
    pane.show_listed_stopped(
        agent=status is not None and status.suspended,
        program=status is not None and status.program_stopped,
    )


def shown_pane(status: FleetAgentStatus) -> str | None:
    """The pane a view of ``status`` shows and types into — ``None`` for a ``lost`` row, a
    ``paused`` one (its window was killed, and its id is the next agent's to be given), and
    for one the listing held as another server's.

    ``lost`` is the listing's word for a live row it found no pane of its own
    for, and one way to be lost leaves ANOTHER agent's pane under the row's
    id: a row that outlived its tmux server (a reboot, a hand-run
    ``kill-server``) keeps an id the next server hands out again
    (``services.fleet._outlived``). The service stopped acting on that pane,
    but a view attached by id still showed that agent's screen under the
    row's ``✗ lost`` header and forwarded every key typed there into it —
    another project's manager, typed at from this one's tab (review of the
    #203 final-round fixes, F1). The other way to be lost, a pane that is
    simply gone, has nothing to show either. ``unknown`` — tmux could not be
    asked — keeps the pane: that is no verdict about it.

    A row that recorded its server's start is not ``lost`` under the next server but held
    (``FleetAgentStatus.held``), and reads ``unknown`` (another tmux server on its socket):
    its id is the next server's all the same, so it gets no pane either. Told by the state
    word alone, the tabs showed and typed into another agent's pane under it (review of
    #259, round 1).
    """
    return None if status.state in ("lost", "paused") or status.held else status.agent.pane_id


RESTART_WORKER = "agent-restart"
RESTART_VIA = "rlx app: Restart"
"""Where a person's *Restart* or *Resume* came from, its view's header or its ⋯ menu, as
``admission.jsonl`` logs a *Spawn anyway* over auto admission's hold of it (AD1)."""
PAUSE_WORKER = "agent-pause"
MOVE = "move"
"""The header's and the ⋯ menu's *Move* (:meth:`AgentView.act`)."""
WAIT = "wait"
"""The header's and the ⋯ menu's *Wait*: nothing is called."""
#: States in which there is a process to stop; anything else is a row to restart. The
#: service's own set, which `fleet restart|stop --all` acts on.
_STOPPABLE: frozenset[str] = fleet_service.PROCESS_STATES

INFO_ROOM = 16
"""The info line's cells the header keeps beside padded buttons; with less, the buttons go tight
(:meth:`AgentView._fit_actions`)."""
KEPT = "its task, worktree and session are kept"
"""What a pause keeps, in its box and its toast."""
PAUSED_WORDS = f"Paused. {KEPT[:1].upper()}{KEPT[1:]}; Resume brings it back where it was."
"""What a paused agent's view shows where its pane was: what a pause keeps, as its box and
toast say it, and what Resume does."""
DONE_WORDS = (
    f"Done: it had finished, so rlx stopped it. {KEPT[:1].upper()}{KEPT[1:]}; telling it, a "
    "note to it or its task reopened wakes it with its session, and Resume brings it back now."
)
"""What the view of an agent auto-stop parked shows where its pane was (AS1,
``FleetAgentStatus.done``): why it stopped, what is kept, and what wakes it."""
DONE_CLOSED_WORDS = (
    "Done: it had finished, so rlx stopped it, and its task is closed: nothing wakes it by "
    "itself. Resume brings it back with its session; Stop ends it, and a reap removes it with "
    "its worktree."
)
"""The same, once its task has closed (``FleetAgentStatus.done_closed``): nothing wakes it again,
and the owner's own Resume still brings it back (``fleet.restart``)."""


RESTART_ENDS_IT = (
    "Restart closes that window, and it goes on here from its conversation as these files have it. "
    f"{fleet_service.WHAT_WAS_SAID_SINCE}. Its tasks stay its own."
)
"""What *Restart* does with an agent that runs in a window these files know nothing of."""


def restart_press(status: FleetAgentStatus) -> fleet_service.PersonsPress:
    """The press of a *Restart* whose question (:func:`restart_question`) was answered yes."""
    return fleet_service.PersonsPress(via=RESTART_VIA, ends_unlisted=status.runs_unlisted)


class RestartUnlisted(Message):
    """A project's page asks for the *Restart* of its manager, which runs in a window these files
    know nothing of: the shell asks the person and does it, as for a row's own menu."""

    def __init__(self, status: FleetAgentStatus) -> None:
        super().__init__()
        self.status = status


def pane_words(status: FleetAgentStatus) -> str:
    """What the view of ``status`` shows where its pane was, when it shows none
    (:func:`shown_pane`).

    A paused agent: :data:`PAUSED_WORDS`. "(pane gone)" read as if something broke to the
    person who had just pressed Pause (brief 233). A row held as another server's: the
    listing's own reason. Its pane may still run on that server, so "gone" would claim
    what the listing does not know. A lost row, or one with no pane recorded: "(pane gone)",
    which is what happened to it. A row that shows its pane keeps that pane's own notices:
    an exited agent's ``(exited N)``, a window killed under the view ``(pane gone)``. One
    auto-stop parked once it finished: :data:`DONE_WORDS`, or :data:`DONE_CLOSED_WORDS` once its
    task has closed (AS1)."""
    if status.runs_unlisted:
        return f"It {fleet_service.RUNS_UNLISTED_DETAIL}. {RESTART_ENDS_IT}"
    if status.done:
        return DONE_CLOSED_WORDS if status.done_closed else DONE_WORDS
    if status.state == "paused":
        return PAUSED_WORDS
    if status.held:
        return f"({fleet_service.ANOTHER_SERVER})"
    return PANE_GONE


SESSION_PICKED_UP = (
    "with the same role, task, worktree, account and persona, picking up its session where "
    "it left off."
)


def pause_question(status: FleetAgentStatus, own: int | None = None) -> Text:
    """The Pause box's question, the label as data, and what happens in plain words. ``own``:
    how many agents of its run, for one of a project's several managers."""
    text = Text("Pause ")
    text.append(status.agent.label, style="bold")
    text.append("?\n")
    text.append(
        "It exits now and keeps its task, worktree and session. Resume brings it back where "
        "it was.",
        style="dim",
    )
    if status.agent.is_manager:
        text.append(f"\n{keeps_running(own)}", style="yellow")
    return text


def restart_question(status: FleetAgentStatus) -> Text:
    """The Restart box's question: of a running agent, or of one with no process to end."""
    running = status.state in _STOPPABLE
    if status.runs_unlisted:
        text = Text("Restart ")
        text.append(status.agent.label, style="bold")
        text.append("?\n")
        text.append(f"It {fleet_service.RUNS_UNLISTED_DETAIL}. {RESTART_ENDS_IT}", style="dim")
        return text
    text = Text("Restart " if running else "Start ")
    text.append(status.agent.label, style="bold")
    text.append("?\n" if running else " again?\n")
    then = "It exits and starts again " if running else "It starts again "
    text.append(then + SESSION_PICKED_UP, style="dim")
    return text


def pausable(status: FleetAgentStatus) -> bool:
    """Whether Pause is offered for ``status``: a process to exit, and not the captain's row,
    which its own switch runs (and a pause of many leaves too)."""
    return status.state in _STOPPABLE and not fleet_service.is_the_captains_row(status.agent)


def start_pause(
    node: Widget | App[Any], agent: FleetAgent, *, group: str = PAUSE_WORKER
) -> Worker[Any]:
    """Pause ``agent`` on a thread worker of ``node``: the exit command, the grace and the kill
    all block. Pinned to THIS row (``agent_id``), as Stop is: the view outlives its row."""
    label, agent_id = agent.label, agent.id
    return node.run_worker(
        lambda: fleet_service.pause_agent(
            fleet_service.project_of(agent), label, agent_id=agent_id, actor="user"
        ),
        name=PAUSE_WORKER,
        group=group,
        thread=True,
        exit_on_error=False,  # a refusal is an answer to show, not a crash
    )


def start_restart(
    node: Widget | App[Any],
    agent: FleetAgent,
    size: tuple[int, int] | None = None,
    *,
    group: str = RESTART_WORKER,
    press: fleet_service.PersonsPress | None = None,
) -> Worker[Any]:
    """Restart (or resume) ``agent`` on a thread worker of ``node``, pinned to its row: a
    person's press (``fleet.PersonsPress``, AD1), so auto admission reads the machine afresh
    and says a hold in a person's words (:func:`said_held_restart` offers *Spawn anyway*).
    ``press``: that choice, else the plain press."""
    pressed = press if press is not None else fleet_service.PersonsPress(via=RESTART_VIA)
    return node.run_worker(
        lambda: fleet_service.restart(
            fleet_service.project_of(agent),
            agent.label,
            size=size,
            agent_id=agent.id,
            press=pressed,
        ),
        name=RESTART_WORKER,
        group=group,
        exclusive=group == RESTART_WORKER,
        thread=True,
        exit_on_error=False,
    )


def said_held_restart(
    app: App[Any],
    agent: FleetAgent,
    error: BaseException | None,
    press_again: Callable[[fleet_service.PersonsPress], object],
) -> bool:
    """Whether ``error``, a restart's, was auto admission's hold of the person's press (AD1):
    then said in a person's words with *Spawn anyway* (``busy_hold.offer_spawn_anyway``), which
    calls ``press_again`` with that choice, never as the agents' text in a red toast. Or the
    question about the project's own code, asked the same way (``cli.ui.project_code``). Or that
    another restart brought the agent back first (#1014): it is up, so that is said as news."""
    if isinstance(error, fleet_service.AlreadyBack) and error.live.label == agent.label:
        app.notify(str(error), timeout=8, markup=False)
        return True
    if isinstance(error, fleet_service.ProjectAsked):
        ask_and_press_again(app, error, press_again)
        return True
    if not isinstance(error, fleet_service.BusyHeld):
        return False
    # A Restart, or a Resume of one done.
    left = f"Nothing was started: {names.shown_as(agent)} is as it was."
    offer_spawn_anyway(app, error, left, RESTART_VIA, press_again)
    return True


def said_paused(node: Widget | App[Any], agent: FleetAgent, event: Worker.StateChanged) -> None:
    """A pause worker that finished, toasted from ``node``: paused, with what is kept, or why
    not in the service's words. A stop that typed no exit command says why first."""
    if event.state is WorkerState.SUCCESS and isinstance(
        event.worker.result, fleet_service.StopReceipt
    ):
        receipt = event.worker.result
        if receipt.killed:
            node.notify(receipt.killed, severity="warning", timeout=8, markup=False)
        said = f"{icons.PAUSED_ICON} {names.shown_as(agent)} paused: {KEPT}."
        node.notify(said, timeout=6, markup=False)
    elif event.state is WorkerState.ERROR:
        error = event.worker.error
        why = str(error) if isinstance(error, fleet_service.FleetError) else repr(error)
        node.notify(f"{agent.label} not paused: {why}", severity="error", timeout=8, markup=False)


class AgentView(Vertical):
    """One agent: its info line, the two actions that change it, then the live session.

    **Stop** and **Restart** (#138) are the actions §4.2 promised and this view
    never had: a manager ended with ctrl+c inside its window showed 💤 forever
    with nothing to click, and ``fleet spawn manager`` refused until a hand-run
    ``reap``. Stop asks the shell for its dialog (:class:`StopAgent`); the dialog
    runs the stop and owns its answer, including a refusal. With ``[ui]
    confirm_stop`` off the shell stops the agent at once instead, with no dialog,
    and a refusal is a warning toast. Restart runs the
    service off the UI thread; the shell's next frame is what repaints, never an
    optimistic guess. A restart resumes the agent's own
    session when its transcript is on disk, so the manager comes back knowing
    its intake and its coders; the shell then shows the new row if this view is
    still the one on screen (:class:`AgentRestarted`). Both buttons ignore a mouse
    press that reaches the app before the view that came up or moved under the pointer
    is painted, and take one after it at once
    (:class:`~aisquare.cli.ui.click_guard.GuardedButton`).
    """

    # ``text-wrap`` / ``text-overflow`` on the header, not on its ``Text``: Textual drops the
    # Text's own ``no_wrap`` and ellipsis (see ``sidebar.Activatable``), and a line wider
    # than the bar word-wrapped onto a second row its height clipped — the account and its
    # use vanished with no ``…``. Cut at the end, the info line gives way from its detail.
    # Each button as wide as its label, none between them: R17's Pause cost the info line 10
    # cells at min-width 9, which cut the account and its use at 90 columns. Their colours
    # tell them apart (Pause warning, Stop plain, Restart and Resume primary).
    DEFAULT_CSS = """
    AgentView #agent-bar { height: 1; }
    AgentView #agent-header {
        width: 1fr; height: 1; padding: 0 1; text-wrap: nowrap; text-overflow: ellipsis;
    }
    AgentView #agent-bar Button { min-width: 0; margin: 0; }
    AgentView #agent-bar.-tight Button { padding: 0; height: 1; }
    AgentView #agent-offer { height: 1; padding: 0 1; }
    AgentView #agent-offer Button { min-width: 0; margin: 0 1 0 0; }
    AgentView #agent-room { height: auto; padding: 0 1; }
    AgentView #agent-pane { height: 1fr; }
    """

    def __init__(
        self,
        status: FleetAgentStatus,
        *,
        server: TmuxServer | None = None,
        escape_key: str | None = None,
        usage: Mapping[AccountKey, float] | None = None,
        named: bool = False,
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self.status = status
        # Both are defaults the caller may override (§3.10): the agent's own
        # socket names its server, asked where its spawn said it listened
        # (`FleetAgentStatus.socket_at`); the escape key comes from ``[fleet]``.
        self.server = server or TmuxServer(status.agent.tmux_socket).at(status.socket_at)
        self.escape_key = escape_key or fleet_service.settings().escape_key
        self.labels = SlotLabels()
        self.usage: Mapping[AccountKey, float] = usage or {}
        """Slot → session percent USED, as the shell's slow headroom read last handed it."""
        self.named = named
        """Whether the header names the agent: :attr:`FleetApp.agents_named`, as the shell's
        accounts read last handed it."""
        self.current_task = AgentTask()
        """The task the header names (:func:`agent_task`), read off the UI thread."""
        self.offer: MoveOffer | None = None
        """Where *Move* takes the agent while it is limited (:func:`move_offer`)."""
        self._offer_for: tuple[str, float] | None = None
        """The row the offer was last asked for, and when."""
        self._waited: str | None = None
        """The row whose limit *Wait* chose to sit out: no offer for it while it stays limited."""
        self._room_timer: Timer | None = None
        """Redraws :data:`NO_ROOM_YET` while it shows (:meth:`_paint_room`); none otherwise."""
        self._room_words: str | None = None
        """What the line in place of *Move* says, ``None`` while it is hidden."""

    def _paint_info(self) -> None:
        if whole(self):
            header = self.query_one("#agent-header", InfoLine)
            header.show_line(
                self.status,
                self.labels.labels,
                self.usage,
                named=self.named,
                task=self.current_task.words,
            )

    @on(Worker.StateChanged)
    def _labels_answered(self, event: Worker.StateChanged) -> None:
        if self.labels.answered(event) or self.current_task.answered(event):
            self._paint_info()
        if event.worker.group == OFFER_WORKER and event.state is WorkerState.SUCCESS:
            result = event.worker.result
            self.offer = result if isinstance(result, MoveOffer) else None
            self._paint_offer()

    def show_usage(self, usage: Mapping[AccountKey, float]) -> None:
        """The accounts' session use from the shell's headroom read — never the 2 s tick."""
        if usage != self.usage:
            self.usage = usage
            self._paint_info()

    def show_named(self, named: bool) -> None:
        """Whether the header names the agent, from the shell's accounts read."""
        if named != self.named:
            self.named = named
            self._paint_info()

    def compose(self) -> ComposeResult:
        with Horizontal(id="agent-bar"):
            yield from self.compose_tabs()
            header = InfoLine(id="agent-header")
            header.show_line(
                self.status,
                self.labels.labels,
                self.usage,
                named=self.named,
                task=self.current_task.words,
            )
            yield header
            # Guarded (``click_guard``): a click that was aimed at what this view replaced,
            # made before the view was painted, must not stop or restart the agent it shows
            # instead.
            yield from self.compose_actions()
            yield GuardedButton("Pause", id="agent-pause", compact=True, variant="warning")
            yield GuardedButton("Resume", id="agent-resume", compact=True, variant="primary")
            yield GuardedButton("Stop", id="agent-stop", compact=True)
            yield GuardedButton("Restart", id="agent-restart", compact=True, variant="primary")
        with Horizontal(id="agent-offer") as offer:
            offer.display = False  # until there is an account to offer (``_paint_offer``)
            yield GuardedButton("Move", id="agent-move", compact=True, variant="primary")
            yield GuardedButton("Wait", id="agent-wait", compact=True)
        room = Static("", id="agent-room", markup=False)
        room.display = False  # until no account can take a failed hand-over (``_paint_offer``)
        yield room
        yield from self.compose_bars()
        pane = TerminalPane(
            shown_pane(self.status),
            server=self.server,
            escape_key=self.escape_key,
            placeholder=pane_words(self.status),
            agent=True,
            label=names.shown_as(self.status.agent),
            id="agent-pane",
        )
        tell_pane(pane, self.status)
        bar = SuspendedBar(pane, id="agent-suspended")
        yield bar
        yield pane
        yield bar.row  # its Resume, under the pane: after the agent's own suspended line

    def compose_tabs(self) -> ComposeResult:
        """Tabs at the bar's left: one of several managers' (``views/manager.py``); none here."""
        yield from ()

    def tabs_cells(self) -> int:
        """The cells :meth:`compose_tabs`'s take of the bar."""
        return 0

    def compose_actions(self) -> ComposeResult:
        """Buttons before Pause: one of several managers' (``views/manager.py``); none here."""
        yield from ()

    def compose_bars(self) -> ComposeResult:
        """More bars between the header and the pane — the captain's (``views/captain.py``,
        T4); an ordinary agent has none."""
        yield from ()

    def on_mount(self) -> None:
        names.follow(self, self._name_the_pane)
        self._paint_actions()
        self._paint_offer()
        self.labels.ask(self)
        self.current_task.ask(self, self.status)
        self._ask_offer()

    def _name_the_pane(self) -> None:
        """What the pane's own lines call the agent: the name its row has."""
        self.pane.label = names.shown_as(self.status.agent)

    def _ask_offer(self) -> None:
        """Ask where *Move* would take the agent, in a thread worker, while it is limited: at
        once for a row newly limited, then at most once per :data:`OFFER_TTL`."""
        status = self.status
        if not parked(status) or self._waited == status.agent.id:
            return
        now = time.monotonic()
        if self._offer_for is not None:
            row, at = self._offer_for
            if row == status.agent.id and now - at < OFFER_TTL:
                return
        self._offer_for = (status.agent.id, now)
        self.run_worker(
            lambda: move_offer(status),
            name=OFFER_WORKER,
            group=OFFER_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )

    def _paint_offer(self) -> None:
        """The bar under the header while the agent is limited (the 0.10.2 UX audit's M1):
        *Move to me@example.com (80% left)*, the account with the most room, and *Wait*, which
        hides the bar until this limit is over and calls nothing. Hidden with no account to
        offer, and while a move runs. Called once composed, from ``on_mount`` on (where
        ``is_mounted`` is not yet true)."""
        status = self.status
        bar = self.query_one("#agent-offer", Horizontal)
        if not parked(status):
            # The limit is over: the next one offers again, from a read of its own, and never
            # this one's account and room in the meantime.
            self._waited = None
            self._offer_for = None
            self.offer = None
        offer = self.offer
        shown = (
            parked(status)
            and offer is not None
            and self._waited != status.agent.id
            and not self._busy()
        )
        bar.display = shown
        self._paint_room()
        if offer is None:
            return
        move = self.query_one("#agent-move", Button)
        move.label = offer.words()
        move.tooltip = (
            "Stop it here and start it again on that account, its session resumed: the "
            "account with the most room of its agent's"
        )
        self.query_one(
            "#agent-wait", Button
        ).tooltip = "Leave it where it is: it carries on when its account's limit resets"

    def _paint_room(self) -> None:
        """The line in place of *Move* when no other account can take a failed hand-over
        (:func:`no_room_words`, RA16): why, and what happens next. Not while *Move* is offered
        after all (an account was found when it was asked), nor while a restart or a pause
        runs. Painted with the offer, and while it says when (:data:`NO_ROOM_YET`) read again
        every :data:`ROOM_REPAINT` seconds too, so its distance (``in 3h 10m``) moves on with no
        new frame from the shell: by a timer started then and stopped as the line goes. A
        removed view's timers are stopped by Textual; the short interval is what keeps such a
        stop from holding the view (:data:`ROOM_REPAINT`). :meth:`on_unmount` stops it too."""
        room = self.query_one("#agent-room", Static)
        words = None if self.offer is not None or self._busy() else no_room_words(self.status)
        room.display = words is not None
        if words is not None and words != self._room_words:
            room.update(words)
        self._room_words = words
        ticking = words is not None and self.status.handover_room_at is not None
        if ticking and self._room_timer is None:
            self._room_timer = self.set_interval(ROOM_REPAINT, self._paint_room, name="room")
        elif not ticking:
            self._stop_room_timer()

    def _stop_room_timer(self) -> None:
        if self._room_timer is not None:
            self._room_timer.stop()
            self._room_timer = None

    def on_unmount(self) -> None:
        self._stop_room_timer()

    @property
    def pane(self) -> TerminalPane:
        return self.query_one("#agent-pane", TerminalPane)

    def takes_keys(self) -> Widget:
        """What the keyboard goes to when the view is opened or come back to: what it shows."""
        return self.pane

    @property
    def acting(self) -> bool:
        """Whether its own restart, pause or move still runs: removed now, it would never hear
        the answer, nor say it."""
        return self._busy()

    def show_silence(self) -> None:
        """Silence mode (OA2) turned on or off: the info line's needs-you mark again."""
        if whole(self):
            self.query_one("#agent-header", InfoLine).show_silence()

    def refresh_status(self, status: FleetAgentStatus) -> None:
        """New facts about the same agent: redraw the info line, re-attach on a new pane.

        Detached from a row that turned ``lost``, ``paused`` or was held as another server's
        (:func:`shown_pane`), whose id may name another agent's pane by now; the pane then
        says why in its place (:func:`pane_words`).
        """
        self.status = status
        if not whole(self):
            return
        self._paint_info()
        self._paint_actions()
        self._paint_offer()
        self.labels.ask(self)
        self.current_task.ask(self, status)
        self._ask_offer()
        self._name_the_pane()
        if (words := pane_words(status)) != self.pane.placeholder:
            self.pane.placeholder = words
            self.pane.refresh()
        if (wanted := self.pane_of(status)) != self.pane.pane_id:
            self.pane.attach(wanted)
        tell_pane(self.pane, status)

    def pane_of(self, status: FleetAgentStatus) -> str | None:
        """The pane it shows for ``status`` (:func:`shown_pane`)."""
        return shown_pane(status)

    @on(TerminalPane.SuspendedChanged, "#agent-pane")
    def _suspended_changed(self, event: TerminalPane.SuspendedChanged) -> None:
        """The pane's agent became suspended, or stopped being so: the bar over it (CZ1)."""
        event.stop()
        self.query_one("#agent-suspended", SuspendedBar).show(event.suspended)

    @on(TerminalPane.ResumeAsked, "#agent-pane")
    def _resume_asked(self, event: TerminalPane.ResumeAsked) -> None:
        """Enter in the pane while its agent is suspended: the bar's Resume."""
        event.stop()
        self.query_one("#agent-suspended", SuspendedBar).resume()

    def _paint_actions(self) -> None:
        """Pause while there is a process (not on the captain's row), Resume in its place on a
        paused row; Stop where ``STOP_STATES`` says — a process, a dead window, or a pause to
        end; Restart on every row but a paused one (an exited row is exactly its case).

        Greyed while THIS view's own restart or pause runs, and only then (a stop runs inside
        its own modal dialog): ``self.workers``
        is the app's whole list, and a finished worker is still in it when its
        ``StateChanged`` arrives — nothing else repaints the buttons afterwards (the shell
        feeds a view only when its status changed), so a failed restart would otherwise
        stay greyed with no way to retry it.
        """
        busy = self._busy()
        paused = self.status.state == "paused" and not self.status.runs_unlisted
        pause = self.query_one("#agent-pause", Button)
        pause.display = self._pausable()
        pause.disabled = busy
        pause.tooltip = "It exits now and keeps its task, worktree and session for Resume"
        resume = self.query_one("#agent-resume", Button)
        resume.display = paused
        resume.disabled = busy
        resume.tooltip = "Start it again where it was: same role, task, worktree and account"
        stop = self.query_one("#agent-stop", Button)
        stop.display = may_stop(self.status)
        stop.disabled = busy
        # What the stop types is asked of the service (`exit_command_for`, the call
        # `fleet stop` types), never spelled here: a future agent's own command (#60).
        stop.tooltip = (
            f"{fleet_service.exit_command_for(self.status.agent)}, a grace period, then the "
            "window is killed"
            if self.status.state in _STOPPABLE
            else "End the pause for good: its claims go back to the board, and Resume leaves it"
            if paused
            else "Remove the dead window tmux kept for the last screen; the row leaves the listing"
        )
        restart = self.query_one("#agent-restart", Button)
        restart.display = not paused
        restart.disabled = busy
        running = self.status.state in _STOPPABLE or self.status.runs_unlisted
        self._restart_words = "Restart" if running else "Restart (resume)"
        restart.label = self._restart_words
        restart.tooltip = (
            "Start it again under this label — same role, task, worktree, account and "
            "persona; its session is resumed from the transcript when that is on disk"
        )
        self._fit_actions()

    def on_resize(self) -> None:
        self.call_after_refresh(self._fit_actions)  # the bar is laid out after the view

    def _fit_actions(self) -> None:
        """The buttons whole in a narrow bar: below the room their padded labels and
        :data:`INFO_ROOM` cells of info line take, they lose their padding and stand one cell
        apart (``-tight``). Three padded buttons needed 22 cells beside a 45-column terminal's
        sidebar, which leaves 21, and Restart was cut to ``Rest``."""
        if not whole(self):
            return  # asked for once the screen is drawn, and the view has gone meanwhile
        bar = self.query_one("#agent-bar", Horizontal)
        width = bar.size.width
        if not width:
            return
        shown = [
            button
            for button in bar.query(Button)
            if button.display and isinstance(button.parent, Widget) and button.parent.display
        ]
        restart = self.query_one("#agent-restart", Button)
        words = {button: str(button.label) for button in shown}
        words[restart] = self._restart_words
        roomy = sum(cell_len(said) + 2 for said in words.values()) + INFO_ROOM + self.tabs_cells()
        tight = width < roomy
        bar.set_class(tight, "-tight")
        # ``Restart (resume)`` beside Stop is 21 cells alone: tight, it is ``Restart``, which
        # its tooltip says resumes the session.
        if restart.display and str(restart.label) != (
            short := words[restart].removesuffix(" (resume)") if tight else words[restart]
        ):
            restart.label = short
        for index, button in enumerate(shown):
            # Textual sizes a button at its label and its 2 cells of ``line-pad``: tight, it
            # is the label's own width, the cell before it the gap (the first one's is the
            # header's own padding).
            button.styles.width = cell_len(str(button.label)) if tight else None
            button.styles.margin = (0, 0, 0, 1 if index else 0) if tight else None
            # Inline: Textual's CSS refuses a ``line-pad`` of 0, which only a style set here holds.
            button.styles.line_pad = 0 if tight else None

    _restart_words = "Restart"
    """Restart's label as the row's state words it, before a tight bar shortens it."""

    _captains: tuple[str, bool] | None = None
    """The row :meth:`_pausable` last asked ``is_the_captains_row`` of, and its answer: a path
    read, asked again only when the row changed."""

    def _pausable(self) -> bool:
        agent = self.status.agent
        if self._captains is None or self._captains[0] != agent.id:
            self._captains = (agent.id, fleet_service.is_the_captains_row(agent))
        return self.status.state in _STOPPABLE and not self._captains[1]

    def act(self, kind: str, offer: MoveOffer | None = None) -> None:
        """What the header's button for ``kind`` does — ``pause``, ``resume``, ``stop``,
        ``restart``, ``move`` (to ``offer``, the menu's, else the view's own) or ``wait`` — as
        an agent's ⋯ menu asks it of the view that is open."""
        if kind == MOVE:
            self._start_move(offer or self.offer)
        elif kind == WAIT:
            self._wait()
        elif kind == PAUSE:
            self._ask_pause()
        elif kind == "resume":
            self._start_restart(self.status.agent)
        elif kind == RESTART:
            self._ask_restart()
        elif kind == "stop":
            agent = self.status.agent
            self.post_message(StopAgent(agent.project_id, agent.id))

    @on(Button.Pressed, "#agent-stop")
    def _stop(self, event: Button.Pressed) -> None:
        event.stop()
        agent = self.status.agent
        # THIS row's id: the dialog pins the stop to it (``agent_id``), never to whoever
        # holds the label now — the view outlives its row.
        self.post_message(StopAgent(agent.project_id, agent.id))

    @on(Button.Pressed, "#agent-pause")
    def _pause(self, event: Button.Pressed) -> None:
        event.stop()
        self._ask_pause()

    @on(Button.Pressed, "#agent-resume")
    def _resume(self, event: Button.Pressed) -> None:
        event.stop()
        self._start_restart(self.status.agent)  # Resume never asks: it loses nothing (Q1)

    @on(Button.Pressed, "#agent-restart")
    def _restart(self, event: Button.Pressed) -> None:
        event.stop()
        self._ask_restart()

    @on(Button.Pressed, "#agent-move")
    def _move(self, event: Button.Pressed) -> None:
        event.stop()
        self._start_move(self.offer)

    @on(Button.Pressed, "#agent-wait")
    def _wait_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self._wait()

    def _wait(self) -> None:
        """*Wait*: nothing is called; the offer is put away until this limit is over."""
        self._waited = self.status.agent.id
        self._paint_offer()

    def _start_move(
        self, offer: MoveOffer | None, press: fleet_service.PersonsPress | None = None
    ) -> None:
        """*Move* to ``offer``'s account, the row the one shown at the press; nothing with no
        offer, or while this view's move, restart or pause runs. ``press``: the same press
        again, with what the person said about the project's own code."""
        if (
            offer is None
            or self._busy()
            or moving(self.app, self.status.agent)
            or not parked(self.status)
        ):
            return
        self._moving = (self.status.agent, offer)
        start_move(self, self.status.agent, offer, press)
        self._paint_actions()
        self._paint_offer()

    _moving: tuple[FleetAgent, MoveOffer] | None = None
    """The move this view started last: the row and where to, for its toast."""

    def own_running(self) -> int | None:
        """How many agents of its run, for one of several managers (``views/manager.py``)."""
        return None

    def _ask_pause(self) -> None:
        """The Pause box, or the pause at once when it does not ask; the row is the one shown at
        the press, whatever the box's time open brings."""
        status = self.status
        if not self._pausable():
            return
        box: ConfirmActionScreen[bool] = ConfirmActionScreen(
            PAUSE, pause_question(status, self.own_running())
        )
        ask_first(self.app, box, lambda: self._start_pause(status.agent))

    def _ask_restart(self) -> None:
        status = self.status
        if status.state == "paused" and not status.runs_unlisted:
            self._start_restart(status.agent)
            return
        box: ConfirmActionScreen[bool] = ConfirmActionScreen(
            RESTART, restart_question(status), always=status.runs_unlisted
        )
        press = restart_press(status)
        ask_first(self.app, box, lambda: self._start_restart(status.agent, press=press))

    def _start_pause(self, agent: FleetAgent) -> None:
        if self._busy() or not whole(self):  # gone, with its project, while the box was up
            return
        start_pause(self, agent)
        self._paint_actions()

    def _start_restart(
        self, agent: FleetAgent, *, press: fleet_service.PersonsPress | None = None
    ) -> None:
        if self._busy() or not whole(self):
            return
        width, height = self.pane.content_size
        size = (width, height) if width > 0 and height > 0 else None
        start_restart(self, agent, size, press=press)
        self._paint_actions()

    def _busy(self) -> bool:
        """Whether this view's restart or pause still runs: a second press does nothing."""
        return any(
            worker.node is self
            and worker.name in (RESTART_WORKER, PAUSE_WORKER, MOVE_WORKER)
            and not worker.is_finished
            for worker in self.workers
        )

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker.name not in (RESTART_WORKER, PAUSE_WORKER, MOVE_WORKER):
            return
        if event.state not in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            return
        label = self.status.agent.label
        if event.worker.name == MOVE_WORKER and self._moving is not None:
            agent, offer = self._moving
            receipt = event.worker.result
            if event.state is WorkerState.SUCCESS and isinstance(
                receipt, fleet_service.SwitchReceipt
            ):
                # The shell says it, once, with its notes, and shows the new row as after a
                # restart (:class:`AgentRestarted`).
                self.post_message(AgentRestarted(receipt, moved_to=offer.name))
            elif isinstance(event.worker.error, fleet_service.ProjectAsked):
                ask_and_press_again(
                    self.app, event.worker.error, lambda press: self._start_move(offer, press)
                )
            else:
                said_moved(self, agent, event)
        elif event.worker.name == PAUSE_WORKER:
            said_paused(self, self.status.agent, event)
        elif event.state is WorkerState.ERROR:
            agent = self.status.agent
            if not said_held_restart(
                self.app,
                agent,
                event.worker.error,
                lambda press: self._start_restart(agent, press=press),
            ):
                self.notify(
                    f"could not restart {label}: {event.worker.error}",
                    severity="error",
                    timeout=8,
                    markup=False,
                )
        else:
            receipt = event.worker.result
            if isinstance(receipt, fleet_service.RestartReceipt):
                # The shell says it: it knows the project to name, and whether this view
                # is still the one on screen by now (:class:`AgentRestarted`).
                self.post_message(AgentRestarted(receipt))
        self._paint_actions()
        self._paint_offer()
        refresh = getattr(self.app, "refresh_data", None)
        if callable(refresh):
            refresh()


class AgentRestarted(Message):
    """A restart replaced a row with a new one; the shell says so, and shows the new row
    only when the replaced row's view is the one on screen.

    A restart runs for seconds, and the user may have moved on before it ends: shown
    unconditionally, the new row took the screen back from whatever the user had opened
    since, its Stop and Restart under the pointer that was aimed at the other view's
    pane (user feedback, 2026-10-19: a manager destroyed that way more than once).
    """

    def __init__(
        self,
        receipt: fleet_service.RestartReceipt | fleet_service.SwitchReceipt,
        *,
        moved_to: str | None = None,
    ) -> None:
        super().__init__()
        self.receipt = receipt
        """A restart's, or a *Move*'s switch (#14): a restart onto another account, whose
        new row the view follows the same way."""
        self.moved_to = moved_to
        """The account a *Move* took it to, as its button named it (:class:`MoveOffer`)."""

    def headline(self, named: str) -> str:
        """The one toast that says it went, the shell's (``FleetApp.on_agent_restarted``),
        with the receipt's notes after it: ``✓ restarted manager — resumed its session``, or
        for a *Move*, ``⇄ coder-auth moved to personal@example.com — resumed its session``.
        A move is said once, from its view or its menu alike."""
        if self.moved_to is not None:
            return f"⇄ {named} moved to {self.moved_to} — {self.receipt.how}"
        return f"✓ restarted {named} — {self.receipt.how}"

    @property
    def agent(self) -> FleetAgent:
        """The row the restart started."""
        return self.receipt.started

    @property
    def replaced(self) -> FleetAgent:
        """The row it replaced: the one whose view, if shown, follows to the new row."""
        if isinstance(self.receipt, fleet_service.SwitchReceipt):
            return self.receipt.stopped
        return self.receipt.replaced
