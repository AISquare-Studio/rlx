"""What needs the person on one project: the one rule every place that says so reads.

The board's needs-you lane, the board's bell, the sidebar's bell and its 🔔 counts (the project
card, the group header) each asked their own question until 0.10.3, and they disagreed: the lane
read the stored session row, the sidebar the fleet's derived state, so a permission the person
had granted still said "waits for you in its pane" on the lane until the turn's Stop (RA2), and
the lane listed cards that wait on another agent, in review or blocked (RA1). Now each asks
:func:`project_needs`, or for one fleet row :func:`agent_need`, so they cannot disagree.

The owner's relax principle (#6683, #7005; the needs-you audit): the bell and the lane flag
only when rlx itself failed and a person has to act; waiting is never a need. The kinds today:

- ``waiting``: an agent waits in its pane on a human gate (a permission prompt, an MCP form, a
  Codex approval) or stopped on auto-mode refusals: its fleet row's DERIVED state is
  ``attention`` (``fleet._derive``). That clears the moment the pane moves on after a grant,
  where the stored row stays ``attention`` until the turn ends: rlx installs no PostToolUse
  hook for Claude Code. So does one held before or outside a turn, where no hook runs (RA8,
  RA9): Claude Code's folder-trust question or its first-run Security notes, a Codex dialog
  before its first hook, a first message no turn took (``unsent``), and a Claude Code dialog
  its screen reader does not know (Teach auto mode). Its row says which (:func:`waiting_said`).
- ``handover``: an agent at its usage limit whose automatic hand-over failed with no reset to
  resume at (#104, ``FleetAgentStatus.handover_failed``).
- ``question``: a question for the owner that is still its live asker's last word on the board
  (``queue.is_owner_question``). Left in the lane until RA7 rules on it; it never rings.

Kept out on purpose: a card in review or blocked (another agent acts: Work lists them), and a
usage limit with a known reset (``⏳``, waiting).

Nothing here reads a pane, the store or the network: an agent's need is read off the row the
fleet already derived for the sidebar, and a question off what a board tick already read.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from aisquare.core.agent_adapters import claude_screen
from aisquare.services import team as team_service

if TYPE_CHECKING:
    from aisquare.models import FleetAgentStatus, ProjectInfo, TeamEvent, TeamSession, TeamTask

WAITING = "waiting"
HANDOVER = "handover"
QUESTION = "question"

KINDS: tuple[str, ...] = (WAITING, HANDOVER, QUESTION)
"""Every kind of need, in the order the lane lists them."""

AGENT_KINDS: frozenset[str] = frozenset({WAITING, HANDOVER})
"""The kinds one fleet row raises (:func:`agent_need`): what the sidebar's 🔔 counts."""

RINGS: frozenset[str] = frozenset({WAITING})
"""The kinds whose arrival sounds the terminal bell (:func:`rings`). A failed hand-over counts in
the 🔔 and has its lane row, but has never sounded the bell; a question does neither."""


@dataclass(frozen=True)
class Need:
    """One thing that needs the person: its kind, and whom it is about."""

    kind: str
    """One of :data:`KINDS`."""
    subject: str
    """The agent's name as asq's left pane shows it: the fleet row's label for an agent's need,
    the asker's board name for a question. The lane's row selects the agent by it."""
    agent_id: str | None = None
    """The fleet row's id, for an agent's need (``None`` for a question)."""
    said: str = ""
    """What the lane's row says of an agent's need (:func:`agent_said`): what happened, and
    the one thing to do. Empty for a question, whose row quotes it."""


def agent_need(status: FleetAgentStatus) -> str | None:
    """The need one fleet row raises, by the state the fleet DERIVED for it (never its stored
    session row): ``waiting`` while its state is ``attention``, ``handover`` while its failed
    hand-over stands (#104), else none."""
    if status.state == "attention":
        return WAITING
    if status.handover_failed:
        return HANDOVER
    return None


def waiting_said(status: FleetAgentStatus) -> str:
    """What the lane says of an agent whose need is :data:`WAITING`: what holds it, read off
    the detail the fleet derived (``fleet._with_trust_prompts``, ``fleet._with_first_prompts``,
    ``fleet._derive``), and the one thing to do, in plain words and no command (R13). Each is
    short enough that the lane draws it whole at 60 columns for a label of up to 10
    characters, and its row whole at 100, its key's words too, for ``coder-1``."""
    from aisquare.services import fleet as fleet_service  # its constants; nothing is read

    label = status.agent.label
    detail = status.detail or ""
    if detail.startswith(fleet_service.TRUST_PROMPT):
        return f"{label} asks for folder trust: open it to answer"
    if detail == fleet_service.SECURITY_NOTES_DETAIL:
        return f"{label} shows Security notes: open it to go on"
    if detail.startswith(fleet_service.AT_A_DIALOG):
        return f"{label} is at a dialog: open it to answer"
    if detail.startswith(fleet_service.UNREAD_DIALOG):
        return _unread_dialog_said(label, detail.removeprefix(fleet_service.UNREAD_DIALOG))
    if status.agent.first_prompt == "unsent":
        return f"{label} missed its message: open it to resend"
    return f"{label} waits for you in its pane"


def _unread_dialog_said(label: str, asking: str) -> str:
    """The lane's words for ``label`` at a dialog no hook reported, ``asking`` the screen
    reader's words for it after the detail's ``": "``: "rlx doesn't know" only for the chooser
    it reads by its box alone (review of #774, NIT 3). Claude Code's auto-mode setup says what
    it asks; any other dialog it names (before the first hook) as a Codex dialog does."""
    asking = asking.removeprefix(": ")
    if asking == claude_screen.TEACH_AUTO_MODE_SAID:
        return f"{label} asks to teach auto mode: open it"
    if asking == claude_screen.UNKNOWN_DIALOG_SAID:
        return f"{label} is at a dialog rlx doesn't know: open it"
    return f"{label} is at a dialog: open it to answer"


def agent_said(status: FleetAgentStatus, kind: str) -> str:
    """The lane's words for the need ``kind`` that ``status`` raises (:func:`agent_need`)."""
    if kind == HANDOVER:
        return team_service.handover_failed_said(status.agent.label)
    return waiting_said(status)


def agent_needs(statuses: Iterable[FleetAgentStatus]) -> list[Need]:
    """Each row's need, in the rows' order: what the sidebar counts, and the lane's agent rows."""
    return [
        Need(kind, status.agent.label, agent_id=status.agent.id, said=agent_said(status, kind))
        for status in statuses
        if (kind := agent_need(status)) is not None
    ]


def session_state(stored: str, status: FleetAgentStatus | None) -> str:
    """The state a board's team block shows for a session row stored ``stored``, whose fleet
    row is ``status`` (``None``: no fleet row for it was read). Its 🔔 is this model's, as the
    lane's and the bell's are: a stored ``attention`` shows ``attention`` only while that row's
    need is :data:`WAITING`. One the fleet derived past (a granted permission: the pane moved
    on) shows the derived state; one with no fleet row (a session started by hand, or a fleet
    that could not be read) shows ``waiting``, as the lane and the bell leave it out. Any other
    stored state shows as stored."""
    if stored != "attention":
        return stored
    if status is None:
        return "waiting"  # the state at its prompt, not the need
    return "attention" if agent_need(status) == WAITING else status.state


def frame(statuses: Iterable[FleetAgentStatus]) -> dict[str, str | None]:
    """One frame as the bell compares them (:func:`rings`): each row's need, by its agent id,
    ``None`` for a row seen with none."""
    return {status.agent.id: agent_need(status) for status in statuses}


def rings(before: Mapping[str, str | None], after: Mapping[str, str | None]) -> bool:
    """Whether ``after`` sounds the terminal bell: an agent ``before`` saw now raises a need of
    :data:`RINGS` it did not raise then. Never on the first frame (nothing changed: the person
    just opened the app), for an agent first seen, or again while its need stays."""
    return any(
        kind in RINGS and agent_id in before and before[agent_id] != kind
        for agent_id, kind in after.items()
    )


@dataclass(frozen=True)
class BoardSeen:
    """What one board tick holds, for the questions it says (:func:`board_needs`)."""

    project: ProjectInfo
    sessions: Sequence[TeamSession]
    tasks: Sequence[TeamTask]
    events: Sequence[TeamEvent]
    """The lines the board holds: its feed's, not only the ones this tick read."""
    seq: int
    fleet_labels: Mapping[str, str] = field(default_factory=dict)
    """Each session's fleet row's label (``team.fleet_labels``), to name an asker as the left
    pane does."""


@dataclass(frozen=True)
class _TickSources:
    """The attention queue's sources over what one board tick read: one project, its
    sessions, tasks and the feed's events. No pane is read and no pull request asked for, so
    nothing here leaves the tick."""

    project: ProjectInfo
    read_sessions: list[TeamSession]
    read_tasks: list[TeamTask]
    read_events: list[TeamEvent]
    seq: int

    def projects(self) -> list[ProjectInfo]:
        return [self.project]

    def agents(self, project: ProjectInfo) -> list[FleetAgentStatus]:
        return []

    def tasks(self, project_id: str) -> list[TeamTask]:
        return self.read_tasks

    def events(self, project_id: str, *, since_seq: int) -> list[TeamEvent]:
        return [event for event in self.read_events if event.seq > since_seq]

    def recent_events(self, project_id: str, *, limit: int) -> list[TeamEvent]:
        return self.read_events[-limit:]

    def events_about(self, project_id: str, task_id: str, *, since: datetime) -> list[TeamEvent]:
        return [e for e in self.read_events if e.task_id == task_id and e.created_at >= since]

    def latest_seq(self, project_id: str) -> int:
        return self.seq

    def sessions(self, project_id: str) -> list[TeamSession]:
        return self.read_sessions

    def pane_tail(self, status: FleetAgentStatus) -> None:
        return None

    def pull_requests(self, project: ProjectInfo) -> list[Any]:
        return []


def board_needs(board: BoardSeen, *, now: datetime | None = None) -> list[Need]:
    """The needs a board tick says: each question for the owner (the attention queue's rule,
    ``queue.observe``), while it is still its asker's last word on the board and the asker is
    live: the queue's own rows are resolved by the owner, which a board cannot see. One per
    asker. The queue's cards in review and blocked are not needs (RA1): another agent acts."""
    from aisquare.services.captain import queue  # lazy: the captain's module, read on a tick

    sources = _TickSources(
        board.project, list(board.sessions), list(board.tasks), list(board.events), board.seq
    )
    seen = queue.observe(sources, cursors={}, now=now or datetime.now(UTC))
    live = {session.id: session for session in board.sessions if session.ended_at is None}
    last_said: dict[str, int] = {}
    by_id = {event.id: event for event in board.events}
    for event in board.events:
        if event.session_id:
            last_said[event.session_id] = max(last_said.get(event.session_id, 0), event.seq)
    found: list[Need] = []
    for observation in seen.observations:
        if observation.kind != QUESTION:
            continue
        asked = by_id.get(observation.source_ref or "")
        asker = asked.session_id if asked is not None else None
        if asked is None or asker not in live or last_said.get(asker or "") != asked.seq:
            continue  # answered since (the asker spoke again), or nobody left to answer
        asking = live.get(asker or "")
        label = (
            team_service.board_name(asking, board.fleet_labels)
            if asking
            else observation.agent or ""
        )
        if all(need.subject != label for need in found):
            found.append(Need(QUESTION, label))
    return found


def project_needs(
    statuses: Iterable[FleetAgentStatus] | None,
    board: BoardSeen | None = None,
    *,
    now: datetime | None = None,
) -> list[Need]:
    """Everything that needs the person on one project, in :data:`KINDS`' order.

    ``statuses``: the project's fleet rows as the fleet derived them (``fleet.list_agents``, the
    sidebar's frame); ``None`` while no frame has come, which raises no agent's need: a stored
    row alone is not one (RA2). ``board``: what a board tick holds, for its questions; the
    sidebar, which reads no board, passes none and counts the agents' needs alone.
    """
    found = agent_needs(statuses or ())
    if board is not None:
        found += board_needs(board, now=now)
    order = {kind: place for place, kind in enumerate(KINDS)}
    return sorted(found, key=lambda need: order[need.kind])
