"""The first turn after a switch to the one model for every agent (UM1): until a reply has said
that the move took, an agent keeps what it goes back to, whatever is pressed or picked meanwhile
(``one_model._Agent.unsettled``); and what no reply and no launch has named is not known yet."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.store import store_session
from aisquare.models import ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import one_model, settings
from tests import test_fleet_service as fleet_suite
from tests.one_model_fleet import CLAUDE, FABLE, OPUS, SONNET, Fleet, fleet_of
from tests.test_fleet_service import FakeTmux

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


class Killed(BaseException):
    """The worker's process ends here."""


def _in_its_first_turn(fleet: Fleet) -> tuple[str, str]:
    """An agent of the person's own Opus at low effort, switched to Fable and at work there, and
    another of its account that waits for what the first one runs."""
    labels = [fleet.spawn(model="opus", effort="low").label for _ in range(2)]
    for label in labels:
        fleet.turn(label, OPUS)
    fleet.tick("fable", "high")
    fleet.later()
    assert fleet.work() == 1 and fleet.launched() == ("fable", "high")
    first = next(one for one in labels if fleet.row(one).spawned_by == one_model.SPAWNER)
    fleet.begin(fleet.row(first))
    return first, next(one for one in labels if one != first)


def _says(fleet: Fleet, label: str, model: str = SONNET) -> None:
    fleet.reply(fleet.row(label), model, "Let me look.")


def _ends(fleet: Fleet, label: str, model: str = SONNET) -> None:
    agent = fleet.row(label)
    fleet.reply(agent, model)
    fleet.hook("stop", agent, last_assistant_message="Done.")


def _works_until_it_rests(fleet: Fleet, label: str) -> list[tuple[str, str]]:
    """What the agent is started on from here on. Whoever is started on its own Opus answers by
    it, and by Sonnet on any other model: their account has nothing else."""
    starts = []
    for _ in range(6):
        with store_session() as store:
            before = {row.id for row in store.live_fleet_agents()}
        if fleet.work():
            with store_session() as store:
                fresh = [row for row in store.live_fleet_agents() if row.id not in before]
            for row in fresh:
                on = row.launch_spec.model if row.launch_spec is not None else None
                effort = row.launch_spec.effort if row.launch_spec is not None else None
                starts += [(on or "", effort or "")] if row.label == label else []
                fleet.turn(row.label, OPUS if on == "opus" else SONNET)
        fleet.later(3600)
    return starts


def _tried_again(fleet: Fleet) -> None:
    line = next(row for row in fleet.look() if row.agent == CLAUDE)
    assert line.again, "the page offers it at that very moment"
    settings.try_one_model_again(CLAUDE, line.again[0][0])


def _ticked_anew(fleet: Fleet) -> None:
    fleet.untick()
    fleet.later()
    fleet.tick("fable", "high")
    fleet.later()


@pytest.mark.parametrize("press", [_tried_again, _ticked_anew])
@pytest.mark.parametrize("looks", [False, True])
def test_what_is_pressed_in_its_first_turn_leaves_it_its_way_back(
    fleet: Fleet, press: Callable[[Fleet], None], looks: bool
) -> None:
    label, other = _in_its_first_turn(fleet)
    _says(fleet, label)
    assert "cannot use Fable" in fleet.line()
    press(fleet)
    if looks:
        fleet_service.stop(fleet.project, other, force=True)
        assert fleet.work() == 0, "it is at work"
    _ends(fleet, label)
    starts = _works_until_it_rests(fleet, label)
    assert starts[-1] == ("opus", "low"), starts
    assert len(starts) <= 2, "once more onto the choice that was asked for anew, and once back"


def test_a_new_tick_before_its_first_words_leaves_it_its_way_back(fleet: Fleet) -> None:
    label, other = _in_its_first_turn(fleet)
    fleet_service.stop(fleet.project, other, force=True)
    _ticked_anew(fleet)
    assert fleet.work() == 0
    _ends(fleet, label)
    assert _works_until_it_rests(fleet, label)[-1] == ("opus", "low")


@pytest.mark.parametrize("said", [False, True])
def test_another_choice_and_a_restart_by_hand_in_its_first_turn(fleet: Fleet, said: bool) -> None:
    label, _ = _in_its_first_turn(fleet)
    if said:
        _says(fleet, label)
    fleet.tick("haiku", "medium")
    fleet_service.restart(fleet.project, label)
    assert fleet.launched() == ("haiku", "medium")
    fleet.later()
    fleet.turn(label, SONNET)
    assert _works_until_it_rests(fleet, label) == [("opus", "low")]


def test_unticked_and_restarted_by_hand_in_its_first_turn_it_is_on_its_own(fleet: Fleet) -> None:
    """No reply has said that it runs the choice that was taken away."""
    label, _ = _in_its_first_turn(fleet)
    fleet.untick()
    fleet_service.restart(fleet.project, label)
    assert fleet.launched() == ("opus", "low")


def test_one_whose_first_words_are_by_the_choice_keeps_it(fleet: Fleet) -> None:
    label, _ = _in_its_first_turn(fleet)
    _says(fleet, label, FABLE)
    fleet.untick()
    fleet_service.restart(fleet.project, label)
    assert fleet.launched() == ("fable", "high")
    fleet.turn(label, SONNET)
    assert _works_until_it_rests(fleet, label) == []


def test_a_restart_by_hand_onto_the_choice_can_be_taken_back(fleet: Fleet) -> None:
    """The start followed the page: nobody chose what its account runs in that model's place."""
    label = fleet.spawn(model="opus", effort="low").label
    fleet.turn(label, OPUS)
    fleet.tick("fable", "high")
    fleet_service.restart(fleet.project, label)
    assert fleet.launched() == ("fable", "high")
    fleet.later()
    fleet.turn(label, SONNET)
    assert _works_until_it_rests(fleet, label) == [("opus", "low")]
    assert "cannot use Fable" in fleet.line()


def test_one_that_no_launch_named_a_model_for_is_not_known_yet(fleet: Fleet) -> None:
    """Its start reports the account's default, which is no reply: it had no move, and its first
    reply says nothing of whether the account runs the choice."""
    label = fleet.spawn().label
    agent = fleet.row(label)
    fleet.hook("session-start", agent, source="startup", model=FABLE)
    fleet.tick("fable", "high")
    fleet.later()
    assert fleet.work() == 0
    with store_session() as store:
        assert one_model._agent(store, agent).moves == ()
    fleet.turn(label, SONNET)
    assert "cannot use" not in fleet.line()
    assert fleet.work() == 1 and fleet.launched() == ("fable", "high")


def test_one_that_only_happened_to_answer_by_the_choice_says_nothing_of_its_account(
    fleet: Fleet,
) -> None:
    """Nobody started it on the choice: what it answers by next is no refusal of that."""
    label = fleet.spawn().label
    fleet.turn(label, SONNET)
    fleet.tick("sonnet", None)
    fleet.later()
    assert fleet.work() == 0 and "1 agent runs Sonnet 5.6" in fleet.line()
    fleet.turn(label, HAIKU)
    assert "cannot use" not in fleet.line(), fleet.line()


@pytest.mark.parametrize("then", ["unticked", "another choice"])
def test_a_new_choice_of_what_answers_in_its_place_leaves_it_its_own(
    fleet: Fleet, then: str
) -> None:
    """It runs that already, so it stays, unticked too. But it was never started on it: its own
    is still what a restart, or a later choice that its account lacks, puts it back on."""
    label, other = _in_its_first_turn(fleet)
    fleet_service.stop(fleet.project, other, force=True)
    fleet.tick("sonnet", "high")
    fleet.later()
    _ends(fleet, label)
    assert _works_until_it_rests(fleet, label) == []
    if then == "unticked":
        fleet.untick()
        assert _works_until_it_rests(fleet, label) == []
        fleet_service.restart(fleet.project, label)
        assert fleet.launched() == ("opus", "low")
    else:
        fleet.tick("haiku", "high")
        fleet.later()
        assert _works_until_it_rests(fleet, label) == [("haiku", "high"), ("opus", "low")]


def test_cut_off_before_a_second_move_onto_what_its_account_lacks_it_goes_back(
    fleet: Fleet,
) -> None:
    """It ran on where the first move had put it, and nothing asked whether that had taken."""
    label = fleet.spawn(model="opus", effort="low").label
    fleet.turn(label, OPUS)
    fleet.tick("fable", "high")
    fleet_service.restart(fleet.project, label)
    _ticked_anew(fleet)
    fleet.turn(label, SONNET)

    def dies(*args: Any, **kwargs: Any) -> Any:
        raise Killed

    with fleet.monkeypatch.context() as patched:
        patched.setattr(fleet_service, "stop", dies)
        patched.setattr(fleet_service, "_unmark_handing_over", lambda session: None)
        with contextlib.suppress(Killed):
            fleet.work()
    fleet.later(3600)
    assert _works_until_it_rests(fleet, label)[-1:] == [("opus", "low")]


def test_a_refusal_for_the_moment_keeps_the_try_that_was_asked_for(fleet: Fleet) -> None:
    """The account's record went with it, and what the person had pressed was forgotten."""
    label, _ = _in_its_first_turn(fleet)
    _ends(fleet, label)
    assert fleet.work() == 1 and fleet.launched() == ("opus", "low")
    fleet.turn(label, OPUS)
    _tried_again(fleet)

    def refuses(*args: Any, after_mark: Callable[[], None], **kwargs: Any) -> Any:
        after_mark()
        raise fleet_service.BesideAQuit

    with fleet.monkeypatch.context() as patched:
        patched.setattr(fleet_service, "restart", refuses)
        assert fleet.work() == 0
    fleet.later(3600)
    assert fleet.work() == 1 and fleet.launched() == ("fable", "high")


def test_after_a_try_again_no_reply_from_before_it_judges_the_account(fleet: Fleet) -> None:
    """Its way back was refused, so it still runs on the choice when that is asked for anew."""
    label, other = _in_its_first_turn(fleet)
    _ends(fleet, label)

    def refuses(*args: Any, **kwargs: Any) -> Any:
        raise fleet_service.FleetError("its worktree is gone")

    def not_now(*args: Any, after_mark: Callable[[], None], **kwargs: Any) -> Any:
        after_mark()
        raise fleet_service.BesideAQuit

    with fleet.monkeypatch.context() as patched:
        patched.setattr(fleet_service, "restart", refuses)
        assert fleet.work() == 0
        fleet_service.stop(fleet.project, other, force=True)
        _tried_again(fleet)
        patched.setattr(fleet_service, "restart", not_now)
        assert fleet.work() == 0
    assert "cannot use" not in fleet.line(), fleet.line()
    fleet.later(3600)
    assert _works_until_it_rests(fleet, label) == [("fable", "high"), ("opus", "low")]


@pytest.mark.parametrize("until", ["a person starts it", "an hour has passed"])
def test_one_that_did_not_come_up_on_its_way_back_takes_no_other_down_with_it(
    fleet: Fleet, until: str
) -> None:
    """The start that failed was on its own model: it says nothing new of the chosen one, which
    was asked once more on the next agent there. That one goes back too, but not into the same
    wall."""
    label, other = _in_its_first_turn(fleet)
    fleet_service.restart(fleet.project, other)
    assert fleet.launched() == ("fable", "high")
    fleet.turn(other, SONNET)
    _ends(fleet, label)

    def no_room(*args: Any, **kwargs: Any) -> Any:
        raise fleet_service.FleetError("no room")

    with fleet.monkeypatch.context() as patched:
        patched.setattr(fleet_service, "_respawn", no_room)
        for _ in range(3):
            assert fleet.work() == 0
            fleet.later(60)
    with store_session() as store:
        [up] = store.live_fleet_agents()
        down = label if up.label == other else other
        assert one_model._agent(store, up).is_to_go_back
    assert (
        "cannot use Fable" in fleet.line() and f"{down} could not switch: no room" in fleet.line()
    )
    if until == "a person starts it":
        fleet_service.restart(fleet.project, down)
        assert fleet.launched() == ("opus", "low")
        assert fleet.work() == 1 and fleet.launched() == ("opus", "low")
    else:
        assert fleet.work() == 0
        fleet.later(3600)
        assert _works_until_it_rests(fleet, up.label) == [("opus", "low")]


def test_one_that_a_person_started_answers_for_the_first_that_did_not_come_up(
    fleet: Fleet,
) -> None:
    """The others wait for that one. But this one runs, and has said what the account runs."""
    labels = [fleet.spawn(model="opus", effort="low").label for _ in range(2)]
    for label in labels:
        fleet.turn(label, OPUS)
    fleet.tick("fable", "high")
    fleet.later()

    def no_room(*args: Any, **kwargs: Any) -> Any:
        raise fleet_service.FleetError("no room")

    with fleet.monkeypatch.context() as patched:
        patched.setattr(fleet_service, "_respawn", no_room)
        assert fleet.work() == 0
    with store_session() as store:
        [up] = store.live_fleet_agents()
    fleet_service.restart(fleet.project, up.label)
    assert fleet.launched() == ("fable", "high")
    fleet.turn(up.label, SONNET)
    assert "cannot use Fable" in fleet.line()
    fleet.later(3600)
    assert _works_until_it_rests(fleet, up.label) == [("opus", "low")]


def test_one_that_was_started_on_the_choice_has_nothing_to_go_back_to(fleet: Fleet) -> None:
    """Its account lacks it. Tried again, it was restarted on the choice, and then a second time,
    "back" onto the same."""
    fleet.tick("opus", "high")
    fleet.later()
    label = fleet.spawn().label
    fleet.turn(label, SONNET)
    assert fleet.work() == 0
    settings.try_one_model_again(CLAUDE, one_model.read_rows([CLAUDE])[0].again[0][0])
    assert fleet.work() == 1 and fleet.launched() == ("opus", "high")
    tried = fleet.turn(label, SONNET)
    assert fleet.work() == 0 and fleet.row(label).id == tried.id
    assert "cannot use Opus" in fleet.line() and "Sonnet 5.6" in fleet.line()


@pytest.mark.parametrize("by", ["a restart", "/model", "/model, and it is at work"])
def test_an_agent_that_a_person_put_on_another_model_says_nothing_of_its_account(
    fleet: Fleet, by: str
) -> None:
    """It was the first of its account on the choice, and had not said a word. By the model that
    its person then named for it, it answered for the account: one that lacks the choice counted
    as able to run it, and kept the next agent on what runs in its place; one that has it was
    said not to."""
    label, other = _in_its_first_turn(fleet)
    agent = fleet.row(label)
    fleet.hook("stop", agent, last_assistant_message="")
    if by == "a restart":
        agent = fleet_service.restart(fleet.project, label, model="sonnet", effort="low").started
    else:
        fleet.model_command(agent, "sonnet", "Sonnet 5.6")
    fleet.begin(agent)
    fleet.reply(agent, SONNET, "Let me look.")
    if by != "/model, and it is at work":
        fleet.hook("stop", agent, last_assistant_message="Done.")
        assert f"{label} keeps Sonnet 5.6: you chose it for that agent." in fleet.line()
    assert "cannot use Fable" not in fleet.line(), "nobody asked it that"
    fleet.later()
    assert fleet.work() == 1 and fleet.row(other).spawned_by == one_model.SPAWNER
    fleet.turn(other, SONNET)
    assert "cannot use Fable" in fleet.line(), "that one was asked"
    fleet.later()
    assert fleet.work() == 1 and fleet.launched() == ("opus", "low"), "back on its own"


@pytest.mark.parametrize("typed", ["/model", "/effort"])
def test_what_was_typed_in_its_window_before_a_new_tick_is_read_before_the_tick_counts(
    fleet: Fleet, typed: str
) -> None:
    """No turn had ended since, so rlx took it for one that runs the choice as it is. It stayed on
    what was typed, and what it answered by was held for its account's answer to the new tick."""
    fleet.tick("opus", "high")
    fleet.later()
    label = fleet.spawn().label
    agent = fleet.turn(label, OPUS)
    if typed == "/model":
        fleet.model_command(agent, "sonnet", "Sonnet 5.6")
    else:
        fleet.effort_command(agent, "low")
    fleet.later(60)
    fleet.untick()
    fleet.later()
    fleet.tick("opus", "high")
    fleet.later()
    assert fleet.work() == 0, "whatever was typed there holds it until its next turn has ended"
    fleet.turn(label, SONNET if typed == "/model" else OPUS)
    assert "cannot use Opus" not in fleet.line()
    fleet.later()
    assert fleet.work() == 1 and fleet.row(label).id != agent.id
    assert fleet.launched() == ("opus", "high"), "the tick is the later word"
    fleet.turn(label, OPUS)
    assert fleet.line() == "1 agent runs Opus 5.6 at high effort."
    fleet.later()
    assert fleet.work() == 0
