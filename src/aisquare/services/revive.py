"""rlx brings back the agents a signal it did not send ended (PK1).

One agent's pattern kill once sent SIGTERM to every agent on the machine. Their panes stayed
(``remain-on-exit``), so ``fleet restart`` could resume each one, but nothing did until the
person noticed. This module does what the person did, for a death no stop explains.

**What comes back** (:func:`_candidate`): an agent whose row the fleet recorded as died
(``ended_by`` ``died``, never ``stopped`` or paused: a ``fleet stop``, Stop all, a shutdown,
auto-stop, a pause, a reap of a stopped row or a hand-over is rlx's or the person's own),
with an exit status a signal from outside gives (:data:`KILLED_STATUSES`: SIGHUP, SIGKILL,
SIGTERM, as 128 plus the signal), its window still standing on its tmux
server (the live listing's 💤 row: a logout, a reboot or a server that went down takes the
windows with it, and nothing of that is brought back), still its label's newest row, its
task open and its project not fleet-paused. Not before :data:`AFTER` has passed since its
death, and not when it died over :data:`WINDOW` ago, unseen (its death is the person's then).

**How**: ``fleet.restart`` of the row, pinned to its id, as the person's Restart is: the
session resumes from its transcript, a fresh start with the hand-off prompt only when there
is none. Each restart is admitted as any dead agent's is, the burst guard (``busy_burst``)
included, so a batch of nine is not started at once: a held one (``capacity_busy``) is tried
again on a later look, once its hold has passed, and the rest of its project's batch with it.

**At most once per agent per** :data:`WINDOW`: an agent that dies so again within it of being
brought back is left for the person (:data:`KILLED_AGAIN`), its row a need that says why
(``FleetAgentStatus.killed_again``), where *Restart (resume)* is. While a revive is due, the
row raises no need at all (``FleetAgentStatus.reviving``): rlx is about to act, and a bell
then would ring for nothing (the relax principle).

**Never** while a hold is in force (:func:`hold_revives`): ``fleet shutdown`` takes one, as
rlx's own quit should, so an agent its own shutdown ended is never mistaken for one killed. Nor
with ``[fleet] revive_killed`` off (:data:`OFF`): a killed agent's row then reads crashed at
once, the person's to restart.

**Who looks**: the rlx service, every :data:`EVERY` seconds (``service_host.RevivePart``),
else an open asq that finds no service hosting it (``cli.ui.app``), as the held-back nudges
are taken. Each row is claimed in the store first (``team_meta``, a compare-and-set), so two
lookers never restart one agent twice.

**Said once per batch** (:func:`batch_said`), in plain words: ``9 agents were killed at 11:01;
rlx brought them back.`` On each board an agent came back on, in asq as a notice, and in the
menu bar's tooltip for :data:`NOTICE_FOR`.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal

from aisquare.core import event_time
from aisquare.core import program as prog
from aisquare.core.config import load_config
from aisquare.core.store import FLEET_RETIRED_META, store_session
from aisquare.services import agent_tmp

if TYPE_CHECKING:
    from aisquare.core.store import ContextStore
    from aisquare.models import FleetAgent, FleetAgentStatus, ProjectInfo
    from aisquare.services.fleet import RestartReceipt

_log = logging.getLogger(__name__)

_SIGNALS = {"SIGHUP": 1, "SIGKILL": 9, "SIGTERM": 15}
"""The signals only another process sends to end an agent, by their POSIX numbers (the same on
macOS and Linux; never read from ``signal``, which has no SIGKILL on Windows). Not SIGINT or
SIGQUIT: a terminal sends those for a person's Ctrl-C and Ctrl-\\ whenever it is not in raw
mode (the moments before Claude Code's prompt takes the keyboard), so a 130 or 131 may be the
person's quit. At its prompt, Claude Code ends with 0 for a double Ctrl-C and for ``/exit``
(``tests/test_claude_native.py``)."""
KILLED_STATUSES: frozenset[int] = frozenset(128 + number for number in _SIGNALS.values())
"""The exit statuses an agent ended from outside dies with: ``129``, ``137`` and ``143``. A
crash of its own (SIGSEGV, SIGABRT), a failing exit or a 130 is not one: it reads crashed, as
it always did, and Restart is the person's."""

AFTER = timedelta(seconds=15)
"""How long after its death an agent is brought back: what a logout or a shutdown takes to end
the looker too, and what a person who meant it takes to say so."""
WINDOW = timedelta(minutes=10)
"""At most one revive per agent in this long; killed again within it, it is left for the
person. A death seen later than this after it happened is the person's too."""
PENDING_FOR = AFTER + timedelta(minutes=2)
"""How long a death due a revive keeps its need quiet (``FleetAgentStatus.reviving``) when
nothing brings it back: no service and no asq to look, or a look that keeps failing."""
EVERY = 5.0
"""Seconds between two looks (the service's part; asq's frame when no service runs)."""
TAKE_STALE = timedelta(minutes=3)
"""A claim older than this whose looker never finished (it died mid-restart) is taken over."""
CLAIMS_READ = 100
"""How many of a dead agent's newest claims are read for one still open."""
KEEP_MARKS = timedelta(days=1)
"""How long a row's marks are kept: past any need they can raise."""
NOTICE_FOR = timedelta(hours=1)
"""How long the menu bar's tooltip says the last batch."""
BATCH_SPAN = timedelta(minutes=2)
"""Deaths this close to the batch's first are the same batch: a burst-held agent brought back
on a later look joins its batch's notice rather than raising one of its own."""

SHUTDOWN_HOLD = timedelta(minutes=10)
"""The hold ``fleet shutdown`` takes as it begins (:func:`hold_revives`): longer than any
shutdown."""
SHUTDOWN_TAIL = timedelta(minutes=1)
"""The hold it leaves as it ends, for the panes its kill phase is still ending."""
SHUTDOWN_HOLD_WHY = "rlx is shutting its agents down"

ACTOR = "revive"
"""Who restarts a killed agent (``spawned_by``): rlx acting alone, as ``usage-limit`` is."""
KILLED_AGAIN = "killed again within 10 minutes of being brought back"
"""Why an agent is left for the person (:data:`WINDOW`)."""

_CLAIM = "fleet:revive:"
"""``team_meta`` key prefix of a dead row's revive, by row id: JSON ``{"state", "at", "why"}``,
``state`` one of :data:`MarkState`."""
_REVIVED = "fleet:revived:"
"""``team_meta`` key prefix of when a label was last brought back: ``<project id>:<label>``."""
_HOLD = "fleet:revive_hold"
"""``team_meta`` key of the hold (:func:`hold_revives`): JSON ``{"until", "why"}``."""
_NOTICE = "fleet:revive_notice"
"""``team_meta`` key of the last batch's notice (:class:`Notice`, JSON)."""
NOTICE_ID_PREFIX = "rvv_"
"""A batch's id begins so."""

MarkState = Literal["taking", "held", "done", "left", "refused"]
"""A row's revive: being restarted; held for room (spawn admission's burst guard, a busy
machine), tried again once its hold has passed (``until``); brought back; left for the person
(killed again); or refused by the restart (its words kept): never tried again."""
_STATES: frozenset[str] = frozenset({"taking", "held", "done", "left", "refused"})
_FINAL: frozenset[str] = frozenset({"done", "left", "refused"})
HELD_RETRY = timedelta(minutes=1)
"""When a revive held for room with no time of its own (``CapacityRefused.retry_at``) is tried
again: never on every look."""
HELD_FOR = timedelta(hours=1)
"""How long after its death a revive held for room is tried again; past it, the agent's row
is the person's (crashed), as a death nothing brought back always was."""


def _now() -> datetime:
    return datetime.now(UTC)


def killed_by_signal(status: int | None) -> bool:
    """Whether an exit status is one an agent ended from outside dies with."""
    return status in KILLED_STATUSES


# --- the store's marks ------------------------------------------------------------------------


@dataclass(frozen=True)
class Mark:
    """A dead row's revive as the store keeps it."""

    state: MarkState
    at: datetime
    why: str | None = None
    until: datetime | None = None
    """A held one's: not tried again before this (the admission's ``retry_at``)."""

    def as_json(self) -> str:
        until = None if self.until is None else self.until.isoformat()
        return json.dumps(
            {"state": self.state, "at": self.at.isoformat(), "why": self.why, "until": until}
        )


def _decode_mark(raw: str) -> Mark | None:
    try:
        data = json.loads(raw)
        state = data["state"]
        at = datetime.fromisoformat(data["at"])
    except (ValueError, KeyError, TypeError):
        return None
    if state not in _STATES:
        return None
    why = data.get("why")
    try:
        until = datetime.fromisoformat(data["until"]) if data.get("until") else None
    except (ValueError, TypeError):
        until = None
    return Mark(state, at, why if isinstance(why, str) else None, until)


def revive_marks(store: ContextStore) -> dict[str, Mark]:
    """Every dead row's revive mark, by row id: one read, for a listing's flags."""
    found: dict[str, Mark] = {}
    for key, raw in store.list_meta(_CLAIM).items():
        mark = _decode_mark(raw)
        if mark is not None:
            found[key.removeprefix(_CLAIM)] = mark
    return found


def may_come_back(store: ContextStore, row: FleetAgent, now: datetime) -> bool:
    """Whether a look may still bring the dead ``row`` back by itself: a signal from outside ended
    it, and no look has settled it yet, in the time that looks have for it."""
    if row.ended_at is None or not killed_by_signal(row.exit_status) or _revives_are_off():
        return False
    mark = revive_marks(store).get(row.id)
    if mark is not None and mark.state in _FINAL:
        return False
    return now - row.ended_at <= (WINDOW if mark is None else HELD_FOR)


def _revived(store: ContextStore) -> dict[str, datetime]:
    """When each label was last brought back, by ``<project id>:<label>``."""
    found: dict[str, datetime] = {}
    for key, raw in store.list_meta(_REVIVED).items():
        try:
            found[key.removeprefix(_REVIVED)] = datetime.fromisoformat(raw)
        except ValueError:
            continue
    return found


def _label_key(row: FleetAgent) -> str:
    return f"{row.project_id}:{row.label}"


@dataclass(frozen=True)
class _Claim:
    """A row's revive this looker took (:func:`_take_revive`): its own mark, and the one it
    wrote over, if any, for :func:`_give_back`."""

    mine: str
    before: str | None


def _claim_revive(row: FleetAgent, now: datetime) -> bool:
    """Take ``row``'s revive for this looker (:func:`_take_revive`): whether it did."""
    return _take_revive(row, now) is not None


def _take_revive(row: FleetAgent, now: datetime) -> _Claim | None:
    """Take ``row``'s revive for this looker: written once, or over a held one whose hold has
    passed, or a claim :data:`TAKE_STALE` old whose looker never finished. ``None`` when
    another looker has it, or it is final. A compare-and-set each way: two lookers never both
    take one row."""
    key = _CLAIM + row.id
    mine = Mark("taking", now).as_json()
    with store_session() as store:
        if store.set_meta_once(key, mine):
            return _Claim(mine, None)
        raw = store.get_meta(key)
        old = _decode_mark(raw) if raw is not None else None
        if raw is None or old is None or not _retakable(old, now):
            return None
        return _Claim(mine, raw) if store.compare_meta(key, raw, mine) else None


def _give_back(row: FleetAgent, claim: _Claim) -> None:
    """Put ``row``'s revive back as it was before ``claim`` took it, untried: a hold that
    began since the look read it stopped its restart (:func:`held_now`), and a later look
    takes it as this one would have. Never raises: a claim not given back is taken again once
    :data:`TAKE_STALE` old."""
    key = _CLAIM + row.id
    try:
        with store_session() as store:
            if claim.before is None:
                store.delete_meta(key, expected=claim.mine)
            else:
                store.compare_meta(key, claim.mine, claim.before)
    except Exception:
        _log.warning("the revive of %s was not given back", row.label, exc_info=True)


def _retakable(mark: Mark, now: datetime) -> bool:
    if mark.state == "held":
        return mark.until is None or now >= mark.until
    return mark.state == "taking" and now - mark.at >= TAKE_STALE


def _mark_revive(
    row: FleetAgent,
    state: MarkState,
    now: datetime,
    why: str | None = None,
    *,
    until: datetime | None = None,
    by_rlx: bool = True,
) -> None:
    """``by_rlx=False`` is a done one's that another hand brought back: it does not count as
    rlx's own once per :data:`WINDOW`."""
    with store_session() as store:
        store.set_meta(_CLAIM + row.id, Mark(state, now, why, until).as_json())
        if state == "done" and by_rlx:
            store.set_meta(_REVIVED + _label_key(row), now.isoformat())


def _sweep_revive_marks(store: ContextStore, now: datetime) -> None:
    """Forget the marks older than :data:`KEEP_MARKS`, a notice past :data:`NOTICE_FOR`, and
    a retired assignment's record (:data:`FLEET_RETIRED_META`) once its row is gone or has
    been ended that long: one is kept while its row may still be brought back."""
    for key, raw in store.list_meta(_CLAIM).items():
        mark = _decode_mark(raw)
        if mark is None or now - mark.at > KEEP_MARKS:
            store.delete_meta(key, expected=raw)
    for key, raw in store.list_meta(_REVIVED).items():
        try:
            stale = now - datetime.fromisoformat(raw) > KEEP_MARKS
        except ValueError:
            stale = True
        if stale:
            store.delete_meta(key, expected=raw)
    for key, raw in store.list_meta(FLEET_RETIRED_META).items():
        try:
            row = store.get_fleet_agent(key.removeprefix(FLEET_RETIRED_META))
        except Exception:
            continue
        if row is None or (row.ended_at is not None and now - _utc(row.ended_at) > KEEP_MARKS):
            store.delete_meta(key, expected=raw)


# --- the hold ---------------------------------------------------------------------------------


def hold_revives(why: str, *, seconds: float) -> None:
    """No agent is brought back for ``seconds`` from now: ``fleet shutdown`` (and rlx's quit with
    its agents) takes one as it begins and renews it as it ends, so an agent its own going
    down ended reads as what it was. A later hold replaces an earlier one. Never raises: a
    hold the store refuses costs the hold, never the shutdown."""
    until = _now() + timedelta(seconds=seconds)
    try:
        with store_session() as store:
            store.set_meta(_HOLD, json.dumps({"until": until.isoformat(), "why": why}))
    except Exception:
        _log.warning("the revive hold could not be written", exc_info=True)


OFF = "bringing killed agents back is off"
"""Why no agent is brought back with ``[fleet] revive_killed`` off."""


def _revives_are_off() -> bool:
    """Whether the person turned this off (``[fleet] revive_killed``); a config that cannot be
    read says the default, on."""
    try:
        return not load_config(copy=False).fleet.revive_killed
    except Exception:
        return False


def revive_held(store: ContextStore, now: datetime) -> str | None:
    """Why no agent is brought back now (turned off, or a hold in force), else ``None``."""
    return OFF if _revives_are_off() else _hold_in_force(store, now)


def _hold_in_force(store: ContextStore, now: datetime) -> str | None:
    """Why a hold (:func:`hold_revives`) keeps agents down now, else ``None``."""
    raw = store.get_meta(_HOLD)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
        until = datetime.fromisoformat(data["until"])
    except (ValueError, KeyError, TypeError):
        return None
    if now >= until:
        return None
    why = data.get("why")
    return why if isinstance(why, str) and why else "held"


QUIT_WHY = "rlx is stopping or restarting its agents"
"""Why no agent is brought back while rlx's quit, restart or return of every agent runs."""
HOLD_UNREAD = "the revive hold could not be read"


def _quit_under_way() -> str | None:
    """:data:`QUIT_WHY` while rlx's quit, restart or return of every agent runs, in this process
    or another (``fleet.quit_under_way``), else ``None``: what it stops, a revive is not to start
    again under it."""
    from aisquare.services import fleet

    return QUIT_WHY if fleet.quit_under_way() else None


def held_now(now: datetime | None = None) -> str | None:
    """Why no agent may be brought back at this moment, else ``None``: a hold in force
    (:func:`revive_held`), or rlx's quit or restart of every agent under way. Asked again right
    before each restart of a batch (:func:`_revive`), and by ``fleet.spawn`` as a revive's window
    is about to open: a look's batch outlasts the moment it read the hold, and a quit or a
    shutdown begun meanwhile is not to see the rest of it start. A store that cannot be read
    holds it too."""
    moment = now or _now()
    try:
        with store_session() as store:
            why = revive_held(store, moment)
    except Exception:
        _log.warning("the revive hold could not be read", exc_info=True)
        return HOLD_UNREAD
    return why if why is not None else _quit_under_way()


def going_down(now: datetime | None = None) -> str | None:
    """Why rlx itself is to start no agent at this moment, else ``None``: a shutdown's hold, or
    rlx's quit or restart of every agent under way. :func:`held_now` without the person's own
    switch for killed agents, which says nothing of any other start (UM1's:
    ``services.one_model``)."""
    try:
        with store_session() as store:
            why = _hold_in_force(store, now or _now())
    except Exception:
        _log.warning("the revive hold could not be read", exc_info=True)
        return HOLD_UNREAD
    return why if why is not None else _quit_under_way()


def held_since(at: datetime) -> bool:
    """Whether the agents were taken down after ``at``: a hold was taken then
    (:func:`hold_revives`), over by now or not."""
    try:
        with store_session() as store:
            data = json.loads(store.get_meta(_HOLD) or "{}")
        return datetime.fromisoformat(data["until"]) > at
    except (ValueError, KeyError, TypeError):
        return False


# --- which rows ---------------------------------------------------------------------------------


def _killed_row(status: FleetAgentStatus) -> bool:
    """Whether the row is an agent a signal from outside ended, its window still standing: the
    listing's 💤 row, recorded died with :data:`KILLED_STATUSES`, never stopped or paused."""
    row = status.agent
    return (
        status.state == "exited"
        and not status.held
        and row.ended_at is not None
        and row.ended_by == "died"
        and row.paused_at is None
        and killed_by_signal(row.exit_status)
    )


def revive_flags(
    statuses: Sequence[FleetAgentStatus],
    store_marks: Mapping[str, Mark],
    heads: Mapping[str, str],
    now: datetime,
    *,
    on_hold: bool = False,
) -> dict[str, Literal["reviving", "killed_again"]]:
    """What a listing says of each killed row (``FleetAgentStatus.reviving``,
    ``killed_again``), by row id: ``killed_again`` for one left for the person; ``reviving``
    for one rlx is about to bring back (its label's newest row by ``heads``, label → row id,
    no hold in force): unlooked at within :data:`PENDING_FOR` of its death, being restarted,
    or held for room within :data:`HELD_FOR`. Any other killed row raises the need it always
    did (crashed)."""
    flags: dict[str, Literal["reviving", "killed_again"]] = {}
    for status in statuses:
        if not _killed_row(status):
            continue
        row = status.agent
        head = heads.get(row.label, row.id) == row.id
        flag = _flag_of(row, store_marks.get(row.id), now, head=head, on_hold=on_hold)
        if flag is not None:
            flags[row.id] = flag
    return flags


def _flag_of(
    row: FleetAgent, mark: Mark | None, now: datetime, *, head: bool, on_hold: bool
) -> Literal["reviving", "killed_again"] | None:
    """What :func:`revive_flags` says of one killed row: ``head`` when it is its label's newest
    row, ``on_hold`` when a hold is in force."""
    if mark is not None and mark.state == "left":
        return "killed_again"
    ended = row.ended_at
    if on_hold or ended is None or not head:
        return None
    if mark is None:
        pending = now - ended <= PENDING_FOR
    elif mark.state == "taking":
        pending = now - mark.at <= TAKE_STALE
    else:
        pending = mark.state == "held" and now - ended <= HELD_FOR
    return "reviving" if pending else None


def flagged_in(store: ContextStore, project_id: str, now: datetime) -> bool:
    """Whether a listing of ``project_id`` would flag a row (:func:`revive_flags`): one rlx is
    bringing back, or one left for the person. A reader that lists only projects with a live
    row (the needs scan) lists this one too: an incident that ends every agent leaves none
    live, and their rows must still say ``reviving``, never crashed. Reads the project's rows
    that ended within :data:`KEEP_MARKS`, the longest a flag lasts, and none of its history."""
    rows = store.fleet_agents_ended_since(project_id, now - KEEP_MARKS)
    newest = {row.label: row.id for row in rows}  # oldest first: each label's last is its newest
    killed = [
        row
        for row in rows
        if row.ended_by == "died" and row.paused_at is None and killed_by_signal(row.exit_status)
    ]
    if not killed:
        return False
    marks = revive_marks(store)
    on_hold = revive_held(store, now) is not None
    return any(
        _flag_of(row, marks.get(row.id), now, head=newest[row.label] == row.id, on_hold=on_hold)
        is not None
        for row in killed
    )


# --- the look -----------------------------------------------------------------------------------

Outcome = Literal["back", "held", "left", "refused", "already"]
"""What a look did with a killed agent: brought it back; held it for room; left it for the
person; its restart was refused; or another hand (the person's Restart, a Restart all) had
brought it back already (``fleet.AlreadyBack``), which is no failure and no news of rlx's."""


@dataclass(frozen=True)
class Revived:
    """One killed agent and what the look did with it."""

    project: ProjectInfo
    row: FleetAgent
    outcome: Outcome
    why: str | None = None
    until: datetime | None = None
    """A held one's: when it is tried again."""


@dataclass
class Look:
    """What one look found and did (:func:`look_for_killed`)."""

    held: str | None = None
    """Why it did nothing, or stopped its batch partway (a hold in force, rlx's quit under
    way: :func:`held_now`), else ``None``."""
    revived: list[Revived] = field(default_factory=list)
    notice: Notice | None = None
    """The batch's notice, when this look wrote or widened one."""

    @property
    def back(self) -> int:
        return sum(1 for one in self.revived if one.outcome == "back")


Restart = Callable[..., "RestartReceipt"]


@agent_tmp.no_sweep()
def look_for_killed(
    *,
    now: datetime | None = None,
    restart: Restart | None = None,
    with_live: bool = False,
) -> Look:
    """Bring back every agent a signal from outside ended, as the module says; what it did.

    Reads the agents of the projects the store says have a killed row due a look
    (:func:`_projects_to_read`), and with ``with_live`` every project with a live row too, so
    a death no listing recorded yet is recorded on the way (the service's look: no frame
    reads for it). Once each (``fleet.read_listings``, ``list_agents_many``: tmux asked once
    per server). An asq's look reads nothing more than its frames do: they record its shown
    projects' deaths, and the folded ones' sweep the rest (``cli.ui.app``). Then restarts the
    due ones, each project's manager last, to a team already back. ``restart`` stands in for
    ``fleet.restart`` in tests.

    It never sweeps the ended agents' temp folders, neither as it lists nor as it restarts one
    (``agent_tmp.no_sweep``): that is for the listings a person or an agent asks for, asq's
    frames, a reap and the watcher."""
    from aisquare.services import fleet

    moment = now or _now()
    with store_session() as store:
        why = revive_held(store, moment)
        if why is not None:
            return Look(held=why)
        _sweep_revive_marks(store, moment)
        store_marks = revive_marks(store)
        wanted = _projects_to_read(store, store_marks, moment, with_live=with_live)
        if not wanted:
            return Look()
        projects = [one for one in store.list_projects(all=True) if one.id in wanted]
        listings = fleet.read_listings(store, projects)
        revived = _revived(store)
    many = fleet.list_agents_many(listings)
    due: list[tuple[ProjectInfo, FleetAgentStatus]] = []
    for project_id, statuses in many.agents.items():
        project = listings.listings[project_id].project
        heads = _heads(statuses)
        for status in statuses:
            if _due_a_revive(status, store_marks.get(status.agent.id), heads, moment):
                due.append((project, status))
    if not due:
        return Look()
    return _revive(due, revived, moment, restart or fleet.restart)


def _projects_to_read(
    store: ContextStore, store_marks: Mapping[str, Mark], now: datetime, *, with_live: bool
) -> set[str]:
    """The projects a look reads, by id, from one query of each label's newest row: those with
    a row recorded killed that a look could act on now (past :data:`AFTER`, within
    :data:`WINDOW` unmarked, or held and its hold passed), and with ``with_live`` every
    project with a live row."""
    wanted: set[str] = set()
    for row in store.fleet_label_heads():
        if row.ended_at is None:
            if with_live:
                wanted.add(row.project_id)
            continue
        if (
            row.ended_by != "died"
            or row.paused_at is not None
            or not killed_by_signal(row.exit_status)
            or now - row.ended_at < AFTER
        ):
            continue
        mark = store_marks.get(row.id)
        if mark is None:
            due = now - row.ended_at <= WINDOW
        elif mark.state == "held":
            due = now - row.ended_at <= HELD_FOR and _retakable(mark, now)
        else:
            due = _retakable(mark, now)
        if due:
            wanted.add(row.project_id)
    return wanted


def worth_a_look(now: datetime | None = None) -> bool:
    """Whether an asq that hosts the look has anything to look at (:func:`_projects_to_read`):
    no worker starts, and nothing is read, for a home with no killed agent. ``False`` when
    the store cannot say, or a hold is in force."""
    moment = now or _now()
    try:
        with store_session() as store:
            if revive_held(store, moment) is not None:
                return False
            return bool(_projects_to_read(store, revive_marks(store), moment, with_live=False))
    except Exception:
        return False


def service_look() -> Look:
    """The service's look (``service_host.RevivePart``): with every project that has a live
    row, so a death is recorded though no asq is open to list it."""
    return look_for_killed(with_live=True)


def _heads(statuses: Iterable[FleetAgentStatus]) -> dict[str, str]:
    """Each label's newest row in a listing, label → row id."""
    newest: dict[str, FleetAgent] = {}
    for status in statuses:
        row = status.agent
        if row.label not in newest or row.created_at > newest[row.label].created_at:
            newest[row.label] = row
    return {label: row.id for label, row in newest.items()}


def _due_a_revive(
    status: FleetAgentStatus, mark: Mark | None, heads: Mapping[str, str], now: datetime
) -> bool:
    if not _killed_row(status) or heads.get(status.agent.label) != status.agent.id:
        return False
    ended = status.agent.ended_at
    if ended is None or now - ended < AFTER:
        return False
    if mark is None:
        return now - ended <= WINDOW
    if mark.state == "held":
        return now - ended <= HELD_FOR and _retakable(mark, now)
    return _retakable(mark, now)


def _work_over(statuses: Sequence[FleetAgentStatus]) -> dict[str, str]:
    """Why each row's work is over, by row id (``task is done``, ``task is dropped``): the
    rows never brought back, however their task was closed.

    The task a row names decides when it names one (``fleet._closed_tasks``). A row closing
    took its task off (``retire_fleet_assignments``: ``task done`` on the board does) names
    none, so the newer of what else says it had one decides: the record that retirement
    kept (:data:`FLEET_RETIRED_META`), and the newest task its session claimed on the board
    (an agent spawned with no task that took one, or one that went on to its next task).
    Closed, it is still no end for an agent that holds another open task
    (:func:`_holds_open_task`), nor ever for a manager, whose work is its team's. A task that
    cannot be read is not over: rlx brings the agent back, as before PK1."""
    from aisquare.models import CLOSED_STATUSES
    from aisquare.services import fleet

    closed = fleet._closed_tasks(statuses)
    with store_session() as store:
        for status in statuses:
            row = status.agent
            if row.task_id is not None or row.id in closed or row.is_manager:
                continue
            board = fleet._board_of_row(row)
            try:
                task_id = _last_task_of(store, row, board)
                task = store.get_task(task_id) if task_id is not None else None
                if task is None or task.status not in CLOSED_STATUSES:
                    continue
                if not _holds_open_task(store, row, board):
                    closed[row.id] = f"task is {task.status}"
            except Exception:
                _log.warning("the task of %s could not be read", row.label, exc_info=True)
    return closed


def _holds_open_task(store: ContextStore, row: FleetAgent, board: str) -> bool:
    """Whether ``row``'s session was at a task still open when it died: one it claimed on
    ``board`` that is neither closed nor another session's since. Read from its claims, not
    from the tasks: its death gave them back to the pool (``team.release_agent_claims``)."""
    from aisquare.models import CLOSED_STATUSES

    if row.session_id is None:
        return False
    claims = store.filtered_events(
        board, session_id=row.session_id, kind="task_claimed", limit=CLAIMS_READ
    )
    for task_id in {claim.task_id for claim in claims if claim.task_id is not None}:
        task = store.get_task(task_id)
        if (
            task is not None
            and task.status not in CLOSED_STATUSES
            and task.claimed_by in (None, row.session_id)
        ):
            return True
    return False


def _last_task_of(store: ContextStore, row: FleetAgent, board: str) -> str | None:
    """The task ``row`` last had though it names none (:func:`_work_over`): the one its
    retirement record keeps, or the newest its session claimed on ``board``, whichever came
    later; ``None`` with neither."""
    held: tuple[datetime, str] | None = None
    raw = store.get_meta(f"{FLEET_RETIRED_META}{row.id}")
    if raw is not None:
        try:
            record = json.loads(raw)
            held = (datetime.fromisoformat(record["at"]), str(record["task"]))
        except (ValueError, TypeError, KeyError):
            held = None
    if row.session_id is not None:
        claims = store.filtered_events(
            board, session_id=row.session_id, kind="task_claimed", limit=1
        )
        if claims and claims[-1].task_id is not None:
            claimed = (claims[-1].created_at, claims[-1].task_id)
            if held is None or _utc(claimed[0]) > _utc(held[0]):
                held = claimed
    return held[1] if held is not None else None


def _utc(when: datetime) -> datetime:
    """``when`` comparable with the store's stamps: one with no zone is UTC, as they are."""
    return when if when.tzinfo is not None else when.replace(tzinfo=UTC)


def _revive(
    due: Sequence[tuple[ProjectInfo, FleetAgentStatus]],
    revived: Mapping[str, datetime],
    now: datetime,
    restart: Restart,
) -> Look:
    from aisquare.services import fleet

    result = Look()
    closed = _work_over([status for _, status in due])
    paused: dict[str, bool] = {}
    # Each project whose restart this look was held for room, by its first held row: the rest
    # of its batch waits with it, never tried until that hold has passed.
    held_projects: dict[str, Revived] = {}
    ordered = sorted(due, key=lambda pair: pair[1].agent.is_manager)
    for project, status in ordered:
        row = status.agent
        if row.id in closed:
            # Its work is done: nothing to come back to. Marked, so no look reads it again
            # and its row says what it always did once its agent ended.
            if _claim_revive(row, now):
                _mark_revive(row, "refused", now, closed[row.id])
            continue
        if project.id not in paused:
            paused[project.id] = fleet.is_paused(project)
        if paused[project.id]:
            continue  # the owner's pause: nothing comes back until they resume it
        first_held = held_projects.get(project.id)
        if first_held is not None:
            if _claim_revive(row, now):
                _mark_revive(row, "held", now, first_held.why, until=first_held.until)
                result.revived.append(
                    Revived(project, row, "held", first_held.why, first_held.until)
                )
            continue
        last = revived.get(_label_key(row))
        ended = row.ended_at
        if last is not None and ended is not None and timedelta(0) <= ended - last < WINDOW:
            if _claim_revive(row, now):
                _mark_revive(row, "left", now, KILLED_AGAIN)
                result.revived.append(Revived(project, row, "left", KILLED_AGAIN))
            continue
        claim = _take_revive(row, now)
        if claim is None:
            continue  # another looker has it
        try:
            # Asked again right before each restart: a quit or a shutdown that began since
            # the look read the hold stops the rest of the batch, which waits untried.
            why = held_now(now)
            if why is not None:
                raise fleet.RevivesHeld(why)
            outcome = _restart_one(project, status, now, restart)
        except fleet.RevivesHeld as exc:
            _give_back(row, claim)
            result.held = exc.why
            break
        if outcome.outcome == "held":
            held_projects[project.id] = outcome
        result.revived.append(outcome)
    if result.revived:
        result.notice = _say_the_batch(result.revived, now)
    return result


def _restart_one(
    project: ProjectInfo, status: FleetAgentStatus, now: datetime, restart: Restart
) -> Revived:
    from aisquare.services import fleet

    row = status.agent

    def still_dead() -> None:
        fleet._still_to_restart(fleet.BulkRow(project, status))

    try:
        restart(
            project,
            row.label,
            agent_id=row.id,
            spawned_by=ACTOR,
            before_stop=still_dead,
            first_line=first_line(row),
        )
    except fleet.RevivesHeld:
        raise  # a hold that began as its window was to open: the caller gives the row back
    except fleet.AlreadyBack as exc:
        return _already_back(project, row, now, str(exc))
    except fleet.NoSuchAgent as exc:
        # Pinned to the killed row: its label is another row's now. One that runs is it back.
        why = str(exc)
        with store_session() as store:
            live = store.fleet_agent_by_label(project.id, row.label)
        if live is not None and live.id != row.id:
            return _already_back(project, row, now, why)
        return _refused(project, row, now, why)
    except fleet.CapacityRefused as exc:  # tried again on a later look, once there is room
        until = exc.retry_at or now + HELD_RETRY
        _mark_revive(row, "held", now, str(exc), until=until)
        return Revived(project, row, "held", str(exc), until)
    except Exception as exc:  # its refusal is its own: kept, never tried again
        return _refused(project, row, now, str(exc) or type(exc).__name__)
    _mark_revive(row, "done", now)
    return Revived(project, row, "back")


def _refused(project: ProjectInfo, row: FleetAgent, now: datetime, why: str) -> Revived:
    _mark_revive(row, "refused", now, why)
    _log.info("%s was not brought back: %s", row.label, why)
    return Revived(project, row, "refused", why)


def _already_back(project: ProjectInfo, row: FleetAgent, now: datetime, why: str) -> Revived:
    """``row``'s agent runs again by another hand (#1014): its revive is done, and not rlx's, so
    a kill soon after is one rlx has not brought it back from yet (:func:`_mark_revive`)."""
    _mark_revive(row, "done", now, why, by_rlx=False)
    _log.info("%s was back before its revive: %s", row.label, why)
    return Revived(project, row, "already", why)


def first_line(row: FleetAgent) -> str:
    """The first message of a brought-back agent: why it stopped, and what to do now. One line,
    as a resumed restart's always is; after the hand-off prompt when it starts fresh (no
    transcript), so it says nothing of a session."""
    return (
        f"You are {row.label}: a signal from outside rlx ended you (exit {row.exit_status}), "
        f"and rlx brought you back. Re-read `{prog.word()} board` and `git status`, then "
        "continue exactly where you left off without redoing work that is already committed. "
        "Stop processes only by PID, never by name or pattern."
    )


# --- the notice ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Notice:
    """One batch of killed agents, as rlx says it: ``id`` names the batch (asq notifies once per
    id), ``killed_at`` its first death, the counts what became of them."""

    id: str
    at: datetime
    killed_at: datetime
    killed: int
    back: int
    left: int = 0
    held_rows: tuple[str, ...] = ()
    """The rows still waiting for room (a later look brings them back)."""
    rows: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    """Its agents, ``<project id>:<label>``: a later death of one of them is news of its own."""
    boards: tuple[str, ...] = ()
    """The boards a line of it was written on."""
    last_killed_at: datetime | None = None
    """Its last death, when a later look widened it: the words then span the two."""

    @property
    def held(self) -> int:
        return len(self.held_rows)

    @property
    def said_as(self) -> str:
        """What asq says it once by: the batch and what became of it. A later look that
        brings a held agent back, or folds in a kill, is news; a retry still held is not."""
        return f"{self.id}/{self.killed}/{self.back}/{self.held}/{self.left}"

    def in_words(self, *, now: datetime | None = None) -> str:
        """The batch in plain words (:func:`batch_said`)."""
        return batch_said(self, now=now)

    def as_json(self) -> str:
        return json.dumps(
            {
                "id": self.id,
                "at": self.at.isoformat(),
                "killed_at": self.killed_at.isoformat(),
                "killed": self.killed,
                "back": self.back,
                "left": self.left,
                "held_rows": list(self.held_rows),
                "rows": list(self.rows),
                "labels": list(self.labels),
                "boards": list(self.boards),
                "last_killed_at": (
                    self.last_killed_at.isoformat() if self.last_killed_at is not None else None
                ),
            }
        )


def _decode_notice(raw: str | None) -> Notice | None:
    if raw is None:
        return None
    try:
        data = json.loads(raw)
        return Notice(
            id=str(data["id"]),
            at=datetime.fromisoformat(data["at"]),
            killed_at=datetime.fromisoformat(data["killed_at"]),
            killed=int(data["killed"]),
            back=int(data["back"]),
            left=int(data.get("left", 0)),
            held_rows=tuple(str(one) for one in data.get("held_rows", ())),
            rows=tuple(str(one) for one in data.get("rows", ())),
            labels=tuple(str(one) for one in data.get("labels", ())),
            boards=tuple(str(one) for one in data.get("boards", ())),
            last_killed_at=(
                datetime.fromisoformat(data["last_killed_at"])
                if data.get("last_killed_at")
                else None
            ),
        )
    except (ValueError, KeyError, TypeError):
        return None


def _agents(count: int) -> str:
    return f"{count} agent was" if count == 1 else f"{count} agents were"


def batch_said(notice: Notice, *, now: datetime | None = None) -> str:
    """A batch in plain words: ``9 agents were killed at 11:01; rlx brought them back.``; with
    some held for room, ``…; rlx brought 4 back, and brings the other 5 back as the machine
    has room.``; with some left, ``…; 2 were killed again soon after and wait for you.``"""
    count, back, held, left = notice.killed, notice.back, notice.held, notice.left
    when = event_time.stamp(notice.killed_at, now=now)
    last = notice.last_killed_at
    until = event_time.stamp(last, now=now) if last is not None else when
    spanned = f"between {when} and {until}" if until != when else f"at {when}"
    if left >= count:
        them = ("it", "it waits") if count == 1 else ("them", "they wait")
        return (
            f"{_agents(count)} killed again {spanned}, soon after rlx brought {them[0]} back; "
            f"{them[1]} for you."
        )
    one = count == 1
    if back >= count:
        tail = "rlx brought it back." if one else "rlx brought them back."
    elif back and held:
        tail = f"rlx brought {back} back, and brings the other {held} back as the machine has room."
    elif held >= count:
        tail = f"rlx brings {'it' if one else 'them'} back as the machine has room."
    elif held:
        tail = f"rlx brings {held} back as the machine has room."
    elif back:
        tail = f"rlx brought {back} back."
    else:
        tail = "rlx could not bring it back." if one else "rlx could not bring them back."
    if left:
        again = (
            "1 was killed again soon after and waits"
            if left == 1
            else f"{left} were killed again soon after and wait"
        )
        tail = f"{tail.removesuffix('.')}; {again} for you."
    return f"{_agents(count)} killed {spanned}; {tail}"


_SAID: frozenset[str] = frozenset({"back", "held", "left"})
"""The outcomes a notice counts: a restart's refusal is no news of rlx's, and the row says it."""


def _say_the_batch(revived: Sequence[Revived], now: datetime) -> Notice | None:
    """Write the batch's notice (a new one, or the open batch widened by a later look: a death
    within :data:`BATCH_SPAN` of its first, of an agent it does not hold yet or one it held for
    room), and its line on each board an agent of it was killed on, once per board. An agent of
    the batch killed again is news of its own. ``None`` when nothing was written."""
    counted = [one for one in revived if one.outcome in _SAID]
    if not counted:
        return None

    def outcomes(outcome: Outcome) -> int:
        return sum(1 for one in counted if one.outcome == outcome)

    first = min(one.row.ended_at or now for one in counted)
    last = max(one.row.ended_at or now for one in counted)
    seen = {one.row.id for one in counted}
    labels = {_label_key(one.row) for one in counted}
    held = {one.row.id for one in counted if one.outcome == "held"}
    try:
        with store_session() as store:
            base = _decode_notice(store.get_meta(_NOTICE))
            news: Sequence[Revived] = counted
            if base is not None and _widens(base, counted, first):
                rows = {*base.rows, *seen}
                # A retry still held for room is no news: its line was written when it was held.
                news = [
                    one
                    for one in counted
                    if not (one.outcome == "held" and one.row.id in base.held_rows)
                ]
                notice = Notice(
                    id=base.id,
                    at=now,
                    killed_at=min(base.killed_at, first),
                    killed=len(rows),
                    back=base.back + outcomes("back"),
                    left=base.left + outcomes("left"),
                    held_rows=tuple(sorted((set(base.held_rows) - seen) | held)),
                    rows=tuple(sorted(rows)),
                    labels=tuple(sorted({*base.labels, *labels})),
                    boards=base.boards,
                    last_killed_at=max(base.last_killed_at or base.killed_at, last),
                )
            else:
                notice = Notice(
                    id=NOTICE_ID_PREFIX + uuid.uuid4().hex[:16],
                    at=now,
                    killed_at=first,
                    killed=len(seen),
                    back=outcomes("back"),
                    left=outcomes("left"),
                    held_rows=tuple(sorted(held)),
                    rows=tuple(sorted(seen)),
                    labels=tuple(sorted(labels)),
                    last_killed_at=last,
                )
            notice = replace(notice, boards=_board_lines(store, notice, news, now))
            store.set_meta(_NOTICE, notice.as_json())
            return notice
    except Exception:  # the courtesy, never the revive
        _log.warning("the revive notice could not be written", exc_info=True)
        return None


def _widens(base: Notice, counted: Sequence[Revived], first: datetime) -> bool:
    """Whether this look's agents belong to the open batch ``base``: their first death within
    :data:`BATCH_SPAN` of its first, and none of them an agent of it seen again in a row of its
    own (killed again once it was back)."""
    if abs(first - base.killed_at) > BATCH_SPAN:
        return False
    return not any(
        _label_key(one.row) in base.labels and one.row.id not in base.rows for one in counted
    )


def _board_lines(
    store: ContextStore, notice: Notice, revived: Sequence[Revived], now: datetime
) -> tuple[str, ...]:
    """This look's news of the batch (``revived``) on each board an agent of it was killed on:
    that board's share, dated by its own agents' deaths, in the board's ``restarted`` kind, by
    rlx. A held agent that comes back later, or a kill a later look folds in, is a line of its
    own then. Each agent's own restart says it came back beside (``fleet.restart``'s line).
    Every board a line of the batch was written on, now."""
    from aisquare.services import fleet

    per_board: dict[str, list[Revived]] = {}
    for one in revived:
        per_board.setdefault(fleet._board_of_row(one.row), []).append(one)
    said_on = list(notice.boards)
    for board, ones in per_board.items():
        deaths = [one.row.ended_at or now for one in ones]
        share = Notice(
            id=notice.id,
            at=now,
            killed_at=min(deaths),
            last_killed_at=max(deaths),
            killed=len(ones),
            back=sum(1 for one in ones if one.outcome == "back"),
            left=sum(1 for one in ones if one.outcome == "left"),
            held_rows=tuple(one.row.id for one in ones if one.outcome == "held"),
        )
        fleet._team()._emit(store, board, "restarted", batch_said(share, now=now), actor=ACTOR)
        if board not in said_on:
            said_on.append(board)
    return tuple(said_on)


def latest_notice(store: ContextStore, now: datetime | None = None) -> Notice | None:
    """The last batch's notice while it is news (:data:`NOTICE_FOR`), else ``None``."""
    notice = _decode_notice(store.get_meta(_NOTICE))
    if notice is None or (now or _now()) - notice.at > NOTICE_FOR:
        return None
    return notice


def current_notice(now: datetime | None = None) -> Notice | None:
    """:func:`latest_notice` in a store session of its own; ``None`` when the store cannot be
    read: the notice is a courtesy, never a failure of its reader."""
    try:
        with store_session() as store:
            return latest_notice(store, now)
    except Exception:
        return None


def notice_line(now: datetime | None = None) -> str | None:
    """The last batch in plain words while it is news, for the service's status (the menu bar's
    tooltip); ``None`` when there is none, or the store cannot be read."""
    notice = current_notice(now)
    return None if notice is None else notice.in_words(now=now)


_TUI_LOOKED: list[float] = [float("-inf")]
"""When this process's asq last took the look (:func:`tui_look_due`), on the monotonic clock."""


def tui_look_due(clock: Callable[[], float] = time.monotonic) -> bool:
    """Whether an asq that hosts the look takes it now: at most once every :data:`EVERY`
    seconds in this process (its frame reads every two)."""
    now = clock()
    if now - _TUI_LOOKED[0] < EVERY:
        return False
    _TUI_LOOKED[0] = now
    return True


# --- running it in the background ---------------------------------------------------------------


class Looker:
    """One look at a time, on a thread of its own: a restart takes seconds, and neither the
    service's other parts nor asq's frame may wait on it."""

    def __init__(self, run: Callable[[], Look] | None = None) -> None:
        self._looks = run or look_for_killed
        self._thread: threading.Thread | None = None
        self.last: Look | None = None
        self.failed: str | None = None

    @property
    def looking(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def begin(self) -> bool:
        """Start a look unless one runs; whether one was started."""
        if self.looking:
            return False
        thread = threading.Thread(target=self._look_once, name="rlx-revive", daemon=True)
        self._thread = thread
        thread.start()
        return True

    def wait(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _look_once(self) -> None:
        try:
            self.last = self._looks()
            self.failed = None
        except Exception as exc:  # the next look tries again
            self.failed = str(exc) or type(exc).__name__
            _log.warning("the look for killed agents failed", exc_info=True)
