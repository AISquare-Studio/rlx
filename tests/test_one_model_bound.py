"""One choice moves one agent onto it once and back once (UM1), whatever models and versions are
called: the bound of ``one_model._Agent.may_be_tried``, against names that contradict each other.

What may give one more try is a new version of the agent's program or a newer model, each only
once and at most one a day. An agent was restarted for ever where two of them came in turn."""

from __future__ import annotations

import itertools
import random
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters.claude_models import ClaudeModels
from aisquare.models import ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import one_model
from tests import test_fleet_service as fleet_suite
from tests.one_model_fleet import OLD_OPUS, OPUS, SONNET, Fleet, fleet_of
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

    def __init__(self, fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> None:
        self.fleet, self.version = fleet, "1"
        self.moves: list[tuple[datetime, str | None]] = []
        monkeypatch.setattr(one_model._Looking, "version", lambda *_: self.version)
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


@pytest.fixture
def watched(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> Watched:
    return Watched(fleet_of(tmux, project, monkeypatch), monkeypatch)


def test_two_versions_found_in_turn_give_one_try_each(watched: Watched) -> None:
    """The app and the service each look for the agent's program on a PATH of their own."""
    for hour in range(40):
        watched.version = str(hour % 2)
        watched.hour(HAIKU)
    assert watched.went() == [ONTO, ONTO, BACK], "and none after both were tried"


def test_replies_by_two_models_in_turn_move_no_agent_twice(watched: Watched) -> None:
    """Another agent runs a newer Opus, and this one answers by an older and by Sonnet."""
    watched.fleet.turn(watched.fleet.spawn().label, NEWER)
    for hour in range(30):
        watched.hour([OLD_OPUS, SONNET][hour % 2])
    assert watched.went() == [ONTO, ONTO], "for the choice, and for the newer model"


def test_a_name_that_no_reply_meets_costs_one_restart_each_way(
    watched: Watched, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What Kimi Code's start did: the choice under another name than the session's own."""
    monkeypatch.setattr(ClaudeModels, "meets", lambda *_: False)
    for _ in range(30):
        watched.hour(OPUS)
    assert watched.went() == [ONTO, BACK]


def test_a_new_version_gives_one_more_try_at_once_and_the_next_a_day_later(
    watched: Watched,
) -> None:
    """An update that brings the model is not waited for, and one a night is no loop."""
    watched.hour(HAIKU)
    watched.hour(HAIKU)
    assert watched.went() == [ONTO, BACK]
    watched.version = "2"
    watched.hour(HAIKU)
    watched.hour(HAIKU)
    assert watched.went() == [ONTO, BACK] * 2
    watched.version = "3"
    for _ in range(12):
        watched.hour(HAIKU)
    assert watched.went() == [ONTO, BACK] * 2, "not on the same day"
    for _ in range(12):
        watched.hour(HAIKU)
    assert watched.went() == [ONTO, BACK] * 3


def test_a_new_choice_begins_afresh(watched: Watched) -> None:
    watched.hour(HAIKU)
    watched.version = "2"
    watched.hour(HAIKU)
    watched.hour(HAIKU)
    watched.fleet.tick("fable", "high")
    watched.fleet.later()
    watched.hour(HAIKU)
    assert watched.went()[-1] == "fable", "and waits for no day"


@pytest.mark.parametrize("seed", range(8))
def test_whatever_the_names_say_no_agent_goes_round(
    watched: Watched, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    """Every answer about a name is a coin's, and every version and every newer model is one that
    was never seen: two days of it."""
    dice, count = random.Random(seed), iter(range(10**6))
    for name in ("meets", "later", "whole"):
        monkeypatch.setattr(ClaudeModels, name, lambda *_: dice.random() < 0.5)
    hours = 48
    for _ in range(hours):
        watched.version = f"{next(count)}"
        watched.hour(f"claude-opus-9-{next(count)}")
    onto = watched.onto()
    assert onto, "it was switched"
    again = onto[1:]
    apart = [late - early for early, late in itertools.pairwise(again)]
    assert all(one >= one_model.ONE_MORE_TRY for one in apart), watched.moves
    assert len(onto) <= 2 + hours // 24
    assert watched.went().count(BACK) <= len(onto), watched.moves


def test_a_try_that_is_put_off_is_no_try(watched: Watched, monkeypatch: pytest.MonkeyPatch) -> None:
    """A refusal that passes by itself leaves the agent its one try."""

    def refuses(*args: Any, after_mark: Any, **kwargs: Any) -> Any:
        after_mark()
        raise fleet_service.BesideAQuit

    with monkeypatch.context() as patched:
        patched.setattr(fleet_service, "restart", refuses)
        assert watched.fleet.work() == 0
    watched.fleet.later(timedelta(hours=1).total_seconds())
    watched.hour(OPUS)
    assert watched.went() == [ONTO]
