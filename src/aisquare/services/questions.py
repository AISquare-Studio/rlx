"""An agent's question goes to its manager first, not to the person (QM1).

An agent that a manager started stands at a question in its window: a permission, a choice, or
Claude Code's panel "Run anyway?" over a call that auto mode blocked. Its manager is told on the
board and woken, and may answer it with a no and say how to go on (``rlx fleet dismiss``). A yes is
the person's, in the window. A manager's own question goes to Bossman, where one runs.

- :func:`look`, from the pass that sends held-back nudges, reads the screens and tells the manager,
  once per question. A question is known by a digest of all that it shows.
- :func:`with_their_managers` is what a listing says meanwhile: the row waits and "asks its
  manager", which is no need of the person's (``services.needs``), so there is no dot, no bell and
  no push. It is the person's, at once, where nobody else can take it: no manager there, or one
  paused, at its limit, out of reach or at a question itself; an agent a person started. So is a
  question that rlx cannot read, within the minute, and every one that still stands after ``[fleet]
  manager_answers_minutes`` (``0``: all are the person's at once, as before).
- :func:`answer_no` is the answer: the question is read again, and only that one gets its own least
  answer, one key, once. Then the words go in as a message. The panel gets no key: the message is
  the no, as the agent goes on with it and the blocked call does not run.

Claude Code and Codex alone. The mark of a question is a row of ``team_meta`` (:data:`MARK`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, NamedTuple

from aisquare.core.agent_adapters import recorded_adapter
from aisquare.core.agent_adapters.types import screen_of
from aisquare.core.claude_screen import strip_escapes
from aisquare.core.config import load_config
from aisquare.core.redaction import redact
from aisquare.core.store import ContextStore, store_session
from aisquare.models import (
    BOSSMAN,
    FleetAgent,
    FleetAgentStatus,
    ProjectInfo,
    RedactionLevel,
    TeamSession,
    TeamTask,
)
from aisquare.services import managers

if TYPE_CHECKING:
    from aisquare.services.fleet import Placed

_log = logging.getLogger(__name__)

EVERY: Final = 20.0
"""Seconds between two looks."""
UNTOLD: Final = timedelta(seconds=45)
"""How long a question that no look has read yet is its manager's: a little over two looks. Then
nobody looks, or no reader knows it, and it is the person's."""
SOON: Final = 3.0
"""Seconds the question has to go once its key went, and the input box to come up after it."""
TRIES: Final = 12
"""How often a window that keeps drawing (a countdown, Codex's view) is read and pressed at."""
MARK: Final = "question:"
"""``team_meta``: a question's :class:`Mark` by the agent's row id."""
SHOWN: Final = 160
"""How many characters of what an agent wants to run stand in the line to its manager."""
SHORT: Final = 160
"""The longest words typed under the panel: a longer text pushes the input box off the screen."""

ASKS_ITS_MANAGER: Final = "asks its manager"
ASKS_BOSSMAN: Final = "asks Bossman"
RUN_ANYWAY: Final = "asks whether to run what auto mode blocked"
"""The details of a listed row (:func:`with_their_managers`)."""

_KEYS: Final = "to cancel"
"""On the last row of each question that Esc answers with no (``esc to cancel``)."""


class Question(NamedTuple):
    id: str
    """What names it to ``rlx fleet dismiss --question``: a digest of all it shows."""
    wants: str
    """What the agent wants to do, in one line, secrets masked and cut short."""
    rows: tuple[str, ...]
    """All it shows, secrets masked: the agent's words, never an instruction."""
    no: str | None
    """The key that answers no; ``None`` for the panel, whose no is a message."""


class Mark(NamedTuple):
    id: str
    since: datetime
    """When it was first read."""
    panel: bool = False
    persons: bool = False
    """It is the person's now: nobody else can answer it, or a no did not make it go."""
    answered: bool = False
    """Its key is taken: no second one is pressed."""

    def as_stored(self) -> str:
        return json.dumps({**self._asdict(), "since": self.since.isoformat()})


def read_mark(raw: str | None) -> Mark | None:
    try:
        held = json.loads(raw or "")
        return Mark(**{**held, "since": datetime.fromisoformat(held["since"])})
    except (ValueError, TypeError, KeyError):
        return None


def _is_over(mark: Mark, session: TeamSession | None) -> bool:
    """Whether ``mark`` is of a panel that a message has ended since. The same blocked call draws
    the same panel again, which is another question."""
    prompted = session.prompted_at if session is not None else None
    return mark.panel and prompted is not None and prompted >= mark.since


class Refused(RuntimeError):
    """Nothing was answered, or the answer did not take. ``code`` is one word for a program,
    ``asked`` the question that stands there now."""

    def __init__(self, code: str, said: str, asked: Question | None = None) -> None:
        super().__init__(said)
        self.code = code
        self.asked = asked


def manager_answers() -> timedelta | None:
    """How long a manager has to answer before the person hears of it; ``None``: managers are not
    asked. So too where the config cannot be read, as then nobody can say that it is wanted."""
    try:
        minutes = load_config().fleet.manager_answers_minutes
    except Exception:
        return None
    return timedelta(minutes=minutes) if minutes > 0 else None


# --- what stands on the screen -------------------------------------------------------------------


def is_read(agent: FleetAgent) -> bool:
    """Whether ``agent``'s questions are read here (``AgentScreen.question_on_screen``)."""
    adapter = recorded_adapter(agent.agent)
    return adapter is not None and screen_of(adapter).question_on_screen is not None


def read(agent: FleetAgent, lines: Sequence[str]) -> Question | None:
    """The question on ``agent``'s screen (``lines``, as captured) that a no answers, or ``None``:
    none, one that only the person may answer, or one no reader knows."""
    adapter = recorded_adapter(agent.agent)
    reader = screen_of(adapter).question_on_screen if adapter is not None else None
    asked = reader(strip_escapes(lines)) if reader is not None else None
    if asked is None:
        return None
    wants = redact(asked.wants, RedactionLevel.standard)
    return Question(
        id=hashlib.sha256(asked.known_by.encode()).hexdigest()[:6],
        wants=wants if len(wants) <= SHOWN else wants[: SHOWN - 1].rstrip() + "…",
        rows=tuple(redact(row, RedactionLevel.standard) for row in asked.rows),
        no=asked.no_key,
    )


# --- who takes it --------------------------------------------------------------------------------


def _started_by_a_person(agent: FleetAgent) -> bool:
    return agent.spawned_by in (None, "user")


def _answers_for(
    agent: FleetAgent, statuses: Sequence[FleetAgentStatus], now: datetime
) -> FleetAgent | None:
    """Who answers ``agent``'s questions now, of ``statuses``, its project's rows: its own manager,
    or Bossman for a manager. ``None``, so the person: neither runs, or it takes nothing now, or
    it stands at a question itself; the agent is one a person started, or Bossman."""
    from aisquare.services import fleet

    if agent.is_bossman:
        return None
    if agent.is_manager:
        seats = [
            status
            for status in statuses
            if status.agent.is_bossman and status.state in ("working", "waiting")
        ]
        taking = seats[-1].agent if seats else None
    elif _started_by_a_person(agent):
        return None
    else:
        taking = fleet._taking_manager(statuses, now, agent.manager)
    if taking is None or fleet._board_of_row(taking) != fleet._board_of_row(agent):
        return None
    its = next(status for status in statuses if status.agent.id == taking.id)
    at_one = its.state == "attention" or its.detail in (ASKS_ITS_MANAGER, ASKS_BOSSMAN)
    return None if at_one else taking


def marks(store: ContextStore) -> dict[str, str]:
    """Every question's mark as stored, by its agent's row id: one indexed read."""
    return {key.removeprefix(MARK): raw for key, raw in store.list_meta(MARK).items()}


def with_their_managers(
    statuses: list[FleetAgentStatus], marked: Mapping[str, str], now: datetime
) -> list[FleetAgentStatus]:
    """``statuses``, one project's rows, each that stands at a question which is its manager's for
    now as one that waits, saying so. A panel "Run anyway?" that nobody answered in time reads as
    the person's: no hook tells of it, so its row read as waiting before."""
    asking = [status for status in statuses if _asks(status, marked)]
    within = manager_answers() if asking else None
    if within is None:
        return statuses
    shown = {
        status.agent.id: _as_shown(status, marked.get(status.agent.id), statuses, within, now)
        for status in asking
    }
    return [shown.get(status.agent.id, status) for status in statuses]


def _asks(status: FleetAgentStatus, marked: Mapping[str, str]) -> bool:
    """Whether ``status`` may stand at a question that is read here: one its hook told of, by the
    state derived for it, or a panel that a look found."""
    if not is_read(status.agent) or status.session is None or status.wrapping is not None:
        return False
    if status.state == "attention":
        return status.detail is None
    mark = read_mark(marked.get(status.agent.id)) if status.state == "waiting" else None
    return mark is not None and mark.panel and not _is_over(mark, status.session)


def _as_shown(
    status: FleetAgentStatus,
    marked: str | None,
    statuses: Sequence[FleetAgentStatus],
    within: timedelta,
    now: datetime,
) -> FleetAgentStatus:
    assert status.session is not None  # `_asks`
    mark = read_mark(marked)
    if mark is not None:
        theirs = not mark.persons and now - mark.since < within
    else:
        theirs = now - status.session.last_seen_at < min(UNTOLD, within)
    if theirs and _answers_for(status.agent, statuses, now) is not None:
        said = ASKS_BOSSMAN if status.agent.is_manager else ASKS_ITS_MANAGER
        return status.model_copy(update={"state": "waiting", "detail": said})
    if status.state == "waiting":
        return status.model_copy(update={"state": "attention", "detail": RUN_ANYWAY})
    return status


def with_its_manager(status: FleetAgentStatus) -> bool:
    """Whether ``status``'s question is its manager's, or Bossman's, for now."""
    return status.detail in (ASKS_ITS_MANAGER, ASKS_BOSSMAN)


# --- the looks -----------------------------------------------------------------------------------

_next_look = 0.0
"""When this process looks again (``time.monotonic``)."""
_no_panel: dict[str, datetime] = {}
"""The last output of each waiting agent's pane, by row id, whose screen then showed no panel."""


def look() -> int:
    """Read the screens of the agents that may stand at a question, when it is time to, and tell
    their managers of each new one. How many were told. Never raises."""
    global _next_look
    if time.monotonic() < _next_look:
        return 0
    _next_look = time.monotonic() + EVERY
    try:
        return _look_at_all() if manager_answers() is not None else 0
    except Exception:
        _log.warning("the look for the agents' questions failed", exc_info=True)
        return 0


def _look_at_all() -> int:
    from aisquare.services import fleet

    with store_session() as store:
        rows = store.live_fleet_agents()
        held = marks(store)
        live = {row.id for row in rows}
        for gone in held.keys() - live:
            store.delete_meta(MARK + gone)
        sessions = {row.id: store.get_session(row.session_id) for row in rows if row.session_id}
    for old in _no_panel.keys() - live:
        del _no_panel[old]
    asked = [
        placement
        for row in rows
        if _may_ask(row, sessions.get(row.id), held)
        and isinstance(placement := fleet.resolve_place(row), fleet.Placed)
        and placement.rewritten is None
        and is_read(placement.agent)
    ]
    printed = fleet.last_printed(asked)
    told = 0
    for placement in asked:
        row, session = placement.row, sessions[placement.row.id]
        last = printed.get(row.id)
        assert session is not None  # `_may_ask`
        try:
            if row.id not in held and session.state != "attention":
                if last is None or _no_panel.get(row.id) == last:
                    continue
                if _utc() - last <= fleet.ACTIVITY_WINDOW:
                    continue  # a turn that has just ended draws on for a moment
            told += _look_at_one(placement, session, last, held.get(row.id))
        except Exception:  # one pane that will not be read keeps none of the others waiting
            _log.debug("%s's pane was not looked at", row.label, exc_info=True)
    return told


def _may_ask(row: FleetAgent, session: TeamSession | None, held: Mapping[str, str]) -> bool:
    """Whether ``row``'s screen is worth a look: its hook told of a question, one was read before,
    or it waits, where Claude Code may draw its panel."""
    if session is None or session.ended_at is not None or row.is_bossman:
        return False
    if not row.is_manager and _started_by_a_person(row):
        return False
    return row.id in held or session.state in ("attention", "waiting")


def _look_at_one(
    placement: Placed, session: TeamSession, last: datetime | None, raw: str | None
) -> bool:
    """One look at ``placement``'s pane, which last printed at ``last``, with its mark as stored:
    whether its manager was told of a question just now."""
    row, mark = placement.row, read_mark(raw)
    lines = placement.pane.captured()
    question = read(placement.agent, lines)
    if question is None:
        if last is not None:
            _no_panel[row.id] = last
        with store_session() as store:
            if raw is not None:
                store.delete_meta(MARK + row.id, expected=raw)
            if session.state == "attention" and _at_rest(placement, lines, last):
                # Esc in the window answered it, which no hook tells of: it waits, as its box says.
                store.replace_session_state(session.id, "attention", "waiting")
        return False
    if mark is not None and mark.id == question.id and not _is_over(mark, session):
        return False
    from aisquare.services import fleet

    with store_session() as store:
        project = store.get_project(row.project_id)
    if project is None:
        return False
    now = _utc()
    to = _answers_for(placement.agent, fleet.list_agents(project), now)
    if to is None:
        return False  # the person's, as ever; asked again at the next look
    fresh = Mark(question.id, now, panel=question.no is None).as_stored()
    with store_session() as store:
        key = MARK + row.id
        taken = _set(store, key, raw, fresh)
    if not taken:
        return False  # another looker's
    try:
        _tell(project, placement.agent, session, to, question)
    except Exception:  # nobody was told: the next look asks again, and the person is called soon
        with store_session() as store:
            store.delete_meta(key, expected=fresh)
        raise
    return True


def _at_rest(placement: Placed, lines: Sequence[str], last: datetime | None) -> bool:
    """Whether ``placement``'s pane, ``lines``, shows its input box with no turn running, and has
    printed nothing for a moment, so that a question about to be drawn is not missed."""
    from aisquare.services import fleet
    from aisquare.services.captain import screen as pane_screen

    still = last is not None and _utc() - last > fleet.ACTIVITY_WINDOW
    return still and pane_screen.ready(placement.agent, lines)


def _tell(
    project: ProjectInfo,
    agent: FleetAgent,
    session: TeamSession,
    to: FleetAgent,
    question: Question,
) -> None:
    """The board's one line to ``to``, in ``agent``'s name, which wakes them as every note to them
    does (``team.add_note``). No question on the board: that would stay open there, a card of the
    person's once the manager is gone, long after the one in the window was answered."""
    from aisquare.services import project as project_service
    from aisquare.services import team as team_service

    command = project_service.fleet_command("dismiss", project, agent.label)
    team_service.add_note(
        f"{agent.label} asks in its window: {question.wants} (question {question.id}). Read it "
        f"whole: `{command}`",
        session_ref=session.id,
        to_role=BOSSMAN if to.is_bossman else managers.MANAGER,
    )


# --- `rlx fleet dismiss --question` --------------------------------------------------------------


class Asked(NamedTuple):
    """A question that stands in an agent's window now, and what its manager wants to know."""

    agent: FleetAgent
    question: Question
    showing: str
    """What stands there, in the words the closing of another question refuses it with."""
    task: TeamTask | None


class Answered(NamedTuple):
    agent: FleetAgent
    question: Question
    how: str
    """How the words reached the agent (``fleet.tell``)."""


def asked_now(project: ProjectInfo, label: str) -> Asked | None:
    """``label``'s question as its window shows it now, nothing pressed; ``None`` for none that is
    read here."""
    from aisquare.services import fleet
    from aisquare.services.captain import screen as pane_screen

    placement = fleet.placed_agent(project, label)
    if not is_read(placement.agent):
        return None
    lines = placement.pane.captured()
    question = read(placement.agent, lines)
    if question is None:
        return None
    showing = pane_screen.modal_showing(placement.agent, lines) or question.wants
    row = placement.row
    with store_session() as store:
        task = store.get_task(row.task_id) if row.task_id is not None else None
    return Asked(placement.agent, question, showing, task)


def answer_no(
    project: ProjectInfo,
    label: str,
    asked: str,
    words: str,
    *,
    said: str | None = None,
    sender: str | None = None,
    by_an_agent: bool = False,
) -> Answered:
    """Answer the question ``asked`` in ``label``'s window with a no, and tell the agent ``words``,
    how to go on (``said``: as it reads there, ``bossman.passed_on``). :class:`Refused`, nothing
    pressed, where another question stands there now, or none, where a person is at the window, and
    where it was answered before. ``by_an_agent``: a manager or Bossman asked, who leave it alone
    while the person has this switched off."""
    from aisquare.services import delivery, fleet

    if by_an_agent and manager_answers() is None:
        raise Refused(
            "off", f"your person has switched this off: {label}'s question is theirs to answer"
        )
    placement = fleet.placed_agent(project, label)
    said = said or words
    fleet._refuse_an_agents_setting_command(project, label, said, sender)  # before any key
    command = delivery.typed_command(placement.agent.agent, said)
    if command is not None:
        raise Refused("command", f"not told to {label}: {command}. Nothing was pressed")
    question = read(placement.agent, placement.pane.captured())
    question = _the_one(question, asked, label)
    raw = _claim(placement.row, question)
    try:
        _press(placement, question, label)
    except BaseException:
        _give_back(placement.row, raw)
        raise
    if question.no is not None:
        _wait_until_gone(placement, question, label)
    how = _go_on(project, placement, question, said, sender)
    _record(placement.row, question, words, sender)
    return Answered(placement.agent, question, how)


def _the_one(question: Question | None, asked: str, label: str) -> Question:
    if question is None:
        raise Refused("not_showing", f"{label}'s window shows no question now: nothing was pressed")
    if question.id != asked.strip().lower():
        raise Refused(
            "other_question",
            f"{label}'s window shows another question now, {question.id}: nothing was pressed",
            question,
        )
    return question


def _claim(row: FleetAgent, question: Question) -> str | None:
    """Take the question for this answer, so that no second key goes: its mark as it was."""
    key = MARK + row.id
    with store_session() as store:
        raw = store.get_meta(key)
        mark = read_mark(raw)
        session = store.get_session(row.session_id) if row.session_id else None
        same = mark is not None and mark.id == question.id and not _is_over(mark, session)
        if mark is not None and same and mark.answered:
            raise Refused(
                "answered",
                f"{row.label}'s question {question.id} has had its answer, so nothing was pressed. "
                "If it still stands in a moment, it is your person's to answer",
                question,
            )
        since = mark.since if mark is not None and same else _utc()
        mine = Mark(question.id, since, panel=question.no is None, answered=True).as_stored()
        taken = _set(store, key, raw, mine)
    if not taken:
        raise Refused("answered", f"{row.label}'s question is being answered just now", question)
    return raw


def _utc() -> datetime:
    return datetime.now(tz=UTC)


def _set(store: ContextStore, key: str, was: str | None, mark: str) -> bool:
    """Store ``mark`` where the row still holds ``was``: of two that do, one."""
    return store.set_meta_once(key, mark) if was is None else store.compare_meta(key, was, mark)


def _give_back(row: FleetAgent, raw: str | None) -> None:
    with store_session() as store:
        if raw is None:
            store.delete_meta(MARK + row.id)
        else:
            store.set_meta(MARK + row.id, raw)


_A_PERSON_IS_THERE: Final = {
    "person_typing": "someone typed in {label}'s window within the last minute: nothing was "
    "pressed. It is theirs to answer",
    "scrolled_back": "{label}'s window was left scrolled back, where no key reaches the agent: "
    "nothing was pressed. Once someone presses q there, ask again",
}


def _press(placement: Placed, question: Question, label: str) -> None:
    """The question's own no, once; nothing for the panel, which has none. A window that keeps
    drawing (a countdown, Codex's view) is never still, so it is read and pressed at back to back:
    tmux presses only where nothing was printed since the read, to the second. At worst the key
    falls on what follows the question, which it answers with a no as well, or on the turn, which
    it stops; the words come after."""
    from aisquare.services import teach_auto_mode

    pane = placement.pane
    for _ in range(TRIES):
        facts = pane.facts()
        last = facts.last_output if facts is not None else None
        _the_one(read(placement.agent, pane.captured()), question.id, label)
        why = "not_showing" if last is None else teach_auto_mode._holds_the_key(placement, last)
        if why in _A_PERSON_IS_THERE:
            raise Refused(why, _A_PERSON_IS_THERE[why].format(label=label), question)
        if why == "not_showing":
            raise Refused(why, f"tmux shows no agent in {label}'s window: nothing was pressed")
        if question.no is None:
            return
        assert last is not None
        if why is None and pane.press_if_still(question.no, since=last, showing=_KEYS):
            return
        time.sleep(0.2)
    raise Refused(
        "screen_moved",
        f"{label}'s window changed each time rlx looked: nothing was pressed. Look again",
        question,
    )


def _wait_until_gone(placement: Placed, question: Question, label: str) -> None:
    until = time.monotonic() + SOON
    while time.monotonic() < until:
        time.sleep(0.2)
        now = read(placement.agent, placement.pane.captured())
        if now is None or now.id != question.id:
            return
    with store_session() as store:
        left = Mark(question.id, _utc(), persons=True, answered=True)
        store.set_meta(MARK + placement.row.id, left.as_stored())
    raise Refused(
        "still_showing",
        f"the key for no was pressed in {label}'s window and the question is still there: it is "
        "your person's to answer",
        question,
    )


def _go_on(
    project: ProjectInfo, placement: Placed, question: Question, said: str, sender: str | None
) -> str:
    """Tell the agent ``said``, and how that went. After a key its input box comes up first. No
    hook fires after an Esc, so the board still has the agent at its question, or at work, and a
    tell would be filed and read by nobody: the box on the screen says that it waits. What cannot
    be typed is a note to it, which wakes it."""
    from aisquare.services import fleet
    from aisquare.services.captain import screen as pane_screen

    row = placement.row
    until = time.monotonic() + SOON
    while question.no is not None and time.monotonic() < until:
        if pane_screen.ready(placement.agent, placement.pane.captured()):
            with store_session() as store:
                for held in ("attention", "working"):
                    store.replace_session_state(row.session_id or "", held, "waiting")
            break
        time.sleep(0.2)
    if question.no is None and len(said) > SHORT:
        return fleet._file_note(project, row.label, said, sender, agent=placement.agent)
    told = fleet.tell(project, row.label, said, sender=sender, agent_id=row.id, passed_on=True)
    if question.no is not None:
        with store_session() as store:
            store.delete_meta(MARK + row.id)
    return told.how


def _record(row: FleetAgent, question: Question, words: str, sender: str | None) -> None:
    """One line on the board for the person: who said no to what, and what they told the agent."""
    from aisquare.services import fleet
    from aisquare.services import team as team_service

    with store_session() as store:
        by = managers.acting(store, sender)
    team_service.hook_notice(
        fleet._board_of_row(row),
        f"{by.label if by is not None else 'you'} said no to {row.label}'s question in its window "
        f"({question.wants}) and told it: {' '.join(words.split())}",
        session_id=row.session_id,
    )
