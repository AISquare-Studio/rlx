"""A switch to the one model for every agent (UM1) that cannot be made now, or is cut off
halfway: an agent that waits for its person costs next to nothing, a refusal that passes is no
failure, and an agent that was stopped is brought back or said to be stopped, whatever killed the
worker (``services.one_model``)."""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import one_model, quit_choices, revive
from tests import test_fleet_service as fleet_suite
from tests.one_model_fleet import OPUS, SONNET, Fleet, fleet_of
from tests.test_fleet_service import FakeTmux, _events

tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project

no_shared_lock = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows has no shared lock, nor any agent rlx runs"
)


@pytest.fixture
def fleet(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> Fleet:
    return fleet_of(tmux, project, monkeypatch)


def _due(fleet: Fleet) -> FleetAgent:
    """An agent that waits, and would be switched now."""
    label = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    return fleet.row(label)


class Killed(BaseException):
    """The worker's process ends here: what is not written by now never is."""


def _killed_in(fleet: Fleet, name: str) -> None:
    """The worker is killed as it calls ``fleet``'s ``name``, its hand-over's mark left as a
    kill leaves it."""

    def dies(*args: Any, **kwargs: Any) -> Any:
        raise Killed

    with fleet.monkeypatch.context() as patched:
        patched.setattr(fleet_service, name, dies)
        patched.setattr(fleet_service, "_unmark_handing_over", lambda session: None)
        with pytest.raises(Killed):
            fleet.work()


def _live(fleet: Fleet) -> list[FleetAgent]:
    with store_session() as store:
        return [row for row in store.live_fleet_agents() if row.project_id == fleet.project.id]


def _left() -> one_model._Switching | None:
    with store_session() as store:
        return one_model._switching(store)


def _tick(fleet: Fleet) -> int:
    """One look of a process that ticks, and the worker where it starts one."""
    return fleet.work() if one_model.switch_waiting() else 0


# --- cut off halfway -----------------------------------------------------------------------------


def _by_the_next_worker(fleet: Fleet) -> None:
    fleet.work()


def _by_the_next_start_of_rlx(fleet: Fleet) -> None:
    """A process that was not there before looks at once."""
    assert one_model.tick_due() and one_model.switch_waiting()
    assert fleet.workers
    fleet.work()


@pytest.mark.parametrize("found", [_by_the_next_worker, _by_the_next_start_of_rlx])
def test_an_agent_stopped_by_a_worker_that_was_killed_is_brought_back(
    fleet: Fleet, found: Callable[[Fleet], None]
) -> None:
    agent = _due(fleet)
    _killed_in(fleet, "_respawn")
    assert _live(fleet) == [] and _left() is not None
    found(fleet)
    back = fleet.row(agent.label)
    assert back.session_id == agent.session_id, "with its conversation"
    assert fleet.launched() == ("opus", "high") and _left() is None
    fleet.turn(agent.label, OPUS)
    assert fleet.work() == 0 and fleet.line() == "1 agent runs Opus 5.6 at high effort."
    assert _events(fleet.project, "agent_exited") == []


def test_it_is_brought_back_with_the_choice_unticked_since(fleet: Fleet) -> None:
    """On what it had: unticking says nothing of an agent that rlx itself stopped."""
    agent = _due(fleet)
    _killed_in(fleet, "_respawn")
    fleet.untick()
    fleet.later()
    assert one_model.tick_due() and one_model.switch_waiting()
    fleet.work()
    assert fleet.row(agent.label).session_id == agent.session_id
    assert "sonnet" in (fleet.launched()[0] or "") and fleet.launched()[1] == "low"
    assert _left() is None and one_model.switch_waiting() is False


def test_one_that_will_not_start_is_said_to_be_stopped(fleet: Fleet) -> None:
    """NEEDS YOU shows an exit whose replacement did not start; it is not tried for ever."""
    agent = _due(fleet)
    _killed_in(fleet, "_respawn")
    tries: list[str] = []

    def refuses(project: ProjectInfo, label: str, **kwargs: Any) -> Any:
        tries.append(label)
        raise fleet_service.FleetError("no room")

    fleet.monkeypatch.setattr(fleet_service, "restart", refuses)
    for _ in range(6):
        fleet.work()
    assert tries == [agent.label] * one_model.CUT_OFF_TRIES
    [said] = _events(fleet.project, "agent_exited")
    assert agent.label in said and fleet_service.HANDOVER_FAILED in said
    assert _left() is None and one_model.switch_waiting() is False
    assert fleet.line() == (
        f"{agent.label} could not switch: rlx was cut off while it was switching it, and it was "
        "not started again."
    )


def test_a_worker_killed_before_the_stop_costs_the_agent_nothing(fleet: Fleet) -> None:
    agent = _due(fleet)
    _killed_in(fleet, "stop")
    assert fleet.session(agent.label).state == "switching" and _left() is not None
    assert fleet.work() == 0 and _left() is not None, "it may be on its way out"
    fleet.later(61)
    assert fleet.work() == 0 and _left() is None
    assert fleet.row(agent.label).id == agent.id
    assert fleet.session(agent.label).state == "waiting"
    assert "could not switch: rlx was cut off while it was switching it." in fleet.line()


def test_a_worker_killed_after_the_start_leaves_nothing_undone(fleet: Fleet) -> None:
    agent = _due(fleet)

    def dies(*args: Any) -> None:
        raise Killed

    with fleet.monkeypatch.context() as patched:
        patched.setattr(one_model, "_is_back", dies)
        with pytest.raises(Killed):
            fleet.work()
    back = fleet.row(agent.label)
    assert back.id != agent.id and _left() is not None
    fleet.work()
    assert fleet.row(agent.label).id == back.id and _left() is None
    fleet.turn(agent.label, OPUS)
    assert fleet.line() == "1 agent runs Opus 5.6 at high effort.", "its account's trial is over"


def test_one_a_person_started_again_since_is_left_as_it_is(fleet: Fleet) -> None:
    agent = _due(fleet)
    _killed_in(fleet, "_respawn")
    started = fleet_service.restart(fleet.project, agent.label).started
    fleet.work()
    assert fleet.row(agent.label).id == started.id and _left() is None


# --- a quit of rlx -------------------------------------------------------------------------------


@no_shared_lock
def test_no_agent_is_switched_while_rlx_stops_or_brings_back_its_agents(fleet: Fleet) -> None:
    agent = _due(fleet)
    with quit_choices._one_at_a_time():
        assert fleet.work() == 0
    assert fleet.row(agent.label).id == agent.id
    assert "could not switch" not in fleet.line()
    fleet.later(31)
    assert fleet.work() == 1


@no_shared_lock
def test_a_quit_waits_for_the_agent_that_is_being_switched(fleet: Fleet) -> None:
    """Begun between the stop and the start, a quit would miss the agent, which then came up
    after it. Nor is the person told to try again for something they never asked for."""
    agent = _due(fleet)
    respawn, asked = fleet_service._respawn, threading.Event()
    seen: list[str] = []
    monkeypatch = fleet.monkeypatch
    monkeypatch.setattr(quit_choices, "_ASK_AGAIN", 0.01)
    sleep = quit_choices._sleep

    def asks_again(seconds: float) -> None:
        asked.set()
        sleep(seconds)

    monkeypatch.setattr(quit_choices, "_sleep", asks_again)

    def quit_rlx() -> None:
        with quit_choices._one_at_a_time():
            seen.extend(row.label for row in _live(fleet))

    person = threading.Thread(target=quit_rlx)

    def pressed_now(*args: Any, **kwargs: Any) -> Any:
        assert _live(fleet) == [], "it is stopped, and not started yet"
        person.start()
        assert asked.wait(20), "the quit waits"
        return respawn(*args, **kwargs)

    monkeypatch.setattr(fleet_service, "_respawn", pressed_now)
    assert fleet.work() == 1
    person.join(20)
    assert seen == [agent.label] and fleet.launched() == ("opus", "high")


@no_shared_lock
def test_a_quit_beside_another_quit_is_still_refused_at_once(fleet: Fleet) -> None:
    _due(fleet)
    with quit_choices._one_at_a_time():
        assert one_model.under_way() is False
        with pytest.raises(quit_choices.AlreadyWorking):
            quit_choices.stop_agents()


def test_an_agent_a_cut_off_switch_left_comes_back_with_the_rest_after_a_quit(
    fleet: Fleet,
) -> None:
    """Not on its own a moment after the person stopped every agent."""
    agent = _due(fleet)
    _killed_in(fleet, "_respawn")
    result = quit_choices.Stopped()
    quit_choices._list_one_a_switch_left(result)
    assert [kept.label for kept in quit_choices.waiting()] == [agent.label]
    assert _left() is None and one_model.switch_waiting() is False
    brought = quit_choices.bring_back_waiting()
    assert brought is not None and brought.failed == []
    assert fleet.row(agent.label).session_id == agent.session_id


def test_after_a_shutdown_it_is_said_and_not_started(fleet: Fleet) -> None:
    agent = _due(fleet)
    _killed_in(fleet, "_respawn")
    fleet.monkeypatch.setattr(revive, "held_since", lambda at: True)
    fleet.work()
    assert _live(fleet) == [] and _left() is None
    [said] = _events(fleet.project, "agent_exited")
    assert agent.label in said and fleet_service.HANDOVER_FAILED in said


def test_a_hold_taken_since_is_told_from_an_older_one(fleet: Fleet) -> None:
    before = datetime.now().astimezone()
    assert revive.held_since(before) is False, "no hold was ever taken"
    revive.hold_revives("a shutdown", seconds=60)
    assert revive.held_since(before) and revive.going_down() is not None
    assert not revive.held_since(before + timedelta(hours=1))


# --- what an agent that waits costs --------------------------------------------------------------


def test_an_agent_that_waits_all_night_for_its_person_costs_next_to_nothing(fleet: Fleet) -> None:
    """Its question is not on the board, so a worker has to look: at first soon, then once in
    half an hour, where each tick started one."""
    agent = _due(fleet)
    fleet.turn(agent.label, SONNET, "Shall I delete the branch?")
    looks: list[float] = []
    for minute in range(8 * 60):
        if one_model.switch_waiting():
            looks.append(minute)
            assert fleet.work() == 0
        fleet.later(60)
    assert 4 <= len(looks) <= 24, looks
    assert looks[1] <= 2 and looks[-1] - looks[-2] >= 29
    assert fleet.row(agent.label).id == agent.id


def test_the_end_of_its_next_turn_asks_again_at_once(fleet: Fleet) -> None:
    agent = _due(fleet)
    fleet.turn(agent.label, SONNET, "Shall I delete the branch?")
    for _ in range(4):
        assert _tick(fleet) == 0
        fleet.later(3600)
    assert _tick(fleet) == 0 and one_model.switch_waiting() is False
    fleet.workers.clear()
    fleet.turn(agent.label, SONNET, "Deleted.")
    assert fleet.workers and fleet.work() == 1


def test_a_new_choice_asks_again_at_once(fleet: Fleet) -> None:
    agent = _due(fleet)
    fleet.turn(agent.label, SONNET, "Shall I delete the branch?")
    for _ in range(4):
        _tick(fleet)
        fleet.later(3600)
    _tick(fleet)
    assert one_model.switch_waiting() is False
    fleet.tick("fable", "high")
    fleet.later()
    assert one_model.switch_waiting() is True


def test_an_agent_put_off_does_not_hold_up_the_others(fleet: Fleet) -> None:
    waits = _due(fleet)
    fleet.turn(waits.label, SONNET, "Shall I delete the branch?")
    other = fleet.spawn(model="sonnet", effort="low", spawned_by="agent").label
    fleet.untick()
    fleet.later()
    third = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(third, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    before = fleet.row(third).id
    assert _tick(fleet) == 1 and fleet.row(third).id != before
    assert fleet.row(waits.label).id == waits.id and other


# --- a refusal that passes by itself -------------------------------------------------------------


@pytest.mark.parametrize("refusal", fleet_service.PASSES_BY_ITSELF)
def test_a_refusal_that_passes_is_no_failure(
    fleet: Fleet, refusal: type[fleet_service.FleetError]
) -> None:
    """Another hand-over under way, tmux that does not answer, a draft in the box, a quit."""
    agent = _due(fleet)
    said = refusal() if refusal is fleet_service.BesideAQuit else refusal("not now")

    def refuses(*args: Any, **kwargs: Any) -> Any:
        kwargs["after_mark"]()
        raise said

    with fleet.monkeypatch.context() as patched:
        patched.setattr(fleet_service, "restart", refuses)
        assert fleet.work() == 0
    assert _left() is None
    assert fleet.line() == "1 agent switches when its turn ends."
    assert not [text for text in _events(fleet.project, "note") if "not switched" in text]
    assert one_model.switch_waiting() is False, "nor is it asked again each tick"
    fleet.later(31)
    assert one_model.switch_waiting() and fleet.work() == 1
    assert fleet.row(agent.label).id != agent.id


def test_a_hand_over_under_way_is_such_a_refusal(fleet: Fleet) -> None:
    agent = _due(fleet)
    session = fleet.session(agent.label)
    fleet_service._mark_handing_over(fleet.project, agent, session, "switch", agent.label)
    with pytest.raises(fleet_service.BeingHandedOver):
        fleet_service.restart(fleet.project, agent.label)
