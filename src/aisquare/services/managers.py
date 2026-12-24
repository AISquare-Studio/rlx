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

from aisquare.core import harness, orchestrator, prompt_origin
from aisquare.core import program as prog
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
    "OPEN",
    "PROJECT_BOARD",
    "Address",
    "NotYours",
    "Part",
    "Seat",
    "acting",
    "asked_by_a_person",
    "at_work",
    "boards",
    "concerns",
    "for_one",
    "for_some",
    "for_these",
    "has_open_task",
    "name_of",
    "name_refusal",
    "names_a_manager",
    "no_ones",
    "open_tasks",
    "open_tasks_in",
    "owner_of_event",
    "part_of",
    "reads",
    "refuse_agent",
    "refuse_note",
    "refuse_task",
    "refuse_whole_project",
    "seat_of",
    "settle",
    "several",
    "split_link",
    "view",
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

OPEN: Final[frozenset[TaskStatus]] = frozenset({"todo", "doing", "review", "blocked"})
"""Every task that is not closed."""

_NOTES: Final = frozenset({"note", "decision", "question", "result"})


_NOT_A_NAME: Final = frozenset(
    {"all", "captain", "cli", "manager", "managers", "none", "owner", "parent", "person"}
    | {"project", "rlx", "team", "user"}
)
"""What a new manager is not called: each means something else where a manager is named."""

WORK_LENGTH: Final = 80
"""The longest one-line account of a manager's part (``ManagerBoard.work``)."""


class NotYours(RuntimeError):
    """An agent of one of several managers asked to change what is another's: its agents and its
    tasks are its own (MM0, D). The message says whose it is and how to ask. A person's command
    is never refused so."""


class Part(NamedTuple):
    """What a person gives a manager they add to do."""

    work: str
    """In one line, as every list of managers shows it."""
    brief: str
    """The whole of it, as the manager is told it."""
    split_from: str | None = None
    """The manager it is split off, by name: it is told what its brief leaves out by a link to
    that one's conversation, and that one is told what is no longer its."""
    waits: bool = False
    """Nobody has written what it needs to know: the manager it is split off is asked to."""


def part_of(work: str, brief: str | None = None, split_from: str | None = None) -> Part | None:
    """The :class:`Part` a person gives a manager they add: ``work``, whose first line,
    shortened, is the one line shown, and ``brief``, what else it needs to know. ``None`` for
    ``work`` with no word in it. Split off ``split_from`` with nothing said but that one line,
    it waits for that manager to tell it the rest."""
    lines = [line.strip(" \t#*-") for line in work.splitlines()]
    said = [line for line in lines if line]
    if not said:
        return None
    first = said[0]
    shown = first if len(first) <= WORK_LENGTH else first[: WORK_LENGTH - 1].rstrip() + "…"
    more = (brief or "").strip()
    return Part(
        shown,
        f"{work.strip()}\n\n{more}" if more else work.strip(),
        split_from,
        waits=split_from is not None and not more and len(said) == 1,
    )


def split_link(project: ProjectInfo, board: ManagerBoard) -> str | None:
    """How the manager of ``board`` reads the conversation it was split off, as it was then
    (MM0, 9); ``None`` where it was split off none, or none was on record."""
    if board.split_from is None or board.split_session is None:
        return None
    from aisquare.services import project as project_service  # lazy: both import this module
    from aisquare.services import team

    until = ("--before", str(board.split_end)) if board.split_end is not None else ()
    command = project_service.fleet_command(
        "conversation", project, team.short_id(board.split_session), *until
    )
    return (
        f"{board.split_from}'s conversation up to the split, for what your part does not say: "
        f"`{command}`. It is long, and each page says how to read the one before it: read only "
        "what you need"
    )


def name_refusal(name: str) -> str | None:
    """Why no manager may be added under ``name``, a label already, or ``None``."""
    if name in _NOT_A_NAME or name in harness.ROLE_PROFILES:
        return f"{name!r} means something else to rlx: name the manager for its work"
    return None


def acting(store: ContextStore, session_id: str | None = None) -> FleetAgent | None:
    """The fleet agent a command is run by: the one whose window it runs in, else the one
    ``session_id`` (``--as``) ran as. ``None``: a person's, or an agent's no fleet started."""
    own = orchestrator.env_fleet_agent()
    row = store.get_fleet_agent(own) if own is not None else None
    if row is None and session_id is not None:
        row = store.last_fleet_agent_for_session(session_id)
    return row


def asked_by_a_person(store: ContextStore, session_id: str | None = None) -> bool:
    """Whether a person asked for what this command does, which only a person decides (MM0, 8):
    they run it themselves, or a manager runs it in a turn a person's own message started, as
    its turn was recorded (``core.prompt_origin``). Never so in a turn a wake, another agent's
    message or rlx started, for any other agent, or where no turn is recorded."""
    row = acting(store, session_id)
    if row is None:
        return session_id is None and prompt_origin.origin_sender() == prompt_origin.HUMAN
    if not row.is_manager or row.session_id is None:
        return False
    turns = store.turn_metrics(session_id=row.session_id, limit=1)
    if not turns or turns[0].ended_at is not None or not turns[0].origin:
        return False
    by, _ = prompt_origin.split_origin(prompt_origin.authored(turns[0].origin))
    return by == prompt_origin.HUMAN


def _refusal(row: FleetAgent, owner: str, what: str) -> NotYours:
    """``row`` is not ``owner``'s, and ``what`` is."""
    return NotYours(
        f"{what} is {owner}'s, and {who(row)}: a manager and its agents "
        f"change only their own — ask {owner}"
        + prog.shell_advice(f': `{prog.word()} note "…" --to {owner}`')
    )


def _others(row: FleetAgent | None, owner: str | None) -> str | None:
    """``owner`` where it is another manager than the acting ``row``'s own."""
    if row is None or row.manager is None or owner in (None, PROJECT_BOARD, row.manager):
        return None
    return owner


def who(row: FleetAgent) -> str:
    """The agent that asks, as a refusal says it: ``you are docs``, or ``coder-2 is docs's``."""
    return f"you are {row.label}" if row.is_manager else f"{row.label} is {row.manager}'s"


def refuse_agent(
    store: ContextStore, project_id: str, label: str, session_id: str | None = None
) -> None:
    """Refuse (:class:`NotYours`) a command of one manager, or of its agent, on the agent
    ``label`` of another of the project's several managers."""
    row = acting(store, session_id)
    if row is None or row.manager is None or row.project_id != project_id:
        return
    if len(store.manager_boards(project_id)) < 2:
        return
    agent = store.fleet_agent_by_label(project_id, label, live_only=False)
    owner = _others(row, agent.manager if agent is not None else None)
    if owner is not None:
        raise _refusal(row, owner, f"the manager {label}" if label == owner else label)


def refuse_whole_project(
    store: ContextStore,
    project_ids: Iterable[str] | None,
    doing: str,
    session_id: str | None = None,
) -> None:
    """Refuse (:class:`NotYours`) what one of several managers, or its agent, would do to every
    agent of its project (``project_ids``; ``None`` for every project), the others' too."""
    row = acting(store, session_id)
    if row is None or row.manager is None:
        return
    if project_ids is not None and row.project_id not in set(project_ids):
        return
    others = [one.name for one in store.manager_boards(row.project_id) if one.name != row.manager]
    if others:
        raise NotYours(
            f"{doing} the whole project is a person's to do: it has other managers "
            f"({', '.join(others)}), and {who(row)} — name each agent of "
            f"{row.manager}'s instead"
        )


def refuse_task(store: ContextStore, task: TeamTask, session_id: str | None) -> None:
    """Refuse (:class:`NotYours`) a change to ``task`` by another manager than its own, or by
    another's agent. Whoever holds its claim may always go on with it."""
    if task.manager in (None, PROJECT_BOARD):
        return
    row = acting(store, session_id)
    owner = _others(row, task.manager)
    if row is None or owner is None or not store.board_managers(task.project_id):
        return
    if task.claimed_by is not None and task.claimed_by in (session_id, row.session_id):
        return
    raise _refusal(row, owner, f"task #{task.number}" if task.number else f"task {task.id}")


def refuse_note(
    store: ContextStore, board_id: str, to_role: str | None, session_id: str | None
) -> None:
    """Refuse (:class:`NotYours`) a post by one manager, or its agent, to the agent of another:
    it is asked of its manager. A post to a manager is how they talk."""
    to = _word(to_role)
    if not to or not store.board_managers(board_id):
        return
    row = acting(store, session_id)
    if row is None:
        return
    agent = store.fleet_agent_by_label(row.project_id, to, live_only=True)
    if agent is None or agent.is_manager:
        return
    owner = _others(row, agent.manager)
    if owner is not None:
        raise _refusal(row, owner, to)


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
    for other in store.team_tasks_in(task.project_id, OPEN):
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
        if has_open_task(store, board):
            continue
        if store.close_manager_board(project_id, board.name, now):
            closed.append(board.name)
    return closed


def has_open_task(store: ContextStore, board: ManagerBoard) -> bool:
    """Whether a task on ``board`` is open."""
    return store.has_team_task_in(board.board_id, OPEN, managers=(board.name,))


def open_tasks_in(store: ContextStore, project_id: str) -> dict[str, int]:
    """:func:`open_tasks`, through a store the caller holds open."""
    opened = store.manager_boards(project_id)
    if not opened:
        return {}
    found = {board.name: 0 for board in opened} | {PROJECT_BOARD: 0}
    for task in store.team_tasks_in(opened[0].board_id, OPEN):
        if task.manager in found:
            found[task.manager] += 1
    return found


def open_tasks(project: ProjectInfo) -> dict[str, int]:
    """How many open tasks (:data:`OPEN`) each of the project's managers has on its board, by its
    name, and the board they share (:data:`PROJECT_BOARD`) has; empty in a project with one
    manager."""
    with store_session() as store:
        return open_tasks_in(store, project.id)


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


WHOLE_PROJECT: Final = "all"
"""What ``--manager`` takes for every manager's board at once."""


def view(
    store: ContextStore, board_id: str, named: str | None, session_id: str | None = None
) -> tuple[str, ...] | None:
    """The boards a command that prints team board ``board_id`` shows, for the store's
    ``managers`` filter: the one ``named`` (``--manager``: a manager, open or closed, or
    ``project``); with none named, those the agent running it reads, and all for a person
    (``None``), as for :data:`WHOLE_PROJECT`. ``ValueError`` for a name no manager has."""
    if named is None:
        return reads(store, session_id) if (session_id := _reader(store, session_id)) else None
    if named == WHOLE_PROJECT:
        return None
    if named in ("project", PROJECT_BOARD):
        return (PROJECT_BOARD,)
    known = store.manager_names(board_id)
    if named not in (known or [MANAGER]):
        has = ", ".join(known) or MANAGER
        raise ValueError(f"no manager here is called {named!r}: there is {has}")
    return (named,) if known else None


def _reader(store: ContextStore, session_id: str | None) -> str | None:
    """The session of the agent a command prints for, or ``None`` for a person."""
    row = _if_read(lambda: acting(store, session_id), session_id)
    return row.session_id if row is not None else session_id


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
