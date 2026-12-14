"""#104: an agent the board calls ``working`` whose pane has gone silent is captured once, and
not again until the pane prints.

The look is #123's: past ``[fleet] busy_quiet_seconds`` of silence the screen says whether the
agent sits idle at its prompt, as a turn ended with Esc fires no Stop. It was taken on every read,
every 2 s by ``fleet ls --follow`` and by asq's tick each, for as long as the row stays fresh
(half an hour). What a row reads must not change by it: each screen here is read with the memory
and without it.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta

import pytest

from aisquare.core.tmux import TmuxError
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from tests import captain_screens as shots
from tests.test_fleet_service import (
    FakeTmux,
    _board_session,
    _coder,
    claude_on_path,  # noqa: F401 - the fixture, by name
    project,  # noqa: F401 - the fixture, by name
    repo,  # noqa: F401 - the fixture, by name
    tmux,  # noqa: F401 - the fixture, by name
)
from tests.test_unknown_dialogs_are_dialogs import _drawn, _later

pytestmark = pytest.mark.usefixtures("claude_on_path")

SILENT = timedelta(minutes=2)
IDLE = ("waiting", fleet_service.IDLE_SAID_WORKING)


@pytest.fixture(autouse=True)
def nothing_seen(monkeypatch: pytest.MonkeyPatch) -> None:
    """No look another test took."""
    monkeypatch.setattr(fleet_service, "_IDLE_READS", {})
    monkeypatch.setattr(fleet_service, "_DIALOG_READS", {})


def _silent(
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    lines: Sequence[str],
) -> FleetAgent:
    """An agent mid-turn by the board, whose pane drew ``lines``."""
    agent = _coder(project)
    _board_session(agent, "working")
    tmux.set_command(agent.pane_id, "claude")
    _drawn(tmux, agent, lines)
    return agent


def _read(project: ProjectInfo) -> tuple[str, str | None]:  # noqa: F811
    (status,) = fleet_service.list_agents(project)
    return status.state, status.detail


@pytest.mark.parametrize(
    ("lines", "said"),
    [(shots.REAL_IDLE, IDLE), (shots.REAL_WORKING, ("working", None))],
    ids=["idle at its prompt", "silent in a turn"],
)
def test_one_look_holds_until_the_pane_prints(
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    lines: Sequence[str],
    said: tuple[str, str | None],
) -> None:
    agent = _silent(tmux, project, lines)
    assert _read(project) == ("working", None), "it printed just now: trusted"
    assert tmux.captured.count(agent.pane_id) == 0, "and not looked at"

    _later(monkeypatch, SILENT)
    assert [_read(project) for _ in range(5)] == [said] * 5
    assert tmux.captured.count(agent.pane_id) == 1, "one look in five reads"

    _drawn(tmux, agent, lines, at=5)
    assert [_read(project) for _ in range(5)] == [said] * 5
    assert tmux.captured.count(agent.pane_id) == 2, "one more, once it printed"


def test_a_look_is_never_said_of_a_screen_that_changed_since(
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An agent read idle that starts a turn and falls silent in it reads ``working``, and is
    never typed into as idle; and the other way round. Each step is read again with nothing
    remembered, as every read was before, and says the same."""
    steps = [
        (shots.REAL_IDLE, "waiting"),
        (shots.REAL_WORKING, "working"),
        (shots.TEACH_AUTO_MODE, "attention"),
        (shots.REAL_IDLE, "waiting"),
    ]
    agent = _silent(tmux, project, steps[0][0])
    _later(monkeypatch, SILENT)
    for second, (lines, state) in enumerate(steps):
        _drawn(tmux, agent, lines, at=second)
        remembered = [_read(project) for _ in range(3)]
        fleet_service._IDLE_READS.clear()
        fleet_service._DIALOG_READS.clear()
        assert remembered == [_read(project)] * 3 and remembered[0][0] == state, (second, state)


def test_a_screen_that_could_not_be_read_is_read_again(
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not idle, as it fails closed, and not remembered so."""
    _silent(tmux, project, shots.REAL_IDLE)
    _later(monkeypatch, SILENT)
    real = fleet_service.PlacedPane.captured

    def refused(self: fleet_service.PlacedPane) -> list[str]:
        raise TmuxError("no answer")

    monkeypatch.setattr(fleet_service.PlacedPane, "captured", refused)
    assert _read(project) == ("working", None)
    monkeypatch.setattr(fleet_service.PlacedPane, "captured", real)
    assert _read(project) == IDLE


def test_a_pane_whose_output_time_was_not_read_is_looked_at_each_time(
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no word of when it last printed, nothing says its screen is the one seen."""
    agent = _silent(tmux, project, shots.REAL_IDLE)
    _later(monkeypatch, SILENT)
    assert _read(project) == IDLE
    tmux.output_at.clear()
    tmux.screens[agent.pane_id] = list(shots.REAL_WORKING)
    assert _read(project) == ("working", None), "not the look from before"
    tmux.screens[agent.pane_id] = list(shots.REAL_IDLE)
    assert _read(project) == IDLE
    assert tmux.captured.count(agent.pane_id) == 3


def test_each_agent_has_its_own_look(
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    idle, busy = (_silent(tmux, project, s) for s in (shots.REAL_IDLE, shots.REAL_WORKING))
    _later(monkeypatch, SILENT)
    for _ in range(3):
        states = {s.agent.id: s.state for s in fleet_service.list_agents(project)}
        assert states == {idle.id: "waiting", busy.id: "working"}
    assert [tmux.captured.count(a.pane_id) for a in (idle, busy)] == [1, 1]
