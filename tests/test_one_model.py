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
from tests.one_model_fleet import CLAUDE, FABLE, OLD_OPUS, OPUS, SONNET, Fleet, fleet_of
from tests.test_fleet_service import FakeTmux, _command, _events, _flag
from tests.test_managers_fleet import _open_docs

HAIKU = "claude-haiku-5-5"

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


def test_what_a_person_starts_follows_the_page_as_it_stands(fleet: Fleet) -> None:
    """The time to undo a click in is for the agents that run: one that a person restarts within
    it starts on what they picked, and one that an agent restarts then is started as it ran."""
    label = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet_service.restart(fleet.project, label, spawned_by="agent")
    assert fleet.launched()[1] == "low" and "sonnet" in (fleet.launched()[0] or "")
    fleet_service.restart(fleet.project, label)
    assert fleet.launched() == ("opus", "high")


@pytest.mark.parametrize("seconds", [0, 3, 17])
def test_a_start_after_unticking_never_uses_the_choice_taken_away(
    fleet: Fleet, seconds: float
) -> None:
    """Restarted within ten seconds of it, an agent came up on the model that was just taken
    away, and stayed there: one that never ran it too."""
    label = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(label, SONNET)
    fleet.tick("fable", "high")
    fleet.later()
    fleet.begin(fleet.row(label))  # in a turn: it is not switched
    assert fleet.work() == 0
    fleet.untick()
    fleet.later(seconds)
    fleet_service.restart(fleet.project, label)
    assert "sonnet" in (fleet.launched()[0] or "") and fleet.launched()[1] == "low"
    fleet.spawn(model="haiku", effort="low")
    assert fleet.launched() == ("haiku", "low")


def test_a_start_after_another_pick_uses_that_one_at_once(fleet: Fleet) -> None:
    label = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(label, SONNET)
    fleet.tick("fable", "high")
    fleet.later()
    fleet.tick("opus", "medium")
    fleet_service.restart(fleet.project, label)
    assert fleet.launched() == ("opus", "medium")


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


def _asked(text: str) -> Callable[[Fleet, FleetAgent], None]:
    def moment(fleet: Fleet, agent: FleetAgent) -> None:
        fleet.turn(agent.label, SONNET, text)

    return moment


QUESTIONS = {
    "alone": "Shall I delete the branch?",
    "with a list of answers": "Shall I delete the branch?\n\n1. Yes, both copies\n2. Not yet",
    "with a word after it": "Shall I delete the branch? Or only the copy here?\n\nTell me which.",
    "in bold": "The tests pass.\n\n**Shall I delete the branch?**",
    "and it says it waits": "Shall I delete the branch? I will wait for your answer.",
}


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
    fleet.monkeypatch.setattr(revive, "going_down", lambda now=None: "rlx is quitting")


def _in_plan_mode(fleet: Fleet, agent: FleetAgent) -> None:
    fleet.tmux.screens[agent.pane_id or ""] = [*INPUT_BOX[:3], "  ⏸ plan mode on (shift+tab)"]


def _in_another_mode_since(fleet: Fleet, agent: FleetAgent) -> None:
    fleet.tmux.screens[agent.pane_id or ""] = [*INPUT_BOX[:3], "  ⏸ manual mode on · ? for help"]


def _a_question_over_its_box(fleet: Fleet, agent: FleetAgent) -> None:
    """Claude Code's own, which no hook tells of: a stop there kills its window."""
    fleet.tmux.screens[agent.pane_id or ""] = list(captain_screens.TEACH_AUTO_MODE_ASKED)


def _it_has_finished(fleet: Fleet, agent: FleetAgent) -> None:
    fleet.monkeypatch.setattr(hooks_service, "_auto_stop_has_it", lambda *args: True)


TO_COME = "1 agent switches when its turn ends."
WAITS = "{label} waits: %s."


@pytest.mark.parametrize(
    ("moment", "said"),
    [
        (_in_a_turn, TO_COME),
        (_words_unsent, WAITS % "a draft is in its input box"),
        *(
            pytest.param(_asked(text), WAITS % "it asked a question", id=f"a question {how}")
            for how, text in QUESTIONS.items()
        ),
        (_in_plan_mode, WAITS % "it is in plan mode"),
        (_in_another_mode_since, WAITS % "its permission mode was changed in its window"),
        (_a_message_queued, WAITS % "a message for it is queued"),
        (_work_in_the_background, WAITS % "work of its own is still running"),
        (_a_menu_on_screen, WAITS % "a numbered choice is showing"),
        (_a_question_over_its_box, WAITS % "the 'Teach auto mode' dialog is showing"),
        (_its_fleet_paused, TO_COME),
        (_it_has_finished, "1 agent is about to stop and does not switch."),
        (_rlx_is_quitting, TO_COME),
    ],
)
def test_no_agent_is_switched_at_a_bad_moment(
    fleet: Fleet, moment: Callable[[Fleet, FleetAgent], None], said: str
) -> None:
    """And the page says what an agent waits for that its next turn's end may not bring."""
    agent = _due(fleet)
    moment(fleet, agent)
    assert fleet.work() == 0
    assert fleet.row(agent.label).id == agent.id
    assert _events(fleet.project, "agent_exited") == []
    assert fleet.line() == said.format(label=agent.label)


def test_what_an_agent_waits_for_is_said_until_its_next_turn(fleet: Fleet) -> None:
    labels = _agents_on(fleet, "sonnet", "low", SONNET, 5)
    fleet.tick("opus", "high")
    fleet.later()
    for label in labels[1:]:
        _in_plan_mode(fleet, fleet.row(label))
    _in_a_turn(fleet, fleet.row(labels[0]))
    assert fleet.work() == 0
    waits = " ".join(f"{label} waits: it is in plan mode." for label in labels[1:4])
    assert fleet.line() == f"{TO_COME} {waits} So does 1 more."
    _in_a_turn(fleet, fleet.row(labels[1]))
    assert fleet.line().startswith("2 agents switch when their turn ends. ")


def test_the_same_agent_is_switched_when_none_of_that_holds(fleet: Fleet) -> None:
    agent = _due(fleet)
    assert fleet.work() == 1 and fleet.row(agent.label).id != agent.id


def test_an_answered_question_holds_no_agent(fleet: Fleet) -> None:
    agent = _due(fleet)
    fleet.turn(agent.label, SONNET, QUESTIONS["with a list of answers"])
    assert fleet.work() == 0
    fleet.turn(agent.label, SONNET, "Deleted. See https://example.com/?branch=1 for the log.")
    assert fleet.work() == 1


def test_an_agent_is_switched_only_once_its_first_turn_has_ended(fleet: Fleet) -> None:
    """One that has not replied yet asks nothing, and is left alone all the same."""
    label = fleet.spawn(model="sonnet", effort="low").label
    first = fleet.row(label)
    fleet.hook("session-start", first, source="startup")
    fleet.tick("opus", "high")
    fleet.later()
    assert fleet.session(label).state == "waiting"
    assert one_model.switch_waiting() is False and fleet.work() == 0
    fleet.begin(first)
    assert fleet.work() == 0
    fleet.hook("stop", first)  # it ended with no words of its own
    assert fleet.work() == 1 and fleet.row(label).id != first.id


@pytest.mark.parametrize("which", ["the manager", "its agent"])
def test_a_manager_that_wraps_up_keeps_its_agents_and_itself(fleet: Fleet, which: str) -> None:
    fleet.spawn("manager")
    _open_docs(fleet.project)
    docs = fleet.spawn("manager", label="docs", manager="docs", model="sonnet", effort="low")
    writer = fleet.spawn(spawned_by=docs.session_id or "")
    row = docs if which == "the manager" else writer
    assert row.manager == "docs"
    fleet.turn(row.label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    with store_session() as store:
        store.set_manager_wrapping(fleet.project.id, "docs", fleet.now())
    assert one_model.switch_waiting() is False and fleet.work() == 0
    assert fleet.row(row.label).id == row.id
    with store_session() as store:
        store.set_manager_wrapping(fleet.project.id, "docs", None)
    assert fleet.work() == 1 and fleet.row(row.label).id != row.id


def test_agents_are_switched_with_the_revival_of_killed_agents_turned_off(fleet: Fleet) -> None:
    """``[fleet] revive_killed`` is about an agent that something else killed."""
    agent = _due(fleet)
    config = load_config()
    config.fleet.revive_killed = False
    save_config(config)
    assert fleet.work() == 1 and fleet.row(agent.label).id != agent.id


def test_a_mode_claude_code_chose_itself_is_asked_for_as_before(fleet: Fleet) -> None:
    """Asked for ``auto``, Claude Code runs another where the account has no ``auto``: that is
    no change of a person's, and an agent asked for ``auto`` again comes back in the same."""
    agent = _due(fleet)
    before = agent.launch_spec
    assert before is not None and before.permission_mode == "auto"
    fleet.tmux.screens[agent.pane_id or ""] = [*INPUT_BOX[:3], "  ⏸ manual mode on · ? for help"]
    fleet.mode = "manual"
    fleet.transcript(agent).unlink()
    fleet.turn(agent.label, SONNET)
    assert fleet.work() == 1
    assert _flag(_command(fleet.tmux), "--permission-mode") == "auto"
    after = fleet.row(agent.label).launch_spec
    assert after is not None and after.permission_mode == "auto", "nor is another recorded"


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
    receipt = fleet_service.spawn(
        fleet.project,
        "coder",
        worktree=False,
        model="haiku",
        effort="low",
        spawned_by=manager.session_id or "",
    )
    both = "the model haiku and the effort low are not used"
    assert any(both in note for note in receipt.notes), receipt.notes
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
    assert fleet.launched() == ("opus", "high"), "the latest it had, never today's version of it"
    fleet.turn(first, OPUS)
    assert fleet.work() == 0
    others = [label for label in labels if label != first]
    assert all(fleet.row(label).id == before[label] for label in others)
    assert fleet.line() == "plain claude cannot use Fable: its 3 agents stay on Opus 5.6."


@pytest.mark.parametrize(
    ("model", "effort"),
    [("opus", "high"), ("sonnet[1m]", "low"), ("opus", None), (OLD_OPUS, "max"), (None, None)],
)
def test_an_agent_is_put_back_on_exactly_what_it_was_started_with(
    fleet: Fleet, model: str | None, effort: str | None
) -> None:
    """The latest stays the latest, a larger window stays, and nothing named stays nothing: an
    exact version never takes the place of any of them."""
    label = fleet.spawn(model=model, effort=effort).label
    fleet.turn(label, OPUS)
    fleet.tick("fable", "high")
    fleet.later()
    assert fleet.work() == 1 and fleet.launched() == ("fable", "high")
    fleet.turn(label, SONNET)
    assert fleet.work() == 1
    assert fleet.launched() == (model, effort)
    fleet_service.restart(fleet.project, label)
    assert fleet.launched()[1] == effort, "and it stays so"
    assert fleet.work() == 0


def test_a_restart_by_hand_puts_it_back_the_same_way(fleet: Fleet) -> None:
    """Between the turn that says its account cannot, and the worker."""
    label = fleet.spawn(model="opus", effort=None).label
    fleet.turn(label, OPUS)
    fleet.tick("fable", "high")
    fleet.later()
    fleet.work()
    fleet.turn(label, SONNET)
    fleet_service.restart(fleet.project, label)
    assert fleet.launched() == ("opus", None)
    fleet.turn(label, OPUS)
    assert fleet.work() == 0, "it is back already"


def test_a_model_from_its_window_is_what_it_is_put_back_on(fleet: Fleet) -> None:
    label = fleet.spawn(model="opus", effort="high").label
    agent = fleet.turn(label, OPUS)
    fleet.model_command(agent, "sonnet[1m]", "Sonnet 5.6 (1M context)")
    fleet.turn(label, SONNET)
    fleet.later(30)
    fleet.tick("fable", "high")
    fleet.later()
    assert fleet.work() == 1
    fleet.turn(label, SONNET)
    assert fleet.work() == 1 and fleet.launched() == ("sonnet[1m]", "high")


def test_what_it_ran_before_an_earlier_choice_is_not_put_back(fleet: Fleet) -> None:
    """An account that cannot run the new choice leaves each agent on what it runs now."""
    labels = [fleet.spawn(model="sonnet", effort="low").label for _ in range(2)]
    for label in labels:
        fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    for label in labels:
        fleet.work()
        fleet.turn(label, OPUS)
    fleet.tick("fable", "high")
    fleet.later()
    before = {label: fleet.row(label).id for label in labels}
    assert fleet.work() == 1
    first = next(label for label in labels if fleet.row(label).id != before[label])
    fleet.turn(first, SONNET)
    assert fleet.work() == 1 and fleet.launched() == ("opus", "high")
    other = next(label for label in labels if label != first)
    assert fleet.row(other).id == before[other], "it never left Opus"


def test_a_choice_with_the_larger_window_is_met_only_by_an_agent_asked_for_it(fleet: Fleet) -> None:
    """No session reports the window: a reply names the model alone."""
    labels = [fleet.spawn(model=name, effort="high").label for name in ("opus", "opus[1m]")]
    before = {}
    for label in labels:
        before[label] = fleet.turn(label, OPUS).id
    fleet.tick("opus[1m]", "high")
    fleet.later()
    assert fleet.work() == 1 and fleet.launched() == ("opus[1m]", "high")
    assert fleet.row(labels[0]).id != before[labels[0]]
    fleet.turn(labels[0], OPUS)
    assert fleet.work() == 0 and fleet.row(labels[1]).id == before[labels[1]]
    fleet.tick("opus", "high")
    fleet.later()
    assert fleet.work() == 0, "Opus with a larger window is Opus"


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
    assert fleet.work() == 1 and fleet.launched() == ("sonnet", "low")
    fleet.turn(label, SONNET)
    assert fleet.work() == 0


def _looks_while_it_is_replaced(fleet: Fleet) -> list[str]:
    """What the page says in the moment an agent is being stopped for its switch: it looks every
    few seconds, as does the end of any agent's turn."""
    said: list[str] = []
    restart = fleet_service.restart

    def slowly(*args: Any, after_mark: Any, **kwargs: Any) -> Any:
        def marked() -> None:
            after_mark()
            for row in _live(fleet):
                one_model.turn_ended(row.session_id or "", stopped=False)
            said.append(fleet.line())

        return restart(*args, after_mark=marked, **kwargs)

    fleet.monkeypatch.setattr(fleet_service, "restart", slowly)
    return said


def _live(fleet: Fleet) -> list[FleetAgent]:
    with store_session() as store:
        return [row for row in store.live_fleet_agents() if row.project_id == fleet.project.id]


def _agents_on(fleet: Fleet, model: str, effort: str, reads: str, count: int) -> list[str]:
    labels = [fleet.spawn(model=model, effort=effort).label for _ in range(count)]
    for label in labels:
        fleet.turn(label, reads)
    return labels


def test_what_an_agent_wrote_before_its_switch_says_nothing_of_its_account(fleet: Fleet) -> None:
    """Its last reply is by the old model: read as the trial's, the account seemed to lack the
    model it has, and all its agents were left off the choice."""
    first, other = _agents_on(fleet, "opus", "high", OPUS, 2)
    fleet.tick("sonnet", "high")
    fleet.later()
    said = _looks_while_it_is_replaced(fleet)
    assert fleet.work() == 1 and fleet.launched() == ("sonnet", "high")
    assert said == ["2 agents switch when their turn ends."], "nor is it a failure, or done"
    assert "cannot use" not in fleet.line()
    fleet.turn(first, SONNET)
    assert fleet.work() == 1 and fleet.launched() == ("sonnet", "high")
    fleet.turn(other, SONNET)
    assert fleet.line() == "2 agents run Sonnet 5.6 at high effort."


def test_a_turn_that_ends_with_no_reply_on_disk_yet_says_nothing_either(fleet: Fleet) -> None:
    """Its record still ends with the old model's reply: that is of the agent before it."""
    label = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    assert fleet.work() == 1
    agent = fleet.row(label)
    fleet.begin(agent)
    fleet.hook("stop", agent, last_assistant_message="Done.")
    assert fleet.work() == 0 and fleet.row(label).id == agent.id
    assert "cannot use" not in fleet.line()
    fleet.turn(label, OPUS)
    assert fleet.work() == 0 and fleet.line() == "1 agent runs Opus 5.6 at high effort."


def test_agents_never_tried_stay_where_an_earlier_choice_left_them(fleet: Fleet) -> None:
    labels = _agents_on(fleet, "opus", "high", OPUS, 2)
    fleet.tick("sonnet", "high")
    fleet.later()
    for label in labels:
        assert fleet.work() == 1
        fleet.turn(label, SONNET)
    fleet.tick("fable", "high")
    fleet.later()
    first, other = labels
    before = fleet.row(other).id
    assert fleet.work() == 1
    fleet.turn(first, HAIKU)  # the plan lacks Fable
    assert fleet.work() == 1 and fleet.launched() == ("sonnet", "high"), "back, as it was"
    fleet.turn(first, SONNET)
    assert fleet.work() == 0 and fleet.row(other).id == before
    assert "its 2 agents stay on Sonnet 5.6" in fleet.line()


def test_any_agent_that_ran_the_model_says_that_its_account_can(fleet: Fleet) -> None:
    """The first agent works for an hour; one a person started since has already ended a turn."""
    _agents_on(fleet, "sonnet", "low", SONNET, 2)
    fleet.tick("opus", "high")
    fleet.later()
    assert fleet.work() == 1 and fleet.work() == 0, "the first is tried alone"
    fleet.turn(fleet.spawn().label, OPUS)
    assert fleet.work() == 1


# --- one that does not start ---------------------------------------------------------------------


def _exits(fleet: Fleet, label: str, status: int | None, by: str = "died") -> FleetAgent:
    row = fleet.row(label)
    with store_session() as store:
        ended = store.end_fleet_agent_if_live(row.id, exit_status=status, ended_by=by)  # type: ignore[arg-type]
    assert ended is not None
    return ended


def test_one_that_stops_as_it_starts_is_named_and_the_others_left(fleet: Fleet) -> None:
    """The next one would stop as well, and so each of the account's agents in turn."""
    labels = _agents_on(fleet, "sonnet", "low", SONNET, 3)
    fleet.tick("opus", "high")
    fleet.later()
    assert fleet.work() == 1
    first = labels[0]
    _exits(fleet, first, 1)
    fleet.later(3600)
    assert fleet.work() == 0 and one_model.switch_waiting() is False
    assert fleet.line() == (
        f"{first} could not switch: it stopped with an error (exit 1) as it was started again. "
        f"2 agents on plain claude stay as they are until {first} runs."
    )
    fleet_service.restart(fleet.project, first)
    fleet.turn(first, OPUS)
    assert fleet.line() == (
        "1 agent runs Opus 5.6 at high effort. 2 more switch when their turn ends."
    )
    assert fleet.work() == 2, "the account has the model"


def test_one_that_cannot_be_started_again_is_named_and_the_others_left(fleet: Fleet) -> None:
    """Stopped for its switch, and rlx cannot start it: no reason to stop the next one."""
    first, other = _agents_on(fleet, "sonnet", "low", SONNET, 2)
    fleet.tick("opus", "high")
    fleet.later()

    def refuses(*args: Any, **kwargs: Any) -> Any:
        raise fleet_service.FleetError("no space left on the disk")

    with fleet.monkeypatch.context() as patched:
        patched.setattr(fleet_service, "_respawn", refuses)
        assert fleet.work() == 0
    assert [row.label for row in _live(fleet)] == [other]
    fleet.later(60)
    assert fleet.work() == 0, "nor on the next look"
    said = fleet.line()
    assert said.startswith(f"{first} could not switch: ") and "no space left" in said
    assert said.endswith(f"1 agent on plain claude stays as it is until {first} runs.")
    [event] = _events(fleet.project, "agent_exited")
    assert first in event and fleet_service.HANDOVER_FAILED in event, "it is under NEEDS YOU"
    fleet_service.restart(fleet.project, first)
    fleet.turn(first, OPUS)
    assert fleet.work() == 1 and "could not switch" not in fleet.line()


def test_one_that_ran_on_and_was_stopped_later_is_not_named(fleet: Fleet) -> None:
    label, _ = _agents_on(fleet, "sonnet", "low", SONNET, 2)
    fleet.tick("opus", "high")
    fleet.later()

    def refuses(*args: Any, **kwargs: Any) -> Any:
        raise fleet_service.FleetError("its window would not close")

    with fleet.monkeypatch.context() as patched:
        patched.setattr(fleet_service, "restart", refuses)
        fleet.work()
    assert f"{label} could not switch" in fleet.line()
    _exits(fleet, label, None, "stopped")
    assert label not in fleet.line()


@pytest.mark.parametrize(("status", "by"), [(1, "stopped"), (0, "died"), (None, "stopped")])
def test_one_that_somebody_stopped_holds_nobody(fleet: Fleet, status: int | None, by: str) -> None:
    first, other = _agents_on(fleet, "sonnet", "low", SONNET, 2)
    fleet.tick("opus", "high")
    fleet.later()
    assert fleet.work() == 1
    _exits(fleet, first, status, by)
    assert fleet.line() == "1 agent switches when its turn ends."
    before = fleet.row(other).id
    assert fleet.work() == 1 and fleet.row(other).id != before


def test_one_that_stops_after_a_turn_on_the_choice_is_no_failed_switch(fleet: Fleet) -> None:
    label, _ = _agents_on(fleet, "sonnet", "low", SONNET, 2)
    fleet.tick("opus", "high")
    fleet.later()
    assert fleet.work() == 1
    fleet.turn(label, OPUS)
    _exits(fleet, label, 1)
    assert "could not switch" not in fleet.line() and fleet.work() == 1


def test_agents_about_to_stop_are_not_counted_as_still_to_switch(fleet: Fleet) -> None:
    labels = _agents_on(fleet, "sonnet", "low", SONNET, 2)
    fleet.tick("opus", "high")
    fleet.later()
    ending = {fleet.row(labels[0]).id}
    fleet.monkeypatch.setattr(
        hooks_service, "_auto_stop_has_it", lambda store, row, session: row.id in ending
    )
    assert fleet.line() == (
        "1 agent switches when its turn ends. 1 agent is about to stop and does not switch."
    )
    ending |= {fleet.row(labels[1]).id}
    assert fleet.line() == "2 agents are about to stop and do not switch."
    assert fleet.work() == 0


# --- no loop -------------------------------------------------------------------------------------


def test_a_switch_that_fails_is_tried_once_and_said(fleet: Fleet) -> None:
    agent = _due(fleet)
    asked: list[str] = []

    def refuses(project: ProjectInfo, label: str, **kwargs: Any) -> Any:
        asked.append(label)
        kwargs["after_mark"]()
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
    assert "cannot use" not in fleet.line(), "it never ran there: nothing is known of its account"
    notes = [text for text in _events(fleet.project, "note") if "not switched to" in text]
    assert len(notes) == 1


def test_a_failed_switch_is_tried_again_for_a_new_choice_or_when_a_person_says_so(
    fleet: Fleet,
) -> None:
    agent = _due(fleet)
    asked: list[str] = []

    def refuses(project: ProjectInfo, label: str, **kwargs: Any) -> Any:
        asked.append(label)
        raise fleet_service.FleetError("no")

    fleet.monkeypatch.setattr(fleet_service, "restart", refuses)
    fleet.work()
    fleet.work()
    assert asked == [agent.label]
    [row] = [row for row in fleet.look() if row.agent == CLAUDE]
    assert [slot for slot, _ in row.again] == [1], "the page has Try again for its account"
    one_model.try_again(CLAUDE, 1)
    fleet.work()
    fleet.work()
    assert asked == [agent.label] * 2, "once for that"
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


def test_an_agent_started_while_its_account_is_asked_again_answers_for_it(fleet: Fleet) -> None:
    """A newer model is out, and before any agent there is switched to it a person starts a new
    one: that is the trial, and it is not restarted onto what it was started on."""
    fleet_suite._two_slots_with_usage(fleet.monkeypatch, 10, 20)
    fleet.tick("opus", "high")
    fleet.later()
    fleet.turn(fleet.spawn(account="3").label, OLD_OPUS)
    first = fleet.spawn(account="2").label
    fleet.turn(first, HAIKU)
    assert "account 2 cannot use Opus" in fleet.line()
    fleet.turn(fleet.spawn(account="3").label, OPUS)
    label = fleet.spawn(account="2").label
    assert fleet.launched() == ("opus", "high")
    before = fleet.row(label).id
    fleet.turn(label, HAIKU)
    assert "account 2 cannot use Opus" in fleet.line()
    fleet.work()
    assert fleet.row(label).id == before


def test_an_agent_started_since_is_not_restarted_for_a_model_it_is_not_given(fleet: Fleet) -> None:
    """Of two agents started one after the other, the later one runs the older model: its
    account, or the program its PATH finds, gives it no newer one."""
    fleet.tick("opus", "high")
    fleet.later()
    fleet.turn(fleet.spawn().label, OPUS)
    label = fleet.spawn().label
    fleet.turn(label, OLD_OPUS)
    before = fleet.row(label).id
    assert fleet.work() == 0 and fleet.row(label).id == before


def test_a_newer_model_moves_the_agents_of_the_account_that_has_it(fleet: Fleet) -> None:
    """What one account is given says nothing of the next one's: its agents follow once an agent
    there has answered by it."""
    fleet_suite._two_slots_with_usage(fleet.monkeypatch, 10, 20)
    fleet.tick("opus", "high")
    fleet.later()
    here, there = (fleet.spawn(account=slot).label for slot in ("2", "3"))
    for label in (here, there):
        fleet.turn(label, OLD_OPUS)
    fleet.turn(fleet.spawn(account="2").label, OPUS)
    before = {label: fleet.row(label).id for label in (here, there)}
    assert fleet.work() == 1
    assert fleet.row(here).id != before[here] and fleet.row(there).id == before[there]
    fleet.turn(here, OPUS)
    fleet.turn(fleet.spawn(account="3").label, OPUS)
    assert fleet.work() == 1 and fleet.row(there).id != before[there]


def test_an_account_that_could_not_run_the_choice_is_tried_again_for_a_newer_model(
    fleet: Fleet,
) -> None:
    """Two agents there: the one that was sent back is tried, and the other then follows."""
    fleet_suite._two_slots_with_usage(fleet.monkeypatch, 10, 20)
    labels = [fleet.spawn(account="2", model="sonnet", effort="low").label for _ in range(2)]
    for label in labels:
        fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    fleet.turn(fleet.spawn(account="3").label, OLD_OPUS)
    assert fleet.work() == 1
    first = next(label for label in labels if fleet.row(label).spawned_by == one_model.SPAWNER)
    fleet.turn(first, HAIKU)
    assert fleet.work() == 1, "sent back"
    fleet.turn(first, SONNET)
    fleet.turn(fleet.spawn(account="3").label, OLD_OPUS)
    assert fleet.work() == 0 and "account 2 cannot use Opus" in fleet.line()
    fleet.turn(fleet.spawn(account="3").label, OPUS)
    before = {label: fleet.row(label).id for label in labels}

    def moved() -> list[str]:
        fleet.work()
        return [label for label in labels if fleet.row(label).id != before[label]]

    [asks] = moved()
    assert moved() == [asks], "one of them asks for both"
    fleet.turn(asks, OPUS)
    assert sorted(moved()) == sorted(labels) and "cannot use" not in fleet.line()
