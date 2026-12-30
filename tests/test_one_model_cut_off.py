"""A switch to the one model for every agent (UM1) that cannot be made now, or is cut off
halfway: an agent that waits for its person costs next to nothing, a refusal that passes is no
failure, and an agent that was stopped is brought back or said to be stopped, whatever killed the
worker (``services.one_model``)."""

from __future__ import annotations

import contextlib
import sys
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.cli.ui.views.fleet_bulk import picked_plan
from aisquare.core import launch_seal
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, FleetAgentStatus, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import one_model, quit_choices, revive, team
from tests import test_fleet_service as fleet_suite
from tests.captain_screens import INPUT_BOX, MARK
from tests.one_model_fleet import OPUS, SONNET, Fleet, fleet_of
from tests.test_fleet_service import FakeTmux, _events, _task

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


def _box_with(text: str) -> list[str]:
    """Claude Code's screen with ``text`` in its input box."""
    return [INPUT_BOX[0], f"{MARK} {text}", *INPUT_BOX[2:]]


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


def test_brought_back_while_another_choice_can_be_undone_it_is_as_it_was_started(
    fleet: Fleet,
) -> None:
    """It names no model, and came back with the one named that its home had started it on."""
    agent = fleet.spawn()
    fleet.turn(agent.label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    _killed_in(fleet, "_respawn")
    fleet.tick("fable", "high")
    fleet.work()
    assert fleet.launched() == (None, None) and _left() is None
    fleet.turn(agent.label, SONNET)
    fleet.later()
    assert fleet.work() == 1 and fleet.launched() == ("fable", "high")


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


def test_it_is_told_that_rlx_was_cut_off_and_to_stop_if_nothing_was_open(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Told to go on where it left off, one that had finished looked for work (review of #1068)."""
    agent = _due(fleet)
    _killed_in(fleet, "_respawn")
    told: list[str | None] = []
    restart = fleet_service.restart

    def reads(*args: Any, **kwargs: Any) -> Any:
        told.append(kwargs.get("first_line"))
        return restart(*args, **kwargs)

    monkeypatch.setattr(fleet_service, "restart", reads)
    fleet.work()
    [line] = told
    assert line is not None and "\n" not in line
    assert line.startswith(f"You are {agent.label}, restarted with your session: rlx was cut off ")
    assert line.endswith("carry on with what you had open, and if nothing was, stop here.")


def _found_after(row: FleetAgent, age: timedelta) -> None:
    """The switch that was cut off, and the end of its agent, as if ``age`` ago."""
    left = _left()
    assert left is not None
    with store_session() as store:
        one_model._note_switching(store, replace(left, at=left.at - age))
        assert row.ended_at is None
        ended = store.get_fleet_agent(row.id)
        assert ended is not None and ended.ended_at is not None
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE fleet_agent SET ended_at = ? WHERE id = ?",
            ((ended.ended_at - age).isoformat(), row.id),
        )
        store._conn.commit()  # type: ignore[attr-defined]


def test_one_found_within_a_day_is_brought_back(fleet: Fleet) -> None:
    """The computer was off for a night."""
    agent = _due(fleet)
    _killed_in(fleet, "_respawn")
    _found_after(agent, timedelta(hours=23))
    fleet.work()
    assert fleet.row(agent.label).session_id == agent.session_id and _left() is None


def test_one_found_after_more_than_a_day_is_said_to_be_stopped(fleet: Fleet) -> None:
    """Nobody waits for it any more, or somebody does its work: a person says. It is under NEEDS
    YOU, which shows what ended within the hour, with the Restart that is offered there."""
    agent = _due(fleet)
    _killed_in(fleet, "_respawn")
    _found_after(agent, timedelta(hours=25))
    fleet.work()
    assert _live(fleet) == [] and _left() is None
    [said] = _events(fleet.project, "agent_exited")
    assert agent.label in said and fleet_service.HANDOVER_FAILED in said
    needs = [one.agent.id for one in fleet_service.list_agents(fleet.project) if one.not_restarted]
    assert needs == [agent.id]
    assert "it was not started again" in fleet.line()
    fleet_service.restart(fleet.project, agent.label)
    assert fleet.row(agent.label).session_id == agent.session_id


@pytest.mark.parametrize("how", ["it has finished", "its manager wraps up"])
def test_one_that_was_to_end_for_good_is_not_brought_back(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    agent = _due(fleet)
    _killed_in(fleet, "_respawn")
    monkeypatch.setattr(one_model, "_ends", lambda store, row, session: how)
    fleet.work()
    assert _live(fleet) == [] and _left() is None
    assert fleet.line().endswith(f"it was not started again: {how}.")
    assert agent.label in fleet.line()


# --- paused meanwhile ----------------------------------------------------------------------------


def _paused(row: FleetAgent) -> bool:
    with store_session() as store:
        now = store.get_fleet_agent(row.id)
    return now is not None and now.paused_at is not None and now.ended_at is not None


def _resumes(fleet: Fleet, agent: FleetAgent) -> None:
    """*Resume agents* brings it back, with its conversation, on the choice."""
    fleet_service.resume(fleet.project)
    report = fleet_service.bulk("resume")
    assert [receipt.agent.label for receipt in report.receipts] == [agent.label]
    assert fleet.row(agent.label).session_id == agent.session_id
    assert fleet.launched() == ("opus", "high")
    fleet.turn(agent.label, OPUS)
    assert fleet.work() == 0 and fleet.line() == "1 agent runs Opus 5.6 at high effort."


def test_a_project_paused_during_a_switch_pauses_its_agent_with_the_others(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between its stop and its start: it came up in a paused project."""
    agent = _due(fleet)
    respawn = fleet_service._respawn

    def paused_now(*args: Any, **kwargs: Any) -> Any:
        fleet_service.pause(fleet.project)
        return respawn(*args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(fleet_service, "_respawn", paused_now)
        assert fleet.work() == 0
    assert _live(fleet) == [] and _paused(agent) and _left() is None
    assert "could not switch" not in fleet.line()
    assert _events(fleet.project, "agent_exited") == []
    assert fleet.work() == 0
    _resumes(fleet, agent)


def test_a_project_paused_since_a_switch_was_cut_off_has_its_agent_among_the_paused(
    fleet: Fleet,
) -> None:
    agent = _due(fleet)
    _killed_in(fleet, "_respawn")
    fleet_service.pause(fleet.project)
    fleet.work()
    assert _live(fleet) == [] and _paused(agent) and _left() is None
    _resumes(fleet, agent)


# --- a stop, a pause or a restart of every agent -------------------------------------------------


@contextlib.contextmanager
def _pressed(fleet: Fleet, during: str, press: Callable[[], None]) -> Iterator[None]:
    """``press`` is a person's, on a thread of its own, as the switch calls ``fleet``'s
    ``during``; the switch goes on once what was pressed waits for it."""
    waits, shared = threading.Event(), one_model._alone
    person = threading.Thread(target=press)
    called = getattr(fleet_service, during)

    @contextlib.contextmanager
    def alone(**how: Any) -> Iterator[bool]:
        if how.get("wait_s"):
            waits.set()
        with shared(**how) as free:
            yield free

    def pressed_now(*args: Any, **kwargs: Any) -> Any:
        if not person.ident:
            person.start()
            assert waits.wait(20), "it waits for the switch"
        return called(*args, **kwargs)

    with fleet.monkeypatch.context() as patched:
        patched.setattr(one_model, "_alone", alone)
        patched.setattr(fleet_service, during, pressed_now)
        yield
        person.join(60)
    assert not person.is_alive()


ALL_OF_THEM: tuple[fleet_service.BulkAction, ...] = ("stop", "pause", "restart")


@no_shared_lock
@pytest.mark.parametrize("during", ["_stop_row", "_respawn"])
@pytest.mark.parametrize("action", ALL_OF_THEM)
def test_what_is_done_to_every_agent_waits_for_the_one_that_is_being_switched(
    fleet: Fleet, action: fleet_service.BulkAction, during: str
) -> None:
    """*Stop all* found no agent between its stop and its start, and it came up after that. As
    the switch stopped it, rlx's own ``/exit`` was read as its person's unsent text."""
    fleet.tmux.box_at_once = True  # a stop types /exit there
    agent, reports = _due(fleet), list[fleet_service.BulkReport]()
    with _pressed(fleet, during, lambda: reports.append(fleet_service.bulk(action))):
        assert fleet.work() == 1
    [report] = reports
    [receipt] = report.receipts
    assert (receipt.agent.label, receipt.outcome, receipt.why) == (agent.label, "done", None)
    assert len(_live(fleet)) == (1 if action == "restart" else 0)
    if action == "restart":
        assert fleet.launched() == ("opus", "high")
    if action == "pause":
        with store_session() as store:
            [head] = store.fleet_label_heads()
        assert head.paused_at is not None and head.label == agent.label


def _ends_as(fleet: Fleet, action: fleet_service.BulkAction, plan: fleet_service.BulkPlan) -> None:
    """``action`` on the ``plan`` its person confirmed is of the agent that rlx switched since."""
    label = plan.targets[0].agent.label
    now = fleet.row(label)
    [receipt] = fleet_service.bulk(action, shown=plan).receipts
    if action == "restart":
        assert (receipt.outcome, receipt.why) == ("skipped", fleet_service.JUST_SWITCHED)
        assert fleet.row(label).id == now.id, "that was its restart"
        return
    assert (receipt.agent.id, receipt.outcome) == (now.id, "done")
    assert _live(fleet) == [] and _paused(now) == (action == "pause")


@pytest.mark.parametrize("action", ALL_OF_THEM)
def test_a_list_confirmed_after_a_switch_is_of_the_agent_that_was_shown(
    fleet: Fleet, action: fleet_service.BulkAction
) -> None:
    """*Stop all* said "already exited" of it, and it ran on: its row is another since."""
    fleet.tmux.box_at_once = True
    _due(fleet)
    plan = fleet_service.bulk_plan(action)
    assert fleet.work() == 1
    _ends_as(fleet, action, plan)


@no_shared_lock
@pytest.mark.parametrize("action", ALL_OF_THEM)
def test_a_list_read_during_a_switch_has_its_agent_as_running(
    fleet: Fleet, action: fleet_service.BulkAction, monkeypatch: pytest.MonkeyPatch
) -> None:
    """*Restart all* had it as "stopped on purpose", and it was back a moment later."""
    fleet.tmux.box_at_once = True
    agent, plans = _due(fleet), list[fleet_service.BulkPlan]()
    respawn = fleet_service._respawn

    def listed_now(*args: Any, **kwargs: Any) -> Any:
        plans.append(fleet_service.bulk_plan(action))
        return respawn(*args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(fleet_service, "_respawn", listed_now)
        assert fleet.work() == 1
    [plan] = plans
    assert [(row.agent.id, row.skip) for row in plan.rows] == [(agent.id, None)]
    _ends_as(fleet, action, plan)


def test_an_agent_a_person_started_since_is_not_the_one_that_was_shown(fleet: Fleet) -> None:
    fleet.tmux.box_at_once = True
    label = _due(fleet).label
    plan = fleet_service.bulk_plan("stop")
    fleet_service.restart(fleet.project, label)
    [receipt] = fleet_service.bulk("stop", shown=plan).receipts
    assert (receipt.outcome, receipt.why) == ("skipped", fleet_service.ALREADY_EXITED)
    assert fleet.row(label)


def test_stop_all_is_of_an_agent_that_a_cut_off_switch_left_too(fleet: Fleet) -> None:
    """It was started again a moment after everything had been stopped."""
    _due(fleet)
    _killed_in(fleet, "_respawn")
    fleet_service.bulk("stop")
    assert _left() is None and one_model.switch_waiting() is False
    assert fleet.work() == 0 and _live(fleet) == []


def _claims(fleet: Fleet, agent: FleetAgent) -> str:
    """A task that ``agent`` has claimed."""
    task = _task(fleet.project, "the parser")
    team.claim_task(task.id, session_ref=agent.session_id)
    return task.id


def _task_of(task_id: str) -> tuple[str, str | None]:
    with store_session() as store:
        task = store.get_task(task_id)
    assert task is not None
    return task.status, task.claimed_by


def _stop_all(fleet: Fleet, agent: FleetAgent) -> None:
    fleet_service.bulk("stop")


def _stop_it(fleet: Fleet, agent: FleetAgent) -> None:
    receipt = fleet_service.stop(fleet.project, agent.label, actor="user")
    assert (receipt.agent.id, len(receipt.released)) == (agent.id, 1)


def _stop_its_row(fleet: Fleet, agent: FleetAgent) -> None:
    receipt = fleet_service.stop(fleet.project, agent.label, agent_id=agent.id, actor="user")
    assert (receipt.agent.id, len(receipt.released)) == (agent.id, 1)


@pytest.mark.parametrize("stops", [_stop_all, _stop_it, _stop_its_row])
def test_a_stop_of_that_agent_ends_it_as_any_other(
    fleet: Fleet, stops: Callable[[Fleet, FleetAgent], None]
) -> None:
    """It kept the claims it held until their lease ran out, and no exit of it was said."""
    agent = _due(fleet)
    task = _claims(fleet, agent)
    _killed_in(fleet, "_respawn")
    assert _task_of(task) == ("doing", agent.session_id)
    stops(fleet, agent)
    assert _task_of(task) == ("todo", None)
    [said] = _events(fleet.project, "agent_exited")
    assert agent.label in said and fleet_service.HANDOVER_FAILED not in said
    assert _left() is None and fleet.work() == 0 and _live(fleet) == []


def test_a_pause_of_just_that_agent_keeps_it_for_a_resume(fleet: Fleet) -> None:
    agent = _due(fleet)
    task = _claims(fleet, agent)
    _killed_in(fleet, "_respawn")
    receipt = fleet_service.pause_agent(fleet.project, agent.label, agent_id=agent.id)
    assert receipt.agent.id == agent.id and receipt.withheld and _paused(agent)
    assert _task_of(task) == ("doing", agent.session_id)
    assert _left() is None and fleet.work() == 0 and _live(fleet) == []
    _resumes(fleet, agent)


@pytest.mark.parametrize("picked", ["the other one", "both", "a list without it"])
def test_a_stop_of_those_that_a_person_picked(fleet: Fleet, picked: str) -> None:
    """Only the other one was ticked, and the one that a cut-off switch left stayed down with it,
    which nobody said."""
    fleet.tmux.box_at_once = True  # a stop types /exit there
    agent = _due(fleet)
    other = fleet.spawn(model="haiku").label  # named for it alone: no switch comes to it
    shown = fleet_service.bulk_plan("stop")
    _killed_in(fleet, "_respawn")
    if picked == "a list without it":
        shown = fleet_service.bulk_plan("stop")
        assert [row.agent.label for row in shown.targets] == [other]
    if picked == "the other one":
        shown = picked_plan(shown, {fleet.row(other).id})
    fleet_service.bulk("stop", shown=shown)
    fleet.work()
    kept = picked == "the other one"
    assert [row.label for row in _live(fleet)] == ([agent.label] if kept else [])


@no_shared_lock
@pytest.mark.parametrize("pinned", [True, False])
@pytest.mark.parametrize("during", ["_stop_row", "_respawn"])
@pytest.mark.parametrize("action", ["stop", "pause"])
def test_what_is_done_to_one_agent_waits_while_it_is_switched(
    fleet: Fleet, action: str, during: str, pinned: bool
) -> None:
    """Between its stop and its start the press was refused, and it came up a moment later."""
    fleet.tmux.box_at_once = True  # a stop types /exit there
    agent, receipts = _due(fleet), list[fleet_service.StopReceipt]()

    def pressed() -> None:
        does = fleet_service.stop if action == "stop" else fleet_service.pause_agent
        its = agent.id if pinned else None
        receipts.append(does(fleet.project, agent.label, agent_id=its, actor="user"))

    with _pressed(fleet, during, pressed):
        assert fleet.work() == 1
    [receipt] = receipts
    assert receipt.agent.id != agent.id and receipt.agent.session_id == agent.session_id
    assert _live(fleet) == [] and _paused(receipt.agent) == (action == "pause")


def test_a_stop_of_the_row_that_was_shown_is_of_the_agent_that_rlx_switched_since(
    fleet: Fleet,
) -> None:
    fleet.tmux.box_at_once = True
    agent = _due(fleet)
    assert fleet.work() == 1
    fleet_service.stop(fleet.project, agent.label, agent_id=agent.id, actor="user")
    assert _live(fleet) == []


def test_a_stop_of_a_row_that_a_person_restarted_since_is_not_of_the_new_one(fleet: Fleet) -> None:
    agent = _due(fleet)
    fleet_service.restart(fleet.project, agent.label)
    with contextlib.suppress(fleet_service.FleetError):
        fleet_service.stop(fleet.project, agent.label, agent_id=agent.id, actor="user")
    assert fleet.row(agent.label).session_id == agent.session_id


def test_pause_all_is_of_an_agent_that_a_cut_off_switch_left_too(fleet: Fleet) -> None:
    agent = _due(fleet)
    _killed_in(fleet, "_respawn")
    fleet_service.bulk("pause")
    assert _left() is None and _paused(agent) and fleet.work() == 0
    _resumes(fleet, agent)


# --- cut off after its exit command, before its end is on record ---------------------------------


@pytest.fixture(params=["its window is gone", "its window stands, dead"])
def gone(fleet: Fleet, request: pytest.FixtureRequest) -> FleetAgent:
    """An agent whose process ended by the switch's own exit command, and the worker with it: its
    row says that it runs."""
    fleet.tmux.box_at_once = True  # a stop types /exit there
    agent = _due(fleet)
    if request.param == "its window is gone":
        _killed_in(fleet, "_record_the_branch")
    else:

        def dies(self: Any) -> None:
            fleet.tmux.die(agent.pane_id, 0)
            raise Killed

        with fleet.monkeypatch.context() as patched:
            patched.setattr(fleet_service.PlacedPane, "kill", dies)
            patched.setattr(fleet_service, "_unmark_handing_over", lambda session: None)
            with pytest.raises(Killed):
                fleet.work()
    with store_session() as store:
        row = store.get_fleet_agent(agent.id)
    assert row is not None and row.ended_at is None and _left() is not None
    assert fleet_service.still_there(agent) is False
    return agent


def _looks(fleet: Fleet) -> list[FleetAgentStatus]:
    """rlx is opened, or a listing goes by."""
    return fleet_service.list_agents(fleet.project)


@pytest.mark.parametrize("pauses", ["all of them", "just that one", "its project, and rlx looks"])
def test_a_pause_keeps_an_agent_whose_end_was_not_recorded(
    fleet: Fleet, gone: FleetAgent, pauses: str
) -> None:
    """It was skipped as "exited", its resume as "not paused", and nothing said that it was
    down."""
    if pauses == "all of them":
        fleet_service.bulk("pause")
    elif pauses == "just that one":
        fleet_service.pause_agent(fleet.project, gone.label)
    else:
        fleet_service.pause(fleet.project)
        fleet.work()
    _looks(fleet)
    assert _paused(gone) and _left() is None and fleet.work() == 0 and _live(fleet) == []
    _resumes(fleet, gone)


def test_a_stop_ends_an_agent_whose_end_was_not_recorded(fleet: Fleet, gone: FleetAgent) -> None:
    task = _claims(fleet, gone)
    fleet_service.bulk("stop")
    assert _task_of(task) == ("todo", None)
    [said] = _events(fleet.project, "agent_exited")
    assert gone.label in said and fleet_service.HANDOVER_FAILED not in said
    assert _left() is None and fleet.work() == 0 and _live(fleet) == []


def test_it_is_brought_back_whose_end_was_not_recorded(fleet: Fleet, gone: FleetAgent) -> None:
    fleet.work()
    assert fleet.row(gone.label).session_id == gone.session_id
    assert fleet.launched() == ("opus", "high") and _left() is None
    assert _events(fleet.project, "agent_exited") == []


@pytest.mark.parametrize("listed", [False, True])
def test_after_more_than_a_day_needs_you_names_it_too(
    fleet: Fleet, gone: FleetAgent, listed: bool
) -> None:
    """The line under the tick named it alone. ``listed``: a listing found it first, its
    hand-over's mark long past."""
    left = _left()
    assert left is not None
    with store_session() as store:
        one_model._note_switching(store, replace(left, at=left.at - timedelta(hours=25)))
    fleet.monkeypatch.setattr(fleet_service, "HANDOVER_GRACE", timedelta(0))
    if listed:
        _looks(fleet)
    fleet.work()
    assert _live(fleet) == [] and _left() is None
    assert [one.agent.id for one in _looks(fleet) if one.not_restarted] == [gone.id]
    assert "it was not started again" in fleet.line()


def _killed_as_it_types(fleet: Fleet, agent: FleetAgent) -> None:
    """The worker is killed between the switch's exit command and its Enter. The box takes
    Backspaces, as Claude Code's does."""

    def typed(self: Any, text: str, **how: Any) -> None:
        assert text == "/exit"
        fleet.tmux.screens[agent.pane_id] = _box_with(text)
        raise Killed

    def keys(pane: str, *pressed: str) -> None:
        if pressed == ("BSpace",) * len("/exit"):
            del fleet.tmux.screens[pane]
        else:
            sends(pane, *pressed)

    sends = fleet.tmux.send_keys
    fleet.monkeypatch.setattr(fleet.tmux, "send_keys", keys)
    with fleet.monkeypatch.context() as patched:
        patched.setattr(fleet_service.PlacedPane, "type_line", typed)
        patched.setattr(fleet_service, "_unmark_handing_over", lambda session: None)
        with pytest.raises(Killed):
            fleet.work()
    assert fleet_service.quiet_prompt_refusal(agent) == "a draft is in its input box"


@pytest.mark.parametrize("asked", ["the worker looks", "a stop", "a pause", "a quit"])
def test_no_end_is_recorded_while_tmux_does_not_answer(fleet: Fleet, asked: str) -> None:
    """The worker was killed before the stop: its agent runs, and nothing can say so now."""
    fleet.tmux.box_at_once = True
    agent = _due(fleet)
    _killed_in(fleet, "stop")
    fleet.later(61)
    fleet.tmux.answers_raises = "tmux did not answer within 30s"
    if asked == "the worker looks":
        assert fleet.work() == 0
    elif asked == "a quit":
        assert one_model.left_stopped() is None
    else:
        with pytest.raises(fleet_service.FleetError):
            does = fleet_service.stop if asked == "a stop" else fleet_service.pause_agent
            does(fleet.project, agent.label, actor="user")
    assert [row.id for row in _live(fleet)] == [agent.id]
    assert _events(fleet.project, "agent_exited") == []
    fleet.tmux.answers_raises = None
    fleet.work()
    assert fleet.row(agent.label).session_id == agent.session_id and _left() is None


# --- cut off between its window and its row ------------------------------------------------------


@pytest.mark.parametrize(
    "then",
    [
        "the worker looks",
        "a restart by hand",
        "a stop",
        "a pause",
        "pause all",
        "a quit",
        "more than a day goes by",
    ],
)
def test_a_start_that_was_cut_off_before_its_row_leaves_no_second_copy(
    fleet: Fleet, then: str
) -> None:
    """Its window is there and starts the agent by itself, on no list. Whatever ends the switch
    closes it: beside the next start there were two on one conversation, and after a stop one
    that no stop reached."""
    fleet.tmux.box_at_once = True
    fleet.a_killed_worker_is_gone()
    agent = _due(fleet)
    fleet.spawn(model="sonnet", effort="low")  # tmux's server runs on
    _killed_in(fleet, "_record")
    [stray] = fleet.strays()
    runs = then in ("the worker looks", "a restart by hand")
    if then == "a restart by hand":
        fleet_service.restart(fleet.project, agent.label)
    elif then == "a stop":
        fleet_service.stop(fleet.project, agent.label)
    elif then == "a pause":
        fleet_service.pause_agent(fleet.project, agent.label)
    elif then == "pause all":
        fleet_service.bulk("pause")
    elif then == "a quit":
        assert one_model.left_stopped() is not None
    elif then == "more than a day goes by":
        fleet.later((one_model.CUT_OFF_FOR + timedelta(minutes=1)).total_seconds())
    fleet.work()
    assert fleet.strays() == [] and stray in fleet.tmux.killed
    assert _left() is None
    again = [row.session_id for row in _live(fleet) if row.label == agent.label]
    assert again == ([agent.session_id] if runs else [])


@pytest.mark.parametrize("found", ["at once", "after more than a day"])
@pytest.mark.parametrize("before", ["its place is written down", "its row is written"])
def test_a_look_in_the_middle_of_a_persons_restart_leaves_its_window_alone(
    fleet: Fleet, before: str, found: str
) -> None:
    """Its window names the same conversation as the one that a cut-off start left. A look that
    closed both, and that brought nothing back itself, left the person's agent a dead window."""
    fleet.tmux.box_at_once = True
    fleet.a_killed_worker_is_gone()
    agent = _due(fleet)
    fleet.spawn(model="sonnet", effort="low")  # tmux's server runs on
    _killed_in(fleet, "_record")
    [stray] = fleet.strays()
    with store_session() as store:
        records = launch_seal.written_since(agent.created_at)
        cut_off = {one.id for one in records if store.get_fleet_agent(one.id) is None}
    fleet.monkeypatch.setattr(launch_seal, "starter_gone", lambda record: record.id in cut_off)
    if found == "after more than a day":
        fleet.later((one_model.CUT_OFF_FOR + timedelta(minutes=1)).total_seconds())
    where: Any = launch_seal if before == "its place is written down" else fleet_service
    name = "placed" if where is launch_seal else "_record"
    real, looked = getattr(where, name), list[int]()

    def after_a_look(*args: Any, **kwargs: Any) -> Any:
        if not looked:
            looked.append(fleet.work())
        return real(*args, **kwargs)

    fleet.monkeypatch.setattr(where, name, after_a_look)
    started = fleet_service.restart(fleet.project, agent.label).started
    assert looked == [0] and started.pane_id not in fleet.tmux.killed
    fleet.work()
    assert stray in fleet.tmux.killed and fleet.strays() == []
    assert fleet.row(agent.label).id == started.id and started.pane_id in fleet.tmux.facts
    assert _left() is None


def test_a_rename_does_not_take_the_name_of_one_that_is_on_its_way_back(fleet: Fleet) -> None:
    """Under it, that one was taken for back, and its switch for another's restart: it was left
    stopped, and nothing said so."""
    fleet.tmux.box_at_once = True
    agent = _due(fleet)
    other = fleet.spawn(model="sonnet", effort="low")
    _killed_in(fleet, "_respawn")
    renamed = fleet_service.relabel(fleet.project, other.label, agent.label)
    assert renamed.agent.label == f"{agent.label}-2"
    assert f"{agent.label} is a switching agent's label" in renamed.notes[0]
    fleet.work()
    assert fleet.row(agent.label).session_id == agent.session_id and _left() is None


# --- cut off, and the only agent there was -------------------------------------------------------


def _the_only_one(fleet: Fleet) -> FleetAgent:
    """:func:`_due`, on a server that says when it started, as every tmux does."""
    fleet.tmux.started = datetime.now(tz=UTC) - timedelta(minutes=5)
    return _due(fleet)


def _another_starts(fleet: Fleet) -> FleetAgent:
    """An agent that a person starts once the last window is gone, and tmux's server with it: on
    a new server, which can say nothing of a window of the one before."""
    assert not fleet.tmux.facts, "the only agent there was"
    before, other = fleet.tmux.started, fleet.spawn(model="sonnet", effort="low")
    assert fleet.tmux.started != before
    return other


@pytest.mark.parametrize("asked", ["the worker looks", "pause all", "a quit"])
def test_the_only_agent_is_not_lost_when_another_is_started_before_it_is_back(
    fleet: Fleet, asked: str
) -> None:
    """Its end is on record: rlx had made sure of it, and asks no other server about it."""
    fleet.tmux.box_at_once = True
    agent = _the_only_one(fleet)
    _killed_in(fleet, "_respawn")
    other = _another_starts(fleet)
    assert other.label != agent.label, "that is the other's still"
    assert fleet_service.still_there(agent) is None, "the premise"
    if asked == "the worker looks":
        fleet.work()
        assert fleet.row(agent.label).session_id == agent.session_id
    elif asked == "pause all":
        fleet.turn(other.label, SONNET)
        fleet_service.bulk("pause")
        assert _paused(agent) and _paused(other)
    else:
        left = one_model.left_stopped()
        assert left is not None and left.id == agent.id
    assert _left() is None


def test_one_that_no_tmux_can_say_anything_of_holds_up_no_other_for_good(fleet: Fleet) -> None:
    """Its end is not on record, and its server may run on where nothing reaches it: it is left as
    it is, on the list with the way out that any such agent has."""
    fleet.tmux.box_at_once = True
    other = fleet.spawn(model="sonnet", effort="low")
    agent = _due(fleet)
    _killed_in(fleet, "_record_the_branch")
    fleet.turn(other.label, SONNET)
    says = fleet_service.still_there
    fleet.monkeypatch.setattr(
        fleet_service, "still_there", lambda row: None if row.id == agent.id else says(row)
    )
    fleet.later(61)
    assert fleet.work() == 0 and _left() is not None, "tmux may say it with the next look"
    fleet.later(one_model.ASKS_TMUX_FOR.total_seconds())
    assert fleet.work() == 1 and _left() is None
    assert fleet.row(other.label).id != other.id and fleet.launched() == ("opus", "high")
    assert fleet.row(agent.label).id == agent.id and _events(fleet.project, "agent_exited") == []


def test_an_exit_command_that_rlx_left_in_its_box_is_no_draft(fleet: Fleet) -> None:
    """The worker was killed between typing it and its Enter: "a draft is in its input box" kept
    it from every pause and switch."""
    fleet.tmux.box_at_once = True
    agent = _due(fleet)
    _killed_as_it_types(fleet, agent)
    fleet.later(61)
    assert fleet.work() == 0 and _left() is None and fleet.row(agent.label).id == agent.id
    assert fleet_service.quiet_prompt_refusal(agent) is None


@pytest.mark.parametrize("action", ["stop", "pause"])
@pytest.mark.parametrize("whom", ["all of them", "just that one"])
def test_a_stop_pressed_before_it_is_taken_back_goes_through(
    fleet: Fleet, action: str, whom: str
) -> None:
    fleet.tmux.box_at_once = True
    agent = _due(fleet)
    _killed_as_it_types(fleet, agent)
    if whom == "all of them":
        [receipt] = fleet_service.bulk("stop" if action == "stop" else "pause").receipts
        assert receipt.outcome == "done", receipt.why
    elif action == "stop":
        fleet_service.stop(fleet.project, agent.label, actor="user")
    else:
        fleet_service.pause_agent(fleet.project, agent.label, actor="user")
    assert _live(fleet) == [] and _paused(agent) == (action == "pause") and _left() is None
    assert fleet.work() == 0 and _live(fleet) == []


def test_a_persons_own_words_in_its_box_stay_theirs(fleet: Fleet) -> None:
    fleet.tmux.box_at_once = True
    agent = _due(fleet)
    _killed_in(fleet, "stop")
    fleet.tmux.screens[agent.pane_id] = _box_with("/exit the loop early")
    fleet.later(61)
    assert fleet.work() == 0 and _left() is None
    assert fleet.tmux.screens[agent.pane_id] == _box_with("/exit the loop early")
    assert fleet_service.quiet_prompt_refusal(agent) == "a draft is in its input box"


# --- a stop in the first moment after the start --------------------------------------------------


@pytest.mark.parametrize("action", ["stop", "pause"])
@pytest.mark.parametrize("whom", ["all of them", "just that one"])
def test_a_stop_waits_for_the_box_of_an_agent_that_rlx_has_just_started(
    fleet: Fleet, action: str, whom: str
) -> None:
    """Refused, as "rlx cannot find its input box", it ran on: rlx had started it by itself."""
    fleet.tmux.box_at_once = True
    agent = _due(fleet)
    assert fleet.work() == 1
    started, looks = fleet.row(agent.label), list[float]()
    fleet.tmux.screens[started.pane_id] = []  # nothing drawn yet

    def draws(seconds: float) -> None:
        looks.append(seconds)
        if len(looks) == 4:
            del fleet.tmux.screens[started.pane_id]

    fleet.monkeypatch.setattr(fleet_service, "_sleep", draws)
    if whom == "all of them":
        [receipt] = fleet_service.bulk("stop" if action == "stop" else "pause").receipts
        assert receipt.outcome == "done", receipt.why
    elif action == "stop":
        fleet_service.stop(fleet.project, agent.label, actor="user")
    else:
        fleet_service.pause_agent(fleet.project, agent.label, actor="user")
    assert _live(fleet) == [] and _paused(started) == (action == "pause")


def test_one_whose_box_never_comes_is_refused_as_ever(fleet: Fleet) -> None:
    """It is asked for as long as a start takes, and no longer; nothing is typed or killed."""
    fleet.tmux.box_at_once = True
    agent = _due(fleet)
    assert fleet.work() == 1
    started, clock = fleet.row(agent.label), [0.0]
    fleet.tmux.screens[started.pane_id] = []
    fleet.monkeypatch.setattr(fleet_service, "_monotonic", lambda: clock[0])
    fleet.monkeypatch.setattr(
        fleet_service, "_sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    with pytest.raises(fleet_service.ExitHeld, match="cannot find"):
        fleet_service.stop(fleet.project, agent.label, actor="user")
    assert 5 <= clock[0] <= 60 and fleet.row(agent.label).id == started.id


@pytest.mark.parametrize("which", ["a person's", "long since"])
def test_a_stop_of_any_other_waits_for_no_box(fleet: Fleet, which: str) -> None:
    """What stands on the screen of one that has been up a while is not about to be a box."""
    fleet.tmux.box_at_once = True
    agent = _due(fleet)
    if which == "a person's":
        fleet_service.restart(fleet.project, agent.label)
    else:
        assert fleet.work() == 1
        now = fleet_service._now
        fleet.monkeypatch.setattr(fleet_service, "_now", lambda: now() + timedelta(minutes=5))
    row, looks = fleet.row(agent.label), list[float]()
    fleet.tmux.screens[row.pane_id] = []
    fleet.monkeypatch.setattr(fleet_service, "_sleep", looks.append)
    with pytest.raises(fleet_service.ExitHeld):
        fleet_service.stop(fleet.project, row.label, actor="user")
    assert looks == [] and fleet.row(agent.label).id == row.id


def test_a_stop_of_others_leaves_that_agent_to_be_brought_back(fleet: Fleet) -> None:
    agent = _due(fleet)
    _killed_in(fleet, "_respawn")
    fleet_service.bulk("stop", managers_only=True)
    assert _left() is not None
    fleet.work()
    assert fleet.row(agent.label).session_id == agent.session_id


@no_shared_lock
def test_no_agent_is_switched_while_every_agent_is_stopped_or_restarted(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = _due(fleet), fleet.spawn(model="sonnet", effort="low")
    fleet.turn(second.label, SONNET)
    plan, worked = fleet_service.bulk_plan, list[int]()

    def looks(*args: Any, **kwargs: Any) -> Any:
        worked.append(fleet.work())
        return plan(*args, **kwargs)

    monkeypatch.setattr(fleet_service, "bulk_plan", looks)
    fleet_service.bulk("restart")
    assert worked == [0], "the worker leaves at once"
    back = fleet.row(first.label)
    assert back.id != first.id and back.spawned_by != one_model.SPAWNER
    assert back.launch_spec is not None
    assert back.launch_spec.model == "opus", "it comes back on the choice by that restart"


def test_a_switch_that_never_ends_keeps_nobody_from_stopping_every_agent(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet.tmux.box_at_once = True
    agent = _due(fleet)
    monkeypatch.setattr(one_model, "SWITCH_ENDS_WITHIN", 0.05)
    with one_model._alone() as alone:
        assert alone
        report = fleet_service.bulk("stop")
    assert [receipt.agent.label for receipt in report.receipts] == [agent.label] and _live(
        fleet
    ) == []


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
@pytest.mark.parametrize("during", ["restart", "_respawn"])
def test_a_quit_waits_for_the_agent_that_is_being_switched(fleet: Fleet, during: str) -> None:
    """Begun between the stop and the start, a quit would miss the agent, which then came up
    after it. Nor is the person told to try again for something they never asked for: not a
    moment before either, with nothing written of the switch yet."""
    agent = _due(fleet)
    goes_on, asked = getattr(fleet_service, during), threading.Event()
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
        assert (_live(fleet) == [], _left() is not None) == ((during == "_respawn"),) * 2
        person.start()
        assert asked.wait(20), "the quit waits"
        return goes_on(*args, **kwargs)

    monkeypatch.setattr(fleet_service, during, pressed_now)
    assert fleet.work() == 1
    person.join(20)
    assert seen == [agent.label] and fleet.launched() == ("opus", "high")


@no_shared_lock
def test_a_quit_pressed_as_a_switch_ends_is_not_refused(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switch had the quit's lock as that was asked for, and was over as the quit asked
    whether there was one: it was told that another quit runs (CI of #1068, now and then)."""
    _due(fleet)
    monkeypatch.setattr(quit_choices, "_sleep", lambda seconds: None)
    switch = contextlib.ExitStack()
    switch.enter_context(fleet_service.beside_no_quit())
    asked: list[bool] = []

    def ends_now() -> bool:
        switch.close()
        asked.append(True)
        return False

    monkeypatch.setattr(one_model, "under_way", ends_now)
    with quit_choices._one_at_a_time():
        assert asked == [True]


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
