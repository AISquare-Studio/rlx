"""Several managers in one project, as the app draws them: whose agents are whose, and the line
that joins a manager to its last agent.

A project with one manager has no groups (:func:`grouped`): its card, its views and its board are
drawn as they always were. With two or more, each manager is followed by its own agents, and a
rail runs beside them, one end at the manager and the other at its last agent
(:func:`arranged`, :data:`RAILS`).

Everything here is a pure function of what it is handed: a :class:`ManagerSeat` per manager and
the frame's agents, each of which names its manager (``manager``).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, NamedTuple

from aisquare.models import PROJECT_BOARD, FleetAgent, FleetAgentStatus, ManagerBoard
from aisquare.services.fleet import PROCESS_STATES

__all__ = [
    "MANAGER_ROLE",
    "PROJECT_BOARD",
    "RAILS",
    "RAIL_CELLS",
    "RAIL_NAMES",
    "ManagerSeat",
    "Place",
    "RailPart",
    "agents_of",
    "arranged",
    "bossman_rows",
    "grouped",
    "is_up",
    "keeps_running",
    "manager_id_of",
    "not_up",
    "now_words",
    "only_removes",
    "over_words",
    "running_of",
    "seat_of",
    "seats_of",
]

MANAGER_ROLE = "manager"

RailPart = Literal["top", "middle", "end", "alone", "folded"]
"""Where a row stands on its manager's rail: the manager at the ``top``, its last agent at the
``end``. A manager with no agent stands ``alone``, and no rail is drawn; one whose agents are
``folded`` away draws the fold's mark in the rail's place."""


@dataclass(frozen=True)
class ManagerSeat:
    """One manager of a project. ``id`` is what its tasks, agents and events carry (its name),
    which a restart or a move to another account keeps, where the fleet row's id changes."""

    id: str
    name: str
    work: str = ""
    """What it works on, one line, as the person wrote it when they added it."""
    wrapping_up: bool = False
    """A person told it to finish what it has, close its agents, tasks and board, and quit."""
    waits: str = ""
    """What keeps one that wraps up from ending, after its state: ``waits for your answer``."""
    gone: bool = False
    """It has ended and its agents run on, as a stop of both that was cut off leaves them."""
    stopped: bool = False
    """It has ended with none of its agents running, its board still open: it can be started
    again."""
    lost: bool = False
    """Its tmux window is gone, and nothing says that it ended: it can be started again,
    whatever runs of its agents."""
    listed: bool = False
    """It has ended, and its row is in the sidebar yet, as that of one that crashed or did not
    start again is."""

    @property
    def ended(self) -> bool:
        """It is not running, and has a line of its own for what can be done about that."""
        return self.gone or self.stopped or self.lost

    @property
    def stops(self) -> str | None:
        """What a stop of one that has ended still does, in a button's words: its agents, or,
        with none left, its row, which is taken off the list. ``None``: nothing."""
        if self.gone:
            return "Stop now"
        return REMOVE if self.stopped and self.listed else None

    @property
    def wraps(self) -> str | None:
        """The state of one that wraps up, in words, and what it waits for; ``None`` for one
        that does not wrap up."""
        if not self.wrapping_up:
            return None
        return f"wrapping up, {self.waits}" if self.waits else "wrapping up"


REMOVE = "Remove"
"""*Stop*, on a manager that has ended with no agent of its running: it leaves the list."""


class Place(NamedTuple):
    """One agent's row in a card of several managers."""

    status: FleetAgentStatus
    seat: str | None
    """The manager's id, or ``None`` for an agent that is no manager's."""
    part: RailPart | None
    hidden: tuple[FleetAgentStatus, ...] = ()
    """The agents folded away under a manager's row."""
    shown: bool = True
    """``False`` for an agent folded away: its row is kept, off screen, as a folded card's are."""


def manager_id_of(agent: FleetAgent) -> str | None:
    """Whose agent it is (a manager's own row names itself); ``None`` where nothing says, and for
    Bossman, who is nobody's whatever its record says."""
    return None if agent.is_bossman else agent.manager


def only_removes(status: FleetAgentStatus) -> bool:
    """Whether the plain stop of ``status``'s row is one of several managers that has ended: it
    takes the row off the list, and its button says so (:data:`REMOVE`)."""
    agent = status.agent
    ended = status.state in ("exited", "lost")
    return ended and agent.is_manager and manager_id_of(agent) is not None


def running_of(rows: Iterable[FleetAgentStatus], name: str) -> int:
    """How many of the manager ``name``'s agents run, itself not counted."""
    return sum(
        1
        for row in rows
        if manager_id_of(row.agent) == name
        and row.agent.role != MANAGER_ROLE
        and row.state in PROCESS_STATES
    )


def now_words(state: str) -> str:
    """How a manager is, by the ``state`` of the row it is in now, for where its last one was."""
    return {"paused": "is paused", "exited": "has exited", "lost": "is lost"}.get(
        state, "runs again"
    )


def over_words(name: str, running: int, *, wrapped: bool, now: str | None) -> str:
    """What the open view of the manager ``name`` says in its session's place once it has ended:
    ``wrapped`` up, or with ``running`` agents of its left; or how it is ``now``, in a row of
    its own."""
    if now is not None:
        return f"{name} {now_words(now)}. Its row in the sidebar opens it."
    if wrapped and not running:
        how = f"{name} has wrapped up and quit."
    elif running:
        runs = "1 of its agents runs" if running == 1 else f"{running} of its agents run"
        how = f"{name} is not running; {runs} on."
    else:
        how = f"{name} is not running."
    return f"{how} Start again brings it back, with its conversation."


def keeps_running(own: int | None) -> str:
    """What a question to pause or stop a manager alone says of the agents it has: ``own`` of
    one of several, ``None`` for a project's only manager."""
    if own is None:
        return "This is the project's manager; the agents it started keep running."
    one = "This is one of the project's managers"
    if not own:
        return f"{one}. It has no agent running."
    return f"{one}; its {'agent keeps' if own == 1 else f'{own} agents keep'} running."


def not_up(boards: Iterable[ManagerBoard], rows: Iterable[FleetAgentStatus]) -> list[str]:
    """The managers with no row in ``rows``, or an exited one: they have ended, or are just being
    restarted, which ``managers.has_gone`` tells apart."""
    up = {row.agent.label for row in rows if row.agent.is_manager and row.state != "exited"}
    return [one.name for one in boards if one.name not in up]


def seats_of(
    boards: Iterable[ManagerBoard],
    rows: Sequence[FleetAgentStatus] = (),
    ended: Collection[str] = (),
    lost: Collection[str] = (),
) -> tuple[ManagerSeat, ...]:
    """The seats of a project's open manager boards, in their order. What one that wraps up
    waits for is as its row of ``rows`` says it, asked for that listing; with no row, as its
    board kept it at the last look. ``ended``: those that have, their agents running on or not;
    ``lost``: those whose window is gone."""
    asked = {
        row.agent.label: row.wrapping
        for row in rows
        if row.agent.is_manager and row.wrapping is not None
    }
    listed = {row.agent.label for row in rows if row.agent.is_manager and row.state == "exited"}
    seats = []
    for board in boards:
        seats.append(
            ManagerSeat(
                board.name,
                board.name,
                board.work or "",
                wrapping_up=board.wrapping_since is not None,
                waits=_waits_for(asked.get(board.name, board.wrapping_waits)),
                gone=board.name in ended and running_of(rows, board.name) > 0,
                stopped=board.name in ended and not running_of(rows, board.name),
                lost=board.name in lost,
                listed=board.name in listed,
            )
        )
    return tuple(seats)


def seat_of(seats: Iterable[ManagerSeat], status: FleetAgentStatus) -> ManagerSeat | None:
    """The seat of the manager whose row ``status`` is. Once the others' boards are closed the
    project has no seats, and the last manager may still be wrapping up: its row says so, and
    what it waits for, to its end. ``None`` for a project's only manager otherwise, and for any
    other agent."""
    agent = status.agent
    if agent.role != MANAGER_ROLE:
        return None
    for seat in seats:
        if seat.id == manager_id_of(agent):
            return seat
    if status.wrapping is None:
        return None
    return ManagerSeat(
        agent.label, agent.label, wrapping_up=True, waits=_waits_for(status.wrapping)
    )


def _waits_for(what: str | None) -> str:
    return f"waits for {what}" if what else ""


def grouped(seats: Sequence[ManagerSeat]) -> bool:
    """Whether a project is drawn by manager at all: with two or more."""
    return len(seats) > 1


def bossman_rows(
    agents: Sequence[FleetAgentStatus],
) -> tuple[FleetAgentStatus | None, FleetAgentStatus | None]:
    """The live Bossman among ``agents``, and its latest ended row while that is listed."""
    rows = [status for status in agents if status.agent.is_bossman]
    live = next((status for status in rows if status.agent.ended_at is None), None)
    ended = [status for status in rows if status.agent.ended_at is not None]
    return live, max(ended, key=lambda s: s.agent.ended_at or s.agent.created_at, default=None)


def is_up(agents: Sequence[FleetAgentStatus]) -> bool:
    """Whether Bossman runs, by a frame's rows: its tab is the project's home then."""
    live, _ended = bossman_rows(agents)
    return live is not None and live.state in PROCESS_STATES


def arranged(
    statuses: Sequence[FleetAgentStatus],
    seats: Sequence[ManagerSeat],
    folded: Iterable[str] = (),
) -> list[Place]:
    """``statuses`` (in the card's order) by manager: Bossman, then each manager and its own
    agents, before the next one, in ``seats``' order; the agents of no manager last. Of a
    ``folded`` manager's group its own row alone is shown. Each agent once, whatever its record
    says of its manager: two rows of one agent cannot be drawn."""
    if not grouped(seats):
        return [Place(status, None, None) for status in statuses]
    shut = set(folded)
    known = {seat.id for seat in seats}
    # Who talks to all of them stands over them, on nobody's rail.
    places = [Place(status, None, None) for status in statuses if status.agent.is_bossman]
    for seat in seats:
        own = [status for status in statuses if manager_id_of(status.agent) == seat.id]
        rows = [status for status in own if status.agent.role == MANAGER_ROLE]
        agents = [status for status in own if status.agent.role != MANAGER_ROLE]
        if seat.id in shut and rows and agents:
            places.append(Place(rows[0], seat.id, "folded", tuple(agents)))
            places += [Place(status, seat.id, "middle", shown=False) for status in agents]
            continue
        rows += agents
        for index, status in enumerate(rows):
            part: RailPart = "middle"
            if len(rows) == 1:
                part = "alone"
            elif index == 0:
                part = "top"
            elif index == len(rows) - 1:
                part = "end"
            places.append(Place(status, seat.id, part))
    places += [
        Place(status, None, None)
        for status in statuses
        if manager_id_of(status.agent) not in known and not status.agent.is_bossman
    ]
    return places


RAIL_CELLS = 2
"""The cells the rail takes, out of the four an agent's row is indented by: the row's icon, name
and chip stand where they do in a project with one manager."""

RAILS: Mapping[str, Mapping[RailPart, str]] = {
    # A thin line that starts and stops at the middle of the row, so two groups never touch.
    "thin": {"top": "╷ ", "middle": "│ ", "end": "╵ ", "alone": "  ", "folded": "▸ "},
    # The same, its ends turned to the manager and to its last agent.
    "bracket": {"top": "╭╴", "middle": "│ ", "end": "╰╴", "alone": "  ", "folded": "▸ "},
    # A wider bar, in the manager's own soft colour.
    "colour": {"top": "▖ ", "middle": "▌ ", "end": "▘ ", "alone": "  ", "folded": "▸ "},
}
"""The rail's marks, by the row's place on it, for each ``[ui] manager_line``
(``core.config.MANAGER_LINES``): the person's pick, in App settings ▸ Display."""

RAIL_NAMES: Mapping[str, str] = {"thin": "Thin", "bracket": "Bracket", "colour": "Own colour"}
"""Each line's name, as App settings ▸ Display offers it."""


def agents_of(
    statuses: Iterable[FleetAgentStatus], seat: ManagerSeat, *, own_row: bool = False
) -> list[FleetAgentStatus]:
    """The agents of ``seat``, its own row among them with ``own_row``."""
    return [
        status
        for status in statuses
        if manager_id_of(status.agent) == seat.id and (own_row or status.agent.role != MANAGER_ROLE)
    ]
