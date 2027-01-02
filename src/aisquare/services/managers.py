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
  project board wakes whom it names, or all of them (:data:`EVERY_MANAGER`);
- **news is never nobody's**: a task's move there, or anything an agent of no manager's writes,
  is for its writer's manager, else for every manager with work (:func:`addressed`). Only what
  a person posts and addresses to nobody wakes nobody (MM0, A);
- a manager's board that is closed is nobody's to read: what it still names is as if on the
  project board, and what was written there before is history, no one's unread news.

The one place an event is given its board is :func:`addressed`. An agent's and a task's is said
by who starts or adds it, else by the store's triggers (``core.store``); a task on the project
board is a manager's once it, or an agent of its, takes it (:func:`takes`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final, Literal, NamedTuple

from aisquare.core import harness, orchestrator, prompt_origin
from aisquare.core import program as prog
from aisquare.core.agent_adapters import recorded_adapter
from aisquare.core.agent_adapters.transcripts import Prompted
from aisquare.core.store import (
    ANSWERED,
    PROMPTS,
    TOLD,
    AmbiguousIdError,
    ContextStore,
    store_session,
)
from aisquare.models import (
    BOSSMAN,
    PROJECT_BOARD,
    FleetAgent,
    FleetAgentStatus,
    ManagerBoard,
    ProjectInfo,
    TaskStatus,
    TeamEvent,
    TeamSession,
    TeamTask,
    TurnMetric,
)

_log = logging.getLogger(__name__)

__all__ = [
    "A_PERSONS",
    "EVERY_MANAGER",
    "OPEN",
    "PROJECT_BOARD",
    "Address",
    "NotYours",
    "Part",
    "Seat",
    "a_persons",
    "acting",
    "addressed",
    "asked_by_a_person",
    "at_work",
    "boards",
    "bossman_acting",
    "by_name",
    "concerns",
    "for_one",
    "for_some",
    "for_these",
    "given",
    "has_gone",
    "has_open_task",
    "in_the_open",
    "name_of",
    "name_refusal",
    "names_a_manager",
    "no_ones",
    "not_its_task",
    "open_tasks",
    "open_tasks_in",
    "own_agents",
    "owner_of_event",
    "part_of",
    "reads",
    "refuse_a_persons",
    "refuse_agent",
    "refuse_all_managers",
    "refuse_bossman",
    "refuse_note",
    "refuse_restart",
    "refuse_task",
    "refuse_whole_project",
    "seat_of",
    "settle",
    "several",
    "split_link",
    "started_for",
    "takes",
    "tell_is_over",
    "tell_waits",
    "unheard",
    "view",
    "what_a_person_wrote",
]

MANAGER: Final = "manager"
"""The manager role, and the name of a project's first manager."""

EVERY_MANAGER: Final = "managers"
"""Whom a post for every manager of the project is addressed to."""

_EVERY_SPELLING: Final = frozenset({EVERY_MANAGER, "all managers", "all-managers"})

FOR_META: Final = "managers"
"""The ``meta`` key of a line that is for some of a project's managers alone: their names. A post
to :data:`EVERY_MANAGER` that an idle one is not woken for, or news that is on no one manager's
board (:func:`addressed`)."""

_IN_HAND: Final[frozenset[TaskStatus]] = frozenset({"doing", "review"})
"""A task someone is working on or checking."""

OPEN: Final[frozenset[TaskStatus]] = frozenset({"todo", "doing", "review", "blocked"})
"""Every task that is not closed."""

_NOTES: Final = frozenset({"note", "decision", "question", "result"})


_NOT_A_NAME: Final = frozenset(
    {"all", "captain", "cli", "everyone", "human", "manager", "none", "owner", "parent"}
    | {BOSSMAN, "person", "project", "rlx", "team", "user"}
    | {"anybody", "anyone", "everybody", "me", "no-one", "nobody", "self", "somebody", "someone"}
    | {"board", "hub", "project-board", "you"}
    | _EVERY_SPELLING
)
"""What a new manager is not called: each means something else where a manager is named."""

WORK_LENGTH: Final = 80
"""The longest one-line account of a manager's part (``ManagerBoard.work``)."""


class ManagersWord(RuntimeError):
    """An agent that is no manager said that a task is merged (``task done --merged``), which
    ends the task's agents (AR1). The message says what it can say instead."""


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


def one_of_several(store: ContextStore, session_id: str | None = None) -> FleetAgent | None:
    """:func:`acting`, where that agent is one of several managers' or a manager itself. In a
    project with one there is nothing to keep apart, and where every project has one, who runs
    the command is not even read: no record that cannot be read stops it."""
    several = store.projects_with_several_managers()
    row = acting(store, session_id) if several else None
    return row if row is not None and row.manager and row.project_id in several else None


def bossman_acting(store: ContextStore, session_id: str | None = None) -> FleetAgent | None:
    """:func:`acting`, where that agent is Bossman, who talks to a project's managers for its
    person (``services.bossman``). Not read where no project has several, as none has one."""
    row = acting(store, session_id) if store.projects_to_tend() else None
    return row if row is not None and row.is_bossman else None


def refuse_bossman(store: ContextStore, doing: str, session_id: str | None = None) -> None:
    """Refuse (:class:`NotYours`) Bossman what is a manager's to do: it has no agents and no tasks,
    and passes on what its person wants. An agent whose record cannot be read goes on with its
    task, as before there was a Bossman."""
    row = _if_read(lambda: bossman_acting(store, session_id), session_id)
    if row is not None:
        raise NotYours(
            f"{doing} is a manager's to do, and you are {BOSSMAN}: pass it to the manager whose "
            f"part it is ({', '.join(one.name for one in store.manager_boards(row.project_id))})"
            + _pass_it_on(store, row)
        )


def _pass_it_on(store: ContextStore, row: FleetAgent, to: str = "<manager>") -> str:
    """How Bossman writes to a manager, as the end of a refusal."""
    from aisquare.services import project as project_service  # lazy: it imports this module

    project = store.get_project(row.project_id)
    if project is None:
        return ""
    tell = project_service.fleet_command("tell", project)
    return prog.shell_advice(f': `{tell} {to} "…"`')


def _refuse_bossmans(
    store: ContextStore, row: FleetAgent, project_id: str, label: str, session_id: str | None
) -> None:
    """:func:`refuse_agent` for Bossman, ``row``: it writes to the managers of its own project and
    to no other agent, and does more to one only as its person asks for it."""
    names = [board.name for board in store.manager_boards(row.project_id)]
    if project_id != row.project_id:
        raise NotYours(f"you are {BOSSMAN} of one project, and write to its managers alone")
    agent = store.fleet_agent_by_label(project_id, label, live_only=False)
    if agent is None or agent.is_manager:
        return
    owner = agent.manager if agent.manager in names else None
    whose = f"{label} belongs to {owner!r}" if owner else f"{label} is no manager"
    raise NotYours(
        f"{whose}, and you are {BOSSMAN}: you write to the managers alone — ask "
        f"{owner or ' or '.join(names)}" + _pass_it_on(store, row, owner or "<manager>")
    )


Whose = Literal["person", "typed", "unsure", "other", "others"]
"""Whose a prompt is, as its hook can tell: a ``person``'s, who wrote it at one of rlx's own doors
(``core.prompt_origin.persons_words``); ``typed``, with nothing to say who sent it, by a person or
by the agent itself; ``unsure``, one that reads as typed and holds what another agent told this
one (:func:`_tells_came`); or any ``other``'s. ``others``: that one and those since are not kept."""

PROMPTS_KEPT: Final = 24
"""How many of a session's newest prompts are kept (:data:`~aisquare.core.store.PROMPTS`). Once
that many have come since a person may have written, only what they wrote last is, for what it
answers (:func:`person_wrote_since`)."""
_TURNS_READ = 50
"""How many of its newest turns are read for whose the one is that runs."""
_CAPTAIN: Final = "captain"
_JUST_NOW = timedelta(seconds=10)
_LOOK_AGAIN = 0.1
_LOOKS = 11
"""A prompt that came just now is looked for in its transcript so many times, so many seconds
apart, before what it would allow is refused."""

_sleep: Callable[[float], None] = time.sleep


def _now() -> datetime:
    return datetime.now(tz=UTC)


class Came(NamedTuple):
    """One prompt of a session, as its hook kept it (:func:`prompt_came`), or as its turn's row has
    it (:func:`_newest`). Nothing of its words: its transcript is asked by the time alone."""

    at: datetime
    """When its hook ran: as it was sent, which may be long before the agent read it."""
    whose: Whose
    size: int | None = None
    """How long the session's transcript was then, in bytes."""


def prompt_came(
    store: ContextStore,
    session_id: str,
    at: datetime,
    *,
    agent_id: str,
    theirs: bool,
    typed: bool = False,
    transcript: str | None = None,
    words: str | None = None,
) -> None:
    """A prompt reached ``session_id``, the fleet agent ``agent_id``'s, at ``at``: keep when, whose
    it is, as far as is known (``core.prompt_origin.began_by``), and where to ask for the rest,
    where something may come of it (:func:`_matters`). Nothing of its words is kept. From the
    prompt hook of every fleet agent, which its agent waits for: ``transcript``'s length is taken
    and the file is not opened, nor does it hold the prompt yet. Never raises: what is not kept is
    not a person's.

    With one manager it costs a read or two and keeps nothing, but for that one: when a person
    wrote to it at a door of rlx's, for they may have it add the second. What is typed at its own
    prompt its turn's row tells (:func:`_newest`).

    ``typed``: it reads as typed, for want of anything that says who sent it. The first prompt of
    an agent that was given one is that one, whatever is known of it: it may have stood behind a
    start dialog for longer than its marker is kept.

    ``words``: the prompt's, of a manager or Bossman, for what it was told (:func:`_tells_came`).
    They are not kept."""
    try:
        row = store.get_fleet_agent(agent_id)
        if row is None:
            return
        unsure = _hears_a_person(row) and _tells_came(store, session_id, words, at, typed=typed)
        if not _matters(store, row):
            if unsure or (row.is_manager and theirs and not typed):
                one = Came(at, "unsure" if unsure else "person")
                kept = [*_prompts(store, session_id), one][-PROMPTS_KEPT:]
                store.set_meta(PROMPTS + session_id, _written(kept))
            return
        whose: Whose = "person" if theirs else "other"
        if theirs and typed:
            first = row.first_prompt in ("pending", "unsent")
            whose = "other" if first else "unsure" if unsure else "typed"
        before = _prompts(store, session_id)
        if whose == "other" and (not before or before[-1].whose == "others"):
            return
        kept = [*before, Came(at, whose, _length(store, session_id, transcript))][-PROMPTS_KEPT:]
        if all(one.whose == "other" for one in kept):
            last = next(one for one in reversed(before) if one.whose != "other")
            kept = [last, Came(at, "others")]
        store.set_meta(PROMPTS + session_id, _written(kept))
    except Exception:
        _log.debug("whose words started a turn was not kept", exc_info=True)


def _matters(store: ContextStore, row: FleetAgent) -> bool:
    """Whether something may come of who writes to ``row``: its project has several managers, or
    the last of them, which wraps up; or it is the captain, which hands on what its owner writes,
    and whose turns are not recorded."""
    boards = store.manager_boards(row.project_id)
    wraps_up = any(board.wrapping_since is not None for board in boards)
    return row.role == _CAPTAIN or len(boards) > 1 or wraps_up


def _length(store: ContextStore, session_id: str, transcript: str | None) -> int | None:
    """How long the transcript of ``session_id`` is, in bytes: the one on its row, which is asked
    later, or ``transcript``, which its hook names and the row does not have yet. A resume under
    another account names one that Claude Code never writes. A new talk's may not be there yet;
    ``None`` where none is named."""
    session = store.get_session(session_id)
    named = [path for path in (session and session.transcript_path, transcript) if path]
    for path in named:
        with suppress(OSError, ValueError):
            return os.stat(path).st_size
    return 0 if named else None


def _written(prompts: Sequence[Came]) -> str:
    return json.dumps([[one.at.isoformat(), *one[1:]] for one in prompts])


def _prompts(store: ContextStore, session_id: str) -> list[Came]:
    """The newest prompts of ``session_id`` that are kept, oldest first, back to the first a
    person may have written; none where nothing is, or it cannot be read."""
    kept = store.get_meta(PROMPTS + session_id)
    if kept is None:
        return []
    try:
        return [Came(datetime.fromisoformat(at), *rest) for at, *rest in json.loads(kept)]
    except (TypeError, ValueError):
        return []


def _newest(store: ContextStore, session_id: str, turns: Sequence[TurnMetric]) -> list[Came]:
    """The newest prompts of ``session_id``, oldest first: those that are kept, and of the others
    what their ``turns`` say, its newest: of a project's only manager, who may be asked to add the
    second, little is (:func:`prompt_came`)."""
    came = {one.at: one for one in _prompts(store, session_id)}
    if turns:  # the captain's are not recorded
        oldest = turns[-1].started_at
        whole = len(turns) < _TURNS_READ
        came = {
            at: one for at, one in came.items() if one.whose != "others" and (whole or at >= oldest)
        }
    row = store.last_fleet_agent_for_session(session_id)
    for turn in turns:
        if turn.started_at not in came and turn.origin != prompt_origin.AGENT_CONTINUATION:
            came[turn.started_at] = Came(turn.started_at, _as_recorded(row, turn, turns))
    return sorted(came.values(), key=lambda one: one.at)


def _as_recorded(row: FleetAgent | None, turn: TurnMetric, turns: Sequence[TurnMetric]) -> Whose:
    """Whose the prompt of ``turn`` is, as far as its origin says: typed, or another's, as the
    first is of the agent ``row`` that was started with one. A person's tell is recorded as what
    rlx types under a press of theirs is: which of them were theirs is kept."""
    if row is None or turn.origin != prompt_origin.HUMAN_TYPED:
        return "other"
    its = [one.started_at for one in turns if one.started_at >= row.created_at]
    first = turn.started_at == min(its, default=None) and len(its) < _TURNS_READ
    return "other" if first and row.first_prompt is not None else "typed"


def _who_typed(session: TeamSession | None, came: Came, *, wait: bool = False) -> Prompted:
    """What the transcript of ``session`` says of its prompt ``came``. An agent whose reader is
    not known here cannot be asked. With ``wait``, one that came just now and is not in it yet is
    looked for a moment longer: an agent writes a prompt down once its hook has passed."""
    adapter = recorded_adapter(session.agent) if session is not None else None
    reader = adapter.transcript_reader if adapter is not None else None
    if session is None or reader is None:
        return Prompted(None)
    file = Path(session.transcript_path) if session.transcript_path else None
    looks = _LOOKS if wait and file is not None and _now() - came.at < _JUST_NOW else 1
    found = reader.who_typed(file, came.at, came.size)
    while found == Prompted(None) and looks > 1:
        looks -= 1
        _sleep(_LOOK_AGAIN)
        found = reader.who_typed(file, came.at, came.size)
    return found


class Wrote(NamedTuple):
    """What a person wrote to an agent (:func:`what_a_person_wrote`)."""

    at: datetime
    words: str | None
    """``None``: they cannot be read out of its transcript, as of one with a picture in it."""


def what_a_person_wrote(store: ContextStore, session_id: str) -> Iterator[Wrote]:
    """What a person has written at the prompt of ``session_id`` and the agent has read, the
    newest first, as far as is sure and as its transcript has it, of the prompts that are kept
    (:data:`PROMPTS_KEPT`)."""
    session = store.get_session(session_id)
    if session is None:
        return
    turns = store.turn_metrics(session_id=session_id, limit=_TURNS_READ)
    for came in reversed(_newest(store, session_id, turns)):
        if came.whose not in ("person", "typed"):
            continue
        found = _who_typed(session, came, wait=True)
        if not found.is_unread and _is_a_persons(came, found):
            yield Wrote(came.at, found.words)


class _Tell(NamedTuple):
    """A text another agent had typed at a manager's prompt or Bossman's, by its words, and none of
    them kept."""

    long: int
    first: str
    whole: str
    at: float
    """When it was about to be typed."""
    past: bool = False
    """A prompt has come since that did not hold it."""


_A_WORD: Final = re.compile(r"\w+")
_TELLS_KEPT = 24
_ON_ITS_WAY: Final = 30.0
"""How many seconds a tell may take to come: the hook of a person's prompt that was sent just before
it was typed may run after that."""
_MORE_THAN_A_FEW: Final = 5
"""From how many words on a tell is looked for however late it comes: it may still lie in the
box."""


def _digest_of(words: Sequence[str]) -> str:
    return hashlib.sha256(" ".join(words).encode()).hexdigest()[:32]


def _spoken_words(text: str) -> list[str]:
    """``text``'s words as two copies of it compare (``prompt_origin.as_compared``), whatever
    stands around and between them."""
    return _A_WORD.findall(prompt_origin.as_compared(text).casefold())


def _tells_waiting(kept: str | None) -> list[_Tell]:
    try:
        return [_Tell(*one) for one in json.loads(kept)] if kept else []
    except (TypeError, ValueError):
        return []


def _tells_in(text: str, told: Sequence[_Tell]) -> list[int]:
    """Which of ``told`` have all their words in ``text``, one after the other."""
    words = _spoken_words(text)
    firsts = {word: _digest_of([word]) for word in set(words)}
    return [
        which
        for which, one in enumerate(told)
        if any(
            firsts[word] == one.first and _digest_of(words[at : at + one.long]) == one.whole
            for at, word in enumerate(words)
        )
    ]


def _is_a_persons(came: Came, found: Prompted) -> bool:
    """Whether a person wrote the prompt ``came``, which its transcript ``found``: at a door of
    rlx's, or at the agent's own."""
    return came.whose == "person" or (came.whose == "typed" and bool(found.by_a_person))


def _hears_a_person(row: FleetAgent) -> bool:
    """Whether ``row`` is one that a person's word lets do more (:func:`asked_by_a_person`)."""
    return row.is_manager or row.is_bossman


def tell_waits(store: ContextStore, row: FleetAgent, text: str) -> None:
    """Another agent's ``text`` is about to be typed at the prompt of ``row``: where that is a
    manager or Bossman, who do some things on a person's word alone, keep it, by its digest, until
    a prompt has come (:func:`_tells_came`) or it was not typed after all (:func:`tell_is_over`).
    A person's own is none (``core.prompt_origin.are_persons``). Never raises: its mark says whose
    it is as well."""
    if not _hears_a_person(row) or row.session_id is None or prompt_origin.are_persons(text):
        return
    if words := _spoken_words(text):
        its = _Tell(len(words), _digest_of(words[:1]), _digest_of(words), _now().timestamp())
        _retell(store, row.session_id, lambda told: [*told, its][-_TELLS_KEPT:])


def tell_is_over(store: ContextStore, session_id: str | None, text: str) -> None:
    """``text`` was not typed at the prompt of ``session_id`` after all, nor queued there: no
    prompt is looked through for it."""
    whole = _digest_of(_spoken_words(text))

    def without(told: list[_Tell]) -> list[_Tell]:
        its = [which for which, one in enumerate(told) if one.whole == whole][-1:]
        return [one for which, one in enumerate(told) if which not in its]

    if session_id is not None:
        _retell(store, session_id, without)


def _tells_came(
    store: ContextStore, session_id: str, words: str | None, at: datetime, *, typed: bool
) -> bool:
    """The prompt ``words`` came to ``session_id`` at ``at``: what it was told until then is waited
    for no longer. Whether ``words`` read as ``typed`` and hold any of that. rlx types as a person
    does, and what it types is known by a mark, which may be gone, or not fit what was sent: a
    tell that lay in the input box, with a person's words after it. Such a prompt is nobody's for
    sure (``unsure``), and the next one is: this is asked once, here, where the words are at hand.
    What never lay in the box, a notice or another session's message, ends no wait. Where what it
    was told cannot be read, it is unsure as well."""
    said = words or ""
    if prompt_origin.only_task_notifications(said) or prompt_origin.is_another_ones(said):
        return False
    holds = True

    def young(one: _Tell) -> bool:
        return at.timestamp() - one.at < _ON_ITS_WAY

    def still(told: list[_Tell]) -> list[_Tell]:
        nonlocal holds
        waiting = [
            one for one in told if not one.past or young(one) or one.long >= _MORE_THAN_A_FEW
        ]
        found = _tells_in(said, waiting)
        holds = bool(found)
        if found:  # what was typed before it has come before it, or never will
            del waiting[: found[-1 if typed else 0] + 1]
        return [one._replace(past=True) for one in waiting if young(one)]

    _retell(store, session_id, still)
    return typed and holds


def _retell(
    store: ContextStore, session_id: str, change: Callable[[list[_Tell]], list[_Tell]]
) -> None:
    """Change what is kept of the tells to ``session_id``, also as another process does."""
    key = TOLD + session_id
    try:
        for _ in range(_LOOKS):
            before = store.get_meta(key)
            told = _tells_waiting(before)
            after = change(told)
            if after == told:
                return
            value = json.dumps(after)
            if before is None and store.set_meta_once(key, value):
                return
            if before is not None and store.compare_meta(key, before, value):
                return
    except Exception:
        _log.debug("what an agent told another was not kept", exc_info=True)


def person_wrote_since(store: ContextStore, session_id: str | None, since: datetime) -> bool:
    """Whether the agent of ``session_id`` has read since ``since`` what a person wrote at its
    prompt, as far as is sure: at one of rlx's doors, or by its transcript's word
    (:func:`_who_typed`). One sent before that and read after it counts, and one that still waits
    does not yet."""
    session = store.get_session(session_id) if session_id is not None else None
    if session is None:
        return False
    for came in reversed(_prompts(store, session.id)):
        if came.whose not in ("person", "typed"):
            continue
        found = _who_typed(session, came)
        if found.is_unread:
            continue
        if (found.read_at or came.at) > since:
            if _is_a_persons(came, found):
                return True
        elif found.read_at is not None:
            return False  # what was sent before it was read before it
    return False


def told_since(store: ContextStore, session_id: str | None, since: datetime) -> bool:
    """Whether the agent of ``session_id`` has read since ``since`` what another agent told it (a
    ``fleet tell``). A tell that a person's press had rlx write is recorded as theirs, and is
    none."""
    session = store.get_session(session_id) if session_id is not None else None
    if session is None:
        return False
    tell = prompt_origin.compose_origin(prompt_origin.AGENT, prompt_origin.TELL)
    for turn in store.turn_metrics(session_id=session.id, limit=_TURNS_READ):
        if turn.origin != tell:
            continue
        found = _who_typed(session, Came(turn.started_at, "other"))
        if not found.is_unread:  # the newest that it has read
            return (found.read_at or turn.started_at) > since
    return False


def may_have_taken_back(store: ContextStore, session_id: str, said: datetime) -> bool:
    """Whether a person has sent ``session_id`` a message since the one they sent at ``said``,
    read or not, whatever it says; also where it cannot be told that a prompt is not theirs."""
    session = store.get_session(session_id)
    return any(
        came.whose == "person"
        or session is None
        or _who_typed(session, came, wait=True).by_a_person is not False
        for came in reversed(_prompts(store, session_id))
        if came.at > said and came.whose in ("person", "typed", "unsure")
    )


class Noted(NamedTuple):
    """A note that may answer a question (:func:`note_came`)."""

    at: datetime
    seq: int


def note_came(store: ContextStore, event: TeamEvent) -> bool:
    """The post ``event`` was just written: keep it for each manager and each agent it names, of a
    project that has, or had, several, whose question its writer can answer: a person
    (``core.prompt_origin.are_persons``), or an agent's own manager. rlx's own notes name no
    session either, whatever person's press they follow, and answer nothing. Whether it names
    one. A note to a role, or to nobody, names none."""
    names = store.manager_names(event.project_id) if event.to_role else []
    if not names:
        return False
    to, theirs = _word(event.to_role), prompt_origin.are_persons(event.text)
    mine = None if theirs else name_of(acting(store, event.session_id))
    if not theirs and mine is None:
        return False
    told: list[str] = []
    if theirs and to in _EVERY_SPELLING:
        told = store.manager_names(event.project_id, open_only=True)
    elif theirs and to in {name.lower() for name in names}:
        told = [name for name in names if name.lower() == to]
    else:
        for project_id in store.manager_projects(event.project_id):
            row = _called(store, project_id, to)
            if row is not None and (theirs or (row.manager == mine and not row.is_manager)):
                told.append(row.label)
    for name in told:
        noted = f"{event.created_at.isoformat()} {event.seq}"
        store.set_meta(ANSWERED.format(event.project_id, name), noted)
    return bool(told)


def noted(store: ContextStore, board_id: str, name: str | None) -> Noted | None:
    """The newest note of those :func:`note_came` kept for ``name`` on that board."""
    at, _, seq = (store.get_meta(ANSWERED.format(board_id, name)) or "").partition(" ")
    try:
        return Noted(datetime.fromisoformat(at), int(seq))
    except ValueError:
        return None


def noted_since(store: ContextStore, board_id: str, name: str | None, since: datetime) -> bool:
    """Whether someone who can answer ``name`` has written it a note on that board since
    ``since`` (:func:`note_came`)."""
    last = noted(store, board_id, name)
    return last is not None and last.at > since


def in_a_persons_turn(store: ContextStore, session_id: str) -> bool:
    """:func:`persons_message`: whether there is one."""
    return persons_message(store, session_id) is not None


def persons_message(store: ContextStore, session_id: str) -> datetime | None:
    """When a person sent the message that the turn ``session_id`` runs now began with, or the
    newest that it has taken in; ``None`` where that turn is none of theirs
    (:func:`persons_messages`)."""
    return next(persons_messages(store, session_id), None)


def persons_messages(store: ContextStore, session_id: str) -> Iterator[datetime]:
    """When a person sent each message that the turn ``session_id`` runs now has read, the newest
    first; none where that turn is none of theirs. A message counts
    from where the transcript has it, which is when the agent read it: one that waits is of no
    turn yet, and what it was sent before says nothing of it. rlx's own first line starts none,
    nor do its notes, whoever ran the command and whatever the turn is recorded as
    (:func:`prompt_came`); nor does the agent's own schedule, which its transcript is asked for
    here (``AgentTranscript.who_typed``). What the turn takes in while it runs, a notice or
    another agent's message, leaves it theirs."""
    session = store.get_session(session_id)
    if session is None:
        return
    turns = store.turn_metrics(session_id=session_id, limit=_TURNS_READ)
    prompts = _newest(store, session_id, turns)
    for back, came in enumerate(reversed(prompts), 1):
        if came.whose == "others":
            return  # any of them may have begun a turn
        found = _who_typed(session, came, wait=True)
        if found.is_unread:
            continue
        if _is_a_persons(came, found):
            began = {one.at for one in prompts[-back:]}
            if not _runs_since(session, found.read_at or came.at, began, turns):
                return
            yield came.at
        elif found.opened_a_turn is not False:
            return


def _runs_since(
    session: TeamSession, read: datetime, began: Collection[datetime], turns: Sequence[TurnMetric]
) -> bool:
    """Whether the turn that took in at ``read`` the first of the prompts that ``began`` a row
    each runs still. A ``Stop`` closes the newest row that is open, which may be that of one that
    waits: what tells is whether any closed since, not which."""
    if not turns:  # the captain's are not recorded: its state is, as of its last prompt or Stop
        over = session.state == "waiting" and session.last_seen_at >= read
        return session.ended_at is None and not over
    # A row that none of them began is a Stop that kept the agent going, or an older rlx's.
    return any(turn.started_at in began for turn in turns) and not any(
        (turn.ended_at is not None and turn.ended_at >= read)
        or (turn.started_at > read and turn.started_at not in began)
        for turn in turns
    )


def asked_by_a_person(store: ContextStore, session_id: str | None = None) -> bool:
    """Whether a person asked for what this command does, which only a person decides (MM0, 8):
    they run it themselves, or a manager, or Bossman, runs it in a turn a person's own words
    started (:func:`in_a_persons_turn`). Never so in a turn a wake, another agent's message, a
    schedule or rlx started, for any other agent, or where no turn is recorded."""
    row = acting(store, session_id)
    if row is None:
        return session_id is None and prompt_origin.origin_sender() == prompt_origin.HUMAN
    if not _hears_a_person(row) or row.session_id is None:
        return False
    return in_a_persons_turn(store, row.session_id)


WRITE_IT_AGAIN: Final = "ask your person to write it again, as plain text"
"""What helps where rlx cannot tell whether a message is a person's, or read it."""


def a_persons(store: ContextStore, why: str, session_id: str | None = None) -> str:
    """The refusal ``why`` of what only a person decides (:func:`asked_by_a_person`), to who runs
    the command; and where that is one they may have asked to, and rlx cannot tell whether the
    message it was sent is theirs, that it cannot and what helps."""
    row = acting(store, session_id)
    if row is None or row.session_id is None or not _hears_a_person(row):
        return why
    if not _in_doubt(store, row.session_id):
        return why
    return (
        f"{why}. rlx cannot tell whether your person wrote the last message you were sent: "
        f"{WRITE_IT_AGAIN}"
    )


def _in_doubt(store: ContextStore, session_id: str) -> bool:
    """Whether the newest message that ``session_id`` has read, notices and what else its turn took
    in aside, may be a person's, and that cannot be told."""
    session = store.get_session(session_id)
    turns = store.turn_metrics(session_id=session_id, limit=_TURNS_READ)
    for came in reversed(_newest(store, session_id, turns)):
        found = _who_typed(session, came)
        if found.is_unread or (came.whose == "other" and found.opened_a_turn is False):
            continue
        return came.whose == "unsure" or (came.whose == "typed" and found.by_a_person is None)
    return False


A_PERSONS: Final = (
    "adding a manager is a person's decision: a manager does it only in a turn that a person's "
    "own message started, and no other agent does"
)
"""Why a command adds no manager (MM0, 8)."""

BACK_IS_A_PERSONS: Final = (
    "was stopped, and starting a manager again is a person's decision, as adding one is: a "
    "manager does it only in a turn that a person's own message started, and no other agent does"
)
"""Why a command starts a stopped manager not again, after its name."""


def _refusal(row: FleetAgent, owner: str, what: str) -> NotYours:
    """``row`` is not ``owner``'s, and ``what`` is. A manager asks the other one; an agent asks
    its own, which every agent can write to and which talks to the others."""
    ask = owner if row.is_manager else row.manager
    whom = f"{owner!r}" if row.is_manager else f"your manager, {ask!r}, to ask {owner!r}"
    whose = f"{owner!r} is a manager itself" if what == owner else f"{what} belongs to {owner!r}"
    return NotYours(
        f"{whose}, and {who(row)}: a manager and its agents change only their own — ask {whom}"
        + prog.shell_advice(f': `{prog.word()} note "…" --to {ask}`')
    )


def _others(row: FleetAgent | None, owner: str | None) -> str | None:
    """``owner`` where it is another manager than the acting ``row``'s own."""
    if row is None or row.manager is None or owner in (None, PROJECT_BOARD, row.manager):
        return None
    return owner


def who(row: FleetAgent) -> str:
    """The agent that asks, as a refusal says it: ``you are 'docs'``, or ``coder-2 belongs to
    'docs'``. The names are quoted: one of them is ``manager``."""
    return f"you are {row.label!r}" if row.is_manager else f"{row.label} belongs to {row.manager!r}"


A_PERSONS_WORD: Final = (
    f"is a person's decision: {BOSSMAN} does it only in a turn that their own message started"
)
"""Why Bossman does nothing to a manager by itself, after what it asked for."""


def refuse_agent(
    store: ContextStore,
    project_id: str,
    label: str,
    session_id: str | None = None,
    *,
    tells: bool = False,
) -> None:
    """Refuse (:class:`NotYours`) a command of one manager, or of its agent, on the agent
    ``label`` of another of the project's several managers; and Bossman's on any but a manager.
    ``tells``: it only writes to it, which Bossman does unasked, and anyone does to Bossman."""
    bossman = bossman_acting(store, session_id)
    if bossman is not None:
        _refuse_bossmans(store, bossman, project_id, label, session_id)
        if not tells and not asked_by_a_person(store, session_id):
            raise NotYours(a_persons(store, f"that {A_PERSONS_WORD}", session_id))
        return
    if label == BOSSMAN and not tells:
        row = acting(store, session_id)
        head = store.fleet_agent_by_label(project_id, label, live_only=False)
        if row is not None and head is not None and head.is_bossman:
            raise NotYours(f"{BOSSMAN} is its person's to start and to stop, and no agent's")
    row = one_of_several(store, session_id)
    if row is None or row.project_id != project_id:
        return
    opened = {board.name for board in store.manager_boards(project_id)}
    agent = store.fleet_agent_by_label(project_id, label, live_only=False)
    owner = _others(row, agent.manager if agent is not None else None)
    if owner in opened:  # one whose board is closed has nothing left to be asked
        raise _refusal(row, owner, label)


def refuse_dismiss(
    store: ContextStore, project_id: str, label: str, session_id: str | None = None
) -> bool:
    """Refuse (:class:`NotYours`) to close a question in the window of the agent ``label``
    (``rlx fleet dismiss``) to all but a person, Bossman for the agents of its project, and a
    manager for its own; to those two their own window as well. Whether an agent asks."""
    row = acting(store, session_id)
    if row is None:
        return False
    agent = store.fleet_agent_by_label(project_id, label, live_only=True)
    if agent is not None and agent.id == row.id:
        raise NotYours("that is your own window: its question is your person's to answer")
    if row.project_id != project_id or not (row.is_manager or row.is_bossman):
        raise NotYours("closing a question is the manager's of that agent: tell it")
    if row.is_manager:
        refuse_agent(store, project_id, label, session_id)
    return True


def refuse_restart(
    store: ContextStore, project_id: str, label: str, session_id: str | None = None
) -> None:
    """:func:`refuse_agent`, for a restart. A manager that was stopped, in a project with several
    or on a board that closed, comes back as one is added (MM0, 8): when a person asks
    (:func:`asked_by_a_person`), and then by any manager they asked."""
    from aisquare.services import fleet  # lazy: fleet imports this module

    agent = store.fleet_agent_by_label(project_id, label, live_only=False)
    if agent is not None and agent.is_manager and fleet.stopped_for_good(agent):
        opened = [board.name for board in store.manager_boards(project_id)]
        if opened and opened != [name_of(agent)]:
            if not asked_by_a_person(store, session_id):
                raise NotYours(a_persons(store, f"{label} {BACK_IS_A_PERSONS}", session_id))
            return
    refuse_agent(store, project_id, label, session_id)


def refuse_a_persons(
    store: ContextStore, project_id: str, doing: str, session_id: str | None = None
) -> None:
    """Refuse (:class:`NotYours`) one of a project's several managers, or its agent, what changes
    the project for all of them: its name, its pause, how its managers are woken. Bossman, but
    where its person asks for it."""
    if bossman_acting(store, session_id) and not asked_by_a_person(store, session_id):
        raise NotYours(a_persons(store, f"{doing} {A_PERSONS_WORD}", session_id))
    row = one_of_several(store, session_id)
    if row is None or row.project_id != project_id:
        return
    others = [one.name for one in store.manager_boards(project_id) if one.name != row.manager]
    if others:
        raise NotYours(
            f"{doing} is a person's to do: the project has other managers "
            f"({', '.join(others)}), and {who(row)}"
        )


class Own(NamedTuple):
    """The agents a command that acts on every agent is kept to, run by one of a project's
    several managers or by its agent: those of ``manager``, in ``project_id``. A person's is kept
    to none."""

    project_id: str
    manager: str

    def has(self, row: FleetAgent) -> bool:
        """Whether the command acts on ``row``: its own, or another project's, whose managers
        this one is none of."""
        return row.project_id != self.project_id or (row.manager or name_of(row)) == self.manager


def refuse_all_managers(store: ContextStore, session_id: str | None = None) -> None:
    """Refuse (:class:`NotYours`) one of several managers, or its agent, a command on the agents
    of every manager (``--all-managers``): none can stop another's (MM0, D)."""
    only = own_agents(store, session_id)
    row = one_of_several(store, session_id) if only is not None else None
    if only is not None and row is not None:
        raise NotYours(
            f"every manager's agents are a person's to do this to, and {who(row)}: with none "
            f"named, it acts on those of {only.manager!r}"
        )


def own_agents(store: ContextStore, session_id: str | None = None) -> Own | None:
    """Which agents alone a command run by :func:`acting` acts on; ``None``, on all."""
    row = one_of_several(store, session_id)
    if row is None or row.manager is None:
        return None
    names = {board.name for board in store.manager_boards(row.project_id)}
    return Own(row.project_id, row.manager) if names - {row.manager} else None


def refuse_whole_project(
    store: ContextStore,
    project_ids: Iterable[str] | None,
    doing: str,
    session_id: str | None = None,
) -> None:
    """Refuse (:class:`NotYours`) what one of several managers, or its agent, would do to every
    agent of its project (``project_ids``; ``None`` for every project), the others' too. Not
    where a manager's person asked it to (:func:`asked_by_a_person`)."""
    several = store.projects_with_several_managers()
    row = acting(store, session_id) if several else None
    if row is None or asked_by_a_person(store, session_id):
        return
    touched = [one for one in several if project_ids is None or one in set(project_ids)]
    if touched and (row.project_id not in touched or not row.manager):
        why = (
            f"{doing} every agent of a project with several managers is a person's to do, and "
            f"{row.label} is none of its managers' agents"
        )
        raise NotYours(a_persons(store, why, session_id))
    if row.project_id not in touched:
        return
    others = [one.name for one in store.manager_boards(row.project_id) if one.name != row.manager]
    if others:
        why = (
            f"{doing} the whole project is a person's to do: it has other managers "
            f"({', '.join(others)}), and {who(row)} — name each agent of {row.manager!r} instead"
        )
        raise NotYours(a_persons(store, why, session_id))


def not_its_task(
    store: ContextStore, project_id: str, task: TeamTask, session_id: str | None
) -> NotYours | None:
    """Why the agent a command is run by gets nothing started for ``task``, another manager's
    than its own, though it may hold it: whom it asks. ``None`` for a person, and for an agent
    that is no manager's of ``project_id``: they may move the task."""
    row = acting(store, session_id)
    owner = _others(row, task.manager)
    if row is None or owner is None or row.project_id != project_id:
        return None
    return _refusal(row, owner, f"task #{task.number}" if task.number else f"task {task.id}")


def refuse_task(store: ContextStore, task: TeamTask, session_id: str | None) -> None:
    """Refuse (:class:`NotYours`) a change to ``task`` by another manager than its own, or by
    another's agent, and any by Bossman. Whoever holds its claim may always go on with it."""
    refuse_bossman(store, "changing a task", session_id)
    if task.manager in (None, PROJECT_BOARD):
        return
    row = acting(store, session_id)
    owner = _others(row, task.manager)
    if row is None or owner not in {one.name for one in store.board_managers(task.project_id)}:
        return  # nobody else's: a board that is closed has no one left to ask
    if task.claimed_by is not None and task.claimed_by in (session_id, row.session_id):
        return
    raise _refusal(row, owner, f"task #{task.number}" if task.number else f"task {task.id}")


PERSONS_THROUGH: Final = f"Your person, through {BOSSMAN}"
PASTED_THROUGH: Final = f"Pasted by your person, through {BOSSMAN}"
ITS_OWN: Final = f"{BOSSMAN} asks, not your person"
MORE_THROUGH: Final = f"Your person says more on this, through {BOSSMAN}"
DECIDED_THROUGH: Final = f"Your person decided this, through {BOSSMAN}"
_PLAIN_WORD: Final = re.compile(r"[^\W_]+")


def _plain_words(text: str) -> list[str]:
    return _PLAIN_WORD.findall(text.casefold())


_SIGNED: Final = [
    _plain_words(text)
    for text in (PERSONS_THROUGH, PASTED_THROUGH, ITS_OWN, MORE_THROUGH, DECIDED_THROUGH)
]
"""How what Bossman passes on begins, by its words: rlx says there whose word it is
(``services.bossman``)."""
_SIGNED_IN: Final = max(map(len, _SIGNED))
_LISTED: Final = re.compile(r"(?:[\W_]+|\d+|(?:[a-z]|[ivx]+)(?=[.)\]]))+", re.IGNORECASE)
"""What a line of a list, a quote or a heading begins with, before its words: ``> ``, ``1. ``,
``b) ``."""


def opens_with_a_persons(text: str) -> bool:
    """Whether ``text`` opens with what a person said through Bossman: no agent else writes so."""
    return text.startswith((PERSONS_THROUGH, PASTED_THROUGH))


def reads_as_signed(text: str) -> bool:
    """Whether a line of ``text`` begins with the words by which rlx says whose word it is, whatever
    stands around and between them, a line break too. The lines are those it has as it is, and
    those that are left once what has no width is out of it."""
    kept = prompt_origin.as_kept
    for lines in ([kept(line) for line in text.splitlines()], kept(text).splitlines()):
        for at, line in enumerate(lines):
            said = _plain_words(" ".join([line[_begins(line) :], *lines[at + 1 : at + _SIGNED_IN]]))
            if any(said[: len(signed)] == signed for signed in _SIGNED):
                return True
    return False


def _begins(line: str) -> int:
    marked = _LISTED.match(line)
    return marked.end() if marked is not None else 0


def refuse_as_signed(store: ContextStore, text: str, session_id: str | None) -> None:
    """Refuse (:class:`NotYours`) an agent ``text`` that reads as what Bossman passes on: who gets
    it would take it for a person's word. A person writes what they like, from the phone too,
    whoever started its server (``prompt_origin.sends_for_a_person``)."""
    if not reads_as_signed(text) or prompt_origin.sends_for_a_person():
        return
    if acting(store, session_id) is not None:
        raise NotYours(f"only {BOSSMAN} passes on what a person said: write as you")


def refuse_note(
    store: ContextStore,
    board_id: str,
    to_role: str | None,
    session_id: str | None,
    *,
    text: str = "",
    passed_on: bool = False,
) -> None:
    """Refuse (:class:`NotYours`) a post by one manager, or its agent, to the agent of another:
    it is asked of its manager. A post to a manager is how they talk. And any of Bossman's own:
    what it writes to a manager says whose word it is, which only a tell of its does
    (``passed_on``: this is one, for a manager that is busy); nor may another's ``text`` read as
    that. A post by an agent whose record cannot be read goes on."""
    own = not passed_on
    bossman = _if_read(lambda: bossman_acting(store, session_id), session_id) if own else None
    if bossman is not None:
        raise NotYours(
            f"you are {BOSSMAN}, and post nothing on the board: write to the manager itself, which "
            "is then told whose word it is" + _pass_it_on(store, bossman)
        )
    if own:
        refuse_as_signed(store, text, session_id)
    to = _word(to_role)
    opened = {board.name for board in store.board_managers(board_id)}
    if not to or not opened:
        return
    row = acting(store, session_id)
    if row is None:
        return
    agent = _called(store, row.project_id, to)
    if agent is None or agent.is_manager:
        return
    owner = _others(row, agent.manager)
    if owner in opened:
        raise _refusal(row, owner, to)


def _word(to_role: str | None) -> str:
    return (to_role or "").strip().lower()


_A_SESSION: Final = re.compile(r"[0-9a-z_-]{8,}")
"""A word that may be a session's id, or the start of one long enough to name it: eight
characters, as every list shows it."""


def _called(store: ContextStore, project_id: str, to: str) -> FleetAgent | None:
    """The project's agent a post to ``to`` names, running or paused (auto-stop's park, the
    owner's pause: it reads it when it is back): by its label, else by its session's id."""
    row = store.fleet_agent_by_label(project_id, to, live_only=False)
    if row is None and _A_SESSION.fullmatch(to):
        try:
            session = store.get_session(to)
        except AmbiguousIdError:
            return None
        row = store.last_fleet_agent_for_session(session.id) if session is not None else None
        if row is not None and row.project_id != project_id:
            return None
    if row is None or (row.ended_at is not None and row.paused_at is None):
        return None
    return row


def by_name(
    store: ContextStore, board_id: str, to_role: str | None, writer: str | None
) -> tuple[str, str] | None:
    """One of several managers that a post on ``board_id`` names by its session's id: its name,
    and the board it is told on, by which its readers find it; ``None`` for any other word. The
    board is said too: from an agent, ``manager`` alone means its own (``writer``'s)."""
    to = _word(to_role)
    opened = {board.name: board.project_id for board in store.board_managers(board_id)}
    if not to or not opened or to in {name.lower() for name in opened}:
        return None
    for project_id in dict.fromkeys(opened.values()):
        row = _called(store, project_id, to)
        name = name_of(row)
        if row is not None and name in opened and row.label.lower() != to:
            own = _row_of(store, writer)
            return name, name if own is not None and own.manager == name else PROJECT_BOARD
    return None


def as_named(store: ContextStore, board_id: str, to_role: str | None) -> str | None:
    """``to_role``, in the letters of the one of several managers it names in others."""
    to = _word(to_role)
    names = (board.name for board in store.board_managers(board_id))
    return next((name for name in names if name.lower() == to), to_role)


_SOMEONE_ELSE: Final = frozenset(
    {"all", "captain", "everyone", "human", "owner", "parent", "person", "user"}
)
"""Whom a post may be for that is no agent of the project's: a person, the captain, the parent
project's manager."""


def unheard(store: ContextStore, event: TeamEvent) -> str | None:
    """Why nobody reads the post ``event`` now, and whom to write to instead, for the command that
    wrote it, in a project that has, or had, several managers. ``None`` where someone does, and
    in a project that never had another manager, which reads all of the board whoever it names."""
    to = _word(event.to_role)
    if not to or to in _SOMEONE_ELSE:
        return None
    opened = store.board_managers(event.project_id)
    left = store.manager_names(event.project_id, open_only=True)
    closed = next((n for n in _closed_names(store, event.project_id) if n.lower() == to), None)
    if closed is not None and _called(store, event.project_id, to) is None:
        return f"{closed} has stopped, and its board is closed: write to {' or '.join(left)}"
    if to in _EVERY_SPELLING and not opened and len(left) == 1:
        return f"one manager is left: write to {left[0]}"
    if not opened or to in _EVERY_SPELLING:
        return None
    names = [board.name for board in opened]
    named = event.manager if to == MANAGER and event.manager in names else to
    if named in names or to == MANAGER:
        project_id = next((one.project_id for one in opened if one.name == named), None)
        if project_id is None or store.fleet_agent_by_label(project_id, str(named)) is not None:
            return None
        return f"{named} is not running: it reads this when it is back"
    there: list[str] = []
    for project_id in dict.fromkeys(board.project_id for board in opened):
        row = _called(store, project_id, to)
        if row is not None:
            waits = row.ended_at is not None and not _parked(store, row)
            return f"{to} is paused: it reads this when it is resumed" if waits else None
        for one in store.fleet_agents(project_id, live_only=True):
            reader = event.manager in (None, PROJECT_BOARD) or one.manager in (None, event.manager)
            if reader and one.role.lower() == to:
                return None
            if reader and not one.is_manager:
                there.append(one.label)
    for session in store.team_sessions(event.project_id):  # one started by hand reads all of it
        by_hand = store.last_fleet_agent_for_session(session.id) is None
        if session.ended_at is None and to in (session.role.lower(), session.label) and by_hand:
            return None
    agents = f", or an agent ({', '.join(there)})" if there else ""
    return f"nobody here is called {to}: write to a manager ({', '.join(names)}){agents}"


def _parked(store: ContextStore, row: FleetAgent) -> bool:
    from aisquare.services import fleet  # lazy: fleet imports this module

    return fleet.auto_parked(store, row) is not None


def to_every_manager(to_role: str | None) -> bool:
    """Whether a post is addressed to all the managers of its project."""
    return _word(to_role) in _EVERY_SPELLING


def for_these(names: Iterable[str]) -> dict[str, object]:
    """The ``meta`` of a post to :data:`EVERY_MANAGER` that wakes only ``names``."""
    return {FOR_META: sorted(names)}


def at_work(store: ContextStore, project_id: str) -> list[str]:
    """The project's managers that have work: a live agent of their own, or a task being done or
    checked on their board. All of them when none has, so a line for them is lost on nobody; and
    not one that was stopped, or takes on nothing new because it wraps up, while another is
    there to read it."""
    from aisquare.services import fleet  # lazy: fleet imports this module

    opened = store.manager_boards(project_id)
    heads = store.fleet_label_heads(project_id)
    stopped = {name_of(row) for row in heads if row.is_manager and fleet.stopped_for_good(row)}
    up = [board for board in opened if board.name not in stopped] or opened
    there = [board for board in up if board.wrapping_since is None] or up
    busy = {row.manager for row in heads if not row.is_manager and row.ended_at is None}
    names = [
        board.name
        for board in there
        if board.name in busy
        or store.has_team_task_in(board.board_id, _IN_HAND, managers=(board.name,))
    ]
    return names or [board.name for board in there]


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


def waiting_on(store: ContextStore, task: TeamTask, event: TeamEvent) -> dict[str, list[TeamTask]]:
    """The open tasks on managers' boards that needed ``task``, whoever's it was, now closed, by
    their manager: each is told, but one that ``event``, the line that says it is closed, is
    for already, or that closed it itself."""
    opened = {board.name for board in store.board_managers(task.project_id)}
    if not opened:
        return {}
    only = (event.meta or {}).get(FOR_META)
    told = set(map(str, only)) if isinstance(only, list) else {event.manager or ""}
    told.add(name_of(_row_of(store, event.session_id)) or "")
    found: dict[str, list[TeamTask]] = {}
    for other in store.team_tasks_in(task.project_id, OPEN):
        if task.id in other.needs and other.manager in opened - told:
            found.setdefault(other.manager or "", []).append(other)
    return found


def takes(store: ContextStore, task: TeamTask, session_id: str | None) -> str | None:
    """The manager whose board ``task`` goes on as the agent a command is run by (:func:`acting`)
    claims it: its own, for a task on the project board, or on one that is closed. ``None``: it
    stays where it is, as it does where the agent's record cannot be read: the claim stands."""
    if task.manager is None:
        return None
    row = _if_read(lambda: acting(store, session_id), session_id)
    return _taken_by(store, task, row.manager if row is not None else None)


def _taken_by(store: ContextStore, task: TeamTask, manager: str | None) -> str | None:
    if manager is None or task.manager in (None, manager):
        return None
    opened = {board.name for board in store.board_managers(task.project_id)}
    return manager if manager in opened and task.manager not in opened else None


def started_for(store: ContextStore, task: TeamTask, agent: FleetAgent) -> TeamTask:
    """``agent`` was started for ``task``: one on the project board is its manager's now. Not
    one that another manager, or its agent, has taken since ``task`` was read. The task as it
    is then."""
    name = _taken_by(store, task, agent.manager)
    if name is None:
        return task
    return store.set_task_manager(task.id, name, only_from=task.manager)


def in_the_open(store: ContextStore, task: TeamTask) -> TeamTask:
    """``task``, put where a manager reads it, when it is open again on a board that is closed:
    on the project board; with one manager left, on nobody's, as all of its project is."""
    if task.manager in (None, PROJECT_BOARD) or task.status not in OPEN:
        return task
    named = {board.name for board in store.board_managers(task.project_id)}
    if task.manager in named:
        return task
    if not named and task.manager not in _closed_names(store, task.project_id):
        return task
    return store.set_task_manager(task.id, PROJECT_BOARD if named else None)


def _closed_names(store: ContextStore, board_id: str) -> set[str]:
    """The managers whose boards on team board ``board_id`` are closed."""
    return set(store.manager_names(board_id)) - set(store.manager_names(board_id, open_only=True))


def _put_in_the_open(store: ContextStore, opened: Sequence[ManagerBoard]) -> None:
    """Move what is open on a closed board of a project with several managers to the project
    board, and say so once, to every manager with work: an older release reopened it, which
    knows no boards. Those ``opened`` are the project's open ones."""
    board_id, project_id = opened[0].board_id, opened[0].project_id
    closed = _closed_names(store, board_id)
    if not closed:
        return
    left = [task for task in store.team_tasks_in(board_id, OPEN) if task.manager in closed]
    if not left:
        return
    from aisquare.services import fleet, team  # lazy: both import this module

    said = ", ".join(
        f"{f'#{task.number}' if task.number else task.id} {task.title} ({task.manager}'s)"
        for task in left
    )
    for task in left:
        store.set_task_manager(task.id, PROJECT_BOARD)
    are = "are open, and their" if len(left) > 1 else "is open, and its"
    team.watch_event(
        board_id,
        f"{said} {are} manager's board is closed: on the project board now, for one of you",
        project_id=project_id,
        to=no_ones(store, project_id),
    )
    fleet.nudge_manager(project_id, reason="open_on_a_closed_board", board=board_id)


def settle(store: ContextStore, project_id: str, now: datetime) -> list[str]:
    """Close the board of each of the project's several managers that is done with: a person
    stopped the manager, no agent of its runs or is paused, and no task on it is open. The last
    one stays, so a project is back to one manager with everything on its board. The names
    closed.

    Never by itself: only a stop ends a manager (``stopped``, on rlx's word), and one that
    crashed, or is paused, comes back to its board. What is open on one closed before goes to
    the project board (:func:`_put_in_the_open`). What a closed board says is history from here
    on: no manager's unread news (``store.events_since``'s ``closed_boards``)."""
    from aisquare.services import fleet  # lazy: fleet imports this module

    opened = store.manager_boards(project_id)
    if len(opened) < 2:
        return []
    _put_in_the_open(store, opened)
    heads = store.fleet_label_heads(project_id)
    down = {row.label for row in heads if row.is_manager and _is_gone(store, row, now)}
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


def _is_gone(store: ContextStore, row: FleetAgent, now: datetime) -> bool:
    """Whether a stop ended the manager ``row``, as the board says it (``agent_exited``), and not
    a restart or a move to another account: those end it too, say nothing until it runs again,
    and what is said when that failed is no stop of a person's. One no line tells of, some
    minutes on, is one a person stopped after it had ended."""
    from aisquare.services import fleet  # lazy: fleet imports this module

    if not fleet.stopped_for_good(row) or row.ended_at is None:
        return False
    if row.session_id is None:
        return True
    said = _exit_said(store, row)
    if said is None:
        return now - row.ended_at > fleet.HANDOVER_GRACE
    return not (said.meta or {}).get("why")


def _exit_said(store: ContextStore, row: FleetAgent) -> TeamEvent | None:
    """The line on the board that says that ``row`` has ended (``agent_exited``)."""
    if row.session_id is None or row.ended_at is None:
        return None
    session = store.get_session(row.session_id)
    return store.newest_session_event(
        session.project_id if session is not None else row.project_id,
        row.session_id,
        "agent_exited",
        since=row.ended_at,
    )


def has_gone(project_id: str, name: str) -> bool:
    """Whether the manager ``name`` has ended, for a screen that says so: not one that is paused,
    nor one that a restart or a move to another account stopped and starts again."""
    return gone_row(project_id, name) is not None


def gone_row(project_id: str, name: str) -> FleetAgent | None:
    """The last row of the manager ``name`` where it :func:`has_gone`: what a restart starts
    again, its conversation with it. One whose restart, or move, stopped it and could not start
    it has gone from the moment that is said, though no stop closes its board (:func:`_is_gone`)."""
    from aisquare.services import fleet  # lazy: fleet imports this module

    with store_session() as store:
        row = store.fleet_agent_by_label(project_id, name, live_only=False)
        if row is None or row.ended_at is None or row.paused_at is not None:
            return None
        ended = (
            not fleet.stopped_for_good(row)
            or _is_gone(store, row, datetime.now(tz=UTC))
            or _exit_said(store, row) is not None
        )
        return row if ended else None


def lost_managers(rows: Iterable[FleetAgentStatus], now: datetime | None = None) -> list[str]:
    """The managers among ``rows`` whose window is gone while nothing says that they ended, by
    name: a restart starts each again. Not one whose window a stop or a hand-over in flight has
    just closed, nor one out of reach on another tmux server."""
    from aisquare.services import fleet  # lazy: fleet imports this module

    at = now or datetime.now(tz=UTC)
    return [
        row.agent.label
        for row in rows
        if row.agent.is_manager
        and row.state == "lost"
        and not row.held
        and not fleet._handed_over(row.agent, row.session, at)
    ]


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


def given(project: ProjectInfo, name: str | None = None) -> tuple[str, Part | None]:
    """The manager ``name``, open or closed, and what it was given to do; ``None`` for one that
    was given nothing: a project's first has all of it. With no name, the manager whose window,
    or whose agent's, asks. ``ValueError`` where that is nobody, or no manager's name."""
    with store_session() as store:
        known = {one.name: one for one in store.manager_boards(project.id, open_only=False)}
        if known and name is None:
            row = acting(store)
            if row is not None and row.project_id == project.id:
                name = row.manager or name_of(row)
        elif not known:
            seated = (one for one in store.fleet_label_heads(project.id) if one.is_manager)
            only = next((one.label for one in seated), MANAGER)
            if name in (None, only):
                return only, None
    names = ", ".join(known) or only
    if name is None:
        raise ValueError(f"this project has several managers — say whose: {names}")
    if name not in known:
        raise ValueError(f"no manager called {name!r}: there is {names}")
    board = known[name]
    return name, Part(board.work or "", board.brief) if board.brief else None


def whose(manager: str | None) -> str:
    """Whose a task is, in the words of a list a person or an agent reads: its manager's name,
    the project board's, or nothing."""
    return "project board" if manager == PROJECT_BOARD else manager or ""


def several_on(board_id: str) -> bool:
    """Whether the tasks on team board ``board_id`` say whose they are: a project of it has
    several managers."""
    with store_session() as store:
        return bool(store.board_managers(board_id))


def of_sessions(board_id: str, session_ids: Iterable[str]) -> dict[str, str | None] | None:
    """Each agent's manager by its session, for a board that shows whose everything is: ``None``
    where a project has one manager, and nothing says so. A session no fleet started has none."""
    with store_session() as store:
        if not store.board_managers(board_id):
            return None
        return store.session_managers(set(session_ids))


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


YOUR_ANSWER: Final = "your answer"
"""What a manager that wraps up waits for once it has asked its person something, in the words of
``FleetAgentStatus.wrapping``: a need of that person's (``needs.ANSWER``)."""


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


def addressed(store: ContextStore, event: TeamEvent, *, wakes: bool) -> TeamEvent:
    """``event``, about to be written, on the board it belongs on (:func:`owner_of_event`, where
    its writer did not say), and with whom it is for, where that board is no one manager's and it
    names nobody: its writer's manager, else every manager with work (:data:`FOR_META`). So news
    that ``wakes`` a project's one manager wakes at least one of several. What a person posts
    and addresses to nobody is for the board alone (MM0, A), and so is what happens to Bossman:
    the managers go on without it."""
    manager = event.manager or owner_of_event(
        store,
        event.project_id,
        event.kind,
        session_id=event.session_id,
        task_id=event.task_id,
        to_role=event.to_role,
    )
    opened = store.board_managers(event.project_id)
    if not opened or manager in {board.name for board in opened}:
        return event.model_copy(update={"manager": manager})
    if manager is not None:
        manager = PROJECT_BOARD  # its own, or one that is closed
    posted = event.session_id is None and event.kind in _NOTES
    meta = event.meta
    if wakes and not posted and not _word(event.to_role):
        row = _row_of(store, event.session_id)
        its = row is None or row.project_id == opened[0].project_id
        if its and not (row is not None and row.is_bossman):
            own = row.manager if row is not None else None
            named = own in {board.name for board in opened}
            names = [own] if own and named else at_work(store, opened[0].project_id)
            meta = {**(meta or {}), **for_these(names)}
    return event.model_copy(update={"manager": manager, "meta": meta})


def _row_of(store: ContextStore, session_id: str | None) -> FleetAgent | None:
    """The fleet row a line's writer ran as, ``None`` for a person's and one that cannot be
    read."""
    if session_id is None:
        return None
    return _if_read(lambda: store.last_fleet_agent_for_session(session_id), session_id)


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
    person's and Bossman's on the project board. What Bossman writes to a manager is on that
    one's own, as its answer is: no other reads it. A closed board is nobody's: what would go
    there is on the project's."""
    open_boards = store.board_managers(board_id)
    if not open_boards:
        return None
    row = _row_of(store, session_id)
    if row is not None:
        open_boards = [board for board in open_boards if board.project_id == row.project_id]
        if not open_boards:
            return None  # another project's agent, on a hub: its project has one manager
    names = {board.name for board in open_boards}
    own = row.manager if row is not None and row.manager in names else None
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
            return task.manager if task.manager in names else PROJECT_BOARD
    if own is not None:
        return own
    if row is not None and row.is_bossman:
        return PROJECT_BOARD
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
    if row is not None and row.is_bossman:
        named = (board.name for board in open_boards if board.name.lower() == to)
        return next(named, None)
    if to == MANAGER or any(board.name.lower() == to for board in open_boards):
        return PROJECT_BOARD
    for project_id in dict.fromkeys(board.project_id for board in open_boards):
        agent = _called(store, project_id, to)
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
    if named is None and not store.manager_names(board_id):
        return None  # it has never had several: who reads it is not asked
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


def _is_for(event: TeamEvent, seat: Seat) -> bool | None:
    """Whether ``event`` says it is for the manager in ``seat`` (:data:`FOR_META`); ``None``
    where it says of nobody. Once none of those it names is there, it is for whoever is."""
    only = event.meta.get(FOR_META) if event.meta is not None else None
    if not isinstance(only, list):
        return None
    return seat.name in only or not {seat.name, *seat.others} & set(map(str, only))


def concerns(event: TeamEvent, seat: Seat | None) -> bool | None:
    """Whether ``event``, on a board the manager in ``seat`` reads, is that manager's to act on.
    ``None``: as in a project with one manager, by its kind and whom it names
    (``team.wake_class``); so is all that is on its own board or says no manager, and news on
    the project board that is for it (:func:`addressed`). On the project board else: ``True``
    when it names the manager, or all of them, else ``False``."""
    if seat is None:
        return None
    to = _word(event.to_role)
    if event.manager == seat.name or not seat.others:
        return True if to == seat.name.lower() else None
    its = _is_for(event, seat)
    if event.manager is None:
        return False if its is False and not to else True if to == seat.name.lower() else None
    if event.manager != PROJECT_BOARD:
        return False
    if to in _EVERY_SPELLING:
        return its is not False
    if not to:
        return None if its else False
    if to == MANAGER and MANAGER not in (seat.name, *seat.others):
        return True  # no manager has that name now: whoever is there reads it
    return to == seat.name.lower()
