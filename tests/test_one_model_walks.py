"""Random walks with the one model for every agent (UM1): anything happens in any order, a turn in
parts and a switch cut off or refused at any point, to agents of each kind that has it. After
each walk three things hold, by what the walk itself did and saw, never by what rlx keeps:

- no agent stays on a model that nobody chose for it (:meth:`Walk.nobody_chose`),
- none was stopped more often than it may be (:meth:`Walk.stopped_too_often`), and
- each line about one was said once (:meth:`Walk.said_twice`)."""

from __future__ import annotations

import contextlib
import random
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import recorded_adapter
from aisquare.core.config import load_config
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo, TeamEvent
from aisquare.services import fleet as fleet_service
from aisquare.services import one_model, settings
from tests import test_fleet_service as fleet_suite
from tests.one_model_fleet import CLAUDE, FABLE, OPUS, SONNET, Fleet, fleet_of
from tests.one_model_turns import Turns
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - fixture, by name
from tests.test_fleet_service import FakeTmux
from tests.test_kimi_agent_defaults import K28, K31, _account
from tests.test_kimi_cli_accounts import kimi_on_path  # noqa: F401 - fixture, by name
from tests.test_one_model_other_agents import _codex

HAIKU, NEWER = "claude-haiku-5-5", "claude-opus-5-7"
SHOWN = {"opus": "Opus 5.6", "sonnet": "Sonnet 5.6", "haiku": "Haiku 5.5", "fable": "Fable 5.2"}
"""What Claude Code calls each in its answer to ``/model``."""
ASTRA, SOL, OLD_SOL = "gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-sol"

tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project


@pytest.fixture
def fleet(
    tmux: FakeTmux,
    claude_on_path: Path,
    codex_on_path: Path,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> Fleet:
    return fleet_of(tmux, project, monkeypatch)


class ClaudeTurns:
    """A turn of Claude Code's in parts, as :class:`Turns` has the others'."""

    def __init__(self, fleet: Fleet) -> None:
        self.fleet = fleet

    def starts(self, label: str, model: str) -> None:
        self.fleet.hook("session-start", self.fleet.row(label), source="startup", model=model)

    def begins(self, label: str, model: str) -> None:
        self.fleet.asks(self.fleet.row(label))

    def says(self, label: str, model: str) -> None:
        self.fleet.reply(self.fleet.row(label), model, "Let me look.")

    def ends(self, label: str, model: str) -> None:
        self.fleet.hook("stop", self.fleet.row(label), last_assistant_message="Done.")


@dataclass(frozen=True)
class Kind:
    """What one kind of agent can be started on, and answers by."""

    agent: str
    models: dict[str, tuple[str, ...]]
    """Each name of a model, and what replies by it say."""
    choices: tuple[str, ...]
    efforts: tuple[str | None, ...]
    alone: str
    """What a home starts on where nothing names a model."""


KINDS = {
    "claude": Kind(
        CLAUDE,
        {"opus": (OPUS, NEWER), "sonnet": (SONNET,), "haiku": (HAIKU,), "fable": (FABLE,)},
        ("opus", "opus", "sonnet", "fable"),
        ("low", "high"),
        SONNET,
    ),
    "codex": Kind(
        "codex",
        {ASTRA: (ASTRA,), SOL: (SOL,), OLD_SOL: (OLD_SOL,)},
        ("recommended", ASTRA, SOL, OLD_SOL),
        ("low", "high"),
        SOL,
    ),
    "kimi": Kind("kimi", {K31: (K31,), K28: (K28,)}, (K28, K28, K31), (None,), K31),
}
FAULTS = (
    "killed before the stop",
    "killed before its end is kept",
    "killed between",
    "killed before its row is written",
    "refused before the stop",
    "refused after the mark",
    "refused for the moment",
    "refused at the start",
)


class Killed(BaseException):
    """The worker's process ends here."""


On = tuple[str | None, str | None]
"""The model and the effort that an agent was started on, as its start named them."""


@dataclass
class Run:
    """One agent from a start of it to the next, as the walk saw it."""

    row: str
    on: On
    phase: str = "new"
    met: bool = False
    """It answered by the model that it was started on, or by the choice that stood then."""
    last: str | None = None
    """What it answered by last."""
    replies: int = 0
    typed: str | None = None
    """The model of a person's ``/model`` in its window since."""

    @property
    def now(self) -> On:
        """What it runs on: what it was started on, or what was typed since."""
        return self.typed or self.on[0], self.on[1]


class Walk:
    """A fleet to which anything happens in any order. Every reader looks after each step, and
    in the middle of each switch, between its stop and its start."""

    def __init__(self, fleet: Fleet, name: str, seed: int) -> None:
        self.fleet, self.kind, self.dice = fleet, KINDS[name], random.Random(f"{name} {seed}")
        self.agent = self.kind.agent
        names = list(self.kind.models)
        self.able = {one for one in names if self.dice.random() < 0.4}
        """What the account can really run; another model answers in the place of the rest."""
        self.listed = names if self.dice.random() < 0.8 else [n for n in names if n != names[0]]
        self.turns: Any = ClaudeTurns(fleet)
        self.where: dict[str, Any] = {}
        self.first = self.kind.alone
        """What Codex's list has first: its *Recommended*."""
        if name == "codex":
            home = _codex(*sorted(self.listed, key=lambda one: one != self.first))
        if name == "kimi":
            home = _account(*self.listed)
        if self.agent != CLAUDE:  # its panes draw Claude Code's box
            patch = fleet.monkeypatch
            patch.setattr(fleet_service, "quiet_prompt_refusal", lambda *args, **kwargs: None)
            patch.setattr(fleet_service, "loses_its_mode", lambda *args, **kwargs: None)
            self.turns = Turns(fleet, home, default=self.kind.alone)
            self.where = {"account": str(home.slot), "agent": self.agent}
        self.own: dict[str, On] = {}
        """What a person started each agent on."""
        self.named: dict[str, str] = {}
        """The choice that stood as they named a model for it."""
        self.leaving: set[str] = set()
        """The rows that a switch began to stop: its mark on the session stays after a kill,
        until the next start of that session."""
        self.runs: dict[str, list[Run]] = {}
        self.down: set[str] = set()
        """Those that a person stopped or that exited: nothing has to run in their place."""
        self.presses = 0
        self.stops: Counter[tuple[str, str, str]] = Counter()
        """How often each was stopped for a move, by which, and the moment that it was for."""
        self.backs: Counter[tuple[str, int]] = Counter()
        """How often each was stopped to go back, by how often it was started on the choice."""
        self.onto: Counter[str] = Counter()
        self.said: Counter[tuple[str, str, str]] = Counter()
        self.heard: set[str] = set()
        self.refuted: set[str] = set()
        self.proven: set[str] = set()
        """The choices, by since when each stands, that an agent there answered by; and those, by
        the last try of them, that one which was started on it did not."""
        self.unticked: tuple[str | None, str, str] | None = None
        """The choice that was unticked last, its since and its moment: chosen again within the ten
        seconds of an undo it was never away, nor what was said meanwhile."""
        self.pointless: list[str] = []
        """Those that were stopped to go back and came up as they had been."""
        self.taken: list[str] = []
        """The labels that a new agent was given while the one that had it was between a switch's
        stop and its start: taken for that one, it would be the end of it, unsaid."""
        self.goes_back_from: dict[str, On] = {}
        """What each was on as it was stopped to go back, until it is up again."""
        self.stays: set[str] = set()
        """Those whose way back was refused."""
        self.steps: list[str] = []
        self.fault: str | None = None
        self.working = False
        self.moving: one_model.Look | None = None
        fleet.tmux.started = datetime.now(tz=UTC) - timedelta(minutes=5)  # as every tmux says
        fleet.a_killed_worker_is_gone()
        self._watch_the_switches()

    # --- the switches, watched and disturbed

    def _watch_the_switches(self) -> None:
        patch, switch = self.fleet.monkeypatch, one_model._switch_one
        restart, stop = fleet_service.restart, fleet_service.stop
        respawn, unmark = fleet_service._respawn, fleet_service._unmark_handing_over
        records, writes = fleet_service._record_the_branch, fleet_service._record

        def switching(project: ProjectInfo, found: one_model.Look) -> bool:
            self.moving = found
            try:
                return switch(project, found)
            finally:
                self.moving = None

        def restarting(project: ProjectInfo, label: str, **kwargs: Any) -> Any:
            after = kwargs.get("after_mark")
            if kwargs.get("spawned_by") != one_model.SPAWNER or after is None:
                return restart(project, label, **kwargs)
            if self._now_comes("refused before the stop"):
                raise fleet_service.FleetError("its worktree is gone")

            def marked() -> None:
                after()
                self.look()
                if self._now_comes("refused after the mark"):
                    raise fleet_service.FleetError("its window would not close")
                if self._now_comes("refused for the moment"):
                    raise fleet_service.BesideAQuit

            return restart(project, label, **{**kwargs, "after_mark": marked})

        def stopping(project: ProjectInfo, label: str, **kwargs: Any) -> Any:
            if self.moving is not None and kwargs.get("handover"):
                self.leaving.add(self.moving.row.id)
                if self._now_comes("killed before the stop"):
                    raise Killed
                state = self.moving.state
                self.say(f"  {label} is stopped: {state}")
                self.stops[label, state, self.moment()] += 1
                if state == "back":
                    self.backs[label, self.onto[label]] += 1
                    self.goes_back_from[label] = self.runs[label][-1].now
            return stop(project, label, **kwargs)

        def ending(*args: Any, **kwargs: Any) -> None:
            if self.moving is not None and self._now_comes("killed before its end is kept"):
                raise Killed  # its window is gone, and its row says that it runs
            records(*args, **kwargs)

        def between(*args: Any, **kwargs: Any) -> Any:
            self.look()
            if self._now_comes("killed between"):
                raise Killed
            if self.moving is not None and self._now_comes("refused at the start"):
                raise fleet_service.FleetError("no room")
            return respawn(*args, **kwargs)

        def writing(*args: Any, **kwargs: Any) -> Any:
            if self._now_comes("killed before its row is written"):
                raise Killed  # its window is there, and starts the agent by itself
            return writes(*args, **kwargs)

        def unmarking(session: Any) -> None:
            if self.fault != "killed":
                unmark(session)  # a kill leaves the mark

        patch.setattr(one_model, "_switch_one", switching)
        patch.setattr(fleet_service, "restart", restarting)
        patch.setattr(fleet_service, "stop", stopping)
        patch.setattr(fleet_service, "_record_the_branch", ending)
        patch.setattr(fleet_service, "_respawn", between)
        patch.setattr(fleet_service, "_record", writing)
        patch.setattr(fleet_service, "_unmark_handing_over", unmarking)

    def _now_comes(self, fault: str) -> bool:
        if self.fault != fault or not self.working:
            return False  # a person's own restart is none of the worker's
        whose = f"{self.moving.row.label}, {self.moving.state}" if self.moving else "a cut-off one"
        self.say(f"  {fault}: {whose}")
        self.fault = "killed" if fault.startswith("killed") else None
        refused = fault.startswith("refused") and fault != "refused for the moment"
        if refused and self.moving is not None and self.moving.state == "back":
            self.stays.add(self.moving.row.label)
        return True

    # --- what is there

    def since(self) -> str:
        """The choice that stands, by since when."""
        kind = recorded_adapter(self.agent)
        assert kind is not None
        with store_session() as store:
            return one_model.standing(store, kind, now=one_model._now()).since.isoformat()

    def moment(self) -> str:
        """The same, and how often it was asked for anew."""
        return f"{self.since()} {self.presses}"

    def choice(self) -> str | None:
        held = load_config().agents.one_model.get(self.agent)
        return held.model if held is not None and held.on else None

    def live(self) -> dict[str, FleetAgent]:
        with store_session() as store:
            rows = store.live_fleet_agents()
        return {row.label: row for row in rows if row.project_id == self.fleet.project.id}

    def page(self) -> one_model.Row:
        return next(row for row in one_model.read_rows([self.agent]) if row.agent == self.agent)

    def _is_seen(self) -> None:
        """What was started since the last look, and on what."""
        for label, row in self.live().items():
            runs = self.runs.setdefault(label, [])
            if runs and runs[-1].row == row.id:
                continue
            on, before = self._on(row), self.goes_back_from.pop(label, None)
            self.onto[label] += on != self.own.get(label)
            self.pointless += [f"{label} on {on}"] if on == before else []
            runs.append(Run(row.id, on))

    def _on(self, row: FleetAgent) -> On:
        spec = row.launch_spec
        assert spec is not None
        return spec.model or None, spec.effort or None

    def _notes(self) -> list[TeamEvent]:
        with store_session() as store:
            events = store.recent_events(self.fleet.project.id, limit=400)
        fresh = [one for one in events if str(one.seq) not in self.heard]
        self.heard |= {str(one.seq) for one in fresh}
        return [one for one in fresh if one.kind in ("note", "agent_exited")]

    def look(self) -> None:
        self._is_seen()
        for label in self.live():  # it need not say again what it had said before the choice
            run = self.runs[label][-1]
            run.met = run.met or self._is_the_choice(run.last)
        for row in self.live().values():
            if self.runs[row.label][-1].phase in ("up", "over"):
                one_model.turn_ended(row.session_id or "", stopped=False)
        page, moment = self.page(), self.moment()
        assert page.line
        for label in self.runs:
            for said in (f"{label} stays on ", f"{label} could not switch"):
                assert page.line.count(said) <= 1, (page.line, self.steps)
        with store_session() as store:
            looks = one_model._all(one_model._Looking(store, one_model._now()))
        for look in looks:
            assert look.state in one_model.LEADS_TO
            if look.state in ("back", "cannot") and look.choice.model in self.listed:
                assert moment in self.refuted, ("its account can", self.steps)
        for event in self._notes():
            for label in self.runs:
                for what in ("not switched to", "not put back on", fleet_service.HANDOVER_FAILED):
                    if what in event.text and label in event.text:
                        self.said[label, what, moment] += 1

    # --- what happens

    def step(self) -> None:
        live = self.live()
        running, person = sorted(live), [self.choose, self.untick, self.untick]
        person += [self.again] * 4 if self.page().again else []
        doing: list[Callable[[], None]] = [*person, self.time, self.time, *[self.work] * 5]
        doing += [self.disturbed] * 2
        if len(self.runs) < 3:
            doing += [self.spawn, self.spawn]
        if running:
            label = self.dice.choice(running)
            doing += [lambda: self.goes_on(label)] * 6 + [lambda: self.turn(label)] * 6
            doing += [lambda: self.exit(label), lambda: self.stop(label), lambda: self.name(label)]
            doing += [lambda: self.pause(label), lambda: self.types_a_model(label)]
        if self.runs:
            one = self.dice.choice(sorted(self.runs))
            doing += [lambda: self.start(one)]
        moved = [one for one in running if self._is_in_its_first_turn(live[one])]
        if moved and self.dice.random() < 0.5:  # where a press or a cut-off does the most
            first = self.dice.choice(moved)
            doing = [*person * 2, self.work, self.disturbed, lambda: self.start(first)]
            doing += [lambda: self.goes_on(first)] * 9 + [lambda: self.types_a_model(first)] * 2
        self.dice.choice(doing)()
        self.look()

    def _is_in_its_first_turn(self, row: FleetAgent) -> bool:
        runs = self.runs[row.label]
        return row.spawned_by == one_model.SPAWNER and runs[-1].phase != "over"

    def say(self, what: str) -> None:
        self.steps.append(what)

    def spawn(self) -> None:
        model = self.dice.choice([*(one for one in self.listed if one != "fable"), None])
        effort = self.dice.choice(self.kind.efforts) if model is not None else None
        self.fleet.later(60)
        between = self._between()
        row = self.fleet.spawn(model=model, effort=effort, **self.where)
        if row.label == between:
            self.taken.append(row.label)
        self.say(f"spawn {row.label} {model} {effort}")
        self._begins_anew(row.label)
        self.own[row.label] = self._on(row)
        if model is not None and model != self.choice():
            self.named[row.label] = self.since()
        self._is_seen()
        if self.dice.random() < 0.7:
            self.turn(row.label)

    def _between(self) -> str | None:
        """The label of the agent that a cut-off switch left stopped, while it is not back."""
        with store_session() as store:
            left = one_model._switching(store)
            row = store.get_fleet_agent(left.row) if left is not None else None
        if row is None or row.ended_at is None or row.paused_at is not None:
            return None
        return row.label if row.label not in self.live() else None

    def _begins_anew(self, label: str) -> None:
        """Another agent has the label of one that was stopped."""
        for counted in (self.stops, self.backs, self.said, self.onto):
            for key in [key for key in counted if key == label or key[0] == label]:
                del counted[key]
        self.runs[label] = []
        self.named.pop(label, None)
        self.goes_back_from.pop(label, None)
        self.stays.discard(label)
        self.down.discard(label)

    def choose(self) -> None:
        model, effort = self.dice.choice(self.kind.choices), self.dice.choice(self.kind.efforts)
        self.say(f"choose {model} {effort}")
        settings.set_one_model(self.agent, on=True, model=model, effort=effort)
        self.page()
        self.time()

    def untick(self) -> None:
        held = load_config().agents.one_model.get(self.agent)
        if held is None or not held.on:
            return
        self.say("untick")
        self.unticked = held.model, self.since(), self.moment()
        settings.set_one_model(self.agent, on=False, model=held.model or "", effort=held.effort)
        self.page()
        self.time()
        if self.dice.random() < 0.6:
            self.say("tick anew")
            settings.set_one_model(self.agent, on=True, model=held.model or "", effort=held.effort)
            self.page()
            self.time()

    def again(self) -> None:
        offered = self.page().again
        if offered:
            self.say("try again")
            self.presses += 1
            settings.try_one_model_again(self.agent, offered[0][0])

    def time(self) -> None:
        seconds = self.dice.choice([5, 60, 60, 3600])
        self.say(f"{seconds} s")
        self.fleet.later(seconds)

    def goes_on(self, label: str) -> None:
        """The next part of its turn: its session starts, it takes a prompt, it says something,
        and its turn ends."""
        self._is_seen()
        row, run = self.live().get(label), self.runs[label][-1]
        if row is None:
            return
        with store_session() as store:
            session = store.get_session(row.session_id or "")
        if session is not None and session.state == "switching" and row.id in self.leaving:
            return  # its worker was killed as it stopped it: it may be on its way out
        model = self._answers(run)
        if run.phase == "new":
            self.say(f"{label} starts")
            self.turns.starts(label, model)
            run.phase = "up"
        elif run.phase in ("up", "over"):
            self.say(f"{label} is asked")
            self.turns.begins(label, model)
            run.phase = "asked"
        elif run.phase == "asked" or self.dice.random() < 0.3:
            self.say(f"{label} says by {model}")
            self.turns.says(label, model)
            self._is_judged(run, model)
            run.phase = "said"
        else:
            self.say(f"{label} ends")
            self.turns.ends(label, model)
            run.phase = "over"

    def _answers(self, run: Run) -> str:
        """What a reply is by: what it was started on where its account runs that, now and then
        another."""
        if self.dice.random() < 0.12:
            return self.dice.choice([one for each in self.kind.models.values() for one in each])
        model = run.now[0]
        if model is None or model not in self.able:
            return self.kind.alone
        return self.dice.choice(self.kind.models[model])

    def _is_judged(self, run: Run, model: str) -> None:
        run.replies += 1
        run.last = model
        met, choice = model in self.kind.models.get(run.now[0] or "", ()), self.choice()
        run.met = run.met or met or self._is_the_choice(model)
        since, moment = self.since(), self.moment()
        if choice is None and self.unticked is not None:  # it may be taken back in a moment
            choice, since, moment = self.unticked
        if model in self.kind.models.get(self._named(choice) or "", ()):
            self.proven.add(since)
        elif run.now[0] in (self._named(choice), choice):
            self.refuted.add(moment)

    def _named(self, choice: str | None) -> str | None:
        return self.first if choice == "recommended" else choice

    def _is_the_choice(self, model: str | None) -> bool:
        """Whether ``model`` is what the choice that stands names."""
        return model in self.kind.models.get(self._named(self.choice()) or "", ())

    def turn(self, label: str) -> None:
        for _ in range(12):
            self.goes_on(label)
            if self.runs[label][-1].phase == "over" or label not in self.live():
                return

    def exit(self, label: str) -> None:
        self.say(f"{label} exits")
        self.down.add(label)
        row = self.live()[label]
        with store_session() as store:
            store.end_fleet_agent_if_live(row.id, exit_status=1, ended_by="died")

    def stop(self, label: str) -> None:
        self.say(f"stop {label}")
        self.down.add(label)
        fleet_service.stop(self.fleet.project, label, force=True)

    def pause(self, label: str) -> None:
        """A person's pause of it, over whatever a cut-off switch left: a start resumes it."""
        self.say(f"pause {label}")
        self.down.add(label)
        row = fleet_service.pause_agent(self.fleet.project, label, force=True).agent
        assert row.paused_at is not None and row.ended_at is not None, self.steps

    def start(self, label: str) -> None:
        """A person's *Restart*, of one that runs or not."""
        self.say(f"start {label}")
        self.stays.discard(label)
        with contextlib.suppress(fleet_service.FleetError):
            fleet_service.restart(self.fleet.project, label)
        row = self.live().get(label)
        if row is not None:
            self.down.discard(label)
            on, ids = self._on(row), [one for each in self.kind.models.values() for one in each]
            if self.own[label][0] is None and on[0] in ids and on[0] != self._named(self.choice()):
                self.own[label] = on  # on what its home started it on, by name from now on

    def name(self, label: str) -> None:
        """A person names a model for this one alone. The choice's own is no other, but for one
        that has a model of its own already: that start follows the page, as every one does. And
        but for an account that has shown it cannot run it: no start follows the page there, so
        it is on it by that name alone."""
        model = self.dice.choice(self.listed)
        self.say(f"name {model} for {label}")
        refused = self.moment() in self.refuted
        with contextlib.suppress(fleet_service.FleetError):
            row = fleet_service.restart(self.fleet.project, label, model=model).started
            if model != self.choice() or self.named.get(label) == self.since():
                self.own[label], self.named[label] = self._on(row), self.since()
            elif refused:
                self.own[label] = self._on(row)
            self.stays.discard(label)

    def types_a_model(self, label: str) -> None:
        """A person's ``/model`` at its prompt: Claude Code's alone, as rlx reads no other's."""
        run = self.runs[label][-1]
        if self.agent != CLAUDE or run.phase not in ("up", "over"):
            return
        model = self.dice.choice(self.listed)
        self.say(f"/model {model} in {label}")
        self.fleet.model_command(self.live()[label], model, SHOWN[model])
        run.typed = model
        self.own[label] = run.now
        self.named[label] = self.since()
        self.stays.discard(label)

    def work(self) -> None:
        self.say("work")
        self.fleet.workers.clear()
        self.working = True
        with contextlib.suppress(Killed):
            one_model.switch_ready()
        self.working = False
        if self.fault == "killed":
            self.fault = None

    def disturbed(self) -> None:
        """The next switch meets a fault, whenever that is."""
        self.fault = self.dice.choice(FAULTS)
        self.say(f"next: {self.fault}")
        self.work()

    def goes(self, steps: int = 45) -> None:
        self.spawn()
        self.choose()
        for _ in range(steps):
            self.step()
        self.fault = None
        self.rests()

    # --- at rest

    def rests(self) -> None:
        """Whoever has not answered since its start does, by what its account runs, and all that
        is left to do is done: from some look on nothing is stopped any more."""
        quiet = 0
        for _ in range(40):
            before = sum(self.stops.values())
            self.fleet.later(13 * 3600)
            self.work()
            self.look()
            for label in sorted(self.live()):
                if self.runs[label][-1].phase != "over":
                    self.turn(label)
            self.look()
            quiet = quiet + 1 if sum(self.stops.values()) == before else 0
            if quiet == 4:
                return
        raise AssertionError(("switched for ever", self.stops, self.steps))

    def nobody_chose(self) -> list[str]:
        """The agents that stay on a model that nobody chose for them. A person started it on
        what it runs; or the choice moved it there and it has answered by it, whatever the choice
        is by now; or it answers by the choice that stands now; or another agent there has. One
        whose way back was refused is said to stay, by its name."""
        line, found = self.page().line, []
        for label in self.live():
            runs = self.runs[label]
            on = runs[-1].now
            ran = any(run.met for run in runs if run.now[0] == on[0])
            ran = ran or self._is_the_choice(runs[-1].last)
            stands = self.choice() in (on[0], "recommended") and self.since() in self.proven
            said = label in self.stays and f"{label} stays on " in line
            if not (on == self.own[label] or ran or stands or said):
                found.append(f"{label} on {on}, its own is {self.own[label]}: {line}")
        return found

    def stopped_too_often(self) -> list[str]:
        """Onto the choice once for each moment that it was chosen or tried again, and once for a
        newer model of it; back once for each time that it was started on another model."""
        newer = max(len(models) for models in self.kind.models.values()) - 1
        newer = 2 if self.agent == "codex" else newer  # "recommended": each one in its list
        found = [
            f"{key}: {count}"
            for key, count in self.stops.items()
            if key[1] != "back" and count > 1 + newer
        ]
        found += [f"{key} back: {count}" for key, count in self.backs.items() if count > 1]
        return found + [f"{one}, back on the same" for one in self.pointless]

    def lost(self) -> list[str]:
        """Those that nobody stopped and that do not run, where nothing said that they are down."""
        told = {key[0] for key in self.said if key[1] == fleet_service.HANDOVER_FAILED}
        return sorted(set(self.runs) - self.down - set(self.live()) - told)

    def said_twice(self) -> list[str]:
        """What was said of one agent more than once for the same moment."""
        return [f"{key}: {count}" for key, count in self.said.items() if count > 1]


@pytest.mark.parametrize("seed", range(8))
@pytest.mark.parametrize("name", KINDS)
def test_whatever_happens_to_an_agent_it_is_where_somebody_put_it(
    fleet: Fleet, name: str, seed: int
) -> None:
    walk = Walk(fleet, name, seed)
    walk.goes()
    assert walk.nobody_chose() == [], walk.steps
    assert walk.stopped_too_often() == [], walk.steps
    assert walk.said_twice() == [], walk.steps
    assert walk.lost() == [], walk.steps
    assert walk.taken == [], walk.steps
    assert fleet.strays() == [], walk.steps
    lost = set(walk.runs) - walk.down - set(walk.live())
    told = {label for label, what, _ in walk.said if what == fleet_service.HANDOVER_FAILED}
    assert lost <= told, ("stopped and not said", walk.steps)
