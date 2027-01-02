"""A merged task's opencode agent that rlx starts again (``services.retire``). It leaves the list as
any other does, but for one thing of its own: a tell that opencode had not given it yet goes into
the first message of the one in its place (``fleet._with_the_unsaid``), and is still somebody's."""

import json
import sys
import time
from datetime import UTC, datetime, timedelta

import pytest

from aisquare.core.agent_adapters import opencode_door, opencode_sessions
from aisquare.core.store import FLEET_RETIRED_META, store_session
from aisquare.models import FleetAgent
from aisquare.services import autostop, retire
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests.test_fleet_autostop_done import _read_up
from tests.test_opencode_fleet import (
    FIRST,
    SECOND,
    Team,
    _at_rest,
    _first_message,
    team,  # noqa: F401 - fixture, by name
)
from tests.test_opencode_screen import rows as recorded
from tests.test_retire_merged import _done

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="its agents run in WSL2 there")

LATER = timedelta(minutes=30)
TOLD = "check the login page too"


@pytest.fixture(autouse=True)
def quiet(monkeypatch: pytest.MonkeyPatch, team: Team) -> None:  # noqa: F811
    monkeypatch.setattr(autostop, "_now", lambda: datetime.now(tz=UTC) + LATER)

    def processes() -> str:
        rows = [f"{pid:>6} 1 0.0 51200 10:00 Ss+ opencode\n" for pid in team.tmux.pids.values()]
        return "".join(rows) or "1 0 0.0 1 10:00 Ss launchd\n"

    monkeypatch.setattr(autostop, "_read_ps", processes)


def _idle(team: Team, row: FleetAgent) -> None:  # noqa: F811
    team.tmux.pids[row.pane_id] = 41000 + len(team.tmux.pids)
    team.tmux.set_command(row.pane_id, "opencode")
    team.tmux.screens[row.pane_id] = recorded("both turns done")
    team.tmux.output_at[row.pane_id] = datetime.now(tz=UTC) - LATER
    _read_up(team.now(row))


def _merged_while_it_runs(team: Team, row: FleetAgent) -> None:  # noqa: F811
    task = team_service.add_task("A", role="coder", cwd=team.project.root)[0]
    team_service.claim_task(task.id, session_ref=row.session_id)
    team_service.review_task(task.id, note="PR is up", session_ref=row.session_id)
    _idle(team, row)
    assert "still running" in _done(task, "--merged")


def _looks(team: Team) -> list[str]:  # noqa: F811
    for _ in range(2):
        autostop.reap_finished([team.project])
        retire.retire_waiting_agents()
    return [status.agent.label for status in fleet_service.list_agents(team.project)]


@pytest.mark.parametrize("told", [False, True], ids=["nothing waited", "a tell it never got"])
def test_one_restarted_after_the_merge(team: Team, told: bool) -> None:  # noqa: F811
    row = _at_rest(team)
    _merged_while_it_runs(team, row)
    if told:  # the plugin has it, opencode not yet
        at, key = opencode_door.open_door(FIRST)
        taken = at / f"{time.time_ns() - 60 * 10**9}-a.taken"
        taken.write_text(json.dumps({"key": key, "text": TOLD}), encoding="utf-8")
    back = fleet_service.restart(team.project, row.label).started
    first = _first_message(team)
    assert (TOLD in first) is told
    team.hook("session_start", FIRST, team.homes[0], source="resume", turn_id=0)
    team.hook("prompt", FIRST, team.homes[0], turn_id=2, prompt=first)
    team.hook("stop", FIRST, team.homes[0], turn_id=2)
    _idle(team, team.now(back))
    assert _looks(team) == ([row.label] if told else [])


def test_one_restarted_with_a_tell_in_its_first_message_is_still_its_closed_tasks(
    team: Team,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row, home = _at_rest(team), team.homes[1]
    closed = json.dumps({"task": "tsk_closed"})
    with store_session() as store:
        store.set_meta(f"{FLEET_RETIRED_META}{row.id}", closed)
    monkeypatch.setattr(opencode_sessions, "waiting", lambda home, session: (TOLD,))
    back = fleet_service.switch(team.project, row.label, to=str(home.slot)).started
    assert TOLD in _first_message(team) and back.id != row.id
    with store_session() as store:
        assert store.get_meta(f"{FLEET_RETIRED_META}{back.id}") == closed


def test_one_that_died_and_goes_on_as_a_copy_stays_for_its_other_task(team: Team) -> None:  # noqa: F811
    """On another account, whose copy of the conversation is a new session."""
    row, home = _at_rest(team), team.homes[1]
    first = team_service.add_task("the first pull request", role="coder", cwd=team.project.root)[0]
    team_service.claim_task(first.id, session_ref=row.session_id)
    team_service.review_task(first.id, note="PR is up", session_ref=row.session_id)
    team.tmux.die(row.pane_id, 1)
    fleet_service.list_agents(team.project)
    back = fleet_service.restart(team.project, row.label, account=str(home.slot)).started
    team.hook("session_start", SECOND, home, source="startup", turn_id=0)
    team.hook("prompt", SECOND, home, turn_id=1, prompt=_first_message(team))
    team.hook("stop", SECOND, home, turn_id=1)
    assert team.now(back).session_id != row.session_id
    _merged_while_it_runs(team, team.now(back))
    assert _looks(team) == [row.label]


@pytest.mark.parametrize("told", [False, True], ids=["nothing waited", "a tell in its queue"])
def test_one_moved_to_another_account_after_the_merge(
    team: Team,  # noqa: F811
    told: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row, home = _at_rest(team), team.homes[1]
    _merged_while_it_runs(team, row)
    if told:
        monkeypatch.setattr(opencode_sessions, "waiting", lambda home, session: (TOLD,))
    back = fleet_service.switch(team.project, row.label, to=str(home.slot)).started
    first = _first_message(team)
    assert (TOLD in first) is told
    team.hook("session_start", SECOND, home, source="startup", turn_id=0)
    team.hook("prompt", SECOND, home, turn_id=1, prompt=first)
    team.hook("stop", SECOND, home, turn_id=1)
    _idle(team, team.now(back))
    assert _looks(team) == ([row.label] if told else [])
