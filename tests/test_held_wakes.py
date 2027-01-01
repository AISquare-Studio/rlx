"""HW1: a manager slept through 36 hours of results, and nobody was told.

Claude Code drew its session-rating survey above the input box of a manager that had just ended a
turn. rlx rightly types into no question that stands in a window, so it held the wake back, tried
again every few seconds, and said nothing of it.

- No window that rlx starts shows that survey any more.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from aisquare.models import ProjectInfo
from aisquare.services import fleet as fleet_service
from tests import test_delivery_guards as guards
from tests import test_note_wakes as notes
from tests.test_fleet_service import FakeTmux, _window_env

tmux = guards.tmux
clock = guards.clock
claude_on_path = guards.claude_on_path
repo = guards.repo
project = guards.project
codex_on_path = notes.codex_on_path

NO_SURVEY = ("CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY", "1")


# --- no window shows the survey -------------------------------------------------------------------


@pytest.mark.parametrize("role", ["manager", "coder", "reviewer", "tester"])
def test_every_window_of_claude_codes_starts_without_the_survey(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, role: str
) -> None:
    tmux.draws_box = tmux.box_at_once = True  # at its box, where a restart types /exit
    agent = fleet_service.spawn(project, role, worktree=False).agent
    assert NO_SURVEY in _window_env(tmux).items()

    fleet_service.restart(project, agent.label)

    assert len(tmux.spawned) == 2
    assert NO_SURVEY in _window_env(tmux).items(), "and so does its next one"


def test_a_codex_window_is_told_nothing_of_it(
    tmux: FakeTmux, codex_on_path: Path, project: ProjectInfo
) -> None:
    fleet_service.spawn(project, "coder", worktree=False, agent="codex")

    assert NO_SURVEY[0] not in _window_env(tmux)
