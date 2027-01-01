"""A wake that something in an agent's window holds back is told of after 15 minutes (NW2).

rlx wakes an agent that waits by typing one line at its prompt, and types into no window where a
person's draft or a question stands. So the wake is held, and tried again every few seconds until
the window is free, which can be never: Claude Code's session survey held a manager's for 36 hours,
and a night of results with it, while nothing said so.

- :func:`look`, from the pass that sends held wakes, finds the ones that still stand after
  :data:`AFTER`. It reads the mark every wake leaves that is held back (``fleet.NUDGE_DEFERRED``),
  whatever holds it and whichever rlx held it; Bossman's leave none, and are found by the post he
  has not read.
- Who hears of it, once for each: the agent's manager, by a note, where one can take it; of a
  manager's own and Bossman's, and where none can, the person: :func:`with_the_person` is what a
  listing says then, a need like any other (``services.needs``), gone once the wake went out.

Nothing is told of a wake that waits for what somebody chose (a schedule, a paused fleet), or whose
agent is at work or at a question of its own, of which others tell. No key is pressed and nothing is
typed here.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterator, Mapping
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
    """When a look first found it held with its agent waiting: :data:`AFTER` counts from here, as
    a wake may be held for hours by a schedule before anything stands in its way."""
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
    if mark is None or not mark.persons or not _waits(status):
        return status
    if status.session is None or _prompted_since(status.session, mark.since):
        return status
    return status.model_copy(
        update={"state": "attention", "detail": f"{CANT_BE_WOKEN}: {mark.why}"}
    )


def _waits(status: FleetAgentStatus) -> bool:
    """Whether ``status``'s agent waits at its prompt, and for nothing that a need tells of."""
    return status.state == "waiting" and status.turn_failed is None


def _prompted_since(session: TeamSession, since: str) -> bool:
    prompted = session.prompted_at
    return prompted is not None and prompted >= datetime.fromisoformat(since)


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


def _look_at_all() -> int:
    from aisquare.services import fleet

    with store_session() as store:
        held = {one.row.id: one for one in _held(store)}
        marked = marks(store)
        for over in marked.keys() - held.keys():
            store.delete_meta(MARK + over)
    told, now = 0, _utc()
    for row_id, one in held.items():
        raw = marked.get(row_id)
        mark = read_mark(raw)
        if mark is not None and mark.since == one.since:
            if mark.why is None and now - mark.seen >= AFTER:
                told += _tell_of(one, mark, raw)
        elif _waits(fleet.status_of(one.row)):
            with store_session() as store:
                _set(store, row_id, raw, Mark(one.since, now))
    return told


def _held(store: ContextStore) -> Iterator[_Held]:
    """Each wake that is held back and still due: its agent runs, has not prompted since, and has
    news for which it would be woken now."""
    from aisquare.services import bossman, fleet

    for key, since in store.list_meta(fleet.NUDGE_DEFERRED).items():
        session = store.get_session(key.removeprefix(fleet.NUDGE_DEFERRED)) if since else None
        row = store.fleet_agent_for_session(session.id) if session is not None else None
        if session is None or row is None or _is_over(row, session, since):
            continue
        if not row.is_bossman and _is_due(store, row, session):
            yield _Held(row, session, since)
    for project_id in {row.project_id for row in store.live_fleet_agents() if row.is_bossman}:
        found = bossman.unread_by_bossman(store, project_id)
        row, post = found if found is not None else (None, None)
        session = store.get_session(row.session_id) if row and row.session_id else None
        if row is None or post is None or session is None:
            continue
        since = post.created_at.isoformat()
        if not _is_over(row, session, since):
            yield _Held(row, session, since)


def _is_over(row: FleetAgent, session: TeamSession, since: str) -> bool:
    ended = row.ended_at is not None or session.ended_at is not None
    return ended or _prompted_since(session, since)


def _is_due(store: ContextStore, row: FleetAgent, session: TeamSession) -> bool:
    """Whether ``row``'s agent is to be woken now: a manager's routine news may wait for its
    schedule, and any other agent's for the end of a pause or for its first message."""
    from aisquare.services import team as team_service

    if row.is_manager:
        return team_service.pending_wake(store, session).now is not None
    if row.first_prompt in team_service.FIRST_MESSAGE_OPEN or team_service.fleet_paused(store, row):
        return False
    return team_service._note_waiting(store, row) is not None


def _tell_of(one: _Held, mark: Mark, raw: str | None) -> bool:
    """Tell of the wake ``one``, held for long enough: whether it was told now. Not while a person
    types in that window, who sees what stands there, nor where its agent does not wait any more."""
    from aisquare.services import fleet
    from aisquare.services import team as team_service

    placement = fleet.resolve_place(one.row)
    if not isinstance(placement, fleet.Placed) or placement.rewritten is not None:
        return False  # its window is gone: another need says so
    with store_session() as store:
        project = store.get_project(one.row.project_id)
        hour = not (one.row.is_manager or one.row.is_bossman) and team_service.wakes_used_up(
            store, one.session.id, _utc()
        )
    why = THE_HOUR if hour else _in_the_way(placement)
    if project is None or why is None:
        return False
    statuses = fleet.list_agents(project)
    if not any(status.agent.id == one.row.id and _waits(status) for status in statuses):
        return False
    to = None
    if not (one.row.is_manager or one.row.is_bossman):
        its = fleet._taking_manager(statuses, _utc(), one.row.manager)
        to = questions.can_take(its, one.row, statuses)
    told = mark._replace(why=why, persons=to is None)
    with store_session() as store:
        if not _set(store, one.row.id, raw, told):
            return False  # another looker's
    if to is None:
        return True
    try:
        _tell(project, one.row, one.session, why)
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


def _tell(project: ProjectInfo, agent: FleetAgent, session: TeamSession, why: str) -> None:
    """The board's one line to ``agent``'s manager, in the agent's name."""
    from aisquare.services import team as team_service

    if why == THE_HOUR:
        say = fleet_command("tell", project, agent.label, '"…"')
        then = f"It is woken once more when the hour turns; `{say}` reaches it now"
    else:
        see = fleet_command("peek", project, agent.label)
        then = f"See its window: `{see}`. If only your person can clear it, ask them"
    team_service.add_note(
        f"{agent.label} {CANT_BE_WOKEN}: {why}. A message to it has waited there for "
        f"{AFTER.seconds // 60} minutes, and it reads it with its next prompt. {then}",
        session_ref=session.id,
        to_role=managers.MANAGER,
    )


def _utc() -> datetime:
    return datetime.now(tz=UTC)


def _set(store: ContextStore, row_id: str, was: str | None, mark: Mark) -> bool:
    """Store ``mark`` where the row still holds ``was``: of two that do, one."""
    key, mine = MARK + row_id, mark.as_stored()
    return store.set_meta_once(key, mine) if was is None else store.compare_meta(key, was, mine)
