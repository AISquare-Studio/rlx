"""Picking agents back up after a network outage (NR1).

An agent whose turn failed on the network (``core.netcheck.network_failure``: the API's name
not found, no route, the connection refused or lost) waited at its prompt for good: nothing
retried it, and the board said only that its turn failed. Now :func:`tick_net_back`, run by the rlx
service (``service_host.NetPart``) or, where none runs, by the app (``cli.ui.app``):

- reads which agents wait on such a failure (:func:`waiting_on_the_network`: the
  ``team.NET_WAIT`` marks ``team.hook_stop_failure`` leaves, one indexed read when there are
  none, which is every tick but an outage's);
- while one does, checks whether the API can be found (``netcheck.api_dns_state``) at most every
  :data:`CHECK_SECONDS`, and keeps the answer for the app, the menu bar and the rows
  (:data:`STATE_KEY`, :class:`NetRecord`): ``offline``, ``stale`` (the Mac still remembers the
  API as not found, which a DNS flush clears) or ``ok``;
- once it is ``ok``, types :data:`~aisquare.core.netcheck.CONTINUE_LINE` into each agent still
  waiting on its failure: once per failed turn, at most :data:`TRIES_PER_LINE` times for one
  folded line (a block the check cannot see, a firewall's, would loop for ever otherwise), never
  into a pane with a dialog or a draft (``fleet.quiet_prompt_refusal``, and the typing's own
  guard), never once a newer hook says the agent moved on; and notes it on the board.

Nothing runs the check while no agent waits on the network: the steady state costs one read.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Final

from aisquare.core import netcheck
from aisquare.core.store import ContextStore, store_session
from aisquare.models import FleetAgent, TeamSession
from aisquare.services import team as team_service

_log = logging.getLogger(__name__)

CHECK_SECONDS: Final = 30.0
"""The check runs at most this often, and only while an agent waits on the network."""
TICK_SECONDS: Final = 5.0
"""How often the service looks for agents waiting on the network: one read while none does."""
TRIES_PER_LINE: Final = 3
"""Continues typed for one folded failure line at most; past them the row asks the person."""
STATE_KEY: Final = "net-state"
"""``team_meta``: the episode's :class:`NetRecord`, as JSON."""


@dataclass(frozen=True)
class NetRecord:
    """One outage as rlx saw it: ``episode`` names it (a new one each time an agent is first
    found waiting on the network); ``state`` is the newest check's (``None`` before the first);
    ``checked_at`` when it ran; ``open`` while an agent still waits on the network."""

    episode: str
    state: str | None = None
    checked_at: datetime | None = None
    open: bool = True

    def dumps(self) -> str:
        return json.dumps(
            {
                "episode": self.episode,
                "state": self.state,
                "checked_at": None if self.checked_at is None else self.checked_at.isoformat(),
                "open": self.open,
            },
            sort_keys=True,
        )

    @classmethod
    def loads(cls, raw: str | None) -> NetRecord | None:
        """The record ``raw`` holds; ``None`` for none, or one that does not read."""
        if not raw:
            return None
        try:
            data = json.loads(raw)
            checked = data.get("checked_at")
            state = data.get("state")
            return cls(
                str(data["episode"]),
                state if state in netcheck.STATES else None,
                None if checked is None else datetime.fromisoformat(checked),
                bool(data.get("open", True)),
            )
        except (ValueError, TypeError, KeyError, AttributeError):
            return None

    @property
    def stale(self) -> bool:
        """The outage is over and the Mac still remembers the API as not found: what the menu
        bar's and the app's *Flush DNS* are offered for."""
        return self.open and self.state == netcheck.STALE


def read_net_record(store: ContextStore) -> NetRecord | None:
    """The newest episode's record (:data:`STATE_KEY`), in the caller's store session."""
    return NetRecord.loads(store.get_meta(STATE_KEY))


@dataclass(frozen=True)
class Waiting:
    """An agent waiting at its prompt on a turn that failed on the network: its row, its
    session, and its mark as read (``raw``, for the compare-and-set that takes a continue)."""

    agent: FleetAgent
    session: TeamSession
    raw: str
    wait: team_service.NetWait

    @property
    def key(self) -> str:
        return team_service.NET_WAIT + self.session.id


def has_marks(store: ContextStore) -> bool:
    """Whether any session's turn failed on the network with none ended well since: the one
    read a tick makes while none did."""
    return any(store.list_meta(team_service.NET_WAIT).values())


def waiting_on_the_network(
    store: ContextStore, marks: dict[str, str] | None = None
) -> list[Waiting]:
    """The live agents waiting at their prompt on a turn that failed on the network, by the
    fleet's own rule for a failed turn (``fleet._failed_turns``): the session reads ``waiting``
    and its newest ``turn_failed``, the mark's line, is no older than its last hook nor its
    row. A mark whose agent or session has ended is removed; one whose session has moved on
    (a prompt since: it may be retrying) is kept, and waits for its Stop or its next failure.
    ``marks``: the :data:`~aisquare.services.team.NET_WAIT` marks, when the caller read them.
    """
    found: list[Waiting] = []
    for key, raw in (store.list_meta(team_service.NET_WAIT) if marks is None else marks).items():
        if not raw:
            continue
        session_id = key.removeprefix(team_service.NET_WAIT)
        wait = team_service.NetWait.loads(raw)
        session = store.get_session(session_id)
        agent = store.fleet_agent_for_session(session_id) if session is not None else None
        if (
            wait is None
            or session is None
            or session.ended_at is not None
            or agent is None
            or agent.ended_at is not None
        ):
            store.delete_meta(key, expected=raw)
            continue
        if _waits_on(store, agent, session, wait):
            found.append(Waiting(agent, session, raw, wait))
    return found


def _waits_on(
    store: ContextStore, agent: FleetAgent, session: TeamSession, wait: team_service.NetWait
) -> bool:
    if session.state != "waiting":
        return False
    since = max(agent.created_at, session.last_seen_at)
    failed = store.newest_session_event(session.project_id, session.id, "turn_failed", since=since)
    return failed is not None and failed.seq == wait.seq


@dataclass
class Ticked:
    """What one :func:`tick_net_back` found and did, for the service's health line and the tests."""

    waiting: int = 0
    record: NetRecord | None = None
    checked: bool = False
    told: list[str] = field(default_factory=list)

    def said(self) -> str:
        if not self.waiting:
            return "no agent waits on the network"
        state = self.record.state if self.record is not None else None
        agents = f"{self.waiting} agent{'s' if self.waiting != 1 else ''} wait"
        if state == netcheck.STALE:
            return f"{agents} on the network: the API is remembered as not found"
        if state == netcheck.OFFLINE:
            return f"{agents} on the network: offline"
        if state == netcheck.OK:
            return f"{agents} on the network: it is back"
        return f"{agents} on the network: not checked yet"


Check = Callable[[], str]
Continue = Callable[[Waiting], bool]


def _now() -> datetime:
    return datetime.now(tz=UTC)


def tick_net_back(*, check: Check | None = None, pick_up: Continue | None = None) -> Ticked:
    """One look (see the module): ``check`` is the API's state (``netcheck.api_dns_state``),
    ``pick_up`` types one agent's continue (:func:`continue_agent`). The episode stays open while
    any session's network failure stands (its mark), so an agent retrying by hand does not
    start a new one each time. Never raises for a check or a pane: each is the next tick's."""
    now = _now()
    with store_session() as store:
        marks = {key: raw for key, raw in store.list_meta(team_service.NET_WAIT).items() if raw}
        raw = store.get_meta(STATE_KEY)
        record = NetRecord.loads(raw)
        if not marks:
            if record is not None and record.open:
                record = replace(record, open=False)
                store.set_meta(STATE_KEY, record.dumps())
            return Ticked(record=record)
        waiting = waiting_on_the_network(store, marks)
        due = bool(waiting) and (
            record is None
            or not record.open
            or record.checked_at is None
            or now - record.checked_at >= timedelta(seconds=CHECK_SECONDS)
        )
        if due:
            taken = (
                NetRecord(uuid.uuid4().hex[:12], checked_at=now)
                if record is None or not record.open
                else replace(record, checked_at=now)
            )
            # By compare-and-set: of two tickers (two apps and no service), one checks.
            if raw is None:
                due = store.set_meta_once(STATE_KEY, taken.dumps())
            else:
                due = store.compare_meta(STATE_KEY, raw, taken.dumps())
            record = taken if due else read_net_record(store)
    ticked = Ticked(waiting=len(waiting), record=record)
    if due:
        try:
            state = (check or netcheck.api_dns_state)()
        except Exception:  # the check never takes the tick down
            _log.warning("the network check failed", exc_info=True)
            state = None
        if state in netcheck.STATES and record is not None:
            record = replace(record, state=state)
            with store_session() as store:
                store.set_meta(STATE_KEY, record.dumps())
            ticked.record, ticked.checked = record, True
    if record is None or record.state != netcheck.OK:
        return ticked
    for one in waiting:
        try:
            if (pick_up or continue_agent)(one):
                ticked.told.append(one.agent.label)
        except Exception:
            _log.warning("could not pick %s back up", one.agent.label, exc_info=True)
    return ticked


def check_after_flush(check: Check | None = None) -> str:
    """The check again once a person flushed the DNS cache (the app's *Flush DNS*), its answer
    kept for an outage still open, so the next tick picks the agents up without waiting out
    :data:`CHECK_SECONDS`. The state it found."""
    state = (check or netcheck.api_dns_state)()
    with store_session() as store:
        record = read_net_record(store)
        if record is not None and record.open:
            store.set_meta(STATE_KEY, replace(record, state=state, checked_at=_now()).dumps())
    return state


def continue_agent(one: Waiting) -> bool:
    """Type :data:`~aisquare.core.netcheck.CONTINUE_LINE` into ``one``'s pane and note it on the
    board; whether it was typed. Once per failed turn, at most :data:`TRIES_PER_LINE` per line;
    never into a dialog or over a draft (``fleet.quiet_prompt_refusal``, then the typing's own
    guard); and only while its session still waits on that failure, read again right before.
    A continue that was not typed is given back, for the next tick."""
    from aisquare.services import fleet as fleet_service  # lazy: the hooks import this module

    wait = one.wait
    if wait.tries >= TRIES_PER_LINE or wait.told >= wait.count:
        return False
    if fleet_service.quiet_prompt_refusal(one.agent) is not None:
        return False  # held: a dialog, a draft or a busy pane; the next tick asks again
    taken = replace(wait, told=wait.count, tries=wait.tries + 1).dumps()
    with store_session() as store:
        session = store.get_session(one.session.id)
        if session is None or not _waits_on(store, one.agent, session, wait):
            return False  # a newer hook: it moved on
        if not store.compare_meta(one.key, one.raw, taken):
            return False  # another ticker took it, or its line changed
    since = _now()

    def prompted() -> bool:  # its UserPromptSubmit stamps prompted_at (P0-W1a)
        with store_session() as store:
            now = store.get_session(one.session.id)
        return now is not None and now.prompted_at is not None and now.prompted_at >= since

    done = fleet_service.type_line(one.agent, netcheck.CONTINUE_LINE, acked=prompted)
    if done.told.typed != "yes":
        with store_session() as store:
            store.compare_meta(one.key, taken, one.raw)
        return False
    team_service.hook_notice(
        one.session.project_id,
        f"{one.agent.label}: the network is back, so rlx told it to continue where it left off.",
        session_id=one.session.id,
    )
    return True
