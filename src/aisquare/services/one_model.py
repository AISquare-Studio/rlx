"""One model and effort for every agent (UM1): the tick on the Accounts page.

``[agents.one_model.<agent>]`` holds the choice, one per kind of agent, because no model runs on
two of them. While it is on, every fleet agent of that kind runs it in every project, managers
and the captain included: a new one starts on it (:func:`at_launch`), a stopped, paused or
limited one comes back on it, and a running one is restarted onto it with its conversation, at
the end of its own turn (:func:`switch_ready`). Off, each role uses its own model, and no
running agent changes.

What wins, the last thing said first: a model named for one agent since the choice was made
(the Spawn dialog, ``fleet spawn`` or ``fleet restart --model`` by a person, ``/model`` in its
window); the choice; the role's own settings; the last pick; the agent's own default. A model an
agent names for another is passed over, and that agent is told, unless a person's own message
started its turn.

Running agents are switched one at a time, by one process of this home (a lock file), and
never within :data:`UNDO_SECONDS` of a change, so a wrong click is undone with nothing switched.
One is switched only while it waits at its prompt: not in a turn, nor with a question open, words
unsent, a message queued, or work of its own running, nor in a permission mode the restart would
not bring back. What stood in the way is kept (:class:`_PutOff`), said on the page, and asked
again at its next turn's end, else after a wait that grows. A switch cut off halfway leaves a
record (:class:`_Switching`) that the next look finds, so no agent stays stopped unsaid.

TWO THINGS MOVE AN AGENT, and no others: the person's choice, by its moment, and, where the
choice is of a name for the latest, a newer model than the choice had, once a reply of another
agent there is by it. Each moves one agent onto the choice at most once, and back at most once.
Every move is kept with the agent for good (:meth:`_Agent.may`), and is asked last, just before
the stop, whatever else is thought to be known: a version of the agent's program, its PATH, its
list or a name that changes by itself makes nobody due. A move back belongs to the move it takes
back: it is made whatever became of the choice since, so that no agent stays on a model that
nobody chose for it (:attr:`_Agent.owed`).

The first one switched on an account is the trial for the rest there (:class:`_Account`): Claude
Code does not refuse a model the plan lacks, it runs another, so what the first really runs
decides, by its own record of its replies (``AgentModelList.wrote``) and by nothing that a start
says. An account that could not run the choice is asked again when the person says so
(:func:`try_again`), when an agent there is seen to run it, or for a newer model.

The agent's adapter says which models there are and reads what a session reports
(``AgentAdapter.model_list``); nothing here names an agent.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from operator import attrgetter
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from aisquare.core import claude_accounts as accounts_core
from aisquare.core import locking, paths
from aisquare.core.agent_adapters import adapters, recorded_adapter
from aisquare.core.agent_adapters.types import AgentAdapter, AgentModelList, NativeChoice
from aisquare.core.config import OneModelSettings, load_config
from aisquare.core.store import ContextStore, store_session
from aisquare.models import ClaudeAccount, FleetAgent, LaunchSpec, ProjectInfo, TeamSession

if TYPE_CHECKING:
    from aisquare.services import hooks

UNDO_SECONDS = 10.0
"""How long after a change nothing is switched: the time a wrong click can be undone in."""

SETTLE_SECONDS = 5.0
"""How long an agent has waited at its prompt before it is switched
(``hooks.BEFORE_LIMIT_SETTLE_SECONDS``, for its reason): what a prompt typed at the turn's end
starts is on the board by then."""

TICK_SECONDS = 15.0
"""How often one process looks for agents to switch (:func:`tick_due`)."""

ASK_AGAIN_SECONDS = 30.0
ASK_AGAIN_MOST = 1800.0
"""How long an agent that could not be switched at its prompt is left alone: twice as long each
time, up to the second, and no longer than until its next turn ends."""

BETWEEN_SECONDS = 1.0
"""How long the worker rests between two switches: whatever waits for the first
(:data:`SWITCH_ENDS_WITHIN`) asks again each half second, and goes before the next."""

A_NEWER_ONE_EACH = timedelta(days=1)
"""How often, at most, a newer model moves one agent."""

MOVES_KEPT = 200
"""How many moves of an agent are remembered: more than any choice has."""

STILL_STOPPING = timedelta(seconds=60)
"""How long an agent whose switch was cut off may still be on its way out."""

ASKS_TMUX_FOR = timedelta(minutes=10)
"""How long tmux is asked again whether such an agent runs, where it does not say."""

CUT_OFF_TRIES = 3
"""How often an agent that such a switch left stopped is started again before it is said to be
stopped (``fleet.never_came_back``)."""

CUT_OFF_FOR = timedelta(days=1)
"""How old such a switch may be: an agent found later is said to be stopped, and not started."""

SWITCH_ENDS_WITHIN = 90.0
"""How long a stop, a pause or a restart of many agents, and rlx's quit, wait for the one agent
that is being switched: a stop and a start."""

SPAWNER = "one-model"
"""``FleetAgent.spawned_by`` of a replacement a switch started: rlx itself, no person."""

_CHOICE = "one-model-choice:{agent}"
"""The ``ui_state`` row that says since when the choice stands (:class:`Standing`)."""
_AGENT = "one-model-agent:{project}:{label}"
"""What is kept of one agent (:class:`_Agent`), by label: a relabel moves it and a reset clears
it (``store._FLEET_LABEL_MOVES``)."""
_ACCOUNT = "one-model-account:{agent}:{slot}"
"""What one account ran when it was asked for the choice (:class:`_Account`)."""
_MODELS = "one-model-models:{agent}"
"""The first and the newest model that replies to the choice were by (:class:`_Models`)."""
_SWITCHING = "one-model-switching"
"""The switch under way (:class:`_Switching`): there is one at a time."""

_sleep: Callable[[float], None] = time.sleep


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _when(value: object) -> datetime | None:
    try:
        found = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return found if found is None or found.tzinfo is not None else found.replace(tzinfo=UTC)


def _object(raw: str | None) -> dict[str, object]:
    """``raw`` as a JSON object; empty for none, or a row that is not one."""
    try:
        data = json.loads(raw) if raw else None
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _words(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


# --- the choice, and since when it stands -------------------------------------------------------


@dataclass(frozen=True)
class Choice:
    """The model and effort every agent of one kind runs. ``effort`` ``None`` is the model's
    own default."""

    model: str
    effort: str | None = None


def chosen(kind: AgentAdapter, found: OneModelSettings | None = None) -> Choice | None:
    """The choice for ``kind``'s agents as the config holds it (``found``, for a caller that
    read it); ``None`` while it is off, for an agent that takes no part, and for a config that
    cannot be read, which changes no agent."""
    models = kind.model_list
    if models is None:
        return None
    if found is None:
        try:
            found = load_config(copy=False).agents.one_model.get(kind.id)
        except Exception:
            return None
    if found is None or not found.on:
        return None
    if not found.model:
        return Choice(models.start.model or "", found.effort or models.start.effort)
    return Choice(found.model, found.effort or None)


def any_on() -> bool:
    """Whether any kind of agent has the choice on: what a hook asks first."""
    try:
        return any(one.on for one in load_config(copy=False).agents.one_model.values())
    except Exception:
        return False


@dataclass(frozen=True)
class Standing:
    """The choice and since when it stands, with the one before it while the change is new.

    ``choice`` ``None`` is off. Going back to ``before`` within :data:`UNDO_SECONDS` gives it
    back its own ``since``, as if nothing had been clicked."""

    choice: Choice | None
    since: datetime
    before: Choice | None = None
    before_since: datetime | None = None

    def settled(self, now: datetime) -> bool:
        return now - self.since >= timedelta(seconds=UNDO_SECONDS)


def _load(raw: str | None) -> Standing | None:
    data = _object(raw)
    since = _when(data.get("since"))
    if since is None:
        return None

    def one(value: object) -> Choice | None:
        if not isinstance(value, dict) or not _words(value.get("model")):
            return None
        return Choice(str(value["model"]), _words(value.get("effort")))

    return Standing(
        one(data.get("choice")), since, one(data.get("before")), _when(data.get("before_since"))
    )


def _dump(standing: Standing) -> str:
    return json.dumps(
        {
            "choice": asdict(standing.choice) if standing.choice else None,
            "since": standing.since.isoformat(),
            "before": asdict(standing.before) if standing.before else None,
            "before_since": standing.before_since.isoformat() if standing.before_since else None,
        }
    )


def standing(store: ContextStore, kind: AgentAdapter, *, now: datetime | None = None) -> Standing:
    """``kind``'s choice and since when, a change of the config noted the first time any
    process sees it: the page's own save, ``config set`` and an edit of the file alike."""
    now = now or _now()
    choice = chosen(kind)
    key = _CHOICE.format(agent=kind.id)
    for _ in range(3):
        raw = store.ui_state(key)
        held = _load(raw)
        if held is None:
            if choice is None:
                return Standing(None, datetime.min.replace(tzinfo=UTC))
            fresh = Standing(choice, now)
        elif held.choice == choice:
            return held
        elif held.settled(now):
            fresh = Standing(choice, now, held.choice, held.since)
        elif held.before_since is not None and held.before == choice:
            fresh = Standing(choice, held.before_since)
        else:
            fresh = Standing(choice, now, held.before, held.before_since)
        if store.replace_ui_state(key, raw, _dump(fresh)):
            return fresh
    return _load(store.ui_state(key)) or Standing(choice, now)


# --- what is kept of an agent, and of an account --------------------------------------------------


@dataclass(frozen=True)
class _Was:
    """What an agent was started on before its switch, each ``None`` where nothing named one
    (``fleet.started_on``), and the model its session reported, which the page shows."""

    model: str | None = None
    effort: str | None = None
    ran: str | None = None


@dataclass(frozen=True)
class _PutOff:
    """Why an agent that waits was not switched, by its window or its conversation, which the
    board does not say: it is not asked again for ``since``'s choice until ``until``, or its
    next turn's end."""

    since: str
    until: datetime
    times: int = 1
    why: str | None = None
    """What the page says of it; ``None`` for what passes by itself in a moment."""


_BACK = "<"
"""Marks a move back, beside the key of the move it takes back."""


@dataclass(frozen=True)
class _Agent:
    """What is kept of one fleet agent, carried from its row to its replacement's."""

    row: str
    named: datetime | None = None
    """When a person last named a model or an effort for this agent alone."""
    tried: str | None = None
    """The move last made, or tried, by its key (:attr:`_Account.moment`)."""
    moves: tuple[str, ...] = ()
    """Every move it had, by its key: one onto the choice at a moment of the person's, one for
    each newer model, and each one back. None is made twice."""
    newer_at: datetime | None = None
    """When a newer model last moved it."""
    failed: str | None = None
    """Why it could not be made; ``None`` for one that was."""
    was: _Was | None = None
    """What it was started on before the switch ``tried``, for one whose account then cannot run
    the choice: it is put back on exactly that, once."""
    ended: str | None = None
    """Its last turn's end while the choice was on (``hooks._TurnEnd``): what it began since is
    read from there."""
    put_off: _PutOff | None = None
    left: bool = False
    """It is stopped for the switch ``tried``, or about to be, and nothing runs in its place."""
    returned: bool = False
    """It is back on what it was started with. Should its account run the choice after all, that
    is said, and a person's restart puts it on it."""
    took: bool | None = None
    """Whether it answers by the model that the launch it runs now was given; ``None`` until a
    reply says so. Kept of one that has a :attr:`was`, and true for good once it did."""
    settled: bool = False
    """What it answers by, in the place of the model it was moved to, is a later choice: it stays
    where it is. Started again, or moved on, it still has what it goes back to."""

    @property
    def unsettled(self) -> _Was | None:
        """What it goes back to should its move not take: carried on until a reply of it has
        said that it did, whatever is pressed, picked or started again meanwhile."""
        return None if self.took or self.returned else self.was

    @property
    def owed(self) -> _Was | None:
        """What it is to go back to whatever the choice says by now, unless another choice moves
        it on: rlx moved it, and it answers by another model than the one it was moved to."""
        return self.unsettled if self.took is False and not self.settled else None

    @property
    def goes_back(self) -> bool:
        """Whether rlx stops it, or stopped it, to go back: also before a word of it, where
        another agent there has shown that their account runs another model."""
        return self.unsettled is not None and f"{self.tried}{_BACK}" in self.moves

    @property
    def is_to_go_back(self) -> bool:
        """Whether that is still to be done."""
        return self.owed is not None and not self.goes_back

    @property
    def could_not_go_back(self) -> bool:
        """Whether that was refused, for :attr:`failed`: it stays until a person starts it again,
        or another choice moves it on."""
        return self.goes_back and self.failed is not None

    def may(self, key: str, now: datetime, *, back: bool = False) -> bool:
        """THE bound: whether it has the move ``key`` left, onto the choice or ``back``. It
        looks at nothing else, so that nothing else makes an agent go round."""
        if back:
            return f"{key}{_BACK}" not in self.moves
        if key in self.moves:
            return False
        newer = not key.endswith("|")
        return not newer or self.newer_at is None or now - self.newer_at >= A_NEWER_ONE_EACH

    def _having(self, *keys: str) -> tuple[str, ...]:
        fresh = [key for key in dict.fromkeys(keys) if key not in self.moves]
        return (*self.moves, *fresh)[-MOVES_KEPT:]

    def _with_its_way_back(self, key: str) -> tuple[str, ...]:
        """Its moves, with the one back from ``key`` still to come."""
        return tuple(one for one in self.moves if one != f"{key}{_BACK}")

    def moved(self, key: str, now: datetime, *also: str) -> _Agent:
        """It, with the move ``key`` onto the choice made, which starts it on the newest model
        there is: with ``also`` had, the move that model would be."""
        newer = not key.endswith("|") and key not in self.moves
        return replace(
            self,
            tried=key,
            settled=False,
            moves=self._having(f"{key.rpartition('|')[0]}|", key, *also),
            newer_at=now if newer else self.newer_at,
        )

    def has(self, moment: str, *also: str, started_from: _Was | None = None) -> _Agent:
        """It, on the choice of ``moment`` with no switch: as it ran the choice already, or by a
        start that followed the page, ``started_from`` what it ran until then. That was its move
        onto it, with one back should its account not run the choice."""
        tried = self.tried if (self.tried or "").startswith(moment) else moment
        now = replace(self, tried=tried, failed=None, returned=False)
        if started_from is not None:
            now = replace(now, was=started_from, moves=now._with_its_way_back(tried or moment))
        elif tried != self.tried:
            now = replace(now, was=self.unsettled, settled=self.unsettled is not None)
        return replace(now, moves=now._having(moment, *also))

    def was_before(self, key: str) -> _Was | None:
        """:attr:`was` while the switch ``tried`` was one of ``key`` (or what it starts with):
        one to an earlier choice says nothing of where this one leaves it."""
        ours = self.tried is not None and self.tried.startswith(key)
        return self.was if ours and self.failed is None else None


def _agent_key(row: FleetAgent) -> str:
    return _AGENT.format(project=row.project_id, label=row.label)


def _agent(store: ContextStore, row: FleetAgent) -> _Agent:
    """``row``'s record; an empty one where the label's is another agent's. One that was not
    written on from its predecessor's row, with its conversation, is still its own."""
    data = _object(store.ui_state(_agent_key(row)))
    holder = _words(data.get("row"))
    if holder != row.id:
        before = store.get_fleet_agent(holder) if holder is not None else None
        same = before is not None and before.session_id == row.session_id is not None
        if before is None or not same or before.created_at > row.created_at:
            return _Agent(row.id)
    moves = data.get("moves")
    return _Agent(
        row.id,
        named=_when(data.get("named")),
        tried=_words(data.get("tried")),
        moves=tuple(one for one in moves if isinstance(one, str))
        if isinstance(moves, list)
        else (),
        newer_at=_when(data.get("newer_at")),
        failed=_words(data.get("failed")),
        was=_load_was(data.get("was")),
        ended=_words(data.get("ended")),
        put_off=_load_put_off(data.get("put_off")),
        left=data.get("left") is True,
        settled=data.get("settled") is True,
        returned=data.get("returned") is True,
        took=took if isinstance(took := data.get("took"), bool) else None,
    )


def _load_was(data: object) -> _Was | None:
    if not isinstance(data, dict):
        return None
    return _Was(_words(data.get("model")), _words(data.get("effort")), _words(data.get("ran")))


def _load_put_off(data: object) -> _PutOff | None:
    if not isinstance(data, dict):
        return None
    since, until, times = _words(data.get("since")), _when(data.get("until")), data.get("times")
    if since is None or until is None or not isinstance(times, int):
        return None
    return _PutOff(since, until, times, _words(data.get("why")))


def _keep(store: ContextStore, row: FleetAgent, how: Callable[[_Agent], _Agent]) -> _Agent:
    """Change ``row``'s record by ``how``, over what another process wrote since it was read: a
    move that is kept is never lost, nor a replacement's record to one for the row it replaced.
    ``how`` may refuse by raising: nothing is written then."""
    key = _agent_key(row)
    while True:
        raw = store.ui_state(key)
        before = _agent(store, row)
        after = how(before)
        holder = _words(_object(raw).get("row"))
        if after == before and holder == row.id:
            return after
        since = store.get_fleet_agent(holder) if holder not in (None, row.id) else None
        if since is not None and since.created_at > row.created_at:
            return after
        if store.replace_ui_state(key, raw, json.dumps(asdict(after), default=datetime.isoformat)):
            return after


@dataclass(frozen=True)
class _Account:
    """What an account ran when it was asked for the choice: ``can`` is ``None`` while its
    first agent has not finished a turn on it. It speaks for the choice of ``since`` alone, and
    is asked again at ``again``, or for a newer model than ``against`` (:func:`_asked`)."""

    since: str
    again: str = ""
    """When the person last had it asked again (:func:`try_again`)."""
    can: bool | None = None
    label: str | None = None
    row: str | None = None
    leaves: str | None = None
    """That agent's row while it is stopped for it and nothing runs in its place yet: what it
    wrote until then was of the model before, and says nothing of this one."""
    newest: str | None = None
    """The newest model a reply there was by, on the choice."""
    given: datetime | None = None
    """The latest start of an agent that answered by :attr:`newest`: one started before it would
    be given that model by a restart, one started since was not."""
    against: str | None = None
    """The newest model the choice had anywhere as this account was found not to run it; empty
    for none."""

    @property
    def moment(self) -> str:
        """What the key of each move there begins with: the choice's moment, and the person's
        last *Try again* on this account."""
        return f"{self.since}|{self.again}|"

    @property
    def asked_anew(self) -> bool:
        """Whether it could not run the choice, and is asked again for a newer model."""
        return self.can is None and self.against is not None


@dataclass(frozen=True)
class _Models:
    """The models that replies to the choice of ``since`` were by, on any account."""

    since: str
    first: str
    newest: str


def _models_of(store: ContextStore, kind: AgentAdapter, since: str) -> _Models | None:
    data = _object(store.ui_state(_MODELS.format(agent=kind.id)))
    first, newest = _words(data.get("first")), _words(data.get("newest"))
    if first is None or newest is None or data.get("since") != since:
        return None
    return _Models(since, first, newest)


def _account(store: ContextStore, kind: AgentAdapter, slot: int) -> _Account | None:
    """The account's record as it was last written, whichever choice it is of."""
    data = _object(store.ui_state(_ACCOUNT.format(agent=kind.id, slot=slot)))
    since, can, again, against = (data.get(one) for one in ("since", "can", "again", "against"))
    if not isinstance(since, str) or not since:
        return None
    return _Account(
        since,
        again if isinstance(again, str) else "",
        can if isinstance(can, bool) else None,
        _words(data.get("label")),
        _words(data.get("row")),
        _words(data.get("leaves")),
        _words(data.get("newest")),
        _when(data.get("given")),
        against if isinstance(against, str) else None,
    )


def _asked(store: ContextStore, kind: AgentAdapter, slot: int, held: Standing) -> _Account:
    """What the account says of the choice that stands: nothing yet where it was asked for an
    earlier one, nor where the choice has a newer model since it could not run it."""
    since, models = held.since.isoformat(), kind.model_list
    found = _account(store, kind, slot)
    if found is None or found.since != since:
        return _Account(since)
    if found.can is False and models is not None:
        had = _models_of(store, kind, since)
        if had is not None and models.later(had.newest, found.against or had.first):
            return replace(found, can=None, label=None, row=None, leaves=None)
    return found


def _keep_account(store: ContextStore, kind: AgentAdapter, slot: int, kept: _Account) -> None:
    raw = json.dumps(asdict(kept), default=datetime.isoformat)
    store.set_ui_state(_ACCOUNT.format(agent=kind.id, slot=slot), raw)


def _answered(
    store: ContextStore, kind: AgentAdapter, slot: int, account: _Account, *, can: bool
) -> _Account:
    """Keep that ``account`` runs the choice, or not."""
    had = _models_of(store, kind, account.since) if not can else None
    against = None if can else had.newest if had is not None else ""
    told = replace(account, can=can, against=against)
    _keep_account(store, kind, slot, told)
    return told


def try_again(agent: str, slot: int) -> None:
    """The person has ``slot``'s account of ``agent`` asked for the choice once more: a new
    moment for the agents there alone, whatever was tried before. ``settings.try_one_model_again``
    says who may."""
    kind = recorded_adapter(agent)
    if kind is None or chosen(kind) is None:
        return
    now = _now()
    with store_session() as store:
        account = _asked(store, kind, slot, standing(store, kind, now=now))
        fresh = _Account(account.since, now.isoformat(), newest=account.newest, given=account.given)
        _keep_account(store, kind, slot, fresh)


# --- a launch ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Shared:
    """What the choice decides of one launch. ``model`` ``None`` leaves the model to what a
    person named for the agent, and so ``effort``; an ``effort`` of ``""`` is the model's own
    default: the launch is given none. ``exact``: what the agent was started on before, put back
    as it was named, whatever its account says of the choice (:class:`_Was`)."""

    model: str | None
    effort: str | None
    said: str
    exact: bool = False


@dataclass(frozen=True)
class Launch:
    """:func:`at_launch`'s answer: the launch's own model and effort less what the choice
    passes over, what the choice decides, and what the receipt says of it."""

    model: str | None
    effort: str | None
    shared: Shared | None = None
    named: bool = False
    """A person names a model or an effort for this agent alone, now."""
    put_back: bool = False
    """The agent is started on what it ran before its switch: that is done with."""
    notes: tuple[str, ...] = ()


def _said(kind: AgentAdapter, choice: Choice) -> str:
    """``Opus (latest) at high effort``, as the page names the choice."""
    models = kind.model_list
    assert models is not None  # a choice is of an agent that has a list
    listed = {one.name: one.label for one in models.offers(())}
    label = listed.get(choice.model) or models.shown(choice.model, _homes(kind))
    return f"{label} at {choice.effort} effort" if choice.effort else label


def at_launch(
    kind: AgentAdapter,
    *,
    back: str | None,
    replay: bool,
    model: str | None,
    effort: str | None,
    typed: NativeChoice,
    a_person: Callable[[], bool],
) -> Launch:
    """What the choice decides of a launch of ``kind``'s agent, before its account is known.

    ``back`` is the row a replacement stands in for, ``replay`` whether it starts what its
    spawn recorded (a restart, a switch, a fork). ``model`` and ``effort`` are what this launch
    was given, ``typed`` what a new spawn's own arguments name; ``a_person`` whether a person
    asked for it. Fails open: a store that cannot be read leaves the launch as it was."""
    as_given = Launch(model, effort)
    if kind.model_list is None:
        return as_given
    now = _now()
    try:
        with store_session() as store:
            held = standing(store, kind, now=now)
            row = store.get_fleet_agent(back) if back and replay else None
            kept = _judged(store, kind, row, _agent(store, row)) if row is not None else None
            account = _account_of(store, kind, row, held) if row is not None else None
            listed = row is None or _in_its_list(store, kind, row, held.choice)
    except Exception:
        return as_given
    choice, since = held.choice, held.since
    # Every start follows the page as it stands, and never a choice that was taken away. The
    # time to undo a click in is for the agents that run: one that rlx or another agent starts
    # again within it is started as it ran.
    if choice is None or (replay and not held.settled(now) and not a_person()):
        if kept is None or kept.was is None:
            return as_given
        # With the choice taken away, one that no reply says runs it is on its own again, and so
        # is one that a switch had just stopped.
        own = kept.unsettled if choice is None or kept.left else kept.owed
        if model or own is None:
            return replace(as_given, named=choice is None and bool(model))
        gave = _asked_for(kind, row.launch_spec) if row is not None else NativeChoice()
        said = _said(kind, Choice(gave.model or "", gave.effort))
        back_on = Shared(own.model or "", effort or own.effort or "", said, exact=True)
        return Launch(None, None, back_on, put_back=True)
    # One that is the choice's own names nothing: the Spawn dialog sends what it showed.
    asked_model = next((m for m in (model, typed.model) if m and m != choice.model), None)
    asked_effort = next((e for e in (effort, typed.effort) if e and e != choice.effort), None)
    said = _said(kind, choice)
    effort_of = choice.effort or "" if _takes_effort(kind, choice) else None
    if asked_model or asked_effort:
        if a_person():
            return Launch(
                model,
                effort,
                Shared(
                    None if asked_model else choice.model,
                    None if asked_effort else effort_of,
                    said,
                ),
                named=True,
            )
        passed_over = " and ".join(
            word
            for word in (
                f"the model {asked_model}" if asked_model else "",
                f"the effort {asked_effort}" if asked_effort else "",
            )
            if word
        )
        note = (
            f"{passed_over} {'are' if asked_model and asked_effort else 'is'} not used: every "
            f"{kind.label} agent runs {said}, the one model chosen on the Accounts page. Only "
            "a person changes it, or names another for one agent"
        )
        return Launch(None, None, Shared(choice.model, effort_of, said), notes=(note,))
    if replay and kept is not None and kept.named is not None and kept.named >= since:
        return as_given  # what a person named for this agent stays
    if (
        kept is not None
        and account is not None
        and (account.can is False or not listed or kept.goes_back)
    ):
        was = kept.was_before(account.moment) or kept.unsettled
        if was is None:
            return as_given  # its account cannot run the choice: it stays on what it ran
        back_on = Shared(was.model or "", was.effort or "", said, exact=True)
        return Launch(None, None, back_on, put_back=True)
    return Launch(None, None, Shared(choice.model, effort_of, said))


def _in_its_list(
    store: ContextStore, kind: AgentAdapter, row: FleetAgent, choice: Choice | None
) -> bool:
    """Whether the account that ``row``'s agent runs on can be asked for ``choice`` at all."""
    if choice is None or kind.model_list is None:
        return True
    return kind.model_list.can_ask(choice.model, _home(kind, _slot_of(store, kind, row)))


def _takes_effort(kind: AgentAdapter, choice: Choice) -> bool:
    models = kind.model_list
    return models is not None and bool(models.efforts(choice.model, ()))


def in_home(
    kind: AgentAdapter, shared: Shared, *, account: ClaudeAccount | None, home: Path
) -> tuple[Shared | None, str | None]:
    """``shared`` as the account a launch chose runs it, and what the receipt says where it
    does not: the model that account is asked for (``AgentModelList.asked``), or ``None`` for
    one another company's models run on, which keeps its own, one whose list lacks the model, and
    one that was asked and ran another."""
    from aisquare.services import account_provider

    models = kind.model_list
    if models is None or shared.model is None or shared.exact:
        return shared, None
    routed = (
        account_provider.of_account(account)
        if account is not None
        else account_provider.of_home(kind.id, home)
    )
    if routed is not None:
        return None, None
    slot = account.slot if account is not None else _plain(kind)
    refused = not models.can_ask(shared.model, home)
    if not refused:
        with contextlib.suppress(Exception), store_session() as store:
            held = standing(store, kind)
            its = held.choice is not None and held.choice.model == shared.model
            refused = its and _asked(store, kind, slot, held).can is False
    if refused:
        name = models.shown(shared.model, (home,))
        return None, (
            f"{account_name(kind, slot)} cannot use {name}: this agent starts on the account's "
            "own default"
        )
    return replace(shared, model=models.asked(shared.model, home) or ""), None


def launched(row: FleetAgent, *, back: str | None, named: bool, put_back: bool = False) -> None:
    """Keep what is known of the agent ``row`` stands for now: its predecessor's record
    (``back``, the row it replaces), or a new one, that a person named its model (``named``),
    and that it is back on what it ran before its switch (``put_back``)."""
    kind = recorded_adapter(row.agent)
    with store_session() as store:
        before = store.get_fleet_agent(back) if back else None
        kept = _agent(store, before) if before is not None else _Agent(row.id)
        if before is not None and kind is not None:
            kept = _judged(store, kind, before, kept)
        # Named for it alone, back on it, or on what it was moved to and ran: there is nothing
        # to go back to. Nor is there where it is started on just that.
        over = put_back or named or kept.took
        own = None if over else kept.unsettled
        same = own is not None and kind is not None and _is_started_on(kind, row, own)
        fresh = replace(
            kept,
            row=row.id,
            named=_now() if named else kept.named,
            was=None if over or same else kept.was,
            took=None,
            returned=put_back or kept.returned,
            settled=False,
            ended=None,
            put_off=None,
            left=False,
        )
        if fresh != _Agent(row.id) or store.ui_state(_agent_key(row)) is not None:
            _keep(store, row, lambda _: fresh)
        if back is not None:
            _trial_goes_on(store, back, row)
        if not put_back:
            _tried_by_its_start(store, row, before, own)


def _tried_by_its_start(
    store: ContextStore, row: FleetAgent, before: FleetAgent | None, own: _Was | None
) -> None:
    """An agent that a spawn or a restart started on the choice, as the page stood, had its move
    onto it as one that was switched to it. Where it ran something else as the agent of
    ``before``, or was still to go back to its ``own``, that is what it goes back to: nobody
    chose what its account may run in the choice's place."""
    kind = recorded_adapter(row.agent)
    if kind is None or chosen(kind) is None:
        return
    look = _Looking(store, _now()).look(row, kind)
    if look is None or not look.runs_it or look.state not in ("started", "due"):
        return
    if own is None and before is not None:
        own = _ran_until(store, kind, before)
    if own is not None and _is_started_on(kind, row, own):
        own = None
    _had_its_move(store, look, own)


def _is_started_on(kind: AgentAdapter, row: FleetAgent, own: _Was) -> bool:
    """Whether the launch of ``row``'s agent named just what ``own`` was started on."""
    gave = _asked_for(kind, row.launch_spec)
    return (own.model, own.effort) == (gave.model, gave.effort)


def _ran_until(store: ContextStore, kind: AgentAdapter, row: FleetAgent) -> _Was:
    """What ``row``'s agent was started on, and the model it answered by last."""
    from aisquare.services import fleet

    session, models = store.get_session(row.session_id) if row.session_id else None, kind.model_list
    began = fleet.started_on(row, session)
    wrote = _wrote(models, row, session) if models is not None else None
    return _Was(began.model, began.effort, wrote or began.model)


def _had_its_move(store: ContextStore, look: Look, started_from: _Was | None = None) -> None:
    """Keep that ``look``'s agent is on the choice, by no switch of rlx's."""
    _keep(
        store,
        look.row,
        lambda kept: kept.has(look.moment, *look.also, started_from=started_from),
    )


def _asked_with(
    store: ContextStore, row: FleetAgent
) -> tuple[AgentAdapter, int, _Account | None] | None:
    """What is kept of the account that ``row``'s agent runs on, with where it is kept."""
    kind = recorded_adapter(row.agent)
    if kind is None or kind.model_list is None:
        return None
    slot = _slot_of(store, kind, row)
    return kind, slot, _account(store, kind, slot)


def _trial_goes_on(store: ContextStore, stopped: str, started: FleetAgent) -> None:
    """Where the agent of the row ``stopped`` is its account's first on the choice, ``started``
    is it from now on. Not on a model that its person named for it: what it answers by then says
    nothing of the choice, and the next agent there is the trial."""
    found = _asked_with(store, started)
    if found is None:
        return
    kind, slot, account = found
    if account is None or stopped not in (account.row, account.leaves):
        return
    named, since = _agent(store, started).named, standing(store, kind).since
    if account.can is None and named is not None and named >= since:
        first = replace(account, row=None, label=None, leaves=None)
    else:
        first = replace(account, row=started.id, label=started.label, leaves=None)
    _keep_account(store, kind, slot, first)


def named_in_window(store: ContextStore, row: FleetAgent, at: datetime | None) -> bool:
    """A person's ``/model`` or ``/effort`` in ``row``'s window, run ``at``: it is that agent's
    alone, and it goes back to nothing after it. Whether the choice is on, where it is no pick
    for the next agents either."""
    kind = recorded_adapter(row.agent)
    if kind is None:
        return False
    on, since = chosen(kind) is not None, at is None or at >= row.created_at
    if not on and _agent(store, row).was is None:
        return False

    def names(kept: _Agent) -> _Agent:
        return replace(
            kept,
            named=(at or _now()) if on else kept.named,
            was=None if since else kept.was,
        )

    _keep(store, row, names)
    if on:
        _trial_goes_on(store, row.id, row)
    return on


# --- one running agent against the choice ---------------------------------------------------------

State = Literal["due", "switching", "started", "on", "back", "cannot", "failed", "named", "own"]
"""Where one agent stands against the choice that stands now (:func:`_state` decides):

``due``        runs something else, and was not tried on this choice: it is to be switched.
``switching``  was stopped for it this moment, and nothing runs in its place yet.
``started``    was started on it, and no reply has said so yet; or it had its move, and a reply
               is by another model. It is not moved again.
``on``         a reply says that it runs the choice.
``back``       was its account's first on the choice, and that account cannot run it: it goes
               back to what it was started with, once.
``cannot``     is on an account that cannot run the choice, and stays on what it has.
``failed``     could not be switched: it still runs what it had, or nothing runs in its place.
``named``      keeps the model that a person named for it since the choice was made.
``own``        is on an account that runs another company's models."""

Event = Literal[
    "it is stopped for the switch",
    "it is started again",
    "that is refused for the moment",
    "that is refused",
    "it stops with an error as it starts",
    "a person starts it again",
    "a reply of it is by the choice",
    "a reply of it, its account's first, is by another model",
    "a later reply of it is by another model",
    "its account turns out not to run the choice",
    "its account turns out to run the choice",
    "its account, that sent it back, turns out to run the choice",
    "a reply there is by a newer model",
    "a person has its account tried again",
    "a person names a model for it",
    "a person changes the choice",
]
"""What may happen to an agent while the choice is on. A new version of the coding agent is none:
it moves nobody until a reply is by a newer model."""

LEADS_TO: Mapping[State, Mapping[Event, State]] = {
    "due": {
        "it is stopped for the switch": "switching",
        "that is refused": "failed",
        "a person starts it again": "started",
        "its account turns out not to run the choice": "cannot",
        "a person names a model for it": "named",
    },
    "switching": {
        "it is started again": "started",
        "that is refused for the moment": "due",
        "that is refused": "failed",
        "a person starts it again": "started",
    },
    "started": {
        "it stops with an error as it starts": "failed",
        "a reply of it is by the choice": "on",
        "a reply of it, its account's first, is by another model": "back",
        "its account turns out not to run the choice": "back",
        "a reply there is by a newer model": "due",
        "a person has its account tried again": "due",
        "a person names a model for it": "named",
        "a person changes the choice": "due",
    },
    "on": {
        "a person starts it again": "started",
        "a later reply of it is by another model": "started",
        "a reply there is by a newer model": "due",
        "a person names a model for it": "named",
        "a person changes the choice": "due",
    },
    "back": {
        "it is started again": "cannot",
        "that is refused": "cannot",
        "a person starts it again": "cannot",
        "its account turns out to run the choice": "started",
        "a reply there is by a newer model": "due",
        "a person has its account tried again": "due",
        "a person names a model for it": "named",
        "a person changes the choice": "due",
    },
    "cannot": {
        "its account turns out to run the choice": "due",
        "its account, that sent it back, turns out to run the choice": "failed",
        "a reply there is by a newer model": "due",
        "a person has its account tried again": "due",
        "a person names a model for it": "named",
        "a person changes the choice": "due",
    },
    "failed": {
        "a person starts it again": "started",
        "a reply there is by a newer model": "due",
        "a person has its account tried again": "due",
        "a person names a model for it": "named",
        "a person changes the choice": "due",
    },
    "named": {"a person changes the choice": "due"},
    "own": {},
}
"""What leads from one state to the next (tests/test_one_model_states.py walks it). Whatever is not
here leaves an agent where it is: another look, another agent's failure, an update of its
program. An agent is ``due`` once for the person's choice, once for each time they have its
account tried again, and once for each newer model; each of them takes it ``back`` at most once
(:meth:`_Agent.may`). Only one that was ``started`` on this choice from something else goes back:
one that a spawn started on it has nothing to go back to, and is ``cannot`` where the table says
``back``. A newer model, and an account that is tried again, make one ``due`` that was
``started`` and answered by another; one with no reply yet is asked at its first. Until a reply
of it is by the model it was moved to, whatever comes leaves it what it goes back to
(:attr:`_Agent.unsettled`). One that is stopped has no state, but for ``failed`` and while it is
being switched."""


@dataclass(frozen=True)
class _Facts:
    """What is known of one agent that decides where it stands. Each of this choice alone: what
    was kept of an earlier one is no fact."""

    own: bool = False
    """Its account runs another company's models."""
    named: bool = False
    """A person named a model for it since the choice was made."""
    refused: bool = False
    """Its account's list lacks the model, or its first agent there ran another."""
    ran_it: bool = False
    """Its own last reply is by the choice."""
    was: bool = False
    """It was started on the choice from something else, which is kept, and not put back yet."""
    asked: bool = False
    """What it was started on, or its last reply, is the choice, with its effort, and nothing
    newer is there for it."""
    leaves: bool = False
    """It is being stopped for the switch, and its replacement is not there."""
    tried: bool = False
    """It had this move already (:meth:`_Agent.may`)."""
    failed: bool = False
    """That could not be made, or its account sent it back."""


def _state(facts: _Facts) -> State:
    """THE decision: :data:`State` from what is known, the first that holds."""
    if facts.own:
        return "own"
    if facts.named:
        return "named"
    if facts.refused and not facts.ran_it:
        return "back" if facts.was else "cannot"
    if facts.leaves:
        return "switching"
    if facts.asked:
        return "on" if facts.ran_it else "started"
    if facts.tried:
        return "failed" if facts.failed else "started"
    return "due"


@dataclass(frozen=True)
class Look:
    """One running agent, against its kind's choice."""

    row: FleetAgent
    session: TeamSession | None
    kind: AgentAdapter
    choice: Choice
    state: State
    runs: str | None
    """The model it runs, as its session reports it."""
    effort: str | None = None
    slot: int = 0
    key: str = ""
    """The move it is due for, or would go back from: :attr:`moment`, and the newer model."""
    moment: str = ""
    """What the key of each move of it now begins with (:attr:`_Account.moment`)."""
    also: tuple[str, ...] = ()
    """The move that a start of it now has with it: onto the newest model there is."""
    asked: bool = False
    """It runs the choice, and nothing newer is there for it (:attr:`_Facts.asked`)."""
    runs_it: bool = False
    """It runs the choice, by what it was given where no reply has said so."""
    waits: str | None = None
    """Why it was not switched at its prompt, for the page."""
    again: bool = False
    """The person may have its account tried again (:func:`try_again`)."""
    why: str | None = None
    trial: bool = False
    """Its account's first agent on the choice has not finished a turn yet: it waits."""
    after: str | None = None
    """What that agent is called where it stopped as it was started on the choice: this one waits
    until that one runs."""
    ends: bool = False
    """It is about to be stopped for good: finished, or its manager's work is wrapping up."""
    owed: bool = False
    """It goes back from an earlier choice (:attr:`_Agent.owed`): :attr:`choice` is that one."""
    untried: bool = False
    """Its account was not asked for the choice yet, nor is it this moment."""
    stays: str | None = None
    """That it stays on a model that it was to go back from, and why, for the page."""


def _home(kind: AgentAdapter, slot: int) -> Path:
    """The config dir ``slot``'s agent reads; its plain one for a slot that is not listed."""
    for account in accounts_core.list_accounts():
        if account.slot == slot and account.agent == kind.id:
            return accounts_core.agent_config_dir(account)
    return kind.config_dir(Path.home(), {})


def _homes(kind: AgentAdapter) -> list[Path]:
    """The config dirs of every account of ``kind``'s, its plain one last."""
    found: list[Path] = []
    with contextlib.suppress(Exception):
        found = [
            accounts_core.agent_config_dir(account)
            for account in accounts_core.list_accounts()
            if account.agent == kind.id
        ]
    plain = kind.config_dir(Path.home(), {})
    return found if plain in found else [*found, plain]


def account_name(kind: AgentAdapter, slot: int) -> str:
    """What the page calls ``slot``'s account."""
    with contextlib.suppress(Exception):
        for account in accounts_core.list_accounts():
            if account.slot == slot and account.agent == kind.id:
                return accounts_core.label(account)
    return f"account {slot}"


def _plain(kind: AgentAdapter) -> int:
    """The slot of ``kind``'s plain home: an agent's row names it, or names none."""
    return accounts_core.kind(kind.id).plain_slot


def _slot(kind: AgentAdapter, row: FleetAgent, session: TeamSession | None) -> int:
    """The account ``row``'s agent runs on, by slot; its plain one where nothing says."""
    from aisquare.services import claude_accounts

    account = session.account if session is not None else None
    found = claude_accounts.leaving_slot(row.account_slot, account)
    return found if found is not None else _plain(kind)


def _slot_of(store: ContextStore, kind: AgentAdapter, row: FleetAgent) -> int:
    return _slot(kind, row, store.get_session(row.session_id) if row.session_id else None)


def _account_of(
    store: ContextStore, kind: AgentAdapter, row: FleetAgent, held: Standing
) -> _Account:
    """What ``row``'s account says of the choice (:func:`_asked`)."""
    return _asked(store, kind, _slot_of(store, kind, row), held)


def _reads(
    store: ContextStore, models: AgentModelList, row: FleetAgent, session: TeamSession | None
) -> str | None:
    """The model that ``row``'s agent answered by since it was started, as its own record of its
    replies says (``AgentModelList.wrote``): once a turn of it has ended, and not off a turn that
    a command gave a model of its own. Never ``TeamSession.model``: a resumed session still shows
    what it ran before there, and Kimi Code its home's default."""
    from aisquare.services import model_memory

    if session is None or session.state == "working" or session.prompted_at is None:
        return None
    if session.prompted_at < row.created_at or model_memory.by_command(row, store):
        return None
    return _wrote(models, row, session)


def _wrote(models: AgentModelList, row: FleetAgent, session: TeamSession | None) -> str | None:
    path = session.transcript_path if session is not None else None
    return models.wrote(Path(path), row.created_at) if path else None


def _says(
    store: ContextStore, models: AgentModelList, row: FleetAgent, session: TeamSession | None
) -> str | None:
    """The model of ``row``'s agent's newest reply since it was started, its turn over or not: a
    turn can last hours, and its first words say it. Not where a command gave the last turn a
    model of its own."""
    from aisquare.services import model_memory

    return None if model_memory.by_command(row, store) else _wrote(models, row, session)


def _judged(store: ContextStore, kind: AgentAdapter, row: FleetAgent, kept: _Agent) -> _Agent:
    """``kept`` of ``row``'s agent as it is started again: whether its move took, by what it has
    said so far, where no turn's end has noted that. What one said that was stopped for a move is
    of the model before it."""
    models = kind.model_list
    if kept.was is None or kept.took is not None or kept.left or models is None:
        return kept
    session = store.get_session(row.session_id) if row.session_id else None
    said, given = _says(store, models, row, session), _asked_for(kind, row.launch_spec).model
    if said is None or given is None:
        return kept
    return replace(kept, took=models.meets(given, said, _home(kind, _slot(kind, row, session))))


def _asked_for(kind: AgentAdapter, spec: LaunchSpec | None) -> NativeChoice:
    """The model and the effort a launch was given: by its own options, or by those rlx kept
    beside them."""
    if spec is None:
        return NativeChoice()
    typed = kind.native_choice(spec.extra_args)
    return NativeChoice(typed.model or spec.model, typed.effort or spec.effort)


class _Looking:
    """One pass over the running agents: what several of them share is read once. ``called`` is
    what a line of the page calls an agent."""

    def __init__(
        self,
        store: ContextStore,
        now: datetime,
        called: Callable[[FleetAgent], str] = attrgetter("label"),
    ) -> None:
        self.store, self.now, self.called = store, now, called
        self._standings: dict[str, Standing] = {}
        self._homes: dict[tuple[str, int], Path] = {}
        self._routed: dict[tuple[str, int], bool] = {}

    def standing(self, kind: AgentAdapter) -> Standing:
        if kind.id not in self._standings:
            self._standings[kind.id] = standing(self.store, kind, now=self.now)
        return self._standings[kind.id]

    def home(self, kind: AgentAdapter, slot: int) -> Path:
        if (kind.id, slot) not in self._homes:
            self._homes[kind.id, slot] = _home(kind, slot)
        return self._homes[kind.id, slot]

    def routed(self, kind: AgentAdapter, slot: int) -> bool:
        from aisquare.services import account_provider

        if (kind.id, slot) not in self._routed:
            self._routed[kind.id, slot] = account_provider.of_slot(kind.id, slot) is not None
        return self._routed[kind.id, slot]

    def rows(self) -> Iterator[tuple[FleetAgent, AgentAdapter]]:
        """Every running agent of a kind whose choice is on."""
        for row in self.store.live_fleet_agents():
            kind = recorded_adapter(row.agent)
            if kind is not None and self.standing(kind).choice is not None:
                yield row, kind

    def look(self, row: FleetAgent, kind: AgentAdapter) -> Look | None:
        """``row`` against its kind's choice; ``None`` while the choice is off."""
        from aisquare.services import model_memory

        held, models = self.standing(kind), kind.model_list
        if held.choice is None or models is None:
            return None
        choice, store = held.choice, self.store
        session = store.get_session(row.session_id) if row.session_id else None
        slot, spec, kept = _slot(kind, row, session), row.launch_spec, _agent(store, row)
        ran = model_memory.model_running(row, store) if kind.capabilities.model_ladders else None
        gave = _asked_for(kind, spec)
        reads, home = _reads(store, models, row, session), self.home(kind, slot)
        says = reads or _says(store, models, row, session)
        # What a command in its window named since, which no launch gave it (`Running`).
        window, level, by_name = gave.model, gave.effort, None
        if ran is not None:
            if ran.now.model != ran.launched.model:
                window = by_name = ran.now.model or ""
            level = ran.now.effort if ran.now.effort != ran.launched.effort else level
        # Else what it was started on, by its own options or by rlx where nothing names a model;
        # never what its start reports, which may be its home's default. Not known where neither
        # says, nor where a command named another or a reply of it was by another.
        given = gave.model or kind.default_model(home)
        if by_name is not None or kept.took is False:
            given = None
        model = by_name or says or given
        effort = (ran.now.effort if ran is not None else None) or gave.effort
        since = held.since
        found = Look(row, session, kind, choice, "own", says or model, effort, slot)
        if self.routed(kind, slot):
            return found
        named = kept.named is not None and kept.named >= since
        if named or not models.can_ask(choice.model, home):
            return replace(found, state=_state(_Facts(named=named, refused=True)))
        account = self._tried(kind, _asked(store, kind, slot, held), choice, home, slot)
        meets = bool(model) and models.meets(choice.model, model or "", home)
        runs_it = (
            meets
            and models.whole(choice.model, window)
            and _on_effort(kind, models, choice, home, level, session)
        )
        newest = self._newest(kind, account)
        did_not_take = not runs_it and (kept.returned or kept.failed is not None)
        strayed = says is not None and not _by_the_choice(kind, models, choice, row, says, home)
        newer = self._newer(kind, account, row, newest, None if did_not_take or strayed else model)
        moment = account.moment
        # One that did not have its move onto the choice yet has that, and the newest with it.
        key = f"{moment}{newer}" if newer is not None and moment in kept.moves else moment
        left, was = _switching(store), kept.was_before(moment)
        facts = _Facts(
            refused=account.can is False,
            ran_it=says is not None and models.meets(choice.model, says, home),
            was=was is not None and kept.may(kept.tried or "", self.now, back=True),
            asked=runs_it and newer is None,
            leaves=left is not None and left.row == row.id,
            tried=not kept.may(key, self.now),
            failed=kept.failed is not None or kept.returned,
        )
        found = replace(
            found,
            state=_state(facts),
            key=key,
            moment=moment,
            also=(f"{moment}{newest}",) if newest is not None else (),
            asked=facts.asked,
            runs_it=runs_it,
            waits=_why_it_waits(kept, held, session),
        )
        if found.state == "back" and was is not None:
            went = kept.tried or key
            # A newer model that the choice had elsewhere by then is no new one for it later.
            had = (f"{moment}{account.against}",) if account.against else ()
            ran_before = was.ran or was.model
            return replace(found, key=went, also=had, runs=ran_before, effort=was.effort)
        first = account.row or account.leaves
        if found.state == "started" and not facts.asked:
            runs = says or gave.model or models.asked(choice.model, home)
            return replace(found, runs=runs, untried=account.can is None and first is None)
        if found.state == "failed":
            sent = f"its account could not run {models.shown(choice.model, (home,))} when it tried"
            stays = _why_it_stays(kept, self.called(row), found.runs, models, home)
            return replace(found, why=kept.failed or sent, again=True, stays=stays)
        if found.state == "cannot":
            stays = _why_it_stays(kept, self.called(row), found.runs, models, home)
            return replace(found, again=True, stays=stays)
        if found.state != "due" or account.can is not None:
            return found
        gone = store.get_fleet_agent(account.row) if account.row is not None else None
        after = self.called(gone) if gone is not None and gone.ended_at is not None else None
        return replace(
            found,
            trial=first is not None and first != row.id,
            after=after,
            again=after is not None,
        )

    def to_move(self, row: FleetAgent, kind: AgentAdapter) -> Look | None:
        """``row`` as the worker takes it: against the choice, and, where that is off or does not
        move it on, on its way back from an earlier one that it did not run. So is one whose move
        onto this one was cut off before it was stopped: it had that, and nobody asks its account
        by it."""
        found = self.look(row, kind)
        if found is not None and found.state not in ("cannot", "failed") and not found.untried:
            return found
        store, held, kept = self.store, self.standing(kind), _agent(self.store, row)
        was, key = kept.owed, kept.tried
        if was is None or key is None or not kept.is_to_go_back:
            return found
        session = store.get_session(row.session_id) if row.session_id else None
        slot, gave = _slot(kind, row, session), _asked_for(kind, row.launch_spec)
        if self.routed(kind, slot):
            return found
        return Look(
            row,
            session,
            kind,
            Choice(gave.model or "", gave.effort),
            "back",
            was.ran or was.model,
            was.effort,
            slot,
            key=key,
            moment=f"{held.since.isoformat()}||",
            owed=True,
        )

    def _newest(self, kind: AgentAdapter, account: _Account) -> str | None:
        """The newest model that a start on ``account`` is known to be given: the one a reply
        there was by; where it is asked anew, the one it is asked for."""
        if not account.asked_anew:
            return account.newest
        had = _models_of(self.store, kind, account.since)
        return had.newest if had is not None else None

    def _newer(
        self,
        kind: AgentAdapter,
        account: _Account,
        row: FleetAgent,
        newest: str | None,
        runs: str | None,
    ) -> str | None:
        """``newest`` where it is newer than what ``row``'s agent ``runs``, and a restart would
        give it that; for one whose move did not take (``None``), where it is newer than the
        first that the choice had. ``None`` for any other."""
        models = kind.model_list
        if newest is None or models is None:
            return None
        if account.asked_anew:
            return newest
        if account.given is None or row.created_at >= account.given:
            return None
        had = _models_of(self.store, kind, account.since)
        than = runs or (had.first if had is not None else newest)
        return newest if models.later(newest, than) else None

    def _tried(
        self, kind: AgentAdapter, account: _Account, choice: Choice, home: Path, slot: int
    ) -> _Account:
        """``account`` with what its first agent's newest reply was written by, while no turn of
        it has ended: a turn can last hours, and its first words say it. One whose first agent is
        gone without a word is asked again by the next, but not where it could not even start
        (:func:`_never_came_up`): the next would stop as well."""
        from aisquare.services import model_memory

        models = kind.model_list
        if account.can is not None or models is None:
            return account
        if account.row is None:
            left = _switching(self.store) if account.leaves is not None else None
            under_way = left is not None and left.row == account.leaves
            return account if under_way else replace(account, leaves=None)
        row = self.store.get_fleet_agent(account.row)
        if row is not None and _never_came_up(self.store, row):
            return account
        if row is None or row.ended_at is not None:
            return replace(account, row=None)
        session = self.store.get_session(row.session_id) if row.session_id else None
        wrote = _wrote(models, row, session)
        if wrote is None:
            return account
        met = _by_the_choice(kind, models, choice, row, wrote, home)
        if not met and "model" in model_memory.named_since(row, self.store):
            return replace(account, row=None)  # its person's word, not its account's
        return _answered(self.store, kind, slot, account, can=met)


def _was_started_on(kind: AgentAdapter, choice: Choice, row: FleetAgent, home: Path) -> bool:
    """Whether ``row``'s agent was started on the model of ``choice``, whatever it answers by."""
    models, given = kind.model_list, _asked_for(kind, row.launch_spec).model
    if models is None:
        return False
    asked = models.asked(choice.model, home)
    return given == asked or (given is not None and models.meets(choice.model, given, home))


def _by_the_choice(
    kind: AgentAdapter,
    models: AgentModelList,
    choice: Choice,
    row: FleetAgent,
    wrote: str,
    home: Path,
) -> bool:
    """Whether a reply of ``row``'s agent, which was started on the choice, is by it: by what it
    means now, or by what that start was given, as Codex's list may name another first since."""
    given = _asked_for(kind, row.launch_spec).model
    return any(models.meets(name, wrote, home) for name in {choice.model, given or choice.model})


def _why_it_stays(
    kept: _Agent, called: str, runs: str | None, models: AgentModelList, home: Path
) -> str | None:
    """What the page says of the agent ``called`` so, whose way back was refused."""
    was = kept.unsettled
    if was is None or not kept.could_not_go_back:
        return None
    now = models.shown(runs, (home,)) if runs else "the model it has"
    ran = was.ran or was.model
    own = models.shown(ran, (home,)) if ran else "its own model"
    why = (kept.failed or "").rstrip(".")
    return f"{called} stays on {now}, as it could not be put back on {own}: {why}."


def _why_it_waits(kept: _Agent, held: Standing, session: TeamSession | None) -> str | None:
    """Why the agent was not switched at the prompt where it still waits."""
    off = kept.put_off
    if off is None or off.since != held.since.isoformat():
        return None
    return off.why if session is not None and session.state == "waiting" else None


def _one_did_not_start(store: ContextStore, found: Look) -> bool:
    """Whether an agent of ``found``'s account was stopped on its way back and could not be
    started again, for as long as NEEDS YOU says so: what kept that one down would keep the next
    one down as well."""
    from aisquare.services import fleet

    since = _now() - fleet.NOT_RESTARTED_WINDOW
    return any(
        row.ended_at is not None
        and row.ended_at >= since
        and row.paused_at is None
        and recorded_adapter(row.agent) is found.kind
        and _agent(store, row).left
        and _slot_of(store, found.kind, row) == found.slot
        for row in store.fleet_label_heads()
    )


def _never_came_up(store: ContextStore, row: FleetAgent) -> bool:
    """Whether ``row``'s agent ended by itself, with an error, before it was given a turn, or
    was stopped for its switch and could not be started again: what it was started on is the
    first thing to suspect. Not one that somebody stopped."""
    if row.ended_at is None:
        return False
    if _agent(store, row).left:
        return True
    if row.ended_by != "died" or not row.exit_status:
        return False
    session = store.get_session(row.session_id) if row.session_id else None
    prompted = session.prompted_at if session is not None else None
    return prompted is None or prompted < row.created_at


def _on_effort(
    kind: AgentAdapter,
    models: AgentModelList,
    choice: Choice,
    home: Path,
    effort: str | None,
    session: TeamSession | None,
) -> bool:
    """Whether an agent that was asked for ``effort`` is on the choice's: by what it was asked
    for, since a model that lacks a level runs the next lower one; by its session's reading only
    where nothing was asked and the choice names one. The model's own default is what a launch
    with no effort runs, whatever level that is."""
    if not models.efforts(choice.model, (home,)):
        return True
    wanted = kind.effort_alias(choice.effort) if choice.effort else None
    asked = kind.effort_alias(effort) if effort else None
    if asked is None and wanted is not None and session is not None and session.effort:
        return kind.effort_alias(session.effort) == wanted
    return asked == wanted


# --- a turn's end ---------------------------------------------------------------------------------


def turn_ended(session_id: str, *, stopped: bool = True) -> bool:
    """A turn of ``session_id`` ended (``stopped``), or it still waits (the idle notice): what
    its agent really runs is read, for its account and for what the choice's name has come to
    mean. Whether some agent is to be switched now, which a worker then does
    (``hooks.start_one_model``)."""
    from aisquare.services import hooks

    with store_session() as store:
        row = store.fleet_agent_for_session(session_id)
        kind = recorded_adapter(row.agent) if row is not None else None
        if row is None or kind is None or kind.model_list is None:
            return False
        if chosen(kind) is None and _agent(store, row).was is None:
            return False  # a switch cut off before it was unticked is the tick's to find
        session = store.get_session(session_id)
        if session is None:
            return False
        looking = _Looking(store, _now())
        if stopped:
            end = hooks._TurnEnd.now(hooks._transcript_of(session, None)).dump()
            _keep(store, row, lambda kept: replace(kept, ended=end, put_off=None))
            _note_whether_it_took(looking, row, kind, session)
            found = looking.look(row, kind)
            if found is not None:
                _read(looking, found)
        return _next(store, frozenset()) is not None


def _note_whether_it_took(
    looking: _Looking, row: FleetAgent, kind: AgentAdapter, session: TeamSession
) -> None:
    """Keep whether ``row``'s agent, which rlx moved, answers by the model that it was started
    on: by its own record, whatever the choice or its account says by now."""
    store, models = looking.store, kind.model_list
    kept, slot = _agent(store, row), _slot(kind, row, session)
    if models is None or kept.was is None or kept.took or looking.routed(kind, slot):
        return
    reads, given = _reads(store, models, row, session), _asked_for(kind, row.launch_spec).model
    if reads is not None:
        met = given is None or models.meets(given, reads, looking.home(kind, slot))
        _keep(store, row, lambda kept: replace(kept, took=met))


def _read(looking: _Looking, found: Look) -> None:
    """Note what ``found``'s session reported at its turn's end. One that was sent back runs what
    it had, which says nothing of the choice."""
    store, kind, models = looking.store, found.kind, found.kind.model_list
    if models is None or found.state in ("own", "named"):
        return
    reads, kept = _reads(store, models, found.row, found.session), _agent(store, found.row)
    if reads is None or kept.returned:
        return
    account = _asked(store, kind, found.slot, looking.standing(kind))
    home, on_it = looking.home(kind, found.slot), account.moment in kept.moves
    met = (
        _by_the_choice(kind, models, found.choice, found.row, reads, home)
        if on_it and kept.failed is None
        else models.meets(found.choice.model, reads, home)
    )
    if met:
        account = _saw(store, kind, account, found, reads)
        _keep_account(store, kind, found.slot, account)
    if account.can is True:
        return
    asked = store.get_fleet_agent(account.row) if account.row is not None else None
    if account.leaves is None and (asked is None or asked.ended_at is not None):
        # Nobody there is asked now, or that one did not come up: one that was started on the
        # choice answers for it, as a first switch. Not one that only happened to answer by it.
        first = (kept.tried or "").startswith(account.moment) and kept.failed is None
        first = first and _was_started_on(kind, found.choice, found.row, home)
        account = replace(account, row=found.row.id, label=found.row.label) if first else account
    if met or (account.can is None and account.row == found.row.id):
        # Any agent that ran it says that the account can, its plan changed since, say.
        _answered(store, kind, found.slot, account, can=met)


def _saw(
    store: ContextStore, kind: AgentAdapter, account: _Account, found: Look, model: str
) -> _Account:
    """``account``, with a reply to the choice by ``model`` seen on it, and on any."""
    models, began = kind.model_list, found.row.created_at
    assert models is not None  # a look is of an agent that has a list
    had = _models_of(store, kind, account.since)
    if had is None or models.later(model, had.newest):
        now = _Models(account.since, had.first if had is not None else model, model)
        store.set_ui_state(_MODELS.format(agent=kind.id), json.dumps(asdict(now)))
    if account.newest is None or models.later(model, account.newest):
        return replace(account, newest=model, given=began)
    if model == account.newest and (account.given is None or began > account.given):
        return replace(account, given=began)
    return account


def turn_failed(session_id: str, *, error: str | None, message: str | None) -> bool:
    """A turn of ``session_id`` failed. Where it is the first of its account on the choice and
    failed for its model, the account cannot run it. ``True`` for an agent that rlx moved to
    that model: a worker puts it back on what it ran."""
    with store_session() as store:
        row = store.fleet_agent_for_session(session_id)
        kind = recorded_adapter(row.agent) if row is not None else None
        if row is None or kind is None or kind.model_list is None:
            return False
        if not kind.model_list.refused(error, message):
            return False
        moved = _agent(store, row).was is not None
        if moved:
            _keep(store, row, lambda kept: replace(kept, took=bool(kept.took)))
        if chosen(kind) is not None:
            slot = _slot(kind, row, store.get_session(session_id))
            account = _asked(store, kind, slot, standing(store, kind))
            if account.row == row.id and account.can is None:
                _answered(store, kind, slot, account, can=False)
        return moved


# --- the switch -----------------------------------------------------------------------------------


class _NotNow(Exception):
    """The agent is not at a place where it may be switched: its next turn end asks again."""


class _NotYet(_NotNow):
    """What stands in the way is in its window or its conversation, which the board does not
    say: it is kept (:class:`_PutOff`), so that no worker is started each tick to find it
    again."""


_ticked_at: float | None = None


def tick_due() -> bool:
    """Whether this process is to look for agents to switch now (:func:`switch_waiting`): it
    last looked :data:`TICK_SECONDS` ago, and the choice is on for some agent, or a switch was
    cut off or is to be taken back, which is done whatever the choice says since."""
    global _ticked_at
    now = time.monotonic()
    if _ticked_at is not None and now - _ticked_at < TICK_SECONDS:
        return False
    _ticked_at = now
    if any_on():
        return True
    try:
        with store_session() as store:
            return _switching(store) is not None or any(
                _agent(store, row).is_to_go_back for row in store.live_fleet_agents()
            )
    except Exception:
        return False


def switch_waiting() -> bool:
    """Start the worker that switches agents (``hooks.start_one_model``) when one is ready, or
    a switch was cut off, and none runs: for an agent that waits already, which no turn end will
    say. Never raises."""
    from aisquare.services import hooks, revive

    try:
        with store_session() as store:
            if _switching(store) is None and _next(store, frozenset()) is None:
                return False
        if revive.going_down() is not None:
            return False
        with _alone() as alone:
            if not alone:
                return False
        hooks.start_one_model()
    except Exception:
        return False
    return True


@contextlib.contextmanager
def _alone(*, shared: bool = False, wait_s: float = 0.0) -> Iterator[bool]:
    """Hold this home's lock for switching agents, for one switch: ``False`` where another
    process does. ``shared``: beside others that only keep a switch off."""
    path = paths.one_model_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = locking.open_lock_file(path, mode=0o600)
    try:
        try:
            locking.acquire(fd, wait_s=wait_s, shared=shared)
        except TimeoutError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


@contextlib.contextmanager
def beside_no_switch() -> Iterator[None]:
    """For a stop, a pause, a restart or a resume of many agents: wait for the agent that is
    being switched, which none of them would find between its stop and its start, and let no
    other be switched for the block. A switch that does not end, or a home that takes no lock,
    keeps nobody from it."""
    with contextlib.ExitStack() as stack:
        with contextlib.suppress(OSError):
            stack.enter_context(_alone(shared=True, wait_s=SWITCH_ENDS_WITHIN))
        yield


_MOVES: tuple[State, ...] = ("due", "back")
"""An agent the worker restarts: onto the choice, or back to what it ran."""


def _next(store: ContextStore, seen: frozenset[str]) -> Look | None:
    """The next agent to switch, as the board tells it: due (or to go back) with that move left,
    past the undo and what it was put off for, waiting at its prompt with a turn of its own
    behind it, its account's trial over. Its window is asked in :func:`_refuse_unless_quiet`.
    One that runs the choice as it is had its move onto it, which is kept: nothing that changes
    by itself makes it due for that later. Not while it is in its first turn after an earlier
    move: its reply says first whether that took. With the choice off, only one that is still to
    go back (:meth:`_Looking.to_move`)."""
    from aisquare.services import model_memory

    now = _now()
    looking = _Looking(store, now)
    for row in store.live_fleet_agents():
        kind = recorded_adapter(row.agent)
        if row.id in seen or kind is None or kind.model_list is None:
            continue
        held, kept = looking.standing(kind), _agent(store, row)
        if not (kept.is_to_go_back if held.choice is None else held.settled(now)):
            continue
        put_off = kept.put_off
        if put_off is not None and put_off.since == held.since.isoformat() and now < put_off.until:
            continue
        found = looking.to_move(row, kind)
        if found is not None and found.asked and found.moment not in kept.moves:
            if found.session is not None and model_memory.named_since(row, store):
                # Its person set something else in its window before this choice, and no turn has
                # ended since. It is due by the next look, if that is not the choice as well.
                model_memory.read_window(store, row, found.session)
                continue
            if kept.unsettled is None or kept.took is False:
                _had_its_move(store, found)
            continue
        if found is None or found.state not in _MOVES or found.trial or found.session is None:
            continue
        if not kept.may(found.key, now, back=found.state == "back"):
            continue
        if found.session.state != "waiting" or found.session.prompted_at is None:
            continue
        if found.state == "back" and _one_did_not_start(store, found):
            continue
        if _held_for(store, found) is None:
            return found
    return None


def _held_for(store: ContextStore, found: Look) -> str | None:
    """Why the board keeps ``found`` from a switch, or ``None``: its project is paused, it has
    finished and is about to be stopped, or its manager's work is wrapping up."""
    from aisquare.services import team

    row, session = found.row, found.session
    if session is None:
        return "it has no session yet"
    if team.fleet_paused(store, row):
        return "its fleet is paused"
    return _ends(store, row, session)


def _ends(store: ContextStore, row: FleetAgent, session: TeamSession) -> str | None:
    """Why ``row``'s agent is about to be stopped for good, or ``None``."""
    from aisquare.services import hooks

    if hooks._auto_stop_has_it(store, row, session):
        return "it has finished"
    boards = store.manager_boards(row.project_id) if row.manager is not None else []
    if any(one.name == row.manager and one.wrapping_since for one in boards):
        return "its manager wraps up"
    return None


# --- the switch under way -------------------------------------------------------------------------


@dataclass(frozen=True)
class _Switching:
    """The switch under way: written before its agent is stopped, and gone once that is back or
    said not to be. One that stays was cut off in between, its worker killed or the computer
    switched off, and :func:`_finish_the_cut_off` finds it."""

    row: str
    key: str
    at: datetime
    tries: int = 0
    """How often the agent it left stopped was started again."""


def _switching(store: ContextStore) -> _Switching | None:
    data = _object(store.ui_state(_SWITCHING))
    row, key, at, tries = (
        _words(data.get("row")),
        _words(data.get("key")),
        _when(data.get("at")),
        data.get("tries"),
    )
    if row is None or key is None or at is None:
        return None
    return _Switching(row, key, at, tries if isinstance(tries, int) else 0)


def _note_switching(store: ContextStore, now: _Switching | None) -> None:
    raw = json.dumps(asdict(now), default=datetime.isoformat) if now is not None else None
    store.set_ui_state(_SWITCHING, raw)


def stopped_for_a_switch(store: ContextStore, project_id: str) -> FleetAgent | None:
    """The agent of ``project_id`` that a switch stopped and did not start again yet, this moment
    or since it was cut off. It keeps its label, and with it its worktree, as a paused agent does
    (``fleet.next_label``): under it, a new agent would be taken for the one that came back."""
    left = _switching(store)
    row = store.get_fleet_agent(left.row) if left is not None else None
    if row is None or row.project_id != project_id or row.ended_at is None:
        return None
    return row if row.paused_at is None and _came_back(store, row) is None else None


def under_way() -> bool:
    """Whether an agent is being switched this moment: what a quit waits for (``quit_choices``),
    as nobody but rlx asked for it. By the lock, which its switch holds from before its last
    look until it is back: a record of it is there only for a part of that."""
    try:
        with _alone(shared=True) as free:
            return not free
    except OSError:
        return False


def being_switched() -> FleetAgent | None:
    """The agent that is being switched this moment, by the row it is stopped from: whoever lists
    the agents meanwhile finds it stopped, or not at all, and it is back in a moment."""
    if not under_way():
        return None
    with store_session() as store:
        left = _switching(store)
        return store.get_fleet_agent(left.row) if left is not None else None


def after_its_switch(these: Callable[[FleetAgent], bool], pinned: str | None) -> str | None:
    """For a stop or a pause of the one agent that ``these`` holds for, ``pinned`` to a row or
    not: where it is being switched this moment, wait until it is. Between its stop and its start
    there is nothing to stop, and it came up a moment later. The row it is pinned to now: the
    agent that rlx started in its place is the one that was meant."""
    switched = being_switched()
    if switched is not None and these(switched):
        with beside_no_switch():
            pass  # it is back, or left stopped
    if pinned is None:
        return None
    with store_session() as store:
        row = store.get_fleet_agent(pinned)
        now = _came_back(store, row) if row is not None and row.ended_at is not None else None
    if row is None or now is None or now.spawned_by != SPAWNER:
        return pinned
    return now.id if now.session_id == row.session_id else pinned


def stays_down(
    these: Callable[[FleetAgent], bool], *, paused: bool, actor: str | None = None
) -> FleetAgent | None:
    """For a stop or a pause of ``these`` agents, which ``actor`` asked for: the one that a
    cut-off switch left stopped, if it is one of them. It is not brought back after it; what a
    stop gives back and says of it is the caller's."""

    if under_way():
        return None
    with store_session() as store:
        left = _switching(store)
        row = store.get_fleet_agent(left.row) if left is not None else None
        if left is None or row is None or not these(row) or _came_back(store, row) is not None:
            return None
    runs = _still_runs(row)
    if runs:
        _runs_on(row, left.key)  # it was not stopped: what was asked for now stops it
    if runs is not False:
        return None
    row = _ends_as_stopped(row, left)
    if paused:
        _is_paused(row, actor=actor)
    with store_session() as store:
        _note_switching(store, None)
        _keep(store, row, lambda kept: replace(kept, left=False))
        return store.get_fleet_agent(row.id)


def left_stopped() -> FleetAgent | None:
    """The agent that a cut-off switch left stopped, if one did, with its record gone: for a
    quit, which puts it on its own list of who comes back. Under the quit's lock, which no
    switch goes beside (``fleet.beside_no_quit``)."""

    with store_session() as store:
        left = _switching(store)
        row = store.get_fleet_agent(left.row) if left is not None else None
        if left is None:
            return None
        if row is None or row.paused_at is not None or _came_back(store, row) is not None:
            _note_switching(store, None)
            return None
    runs = _still_runs(row)
    if runs:
        _runs_on(row, left.key)
    if runs is not False:
        return None
    with store_session() as store:
        _note_switching(store, None)
    return _ends_as_stopped(row, left)


def _came_back(store: ContextStore, row: FleetAgent) -> FleetAgent | None:
    """The agent that runs in ``row``'s place, under its label or with its conversation."""
    return next(
        (
            one
            for one in store.live_fleet_agents()
            if one.id != row.id
            and one.project_id == row.project_id
            and (one.label == row.label or (row.session_id and one.session_id == row.session_id))
        ),
        None,
    )


def _is_back(started: FleetAgent, key: str) -> None:
    """``started`` runs in place of the agent whose switch was ``key``: it is done, and its
    account's trial goes on with it, should that not have been kept as it started."""
    with store_session() as store:
        left = _switching(store)
        if left is not None:
            _trial_goes_on(store, left.row, started)
        if _agent(store, started).tried == key:
            _keep(store, started, lambda kept: replace(kept, failed=None))
        _note_switching(store, None)


def _finish_the_cut_off() -> bool:
    """Finish the switch that was cut off, if one was: its agent never stopped, is back already,
    or is started again, on the choice or on what it had. What a new switch asks is asked here
    too: one whose project was paused since is one of its paused agents. One that will not
    start, that is about to end for good, or that is found after :data:`CUT_OFF_FOR`, is said to
    be stopped, under NEEDS YOU (``fleet.never_came_back``). Whether the next may be switched:
    not while this one is on its way out, or is to be tried again."""
    from aisquare.services import fleet, revive, team

    with store_session() as store:
        left = _switching(store)
        row = store.get_fleet_agent(left.row) if left is not None else None
    if left is None:
        return True
    if row is not None and fleet.end_cut_off_starts(row, left.at) is None:
        return False  # its person starts it at this moment: asked again with the next look
    with store_session() as store:
        project = store.get_project(row.project_id) if row is not None else None
        back = _came_back(store, row) if row is not None else None
        if row is None or project is None or (back is None and row.paused_at is not None):
            _note_switching(store, None)  # gone with its project, or a person paused it since
            return True
        session = store.get_session(row.session_id) if row.session_id else None
        paused = team.fleet_paused(store, row)
        ends = _ends(store, row, session) if session is not None else None
    if back is not None:
        _is_back(back, left.key)
        return True
    runs = _still_runs(row)
    if runs is not False:
        if _now() - left.at < (STILL_STOPPING if runs else ASKS_TMUX_FOR):
            return False  # asked again with the next look
        _runs_on(row, left.key)
        return True
    row = fleet.end_as_stopped(row)
    if paused:
        _is_paused(row)
        return True
    late = _now() - left.at > CUT_OFF_FOR
    if late or ends is not None or left.tries >= CUT_OFF_TRIES or revive.held_since(left.at):
        _say_it_stopped(row, left.key, ends)
        return True
    try:
        with fleet.beside_no_quit():
            if revive.going_down() is not None:
                return False
            with store_session() as store:
                _note_switching(store, replace(left, tries=left.tries + 1))
                if row.session_id:
                    store.unmark_handover(row.session_id, "waiting")
            receipt = fleet.restart(
                project,
                row.label,
                agent_id=row.id,
                spawned_by=SPAWNER,
                first_line=(
                    f"You are {row.label}, restarted with your session: rlx was cut off while it "
                    f"was switching your model. {_NOTHING_ELSE}"
                ),
            )
    except fleet.BesideAQuit:
        return False
    except fleet.PausedMeanwhile:
        _is_paused(row)
        return True
    except (fleet.AlreadyBack, fleet.NoSuchAgent):
        with store_session() as store:
            _note_switching(store, None)
        return True
    except fleet.FleetError:
        if left.tries + 1 < CUT_OFF_TRIES:
            return False
        _say_it_stopped(row, left.key)
        return True
    _is_back(receipt.started, left.key)
    return True


def _ends_as_stopped(row: FleetAgent, left: _Switching) -> FleetAgent:
    """``row``, which the cut-off switch ``left`` stopped and nothing brings back, with its end
    on record (``fleet.end_as_stopped``). A start of it that was cut off too, between its window
    and its row, is closed: it would run on, with its conversation and on no list."""
    from aisquare.services import fleet

    fleet.end_cut_off_starts(row, left.at)
    return fleet.end_as_stopped(row)


def _still_runs(row: FleetAgent) -> bool | None:
    """Whether the agent of ``row``, that a cut-off switch may have stopped, runs all the same;
    ``None`` where tmux does not say. One whose end is on record does not: that was written once
    its process was gone, and the only server that could say so again may be gone with it, and
    another in its place (``fleet.still_there``)."""
    from aisquare.services import fleet

    runs = fleet.still_there(row)
    return False if runs is None and row.ended_at is not None else runs


def _runs_on(row: FleetAgent, key: str) -> None:
    """The switch ``key`` of ``row``'s agent was cut off and did not stop it, as far as anything
    says: it is as if it had never begun. The hand-over's mark is taken back, and its exit command
    where that was typed and not sent, which is no draft of a person's
    (``fleet.undo_a_cut_off_stop``)."""
    from aisquare.services import fleet

    fleet.undo_a_cut_off_stop(row, "waiting")
    kind = recorded_adapter(row.agent)
    with store_session() as store:
        if kind is not None:
            _never_left(store, kind, row, key)
        _never_tried(store, row)
        _note_switching(store, None)


def _is_paused(row: FleetAgent, *, actor: str | None = None) -> None:
    """``row``'s agent, stopped for its switch, is one of the agents of a project that was paused
    since, or ``actor`` pauses it now: a resume brings it back, on the choice."""
    from aisquare.services import fleet

    with store_session() as store:
        _note_switching(store, None)
        now = store.get_fleet_agent(row.id)
    if now is not None and now.paused_at is None:
        fleet.pause_over_a_stop(row, actor=actor)


def _could_not(
    store: ContextStore,
    row: FleetAgent,
    key: str,
    why: str,
    *,
    back: bool = False,
    left: bool = False,
) -> None:
    """Keep that ``row``'s agent had the move ``key``, onto the choice or ``back``, and why that
    could not be made; ``left``: nothing runs in its place. One that runs on goes back to nothing
    for a move that never was, but for what it was still to go back to before it."""
    at = _now()

    def says(kept: _Agent) -> _Agent:
        if back:
            return replace(kept, moves=kept._having(f"{key}{_BACK}"), failed=why, left=left)
        was = kept.was if left else kept.unsettled
        return replace(kept.moved(key, at), failed=why, left=left, was=was)

    _keep(store, row, says)


def _never_left(store: ContextStore, kind: AgentAdapter, row: FleetAgent, key: str) -> None:
    """The switch ``key`` of ``row``'s agent was cut off before it was stopped: it runs on, and
    that was its move onto the choice. A move back is still to be made: nobody chose what it
    runs."""
    if _agent(store, row).goes_back:
        _keep(store, row, lambda kept: replace(kept, moves=kept._with_its_way_back(key)))
        return
    ran = _ran_until(store, kind, row)

    def says(kept: _Agent) -> _Agent:
        was = kept.was
        same = was is not None and (was.model, was.effort) == (ran.model, ran.effort)
        runs_on = replace(kept, was=None if same else was, left=False)
        return _judged(store, kind, row, runs_on)

    if not _keep(store, row, says).is_to_go_back:
        _could_not(store, row, key, "rlx was cut off while it was switching it")


def _never_tried(store: ContextStore, row: FleetAgent) -> None:
    """``row``'s agent was to be its account's trial and never left what it ran, which says
    nothing of the choice there: the next agent is the trial."""
    found = _asked_with(store, row)
    if found is None:
        return
    kind, slot, account = found
    if account is not None and account.leaves == row.id and account.can is None:
        _keep_account(store, kind, slot, replace(account, label=None, row=None, leaves=None))


def _left_it_stopped(store: ContextStore, row: FleetAgent, key: str, why: str) -> None:
    """``row``'s agent was stopped for the switch ``key`` and nothing runs in its place: the page
    says so, and no other agent of its account is stopped after it until one runs
    (:func:`_never_came_up`). Stopped on its way back, it was to start on its own model: what is
    known of its account stands, and the others wait for theirs (:func:`_one_did_not_start`)."""
    back = _agent(store, row).goes_back
    _could_not(store, row, key, why, back=back, left=True)
    if back:
        return
    found = _asked_with(store, row)
    if found is not None and found[2] is not None:
        kind, slot, account = found
        assert account is not None
        if key.startswith(account.moment):  # else it was of an earlier choice
            waits = replace(account, can=None, label=row.label, row=row.id, leaves=None)
            _keep_account(store, kind, slot, waits)


def _say_it_stopped(row: FleetAgent, key: str, ends: str | None = None) -> None:
    """The agent that a cut-off switch left stopped does not come back, as it ``ends`` for good,
    say: said under NEEDS YOU (``fleet.never_came_back``) and on the page."""
    from aisquare.services import fleet

    with store_session() as store:
        _note_switching(store, None)
        why = "rlx was cut off while it was switching it, and it was not started again"
        _left_it_stopped(store, row, key, f"{why}: {ends}" if ends else why)
    fleet.never_came_back(row)


def switch_ready() -> int:
    """The worker (``rlx hook one-model``): finish a switch that was cut off, then switch every
    agent that is ready, one after the other, and return how many were. One process of this home
    at a time, and none beside a stop or a pause of many agents (:func:`beside_no_switch`);
    another returns at once, and the one that runs looks again after each agent."""
    switched, seen = 0, frozenset[str]()
    while True:
        with _alone() as alone:
            if not alone or not _finish_the_cut_off():
                return switched
            with store_session() as store:
                found = _next(store, seen)
                project = store.get_project(found.row.project_id) if found is not None else None
            if found is None:
                return switched
            seen |= {found.row.id}
            done = project is not None and _switch_one(project, found)
        if done:
            switched += 1
            _sleep(BETWEEN_SECONDS)  # whatever waits for the lock goes before the next


def _switch_one(project: ProjectInfo, found: Look) -> bool:
    """Restart ``found``'s agent onto the choice, or back to what it was started on where its
    account turned out not to run it, with its conversation; whether it was. A quit of rlx is
    kept off meanwhile, so that none misses the agent between its stop and its start."""
    from aisquare.services import fleet, hooks

    row, session, back = found.row, found.session, found.state == "back"
    assert session is not None  # `_next`: it waits at its prompt
    with store_session() as store:
        end = hooks._TurnEnd.load(_agent(store, row).ended)
    if end is None:  # it has waited since before the choice was on
        end = hooks._TurnEnd.now(hooks._transcript_of(session, None))
    _sleep(max(0.0, SETTLE_SECONDS - (_now() - session.last_seen_at).total_seconds()))
    models, home = found.kind.model_list, _home(found.kind, found.slot)
    on_it = models is not None and models.meets(found.choice.model, found.runs or "", home)
    before: list[_Agent] = []

    def quiet() -> None:
        _refuse_unless_quiet(found, end)

    def marked() -> None:
        # Once more behind the hand-over's mark, then noted before the agent is stopped: one
        # cut off here is found again, and its account has its trial.
        _refuse_unless_quiet(found, end, marked=True)
        began, at = fleet.started_on(row, session), _now()

        def goes(kept: _Agent) -> _Agent:
            if not kept.may(found.key, at, back=back):
                raise _NotNow("it had this move already")
            before[:] = [kept]
            if back:
                gone = kept._having(f"{found.key}{_BACK}", *found.also)
                return replace(kept, moves=gone, failed=None)
            # One that a try of this choice, or of an earlier one, left on another model was not
            # started on that one.
            was = kept.unsettled
            if was is None and not on_it:
                was = kept.was_before(f"{found.moment.partition('|')[0]}|")
            if was is None:
                was = _Was(began.model, began.effort, found.runs)
            now = kept.moved(found.key, at, *found.also)
            return replace(now, failed=None, was=was, took=None, returned=False, left=True)

        with store_session() as store:
            _keep(store, row, goes)
            _note_switching(store, _Switching(row.id, found.key, at))
            account = _account_of(store, found.kind, row, standing(store, found.kind))
            if account.can is None and not back:
                trial = replace(account, label=row.label, row=None, leaves=row.id)
                _keep_account(store, found.kind, found.slot, trial)

    try:
        quiet()
        with fleet.beside_no_quit():
            receipt = fleet.restart(
                project,
                row.label,
                agent_id=row.id,
                spawned_by=SPAWNER,
                before_stop=quiet,
                after_mark=marked,
                first_line=_first_line(found),
            )
    except _NotYet as exc:
        _put_off(found, str(exc))
        return False
    except _NotNow:
        return False
    except fleet.PausedMeanwhile:
        _is_paused(row)
        return False
    except (fleet.AlreadyBack, fleet.NoSuchAgent):
        with store_session() as store:
            _note_switching(store, None)
        return False  # another restart or a stop of it came first
    except fleet.FleetError as exc:
        with store_session() as store:
            now = store.get_fleet_agent(row.id)
            runs_on = now is not None and now.ended_at is None
            passes = runs_on and isinstance(exc, fleet.PASSES_BY_ITSELF)
            if runs_on:
                _never_tried(store, row)
            if runs_on and before:
                _keep(store, row, lambda now: _untried(now, before[0]))
            _note_switching(store, None)
        if passes:
            _put_off(found)
        else:
            _say_failed(project, found, str(exc))
        return False
    _is_back(receipt.started, found.key)
    return True


def _untried(now: _Agent, before: _Agent) -> _Agent:
    """``now``, as if the move made since ``before`` had not been tried."""
    return replace(
        now,
        tried=before.tried,
        moves=before.moves,
        newer_at=before.newer_at,
        failed=before.failed,
        was=before.was,
        returned=before.returned,
        took=before.took,
        left=before.left,
        settled=before.settled,
    )


def _put_off(found: Look, why: str | None = None) -> None:
    """Leave ``found``'s agent alone until its next turn ends, or for a while: twice as long as
    the last time. ``why`` is for the page."""
    since = found.moment.partition("|")[0]

    def waits(kept: _Agent) -> _Agent:
        last = kept.put_off
        times = last.times + 1 if last is not None and last.since == since else 1
        wait = min(ASK_AGAIN_SECONDS * 2 ** min(times - 1, 10), ASK_AGAIN_MOST)
        return replace(kept, put_off=_PutOff(since, _now() + timedelta(seconds=wait), times, why))

    with store_session() as store:
        _keep(store, found.row, waits)


_NOTHING_ELSE = (
    "Nothing else has changed: carry on with what you had open, and if nothing was, stop here."
)


def _first_line(found: Look) -> str:
    """What a switched agent is told: one line, so it goes on with what it had, or stops."""
    models = found.kind.model_list
    said = _said(found.kind, found.choice)
    if found.state == "back" and models is not None:
        ran = models.shown(found.runs, _homes(found.kind)) if found.runs else "its own model"
        chosen_for = "the one model that was chosen" if found.owed else "the one model chosen"
        on = f"{ran} again: your account cannot use {said}, {chosen_for} for every agent"
    else:
        on = f"{said}, the one model chosen for every agent"
    return f"You are {found.row.label}, restarted with your session on {on}. {_NOTHING_ELSE}"


def _refuse_unless_quiet(found: Look, end: hooks._TurnEnd, *, marked: bool = False) -> None:
    """Raise :class:`_NotNow`, saying why, unless ``found``'s agent may be stopped now: it still
    waits and is still due, it began nothing since ``end`` (``hooks._TurnEnd``) and has no
    message queued, its last words asked nothing, it left no work running, and its window shows
    it idle, its box empty, nobody typing and no permission mode that a restart loses.
    ``marked``: behind the hand-over's mark, which is its state."""
    from aisquare.services import fleet, hooks, model_memory, revive, wrap_up

    leaving = revive.going_down()
    if leaving is not None:
        raise _NotNow(leaving)  # rlx is taking the agents down, or bringing them back
    if found.session is not None:  # a /model in its window since its last turn names it
        model_memory.caught_up(found.row, found.session)
    with store_session() as store:
        row = store.get_fleet_agent(found.row.id)
        session = store.get_session(row.session_id) if row is not None and row.session_id else None
        if row is None or row.ended_at is not None or session is None:
            raise _NotNow("it is no longer running")
        now = _Looking(store, _now()).to_move(row, found.kind)
        if now is None or now.state != found.state or now.key != found.key or now.trial:
            raise _NotNow("the choice, or what it runs, has changed")
        held = _held_for(store, now)
        if not marked and session.state != "waiting":
            raise _NotNow(f"it is {session.state}")
        if held is not None:
            raise _NotNow(held)
    reader = found.kind.transcript_reader
    transcript = hooks._transcript_of(session, None)
    if reader is None or transcript is None:
        raise _NotYet("its conversation cannot be read")
    if end.begun_since(session, reader):
        raise _NotYet("a message for it is queued")
    if wrap_up.left_a_question(row):
        raise _NotYet("it asked a question")
    if hooks._background_work(reader, transcript, row.created_at):
        raise _NotYet("work of its own is still running")
    refusal = fleet.quiet_prompt_refusal(row)
    if refusal is not None:
        raise _NotYet(refusal)
    loses = fleet.loses_its_mode(row, session, _home(found.kind, found.slot))
    if loses is not None:
        raise _NotYet(loses)


def _say_failed(project: ProjectInfo, found: Look, why: str) -> None:
    """A switch that was refused, or whose agent did not come back: kept for the page, and one
    line on its board. That was its move."""
    from aisquare.services import team

    with store_session() as store:
        row = store.get_fleet_agent(found.row.id)
        if row is None or row.ended_at is not None:
            _left_it_stopped(store, found.row, found.key, why)
        else:
            _could_not(store, row, found.key, why, back=found.state == "back")
    ran = found.runs or "the model it had"
    to = ran if found.state == "back" else _said(found.kind, found.choice)
    moved = "put back on" if found.state == "back" else "switched to"
    said = f"{found.row.label}: not {moved} {to}: {why}"
    if row is None or row.ended_at is not None:
        # It was stopped, and nothing runs in its place: its manager is woken for it.
        team.hook_handover_failed(
            project.id, said, session_id=found.row.session_id, label=found.row.label
        )
    else:
        team.hook_note(project.id, said, session_id=found.row.session_id)


# --- what the page says --------------------------------------------------------------------------


def settings_line() -> str:
    """What the settings page says over the roles' own settings while the choice is on; empty
    while it is off."""
    said = [
        f"{kind.label} runs {_said(kind, choice)}"
        for kind in adapters()
        if (choice := chosen(kind)) is not None
    ]
    if not said:
        return ""
    return (
        f"One model for every agent is on (Accounts): {_listed(said)}. A role's own model is "
        "kept here and not used until you untick it."
    )


OFF_LINE = "Off: each role uses its own model."
NAME_MAX = 100
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]*")


def clean_name(typed: str) -> str:
    """A model's name as a person typed it (``claude-opus-5-6``, ``kimi-code/k3``), or
    ``ValueError`` for what is no name: it goes on an agent's command line."""
    name = typed.strip()
    if len(name) > NAME_MAX or _NAME.fullmatch(name) is None:
        raise ValueError("a model's name is letters, digits and - . _ : / [ ], with no spaces")
    return name


def efforts_of(agent: str, model: str) -> tuple[str, ...]:
    """The efforts ``model`` takes on ``agent``; empty for an agent that is given none."""
    kind = recorded_adapter(agent)
    if kind is None or kind.model_list is None:
        return ()
    return kind.model_list.efforts(model, _homes(kind))


def said_as(agent: str, model: str, effort: str | None) -> str:
    """The choice as the page and its toasts name it."""
    kind = recorded_adapter(agent)
    if kind is None or kind.model_list is None:
        return model
    return _said(kind, Choice(model, effort))


@dataclass(frozen=True)
class Row:
    """One kind of agent on the Accounts page: its choice as the file holds it, what it can be,
    and the line under it."""

    agent: str
    label: str
    on: bool
    model: str
    effort: str | None
    models: tuple[tuple[str, str], ...]
    """The list, as ``(name, label)``."""
    efforts: tuple[str, ...]
    line: str
    again: tuple[tuple[int, str], ...] = ()
    """The accounts the person may have tried again (:func:`try_again`), as ``(slot, name)``."""


def read_rows(
    signed_in: Sequence[str], *, called: Callable[[FleetAgent], str] = attrgetter("label")
) -> tuple[Row, ...]:
    """The page's rows: each kind of agent that has a list and an account signed in (its id in
    ``signed_in``), or whose choice is on. Its lines name an agent as ``called`` does: by the name
    that the app's own rows have, or its label. Off the UI thread: it reads the accounts' folders
    and the store."""
    settings = load_config(copy=False).agents.one_model
    kinds = [
        kind
        for kind in adapters()
        if kind.model_list is not None
        and (kind.id in signed_in or (kind.id in settings and settings[kind.id].on))
    ]
    stay: dict[str, list[str]] = {}
    try:
        with store_session() as store:
            looking = _Looking(store, _now(), called)
            for kind in kinds:
                if looking.standing(kind).choice is None:  # a change is noted from now
                    stay[kind.id] = _stay_where_nobody_put_them(looking, kind)
            looks = _all(looking) if any(looking.standing(one).choice for one in kinds) else []
    except Exception:
        looks = []
    return tuple(
        _page_row(
            kind,
            settings.get(kind.id),
            [one for one in looks if one.kind.id == kind.id],
            stay.get(kind.id, ()),
            called,
        )
        for kind in kinds
    )


def keep_their_own(signed_in: Sequence[str]) -> str | None:
    """What the page says of the agents with an account signed in (``signed_in``, by id) that have
    no row, or ``None`` where there are none."""
    apart = [kind.label for kind in adapters() if kind.id in signed_in and kind.model_list is None]
    return f"{_listed(apart)} agents keep their own models." if apart else None


def _stay_where_nobody_put_them(looking: _Looking, kind: AgentAdapter) -> list[str]:
    """What an unticked row says: each agent of ``kind`` whose way back was refused."""
    store, models, said = looking.store, kind.model_list, list[str]()
    assert models is not None  # a row is of an agent that has a list
    for row in store.live_fleet_agents():
        kept = _agent(store, row)
        if recorded_adapter(row.agent) is not kind or not kept.could_not_go_back:
            continue
        session = store.get_session(row.session_id) if row.session_id else None
        home = looking.home(kind, _slot(kind, row, session))
        runs = _says(store, models, row, session)
        stays = _why_it_stays(kept, looking.called(row), runs, models, home)
        said += [stays] if stays is not None else []
    return said


def _all(looking: _Looking) -> list[Look]:
    """Every agent against its kind's choice, those too that were stopped for it and do not run."""
    looks = [look for row, kind in looking.rows() if (look := looking.look(row, kind)) is not None]
    return [
        *(replace(look, ends=_leaves_for_good(looking.store, look)) for look in looks),
        *_not_started(looking),
    ]


def _leaves_for_good(store: ContextStore, look: Look) -> bool:
    return (
        look.state == "due"
        and look.session is not None
        and _ends(store, look.row, look.session) is not None
    )


def _not_started(looking: _Looking) -> Iterator[Look]:
    """Each agent that was stopped to run the choice that stands now and does not run since: it
    is being switched this moment; it could not be started, for as long as NEEDS YOU says so; or
    it stopped as it started, until a person starts it, stops it for good or changes the
    choice."""
    from aisquare.services import fleet

    store, left = looking.store, _switching(looking.store)
    for row in store.fleet_label_heads():
        kind = recorded_adapter(row.agent)
        if row.ended_at is None or row.paused_at is not None or kind is None:
            continue
        if left is not None and left.row == row.id:
            look = looking.look(row, kind)
            if look is not None:
                yield look
            continue
        held, kept = looking.standing(kind), _agent(store, row)
        if held.choice is None or not (kept.tried or "").startswith(f"{held.since.isoformat()}|"):
            continue
        recent = looking.now - row.ended_at <= fleet.NOT_RESTARTED_WINDOW
        why = kept.failed if recent and kept.left else None
        if not kept.left and _never_came_up(store, row):
            why = f"it stopped with an error (exit {row.exit_status}) as it was started again"
        if why is not None:
            slot = _slot(kind, row, None)
            yield Look(row, None, kind, held.choice, "failed", None, slot=slot, why=why)


def _page_row(
    kind: AgentAdapter,
    held: OneModelSettings | None,
    looks: Sequence[Look],
    stay: Sequence[str],
    called: Callable[[FleetAgent], str],
) -> Row:
    models = kind.model_list
    assert models is not None
    homes = _homes(kind)
    start = models.start
    model = (held.model if held is not None else None) or start.model or ""
    effort = held.effort if held is not None else None
    if effort is None and (held is None or not held.model):
        effort = start.effort
    offers = [(one.name, one.label) for one in models.offers(homes)]
    if model not in {name for name, _ in offers}:
        offers.append((model, models.shown(model, homes)))  # typed, or in no account's list now
    on = held is not None and held.on
    again = sorted({look.slot for look in looks if look.again}) if on else []
    return Row(
        kind.id,
        kind.label,
        on,
        model,
        effort,
        tuple(offers),
        models.efforts(model, homes),
        said_of(looks, models, homes, called) if on else " ".join([OFF_LINE, *stay]),
        tuple((slot, account_name(kind, slot)) for slot in again),
    )


def _agents(count: int) -> str:
    return "1 agent" if count == 1 else f"{count} agents"


def _so_do(count: int) -> str:
    return "So does 1 more" if count == 1 else f"So do {count} more"


def _listed(names: Sequence[str]) -> str:
    """``a``, ``a and b``, ``a, b and 3 more``."""
    shown = list(names[:2]) if len(names) > 3 else list(names)
    if len(names) > 3:
        return f"{', '.join(shown)} and {len(names) - 2} more"
    return " and ".join([", ".join(shown[:-1]), shown[-1]]) if len(shown) > 1 else shown[0]


def said_of(
    looks: Sequence[Look],
    models: AgentModelList,
    homes: Sequence[Path],
    called: Callable[[FleetAgent], str],
) -> str:
    """The line under a ticked row: how many run the choice, how many are still to switch, and
    each one that will not, ``called`` by its name, with why."""

    def shown(look: Look) -> str:
        return models.shown(look.runs, homes) if look.runs else "its own model"

    def of(*states: State) -> list[Look]:
        return [look for look in looks if look.state in states]

    said: list[str] = []
    for (model, effort), count in Counter(
        (shown(look), look.choice.effort) for look in of("on", "started")
    ).most_common():
        at = f" at {effort} effort" if effort else ""
        said.append(f"{_agents(count)} {'runs' if count == 1 else 'run'} {model}{at}.")
    due = [look for look in of("due", "switching") if not look.ends]
    held = [look for look in due if look.waits is not None and look.after is None]
    waiting = len([look for look in due if look.after is None and look.waits is None])
    if waiting:
        who = f"{waiting} more" if said else _agents(waiting)
        said.append(
            f"{who} switches when its turn ends."
            if waiting == 1
            else f"{who} switch when their turn ends."
        )
    for look in held[:3]:
        said.append(f"{called(look.row)} waits: {look.waits}.")
    if len(held) > 3:
        said.append(f"{_so_do(len(held) - 3)}.")
    for look in of("named")[:3]:
        what = shown(look)
        said.append(f"{called(look.row)} keeps {what}: you chose it for that agent.")
    if len(of("named")) > 3:
        said.append(f"{_so_do(len(of('named')) - 3)} you chose a model for.")
    by_slot: dict[int, list[Look]] = {}
    for look in of("cannot", "back"):
        by_slot.setdefault(look.slot, []).append(look)
    for slot, group in by_slot.items():
        one = group[0]
        lacks = f"{account_name(one.kind, slot)} cannot use "
        lacks += models.shown(one.choice.model, homes)
        rest = [look for look in group if look.stays is None]
        if rest:
            stay = Counter(shown(look) for look in rest).most_common(1)[0][0]
            whose = "its agent stays" if len(group) == 1 else "its other agent stays"
            whose = f"its {len(rest)} agents stay" if len(rest) > 1 else whose
            lacks += f": {whose} on {stay}"
        said.append(f"{lacks}.")
        said += [look.stays for look in group if look.stays is not None]
    own = of("own")
    if own:
        where = _listed(sorted({account_name(look.kind, look.slot) for look in own}))
        keep = "keeps" if len(own) == 1 else "keep"
        said.append(f"{_agents(len(own))} on {where} {keep} that account's own model.")
    for look in of("failed")[:3]:
        why = look.why or f"it still runs {shown(look)}"
        said.append(look.stays or f"{called(look.row)} could not switch: {why.rstrip('.')}.")
    after = Counter((look.slot, look.after) for look in due if look.after is not None)
    for (slot, first), count in after.items():
        stay = "stays as it is" if count == 1 else "stay as they are"
        said.append(
            f"{_agents(count)} on {account_name(looks[0].kind, slot)} {stay} until {first} runs."
        )
    ends = len(of("due", "switching")) - len(due)
    if ends:
        said.append(
            "1 agent is about to stop and does not switch."
            if ends == 1
            else f"{ends} agents are about to stop and do not switch."
        )
    return " ".join(said) or "No agent is running. The next ones start on it."
