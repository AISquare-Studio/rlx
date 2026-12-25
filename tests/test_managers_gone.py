"""A manager that is gone while its agents run on (board task 205), as the app's frame finds it:
over the core's own stop and restart, with a stand-in tmux."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from aisquare.cli.ui.app import _FleetRead, _over, _seats
from aisquare.cli.ui.managers import ManagerSeat, running_of
from aisquare.core.store import store_session
from aisquare.services import fleet as fleet_service
from aisquare.services import managers
from aisquare.services import team as team_service
from tests.test_managers_fleet import (
    Pair,
    claude_box,
    claude_on_path,
    pair,
    project,
    repo,
    tmux,
)
from tests.test_managers_wrap_up import _look, _turn_ends, tree, workers

__all__ = ["claude_box", "claude_on_path", "pair", "project", "repo", "tmux", "tree", "workers"]

pytestmark = pytest.mark.usefixtures("claude_box", "tree")


def _frame(of: Pair) -> tuple[ManagerSeat, ...]:
    with store_session() as store:
        boards = store.manager_boards(of.project.id)
    return _seats(of.project.id, boards, fleet_service.list_agents(of.project))


def _gone(of: Pair) -> list[str]:
    """The managers the app's frame calls gone, their agents running on."""
    return [seat.name for seat in _frame(of) if seat.gone]


def _stopped(of: Pair) -> list[str]:
    """Those it offers to start again: ended, with no agent of theirs running."""
    return [seat.name for seat in _frame(of) if seat.stopped]


def _read(of: Pair) -> _FleetRead:
    """The app's read of the project, as a frame has it."""
    agents = {of.project.id: fleet_service.list_agents(of.project)}
    return _FleetRead(True, projects=[of.project], agents=agents)


def _cut_off(of: Pair) -> None:
    """A Stop now of docs that ends with rlx, once docs itself has stopped."""
    stop = fleet_service.stop

    def once(on: Any, label: str, **kw: Any) -> Any:
        if label != "docs":
            raise KeyboardInterrupt
        return stop(on, label, **kw)

    with of.monkeypatch.context() as patched:
        patched.setattr(fleet_service, "stop", once)
        with pytest.raises(KeyboardInterrupt):
            fleet_service.stop_manager(of.project, "docs")


def test_a_stop_now_that_was_cut_off_leaves_it_gone_until_it_is_finished(pair: Pair) -> None:
    assert _gone(pair) == []
    _cut_off(pair)
    rows = fleet_service.list_agents(pair.project)
    assert "docs" not in {row.agent.label for row in rows}, "it has no row to stop it by"
    assert running_of(rows, "docs") == 1 and _gone(pair) == ["docs"]
    done = fleet_service.stop_manager(pair.project, "docs")
    assert [receipt.agent.label for receipt in done.receipts] == ["coder-2"]
    assert _gone(pair) == []


@pytest.mark.parametrize("fresh", [False, True], ids=["resumed", "fresh"])
def test_one_that_is_being_restarted_is_not_gone(fresh: bool, pair: Pair) -> None:
    spawn = fleet_service.spawn
    gaps: list[tuple[bool, list[str]]] = []

    def in_the_gap(*a: Any, **kw: Any) -> Any:
        gaps.append((pair.now()["docs"].ended_at is not None, _gone(pair) + _stopped(pair)))
        return spawn(*a, **kw)

    pair.monkeypatch.setattr(fleet_service, "spawn", in_the_gap)
    fleet_service.restart(pair.project, "docs", fresh=fresh)
    assert gaps == [(True, [])], "stopped, and about to run again"
    assert _gone(pair) == []


def test_a_paused_one_is_not_gone_and_one_that_died_is(pair: Pair) -> None:
    fleet_service.pause_agent(pair.project, "docs")
    assert _gone(pair) == []
    fleet_service.restart(pair.project, "docs")
    pair.tmux.die(pair.now()["docs"].pane_id, 1)
    assert _gone(pair) == ["docs"]


def test_one_with_no_agent_left_running_is_not_said_to_be_gone(pair: Pair) -> None:
    fleet_service.stop(pair.project, "coder-2")
    fleet_service.stop(pair.project, "docs")
    assert _gone(pair) == [] and _stopped(pair) == [], "with nothing open its board is closed"


def test_one_that_was_stopped_with_its_agents_is_started_again_by_its_row(pair: Pair) -> None:
    """What the app does for *Start again*: the restart of the row the frame named."""
    assert _stopped(pair) == [] and managers.gone_row(pair.project.id, "docs") is None
    team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    fleet_service.stop_manager(pair.project, "docs")
    assert _stopped(pair) == ["docs"]
    row = managers.gone_row(pair.project.id, "docs")
    assert row is not None and row.id == pair.docs.id
    again = fleet_service.restart(pair.project, row.label, agent_id=row.id).started
    assert (again.label, again.is_manager, again.manager) == ("docs", True, "docs")
    assert again.id != row.id
    assert _stopped(pair) == [] and managers.gone_row(pair.project.id, "docs") is None


def test_one_that_is_paused_is_not_started_again_by_that(pair: Pair) -> None:
    team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    fleet_service.stop(pair.project, "coder-2")
    fleet_service.pause_agent(pair.project, "docs")
    assert _stopped(pair) == [] and managers.gone_row(pair.project.id, "docs") is None


def test_the_store_is_asked_only_of_a_manager_with_no_row_that_runs(
    pair: Pair,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def has_gone(project_id: str, name: str) -> bool:
        asked.append(name)
        raise OSError("the store is away")

    monkeypatch.setattr(managers, "has_gone", has_gone)
    assert _gone(pair) == [] and asked == []
    _cut_off(pair)
    assert _gone(pair) == [] and asked == ["docs"], "a store that cannot say calls nobody gone"


def test_with_every_manager_stopped_each_is_started_again_by_its_own_name(pair: Pair) -> None:
    """Both have a task open, so both keep their board, and neither one's start is the other's."""
    team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    team_service.add_task("the parser", session_ref=pair.manager.session_id)
    fleet_service.stop_manager(pair.project, "docs")
    fleet_service.stop_manager(pair.project, "manager")
    assert sorted(_stopped(pair)) == ["docs", "manager"]
    for name, left in (("docs", ["manager"]), ("manager", [])):
        row = managers.gone_row(pair.project.id, name)
        assert row is not None
        again = fleet_service.restart(pair.project, name, agent_id=row.id).started
        assert (again.label, again.manager) == (name, name)
        assert _stopped(pair) == left


def test_the_last_board_open_is_its_managers_who_is_started_by_its_own_name(pair: Pair) -> None:
    """The other's board had nothing open and is closed: the page is one manager's again, whose
    *Start manager* names nobody."""
    team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    fleet_service.stop_manager(pair.project, "docs")
    fleet_service.stop_manager(pair.project, "manager")
    with store_session() as store:
        assert [board.name for board in store.manager_boards(pair.project.id)] == ["docs"]
    assert fleet_service.spawn(pair.project, "manager").agent.label == "docs"


def test_one_that_wrapped_up_and_quit_has_gone_and_comes_back_with_its_board(pair: Pair) -> None:
    """What an open view of it says, and what its *Start again* does (the app's ``_over``)."""
    fleet_service.wrap_up(pair.project, "docs")
    _turn_ends(pair, pair.docs, "All of it is done.")
    assert _over(_read(pair), [pair.docs]) == {}, "it is still listed"
    assert _look(pair.docs) == "wrapped up"
    read = _read(pair)
    assert _over(read, [pair.docs, pair.manager]) == {pair.docs.id: True}
    unread = replace(read, notices={pair.project.id: "agents unavailable"})
    assert _over(unread, [pair.docs]) == {}
    fleet_service.restart(pair.project, "docs", agent_id=pair.docs.id)
    assert _over(read, [pair.docs]) == {}, "it runs again, in another row"
    with store_session() as store:
        assert "docs" in {board.name for board in store.manager_boards(pair.project.id)}


@pytest.mark.parametrize("by", ["stop", "stop now"])
def test_one_that_was_stopped_as_it_wrapped_up_has_not_wrapped_up(by: str, pair: Pair) -> None:
    """It has ended all the same: an open view says that, and not that all was finished."""
    fleet_service.wrap_up(pair.project, "docs")
    if by == "stop":
        fleet_service.stop(pair.project, "docs")
    else:
        fleet_service.stop_manager(pair.project, "docs")
    assert dict(_over(_read(pair), [pair.docs])) == {pair.docs.id: False}


def test_the_view_of_an_earlier_row_is_told_when_the_later_one_has_ended_too(pair: Pair) -> None:
    fleet_service.wrap_up(pair.project, "docs")
    _turn_ends(pair, pair.docs, "All of it is done.")
    assert _look(pair.docs) == "wrapped up"
    fleet_service.restart(pair.project, "docs", agent_id=pair.docs.id)
    assert not _over(_read(pair), [pair.docs])
    fleet_service.stop_manager(pair.project, "docs", force=True)
    assert _over(_read(pair), [pair.docs]) == {pair.docs.id: False}, "a stop, this time"


def test_one_whose_window_was_closed_is_lost_and_is_started_again_by_its_row(pair: Pair) -> None:
    """The store has no word of an end: what is known is that its window is not there."""
    assert [seat.name for seat in _frame(pair) if seat.lost] == []
    pair.tmux.vanish(pair.now()["docs"].pane_id)
    (docs,) = [seat for seat in _frame(pair) if seat.lost]
    assert (docs.name, docs.gone, docs.stopped, docs.ended) == ("docs", False, False, True)
    again = fleet_service.restart(pair.project, "docs", agent_id=pair.docs.id).started
    assert (again.label, again.manager) == ("docs", "docs") and again.id != pair.docs.id
    assert [seat.name for seat in _frame(pair) if seat.ended] == []


def test_one_whose_window_closes_as_it_is_restarted_is_not_lost(pair: Pair) -> None:
    """The stop of a restart closes the window a moment before the row says so."""
    kill = pair.tmux.kill_window
    seen: list[list[str]] = []

    def killed(pane_id: str) -> None:
        kill(pane_id)
        seen.append([seat.name for seat in _frame(pair) if seat.lost])

    pair.monkeypatch.setattr(pair.tmux, "kill_window", killed)
    fleet_service.restart(pair.project, "docs")
    assert seen and not any(seen)
