"""A wake that something in an agent's window holds back is told of after 15 minutes (NW2).

rlx wakes an agent that waits by typing one line at its prompt, and types into no window where a
person's draft or a question stands. So the wake is held, and tried again every few seconds until
the window is free, which can be never: Claude Code's session survey held a manager's for 36 hours,
and a night of results with it, while nothing said so.

- :func:`look`, after the pass that sends held wakes, finds the ones that still stand after
  :data:`AFTER`. A manager and Bossman are found by the news they have not read, whatever kept the
  wake from them, any other agent by the mark its wake leaves (``fleet.NUDGE_DEFERRED``).
- Who hears of it, once for each: the agent's manager, by a note, where one can take it; of a
  manager's own and Bossman's, and where none can, the person: :func:`with_the_person` is what a
  listing says then, a need like any other (``services.needs``), gone once the wake went out. Where
  the manager that was told is gone, or the wake is still held :data:`AFTER` later, the person too.
- That an agent has had all its wakes of an hour is told once while it lasts, hour after hour
  (:data:`LASTS`), and no person is called for it where a manager was told: two agents that thank
  one another have come to rest.

Nothing is told of a wake that waits for what somebody chose (a schedule, a paused fleet), or whose
agent is at work or at a question of its own, of which others tell. No key is pressed and nothing is
typed here.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, NamedTuple

from aisquare.core.agent_adapters import recorded_adapter
from aisquare.core.store import ContextStore, store_session
from aisquare.models import FleetAgent, FleetAgentStatus, ProjectInfo, TeamSession
from aisquare.services import managers, questions
from aisquare.services.project import fleet_command

if TYPE_CHECKING:
    from aisquare.services.fleet import Placed

_log = logging.getLogger(__name__)

AFTER: Final = timedelta(minutes=15)
"""How long a wake is held before anybody hears of it: a person's draft is mostly sent by then."""
EVERY: Final = 20.0
"""Seconds between two looks."""
LASTS: Final = timedelta(hours=2)
"""An agent at its hour's limit again within this is still at the one that was told."""
MARK: Final = "held-wake:"
"""``team_meta``: a held wake's :class:`Mark` by its agent's row id."""

CANT_BE_WOKEN: Final = "can't be woken"
"""What the detail of a listed row begins with (:func:`with_the_person`), then why."""
A_DRAFT: Final = "a draft is in its input box"
THE_HOUR: Final = "it has had all its wakes of this hour"
"""Why, at ``[fleet] max_continuations_per_hour``."""
NO_ANSWER: Final = "its window takes no message"
"""Why, where nothing else is to be seen."""


class Mark(NamedTuple):
    since: str
    """Which wake: when it was held back, as the mark it left says."""
    seen: datetime
    """When a look first found it held with its agent waiting, and then when it was told of:
    :data:`AFTER` counts from here, as a wake may be held for hours by a schedule before anything
    stands in its way."""
    why: str | None = None
    """What held it when it was told of; ``None`` until then."""
    persons: bool = False
    """The person was told, not its agent's manager."""

    def as_stored(self) -> str:
        return json.dumps({**self._asdict(), "seen": self.seen.isoformat()})


def read_mark(raw: str | None) -> Mark | None:
    try:
        held = json.loads(raw or "")
        return Mark(**{**held, "seen": datetime.fromisoformat(held["seen"])})
    except (ValueError, TypeError, KeyError):
        return None


def marks(store: ContextStore) -> dict[str, str]:
    """Every held wake's mark as stored, by its agent's row id: one indexed read."""
    return {key.removeprefix(MARK): raw for key, raw in store.list_meta(MARK).items()}


def with_the_person(
    statuses: list[FleetAgentStatus], marked: Mapping[str, str]
) -> list[FleetAgentStatus]:
    """``statuses``, one project's rows, each whose held wake the person was told of as one that
    needs them, saying why. Not once its agent has prompted since, which read what it was for."""
    return [_as_shown(status, read_mark(marked.get(status.agent.id))) for status in statuses]


def _as_shown(status: FleetAgentStatus, mark: Mark | None) -> FleetAgentStatus:
    if mark is None or not mark.persons or status.session is None:
        return status
    if not _waits(status) or _prompted_since(status.session, mark.since):
        return status
    return status.model_copy(
        update={"state": "attention", "detail": f"{CANT_BE_WOKEN}: {mark.why}"}
    )


def _waits(status: FleetAgentStatus) -> bool:
    """Whether ``status``'s agent waits at its prompt, and for nothing that a need tells of. By its
    own word too: a window that draws something reads as at work, for as long as it does."""
    says = status.session.state if status.session is not None else None
    at_rest = status.state == "waiting" or (status.state == "working" and says == "waiting")
    return at_rest and status.turn_failed is None


def _prompted_since(session: TeamSession, since: str) -> bool:
    prompted = session.prompted_at
    return prompted is not None and prompted > datetime.fromisoformat(since)


# --- the looks -----------------------------------------------------------------------------------

_next_look = 0.0
"""When this process looks again (``time.monotonic``)."""


def look() -> int:
    """Tell of each wake that is held for :data:`AFTER` by now, when it is time to look. How many
    were told of. Never raises."""
    global _next_look
    if time.monotonic() < _next_look:
        return 0
    _next_look = time.monotonic() + EVERY
    try:
        return _look_at_all()
    except Exception:
        _log.warning("the look for held wakes failed", exc_info=True)
        return 0


class _Held(NamedTuple):
    row: FleetAgent
    session: TeamSession
    since: str
    limited: bool = False
    """By the hour's limit on its wakes (``team.past_the_limit``)."""
    said: bool = False
    """And all that waits is its manager's own, which read so as it wrote (``team.unheard``). A
    second word would be a turn of its own, and the answer to it begin their round anew."""


def _look_at_all() -> int:
    with store_session() as store:
        held, unread = _held(store)
        marked, now = marks(store), _utc()
        for row_id in marked.keys() - held.keys() - unread:
            if not _lasts(read_mark(marked[row_id]), now):
                store.delete_meta(MARK + row_id)
    told = 0
    for row_id, one in held.items():
        try:
            told += _look_at(one, marked.get(row_id), now)
        except Exception:  # what one cannot be asked hides no other
            _log.warning("%s was not looked at for a held wake", one.row.label, exc_info=True)
    return told


def _look_at(one: _Held, raw: str | None, now: datetime) -> bool:
    """Whether the held wake ``one``, marked as ``raw``, was told of now."""
    from aisquare.services import fleet

    mark = read_mark(raw)
    same = mark is not None and mark.since == one.since
    if mark is not None and one.limited and not same and _lasts(mark, now):
        with store_session() as store:  # at its limit again: it goes on lasting, and was told
            _set(store, one.row.id, raw, mark._replace(seen=now))
        return False
    if mark is None or not same or (mark.why == THE_HOUR and not one.limited):
        if _waits(fleet.status_of(one.row)):
            with store_session() as store:
                _set(store, one.row.id, raw, Mark(one.since, now, THE_HOUR if one.said else None))
        return False
    if mark.persons or (mark.why is None and now - mark.seen < AFTER):
        return False
    return _tell_of(one, mark, raw)


def _lasts(mark: Mark | None, now: datetime) -> bool:
    """Whether ``mark`` tells of an hour's limit that may go on in the next hour."""
    return mark is not None and mark.why == THE_HOUR and now - mark.seen < LASTS


def _held(store: ContextStore) -> tuple[dict[str, _Held], set[str]]:
    """Each wake that is held back and still due, by its agent's row id: its agent runs, has not
    prompted since, and has news for which it would be woken now. And the agents that could not be
    asked, or whose wake waits for something that passes: what was told of one is not told anew."""
    held: dict[str, _Held] = {}
    unread: set[str] = set()
    for row in store.live_fleet_agents():
        try:
            found = _held_for(store, row)
        except Exception:
            _log.warning("%s was not asked for a held wake", row.label, exc_info=True)
            found = True
        if isinstance(found, _Held):
            held[row.id] = found
        elif found:
            unread.add(row.id)
    return held, unread


def _held_for(store: ContextStore, row: FleetAgent) -> _Held | bool:
    """The wake of ``row``'s agent that is held back; else whether one waits for something that
    passes: the end of a pause, or its first message."""
    from aisquare.core import orchestrator
    from aisquare.services import bossman, fleet
    from aisquare.services import team as team_service

    session = store.get_session(row.session_id) if row.session_id else None
    if session is None or session.ended_at is not None:
        return False
    if row.is_bossman:
        found = bossman.unread_by_bossman(store, row.project_id)
        if found is None or found[0].id != row.id:
            return False
        since = found[1].created_at.isoformat()
        return not _prompted_since(session, since) and _Held(row, session, since)
    if row.is_manager:
        # By what it has not read, whatever kept the wake from it: some of that leaves no mark.
        # From its last prompt on, which read a page of it. Where no prompt reads any, as the
        # person chose, none is missed.
        news = team_service.pending_wake(store, session).now
        if news is None or not orchestrator.delta_enabled():
            return False
        begins = max(news.created_at, session.prompted_at or news.created_at)
        return _Held(row, session, begins.isoformat())
    mark = store.get_meta(f"{fleet.NUDGE_DEFERRED}{session.id}")
    if not mark or _prompted_since(session, mark):
        return False
    if team_service._note_waiting(store, row) is None:
        return False
    if row.first_prompt in team_service.FIRST_MESSAGE_OPEN or team_service.fleet_paused(store, row):
        return True
    limited = team_service.past_the_limit(store, row)
    said = limited and all(
        team_service.speaks_for_a_person(store, note)
        for note in team_service._notes_waiting(store, row)
    )
    return _Held(row, session, mark, limited, said)


def _tell_of(one: _Held, mark: Mark, raw: str | None) -> bool:
    """Tell of the wake ``one``, held for long enough: whether it was told now. Its manager first,
    and the person where there is none, or where that one was told (``mark.why``) and it is gone, or
    the wake held :data:`AFTER` later. Not while a person types in that window, who sees what stands
    there, nor where its agent does not wait any more."""
    from aisquare.services import fleet

    placement = fleet.resolve_place(one.row)
    if not isinstance(placement, fleet.Placed) or placement.rewritten is not None:
        return False  # its window is gone: another need says so
    with store_session() as store:
        project = store.get_project(one.row.project_id)
    if project is None:
        return False
    statuses = fleet.list_agents(project)
    if not any(status.agent.id == one.row.id and _waits(status) for status in statuses):
        return False
    now, to = _utc(), None
    if not (one.row.is_manager or one.row.is_bossman):
        its = fleet._taking_manager(statuses, now, one.row.manager)
        to = questions.can_take(its, one.row, statuses)
        if mark.why is not None and its is not None and (one.limited or now - mark.seen < AFTER):
            return False  # it was told, and is there
    there = _in_the_way(placement)
    if there is None:
        return False
    told = Mark(mark.since, now, THE_HOUR if one.limited else there, to is None or bool(mark.why))
    with store_session() as store:
        if not _set(store, one.row.id, raw, told):
            return False  # another looker's
    if told.persons or to is None:
        return True
    try:
        _tell(project, one, there)
    except Exception:  # nobody was told: the next look tries again
        with store_session() as store:
            _set(store, one.row.id, told.as_stored(), mark)
        raise
    return True


def _in_the_way(placement: Placed) -> str | None:
    """What stands where ``placement``'s agent is to be woken, in plain words, by what holds the
    wake back (``fleet._wake_at_its_prompt``); ``None`` while a person types there."""
    from aisquare.services import delivery, fleet

    agent, pane = placement.agent, placement.pane
    dialog = fleet._dialog_on_its_screen(pane, agent)
    adapter = recorded_adapter(agent.agent)
    server = pane.server()
    held = delivery.draft_guard(
        server,
        pane.pane_id,
        ours=delivery.wakes_in_box(server, pane.pane_id, agent=agent.agent),
        quiet=fleet.settings().draft_quiet_seconds,
        claude_box=fleet.claude_box_of(adapter),
    )
    if held == delivery.TYPING_REFUSED:
        return None
    return dialog or (A_DRAFT if held is not None else NO_ANSWER)


def _tell(project: ProjectInfo, one: _Held, there: str) -> None:
    """The board's one line to its agent's manager, in the agent's name; ``there`` is what stands
    in its window (:func:`_in_the_way`)."""
    from aisquare.services import team as team_service

    agent = one.row
    see = f"See its window: `{fleet_command('peek', project, agent.label)}`"
    if not one.limited:
        then = f"{see}. If only your person can clear it, ask them"
    elif there == NO_ANSWER:
        say = f'{fleet_command("tell", project, agent.label)} "…"'
        then = f"Only if it cannot wait: `{say}` reaches it now"
    else:
        then = f"And {there}. {see}"
    team_service.add_note(
        f"{agent.label} {CANT_BE_WOKEN}: {THE_HOUR if one.limited else there}. A message to it has "
        f"waited there for {AFTER.seconds // 60} minutes, and it reads it with its next prompt. "
        f"{then}",
        session_ref=one.session.id,
        to_role=managers.MANAGER,
    )


def _utc() -> datetime:
    return datetime.now(tz=UTC)


def _set(store: ContextStore, row_id: str, was: str | None, mark: Mark) -> bool:
    """Store ``mark`` where the row still holds ``was``: of two that do, one."""
    key, mine = MARK + row_id, mark.as_stored()
    return store.set_meta_once(key, mine) if was is None else store.compare_meta(key, was, mine)
