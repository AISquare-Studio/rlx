"""Wrap up (MM1; MM0, 10): one of a project's several managers finishes what it has, and quits.

Managers never stop by themselves. A person tells one to wrap up (``rlx fleet wrap-up docs``,
Stop in the app, or in so many words to the manager, which then runs the command): it is woken
with what that means, and says it is wrapping up (``ManagerBoard.wrapping_since``) until it has
or a person takes it back. It finishes, hands on or drops what is on its board and lets its
agents finish. Then rlx stops what is left of its agents, quits it and closes its board
(``managers.settle``).

**The end is rlx's to see, not the manager's to say**: a last command it must remember is one it
forgets, and it would stand there for good. **In any doubt it is not ended**: it waits, and its
line in every list says for what (:func:`waits_for`). It has finished when all of these hold:

- no task on its board is open, and no agent of its holds one anywhere;
- each of its running agents waits at its prompt with its last turn over: not one that failed,
  that a person interrupted, that has not begun or that ended on a question nobody has answered
  (:func:`_was_told`); nothing of its own runs; and none is one a person paused;
- a turn of its own has ended since it was told and since its last prompt, and did not fail;
- no question of its is open: one to its person until they write to it (:func:`_was_answered`),
  one to another manager until that one answers, or one that manager asked it meanwhile
  (:func:`_asked_another`). A last message nobody could read counts as a question. **Only what a
  person wrote is their answer**: never rlx's own lines and notes, whoever ran the command they
  come of (``core.prompt_origin.persons_words``). It is the manager's question, not its
  conversation's: one started fresh is told of it (:func:`start_pack_lines`);
- it waits at its prompt, and nothing on its boards that wakes it is unread;
- its input box is empty, nobody types in it, and nothing of its own runs.

So a manager that still has something to do keeps a task open for it.

Asked by its Stop (:func:`arm`), in a worker of its own (:func:`check`), as a quiet compaction
is; and by the net under the wakes (``fleet.tend_managers``: :func:`due`), for what no Stop of
its follows: an agent paused then stopped by its person, a worker that was cut off. One worker
at a time (:func:`_lease`).

**Asked again at every step of the end** (:func:`_end_it`): before each agent is stopped, and
all of it before the manager is. Its person can have it carry on until then: the last question
and the word that it quits are one transaction (:data:`_QUITS`), so they either keep it or are
told that it came too late (``fleet.carry_on``).

One line stays for the person (:data:`KIND`, on the project board; :func:`ended`): what it
finished, and that its conversation can be read. It wakes nobody and asks for nothing.
"""

from __future__ import annotations

import json
import re
import stat
import time
import uuid
from collections.abc import Callable, Collection, Sequence
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final, NamedTuple

from aisquare.core import program as prog
from aisquare.core import selfcli
from aisquare.core.agent_adapters import recorded_adapter
from aisquare.core.agent_adapters.transcripts import TAIL_BUDGET, TranscriptTail
from aisquare.core.store import STOP_NOW, WRAP_UP_QUITS, ContextStore, store_session
from aisquare.models import (
    PROJECT_BOARD,
    FleetAgent,
    ManagerBoard,
    ProjectInfo,
    TeamEvent,
    TeamTask,
)
from aisquare.services import autostop, managers
from aisquare.services import project as project_service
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
_TURN_ENDS = 12
"""How many times, :data:`_SETTLE` apart, a manager that stops itself is looked at for the end of
its turn, before it is stopped in it."""
_TRY_EVERY = timedelta(minutes=1)
"""How long after the last look at a manager the net starts another worker for it. A worker
marks each look, and :data:`_AGAIN` is shorter, so none is started while one looks."""
_LEASE = timedelta(minutes=1)
"""How long a worker that was cut off keeps others away: longer than one look, or one stop."""
_LAST_LINES = 15
"""In how many of the last lines of its message a question to its person is looked for."""
_MOVING = timedelta(seconds=30)
"""How long an agent whose process has ended is left to the stop or the restart that ended it:
longer than either takes. After that, what ended it was cut off."""
_GIVEN_UP = timedelta(minutes=5)
"""How long after rlx began to quit a manager what is left of that is looked for."""
_THREAD = 200
"""How many of a manager's newest posts are read for a question, or an answer."""
_TURNS = 50
"""How many of an agent's newest turns are."""
_STOPS_FOR = timedelta(minutes=5)
"""How long a manager's word that it stops itself is good for: one whose worker was cut off is
ended by the next that is started for it, and never hours later."""

_ASKED_KEPT = 400
"""How many characters of an open question are kept, for the conversation that did not ask it."""

_ASKS: Final = re.compile(r"[?\uff1f\u061f](?![\w/&=%#-])")
"""A question mark that ends a question, not one inside a link."""

_NOT: Final = "it is not wrapping up"

_sleep: Callable[[float], None] = time.sleep


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _turn_key(row: FleetAgent) -> str:
    """The ``team_meta`` key of how ``row``'s last turn ended since its manager was told to wrap
    up (:class:`_Turn`); none written: none has. A manager's by its name, for its question is
    open whatever conversation it goes on in; an agent's by its session."""
    name = managers.name_of(row)
    return f"wrap-up/{row.project_id}/{name}" if name is not None else f"wrap-up:{row.session_id}"


def _tried_key(session_id: str) -> str:
    """When a worker last looked at it."""
    return f"wrap-up-tried:{session_id}"


def _held_key(session_id: str) -> str:
    """What its screen or an agent's held it for at the last look, for :func:`waits_for`."""
    return f"wrap-up-held:{session_id}"


def _lease_key(session_id: str) -> str:
    """The worker that looks at it now, and since when."""
    return f"wrap-up-worker:{session_id}"


def _ends_key(session_id: str) -> str:
    """The agent of its that is being stopped now, by row, and since when."""
    return f"wrap-up-ends:{session_id}"


_QUITS: Final = WRAP_UP_QUITS
_STOPS: Final = STOP_NOW


class _Turn(NamedTuple):
    """How a turn ended of a manager that wraps up, or of an agent of its."""

    how: str
    """``over``; ``question``, one that is open; or ``unread``, where its last message is not
    known (yet)."""
    at: datetime
    session: str
    """The conversation it ended in."""
    asked: str = ""
    """The question, in the words it was asked in."""
    heard: int = 0
    """The newest line of its board that it had been handed as it asked: a note that came after
    it, in that very turn, it reads later, and that one answers."""

    def dumps(self) -> str:
        return f"{self.how} {self.at.isoformat()} {self.heard} {self.session}\n{self.asked}"


def _last_turn(store: ContextStore, row: FleetAgent) -> _Turn | None:
    first, _, asked = (store.get_meta(_turn_key(row)) or "").partition("\n")
    try:
        how, at, heard, session = first.split(" ")
        return _Turn(how, datetime.fromisoformat(at), session, asked, int(heard))
    except ValueError:
        return None


def _is_fresh(raw: str | None, within: timedelta) -> bool:
    """Whether the time ``raw`` ends with is less than ``within`` ago."""
    try:
        return raw is not None and _now() - datetime.fromisoformat(raw.split(" ")[-1]) < within
    except ValueError:
        return False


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
        "something is left to do, keep a task open for it. What only a person can settle, ask "
        "at the end of your turn: you are not quit before they answer. Nor before another "
        "manager answers what you ask it; tell it when you need no answer any more. Answer what "
        "your agents and the other managers ask you: that keeps you too"
    )


def start_pack_lines(store: ContextStore, board: ManagerBoard, session_id: str) -> list[str]:
    """What a manager that is wrapping up is told at each start of its session, and what it has
    asked its person that is open: a new conversation did not ask it, and would never again."""
    if board.wrapping_since is None:
        return []
    since = board.wrapping_since.astimezone().strftime("%Y-%m-%d %H:%M")
    told = [f"A person told you to wrap up ({since}): {what_it_means(board.name, session_id)}."]
    row = store.last_fleet_agent_for_session(session_id)
    turn = _last_turn(store, row) if row is not None else None
    if row is not None and turn is not None and _is_open(store, row, board, turn):
        asked = f": {turn.asked}" if turn.asked else ""
        told.append(
            f"What you asked your person is not answered yet{asked}\nAsk them again at the end of "
            "your turn: you are not quit before they write to you."
        )
    return told


# --- whether it has -------------------------------------------------------------------------


def _wrapping(
    store: ContextStore, row: FleetAgent | None, *, paused: bool = False
) -> ManagerBoard | None:
    """The board of the manager ``row`` runs, where it is wrapping up; with ``paused``, of one
    a person paused too, which takes no turn before it is resumed."""
    name = managers.name_of(row)
    if row is None or name is None:
        return None
    if row.ended_at is not None and not (paused and row.paused_at is not None):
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


class Hold(NamedTuple):
    """Why a manager that wraps up is not ended now."""

    said: str
    """What it waits for, in a few words that follow "waits for"."""
    agent: FleetAgent | None = None
    """The agent it waits for, which holds nothing once its process is gone
    (:func:`_no_process_left`)."""
    passes: bool = False
    """It may pass with no turn of the manager's, or of that agent's, to end it: it is looked at
    again soon."""


def left(
    store: ContextStore,
    row: FleetAgent,
    board: ManagerBoard,
    *,
    but: Collection[str] = (),
    answered: bool = False,
) -> Hold | None:
    """What ``board``'s manager, which ``row`` runs, still waits for, by what the store says;
    ``None`` when it has finished. A person's part comes first: nobody else can end that wait.
    ``but``: its agents, by row, that are not asked about. ``answered``: the dialog that its board
    has it at is over, as its pane shows. Its screen and its agents' are looked at after
    (:func:`_seen_on_screens`)."""
    ends, paused = _its_agents(store, board)
    agents = [agent for agent in ends if agent.id not in but]
    if (not answered and _state_now(store, row) == "attention") or _has_asked(store, row, board):
        return Hold(managers.YOUR_ANSWER)
    for agent in agents:
        if _state_now(store, agent) == "attention":
            return Hold(f"your answer to {agent.label}", agent)
    if paused:
        return Hold(f"{paused[0]}, paused")
    if managers.has_open_task(store, board):
        return Hold(_tasks_left(store, board))
    for agent in agents:
        if agent.session_id is not None:
            for task in store.team_tasks_in(board.board_id, managers.OPEN):
                if task.claimed_by == agent.session_id:
                    return Hold(f"{agent.label} to finish {_task_said(task)}", agent)
        busy = _not_over(store, agent) or _agent_asks(store, agent, board)
        if busy is not None:
            return busy
    own = _its_own(store, row, board)
    return Hold(own) if own is not None else None


def _left_now(store: ContextStore, row: FleetAgent, board: ManagerBoard) -> Hold | None:
    """:func:`left`, and tmux asked of an agent that holds it: one that is gone does not."""
    gone: set[str] = set()
    while True:
        hold = left(store, row, board, but=gone)
        if hold is None or hold.agent is None or not _no_process_left(store, hold.agent):
            return hold
        gone.add(hold.agent.id)


def _no_process_left(store: ContextStore, agent: FleetAgent) -> bool:
    """Whether the process of ``agent``, whose row still runs, is gone, as tmux says: it left by
    itself or was killed, and nothing has looked since (no app, no service), or its stop was cut
    off (:data:`_MOVING`)."""
    from aisquare.services import fleet

    if agent.ended_at is not None:
        return False
    if _in_other_hands(store, agent):
        return False
    return fleet.status_of(agent).state in ("exited", "lost")


def _in_other_hands(store: ContextStore, agent: FleetAgent) -> bool:
    """Whether a stop or a restart has just taken ``agent``, whose process may be gone and whose
    session may be over by now (:data:`_MOVING`)."""
    session = store.get_session(agent.session_id) if agent.session_id else None
    return (
        agent.ended_at is None
        and session is not None
        and session.state == team_service.HANDOVER_STATE
        and _now() - session.last_seen_at < _MOVING
    )


def _state_now(store: ContextStore, agent: FleetAgent) -> str | None:
    """The state its board gives ``agent``, which runs; ``None`` with no session to ask."""
    session = store.get_session(agent.session_id) if agent.session_id else None
    if agent.ended_at is not None or session is None or session.ended_at is not None:
        return None
    return session.state


def _tasks_left(store: ContextStore, board: ManagerBoard) -> str:
    found = [
        task
        for task in store.team_tasks_in(board.board_id, managers.OPEN)
        if task.manager == board.name
    ]
    return _task_said(found[0]) if len(found) == 1 else f"{len(found)} open tasks"


def _task_said(task: TeamTask) -> str:
    return f"#{task.number}" if task.number else "an open task"


def _its_turn_failed(store: ContextStore, row: FleetAgent) -> bool:
    """Whether its last turn failed (``fleet._failed_turns``: an API error, a lost network)."""
    from aisquare.services import fleet

    session = store.get_session(row.session_id) if row.session_id else None
    return session is not None and bool(fleet._failed_turns(store, [row], {session.id: session}))


def _not_over(store: ContextStore, agent: FleetAgent) -> Hold | None:
    """Why the last turn of ``agent``, which runs, is not over; ``None`` when it is, and for
    one that has no session to ask."""
    state, label = _state_now(store, agent), agent.label
    if state == team_service.HANDOVER_STATE or _in_other_hands(store, agent):
        return _on_the_move(agent)
    if state is None:
        return None
    if agent.first_prompt == "pending":
        return Hold(f"{label} to begin", agent)
    if state == "limited":
        return Hold(f"{label}'s usage limit", agent)
    if state != "waiting":  # an Esc leaves it so: it was cut off, and did not finish
        return Hold(f"{label}, interrupted" if _interrupted(agent) else _its_turn(agent), agent)
    return Hold(f"{label}'s failed turn", agent) if _its_turn_failed(store, agent) else None


def _on_the_move(agent: FleetAgent) -> Hold:
    return Hold(f"{agent.label}'s stop or restart", agent, passes=True)


def _its_turn(agent: FleetAgent) -> str:
    return f"{agent.label}'s turn to end"


def _agent_asks(store: ContextStore, agent: FleetAgent, board: ManagerBoard) -> Hold | None:
    """The question that the last turn of ``agent`` ended with, which nobody has answered, or
    whose answer it has not read: also of one that auto-stop has parked since."""
    turn = _last_turn(store, agent)
    if turn is None or turn.how == "over":
        return None
    if turn.how == "unread":
        return Hold(f"{agent.label}'s last message, not read yet", agent, passes=True)
    if _unread_answer(store, agent, board, turn) is not None:
        return Hold(f"{agent.label} to read its answer", agent)
    return Hold(f"an answer to {agent.label}'s question", agent)


def _unread_answer(
    store: ContextStore, agent: FleetAgent, board: ManagerBoard, turn: _Turn
) -> managers.Noted | None:
    """The note that answers what ``agent`` asked in ``turn``, where it has not read it."""
    said = managers.noted(store, board.board_id, agent.label)
    session = store.get_session(agent.session_id) if agent.session_id else None
    if said is None or session is None or session.cursor >= said.seq or turn.heard >= said.seq:
        return None
    return said


def unread_answers(store: ContextStore, project_id: str) -> list[tuple[FleetAgent, datetime]]:
    """The running agents of the project's managers that wrap up which wait on a question that a
    note has answered, unread, and when it was written. A note wakes no agent, and their manager
    waits for them: they are woken for it (``fleet.wake_for_answer``). One that auto-stop parked
    is woken for a note as ever."""
    found = []
    for board in store.manager_boards(project_id):
        if board.wrapping_since is None:
            continue
        for agent in _its_agents(store, board)[0]:
            turn = _last_turn(store, agent)
            if agent.ended_at is None and turn is not None and turn.how == "question":
                said = _unread_answer(store, agent, board, turn)
                if said is not None:
                    found.append((agent, said.at))
    return found


def _has_asked(store: ContextStore, row: FleetAgent, board: ManagerBoard) -> bool:
    """Whether the question that the manager's last turn ended with (:func:`arm`) is open."""
    turn = _last_turn(store, row)
    return turn is not None and _is_open(store, row, board, turn)


def _is_open(store: ContextStore, row: FleetAgent, board: ManagerBoard, turn: _Turn) -> bool:
    """Whether ``turn`` ended on a question its person has not answered."""
    return turn.how == "question" and not _was_answered(store, row, board, turn)


def _was_answered(store: ContextStore, row: FleetAgent, board: ManagerBoard, turn: _Turn) -> bool:
    """Whether the manager ``row`` has heard from a person since it asked in ``turn``: it has read
    their own words at its prompt, or there is a note of theirs for it that it had not been handed
    by then."""
    note = managers.noted(store, board.board_id, board.name)
    return (note is not None and note.seq > turn.heard) or managers.person_wrote_since(
        store, row.session_id, turn.at
    )


def _was_told(store: ContextStore, agent: FleetAgent, board: ManagerBoard, turn: _Turn) -> bool:
    """Whether ``agent`` has its answer to what it asked in ``turn``: since then it has read what a
    person wrote at its prompt, what another agent told it, or a note of a person's or its
    manager's."""
    note = managers.noted(store, board.board_id, agent.label)
    if note is not None and note.seq > turn.heard and not _unread_answer(store, agent, board, turn):
        return True
    return managers.person_wrote_since(store, agent.session_id, turn.at) or managers.told_since(
        store, agent.session_id, turn.at
    )


def _its_own(store: ContextStore, row: FleetAgent, board: ManagerBoard) -> str | None:
    """:func:`left`, of the manager itself: its turn, its questions to others and its news."""
    me = store.get_session(row.session_id) if row.session_id else None
    if me is None or me.ended_at is not None:
        return "its session to start"
    if me.state == "limited":
        return "its usage limit"
    if _its_turn_failed(store, row):
        return "its failed turn"
    if me.state != "waiting" and _interrupted(row):  # nothing ends it but its person
        return f"{row.label}, interrupted"
    turn = _last_turn(store, row)
    if (
        turn is None
        or turn.how == "question"  # answered: the turn that reads the answer has not ended
        or turn.session != me.id  # started again: this conversation has not ended one yet
        or me.state != "waiting"
        or (me.prompted_at is not None and me.prompted_at > turn.at)
    ):
        return "its turn to end"
    asked = _asked_another(store, board)
    if asked is not None:
        return asked
    pending = team_service.pending_wake(store, me)
    if pending.held or (pending.now is not None and not _ended_by_us(pending.now)):
        return "its next turn"  # there is news it has not read
    return None


def _ended_by_us(event: TeamEvent) -> bool:
    """The exit of an agent of its that this end stopped is no news to it."""
    return event.kind == "agent_exited" and event.actor == ACTOR


def asks_something(message: str | None) -> bool:
    """Whether a turn's last ``message`` asks its person something: a question in any of its
    last lines, for a list of answers or a "Tell me which." often follows it. One that is not
    there counts as a question."""
    lines = [line for line in (message or "").splitlines() if line.strip()]
    return not lines or bool(_question_in(message))


def left_a_question(row: FleetAgent) -> bool:
    """Whether ``row``'s agent waits for its person's answer: its last turn ended in words that
    ask something (:func:`asks_something`). One that has not replied yet asks nothing (UM1)."""
    tail = _end_of_talk(row)
    if tail is None:
        return False
    ends = tail.under_own if tail.newest == "own" else tail.newest
    return ends == "assistant_text" and asks_something(tail.last_text)


def _question_in(message: str | None) -> str:
    """The last lines of ``message`` that ask something, in one."""
    lines = [line.strip() for line in (message or "").splitlines() if line.strip()]
    asking = [line for line in lines[-_LAST_LINES:] if _ASKS.search(line)]
    return " ".join(asking)[-_ASKED_KEPT:]


class _Post(NamedTuple):
    """A post from one of a project's managers to another, as one of them, "me", reads it."""

    mine: bool
    other: str
    """The other one's name, or ``managers.EVERY_MANAGER``."""
    asks: bool
    at: datetime
    to_all: bool = False


def _asked_another(store: ContextStore, board: ManagerBoard) -> str | None:
    """Whose answer the manager waits for, or who waits for its own. One whose board is closed
    answers no more. The answer to a question that was asked back is no answer to the first,
    nor does it take that back: both are open until each is answered."""
    others = [one.name for one in store.manager_boards(board.project_id) if one.name != board.name]
    if not others:
        return None
    posts = _posts(store, board, others)
    told = board.wrapping_since or board.added_at
    for name in (*others, managers.EVERY_MANAGER):
        mine, theirs = False, False
        for post in posts:
            if post.other != name and (post.mine or name != managers.EVERY_MANAGER):
                continue  # any of them answers what was asked of all
            if post.mine and post.asks:
                mine = True
            elif post.mine:  # it answers, or takes its own question back
                mine, theirs = mine and theirs, False
            elif not post.asks:
                mine = False
            elif not post.to_all and (mine or post.at >= told):
                theirs = True
        if mine:
            return f"{'a manager' if name == managers.EVERY_MANAGER else name}'s answer"
        if theirs and name != managers.EVERY_MANAGER:
            return f"its answer to {name}"
    return None


def _posts(store: ContextStore, board: ManagerBoard, others: Collection[str]) -> list[_Post]:
    """What ``board``'s manager and the ``others`` have written one another since it was added,
    the oldest first: whatever conversation each was in."""
    found: list[tuple[int, _Post]] = []
    for session_id, name in store.manager_sessions(board.project_id).items():
        if name != board.name and name not in others:
            continue
        for kind in team_service.NOTE_KINDS:
            for event in store.filtered_events(
                board.board_id,
                session_id=session_id,
                kind=kind,
                since_iso=board.added_at.isoformat(),
                limit=_THREAD,
            ):
                to_all = managers.to_every_manager(event.to_role)
                asks = kind == "question" or asks_something(event.text)
                if name == board.name and (to_all or event.to_role in others):
                    to = managers.EVERY_MANAGER if to_all else event.to_role or ""
                    found.append((event.seq, _Post(True, to, asks, event.created_at, to_all)))
                elif name != board.name and (to_all or event.to_role == board.name):
                    found.append((event.seq, _Post(False, name, asks, event.created_at, to_all)))
    return [post for _, post in sorted(found, key=lambda one: one[0])]


class _Seen(NamedTuple):
    """What a look at the screens holds the manager for."""

    hold: Hold
    passes: bool
    """It may pass with no turn of the manager's own (a draft): :attr:`Hold.passes`, of a
    screen."""


def _seen_on_screens(row: FleetAgent, agents: Sequence[FleetAgent]) -> _Seen | None:
    """What the screens of the manager ``row`` and of its running ``agents`` hold it for;
    ``None`` for nothing."""
    from aisquare.core.tmux import TmuxError
    from aisquare.services import fleet

    listing = autostop.Listing()
    for agent in (*agents, row):
        if agent.ended_at is not None:
            continue  # parked: no screen
        own = agent.id == row.id
        status = fleet.status_of(agent)
        if status.state != "waiting":
            hold = _by_state(agent, status.state, own)
            return _Seen(hold, own or hold.passes)
        if _interrupted(agent):
            return _Seen(Hold(f"{agent.label}, interrupted", agent), False)
        try:
            lines: list[str] = fleet.server_of(agent).capture(agent.pane_id).lines
        except (TmuxError, OSError):
            return _Seen(Hold(f"tmux to show {agent.label}", agent), True)
        why = autostop.pane_refusal(agent, lines) or autostop.running_refusal(agent, lines, listing)
        if why is not None and fleet.send_left_wake(agent):  # rlx's own line: it reads it now
            return _Seen(Hold("its turn to end" if own else _its_turn(agent), agent), False)
        if why is not None:
            return _Seen(Hold(f"{agent.label}: {why}", agent), True)
    return None


def _by_state(agent: FleetAgent, state: str, own: bool) -> Hold:
    """What an agent's derived ``state``, not ``waiting``, holds the manager for."""
    if state == "attention":
        return Hold(managers.YOUR_ANSWER if own else f"your answer to {agent.label}", agent)
    if state == "limited":
        return Hold("its usage limit" if own else f"{agent.label}'s usage limit", agent)
    if state == "unknown":
        return Hold(f"tmux to show {agent.label}", agent)
    if state in ("exited", "lost"):  # an agent's is recorded soon: no turn of its ends it
        return Hold("you to start it again") if own else _on_the_move(agent)
    return Hold("its turn to end" if own else _its_turn(agent), agent)


def _end_of_talk(row: FleetAgent) -> TranscriptTail | None:
    """The end of its conversation, as the reader of its agent reads it. Only a regular file is
    opened: a named pipe would wait for a writer."""
    adapter = recorded_adapter(row.agent)
    reader = adapter.transcript_reader if adapter is not None else None
    with store_session() as store:
        session = store.get_session(row.session_id) if row.session_id else None
    if session is None or session.transcript_path is None or reader is None:
        return None
    file = Path(session.transcript_path)
    try:
        facts = file.stat()
        if not stat.S_ISREG(facts.st_mode) or facts.st_size == 0:
            return None
        written = datetime.fromtimestamp(facts.st_mtime, tz=UTC)
        return reader.tail_facts(file, facts.st_size, TAIL_BUDGET, written)
    except OSError:
        return None


def _interrupted(row: FleetAgent) -> bool:
    """Whether a person cut its last turn off (an Esc), as its transcript says."""
    tail = _end_of_talk(row)
    if tail is None:
        return False
    return "interrupted" in (tail.newest, tail.under_own if tail.newest == "own" else None)


def _read_it(row: FleetAgent, since: datetime | None) -> str | None:
    """The last message of the turn that a prompt at ``since`` started, off its transcript;
    ``None`` where that does not show it (yet)."""
    tail = _end_of_talk(row)
    if tail is None or tail.last_text is None or tail.last_text_at is None:
        return None
    ends = tail.under_own if tail.newest == "own" else tail.newest
    if ends != "assistant_text" or (since is not None and tail.last_text_at < since):
        return None
    return tail.last_text


def waits_for(store: ContextStore, row: FleetAgent, *, answered: bool = False) -> str | None:
    """What the manager ``row`` runs waits for before it is ended, as its line says it after
    "waits for": ``""`` where nothing holds it, and ``None`` where it is not wrapping up.
    ``answered`` as :func:`left` has it."""
    board = _wrapping(store, row, paused=True)
    if board is None:
        return None
    if row.ended_at is not None:
        return "you to resume it"
    hold = left(store, row, board, answered=answered)
    return hold.said if hold is not None else _seen_last(store, row) or ""


def _seen_last(store: ContextStore, row: FleetAgent) -> str | None:
    """What the last look at the screens held it for, since its last turn."""
    return store.get_meta(_held_key(row.session_id or ""))


def _keep_the_line(
    store: ContextStore, row: FleetAgent, board: ManagerBoard, hold: Hold | None
) -> None:
    """Keep what the manager waits for on its board (``ManagerBoard.wrapping_waits``)."""
    said = hold.said if hold is not None else _seen_last(store, row)
    if said != board.wrapping_waits:
        store.set_manager_waits(board.project_id, board.name, said)


# --- when it is asked ------------------------------------------------------------------------


def arm(
    session_id: str,
    *,
    last_message: str | None,
    detach: Callable[[list[str]], None],
    ended: bool = True,
    heard: int | None = None,
) -> str | None:
    """From the Stop hook: for a manager that is wrapping up, or an agent of its, note how its
    turn ended; for the manager, start the worker when nothing on the board is left. Why not, or
    ``None`` when it was started. ``ended=False``: news keeps the turn going, and only a question
    in it is noted. ``heard``: how far it had read its board before that news."""
    with store_session() as store:
        row = store.fleet_agent_for_session(session_id)
        board = _wrapping(store, row) if row is None or row.is_manager else _ends_with(store, row)
        if row is None or board is None:
            return _NOT
        now, before = _now(), _last_turn(store, row)
        me = store.get_session(session_id)
    if last_message is None:  # Codex's Stop and Kimi Code's hand on none
        last_message = _read_it(row, me.prompted_at if me is not None else None)
        how = "unread" if last_message is None else None
    else:
        how = None
    how = how or ("question" if asks_something(last_message) else "over")
    asked, at = _question_in(last_message), now
    if heard is None:
        heard = me.cursor if me is not None else 0
    with store_session() as store:
        answered = _was_answered if row.is_manager else _was_told
        if before is not None and before.how != "over" and not answered(store, row, board, before):
            if how != "question":
                at, heard = before.at, before.heard  # nothing new is asked: what came since answers
            how = "question"  # a wake since answers no question
            asked = " ".join(dict.fromkeys(filter(None, (before.asked, asked))))[-_ASKED_KEPT:]
        if not ended and how == "over":
            return "its turn goes on"
        turn = _Turn(how, at, row.session_id or session_id, asked, heard)
        store.set_meta(_turn_key(row), turn.dumps())
        if not row.is_manager:
            return "it is an agent of one that wraps up"
        store.delete_meta(_held_key(session_id))
        if not ended:
            return "its turn goes on"
        hold = _left_now(store, row, board)
        _keep_the_line(store, row, board, hold)
        if hold is not None and not hold.passes:
            return hold.said
        store.set_meta(_tried_key(session_id), now.isoformat())
    detach(worker(session_id))
    return None


def _ends_with(store: ContextStore, agent: FleetAgent) -> ManagerBoard | None:
    """The board of the manager that ``agent`` is one of, where it is wrapping up."""
    boards = store.manager_boards(agent.project_id)
    return next((b for b in boards if b.name == agent.manager and b.wrapping_since), None)


def worker(session_id: str) -> list[str]:
    """The command of the worker that looks whether ``session_id`` has finished."""
    return selfcli.argv_for(["--quiet", "hook", "wrap-up", session_id])


def due(store: ContextStore, project_id: str) -> list[str]:
    """The sessions of the project's managers that have finished and that no worker looked at
    within :data:`_TRY_EVERY`, each marked as looked at now: the net's (``tend_managers``).
    What each of the others waits for is kept on its board; and what is left of an end that was
    cut off is done (:func:`_finish_cut_off`)."""
    found: list[str] = []
    heads = [row for row in store.fleet_label_heads(project_id) if row.is_manager]
    _finish_cut_off(store, project_id, heads)
    for row in heads:
        if row.session_id is None:
            continue
        if row.ended_at is None and _stops_overdue(store, row.session_id):
            found.append(row.session_id)
            continue
        board = _wrapping(store, row, paused=True)
        if board is None:
            continue
        if row.ended_at is not None:
            _keep_the_line(store, row, board, Hold("you to resume it"))
            continue
        for one in (row, *_its_agents(store, board)[0]):
            _read_late(store, one)
        hold = _left_now(store, row, board)
        _keep_the_line(store, row, board, hold)
        if hold is not None or _is_fresh(store.get_meta(_tried_key(row.session_id)), _TRY_EVERY):
            continue
        store.set_meta(_tried_key(row.session_id), _now().isoformat())
        found.append(row.session_id)
    return found


def check(session_id: str) -> str:
    """The worker (``rlx hook wrap-up``): look whether the manager has finished, and end it.
    What happened, for the caller's log."""
    with store_session() as store:
        if _told_to_stop(store, session_id) is not None:
            return _stop_itself(store, session_id)
        token = _lease(store, session_id)
    if token is None:
        return "another worker looks at it"
    try:
        return _looks_at(session_id, token)
    finally:
        with suppress(Exception), store_session() as store:
            held = store.get_meta(_lease_key(session_id))
            if held is not None and held.startswith(token):
                store.delete_meta(_lease_key(session_id), expected=held)


def _lease(store: ContextStore, session_id: str, token: str | None = None) -> str | None:
    """Take the manager for one worker, or with its ``token`` keep it: ``None`` where another
    has it. One that was cut off holds it for :data:`_LEASE`."""
    key = _lease_key(session_id)
    with store.transaction():
        held = store.get_meta(key)
        if token is not None and not (held or "").startswith(token):
            return None
        if token is None and _is_fresh(held, _LEASE):
            return None
        token = token or uuid.uuid4().hex
        store.set_meta(key, f"{token} {_now().isoformat()}")
        store.set_meta(_tried_key(session_id), _now().isoformat())
        return token


class _Kept(Exception):
    """The manager is not ended now. ``passes``: what holds it may pass by itself."""

    def __init__(self, why: str, passes: bool = False) -> None:
        super().__init__(why)
        self.passes = passes


def _looks_at(session_id: str, token: str) -> str:
    said = "it was not looked at"
    for look in range(_LOOKS):
        _sleep(_SETTLE if look == 0 else _AGAIN)
        try:
            return _end_it(session_id, token)
        except _Kept as kept:
            said = str(kept)
            if not kept.passes:
                return said
    return said


def _all_asked_again(session_id: str, token: str) -> tuple[ProjectInfo, FleetAgent, ManagerBoard]:
    """Everything the store says of whether the manager has finished, now; raises
    :class:`_Kept` when it has not. An agent it waits for that is gone is ended first."""
    while True:
        with store_session() as store:
            row = store.fleet_agent_for_session(session_id)
            board = _wrapping(store, row)
            if row is None or board is None:
                raise _Kept(_NOT)
            if _lease(store, session_id, token) is None:
                raise _Kept("another worker looks at it")
            project = store.get_project(row.project_id)
            unread = _read_late(store, row)
            for agent in _its_agents(store, board)[0]:
                _read_late(store, agent)
            hold = left(store, row, board)
            _keep_the_line(store, row, board, hold)
            gone = (
                hold is not None and hold.agent is not None and _no_process_left(store, hold.agent)
            )
        if project is None:
            raise _Kept("kept: its project is not registered")
        if hold is None:
            break
        if not gone or hold.agent is None:
            raise _Kept(f"kept: it waits for {hold.said}", hold.passes)
        _has_ended(project, hold.agent)
    if unread:
        raise _kept_by_a_look(session_id, _Seen(Hold(managers.YOUR_ANSWER), True))  # as if it asked
    return project, row, board


def _read_late(store: ContextStore, row: FleetAgent) -> bool:
    """Read the last message of a turn whose Stop could not (:class:`_Turn`'s ``unread``), now
    that its agent may have written it down, and note how that turn ended. Whether it is still
    unread. One of a conversation that is over is read no more: it may have asked something."""
    turn = _last_turn(store, row)
    if turn is None or turn.how != "unread":
        return False
    if turn.session != row.session_id:
        store.compare_meta(_turn_key(row), turn.dumps(), turn._replace(how="question").dumps())
        return False
    me = store.get_session(turn.session)
    said = _read_it(row, me.prompted_at if me is not None else None)
    if said is None:
        return True
    judged = turn._replace(
        how="question" if asks_something(said) else "over", asked=_question_in(said)
    )
    store.compare_meta(_turn_key(row), turn.dumps(), judged.dumps())
    return False


def _kept_by_a_look(session_id: str, seen: _Seen) -> _Kept:
    """What only a look at the screens found, kept for the manager's line."""
    said = seen.hold.said
    with suppress(Exception), store_session() as store:
        store.set_meta(_held_key(session_id), said)
        row = store.fleet_agent_for_session(session_id)
        board = _wrapping(store, row)
        if row is not None and board is not None:
            _keep_the_line(store, row, board, seen.hold)
    return _Kept(f"kept: it waits for {said}", seen.passes)


def _has_ended(project: ProjectInfo, agent: FleetAgent) -> None:
    """Record that ``agent``, whose process is gone, has ended, as any look at it would: its
    claims go back, and its manager is told of an end that was no clean exit."""
    from aisquare.services import fleet

    try:
        fleet.stop(project, agent.label, agent_id=agent.id, live_only=True, ended_by="died")
    except fleet.NoSuchAgent:
        return  # another look was first
    except fleet.FleetError as exc:
        raise _Kept(f"kept: {agent.label} is gone, and its end was not recorded ({exc})") from exc


def _end_it(session_id: str, token: str) -> str:
    """End the manager, if it has finished: stop what is left of its agents, then itself, whose
    exit closes its board (``fleet._emit_exit``), and say so on the project board. All of it is
    asked first, again before each agent's stop, and again before its own. One that would not
    stop keeps it: it is looked at again."""
    from aisquare.services import fleet

    stopped: set[str] = set()
    while True:
        project, row, board = _all_asked_again(session_id, token)
        with store_session() as store:
            agents, _ = _its_agents(store, board)
            gone = [agent for agent in agents if _no_process_left(store, agent)]
        if gone:
            _has_ended(project, gone[0])
            continue
        seen = _seen_on_screens(row, agents)
        if seen is not None:
            raise _kept_by_a_look(session_id, seen)
        if not agents:
            break
        if agents[0].id in stopped:
            raise _Kept(f"kept: {agents[0].label} was not stopped")
        stopped.add(agents[0].id)
        _stop_one_of_its(project, row, agents[0], session_id)
    with store_session() as store, store.transaction():
        now = _wrapping(store, store.get_fleet_agent(row.id))
        if now is None:
            raise _Kept(_NOT)
        hold = left(store, row, now)
        if hold is not None or _its_agents(store, now)[0]:
            raise _Kept(f"kept: it waits for {hold.said if hold is not None else 'its agents'}")
        store.set_meta(_QUITS + session_id, _now().isoformat())
    try:
        _stop_for_it(project, row, f"{board.name} has wrapped up")
    except BaseException as exc:
        with suppress(Exception), store_session() as store:
            store.delete_meta(_QUITS + session_id)
        if isinstance(exc, fleet.NoSuchAgent):
            return "kept: it was stopped meanwhile"
        raise
    with suppress(Exception), store_session() as store:  # the courtesy: it has ended
        _finish_the_end(store, store.get_fleet_agent(row.id) or row)
    return "wrapped up"


def _stop_one_of_its(
    project: ProjectInfo, row: FleetAgent, agent: FleetAgent, session_id: str
) -> None:
    """Stop ``agent`` of the manager ``row``, unless a person has it carry on: that it is being
    stopped is written down with the last question, so they are told of this one too
    (:func:`stopped_so_far`)."""
    from aisquare.services import fleet

    key = _ends_key(session_id)
    with store_session() as store, store.transaction():
        board = _wrapping(store, store.get_fleet_agent(row.id))
        if board is None:
            raise _Kept(_NOT)
        store.set_meta(key, f"{agent.id} {_now().isoformat()}")
    try:
        with suppress(fleet.NoSuchAgent):  # it ended by itself meanwhile
            _stop_for_it(project, agent, f"{board.name} is wrapping up")
    finally:
        with suppress(Exception), store_session() as store:
            store.delete_meta(key)


def _stop_for_it(project: ProjectInfo, agent: FleetAgent, reason: str) -> None:
    """Stop ``agent``, the manager or one of its; :class:`_Kept` when it would not."""
    from aisquare.services import fleet

    try:
        fleet.stop(
            project,
            agent.label,
            agent_id=agent.id,
            actor=ACTOR,
            reason=reason,
            nudge=False,
        )
    except fleet.NoSuchAgent:
        raise
    except fleet.FleetError as exc:
        raise _Kept(f"kept: {agent.label} was not stopped ({exc})") from exc


def quits(store: ContextStore, session_id: str | None) -> bool:
    """Whether rlx has begun to quit the manager of ``session_id``: it is too late to keep it.
    One whose worker was cut off on the way can be kept again after :data:`_LEASE`."""
    return session_id is not None and _is_fresh(store.get_meta(_QUITS + session_id), _LEASE)


def stopped_by_it(store: ContextStore, row: FleetAgent) -> bool:
    """Whether the end of a wrap-up stopped ``row``, a manager or an agent of one."""
    from aisquare.services import fleet

    if row.session_id is None or row.ended_at is None:
        return False
    said = store.newest_session_event(
        fleet._board_of_row(row), row.session_id, "agent_exited", since=row.ended_at
    )
    return said is not None and _ended_by_us(said)


def stopped_so_far(store: ContextStore, row: FleetAgent, board: ManagerBoard) -> list[str]:
    """The agents of the manager ``row`` that its wrap-up has stopped since it was told, and
    the one it is stopping now, by label."""
    being, _, since = (store.get_meta(_ends_key(row.session_id or "")) or "").partition(" ")
    return [
        one.label
        for one in store.fleet_label_heads(board.project_id)
        if one.manager == board.name
        and not one.is_manager
        and (
            (one.id == being and _is_fresh(since, _LEASE))
            or (
                board.wrapping_since is not None
                and one.ended_at is not None
                and one.ended_at >= board.wrapping_since
                and stopped_by_it(store, one)
            )
        )
    ]


def _finish_cut_off(store: ContextStore, project_id: str, heads: Sequence[FleetAgent]) -> None:
    """Finish the end of each manager of the project that rlx had begun to quit when it was cut
    off, also where one manager is left. The word that it quits goes once nothing can come of
    it: another hand ended the manager, or it runs."""
    for key, began in store.list_meta(_QUITS).items():
        row = store.last_fleet_agent_for_session(key.removeprefix(_QUITS))
        if row is None or row.project_id != project_id:
            continue
        head = next((one for one in heads if one.id == row.id), None)
        if head is not None and head.ended_at is not None and _finish_the_end(store, head):
            continue
        if not _is_fresh(began, _GIVEN_UP):
            store.delete_meta(key, expected=began)


def _finish_the_end(store: ContextStore, row: FleetAgent) -> bool:
    """What follows the exit of the manager ``row`` that has wrapped up, once: the line that
    stays for its person, and what came as it quit. Whether there was anything to do: the
    worker does it, or the net where that was cut off."""
    key = _QUITS + (row.session_id or "")
    began = store.get_meta(key)
    if began is None or not stopped_by_it(store, row):
        return False
    board = next(
        (
            one
            for one in store.manager_boards(row.project_id, open_only=False)
            if one.name == managers.name_of(row)
        ),
        None,
    )
    if board is None or not store.delete_meta(key, expected=began):
        return False
    store.set_manager_wrapping(row.project_id, board.name, None)
    _say_it_ended(store, row.project_id, row, board)
    _pass_on(store, row, board, datetime.fromisoformat(began))
    return True


def _pass_on(store: ContextStore, row: FleetAgent, board: ManagerBoard, began: datetime) -> None:
    """What reached the manager after rlx had begun to quit it (``began``), for the managers
    that are left: a note it did not read, a task put on its board, an agent started for it.
    Nothing vanishes, and nothing keeps the board open with nobody to read it."""
    from aisquare.services import fleet

    project_id, name = row.project_id, board.name
    me = store.get_session(row.session_id) if row.session_id else None
    if me is None or all(one.name == name for one in store.manager_boards(project_id)):
        return
    notes = [
        event.text
        for event in store.filtered_events(
            board.board_id, to_role=name, since_iso=began.isoformat(), limit=_THREAD
        )
        if event.seq > me.cursor and event.kind in team_service.NOTE_KINDS
    ]
    tasks = [
        task for task in store.team_tasks_in(board.board_id, managers.OPEN) if task.manager == name
    ]
    agents = [
        agent
        for agent in store.fleet_agents(project_id, live_only=True)
        if agent.manager == name and not agent.is_manager
    ]
    if not (notes or tasks or agents):
        return
    said = []
    if notes:
        said.append(f"it did not read: {'; '.join(notes)}")
    for task in tasks:
        store.set_task_manager(task.id, PROJECT_BOARD)
        said.append(f"{_task_said(task)} {task.title} is on the project board now, for one of you")
    for agent in agents:
        store.set_fleet_agent_manager(agent.id, None)
        said.append(f"{agent.label} runs on, with no manager: its news comes to you")
    managers.settle(store, project_id, _now())  # first: what a board said is history once closed
    team_service.watch_event(
        board.board_id,
        f"{name} has wrapped up. This came as it quit: {'. '.join(said)}",
        project_id=project_id,
        to=managers.no_ones(store, project_id),
    )
    fleet.nudge_manager(project_id, reason="left_by_one_that_quit", board=board.board_id)


# --- stopped now, by its own command ---------------------------------------------------------


class _Stop(NamedTuple):
    """The word of a manager's person to stop it now, as the manager's own command took it."""

    actor: str
    at: datetime
    """When the command had stopped its agents."""
    said: datetime
    """When they sent the message that allowed it: whatever they write after that takes it back."""
    stopped: tuple[str, ...]
    """The agents it stopped, by label."""


def stops_itself(
    store: ContextStore, session_id: str, actor: str, said: datetime, stopped: Sequence[str]
) -> None:
    """Its person had the manager stop now, and it runs the command itself, whose window goes
    with it: the next worker started for it ends it (``fleet.stop_manager``)."""
    word = [actor, _now().isoformat(), said.isoformat(), list(stopped)]
    store.set_meta(_STOPS + session_id, json.dumps(word))


def _the_stop(raw: str) -> _Stop | None:
    try:
        actor, at, said, stopped = json.loads(raw)
        return _Stop(
            actor, datetime.fromisoformat(at), datetime.fromisoformat(said), tuple(stopped)
        )
    except (TypeError, ValueError):
        return None


def is_taken_back(store: ContextStore, row: FleetAgent, said: datetime) -> bool:
    """Whether the person who had the manager ``row`` stop, by what they sent at ``said``, has
    written to it since, whatever it is ("no, wait", and "thanks!" too), at its prompt or in a
    note, and whether or not it has read that. In doubt whether they did, they have."""
    from aisquare.services import fleet

    board_id, name = fleet._board_of_row(row), managers.name_of(row)
    return managers.noted_since(store, board_id, name, said) or managers.may_have_taken_back(
        store, row.session_id or "", said
    )


def _told_to_stop(store: ContextStore, session_id: str) -> str | None:
    """Who had the manager stop itself, while that word holds: for :data:`_STOPS_FOR`, until it
    is started again, and until its person writes to it (:func:`is_taken_back`), of which both
    are told."""
    raw = store.get_meta(_STOPS + session_id)
    if raw is None:
        return None
    stop, row = _the_stop(raw), store.fleet_agent_for_session(session_id)
    if (
        stop is not None
        and row is not None
        and row.ended_at is None
        and row.created_at <= stop.at
        and _now() - stop.at < _STOPS_FOR
    ):
        if not is_taken_back(store, row, stop.said):
            return stop.actor
        if store.delete_meta(_STOPS + session_id, expected=raw):
            say_it_was_not_stopped(store, row, stop.stopped)
        return None
    store.delete_meta(_STOPS + session_id, expected=raw)
    return None


def say_it_was_not_stopped(
    store: ContextStore, row: FleetAgent, stopped: Sequence[str]
) -> str | None:
    """One line for the manager ``row`` and its person: what they wrote kept it, and which of its
    agents were ``stopped`` by then."""
    from aisquare.services import fleet

    project = store.get_project(row.project_id)
    if project is None:
        return None
    again = project_service.fleet_command("stop", project, row.label, "--now")
    cost = f", but {fleet.stopped_by_then(project, stopped)}" if stopped else ""
    said = (
        f"{row.label} was not stopped: its person wrote to it after they had it stop, which takes "
        f"that back. It goes on as before{cost}. To stop it all the same: `{again}`"
    )
    team_service.add_note(said, to_role=row.label, board_id=fleet._board_of_row(row))
    return said


def _stops_overdue(store: ContextStore, session_id: str) -> bool:
    """Whether it was to stop itself, and the worker that was to end it has had its time."""
    stop = _the_stop(store.get_meta(_STOPS + session_id) or "")
    overdue = stop is not None and _now() - stop.at >= 2 * _TRY_EVERY
    return _told_to_stop(store, session_id) is not None and overdue


def _stop_itself(store: ContextStore, session_id: str) -> str:
    """The end of :func:`stops_itself`: once its turn is over, or after a minute of it."""
    from aisquare.services import fleet

    waited = 0
    while True:
        _sleep(_SETTLE)
        waited += 1
        row = store.fleet_agent_for_session(session_id)
        project = store.get_project(row.project_id) if row is not None else None
        if row is None or project is None or row.ended_at is not None:
            return "it was stopped meanwhile"
        actor = _told_to_stop(store, session_id)
        if actor is None:
            return "its stop was taken back"
        me = store.get_session(session_id)
        if me is None or me.state != "working" or waited == _TURN_ENDS:
            break
    fleet.stop_manager(project, row.label, actor=actor, said_by_a_person=True)
    store.delete_meta(_STOPS + session_id)
    return "stopped"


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


def begin(store: ContextStore, board: ManagerBoard, row: FleetAgent) -> bool:
    """Record that ``board``'s manager, which ``row`` runs, wraps up from now on: ``False`` when
    it did already. What its agents asked before is read now, while they wait."""
    begun = store.set_manager_wrapping(board.project_id, board.name, _now())
    if begun:
        session_id = row.session_id or ""
        for key in (_turn_key(row), _tried_key(session_id), _held_key(session_id)):
            store.delete_meta(key)
        store.delete_meta(_QUITS + session_id)
        for agent in _its_agents(store, board)[0]:
            _note_what_it_asked(store, agent)
        waits = waits_for(store, row)
        store.set_manager_waits(board.project_id, board.name, waits or None)
    return begun


def _note_what_it_asked(store: ContextStore, agent: FleetAgent) -> None:
    """Note the question the last turn of ``agent`` ended with before its manager was told, off
    its transcript. One that is in a turn, or whose transcript does not say, asks nothing."""
    store.delete_meta(_turn_key(agent))
    tail = _end_of_talk(agent) if _state_now(store, agent) in ("waiting", None) else None
    if tail is None or tail.last_text is None or tail.last_text_at is None:
        return
    ends = tail.under_own if tail.newest == "own" else tail.newest
    if ends == "assistant_text" and asks_something(tail.last_text):
        asked = _question_in(tail.last_text)
        me = store.get_session(agent.session_id) if agent.session_id else None
        heard = me.cursor if me is not None else 0  # it has had no turn since
        turn = _Turn("question", tail.last_text_at, agent.session_id or "", asked, heard)
        store.set_meta(_turn_key(agent), turn.dumps())
