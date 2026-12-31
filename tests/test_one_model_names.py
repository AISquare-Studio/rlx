"""What the line under the one model (UM1) calls an agent: its label, and on the page the name that
the agent's row has in the theme the person picked (NT1). A command and a board note keep the
label."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import one_model
from tests import test_fleet_service as fleet_suite
from tests.one_model_fleet import CLAUDE, SONNET, Fleet, fleet_of
from tests.test_fleet_service import FakeTmux
from tests.test_one_model import _agents_on, _due, _exits, _in_plan_mode
from tests.test_one_model_owed import _on_the_stand_in, _refused

tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project


@pytest.fixture
def fleet(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> Fleet:
    return fleet_of(tmux, project, monkeypatch)


def _waits(fleet: Fleet) -> str:
    agent = _due(fleet)
    _in_plan_mode(fleet, agent)
    assert fleet.work() == 0
    return agent.label


def _keeps_its_own(fleet: Fleet) -> str:
    fleet.tick("opus", "high")
    label = fleet.spawn(model="sonnet").label
    fleet.turn(label, SONNET)
    return label


def _stopped_as_it_started(fleet: Fleet) -> str:
    first = _agents_on(fleet, "sonnet", "low", SONNET, 2)[0]
    fleet.tick("opus", "high")
    fleet.later()
    assert fleet.work() == 1
    _exits(fleet, first, 1)
    return first


def _could_not_go_back(fleet: Fleet) -> str:
    label = _on_the_stand_in(fleet)
    _refused(fleet)
    return label


def _nor_once_it_is_unticked(fleet: Fleet) -> str:
    label = _could_not_go_back(fleet)
    fleet.untick()
    return label


@pytest.mark.parametrize(
    ("moment", "said"),
    [
        (_waits, ["{} waits: "]),
        (_keeps_its_own, ["{} keeps "]),
        (_stopped_as_it_started, ["{} could not switch: ", " until {} runs."]),
        (_could_not_go_back, ["{} stays on "]),
        (_nor_once_it_is_unticked, ["{} stays on "]),
    ],
)
def test_each_line_that_names_an_agent_names_it_as_the_page_does(
    fleet: Fleet, moment: Callable[[Fleet], str], said: list[str]
) -> None:
    label = moment(fleet)

    def called(agent: FleetAgent) -> str:
        return f"Kid of {agent.role}" if agent.label == label else agent.label

    plain = fleet.line()
    [row] = [one for one in one_model.read_rows([CLAUDE], called=called) if one.agent == CLAUDE]
    for words in said:
        assert words.format(label) in plain and words.format("Kid of coder") in row.line
    assert label not in row.line and row.line.replace("Kid of coder", label) == plain
