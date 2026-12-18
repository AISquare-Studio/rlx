"""Picking agents back up after a network outage (NR1).

An agent whose turn failed on the network (``core.netcheck.network_failure``: the API's name
not found, no route, the connection refused or lost) waited at its prompt for good: nothing
retried it, and the board said only that its turn failed. Now :func:`tick_net_back`, run by the rlx
service (``service_host.NetPart``) or, where none runs, by the app (``cli.ui.app``):

- reads which agents wait on such a failure (:func:`waiting_on_the_network`: the
  ``team.NET_WAIT`` marks ``team.hook_stop_failure`` leaves, one indexed read when there are
  none and no outage is open, which is every tick but an outage's);
- judges each agent by its own API's host (:func:`api_host`: the Anthropic API, a Kimi key
  slot's endpoint, an Ergo slot's Bedrock Region behind its bridge). One whose host rlx does
  not know is never checked nor continued, and its row says why (:func:`row_net`);
- while one waits that rlx may still continue (:func:`may_continue`), and while an outage
  stays open on a host not found yet that a live agent uses (a person who retried an agent by
  hand leaves none waiting, and the app must still learn it is back), checks each such host
  (``netcheck.api_dns_state``) at most every :data:`CHECK_SECONDS`, and keeps the answers for
  the app, the menu bar and the rows (:data:`STATE_KEY`, :class:`NetRecord`): ``offline``,
  ``stale`` (the Mac still remembers the API as not found, which a DNS flush clears), ``ok``,
  or ``proxied`` (a proxy looks the name up: not judged). A host no live agent uses is dropped,
  and one whose agent ended a turn well counts as found (:func:`found_by_a_turn`);
- once an agent's host is ``ok`` on a check newer than its failure, types
  :data:`~aisquare.core.netcheck.CONTINUE_LINE` into it: once per failed turn, at most
  :data:`TRIES_PER_LINE` times for one folded line (a block the check cannot see, a
  firewall's, would loop for ever otherwise), never into a pane with a dialog or a draft
  (``fleet.quiet_prompt_refusal``, and the typing's own guard; a paste chip is never rlx's
  line), never once a newer hook says the agent moved on; and notes it on the board. A line
  that went in but was not sent, or that tmux may still type, is never typed again: the board
  says which, and once rlx stops pressing its Enter, the row asks the person until they send it
  or clear the box.

Nothing runs a check while no agent waits on the network and no outage is open: the steady
state costs one read.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from aisquare.core import netcheck
from aisquare.core.store import ContextStore, store_session
from aisquare.models import FleetAgent, TeamEvent, TeamSession
from aisquare.services import team as team_service

_log = logging.getLogger(__name__)

CHECK_SECONDS: Final = 30.0
"""A check runs at most this often, and only while an agent waits on the network or an outage
stays open on a host not found yet."""
TICK_SECONDS: Final = 5.0
"""How often the service looks for agents waiting on the network: one read while none does."""
TRIES_PER_LINE: Final = 3
"""Continues typed for one folded failure line at most; past them the row asks the person."""
HOLDS_PER_LINE: Final = 12
"""Looks in a row at a continue in the box that find its pane not ready for the Enter (a
dialog, a busy pane, someone typing, tmux not answering) before it is the person's: a minute at
the service's :data:`TICK_SECONDS`. A person's text beside it is theirs at once."""
STATE_KEY: Final = "net-state"
"""``team_meta``: the episode's :class:`NetRecord`, as JSON."""


@dataclass(frozen=True)
class HostCheck:
    """One API host's newest check: what it found (``netcheck.STATES``), and when it ran."""

    state: str
    checked_at: datetime


def headline(hosts: Mapping[str, HostCheck]) -> str | None:
    """An outage's one state, for the toasts, the menu bar and the palette, from its hosts':
    ``offline`` (nothing is found, whichever host), else ``stale`` (a flush helps one), else
    ``ok``, else ``proxied``; ``None`` before a check."""
    states = {seen.state for seen in hosts.values()}
    order = (netcheck.OFFLINE, netcheck.STALE, netcheck.OK, netcheck.PROXIED)
    return next((state for state in order if state in states), None)


@dataclass(frozen=True)
class NetRecord:
    """One outage as rlx saw it: ``episode`` names it (a new one each time a check is due with
    none open); ``hosts``, each checked API host's newest answer; ``state``, their
    :func:`headline` (``None`` before the first check); ``checked_at``, when the newest check
    was taken; ``open`` until no agent waits on the network and every host checked is found
    (or behind a proxy)."""

    episode: str
    state: str | None = None
    checked_at: datetime | None = None
    open: bool = True
    hosts: Mapping[str, HostCheck] = field(default_factory=dict)

    def dumps(self) -> str:
        return json.dumps(
            {
                "episode": self.episode,
                "state": self.state,
                "checked_at": None if self.checked_at is None else self.checked_at.isoformat(),
                "open": self.open,
                "hosts": {
                    host: {"state": seen.state, "checked_at": seen.checked_at.isoformat()}
                    for host, seen in self.hosts.items()
                },
            },
            sort_keys=True,
        )

    @classmethod
    def loads(cls, raw: str | None) -> NetRecord | None:
        """The record ``raw`` holds; ``None`` for none, or one that does not read. A host whose
        entry does not read is left out."""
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
                _hosts(data.get("hosts")),
            )
        except (ValueError, TypeError, KeyError, AttributeError):
            return None

    @property
    def stale(self) -> bool:
        """The outage is over and the Mac still remembers an API as not found: what the menu
        bar's and the app's *Flush DNS* are offered for."""
        return self.open and self.state == netcheck.STALE

    @property
    def stale_host(self) -> str:
        """The host the words name while :attr:`stale`: the Anthropic API's when it is one of
        them, else the first; the Anthropic API's when none is."""
        stale = sorted(
            (host for host, seen in self.hosts.items() if seen.state == netcheck.STALE),
            key=lambda host: (host != netcheck.API_HOST, host),
        )
        return stale[0] if stale else netcheck.API_HOST

    @property
    def settled(self) -> bool:
        """Whether every host checked is found or behind a proxy: nothing left to wait out."""
        return all(seen.state in netcheck.SETTLED for seen in self.hosts.values())


def _hosts(raw: Any) -> dict[str, HostCheck]:
    found: dict[str, HostCheck] = {}
    if not isinstance(raw, Mapping):
        return found
    for host, entry in raw.items():
        try:
            state = entry["state"]
            if state in netcheck.STATES:
                found[str(host)] = HostCheck(state, datetime.fromisoformat(entry["checked_at"]))
        except (ValueError, TypeError, KeyError):
            continue
    return found


def read_net_record(store: ContextStore) -> NetRecord | None:
    """The newest episode's record (:data:`STATE_KEY`), in the caller's store session."""
    return NetRecord.loads(store.get_meta(STATE_KEY))


def tick_due(store: ContextStore, record: NetRecord | None) -> bool:
    """Whether a tick has anything to look at: an agent waits on a network failure, or an outage
    is open (the app's pick, as :func:`tick_net_back` asks it). One read when neither."""
    return (record is not None and record.open) or has_marks(store)


# --- whose API, where ---------------------------------------------------------------------------


def api_host(agent: FleetAgent) -> str | None:
    """The host ``agent``'s model requests go to, as rlx knows it: the provider its session ran
    on (``LaunchSpec.provider``) over its slot's now, as a hand-over reads it. The Anthropic API
    for Claude Code on its own provider; a Kimi key slot's endpoint (``api.kimi.ai``); Bedrock's
    runtime in an Ergo slot's Region (``bedrock-runtime.us-west-2.amazonaws.com``), which its
    bridge calls. ``None`` where rlx does not know it: an agent that is not Claude Code, whose
    API is its own, and a session recorded on another provider that neither its slot nor its
    record places (a Kimi slot since removed)."""
    from aisquare.core.agent_adapters import DEFAULT_AGENT, claude_provider
    from aisquare.services import account_provider

    harness = agent.agent or DEFAULT_AGENT
    if not claude_provider.hosts(harness):
        return None
    ran = account_provider.ran_on(agent.launch_spec)
    if ran == account_provider.OWN_KEY:
        return netcheck.API_HOST
    routed = account_provider.of_slot(harness, agent.account_slot)
    if routed is None:
        return netcheck.API_HOST if ran is None else _recorded_host(ran)
    if _runs_on_its_slot(ran, routed.provider.key):
        return routed.host
    return _recorded_host(ran)


def _runs_on_its_slot(ran: str | None, key: str) -> bool:
    """Whether a session recorded as ``ran`` (``kimi``, ``ergo@us-west-2/global``) runs where a
    slot keyed ``key`` sends: one provider, and one place where the record keeps one."""
    if ran is None:
        return True
    name, _, place = ran.partition("@")
    slot_name, _, slot_place = key.partition("@")
    return name == slot_name and (not place or place == slot_place)


def _recorded_host(ran: str | None) -> str | None:
    """The host a session's record alone places: an Ergo route's Region (its Bedrock runtime), a
    Kimi record that names its region; ``None`` for one that does not say."""
    from aisquare.core.agent_adapters import claude_provider

    if ran is None:
        return None
    name, _, place = ran.partition("@")
    region = place.partition("/")[0]
    if name == claude_provider.ERGO and region:
        url = claude_provider.bedrock_url(region)
        return None if url is None else claude_provider.host(url)
    if name == claude_provider.KIMI and region in claude_provider.REGIONS:
        return claude_provider.host(claude_provider.REGIONS[region])
    return None


def _api_host_or_none(agent: FleetAgent) -> str | None:
    """:func:`api_host`, or ``None`` when its slot cannot be read: never the tick's end."""
    try:
        return api_host(agent)
    except Exception:
        _log.warning("could not tell where %s's API is", agent.label, exc_info=True)
        return None


@dataclass(frozen=True)
class NetRead:
    """What the fleet's listing reads for its rows whose turn failed on the network: the
    outage's record, and each session's :data:`~aisquare.services.team.NET_WAIT` mark."""

    record: NetRecord | None
    waits: Mapping[str, team_service.NetWait] = field(default_factory=dict)


def read_net(store: ContextStore) -> NetRead:
    """:class:`NetRead`, in the caller's store session: two reads."""
    waits: dict[str, team_service.NetWait] = {}
    for key, raw in store.list_meta(team_service.NET_WAIT).items():
        wait = team_service.NetWait.loads(raw)
        if wait is not None:
            waits[key.removeprefix(team_service.NET_WAIT)] = wait
    return NetRead(read_net_record(store), waits)


def row_net(agent: FleetAgent, read: NetRead | None) -> tuple[str | None, str | None]:
    """What a row whose turn failed on the network says (``FleetAgentStatus.net`` and its
    ``detail``). rlx's continue sitting in its box unsent comes first: ``sending`` while rlx
    presses its Enter (no need yet), ``unsent`` once it gave up (the person presses it). Then,
    by its own API's host, while an outage is open, what the newest check of that host found
    (``offline``: it waits, and the row says so, as no need: rlx picks it up; ``stale``: the
    flush is the person's; ``proxied``: not judged, the person retries it); a host rlx does
    not know, :data:`~aisquare.core.netcheck.UNKNOWN`, and why it is never retried by rlx.
    ``(None, None)`` before a check of its host, and once the outage is over."""
    wait = read.waits.get(agent.session_id or "") if read is not None else None
    if wait is not None and wait.boxed:
        if wait.tries >= TRIES_PER_LINE:
            return netcheck.UNSENT, netcheck.UNSENT_DETAIL
        return netcheck.SENDING, netcheck.SENDING_DETAIL
    host = _api_host_or_none(agent)
    if host is None:
        return netcheck.UNKNOWN, netcheck.UNKNOWN_DETAIL
    record = read.record if read is not None else None
    seen = record.hosts.get(host) if record is not None and record.open else None
    if seen is None:
        return None, None
    if seen.state == netcheck.OFFLINE:
        return netcheck.OFFLINE, netcheck.WAITS_DETAIL
    if seen.state == netcheck.PROXIED:
        return netcheck.PROXIED, netcheck.PROXIED_DETAIL
    return seen.state, None


# --- who waits ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Waiting:
    """An agent waiting at its prompt on a turn that failed on the network: its row, its
    session, its mark as read (``raw``, for the compare-and-set that takes a continue), when its
    failure was written (``failed_at``, its folded line's newest), and its API's host
    (:func:`api_host`; ``None``: rlx does not know it, and never continues it)."""

    agent: FleetAgent
    session: TeamSession
    raw: str
    wait: team_service.NetWait
    failed_at: datetime
    host: str | None

    @property
    def key(self) -> str:
        return team_service.NET_WAIT + self.session.id


def may_continue(wait: team_service.NetWait) -> bool:
    """Whether rlx may still type, or send, a continue for the line ``wait`` marks: under
    :data:`TRIES_PER_LINE`, and either not told at its count yet or one in its box unsent. An
    agent past that is the person's, and keeps no check running."""
    return wait.tries < TRIES_PER_LINE and (wait.told < wait.count or wait.boxed)


def _hosts_in_use(store: ContextStore) -> set[str]:
    """The API hosts the live agents use (:func:`api_host`), each known one once."""
    hosts = (_api_host_or_none(agent) for agent in store.live_fleet_agents())
    return {host for host in hosts if host is not None}


def found_by_a_turn(store: ContextStore, session_id: str) -> None:
    """``session_id``'s turn ended well (``team.hook_stop``): its API answered. While an outage
    is open with that agent's host not found, the host counts as found now, whatever a check of
    it said (rlx's check may not see what the agent goes through: a proxy only it is given, a
    resolver of its own), so the outage can end and the agents waiting on that host are picked
    up. One read while no outage is open; in the caller's store session."""
    raw = store.get_meta(STATE_KEY)
    record = NetRecord.loads(raw)
    if raw is None or record is None or not record.open or record.settled:
        return
    agent = store.fleet_agent_for_session(session_id)
    host = _api_host_or_none(agent) if agent is not None else None
    seen = record.hosts.get(host) if host is not None else None
    if host is None or seen is None or seen.state in netcheck.SETTLED:
        return
    hosts = {**record.hosts, host: HostCheck(netcheck.OK, _now())}
    store.compare_meta(STATE_KEY, raw, replace(record, hosts=hosts, state=headline(hosts)).dumps())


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
        failed = _waits_on(store, agent, session, wait)
        if failed is not None:
            found.append(
                Waiting(agent, session, raw, wait, failed.created_at, _api_host_or_none(agent))
            )
    return found


def _waits_on(
    store: ContextStore, agent: FleetAgent, session: TeamSession, wait: team_service.NetWait
) -> TeamEvent | None:
    """The mark's failure, while ``session`` still waits on it; else ``None``."""
    if session.state != "waiting":
        return None
    since = max(agent.created_at, session.last_seen_at)
    failed = store.newest_session_event(session.project_id, session.id, "turn_failed", since=since)
    return failed if failed is not None and failed.seq == wait.seq else None


# --- the tick -------------------------------------------------------------------------------------


@dataclass
class Ticked:
    """What one :func:`tick_net_back` found and did, for the service's health line and the tests."""

    waiting: int = 0
    record: NetRecord | None = None
    checked: bool = False
    told: list[str] = field(default_factory=list)

    def said(self) -> str:
        state = self.record.state if self.record is not None and self.record.open else None
        if not self.waiting:
            if state in (netcheck.OFFLINE, netcheck.STALE):
                return f"no agent waits on the network, which is still {state}: checking it"
            return "no agent waits on the network"
        agents = f"{self.waiting} agent{'s wait' if self.waiting != 1 else ' waits'}"
        if state == netcheck.STALE:
            return f"{agents} on the network: the API is remembered as not found"
        if state == netcheck.OFFLINE:
            return f"{agents} on the network: offline"
        if state == netcheck.OK:
            return f"{agents} on the network: it is back"
        if state == netcheck.PROXIED:
            return f"{agents} on the network: behind a proxy, not checked"
        return f"{agents} on the network: not checked yet"


Check = Callable[[str], str]
"""One API host's check (``netcheck.api_dns_state`` for that host)."""
Continue = Callable[[Waiting], bool]


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _check_host(host: str) -> str:
    return netcheck.api_dns_state(host=host)


def tick_net_back(*, check: Check | None = None, pick_up: Continue | None = None) -> Ticked:
    """One look (see the module): ``check`` is one host's state (``netcheck.api_dns_state``),
    ``pick_up`` types one agent's continue (:func:`continue_agent`). The episode stays open while
    a network failure rlx may still continue stands (its mark, :func:`may_continue`), so an
    agent retrying by hand does not start a new one each time, and after that until every host
    a live agent uses is found again; a host no live agent uses is dropped from it. Of two
    tickers (two apps and no service) one checks: the check is taken by compare-and-set, and
    its answer kept by one too, so a person's flush that answered meanwhile is not undone. A
    continue rlx gave up on whose box the person cleared stops asking them to press Enter
    (:func:`_box_cleared`). Never raises for a check or a pane: each is the next tick's."""
    now = _now()
    with store_session() as store:
        marks = {key: raw for key, raw in store.list_meta(team_service.NET_WAIT).items() if raw}
        raw = store.get_meta(STATE_KEY)
        record = NetRecord.loads(raw)
        live = record is not None and record.open
        if not marks and not live:
            return Ticked(record=record)
        waiting = waiting_on_the_network(store, marks) if marks else []
        pending = [one for one in waiting if one.host is not None and may_continue(one.wait)]
        hosts = {one.host for one in pending if one.host is not None}
        due = (
            record is None
            or not live
            or record.checked_at is None
            or now - record.checked_at >= timedelta(seconds=CHECK_SECONDS)
        )
        unsettled: set[str] = set()  # not found yet, and no agent rlx may continue uses it
        if record is not None and live and raw is not None:
            settled = netcheck.SETTLED
            unsettled = {
                h
                for h, seen in record.hosts.items()
                if h not in hosts and seen.state not in settled
            }
            if unsettled and due:
                in_use = _hosts_in_use(store)
                if unsettled - in_use:  # no live agent uses it: nothing left to wait out there
                    kept = {
                        h: seen for h, seen in record.hosts.items() if h not in unsettled - in_use
                    }
                    dropped = replace(record, hosts=kept, state=headline(kept))
                    if not store.compare_meta(STATE_KEY, raw, dropped.dumps()):
                        return Ticked(waiting=len(waiting), record=read_net_record(store))
                    raw, record = dropped.dumps(), dropped
                unsettled &= in_use
                hosts |= unsettled
        holding = bool(pending) or _holding(store, {one.key for one in waiting})
        closes = not hosts and not unsettled and not holding
        if closes and record is not None and live and raw is not None:
            over = replace(record, open=False)  # nobody to continue, and nothing left to find
            if store.compare_meta(STATE_KEY, raw, over.dumps()):
                record = over
        taken: NetRecord | None = None
        if hosts and due:
            taken = (
                NetRecord(uuid.uuid4().hex[:12], checked_at=now)
                if record is None or not live
                else replace(record, checked_at=now)
            )
            if raw is None:
                claimed = store.set_meta_once(STATE_KEY, taken.dumps())
            else:
                claimed = store.compare_meta(STATE_KEY, raw, taken.dumps())
            if not claimed:
                taken, record = None, read_net_record(store)
    for one in waiting:
        if one.wait.boxed and not may_continue(one.wait):
            _box_cleared(one)  # rlx gave up on it: the person may have cleared its box
    ticked = Ticked(waiting=len(waiting), record=record)
    if not hosts:
        return ticked
    if taken is not None:
        record = _keep_checks(taken, sorted(hosts), check or _check_host, now, closing=not holding)
        ticked.record, ticked.checked = record, True
    if record is None or not record.open:
        return ticked
    for one in pending:
        seen = record.hosts.get(one.host) if one.host is not None else None
        if seen is None or seen.state != netcheck.OK or seen.checked_at <= one.failed_at:
            continue  # its API not found yet, or found only by a check older than its failure
        try:
            if (pick_up or continue_agent)(one):
                ticked.told.append(one.agent.label)
        except Exception:
            _log.warning("could not pick %s back up", one.agent.label, exc_info=True)
    return ticked


def _holding(store: ContextStore, waiting: set[str]) -> bool:
    """Whether a session not waiting at its prompt (a person retried it by hand, or rlx's
    continue started its turn) still has a network failure rlx may continue: it keeps the
    episode open until its turn ends, well or not. Read again after
    :func:`waiting_on_the_network` removed the ended ones."""
    for key, raw in store.list_meta(team_service.NET_WAIT).items():
        wait = team_service.NetWait.loads(raw) if key not in waiting else None
        if wait is not None and wait.tries < TRIES_PER_LINE:
            return True
    return False


def _box_cleared(one: Waiting) -> None:
    """A continue rlx gave up on (``boxed``, past its tries) whose box the person cleared
    instead of sending it: the row stops asking them to press Enter and says the turn failed,
    as before rlx typed. Read only (``fleet.box_text_of``); a box that cannot be read is left."""
    from aisquare.services import fleet as fleet_service  # lazy: the hooks import this module

    try:
        if fleet_service.box_text_of(one.agent) != "":
            return
    except Exception:  # a pane read never takes the tick down
        _log.warning("could not read %s's input box", one.agent.label, exc_info=True)
        return
    with store_session() as store:
        store.compare_meta(one.key, one.raw, replace(one.wait, boxed=False, held=0).dumps())


def _keep_checks(
    taken: NetRecord, hosts: list[str], check: Check, now: datetime, *, closing: bool
) -> NetRecord | None:
    """Each of ``hosts`` checked, kept over ``taken`` (the claim) by compare-and-set: a flush
    that answered while this ran wrote a newer record, which wins. ``closing``: nobody waits,
    so the outage ends once every host is found. The record as it stands after."""
    found = dict(taken.hosts)
    for host in hosts:
        try:
            state = check(host)
        except Exception:  # the check never takes the tick down
            _log.warning("the network check of %s failed", host, exc_info=True)
            continue
        if state in netcheck.STATES:
            found[host] = HostCheck(state, now)
    checked = replace(taken, hosts=found, state=headline(found))
    if closing and checked.settled:
        checked = replace(checked, open=False)
    with store_session() as store:
        if store.compare_meta(STATE_KEY, taken.dumps(), checked.dumps()):
            return checked
        return read_net_record(store)


@dataclass(frozen=True)
class FlushCheck:
    """What :func:`check_after_flush` found: the outage's state now, and the host its words name
    (``NetRecord.stale_host``)."""

    state: str
    host: str


def check_after_flush(check: Check | None = None) -> FlushCheck:
    """The check again once a person flushed the DNS cache (the app's *Flush DNS*): every host of
    an outage still open (the Anthropic API's when none is). Its answers are kept as the newest,
    whatever a tick was checking meanwhile (that tick's answer, older, is then dropped), so the
    next tick picks the agents up without waiting out :data:`CHECK_SECONDS`."""
    asked = check or _check_host
    with store_session() as store:
        record = read_net_record(store)
    live = record is not None and record.open
    hosts = sorted(record.hosts) if record is not None and live and record.hosts else []
    now = _now()
    found = {host: HostCheck(asked(host), now) for host in hosts or [netcheck.API_HOST]}
    if record is not None and live:
        with store_session() as store:
            current = read_net_record(store)
            if current is not None and current.open and current.episode == record.episode:
                merged = {**current.hosts, **found}
                kept = replace(current, hosts=merged, state=headline(merged))
                store.set_meta(STATE_KEY, kept.dumps())
                return FlushCheck(kept.state or netcheck.OK, kept.stale_host)
    return FlushCheck(headline(found) or netcheck.OK, _stale_host(found))


def _stale_host(hosts: Mapping[str, HostCheck]) -> str:
    return NetRecord("", hosts=hosts).stale_host


# --- the continue -------------------------------------------------------------------------------

TOLD_SAID: Final = "{label}: the network is back, so rlx told it to continue where it left off."
MAYBE_SAID: Final = (
    "{label}: the network is back. rlx typed it a continue, and tmux did not answer in time: "
    "rlx will press Enter on it once its pane answers, and won't type it again."
)
UNSENT_SAID: Final = (
    "{label}: the network is back. rlx typed it a continue, but its Enter did not go through: "
    "rlx will press it again."
)
STUCK_SAID: Final = (
    "{label}: rlx's continue is in its box, unsent, and rlx has stopped pressing Enter on it: "
    "open {label} and press Enter."
)
BESIDE_SAID: Final = (
    "{label}: rlx's continue went into its box beside text it did not type, so rlx did not "
    "send it: open {label}, and press Enter once the box says what you want sent."
)
DRAFT_SAID: Final = (
    "{label}: its box holds text rlx did not type beside rlx's continue, so rlx won't send it: "
    "open {label}, and press Enter once the box says what you want sent."
)
LOST_SAID: Final = (
    "{label}: rlx's continue never arrived in its box, and no turn has started: open {label} "
    "to retry."
)


def continue_agent(one: Waiting) -> bool:
    """Type :data:`~aisquare.core.netcheck.CONTINUE_LINE` into ``one``'s pane, or send the one
    already in its box, and note it on the board; whether it was sent. Once per failed turn,
    at most :data:`TRIES_PER_LINE` per line, an Enter pressed again counted as one
    (:func:`may_continue`); never into a dialog or over a draft (``fleet.quiet_prompt_refusal``,
    then the typing's own guard), a paste chip in the box being a person's paste, never rlx's
    one short line (``chips=False``); and only while its session still waits on that failure,
    read again right before.

    The mark is taken ``boxed`` before the paste, and cleared once it is sent: a ticker stopped
    between the paste and the Enter (the service's restart) leaves it so, and the next tick
    presses that Enter, or says the line never arrived. A line rlx typed is rlx's in the box,
    never a person's draft (:data:`~aisquare.core.netcheck.CONTINUE_TEXTS`, the old wordings
    too): the typing sends it with an Enter, never a second copy beside it. A continue is given
    back, for the next tick, only when nothing was typed. One tmux may still type (``maybe``),
    or whose Enter did not go through (``unsent``), stays taken and ``boxed``: each next tick
    presses its Enter once the pane answers, pasting nothing (``paste=False``). It is the
    person's, and the board and the row say to open the agent and press Enter: past the tries;
    at once with a person's text beside it; and past :data:`HOLDS_PER_LINE` looks that found its
    pane not ready for the Enter. A line that never arrived (the box empty once the pane
    answers) is the person's to retry."""
    from aisquare.services import delivery  # lazy: the hooks import this module
    from aisquare.services import fleet as fleet_service

    wait = one.wait
    resend = wait.boxed
    if not may_continue(wait):
        return False
    ours = netcheck.CONTINUE_TEXTS
    refused = fleet_service.quiet_prompt_refusal(one.agent, ours=ours, chips=False)
    if refused is not None:
        if resend:
            _boxed_held(one, refused)
        return False  # held: a dialog, a person's draft or a busy pane; the next tick asks again
    taken_wait = replace(wait, told=wait.count, tries=wait.tries + 1, boxed=True, held=0)
    taken = taken_wait.dumps()
    with store_session() as store:
        session = store.get_session(one.session.id)
        if session is None or _waits_on(store, one.agent, session, wait) is None:
            return False  # a newer hook: it moved on
        if not store.compare_meta(one.key, one.raw, taken):
            return False  # another ticker took it, or its line changed
    since = _now()

    def prompted() -> bool:  # its UserPromptSubmit stamps prompted_at (P0-W2a)
        with store_session() as store:
            now = store.get_session(one.session.id)
        return now is not None and now.prompted_at is not None and now.prompted_at >= since

    done = fleet_service.type_line(
        one.agent,
        netcheck.CONTINUE_LINE,
        acked=prompted,
        ours=ours,
        paste=not resend,
        chips=False,
    )
    typed = done.told.typed
    said: str | None
    if typed == "yes":
        _keep_mark(one, taken, replace(taken_wait, boxed=False))
        said = TOLD_SAID
    elif typed == "no" and done.in_box:
        # Beside a person's text, or behind a dialog that came up as it went in: theirs.
        _keep_mark(one, taken, replace(taken_wait, tries=TRIES_PER_LINE))
        said = BESIDE_SAID
    elif typed == "no" and resend and done.refused == delivery.NOT_IN_BOX:
        _keep_mark(one, taken, replace(taken_wait, boxed=False))
        said = LOST_SAID  # its box is empty (or another's): the paste never arrived
    elif typed == "no":
        with store_session() as store:  # nothing went in: the next tick may try again
            given_back = store.compare_meta(one.key, taken, one.raw)
        if given_back and resend:  # the typing's own guard held the Enter
            _boxed_held(one, done.refused or "")
        return False
    else:  # maybe, or unsent: rlx's line may sit in the box; its Enter is pressed next tick
        if taken_wait.tries >= TRIES_PER_LINE:
            said = STUCK_SAID
        elif resend:
            said = None  # said when it was typed; said again once rlx gives up
        else:
            said = MAYBE_SAID if typed == "maybe" else UNSENT_SAID
    if said is not None:
        _net_notice(one, said)
    return typed == "yes"


def _boxed_held(one: Waiting, why: str) -> None:
    """A continue in ``one``'s box (``boxed``), whose Enter a look held (``why``): a person's
    text beside it (``delivery.DRAFT_REFUSED``) makes it theirs at once; any other hold (a
    dialog, a busy pane, someone typing, tmux not answering), once :data:`HOLDS_PER_LINE` looks
    in a row found it so. Then rlx stops, and the board and the row say to open the agent and
    press Enter. By compare-and-set over the mark as read."""
    from aisquare.services import delivery  # lazy: the hooks import this module

    wait = one.wait
    draft = why == delivery.DRAFT_REFUSED
    handed = draft or wait.held + 1 >= HOLDS_PER_LINE
    kept = replace(wait, tries=TRIES_PER_LINE) if handed else replace(wait, held=wait.held + 1)
    with store_session() as store:
        if not store.compare_meta(one.key, one.raw, kept.dumps()):
            return  # another ticker, or a new failure folded meanwhile: theirs
    if handed:
        _net_notice(one, DRAFT_SAID if draft else STUCK_SAID)


def _net_notice(one: Waiting, said: str) -> None:
    team_service.hook_notice(
        one.session.project_id, said.format(label=one.agent.label), session_id=one.session.id
    )


def _keep_mark(one: Waiting, taken: str, kept: team_service.NetWait) -> None:
    """The mark as the typing left it, over the one this continue took (compare-and-set: a new
    failure folded meanwhile wins, and starts its line afresh)."""
    with store_session() as store:
        store.compare_meta(one.key, taken, kept.dumps())
