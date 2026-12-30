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
unsent, a message queued, or work of its own running. The first one switched on an account is
the trial for the rest there (:class:`_Account`): Claude Code does not refuse a model the plan
lacks, it runs another, so what the first really runs decides. A switch is tried once per
choice, model and version of the agent's program (:func:`_key`).

The agent's adapter says which models there are and reads what a session reports
(``AgentAdapter.model_list``); nothing here names an agent.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from aisquare.core import claude_accounts as accounts_core
from aisquare.core import locking, paths, transcripts
from aisquare.core.agent_adapters import adapters, recorded_adapter
from aisquare.core.agent_adapters.types import AgentAdapter, AgentModelList, NativeChoice
from aisquare.core.config import OneModelSettings, load_config
from aisquare.core.store import ContextStore, store_session
from aisquare.models import ClaudeAccount, FleetAgent, ProjectInfo, TeamSession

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

SPAWNER = "one-model"
"""``FleetAgent.spawned_by`` of a replacement a switch started: rlx itself, no person."""

_CHOICE = "one-model-choice:{agent}"
"""The ``ui_state`` row that says since when the choice stands (:class:`Standing`)."""
_AGENT = "one-model-agent:{project}:{label}"
"""What is kept of one agent (:class:`_Agent`), by label: a relabel moves it and a reset clears
it (``store._FLEET_LABEL_MOVES``)."""
_ACCOUNT = "one-model-account:{agent}:{slot}"
"""What one account ran when it was asked for the choice (:class:`_Account`)."""
_LATEST = "one-model-latest:{agent}:{name}"
"""The newest model a name whose model changes was seen to mean."""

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

    def standing(self, now: datetime) -> tuple[Choice | None, datetime]:
        """What is in force for an agent that runs already: the choice once it has settled, the
        one before it until then."""
        if self.settled(now) or self.before_since is None:
            return (self.choice, self.since) if self.settled(now) else (None, self.since)
        return self.before, self.before_since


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
class _Agent:
    """What is kept of one fleet agent, carried from its row to its replacement's."""

    row: str
    named: datetime | None = None
    """When a person last named a model or an effort for this agent alone."""
    tried: str | None = None
    """The switch last tried (:func:`_key`)."""
    failed: str | None = None
    """Why it could not be made; ``None`` for one that was."""
    was_model: str | None = None
    was_effort: str | None = None
    """What it ran before the switch, for one whose account then cannot run the choice: it is
    put back on that, once."""
    ended: str | None = None
    """Its last turn's end while the choice was on (``hooks._TurnEnd``): what it began since is
    read from there."""


def _agent_key(row: FleetAgent) -> str:
    return _AGENT.format(project=row.project_id, label=row.label)


def _agent(store: ContextStore, row: FleetAgent) -> _Agent:
    """``row``'s record; an empty one where the label's is another row's."""
    data = _object(store.ui_state(_agent_key(row)))
    if data.get("row") != row.id:
        return _Agent(row.id)
    return _Agent(
        row.id,
        _when(data.get("named")),
        _words(data.get("tried")),
        _words(data.get("failed")),
        _words(data.get("was_model")),
        _words(data.get("was_effort")),
        _words(data.get("ended")),
    )


def _keep(store: ContextStore, row: FleetAgent, kept: _Agent) -> None:
    data = {**asdict(kept), "named": kept.named.isoformat() if kept.named else None}
    store.set_ui_state(_agent_key(row), json.dumps(data))


@dataclass(frozen=True)
class _Account:
    """What an account ran when it was asked for the choice: ``can`` is ``None`` while its
    first agent has not finished a turn on it. It speaks for one ``key`` (:func:`_key`): another
    choice, or a new version of the program, asks again."""

    key: str
    can: bool | None
    label: str | None = None
    row: str | None = None


def _account(store: ContextStore, kind: AgentAdapter, slot: int) -> _Account | None:
    data = _object(store.ui_state(_ACCOUNT.format(agent=kind.id, slot=slot)))
    key, can = _words(data.get("key")), data.get("can")
    if key is None:
        return None
    return _Account(
        key,
        can if isinstance(can, bool) else None,
        _words(data.get("label")),
        _words(data.get("row")),
    )


def _keep_account(store: ContextStore, kind: AgentAdapter, slot: int, kept: _Account) -> None:
    store.set_ui_state(_ACCOUNT.format(agent=kind.id, slot=slot), json.dumps(asdict(kept)))


# --- a launch ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Shared:
    """What the choice decides of one launch. ``model`` ``None`` leaves the model to what a
    person named for the agent, and so ``effort``; an ``effort`` of ``""`` is the model's own
    default: the launch is given none."""

    model: str | None
    effort: str | None
    said: str


@dataclass(frozen=True)
class Launch:
    """:func:`at_launch`'s answer: the launch's own model and effort less what the choice
    passes over, what the choice decides, and what the receipt says of it."""

    model: str | None
    effort: str | None
    shared: Shared | None = None
    named: bool = False
    """A person names a model or an effort for this agent alone, now."""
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
    spawned_by: str = "user",
) -> Launch:
    """What the choice decides of a launch of ``kind``'s agent, before its account is known.

    ``back`` is the row a replacement stands in for, ``replay`` whether it starts what its
    spawn recorded (a restart, a switch, a fork). ``model`` and ``effort`` are what this launch
    was given, ``typed`` what a new spawn's own arguments name; ``a_person`` whether a person
    asked for it. Fails open: a store that cannot be read leaves the launch as it was."""
    as_given = Launch(model, effort)
    if kind.model_list is None or (spawned_by == SPAWNER and (model or effort)):
        return as_given  # a switch that puts back what the agent ran
    now = _now()
    try:
        with store_session() as store:
            held = standing(store, kind, now=now)
            row = store.get_fleet_agent(back) if back else None
            kept = _agent(store, row) if row is not None else None
            cannot = row is not None and _cannot(store, kind, row, held)
    except Exception:
        return as_given
    # A new agent starts on what the page shows now; one that ran already keeps to what stood
    # before a click that can still be undone.
    choice, since = held.standing(now) if replay else (held.choice, held.since)
    if choice is None:
        # Off, or on for so short that a click can undo it: only then is a naming one to keep.
        named = held.choice is not None and bool(model or effort) and a_person()
        return replace(as_given, named=named)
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
            f"{passed_over} is not used: every {kind.label} agent runs {said}, the one model "
            "chosen on the Accounts page. Only a person changes it, or names another for one agent"
        )
        return Launch(None, None, Shared(choice.model, effort_of, said), notes=(note,))
    if replay and kept is not None and kept.named is not None and kept.named >= since:
        return as_given  # what a person named for this agent stays
    if replay and cannot:
        return as_given  # its account cannot run the choice: it stays on what it ran
    return Launch(None, None, Shared(choice.model, effort_of, said))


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
    if models is None or shared.model is None:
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
            found, held = _account(store, kind, slot), standing(store, kind)
            refused = (
                found is not None
                and found.can is False
                and held.choice is not None
                and held.choice.model == shared.model
                and found.key.startswith(_key_start(held.since))
            )
    if refused:
        name = models.shown(shared.model, (home,))
        return None, (
            f"{account_name(kind, slot)} cannot use {name}: this agent starts on the account's "
            "own default"
        )
    return replace(shared, model=models.asked(shared.model, home) or ""), None


def launched(row: FleetAgent, *, back: str | None, named: bool) -> None:
    """Keep what is known of the agent ``row`` stands for now: its predecessor's record
    (``back``, the row it replaces), or a new one, and that a person named its model
    (``named``)."""
    with store_session() as store:
        before = store.get_fleet_agent(back) if back else None
        kept = _agent(store, before) if before is not None else _Agent(row.id)
        fresh = replace(kept, row=row.id, named=_now() if named else kept.named, ended=None)
        if fresh != _Agent(row.id) or store.ui_state(_agent_key(row)) is not None:
            _keep(store, row, fresh)


def named_in_window(store: ContextStore, row: FleetAgent, at: datetime | None) -> bool:
    """A person's ``/model`` or ``/effort`` in ``row``'s window, run ``at``: it is that agent's
    alone. Whether the choice is on, where it is no pick for the next agents either."""
    kind = recorded_adapter(row.agent)
    if kind is None or chosen(kind) is None:
        return False
    _keep(store, row, replace(_agent(store, row), named=at or _now()))
    return True


# --- one running agent against the choice ---------------------------------------------------------

State = Literal["on", "due", "named", "own", "cannot", "back", "failed"]
"""``on`` runs the choice; ``due`` is to be switched; ``named`` keeps what a person named for it;
``own`` is on an account that runs another company's models; ``cannot`` is on one that cannot run
the choice; ``back`` was the one that account was tried with, and goes back to what it ran;
``failed`` was tried and could not be switched."""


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
    account: str = ""
    """Its account's key: what a trial there answers (:class:`_Account`)."""
    why: str | None = None
    trial: bool = False
    """Its account's first agent on the choice has not finished a turn yet: it waits."""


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


def _key_start(since: datetime) -> str:
    return f"{since.isoformat()}|"


def _key(since: datetime, asked: str | None, version: str | None, latest: str | None) -> str:
    """One switch: this choice, the model it means here, and the version of the agent's program,
    which decides what a name means. Tried once."""
    return f"{_key_start(since)}{asked or ''}|{version or ''}|{latest or ''}"


def _plain(kind: AgentAdapter) -> int:
    """The slot of ``kind``'s plain home: an agent's row names it, or names none."""
    return accounts_core.kind(kind.id).plain_slot


def _slot(kind: AgentAdapter, row: FleetAgent, session: TeamSession | None) -> int:
    """The account ``row``'s agent runs on, by slot; its plain one where nothing says."""
    from aisquare.services import claude_accounts

    account = session.account if session is not None else None
    found = claude_accounts.leaving_slot(row.account_slot, account)
    return found if found is not None else _plain(kind)


def _cannot(store: ContextStore, kind: AgentAdapter, row: FleetAgent, held: Standing) -> bool:
    """Whether ``row``'s account was asked for the choice and could not run it."""
    session = store.get_session(row.session_id) if row.session_id else None
    found = _account(store, kind, _slot(kind, row, session))
    return found is not None and found.can is False and found.key.startswith(_key_start(held.since))


def _reads(store: ContextStore, row: FleetAgent, session: TeamSession | None) -> str | None:
    """The model ``session`` reports for what ``row`` runs: once a turn of it has ended, since a
    session that was resumed still shows what it ran before, and not off a turn that a command
    gave a model of its own."""
    from aisquare.services import model_memory

    if session is None or session.state == "working" or session.prompted_at is None:
        return None
    if session.prompted_at < row.created_at or model_memory.by_command(row, store):
        return None
    return session.model


class _Looking:
    """One pass over the running agents: what several of them share is read once."""

    def __init__(self, store: ContextStore, now: datetime) -> None:
        self.store, self.now = store, now
        self._standings: dict[str, Standing] = {}
        self._homes: dict[tuple[str, int], Path] = {}
        self._versions: dict[tuple[str, str], str | None] = {}
        self._routed: dict[tuple[str, int], bool] = {}

    def standing(self, kind: AgentAdapter) -> Standing:
        if kind.id not in self._standings:
            self._standings[kind.id] = standing(self.store, kind, now=self.now)
        return self._standings[kind.id]

    def home(self, kind: AgentAdapter, slot: int) -> Path:
        if (kind.id, slot) not in self._homes:
            self._homes[kind.id, slot] = _home(kind, slot)
        return self._homes[kind.id, slot]

    def version(self, kind: AgentAdapter, row: FleetAgent) -> str | None:
        binary = row.launch_spec.binary if row.launch_spec is not None else kind.binary
        if (kind.id, binary) not in self._versions:
            found = shutil.which(binary) or binary
            self._versions[kind.id, binary] = kind.layout_version(found)
        return self._versions[kind.id, binary]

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
        gave = NativeChoice(
            spec.model if spec is not None else None, spec.effort if spec is not None else None
        )
        reads = _reads(store, row, session)
        before = session.model if session is not None else None
        model = (ran.now.model if ran is not None else None) or reads or gave.model or before
        effort = (ran.now.effort if ran is not None else None) or gave.effort
        found = Look(row, session, kind, choice, "on", reads or model, effort, slot)
        if self.routed(kind, slot):
            return replace(found, state="own")
        if kept.named is not None and kept.named >= held.since:
            return replace(found, state="named")
        home = self.home(kind, slot)
        if not models.can_ask(choice.model, home):
            return replace(found, state="cannot")
        asked, version = models.asked(choice.model, home), self.version(kind, row)
        latest = store.ui_state(_LATEST.format(agent=kind.id, name=asked))
        newer = latest if latest and models.later(latest, reads or model or "") else None
        key, whole = (_key(held.since, asked, version, each) for each in (newer, None))
        found = replace(found, key=key, account=whole)
        account = _account(store, kind, slot)
        if account is not None and account.key == whole:
            account = self._tried(kind, account, choice, home, slot)
            met = reads is not None and models.meets(choice.model, reads, home)
            if account.can is False and not met:
                if kept.tried is not None and kept.failed is None and kept.was_model:
                    return replace(found, state="back", runs=kept.was_model, effort=kept.was_effort)
                return replace(found, state="cannot")
        else:
            account = None
        on = bool(model) and models.meets(choice.model, model or "", home) and newer is None
        if on and _on_effort(kind, models, choice, home, effort, session):
            return found
        if kept.tried == key and kept.failed is not None:
            return replace(found, state="failed", why=kept.failed)
        if kept.tried == key:  # started on it, and no turn has said otherwise
            return replace(found, runs=reads or newer or asked)
        first = account.row if account is not None and account.can is None else None
        return replace(found, state="due", trial=first is not None and first != row.id)

    def _tried(
        self, kind: AgentAdapter, account: _Account, choice: Choice, home: Path, slot: int
    ) -> _Account:
        """``account`` with what its first agent's newest reply was written by, while no turn of
        it has ended: a turn can last hours, and its first words say it. One whose first agent is
        gone without a word is asked again by the next."""
        models = kind.model_list
        if account.can is not None or account.row is None or models is None:
            return account
        row = self.store.get_fleet_agent(account.row)
        if row is None or row.ended_at is not None:
            return replace(account, row=None)
        session = self.store.get_session(row.session_id) if row.session_id else None
        path = session.transcript_path if session is not None else None
        if not path or not kind.capabilities.model_ladders:
            return account  # the end of its turn says it
        wrote = transcripts.latest_model(Path(path), since=row.created_at)
        if wrote is None:
            return account
        told = replace(account, can=models.meets(choice.model, wrote, home))
        _keep_account(self.store, kind, slot, told)
        return told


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
    where nothing was asked."""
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

    if not any_on():
        return False
    with store_session() as store:
        row = store.fleet_agent_for_session(session_id)
        kind = recorded_adapter(row.agent) if row is not None else None
        if row is None or kind is None or kind.model_list is None:
            return False
        looking = _Looking(store, _now())
        found = looking.look(row, kind)
        if found is None or found.session is None:
            return False
        if stopped:
            end = hooks._TurnEnd.now(hooks._transcript_of(found.session, None))
            _keep(store, row, replace(_agent(store, row), ended=end.dump()))
            _read(looking, found)
        return _next(store, frozenset()) is not None


def _read(looking: _Looking, found: Look) -> None:
    """Note what ``found``'s session reported at its turn's end."""
    store, kind, models = looking.store, found.kind, found.kind.model_list
    reads = _reads(store, found.row, found.session)
    if models is None or reads is None or found.state in ("own", "named"):
        return
    home = looking.home(kind, found.slot)
    asked = models.asked(found.choice.model, home)
    met = models.meets(found.choice.model, reads, home)
    if met and asked and asked != reads:
        key = _LATEST.format(agent=kind.id, name=asked)
        held = store.ui_state(key)
        if held is None or models.later(reads, held):
            store.set_ui_state(key, reads)
    account = _account(store, kind, found.slot)
    if account is not None and account.row == found.row.id and account.can is None:
        _keep_account(store, kind, found.slot, replace(account, can=met))


def turn_failed(session_id: str, *, error: str | None, message: str | None) -> bool:
    """A turn of ``session_id`` failed. Where it is the first of its account on the choice and
    failed for its model, the account cannot run it: ``True``, and a worker puts the agent back
    on what it ran."""
    if not any_on():
        return False
    with store_session() as store:
        row = store.fleet_agent_for_session(session_id)
        kind = recorded_adapter(row.agent) if row is not None else None
        if row is None or kind is None or kind.model_list is None:
            return False
        if not kind.model_list.refused(error, message):
            return False
        slot = _slot(kind, row, store.get_session(session_id))
        account = _account(store, kind, slot)
        if account is None or account.row != row.id or account.can is not None:
            return False
        _keep_account(store, kind, slot, replace(account, can=False))
        return _agent(store, row).was_model is not None


# --- the switch -----------------------------------------------------------------------------------


class _NotNow(Exception):
    """The agent is not at a place where it may be switched: its next turn end asks again."""


_ticked_at: float | None = None


def tick_due() -> bool:
    """Whether this process is to look for agents to switch now (:func:`switch_waiting`): the
    choice is on for some agent, and it last looked :data:`TICK_SECONDS` ago."""
    global _ticked_at
    now = time.monotonic()
    if _ticked_at is not None and now - _ticked_at < TICK_SECONDS:
        return False
    _ticked_at = now
    return any_on()


def switch_waiting() -> bool:
    """Start the worker that switches agents (``hooks.start_one_model``) when one is ready and
    none runs: for an agent that waits already, which no turn end will say. Never raises."""
    from aisquare.services import hooks

    try:
        with store_session() as store:
            if _next(store, frozenset()) is None:
                return False
        with _alone() as alone:
            if not alone:
                return False
        hooks.start_one_model()
    except Exception:
        return False
    return True


@contextlib.contextmanager
def _alone() -> Iterator[bool]:
    """Hold this home's lock for switching agents: ``False`` where another process does."""
    path = paths.one_model_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = locking.open_lock_file(path, mode=0o600)
    try:
        try:
            locking.acquire(fd, wait_s=0)
        except TimeoutError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


_MOVES: tuple[State, ...] = ("due", "back")
"""An agent the worker restarts: onto the choice, or back to what it ran."""


def _next(store: ContextStore, seen: frozenset[str]) -> Look | None:
    """The next agent to switch, as the board tells it: due (or to go back), past the undo,
    waiting at its prompt, its account's trial over. Its window is asked in
    :func:`_refuse_unless_quiet`."""
    now = _now()
    looking = _Looking(store, now)
    for row, kind in looking.rows():
        if row.id in seen or not looking.standing(kind).settled(now):
            continue
        found = looking.look(row, kind)
        if found is None or found.state not in _MOVES or found.trial or found.session is None:
            continue
        if found.session.state == "waiting" and _held_for(store, found) is None:
            return found
    return None


def _held_for(store: ContextStore, found: Look) -> str | None:
    """Why the board keeps ``found`` from a switch, or ``None``: its project is paused, it has
    finished and is about to be stopped, or its manager's work is wrapping up."""
    from aisquare.services import hooks, team

    row, session = found.row, found.session
    if session is None:
        return "it has no session yet"
    if team.fleet_paused(store, row):
        return "its fleet is paused"
    if hooks._auto_stop_has_it(store, row, session):
        return "it has finished"
    boards = store.manager_boards(row.project_id) if row.manager is not None else []
    if any(one.name == row.manager and one.wrapping_since for one in boards):
        return "its manager wraps up"
    return None


def switch_ready() -> int:
    """The worker (``rlx hook one-model``): switch every agent that is ready, one after the
    other, and return how many were. One process of this home at a time; another returns at
    once, and the one that runs looks again after each agent."""
    switched, seen = 0, frozenset[str]()
    with _alone() as alone:
        if not alone:
            return 0
        while True:
            with store_session() as store:
                found = _next(store, seen)
                project = store.get_project(found.row.project_id) if found is not None else None
            if found is None:
                return switched
            seen |= {found.row.id}
            if project is not None and _switch_one(project, found):
                switched += 1


def _switch_one(project: ProjectInfo, found: Look) -> bool:
    """Restart ``found``'s agent onto the choice, or back to what it ran where its account turned
    out not to run it, with its conversation; whether it was."""
    from aisquare.services import fleet, hooks

    row, session, back = found.row, found.session, found.state == "back"
    assert session is not None  # `_next`: it waits at its prompt
    with store_session() as store:
        end = hooks._TurnEnd.load(_agent(store, row).ended)
    if end is None:  # it has waited since before the choice was on
        end = hooks._TurnEnd.now(hooks._transcript_of(session, None))
    _sleep(max(0.0, SETTLE_SECONDS - (_now() - session.last_seen_at).total_seconds()))

    def quiet() -> None:
        _refuse_unless_quiet(found, end)

    def marked() -> None:
        # Once more behind the hand-over's mark, then noted before the agent is stopped: one
        # cut off here is not tried again, and its account has its trial.
        _refuse_unless_quiet(found, end, marked=True)
        with store_session() as store:
            _keep(
                store,
                row,
                replace(
                    _agent(store, row),
                    tried=found.key,
                    failed="it did not start again",
                    was_model=None if back else found.runs,
                    was_effort=None if back else found.effort,
                ),
            )
            account = _account(store, found.kind, found.slot)
            if account is None or account.key != found.account or account.can is None:
                trial = _Account(found.account, None, row.label, row.id)
                _keep_account(store, found.kind, found.slot, trial)

    try:
        receipt = fleet.restart(
            project,
            row.label,
            agent_id=row.id,
            spawned_by=SPAWNER,
            before_stop=quiet,
            after_mark=marked,
            first_line=_first_line(found),
            model=found.runs if back else None,
            effort=found.effort if back else None,
        )
    except _NotNow:
        return False
    except (fleet.AlreadyBack, fleet.NoSuchAgent):
        return False  # another restart or a stop of it came first
    except fleet.FleetError as exc:
        _say_failed(project, found, str(exc))
        return False
    with store_session() as store:
        kept = _agent(store, receipt.started)
        _keep(store, receipt.started, replace(kept, tried=found.key, failed=None))
        account = _account(store, found.kind, found.slot)
        if account is not None and account.row == row.id:
            moved = replace(account, row=receipt.started.id, label=receipt.started.label)
            _keep_account(store, found.kind, found.slot, moved)
    return True


def _first_line(found: Look) -> str:
    """What a switched agent is told: one line, so it goes on with what it had, or stops."""
    models = found.kind.model_list
    said = _said(found.kind, found.choice)
    if found.state == "back" and models is not None:
        ran = models.shown(found.runs or "", _homes(found.kind))
        on = f"{ran} again: your account cannot use {said}, the one model chosen for every agent"
    else:
        on = f"{said}, the one model chosen for every agent"
    return (
        f"You are {found.row.label}, restarted with your session on {on}. Nothing else has "
        "changed: carry on with what you had open, and if nothing was, stop here."
    )


def _refuse_unless_quiet(found: Look, end: hooks._TurnEnd, *, marked: bool = False) -> None:
    """Raise :class:`_NotNow`, saying why, unless ``found``'s agent may be stopped now: it still
    waits and is still due, it began nothing since ``end`` (``hooks._TurnEnd``) and has no
    message queued, its last words asked nothing, it left no work running, and its window shows
    it idle, its box empty and nobody typing. ``marked``: behind the hand-over's mark, which is
    its state."""
    from aisquare.services import fleet, hooks, revive

    leaving = revive.held_now()
    if leaving is not None:
        raise _NotNow(leaving)  # rlx is taking the agents down, or bringing them back
    with store_session() as store:
        row = store.get_fleet_agent(found.row.id)
        session = store.get_session(row.session_id) if row is not None and row.session_id else None
        if row is None or row.ended_at is not None or session is None:
            raise _NotNow("it is no longer running")
        now = _Looking(store, _now()).look(row, found.kind)
        if now is None or now.state != found.state or now.key != found.key or now.trial:
            raise _NotNow("the choice, or what it runs, has changed")
        held = _held_for(store, now)
        if not marked and session.state != "waiting":
            raise _NotNow(f"it is {session.state}")
        if held is not None:
            raise _NotNow(held)
    reader = found.kind.transcript_reader
    transcript = hooks._transcript_of(session, None)
    if reader is None or transcript is None or end.begun_since(session, reader):
        raise _NotNow("it has begun a turn, or a message is queued")
    if (reader.reply_since(transcript, None) or "").rstrip().endswith("?"):
        raise _NotNow("it asked a question")
    if hooks._background_work(reader, transcript, row.created_at):
        raise _NotNow("work of its own is still running")
    refusal = fleet.quiet_prompt_refusal(row)
    if refusal is not None:
        raise _NotNow(refusal)


def _say_failed(project: ProjectInfo, found: Look, why: str) -> None:
    """A switch that was refused, or whose agent did not come back: kept for the page, and one
    line on its board. It is not tried again for this choice and version."""
    from aisquare.services import team

    with store_session() as store:
        kept = _agent(store, found.row)
        _keep(store, found.row, replace(kept, tried=found.key, failed=why))
        row = store.get_fleet_agent(found.row.id)
    to = found.runs if found.state == "back" else _said(found.kind, found.choice)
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


def read_rows(signed_in: Sequence[str]) -> tuple[Row, ...]:
    """The page's rows: each kind of agent that has a list and an account signed in (its id in
    ``signed_in``), or whose choice is on. Off the UI thread: it reads the accounts' folders and
    the store."""
    settings = load_config(copy=False).agents.one_model
    kinds = [
        kind
        for kind in adapters()
        if kind.model_list is not None
        and (kind.id in signed_in or (kind.id in settings and settings[kind.id].on))
    ]
    try:
        with store_session() as store:
            looking = _Looking(store, _now())
            for kind in kinds:
                looking.standing(kind)  # a change is noted, and its undo runs, from now
            looks = [look for row, kind in looking.rows() if (look := looking.look(row, kind))]
    except Exception:
        looks = []
    return tuple(
        _page_row(kind, settings.get(kind.id), [one for one in looks if one.kind.id == kind.id])
        for kind in kinds
    )


def _page_row(kind: AgentAdapter, held: OneModelSettings | None, looks: Sequence[Look]) -> Row:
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
    return Row(
        kind.id,
        kind.label,
        on,
        model,
        effort,
        tuple(offers),
        models.efforts(model, homes),
        said_of(looks, models, homes) if on else OFF_LINE,
    )


def _agents(count: int) -> str:
    return "1 agent" if count == 1 else f"{count} agents"


def _listed(names: Sequence[str]) -> str:
    """``a``, ``a and b``, ``a, b and 3 more``."""
    shown = list(names[:2]) if len(names) > 3 else list(names)
    if len(names) > 3:
        return f"{', '.join(shown)} and {len(names) - 2} more"
    return " and ".join([", ".join(shown[:-1]), shown[-1]]) if len(shown) > 1 else shown[0]


def said_of(looks: Sequence[Look], models: AgentModelList, homes: Sequence[Path]) -> str:
    """The line under a ticked row: how many run the choice, how many are still to switch, and
    each one that will not, with why."""

    def shown(look: Look) -> str:
        return models.shown(look.runs, homes) if look.runs else "its own model"

    def of(*states: State) -> list[Look]:
        return [look for look in looks if look.state in states]

    said: list[str] = []
    for (model, effort), count in Counter(
        (shown(look), look.choice.effort) for look in of("on")
    ).most_common():
        at = f" at {effort} effort" if effort else ""
        said.append(f"{_agents(count)} {'runs' if count == 1 else 'run'} {model}{at}.")
    waiting = len(of("due"))
    if waiting:
        who = f"{waiting} more" if said else _agents(waiting)
        said.append(
            f"{who} switches when its turn ends."
            if waiting == 1
            else f"{who} switch when their turn ends."
        )
    for look in of("named")[:3]:
        what = shown(look)
        said.append(f"{look.row.label} keeps {what}: you chose it for that agent.")
    if len(of("named")) > 3:
        said.append(f"So do {len(of('named')) - 3} more you chose a model for.")
    by_slot: dict[int, list[Look]] = {}
    for look in of("cannot", "back"):
        by_slot.setdefault(look.slot, []).append(look)
    for slot, group in by_slot.items():
        one = group[0]
        wanted = models.shown(one.choice.model, homes)
        stay = Counter(shown(look) for look in group).most_common(1)[0][0]
        whose = "its agent stays" if len(group) == 1 else f"its {len(group)} agents stay"
        said.append(f"{account_name(one.kind, slot)} cannot use {wanted}: {whose} on {stay}.")
    own = of("own")
    if own:
        where = _listed(sorted({account_name(look.kind, look.slot) for look in own}))
        keep = "keeps" if len(own) == 1 else "keep"
        said.append(f"{_agents(len(own))} on {where} {keep} that account's own model.")
    for look in of("failed")[:3]:
        why = look.why or f"it still runs {shown(look)}"
        said.append(f"{look.row.label} could not switch: {why.rstrip('.')}.")
    return " ".join(said) or "No agent is running. The next ones start on it."
