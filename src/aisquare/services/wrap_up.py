"""Wrap up (MM1; MM0, 10): one of a project's several managers finishes what it has, and quits.

Managers never stop by themselves. A person tells one to wrap up (``rlx fleet wrap-up docs``,
Stop in the app, or in so many words to the manager, which then runs the command): it is woken
with what that means, and says it is wrapping up (``ManagerBoard.wrapping_since``) until it has
or a person takes it back. It finishes, hands on or drops what is on its board and lets its
agents finish. Then rlx stops what is left of its agents, quits it and closes its board
(``managers.settle``).

**The end is rlx's to see, not the manager's to say**: a last command it must remember is one it
forgets, and it would stand there for good. It has finished (:func:`left` is ``None``) when all
of these hold:

- no task on its board is open, and no agent of its holds one anywhere;
- each of its running agents waits at its prompt, with nothing of its own running, and none is
  one a person paused;
- a turn of its own has ended since it was told, and not on a question: that one is a person's
  to answer;
- it waits at its prompt, and nothing on its boards that wakes it is unread;
- its input box is empty, nobody types in it, and nothing of its own runs.

So a manager that still has something to do keeps a task open for it.

Asked by its Stop (:func:`arm`), in a worker of its own (:func:`check`), as a quiet compaction
is; and by the net under the wakes (``fleet.tend_managers``: :func:`due`), for what no Stop of
its follows: an agent paused then stopped by its person, a worker that was cut off.

One line stays for the person (:data:`KIND`, on the project board; :func:`ended`): what it
finished, and that its conversation can be read. It wakes nobody and asks for nothing.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Final, NamedTuple

from aisquare.core import program as prog
from aisquare.core import selfcli
from aisquare.core.store import ContextStore, store_session
from aisquare.models import PROJECT_BOARD, FleetAgent, ManagerBoard, ProjectInfo, TeamEvent
from aisquare.services import autostop, managers
from aisquare.services import team as team_service

KIND: Final = "wrapped_up"
"""The board line of a manager that has wrapped up. Its ``meta``: ``manager``, its name;
``session``, its conversation's id; ``finished``, how many tasks of its board are done, and
``tasks``, the newest of them by number and title."""

_TASKS_KEPT = 20
"""How many of the tasks it finished that line's ``meta`` names."""

ACTOR: Final = "wrap-up"
"""Who stops a manager that has wrapped up, and its agents, on their ``agent_exited``."""

_SETTLE = 5.0
"""How long after its Stop a manager is first looked at, in seconds: its prompt draws itself."""
_AGAIN = 15.0
"""How long between a worker's looks while only its screen is in the way (a draft, someone
typing): what else holds it ends in a turn of its own, whose Stop starts another worker."""
_LOOKS = 8
"""How many times a worker looks before it leaves the rest to the net."""
_TRY_EVERY = timedelta(minutes=1)
"""How often the net starts a worker for one manager."""

_sleep: Callable[[float], None] = time.sleep


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _turn_key(session_id: str) -> str:
    """The ``team_meta`` key of how ``session_id``'s last turn since it was told to wrap up
    ended: ``over``, or ``question``. None written: none has."""
    return f"wrap-up:{session_id}"


def _tried_key(session_id: str) -> str:
    return f"wrap-up-tried:{session_id}"


# --- what it is told -----------------------------------------------------------------------


def what_it_means(name: str, session_id: str | None = None) -> str:
    """What a manager told to wrap up does, as its note and its start pack say it."""
    rlx = prog.word()
    who = f" --as {team_service.short_id(session_id)}" if session_id else ""
    return (
        "take on nothing new. Finish each open task on your board, or drop one nobody needs any "
        f"more and say why (`{rlx} task list`, `{rlx} task drop <number>{who}`); one that is "
        f"another manager's to do goes to the project board (`{rlx} task move <number> --to "
        "project`), and you tell that manager. Let your agents finish. Write down what the "
        "others need to know. When no task on your board is open, no agent of yours is working "
        "and your turn is over, rlx stops your agents, closes your board and quits you: while "
        "something is left to do, keep a task open for it. What only a person can settle, ask, "
        "and end your turn with the question"
    )


def start_pack_lines(board: ManagerBoard | None, session_id: str) -> list[str]:
    """What a manager that is wrapping up is told at each start of its session."""
    if board is None or board.wrapping_since is None:
        return []
    since = board.wrapping_since.astimezone().strftime("%Y-%m-%d %H:%M")
    return [f"A person told you to wrap up ({since}): {what_it_means(board.name, session_id)}."]


# --- whether it has -------------------------------------------------------------------------


def _wrapping(store: ContextStore, row: FleetAgent | None) -> ManagerBoard | None:
    """The board of the manager ``row`` runs, where it is wrapping up."""
    name = managers.name_of(row)
    if row is None or name is None or row.ended_at is not None:
        return None
    boards = store.manager_boards(row.project_id)
    return next((b for b in boards if b.name == name and b.wrapping_since is not None), None)


def _its_agents(store: ContextStore, board: ManagerBoard) -> tuple[list[FleetAgent], list[str]]:
    """The agents of ``board``'s manager: those running or that auto-stop parked, which end with
    it, and the labels of those a person paused, which do not."""
    from aisquare.services import fleet

    ends: list[FleetAgent] = []
    paused: list[str] = []
    for row in store.fleet_label_heads(board.project_id):
        if row.is_manager or row.manager != board.name:
            continue
        if row.ended_at is None or fleet.auto_parked(store, row) is not None:
            ends.append(row)
        elif row.paused_at is not None:
            paused.append(row.label)
    return ends, paused


def left(store: ContextStore, row: FleetAgent, board: ManagerBoard) -> str | None:
    """What ``board``'s manager, which ``row`` runs, still has to do or wait for, by the board
    alone; ``None`` when it has finished. Its screen and its agents' are asked after
    (:func:`_on_screen`)."""
    if managers.has_open_task(store, board):
        return "a task on its board is open"
    ends, paused = _its_agents(store, board)
    if paused:
        return f"{paused[0]} is paused"
    for agent in ends:
        if agent.session_id is not None and any(
            task.claimed_by == agent.session_id
            for task in store.team_tasks_in(board.board_id, managers.OPEN)
        ):
            return f"{agent.label} holds a task"
    me = store.get_session(row.session_id) if row.session_id else None
    if me is None or me.ended_at is not None:
        return "it has no session"
    turn = store.get_meta(_turn_key(me.id))
    if turn is None:
        return "no turn of its has ended since it was told"
    if turn != "over":
        return "its turn ended on a question"
    if me.state != "waiting":
        return f"it reads {me.state}"
    pending = team_service.pending_wake(store, me)
    if pending.now is not None or pending.held:
        return "there is news for it"
    return None


def _on_screen(row: FleetAgent, agents: Sequence[FleetAgent]) -> tuple[str, bool] | None:
    """What the screens of the manager ``row`` and of its running ``agents`` hold it for, and
    whether that may pass with no turn of its own (a draft); ``None`` for nothing."""
    from aisquare.core.tmux import TmuxError
    from aisquare.services import fleet

    listing = autostop.Listing()
    for agent in (*agents, row):
        if agent.ended_at is not None:
            continue  # parked: no screen
        state = fleet.status_of(agent).state
        if state != "waiting":
            return f"{agent.label} reads {state}", agent.id == row.id
        try:
            lines: list[str] = fleet.server_of(agent).capture(agent.pane_id).lines
        except (TmuxError, OSError) as exc:
            return f"tmux would not show {agent.label} ({exc})", True
        why = autostop.pane_refusal(agent, lines) or autostop.running_refusal(agent, lines, listing)
        if why is not None:
            return f"{agent.label}: {why}", True
    return None


# --- when it is asked ------------------------------------------------------------------------


def arm(
    session_id: str, *, last_message: str | None, detach: Callable[[list[str]], None]
) -> str | None:
    """From the Stop hook: for a manager that is wrapping up, note how its turn ended, and start
    the worker when nothing on the board is left. Why not, or ``None`` when it was started."""
    with store_session() as store:
        row = store.fleet_agent_for_session(session_id)
        board = _wrapping(store, row)
        if row is None or board is None:
            return "it is not wrapping up"
        asked = (last_message or "").rstrip().endswith("?")
        store.set_meta(_turn_key(session_id), "question" if asked else "over")
        why = left(store, row, board)
        if why is not None:
            return why
        store.set_meta(_tried_key(session_id), _now().isoformat())
    detach(worker(session_id))
    return None


def worker(session_id: str) -> list[str]:
    """The command of the worker that looks whether ``session_id`` has finished."""
    return selfcli.argv_for(["--quiet", "hook", "wrap-up", session_id])


def due(store: ContextStore, project_id: str) -> list[str]:
    """The sessions of the project's managers that have finished and that no worker looked at
    within :data:`_TRY_EVERY`, each marked as looked at now: the net's (``tend_managers``)."""
    found: list[str] = []
    for row in store.fleet_agents(project_id, live_only=True):
        board = _wrapping(store, row) if row.is_manager else None
        if board is None or row.session_id is None or left(store, row, board) is not None:
            continue
        tried = store.get_meta(_tried_key(row.session_id))
        with suppress(ValueError):
            if tried is not None and _now() - datetime.fromisoformat(tried) < _TRY_EVERY:
                continue
        store.set_meta(_tried_key(row.session_id), _now().isoformat())
        found.append(row.session_id)
    return found


def check(session_id: str) -> str:
    """The worker (``rlx hook wrap-up``): look whether the manager has finished, and end it.
    What happened, for the caller's log."""
    said = "it was not looked at"
    for look in range(_LOOKS):
        _sleep(_SETTLE if look == 0 else _AGAIN)
        with store_session() as store:
            row = store.fleet_agent_for_session(session_id)
            board = _wrapping(store, row)
            if row is None or board is None:
                return "it is not wrapping up"
            why = left(store, row, board)
            if why is not None:
                return f"kept: {why}"
            agents, _ = _its_agents(store, board)
            project = store.get_project(row.project_id)
        if project is None:
            return "kept: its project is not registered"
        held = _on_screen(row, agents)
        if held is None:
            return _end_it(project, row, board, agents)
        said, passes = f"kept: {held[0]}", held[1]
        if not passes:
            return said
    return said


def _end_it(
    project: ProjectInfo, row: FleetAgent, board: ManagerBoard, agents: Sequence[FleetAgent]
) -> str:
    """Stop what is left of the manager's agents, then the manager, whose exit closes its board
    (``fleet._emit_exit``), and say so on the project board. One that would not stop keeps it: it
    is looked at again."""
    from aisquare.services import fleet

    for agent in (*agents, row):
        try:
            fleet.stop(
                project,
                agent.label,
                agent_id=agent.id,
                actor=ACTOR,
                reason=f"{board.name} has wrapped up",
                nudge=False,
            )
        except fleet.NoSuchAgent:
            if agent.id == row.id:
                return "kept: it was stopped meanwhile"
        except fleet.FleetError as exc:
            return f"kept: {agent.label} was not stopped ({exc})"
    with suppress(Exception), store_session() as store:  # the courtesy: it has ended
        store.set_manager_wrapping(project.id, board.name, None)
        _say_it_ended(store, project.id, row, board)
    return "wrapped up"


def _say_it_ended(
    store: ContextStore, project_id: str, row: FleetAgent, board: ManagerBoard
) -> None:
    done = [
        task
        for task in store.team_tasks_in(board.board_id, {"done"})
        if task.manager in (board.name, None)
    ]
    done.sort(key=lambda task: task.updated_at, reverse=True)
    last = f", the last #{done[0].number} {done[0].title}" if done else ""
    count = f"{len(done)} task{'' if len(done) == 1 else 's'}" if done else "no task"
    others = any(one.name != board.name for one in store.manager_boards(project_id))
    team_service._emit(
        store,
        board.board_id,
        KIND,
        f"{board.name} has wrapped up. It finished {count}{last}. Its conversation is kept, "
        "to read.",
        session_id=row.session_id,
        meta={
            "manager": board.name,
            "session": row.session_id,
            "finished": len(done),
            "tasks": [{"number": one.number, "title": one.title} for one in done[:_TASKS_KEPT]],
        },
        manager=PROJECT_BOARD if others else None,
    )


class Ended(NamedTuple):
    """A manager that has wrapped up, as the line that stays for its person says it."""

    name: str
    at: datetime
    finished: int
    """How many tasks it finished."""
    tasks: tuple[tuple[int | None, str], ...]
    """The newest of them, by number and title."""
    session_id: str | None
    """Its conversation (``services.conversation.read_conversation``)."""
    seq: int
    """The board line's number, by which a screen knows one a person has put away."""


def ended(project: ProjectInfo) -> list[Ended]:
    """The project's managers that have wrapped up, the newest first; not one a person started
    again since. Also where one manager is left, or none."""
    with store_session() as store:
        boards = {one.name: one for one in store.manager_boards(project.id, open_only=False)}
        started = {
            row.label: row.created_at
            for row in store.fleet_label_heads(project.id)
            if row.is_manager
        }
        found: dict[str, Ended] = {}
        for board_id in {one.board_id for one in boards.values()}:
            for event in store.filtered_events(board_id, kind=KIND, limit=_TASKS_KEPT):
                meta = event.meta or {}
                name = str(meta.get("manager") or "")
                newer = name in found and found[name].seq > event.seq
                if (
                    name not in boards
                    or newer
                    or started.get(name, event.created_at) > (event.created_at)
                ):
                    continue
                found[name] = _as_ended(event, name)
    return sorted(found.values(), key=lambda one: one.seq, reverse=True)


def _as_ended(event: TeamEvent, name: str) -> Ended:
    meta = event.meta or {}
    listed, count, session = meta.get("tasks"), meta.get("finished"), meta.get("session")
    tasks = [one for one in listed if isinstance(one, dict)] if isinstance(listed, list) else []
    return Ended(
        name,
        event.created_at,
        count if isinstance(count, int) else len(tasks),
        tuple((one.get("number"), str(one.get("title") or "")) for one in tasks),
        session if isinstance(session, str) else None,
        event.seq,
    )


def begin(store: ContextStore, board: ManagerBoard, session_id: str | None) -> bool:
    """Record that ``board``'s manager wraps up from now on: ``False`` when it did already."""
    begun = store.set_manager_wrapping(board.project_id, board.name, _now())
    if begun and session_id is not None:
        store.delete_meta(_turn_key(session_id))
        store.delete_meta(_tried_key(session_id))
    return begun
