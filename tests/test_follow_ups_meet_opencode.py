"""An opencode agent has a door for its messages (``AgentAdapter.message_door``): what wakes an
agent for a note goes through it, and nothing is typed or pressed in its window. Nor is Claude
Code's question looked for there (``services.teach_auto_mode``), nor a question of its own
answered for it (``services.questions``)."""

import json
import sys
from datetime import UTC, datetime, timedelta

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.agent_adapters.types import DoorAnswer
from aisquare.core.store import store_session
from aisquare.models import FleetAgent
from aisquare.services import fleet as fleet_service
from aisquare.services import needs, questions, teach_auto_mode
from aisquare.services import team as team_service
from tests import captain_screens as shots
from tests.test_opencode_fleet import (
    FIRST,
    Team,
    _at_rest,
    team,  # noqa: F401 - fixture, by name
)
from tests.test_questions import _asks as claude_codes

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="its agents run in WSL2 there")

NOTE = "the new head is up, please read it again"


@pytest.fixture
def handed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What went through the door, which takes everything."""
    took: list[str] = []

    def hand(place: object, message: dict[str, str], wait: float) -> DoorAnswer:
        took.append(message["text"])
        return DoorAnswer("yes")

    monkeypatch.setattr(get_adapter("opencode").message_door, "_hand", hand)
    return took


def _idle(team: Team) -> FleetAgent:  # noqa: F811
    row = _at_rest(team)
    team.tmux.set_command(row.pane_id, "opencode")
    team.tmux.typed.clear()
    return row


def _note(team: Team, row: FleetAgent) -> None:  # noqa: F811
    team_service.add_note(NOTE, to_role=row.label, cwd=team.project.root)


def test_a_note_wakes_one_that_waits_through_its_door(
    team: Team,  # noqa: F811
    handed: list[str],
) -> None:
    row = _idle(team)
    _note(team, row)
    _note(team, row)
    fleet_service.retry_deferred_nudges()
    assert handed == [fleet_service.NUDGE_TEXT], "one wake for both"
    assert team.tmux.typed == []
    read = team.hook("prompt", FIRST, team.homes[0], turn_id=2, prompt=fleet_service.NUDGE_TEXT)
    assert read.count(NOTE) == 2


def test_one_at_work_reads_it_when_its_turn_ends(
    team: Team,  # noqa: F811
    handed: list[str],
) -> None:
    row, home = _idle(team), team.homes[0]
    team.hook("prompt", FIRST, home, turn_id=2, prompt="more")
    _note(team, row)
    fleet_service.retry_deferred_nudges()
    assert handed == [] and team.tmux.typed == []
    assert NOTE in team.hook("stop", FIRST, home, turn_id=2, stop_hook_active=False)
    assert handed == []


def test_a_wake_that_its_door_refused_goes_out_with_the_next_pass(
    team: Team,  # noqa: F811
    handed: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = _idle(team)
    with monkeypatch.context() as shut:
        why = DoorAnswer("no", "it is being moved or started again just now")
        shut.setattr(get_adapter("opencode").message_door, "_hand", lambda *_: why)
        _note(team, row)
    assert team.tmux.typed == [], "nor is it typed instead"
    fleet_service.retry_deferred_nudges()
    assert handed == [fleet_service.NUDGE_TEXT] and team.tmux.typed == []


def test_claude_codes_question_is_not_looked_for_in_its_window(
    team: Team,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Though it stands there word for word, as in a conversation about it."""
    row = _idle(team)
    team.tmux.screens[row.pane_id] = list(shots.TEACH_AUTO_MODE_ASKED)
    team.tmux.output_at[row.pane_id] = datetime.now(tz=UTC) - timedelta(seconds=10)
    team.tmux.captured.clear()
    monkeypatch.setattr(teach_auto_mode, "_next_look", 0.0)
    assert teach_auto_mode.close_waiting() == 0
    where = ["--project", team.project.id]
    ran = CliRunner().invoke(app, ["--json", "fleet", "dismiss", row.label, *where])
    assert ran.exit_code != 0 and json.loads(ran.output)["error"] == "not_showing", ran.output
    assert team.tmux.captured == [] and team.tmux.typed == []


def test_its_question_is_the_persons_at_once_and_gets_no_key(
    team: Team,  # noqa: F811
    handed: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Drawn as Claude Code draws one, and with a manager there."""
    row = _idle(team)
    assert row.session_id is not None
    with store_session() as store:
        store.touch_session(row.session_id, state="attention")
    team.tmux.screens[row.pane_id] = claude_codes()
    team.tmux.output_at[row.pane_id] = datetime.now(tz=UTC) - timedelta(seconds=10)
    monkeypatch.setattr(questions, "_next_look", 0.0)
    assert questions.look() == 0
    (status,) = (one for one in fleet_service.list_agents(team.project) if one.agent.id == row.id)
    assert status.state == "attention" and needs.agent_need(status) is not None
    say_no = ["dismiss", row.label, "Leave it.", "--question", "abc123"]
    ran = CliRunner().invoke(app, ["--json", "fleet", *say_no, "--project", team.project.id])
    assert ran.exit_code != 0 and json.loads(ran.output)["error"] == "not_showing", ran.output
    assert handed == [] and team.tmux.typed == []
