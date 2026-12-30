"""A put-back belongs to the move that rlx made (UM1): an agent that was switched onto a model its
account turns out not to run goes back, once, whatever became of the choice since. It never stays
on a model that nobody chose for it (``one_model._Agent.owed``)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import one_model, team
from tests import test_fleet_service as fleet_suite
from tests.one_model_fleet import FABLE, OPUS, SONNET, Fleet, fleet_of
from tests.test_fleet_service import FakeTmux, _events, _task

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


def _moved(fleet: Fleet) -> str:
    """An agent of the person's own Opus at low effort, switched to Fable, and in its first turn
    there."""
    label = fleet.spawn(model="opus", effort="low").label
    fleet.turn(label, OPUS)
    fleet.tick("fable", "high")
    fleet.later()
    assert fleet.work() == 1 and fleet.launched() == ("fable", "high")
    return label


def _on_the_stand_in(fleet: Fleet) -> str:
    """The same, and its account runs another model in Fable's place."""
    label = _moved(fleet)
    fleet.turn(label, SONNET)
    return label


def _kept(fleet: Fleet, label: str) -> one_model._Agent:
    with store_session() as store:
        return one_model._agent(store, fleet.row(label))


def _rests(fleet: Fleet, label: str) -> None:
    """Hours of looks move it no more."""
    before = fleet.row(label).id
    for _ in range(4):
        fleet.later(3600)
        one_model.switch_waiting()
        assert fleet.work() == 0
    assert fleet.row(label).id == before


# --- unticked ------------------------------------------------------------------------------------


@pytest.mark.parametrize("seconds", [0, 60])
def test_unticked_before_the_put_back_it_still_goes_back(fleet: Fleet, seconds: float) -> None:
    label = _on_the_stand_in(fleet)
    session, told = fleet.row(label).session_id, list[str]()
    fleet.untick()
    fleet.later(seconds)
    assert one_model.tick_due() and one_model.switch_waiting(), "a tick finds it"
    restart = fleet_service.restart

    def reads(*args: Any, first_line: str, **kwargs: Any) -> Any:
        told.append(first_line)
        return restart(*args, first_line=first_line, **kwargs)

    fleet.monkeypatch.setattr(fleet_service, "restart", reads)
    assert fleet.work() == 1 and fleet.launched() == ("opus", "low")
    assert fleet.row(label).session_id == session
    assert told == [
        f"You are {label}, restarted with your session on Opus 5.6 again: your account cannot use "
        "Fable (latest) at high effort, the one model that was chosen for every agent. Nothing "
        "else has changed: carry on with what you had open, and if nothing was, stop here."
    ]
    fleet.turn(label, OPUS)
    assert fleet.workers == []
    _rests(fleet, label)


def test_unticked_during_its_first_turn_it_goes_back_as_that_ends(fleet: Fleet) -> None:
    """Its reply comes with the choice off: nobody waited for it any more."""
    label = _moved(fleet)
    fleet.untick()
    fleet.later()
    assert fleet.work() == 0, "nothing has said yet that its account runs another"
    fleet.turn(label, SONNET)
    assert fleet.workers, "its turn's end starts the worker"
    assert fleet.work() == 1 and fleet.launched() == ("opus", "low")
    _rests(fleet, label)


def test_unticked_one_that_failed_for_its_model_goes_back(fleet: Fleet) -> None:
    label = _moved(fleet)
    fleet.untick()
    agent = fleet.row(label)
    fleet.begin(agent)
    error = "There's an issue with the selected model (fable). It may not exist."
    fleet.hook("stop-failure", agent, error="model_not_found", last_assistant_message=error)
    assert fleet.workers
    assert fleet.work() == 1 and fleet.launched() == ("opus", "low")


def test_unticked_one_that_runs_the_model_stays_on_it(fleet: Fleet) -> None:
    """Also where a later turn is answered by another, for an hour of limits, say."""
    label = _moved(fleet)
    fleet.turn(label, FABLE)
    fleet.untick()
    fleet.later()
    _rests(fleet, label)
    fleet.turn(label, SONNET)
    assert fleet.workers == []
    _rests(fleet, label)
    fleet_service.restart(fleet.project, label)
    assert _kept(fleet, label).was is None
    fleet.turn(label, SONNET)
    _rests(fleet, label)


def test_a_restart_by_hand_after_unticking_takes_it_back_too(fleet: Fleet) -> None:
    label = _on_the_stand_in(fleet)
    fleet.untick()
    fleet_service.restart(fleet.project, label)
    assert fleet.launched() == ("opus", "low")
    fleet.turn(label, OPUS)
    _rests(fleet, label)


def _by_a_restart(fleet: Fleet, label: str) -> None:
    fleet_service.restart(fleet.project, label, model="haiku")


def _in_its_window(fleet: Fleet, label: str) -> None:
    fleet.later(30)
    fleet.model_command(fleet.row(label), "haiku", "Haiku 5.5")


@pytest.mark.parametrize("names", [_by_a_restart, _in_its_window])
def test_a_model_named_for_it_since_is_what_it_keeps(
    fleet: Fleet, names: Callable[[Fleet, str], None]
) -> None:
    label = _on_the_stand_in(fleet)
    fleet.untick()
    names(fleet, label)
    fleet.turn(label, HAIKU)
    assert _kept(fleet, label).owed is None
    _rests(fleet, label)


def test_it_is_not_taken_back_at_a_bad_moment(fleet: Fleet) -> None:
    label = _moved(fleet)
    fleet.untick()
    fleet.turn(label, SONNET, "Shall I delete the branch?")
    assert fleet.work() == 0
    fleet.turn(label, SONNET, "Deleted.")
    assert fleet.work() == 1 and fleet.launched() == ("opus", "low")


def test_a_put_back_that_is_cut_off_is_finished_with_the_choice_off(fleet: Fleet) -> None:
    label = _on_the_stand_in(fleet)
    fleet.untick()

    class Killed(BaseException):
        pass

    def dies(*args: Any, **kwargs: Any) -> Any:
        raise Killed

    with fleet.monkeypatch.context() as patched:
        patched.setattr(fleet_service, "_respawn", dies)
        patched.setattr(fleet_service, "_unmark_handing_over", lambda session: None)
        with pytest.raises(Killed):
            fleet.work()
    fleet.work()
    assert fleet.launched() == ("opus", "low")
    fleet.turn(label, OPUS)
    _rests(fleet, label)


# --- another choice ------------------------------------------------------------------------------


def test_another_choice_takes_it_there_in_place_of_back(fleet: Fleet) -> None:
    label = _on_the_stand_in(fleet)
    windows = len(fleet.tmux.spawned)
    fleet.tick("haiku", "medium")
    assert fleet.work() == 0, "a click can still be undone"
    fleet.later()
    assert fleet.work() == 1 and fleet.launched() == ("haiku", "medium")
    assert len(fleet.tmux.spawned) == windows + 1, "one restart, not two"
    fleet.turn(label, HAIKU)
    assert fleet.work() == 0 and "1 agent runs Haiku 5.5" in fleet.line()


def test_where_its_account_lacks_that_one_too_it_goes_back_to_its_own(fleet: Fleet) -> None:
    """Never to the model of the first choice, which it did not run either."""
    label = _on_the_stand_in(fleet)
    fleet.tick("haiku", "medium")
    fleet.later()
    assert fleet.work() == 1
    fleet.turn(label, SONNET)
    assert fleet.work() == 1 and fleet.launched() == ("opus", "low")
    fleet.turn(label, OPUS)
    _rests(fleet, label)


def test_a_restart_by_hand_onto_another_choice_keeps_what_it_goes_back_to(fleet: Fleet) -> None:
    label = _on_the_stand_in(fleet)
    fleet.tick("haiku", "medium")
    fleet_service.restart(fleet.project, label)
    assert fleet.launched() == ("haiku", "medium")
    fleet.later()
    fleet.turn(label, SONNET)
    assert fleet.work() == 1 and fleet.launched() == ("opus", "low")


def test_it_goes_back_where_another_agent_says_that_the_account_lacks_the_new_choice(
    fleet: Fleet,
) -> None:
    label = _on_the_stand_in(fleet)
    fleet.begin(fleet.row(label))  # busy as the choice changes
    fleet.tick("haiku", "medium")
    fleet.later()
    first = fleet.spawn().label
    fleet.turn(first, SONNET)
    assert "cannot use Haiku" in fleet.line()
    fleet.reply(fleet.row(label), SONNET)
    fleet.hook("stop", fleet.row(label), last_assistant_message="Done.")
    assert fleet.work() == 1 and fleet.launched() == ("opus", "low")
    _rests(fleet, label)


def test_a_new_choice_of_what_it_runs_leaves_it_there(fleet: Fleet) -> None:
    """The model that nobody had chosen is chosen now."""
    label = _on_the_stand_in(fleet)
    fleet.tick("sonnet", "high")
    fleet.later()
    before = fleet.row(label)
    assert fleet.work() in (0, 1)
    fleet.turn(label, SONNET)
    assert fleet.work() == 0 and "1 agent runs Sonnet 5.6" in fleet.line()
    assert fleet.row(label).session_id == before.session_id
    fleet.untick()
    _rests(fleet, label)


# --- a move that never was -----------------------------------------------------------------------


def _refused(fleet: Fleet) -> None:
    def refuses(*args: Any, after_mark: Callable[[], None], **kwargs: Any) -> Any:
        after_mark()
        raise fleet_service.FleetError("no room")

    with fleet.monkeypatch.context() as patched:
        patched.setattr(fleet_service, "restart", refuses)
        assert fleet.work() == 0


def test_an_agent_whose_switch_was_refused_has_nothing_to_go_back_to(fleet: Fleet) -> None:
    """It never left what a person started it on, though its account runs another in its place."""
    label = fleet.spawn(model="fable", effort="low").label
    fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    _refused(fleet)
    assert "could not switch: no room" in fleet.line()
    fleet.turn(label, SONNET)
    fleet.untick()
    _rests(fleet, label)


def test_a_refused_move_to_another_choice_leaves_it_to_go_back(fleet: Fleet) -> None:
    label = _on_the_stand_in(fleet)
    fleet.tick("haiku", "medium")
    fleet.later()
    _refused(fleet)
    assert fleet.work() == 1 and fleet.launched() == ("opus", "low")
    _rests(fleet, label)


def test_an_agent_goes_back_once(fleet: Fleet) -> None:
    """A put-back that is refused is not tried for ever, with the choice off either."""
    label = _on_the_stand_in(fleet)
    fleet.untick()
    _refused(fleet)
    before: FleetAgent = fleet.row(label)
    _rests(fleet, label)
    assert fleet.row(label).id == before.id


def _notes(fleet: Fleet, said: str) -> list[str]:
    return [note for note in _events(fleet.project, "note") if said in note]


@pytest.mark.parametrize("ticked", [True, False])
def test_a_way_back_that_is_refused_before_the_stop_is_had(
    fleet: Fleet, claude_on_path: Path, ticked: bool
) -> None:
    """It was asked for again at each look, with a note to the board each time (review of
    #1068). The agent's program is gone: that refusal comes before anything is stopped."""
    label = _on_the_stand_in(fleet)
    if not ticked:
        fleet.untick()
    before = fleet.row(label).id
    with fleet.monkeypatch.context() as patched:
        patched.setenv("PATH", str(claude_on_path.parent / "none"))
        for _ in range(8):
            assert fleet.work() == 0
            fleet.later(15)
            one_model.switch_waiting()
    assert fleet.row(label).id == before
    [note] = _notes(fleet, f"{label}: not put back on ")
    assert "opus" in note.lower()
    line = fleet.line()
    assert f"{label} stays on Sonnet 5.6, as it could not be put back on Opus 5.6: " in line, line
    _rests(fleet, label)
    assert len(_notes(fleet, "not put back on")) == 1


def test_one_that_could_not_go_back_does_so_by_a_persons_restart(fleet: Fleet) -> None:
    label = _on_the_stand_in(fleet)
    _refused(fleet)
    assert "could not be put back on Opus 5.6: no room." in fleet.line()
    fleet_service.restart(fleet.project, label)
    assert fleet.launched() == ("opus", "low")
    fleet.turn(label, OPUS)
    _rests(fleet, label)
    assert "could not be put back" not in fleet.line()


def test_one_that_could_not_go_back_is_moved_on_by_another_choice(fleet: Fleet) -> None:
    """With the way back it had until then, should this one not take either."""
    label = _on_the_stand_in(fleet)
    _refused(fleet)
    fleet.tick("haiku", "medium")
    fleet.later()
    assert fleet.work() == 1 and fleet.launched() == ("haiku", "medium")
    fleet.turn(label, SONNET)
    assert fleet.work() == 1 and fleet.launched() == ("opus", "low")


def test_the_page_counts_the_others_beside_the_one_that_could_not_go_back(fleet: Fleet) -> None:
    others = [fleet.spawn(model="opus", effort="low").label for _ in range(2)]
    label = _on_the_stand_in(fleet)
    _refused(fleet)
    for other in others:
        fleet.turn(other, OPUS)
    assert fleet.line() == (
        "plain claude cannot use Fable: its 2 agents stay on Opus 5.6. "
        f"{label} stays on Sonnet 5.6, as it could not be put back on Opus 5.6: no room."
    )


# --- an agent whose own task is closed -----------------------------------------------------------


@pytest.mark.parametrize("closed", ["done", "dropped"])
def test_one_that_works_on_after_its_own_task_is_switched_too(fleet: Fleet, closed: Any) -> None:
    """A start for a closed task is refused, so it could never be moved, nor put back."""
    own, other = (_task(fleet.project, title) for title in ("its own", "the next one"))
    label = fleet.spawn(model="opus", effort="low", task_id=own.id).label
    agent = fleet.turn(label, OPUS)
    with store_session() as store:
        store.set_task_status(own.id, closed)
    team.claim_task(other.id, session_ref=agent.session_id)
    fleet.tick("fable", "high")
    fleet.later()
    assert fleet.work() == 1 and fleet.launched() == ("fable", "high")
    now = fleet.row(label)
    assert (now.session_id, now.task_id) == (agent.session_id, None)
    fleet.turn(label, SONNET)
    assert fleet.work() == 1 and fleet.launched() == ("opus", "low")
    with store_session() as store:
        held = store.get_task(other.id)
    assert held is not None and (held.status, held.claimed_by) == ("doing", agent.session_id)
    assert _notes(fleet, "not switched") == _notes(fleet, "not put back") == []
