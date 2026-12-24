"""Several equal managers in one project (MM1): whose a task, an agent and an event is, what
each manager and its agents read, and what wakes which.

A project with one manager has no board of this module's: nothing says whose a row is
(``manager`` is ``None`` on every task, agent and event), nothing is filtered, and every
question here is answered "as always". Adding a second manager writes both boards down and gives
all there is to the first (``store.open_manager_boards``). From then on, while two are open:

- a manager's name (its label) on a row is that manager's board, and :data:`PROJECT_BOARD` the
  board they share. A manager and its agents read the two;
- **a row that says no manager is everyone's**: shown to all, and waking all it would have woken
  alone. An older release writes such rows, and a wake too many is better than one lost;
- news on a manager's own board wakes it as news always woke the one manager. News on the
  project board wakes whom it names, or all of them (:data:`EVERY_MANAGER`), and nobody else.

The one place an event is given its board is :func:`owner_of_event`. An agent's and a task's is
said by who starts or adds it, else by the store's triggers (``core.store``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final, NamedTuple

from aisquare.core.store import ContextStore, store_session
from aisquare.models import (
    PROJECT_BOARD,
    FleetAgent,
    ManagerBoard,
    ProjectInfo,
    TaskStatus,
    TeamEvent,
    TeamTask,
)

_log = logging.getLogger(__name__)

__all__ = [
    "EVERY_MANAGER",
    "PROJECT_BOARD",
    "Address",
    "Seat",
    "at_work",
    "boards",
    "concerns",
    "for_one",
    "for_some",
    "for_these",
    "name_of",
    "names_a_manager",
    "no_ones",
    "owner_of_event",
    "reads",
    "seat_of",
    "settle",
    "several",
]

MANAGER: Final = "manager"
"""The manager role, and the name of a project's first manager."""

EVERY_MANAGER: Final = "managers"
"""Whom a post for every manager of the project is addressed to."""

_EVERY_SPELLING: Final = frozenset({EVERY_MANAGER, "all managers", "all-managers"})

FOR_META: Final = "managers"
"""The ``meta`` key of a post to :data:`EVERY_MANAGER` that is for some of them alone: their
names (a line that is no one manager's, which an idle one is not woken for)."""

_IN_HAND: Final[frozenset[TaskStatus]] = frozenset({"doing", "review"})
"""A task someone is working on or checking."""

_OPEN: Final[frozenset[TaskStatus]] = frozenset({"todo", "doing", "review", "blocked"})

_NOTES: Final = frozenset({"note", "decision", "question", "result"})


def _word(to_role: str | None) -> str:
    return (to_role or "").strip().lower()


def to_every_manager(to_role: str | None) -> bool:
    """Whether a post is addressed to all the managers of its project."""
    return _word(to_role) in _EVERY_SPELLING


def for_these(names: Iterable[str]) -> dict[str, object]:
    """The ``meta`` of a post to :data:`EVERY_MANAGER` that wakes only ``names``."""
    return {FOR_META: sorted(names)}


def at_work(store: ContextStore, project_id: str) -> list[str]:
    """The project's managers that have work: a live agent of their own, or a task being done or
    checked on their board. All of them when none has, so a line for them is lost on nobody."""
    opened = store.manager_boards(project_id)
    live = store.fleet_agents(project_id, live_only=True)
    busy = {row.manager for row in live if not row.is_manager}
    busy |= {
        board.name
        for board in opened
        if store.has_team_task_in(board.board_id, _IN_HAND, managers=(board.name,))
    }
    names = [board.name for board in opened]
    return [name for name in names if name in busy] or names


def for_one(name: str) -> Address:
    """How a line rlx writes for one of several managers is addressed: to its manager, on its
    board."""
    return Address(MANAGER, name)


def no_ones(store: ContextStore, project_id: str) -> Address:
    """How a line rlx writes that is no one manager's is addressed (a routed event, a source of
    the operator's): to ``manager`` in a project with one, as ever; to every manager with work
    (:func:`at_work`), on the project board, in one with several."""
    if len(store.manager_boards(project_id)) < 2:
        return Address(MANAGER)
    return for_some(at_work(store, project_id))


def for_some(names: Iterable[str]) -> Address:
    """How a line for some of several managers is addressed."""
    return Address(EVERY_MANAGER, PROJECT_BOARD, for_these(names))


class Address(NamedTuple):
    """Whom a board line is for: its ``to_role``, whose board it is on, and what its ``meta``
    says of which managers it wakes."""

    to_role: str
    manager: str | None = None
    meta: Mapping[str, object] = {}


def waiting_on(store: ContextStore, task: TeamTask) -> dict[str, list[TeamTask]]:
    """The open tasks on other managers' boards that ``task``, now closed, was needed by, by
    their manager: each is told, as news on its own board alone wakes it."""
    if task.manager is None or not store.board_managers(task.project_id):
        return {}
    found: dict[str, list[TeamTask]] = {}
    for other in store.team_tasks_in(task.project_id, _OPEN):
        if task.id in other.needs and other.manager not in (None, task.manager, PROJECT_BOARD):
            found.setdefault(other.manager or "", []).append(other)
    return found


def settle(store: ContextStore, project_id: str, now: datetime) -> list[str]:
    """Close the board of each of the project's several managers that is done with: a person
    stopped the manager, no agent of its runs or is paused, and no task on it is open. The last
    one stays, so a project is back to one manager with everything on its board. The names
    closed.

    Never by itself: only a stop ends a manager (``stopped``, on rlx's word), and one that
    crashed, or is paused, comes back to its board."""
    from aisquare.services import fleet  # lazy: fleet imports this module

    opened = store.manager_boards(project_id)
    if len(opened) < 2:
        return []
    heads = store.fleet_label_heads(project_id)
    down = {row.label for row in heads if row.is_manager and fleet.stopped_for_good(row)}
    kept = {
        row.manager
        for row in heads
        if row.ended_at is None or (row.paused_at is not None and not fleet.auto_parked(store, row))
    }
    closed: list[str] = []
    for board in opened:
        if board.name not in down or board.name in kept or len(opened) - len(closed) < 2:
            continue
        if store.has_team_task_in(board.board_id, _OPEN, managers=(board.name,)):
            continue
        if store.close_manager_board(project_id, board.name, now):
            closed.append(board.name)
    return closed


def boards(project: ProjectInfo) -> list[ManagerBoard]:
    """The project's open manager boards, in the order they were added; none while the project
    has the one manager it always had."""
    with store_session() as store:
        return store.manager_boards(project.id)


def several(project: ProjectInfo) -> bool:
    """Whether the project has more than one manager now: whether anything says whose a task, an
    agent or an event is."""
    return len(boards(project)) > 1


@dataclass(frozen=True)
class Seat:
    """Where a session sits among its project's managers (:func:`seat_of`)."""

    name: str
    """Its manager's name: its own, for a manager."""
    leads: bool
    """Whether it is that manager, and not one of its agents."""
    others: tuple[str, ...] = ()
    """The project's other managers, by name: none in a project with one."""

    @property
    def reads(self) -> tuple[str, ...] | None:
        """The boards it reads, for the store's ``managers`` filter: its manager's and the
        project's; ``None``, no filter, in a project with one manager."""
        return (self.name, PROJECT_BOARD) if self.others else None

    @property
    def works(self) -> tuple[str, ...] | None:
        """The boards its agents take tasks from: its manager's alone. One on the project board
        waits for a manager to take it."""
        return (self.name,) if self.others else None

    def sees(self, manager: str | None) -> bool:
        """Whether a row of ``manager`` is on a board it reads."""
        return self.reads is None or manager is None or manager in self.reads


def name_of(row: FleetAgent | None) -> str | None:
    """What a manager is called: the name its row carries, else its label. ``None`` for any
    other agent. The two differ only where an older release labelled one of several `manager`."""
    if row is None or not row.is_manager:
        return None
    return row.manager or row.label


def _if_read(read: Callable[[], FleetAgent | None], whose: str | None) -> FleetAgent | None:
    """The fleet row ``read`` finds, or ``None`` and one line in the log where it cannot be read
    (a locked database, a column another release has not): a board, a post and ``task next`` go
    on as for an agent no fleet started, and never stop for it."""
    try:
        return read()
    except Exception as exc:
        _log.warning("the fleet row of session %s was not read: %r", whose, exc)
        return None


def seat_of(
    store: ContextStore, session_id: str | None, *, row: FleetAgent | None = None
) -> Seat | None:
    """The seat of the agent ``session_id`` runs in (``row``, its fleet row, where the caller
    has read it), or ``None``: nothing about managers applies to it. So it is for every agent of
    a project with one manager called ``manager``, for a session no fleet row holds (one started
    by hand reads the whole board, as ever), and for an agent nothing says the manager of."""
    if row is None and session_id is not None:
        row = _if_read(lambda: store.fleet_agent_for_session(session_id), session_id)
    if row is None:
        return None
    name = row.manager or name_of(row)
    if name is None or (row.manager is None and name == MANAGER):
        return None
    names = [board.name for board in store.manager_boards(row.project_id)]
    others = tuple(other for other in names if other != name) if name in names else ()
    if not others and (not row.is_manager or name == MANAGER):
        return None
    return Seat(name, row.is_manager, others)


def names_a_manager(store: ContextStore, board_id: str, to_role: str | None) -> bool:
    """Whether a post on ``board_id`` is addressed to a manager there: to ``manager``, to one of
    several by its name, to all of them, or to a project's one manager that has another name."""
    to = _word(to_role)
    if not to:
        return False
    if to == MANAGER:
        return True
    named = {board.name.lower() for board in store.board_managers(board_id)}
    if to in _EVERY_SPELLING or to in named:
        return bool(named)
    return any(row.label.lower() == to for row in store.fleet_managers(board_id))


def owner_of_event(
    store: ContextStore,
    board_id: str,
    kind: str,
    *,
    session_id: str | None = None,
    task_id: str | None = None,
    to_role: str | None = None,
) -> str | None:
    """Whose board an event goes on, on team board ``board_id``: a manager's name,
    :data:`PROJECT_BOARD`, or ``None`` where every project has one manager, and where nothing
    says whose it is (then it is everyone's).

    In this order: one that names a manager other than its writer's own is on the project board,
    and so is one to all of them; ``manager``, from an agent, is its own; one to an agent is on
    that agent's board; a task's move is on the task's; anything else is on its writer's, and a
    person's on the project board."""
    open_boards = store.board_managers(board_id)
    if not open_boards:
        return None
    row = (
        _if_read(lambda: store.last_fleet_agent_for_session(session_id), session_id)
        if session_id is not None
        else None
    )
    if row is not None:
        open_boards = [board for board in open_boards if board.project_id == row.project_id]
        if not open_boards:
            return None  # another project's agent, on a hub: its project has one manager
    own = row.manager if row is not None else None
    to = _word(to_role)
    if to in _EVERY_SPELLING:
        return PROJECT_BOARD
    # A line rlx wrote with no session (watch's) means "the manager" by `manager`, not the one
    # of that name: with nobody named as its owner it is everyone's.
    if to and (session_id is not None or kind in _NOTES):
        found = _addressee(store, open_boards, row, own, to)
        if found is not None:
            return found
    if task_id is not None and (own is None or kind.startswith("task_")):
        task = store.get_task(task_id)
        if task is not None and task.manager is not None:
            return task.manager
    if own is not None:
        return own
    # No session: a person's note, or a line rlx wrote whose writer did not say whose it is. The
    # first is for the board they all read; the second may be news someone must act on.
    return PROJECT_BOARD if session_id is None and kind in _NOTES else None


def _addressee(
    store: ContextStore,
    open_boards: Sequence[ManagerBoard],
    row: FleetAgent | None,
    own: str | None,
    to: str,
) -> str | None:
    """The board a post to ``to`` goes on, or ``None``: it names no manager and no agent."""
    if to == MANAGER and row is not None and not row.is_manager and own is not None:
        return own
    if own is not None and to == own.lower():
        return own
    if to == MANAGER or any(board.name.lower() == to for board in open_boards):
        return PROJECT_BOARD
    for project_id in dict.fromkeys(board.project_id for board in open_boards):
        agent = store.fleet_agent_by_label(project_id, to, live_only=True)
        if agent is not None and agent.manager is not None:
            return agent.manager
    return None


def reads(store: ContextStore, session_id: str | None) -> tuple[str, ...] | None:
    """The boards the agent of ``session_id`` reads (:attr:`Seat.reads`): ``None`` for all."""
    seat = seat_of(store, session_id)
    return seat.reads if seat is not None else None


def concerns(event: TeamEvent, seat: Seat | None) -> bool | None:
    """Whether ``event``, on a board the manager in ``seat`` reads, is that manager's to act on.
    ``None``: as in a project with one manager, by its kind and whom it names
    (``team.wake_class``); so is all that is on its own board or says no manager. On the project
    board: ``True`` when it names the manager, or all of them, else ``False``."""
    if seat is None:
        return None
    to = _word(event.to_role)
    if event.manager is None or event.manager == seat.name or not seat.others:
        return True if to == seat.name.lower() else None
    if event.manager != PROJECT_BOARD:
        return False
    if to in _EVERY_SPELLING:
        only = event.meta.get(FOR_META) if event.meta is not None else None
        return seat.name in only if isinstance(only, list) else True
    if to == MANAGER and MANAGER not in (seat.name, *seat.others):
        return True  # no manager has that name now: whoever is there reads it
    return to == seat.name.lower()
