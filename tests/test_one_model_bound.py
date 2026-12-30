"""One choice moves one agent onto it once and back once (UM1), and so does each newer model that a
choice of "the latest" comes to mean, at most one a day: the bound of ``one_model._Agent.may``.

Agents were restarted for ever where two versions of their program, or two models, came in turn
(review of #1068). So the bound is asked last, just before an agent is stopped, whatever else is
thought to be known; here that is made to say "it is due" for ever, over looks, starts of rlx and
processes that find another version."""

from __future__ import annotations

import itertools
import random
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters.claude_code import ClaudeCodeAdapter
from aisquare.core.agent_adapters.claude_models import ClaudeModels
from aisquare.core.store import store_session
from aisquare.models import ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import one_model, settings
from tests import test_fleet_service as fleet_suite
from tests.one_model_fleet import CLAUDE, OLD_OPUS, OPUS, SONNET, Fleet, fleet_of
from tests.test_fleet_service import FakeTmux

HAIKU, NEWER = "claude-haiku-5-5", "claude-opus-5-7"
ONTO, BACK = "opus", "sonnet"

tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project


class Watched:
    """One agent that was due for Opus, and each time rlx restarted it: when, and on what."""

    def __init__(self, fleet: Fleet) -> None:
        self.fleet = fleet
        self.moves: list[tuple[datetime, str | None]] = []
        self.label = fleet.spawn(model="sonnet", effort="low").label
        fleet.turn(self.label, SONNET)
        fleet.tick("opus", "high")
        fleet.later()

    def hour(self, model: str) -> None:
        """The worker runs, then a turn of the agent answered by ``model``; and an hour passes."""
        before = self.fleet.row(self.label).id
        self.fleet.work()
        if self.fleet.row(self.label).id != before:
            self.moves.append((self.fleet.now(), self.fleet.launched()[0]))
        self.fleet.turn(self.label, model)
        self.fleet.later(3600)

    def onto(self) -> list[datetime]:
        return [at for at, model in self.moves if model == ONTO]

    def went(self) -> list[str | None]:
        return [model for _, model in self.moves]

    def another(self, model: str) -> None:
        """A new agent beside it, started on the choice and answered by ``model``."""
        self.fleet.turn(self.fleet.spawn().label, model)


@pytest.fixture
def fleet(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> Fleet:
    return fleet_of(tmux, project, monkeypatch)


@pytest.fixture
def watched(fleet: Fleet) -> Watched:
    return Watched(fleet)


# --- the net -------------------------------------------------------------------------------------


@pytest.mark.parametrize("state", ["due", "back", "in turn"])
def test_an_agent_that_is_always_due_is_stopped_twice_at_most(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """Two agents, and a day of looks by two processes that find another version each, one of
    them started anew each time."""
    look = 0
    said = [state] if state != "in turn" else ["due", "back"]
    monkeypatch.setattr(one_model, "_state", lambda facts: said[look % len(said)])
    labels = [fleet.spawn(model="sonnet", effort="low").label for _ in range(2)]
    for label in labels:
        fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    stops: Counter[str] = Counter()
    for look in range(48):
        version = f"2.1.{400 + look % 2}"
        monkeypatch.setattr(
            ClaudeCodeAdapter, "layout_version", lambda self, binary, now=version: now
        )
        monkeypatch.setenv("PATH", f"/process/{look % 2}:{_path()}")
        monkeypatch.setattr(one_model, "_ticked_at", None)
        before = {label: fleet.row(label).id for label in labels}
        if one_model.tick_due():
            one_model.switch_waiting()
        fleet.work()
        for label in labels:
            stops[label] += fleet.row(label).id != before[label]
            fleet.turn(label, [OPUS, SONNET, HAIKU][look % 3])
        fleet.later(1800)
    assert stops and all(0 < count <= 2 for count in stops.values()), stops


def _path() -> str:
    import os

    return os.environ["PATH"].rpartition(":/process/")[0] or os.environ["PATH"]


def test_the_bound_is_asked_again_as_the_agent_is_about_to_be_stopped(fleet: Fleet) -> None:
    """Another process made that move in between."""
    watched = Watched(fleet)
    row = fleet.row(watched.label)
    with store_session() as store:
        found = one_model._next(store, frozenset())
        assert found is not None and found.row.id == row.id
        one_model._keep(store, row, lambda kept: kept.moved(found.key, fleet.now()))
    assert one_model._switch_one(fleet.project, found) is False
    assert fleet.row(watched.label).id == row.id and fleet.session(row.label).state == "waiting"


def test_a_replacement_whose_record_was_not_written_keeps_its_moves(
    watched: Watched, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent runs all the same, and the next look finds what its predecessor had."""

    def fails(*args: Any, **kwargs: Any) -> None:
        raise OSError("the disk is full")

    monkeypatch.setattr(one_model, "launched", fails)
    for _ in range(6):
        watched.hour(HAIKU)
    assert watched.went() == [ONTO, BACK]


def test_a_late_write_for_a_stopped_row_does_not_take_its_replacements_record(
    watched: Watched,
) -> None:
    stopped = watched.fleet.row(watched.label)
    watched.hour(OPUS)
    row = watched.fleet.row(watched.label)
    with store_session() as store:
        kept = one_model._agent(store, row)
        one_model._keep(store, stopped, lambda _: one_model._Agent(stopped.id, failed="late"))
        assert one_model._agent(store, row) == kept and kept.moves


# --- what moves nobody ---------------------------------------------------------------------------


def test_a_new_version_of_the_program_moves_nobody(
    watched: Watched, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Updates come often, and bring no newer model by themselves."""
    for hour in range(40):
        version = f"2.1.{400 + hour}"
        monkeypatch.setattr(
            ClaudeCodeAdapter, "layout_version", lambda self, binary, now=version: now
        )
        watched.hour(HAIKU)
    assert watched.went() == [ONTO, BACK]


def test_replies_by_two_models_in_turn_move_no_agent_again(watched: Watched) -> None:
    """Another agent runs a newer Opus, and this one answers by an older and by Sonnet."""
    watched.another(NEWER)
    for hour in range(30):
        watched.hour([OLD_OPUS, SONNET][hour % 2])
    assert watched.went() == [ONTO], "the newest was there when it was moved"


def test_a_name_that_no_reply_meets_costs_one_restart_each_way(
    watched: Watched, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What Kimi Code's start did: the choice under another name than the session's own."""
    monkeypatch.setattr(ClaudeModels, "meets", lambda *_: False)
    for _ in range(30):
        watched.hour(OPUS)
    assert watched.went() == [ONTO, BACK]


def test_the_models_own_effort_is_no_reason_to_move_an_agent(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn's end says what effort it ran at, where the choice names none."""
    fleet.tick("opus", None)
    fleet.later()
    label = fleet.spawn().label

    def turn(model: str) -> None:
        agent = fleet.row(label)
        fleet.begin(agent)
        fleet.reply(agent, model)
        fleet.hook("stop", agent, last_assistant_message="Done.", effort={"level": "medium"})

    turn(OPUS)
    assert fleet.work() == 0 and fleet.line() == "1 agent runs Opus 5.6."
    monkeypatch.setattr(ClaudeCodeAdapter, "layout_version", lambda self, binary: "2.1.400")
    turn(OPUS)
    assert fleet.work() == 0, "an update"
    fleet.turn(fleet.spawn().label, NEWER)
    before = fleet.row(label).id
    assert fleet.work() == 1 and fleet.row(label).id != before, "a newer model"
    turn(NEWER)
    assert fleet.work() == 0


# --- what does -----------------------------------------------------------------------------------


def test_each_newer_model_moves_an_agent_once_and_on_another_day(watched: Watched) -> None:
    watched.hour(OLD_OPUS)
    watched.another(OPUS)
    watched.hour(OLD_OPUS)
    watched.another(NEWER)
    assert watched.went() == [ONTO, ONTO]
    for _ in range(12):
        watched.hour(OLD_OPUS)
    assert len(watched.moves) == 2, "not on the same day"
    for _ in range(30):
        watched.hour(OLD_OPUS)
    assert watched.went() == [ONTO] * 3, "whatever it answers by"
    first, second, third = watched.onto()
    assert third - second >= one_model.A_NEWER_ONE_EACH > second - first


def test_an_older_model_seen_again_moves_nobody(watched: Watched) -> None:
    """The newest that any reply was by counts, and one of them for good."""
    watched.hour(OLD_OPUS)
    for model in (OPUS, OLD_OPUS, OPUS, OLD_OPUS):
        watched.another(model)
        for _ in range(26):
            watched.hour(OPUS)
    assert watched.went() == [ONTO, ONTO]


def test_a_new_choice_begins_afresh(watched: Watched) -> None:
    watched.hour(HAIKU)
    watched.hour(HAIKU)
    watched.fleet.tick("fable", "high")
    watched.fleet.later()
    watched.hour(HAIKU)
    assert watched.went() == [ONTO, BACK, "fable"], "and waits for no day"


def test_try_again_gives_the_agents_of_that_account_one_more_move(watched: Watched) -> None:
    for _ in range(4):
        watched.hour(HAIKU)
    assert watched.went() == [ONTO, BACK]
    settings.try_one_model_again(CLAUDE, 1)
    for _ in range(4):
        watched.hour(HAIKU)
    assert watched.went() == [ONTO, BACK] * 2, "and one back"
    settings.try_one_model_again(CLAUDE, 1)
    for _ in range(4):
        watched.hour(OPUS)
    assert watched.went() == [*[ONTO, BACK] * 2, ONTO], "this time it stays"


def test_try_again_with_the_choice_off_or_for_no_agent_does_nothing(fleet: Fleet) -> None:
    label = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(label, SONNET)
    one_model.try_again(CLAUDE, 1)
    one_model.try_again("nobody", 1)
    with store_session() as store:
        assert not store.ui_state(one_model._ACCOUNT.format(agent=CLAUDE, slot=1))
    assert fleet.work() == 0


def test_a_try_that_is_put_off_is_no_try(watched: Watched, monkeypatch: pytest.MonkeyPatch) -> None:
    """A refusal that passes by itself leaves the agent its one move."""

    def refuses(*args: Any, after_mark: Callable[[], None], **kwargs: Any) -> Any:
        after_mark()
        raise fleet_service.BesideAQuit

    with monkeypatch.context() as patched:
        patched.setattr(fleet_service, "restart", refuses)
        assert watched.fleet.work() == 0
    watched.fleet.later(timedelta(hours=1).total_seconds())
    watched.hour(OPUS)
    assert watched.went() == [ONTO]


# --- names that contradict each other ------------------------------------------------------------


@pytest.mark.parametrize("seed", range(8))
def test_whatever_the_names_say_no_agent_goes_round(
    watched: Watched, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    """Every answer about a name is a coin's, and every newer model is one that was never seen,
    from another agent too: two days of it."""
    dice, count = random.Random(seed), iter(range(10**6))
    for name in ("meets", "later", "whole"):
        monkeypatch.setattr(ClaudeModels, name, lambda *_: dice.random() < 0.5)
    hours = 48
    for hour in range(hours):
        if hour % 12 == 5:
            watched.another(f"claude-opus-9-{next(count)}")
        watched.hour(f"claude-opus-9-{next(count)}")
    onto = watched.onto()
    assert onto, "it was switched"
    apart = [late - early for early, late in itertools.pairwise(onto[1:])]
    assert all(one >= one_model.A_NEWER_ONE_EACH for one in apart), watched.moves
    assert len(onto) <= 2 + hours // 24
    assert watched.went().count(BACK) <= len(onto), watched.moves
