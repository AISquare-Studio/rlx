"""One model and effort for every agent (UM1): what a launch runs, and which running agents are
switched, when, and once (``services.one_model``). The page itself: tests/test_ui_one_model.py;
each agent's own list: tests/test_agent_model_lists.py."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core.agent_adapters.claude_code import ClaudeCodeAdapter
from aisquare.core.config import FleetRoleSettings, load_config, save_config
from aisquare.core.paths import config_path
from aisquare.core.store import SqliteStore, store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import hooks as hooks_service
from aisquare.services import managers, model_memory, one_model, revive
from aisquare.services import team as team_service
from aisquare.services.captain import brain
from tests import captain_screens
from tests import test_fleet_service as fleet_suite
from tests.captain_screens import INPUT_BOX
from tests.one_model_fleet import FABLE, OLD_OPUS, OPUS, SONNET, Fleet, fleet_of
from tests.test_fleet_service import FakeTmux, _command, _events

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


def test_a_new_agent_starts_on_the_choice(fleet: Fleet) -> None:
    fleet.tick("opus", "high")
    fleet.spawn()
    assert fleet.launched() == ("opus", "high")


def test_a_waiting_agent_is_switched_once_the_undo_is_over(fleet: Fleet) -> None:
    label = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(label, SONNET)
    before = fleet.row(label)
    fleet.tick("opus", "high")
    assert fleet.work() == 0, "a click can still be undone"
    assert fleet.row(label).id == before.id
    fleet.later()
    assert fleet.work() == 1
    after = fleet.row(label)
    assert after.id != before.id and after.session_id == before.session_id
    assert fleet.launched() == ("opus", "high")
    fleet.turn(label, OPUS)
    assert fleet.work() == 0 and fleet.row(label).id == after.id
    assert fleet.line() == "1 agent runs Opus 5.6 at high effort."


# --- a wrong click -------------------------------------------------------------------------------


def test_a_click_undone_within_ten_seconds_switches_nothing(fleet: Fleet) -> None:
    label = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(label, SONNET)
    before = fleet.row(label)
    fleet.tick("opus", "high")
    fleet.later(9)
    fleet.untick()
    for _ in range(3):
        fleet.later()
        assert fleet.work() == 0
    assert fleet.row(label).id == before.id


def test_a_model_changed_and_changed_back_is_as_if_nothing_was_clicked(fleet: Fleet) -> None:
    """What was named for one agent stays named: the choice never changed."""
    fleet.tick("opus", "high")
    fleet.later()
    label = fleet.spawn(model="sonnet").label
    fleet.turn(label, SONNET)
    fleet.later(60)
    fleet.tick("fable", "high")
    fleet.later(5)
    fleet.tick("opus", "high")
    fleet.later()
    assert fleet.work() == 0
    assert "keeps Sonnet 5.6: you chose it for that agent." in fleet.line()


def test_an_agent_restarted_while_a_click_can_be_undone_stays_on_what_it_ran(fleet: Fleet) -> None:
    label = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet_service.restart(fleet.project, label)
    assert fleet.launched()[1] == "low" and "sonnet" in (fleet.launched()[0] or "")


# --- never at a bad moment -----------------------------------------------------------------------


def _due(fleet: Fleet) -> FleetAgent:
    """An agent that waits, and would be switched now."""
    label = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    return fleet.row(label)


def _box(typed: str) -> list[str]:
    return [captain_screens.TOP_RULE, f"{captain_screens.MARK} {typed}", *INPUT_BOX[2:]]


def _in_a_turn(fleet: Fleet, agent: FleetAgent) -> None:
    fleet.begin(agent)


def _words_unsent(fleet: Fleet, agent: FleetAgent) -> None:
    fleet.tmux.screens[agent.pane_id or ""] = _box("half a thought")


def _a_question_open(fleet: Fleet, agent: FleetAgent) -> None:
    fleet.turn(agent.label, SONNET, "Shall I delete the branch?")


def _a_message_queued(fleet: Fleet, agent: FleetAgent) -> None:
    fleet.turn(agent.label, SONNET)
    fleet.write(agent, {"type": "queue-operation", "operation": "enqueue", "content": "and then"})


def _work_in_the_background(fleet: Fleet, agent: FleetAgent) -> None:
    result = [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "Running: b1."}]
    fleet.begin(agent)
    fleet.write(
        agent,
        {
            "type": "user",
            "message": {"role": "user", "content": result},
            "toolUseResult": {"stdout": "", "stderr": "", "backgroundTaskId": "b1"},
        },
    )
    fleet.reply(agent, SONNET)
    fleet.hook("stop", agent)


def _a_menu_on_screen(fleet: Fleet, agent: FleetAgent) -> None:
    fleet.tmux.screens[agent.pane_id or ""] = list(captain_screens.REAL_CHOOSER)


def _its_fleet_paused(fleet: Fleet, agent: FleetAgent) -> None:
    fleet.monkeypatch.setattr(team_service, "fleet_paused", lambda store, row: True)


def _rlx_is_quitting(fleet: Fleet, agent: FleetAgent) -> None:
    fleet.monkeypatch.setattr(revive, "held_now", lambda now=None: "rlx is quitting")


def _it_has_finished(fleet: Fleet, agent: FleetAgent) -> None:
    fleet.monkeypatch.setattr(hooks_service, "_auto_stop_has_it", lambda *args: True)


@pytest.mark.parametrize(
    "moment",
    [
        _in_a_turn,
        _words_unsent,
        _a_question_open,
        _a_message_queued,
        _work_in_the_background,
        _a_menu_on_screen,
        _its_fleet_paused,
        _it_has_finished,
        _rlx_is_quitting,
    ],
)
def test_no_agent_is_switched_at_a_bad_moment(
    fleet: Fleet, moment: Callable[[Fleet, FleetAgent], None]
) -> None:
    agent = _due(fleet)
    moment(fleet, agent)
    assert fleet.work() == 0
    assert fleet.row(agent.label).id == agent.id
    assert _events(fleet.project, "agent_exited") == []
    assert "1 agent switches when its turn ends." in fleet.line(), "it is still to come"


def test_the_same_agent_is_switched_when_none_of_that_holds(fleet: Fleet) -> None:
    agent = _due(fleet)
    assert fleet.work() == 1 and fleet.row(agent.label).id != agent.id


def test_a_prompt_typed_while_it_is_being_switched_stops_the_switch(fleet: Fleet) -> None:
    """Between the look and the stop: the last check is made behind the hand-over's mark."""
    agent = _due(fleet)
    mark = fleet_service._mark_handing_over

    def typed_first(*args: Any, **kwargs: Any) -> Any:
        found = mark(*args, **kwargs)
        fleet.write(agent, {"type": "queue-operation", "operation": "enqueue", "content": "hold"})
        return found

    fleet.monkeypatch.setattr(fleet_service, "_mark_handing_over", typed_first)
    assert fleet.work() == 0
    assert fleet.row(agent.label).id == agent.id
    assert fleet.session(agent.label).state == "waiting", "the mark is taken back"


# --- one at a time, and one worker ---------------------------------------------------------------


def test_the_first_agent_of_an_account_is_tried_before_the_others(fleet: Fleet) -> None:
    labels = [fleet.spawn(model="sonnet", effort="low").label for _ in range(3)]
    for label in labels:
        fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    before = {label: fleet.row(label).id for label in labels}
    assert fleet.work() == 1
    first = next(label for label in labels if fleet.row(label).id != before[label])
    assert fleet.work() == 0, "the others wait for what the first one really runs"
    fleet.turn(first, OPUS)
    assert fleet.workers, "its turn's end starts the worker"
    assert fleet.work() == 2
    assert all(fleet.row(label).id != before[label] for label in labels)


def test_only_one_process_switches_agents(fleet: Fleet) -> None:
    """Two windows of rlx and the service: whoever holds the lock works, the others leave."""
    agent = _due(fleet)
    with one_model._alone() as alone:
        assert alone
        assert fleet.work() == 0 and one_model.switch_waiting() is False
        assert fleet.workers == []
    assert fleet.row(agent.label).id == agent.id
    assert one_model.switch_waiting() is True and len(fleet.workers) == 1
    assert fleet.work() == 1


def test_the_detached_command_does_the_switching(fleet: Fleet) -> None:
    agent = _due(fleet)
    assert one_model.switch_waiting()
    (argv,) = fleet.workers
    assert argv[-2:] == ["hook", "one-model"]
    done = CliRunner().invoke(app, argv[-2:])
    assert (done.exit_code, done.output) == (0, "")
    assert fleet.row(agent.label).id != agent.id


# --- a model named for one agent -----------------------------------------------------------------


def test_a_model_a_person_names_for_an_agent_stays_until_the_choice_changes(fleet: Fleet) -> None:
    fleet.tick("opus", "high")
    fleet.later()
    label = fleet.spawn(model="sonnet", effort="low").label
    assert fleet.launched() == ("sonnet", "low")
    fleet.turn(label, SONNET)
    assert fleet.work() == 0
    assert fleet.line() == f"{label} keeps Sonnet 5.6: you chose it for that agent."
    fleet_service.restart(fleet.project, label)
    assert "sonnet" in (fleet.launched()[0] or ""), "a restart keeps it"
    fleet.turn(label, SONNET)
    fleet.later()
    fleet.tick("opus", "max")
    fleet.later()
    assert fleet.work() == 1 and fleet.launched() == ("opus", "max")


def test_a_restart_with_a_model_names_it_for_that_agent(fleet: Fleet) -> None:
    fleet.tick("opus", "high")
    fleet.later()
    label = fleet.spawn().label
    fleet.turn(label, OPUS)
    fleet_service.restart(fleet.project, label, model="fable")
    assert fleet.launched()[0] == "fable"
    fleet.turn(label, FABLE)
    assert fleet.work() == 0
    assert "keeps Fable 5.2" in fleet.line()


def test_a_model_command_in_its_window_names_it_for_that_agent(fleet: Fleet) -> None:
    fleet.tick("opus", "high")
    fleet.later()
    label = fleet.spawn().label
    agent = fleet.turn(label, OPUS)
    fleet.model_command(agent, SONNET, "Sonnet 5.6")
    fleet.turn(label, SONNET)
    assert fleet.work() == 0
    assert fleet.line() == f"{label} keeps Sonnet 5.6: you chose it for that agent."
    assert model_memory.remembered() == model_memory.Pick(), "nor is it the next agents' pick"


def test_a_model_command_from_before_the_choice_names_nothing(fleet: Fleet) -> None:
    label = fleet.spawn(model="opus", effort="high").label
    agent = fleet.turn(label, OPUS)
    fleet.model_command(agent, SONNET, "Sonnet 5.6")
    fleet.later(30)
    fleet.tick("opus", "high")
    fleet.later()
    fleet.turn(label, SONNET)
    assert fleet.work() == 1 and fleet.launched() == ("opus", "high")


def test_a_model_an_agent_names_for_another_is_passed_over_and_said(fleet: Fleet) -> None:
    """The owner's ruling A: the tick beats a manager's pick, and the manager is told."""
    manager = fleet.spawn("manager")
    fleet.tick("opus", "high")
    receipt = fleet_service.spawn(
        fleet.project, "coder", worktree=False, model="haiku", spawned_by=manager.session_id or ""
    )
    assert fleet.launched() == ("opus", "high")
    assert any("the model haiku is not used" in note for note in receipt.notes), receipt.notes
    fleet.later()
    assert "you chose it" not in fleet.line()


def test_a_model_a_manager_names_on_a_persons_word_is_that_agents(fleet: Fleet) -> None:
    manager = fleet.spawn("manager")
    fleet.tick("opus", "high")
    fleet.monkeypatch.setattr(managers, "asked_by_a_person", lambda store, session: True)
    fleet_service.spawn(
        fleet.project, "coder", worktree=False, model="haiku", spawned_by=manager.session_id or ""
    )
    assert fleet.launched()[0] == "haiku"


def test_naming_the_choice_itself_names_nothing(fleet: Fleet) -> None:
    """The Spawn dialog sends what it showed; the agent follows the next choice."""
    fleet.tick("opus", "high")
    label = fleet.spawn(model="opus", effort="high").label
    fleet.turn(label, OPUS)
    fleet.later()
    fleet.tick("sonnet", "high")
    fleet.later()
    assert fleet.work() == 1 and fleet.launched() == ("sonnet", "high")


def test_an_effort_named_alone_leaves_the_model_to_the_choice(fleet: Fleet) -> None:
    fleet.tick("opus", "high")
    fleet.spawn(effort="low")
    assert fleet.launched() == ("opus", "low")


# --- what the choice is over ---------------------------------------------------------------------


def test_a_roles_own_model_is_kept_and_not_used_while_it_is_on(fleet: Fleet) -> None:
    config = load_config()
    pinned = FleetRoleSettings(extra_args=["--model", "haiku", "--effort", "low"])
    config.fleet.roles["coder"] = pinned
    save_config(config)
    fleet.spawn()
    assert fleet.launched() == ("haiku", "low")
    fleet.tick("opus", "high")
    fleet.spawn()
    assert fleet.launched() == ("opus", "high")
    assert _command(fleet.tmux).count("--model") == 1 and "haiku" not in _command(fleet.tmux)
    assert load_config().fleet.roles["coder"].extra_args == pinned.extra_args
    fleet.untick()
    fleet.spawn()
    assert fleet.launched() == ("haiku", "low")


def test_the_owners_last_pick_is_not_used_nor_written_while_it_is_on(fleet: Fleet) -> None:
    model_memory.remember(model="fable", effort="max")
    fleet.tick("opus", "high")
    fleet.spawn()
    assert fleet.launched() == ("opus", "high")
    fleet.spawn(model="sonnet", effort="low")
    assert model_memory.remembered() == model_memory.Pick("fable", "max")


def test_the_models_own_default_effort_passes_none(fleet: Fleet) -> None:
    model_memory.remember(model="fable", effort="max")
    fleet.tick("opus", None)
    fleet.spawn()
    assert fleet.launched() == ("opus", None)


@pytest.mark.parametrize("role", ["manager", "coder", "tester", "agent"])
def test_every_role_is_switched_managers_too(fleet: Fleet, role: str) -> None:
    """The owner's ruling B: a manager switches at the end of its own turn, as any agent."""
    label = fleet.spawn(role, model="sonnet", effort="low").label
    fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    assert fleet.work() == 1 and fleet.launched() == ("opus", "high")
    assert fleet.row(label).role == role


@pytest.mark.needs_captain
def test_the_captain_is_switched_too_and_stays_the_captain(fleet: Fleet) -> None:
    first = brain.start().agent
    fleet.turn(first.label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    assert fleet.work() == 1
    now = fleet.row(first.label)
    assert now.id != first.id and now.session_id == first.session_id
    assert now.cwd == brain.brain_dir() and fleet.launched() == ("opus", "high")
    assert "--strict-mcp-config" in _command(fleet.tmux), "confined as before"


# --- an account without the model ----------------------------------------------------------------


def test_an_account_that_runs_another_model_is_named_and_its_agents_left(fleet: Fleet) -> None:
    labels = [fleet.spawn(model="opus", effort="high").label for _ in range(3)]
    for label in labels:
        fleet.turn(label, OPUS)
    fleet.tick("fable", "high")
    fleet.later()
    before = {label: fleet.row(label).id for label in labels}
    assert fleet.work() == 1
    first = next(label for label in labels if fleet.row(label).id != before[label])
    assert fleet.launched() == ("fable", "high")
    fleet.turn(first, SONNET)  # Claude Code took it, and quietly ran another
    assert fleet.work() == 1, "the one it was tried with goes back"
    assert fleet.launched() == (OPUS, "high")
    fleet.turn(first, OPUS)
    assert fleet.work() == 0
    others = [label for label in labels if label != first]
    assert all(fleet.row(label).id == before[label] for label in others)
    assert fleet.line() == "plain claude cannot use Fable: its 3 agents stay on Opus 5.6."


def test_a_new_agent_on_an_account_without_the_model_starts_on_its_default(fleet: Fleet) -> None:
    label = fleet.spawn(model="opus", effort="high").label
    fleet.turn(label, OPUS)
    fleet.tick("fable", "high")
    fleet.later()
    fleet.work()
    fleet.turn(label, SONNET)
    fleet.work()
    receipt = fleet_service.spawn(fleet.project, "coder", worktree=False)
    assert fleet.launched()[0] is None
    assert any("plain claude cannot use Fable" in note for note in receipt.notes), receipt.notes


def test_a_model_that_does_not_exist_puts_the_first_agent_back(fleet: Fleet) -> None:
    label = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(label, SONNET)
    fleet.tick("claude-opus-9-9", "high")
    fleet.later()
    assert fleet.work() == 1 and fleet.launched()[0] == "claude-opus-9-9"
    agent = fleet.row(label)
    fleet.begin(agent)
    said = "There's an issue with the selected model (claude-opus-9-9). It may not exist"
    fleet.hook("stop-failure", agent, error="unknown", last_assistant_message=said)
    assert fleet.workers, "the failed turn starts the worker"
    assert fleet.work() == 1 and fleet.launched() == (SONNET, "low")
    fleet.turn(label, SONNET)
    assert fleet.work() == 0


# --- no loop -------------------------------------------------------------------------------------


def test_a_switch_that_fails_is_tried_once_and_said(fleet: Fleet) -> None:
    agent = _due(fleet)
    asked: list[str] = []

    def refuses(project: ProjectInfo, label: str, **kwargs: Any) -> Any:
        asked.append(label)
        raise fleet_service.FleetError("its window would not close")

    with fleet.monkeypatch.context() as patched:
        patched.setattr(fleet_service, "restart", refuses)
        for _ in range(3):
            assert fleet.work() == 0
            fleet.turn(agent.label, SONNET)
            fleet.later(60)
    assert asked == [agent.label]
    said = "could not switch: its window would not close."
    assert said in fleet.line()
    notes = [text for text in _events(fleet.project, "note") if "not switched to" in text]
    assert len(notes) == 1


def test_a_failed_switch_is_tried_again_for_a_new_version_and_a_new_choice(fleet: Fleet) -> None:
    agent = _due(fleet)
    asked: list[str] = []

    def refuses(project: ProjectInfo, label: str, **kwargs: Any) -> Any:
        asked.append(label)
        raise fleet_service.FleetError("no")

    fleet.monkeypatch.setattr(fleet_service, "restart", refuses)
    fleet.work()
    fleet.monkeypatch.setattr(ClaudeCodeAdapter, "layout_version", lambda self, binary: "2.1.400")
    fleet.work()
    fleet.work()
    assert asked == [agent.label] * 2, "once for the new version"
    fleet.tick("sonnet", "max")
    fleet.later()
    fleet.work()
    fleet.work()
    assert len(asked) == 3, "once for the new choice"


def test_an_agent_that_runs_a_lower_effort_than_asked_is_not_switched_again(fleet: Fleet) -> None:
    """A model that lacks the level runs the next lower one, and reports that."""
    label = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(label, SONNET)
    fleet.tick("haiku", "max")
    fleet.later()
    assert fleet.work() == 1
    for _ in range(3):
        fleet.turn(label, "claude-haiku-5-5")
        assert fleet.work() == 0


# --- unticking -----------------------------------------------------------------------------------


def test_unticking_changes_no_running_agent(fleet: Fleet) -> None:
    label = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    fleet.work()
    fleet.turn(label, OPUS)
    after = fleet.row(label)
    fleet.untick()
    fleet.later()
    fleet.turn(label, OPUS)
    assert fleet.workers == [] and fleet.work() == 0
    assert fleet.row(label).id == after.id
    assert fleet.line() == "Off: each role uses its own model."


def test_a_home_that_never_ticked_it_writes_nothing_and_starts_nothing(fleet: Fleet) -> None:
    label = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(label, SONNET)
    assert one_model.tick_due() is False
    with store_session() as store:
        assert isinstance(store, SqliteStore)
        kept = store._conn.execute("SELECT key FROM ui_state WHERE key LIKE 'one-model%'")
        assert kept.fetchall() == []
    assert fleet.workers == []
    assert not config_path().exists() or "one_model" not in config_path().read_text()


# --- "latest" moves on ---------------------------------------------------------------------------


def test_the_others_follow_once_one_starts_on_a_newer_model(fleet: Fleet) -> None:
    fleet.tick("opus", "high")
    fleet.later()
    old = fleet.spawn().label
    fleet.turn(old, OLD_OPUS)
    assert fleet.work() == 0
    new = fleet.spawn().label  # Claude Code was updated in between
    fleet.turn(new, OPUS)
    before = fleet.row(old).id
    assert fleet.work() == 1 and fleet.row(old).id != before
    fleet.turn(old, OLD_OPUS)  # its own install did not follow: said once, not tried again
    assert fleet.work() == 0
    assert fleet.line().startswith("1 agent runs Opus 5.")
