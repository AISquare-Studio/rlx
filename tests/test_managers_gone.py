"""A manager that is gone while its agents run on (board task 205), as the app's frame finds it:
over the core's own stop and restart, with a stand-in tmux."""

from __future__ import annotations

import sqlite3
from collections.abc import Collection
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.cli.ui.app import _FleetRead, _over, _seats
from aisquare.cli.ui.managers import ManagerSeat, running_of
from aisquare.core.store import store_session
from aisquare.models import ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import managers, remote_needs
from aisquare.services import team as team_service
from aisquare.services.needs import agent_needs
from tests.test_fleet_service import FakeTmux, _two_slots_with_usage
from tests.test_managers_add import _run
from tests.test_managers_fleet import (
    Pair,
    _started,
    claude_box,
    claude_on_path,
    pair,
    project,
    repo,
    tmux,
)
from tests.test_managers_whose_words import _in_its_window
from tests.test_managers_wrap_up import _look, _turn_ends, tree, workers

__all__ = ["claude_box", "claude_on_path", "pair", "project", "repo", "tmux", "tree", "workers"]

pytestmark = pytest.mark.usefixtures("claude_box", "tree")


def _frame(of: Pair, before: Collection[str] = ()) -> tuple[ManagerSeat, ...]:
    """The managers of the app's frame, after one in which those ``before`` had ended."""
    with store_session() as store:
        boards = store.manager_boards(of.project.id)
    return _seats(of.project.id, boards, fleet_service.list_agents(of.project), before)


def _it_ended(pair: Pair) -> dict[str, bool]:
    """What an open view of docs, by the row it was opened with, is told once that has gone."""
    return {row: gone.by_itself for row, gone in _over(_read(pair), [pair.docs]).items()}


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


def test_a_store_that_cannot_say_takes_back_no_end_it_told_of(
    pair: Pair,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What the last frame had of one stands, and only of one that has no row that runs."""
    for title, of in (("chapter 3", pair.docs), ("the parser", pair.manager)):
        team_service.add_task(title, session_ref=of.session_id)
    _cut_off(pair)
    assert _gone(pair) == ["docs"]
    asked: list[str] = []

    def has_gone(project_id: str, name: str) -> bool:
        asked.append(name)
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as locked:
        locked.setattr(managers, "has_gone", has_gone)
        seats = {seat.name: seat for seat in _frame(pair, before=["docs", "manager"])}
        assert seats["docs"].gone and not seats["manager"].ended, "it has a row that runs"
        fleet_service.stop_manager(pair.project, "docs")
        fleet_service.stop_manager(pair.project, "manager")
        asked.clear()
        seats = {seat.name: seat for seat in _frame(pair, before=["docs"])}
        assert seats["docs"].stopped and not seats["docs"].gone, "its agents have ended since"
        assert not seats["manager"].ended, "nobody has said so yet"
        assert len(asked) == 1, "a store that is locked is waited for once a frame"
    assert sorted(_stopped(pair)) == ["docs", "manager"]


def _not_replaced(of: Pair, name: str, how: str) -> list[Any]:
    """The manager ``name`` stopped by a restart, or by a move, that then cannot start it, as
    tmux refuses a window at the Mac's limit; what a frame said of it in between."""
    during: list[Any] = []
    if how == "switch":
        _two_slots_with_usage(of.monkeypatch, work=95, personal=10)

    def refuses(*_a: Any, **_kw: Any) -> Any:
        rows = fleet_service.list_agents(of.project)
        during.append((_gone(of) + _stopped(of), [need.said for need in agent_needs(rows)]))
        raise fleet_service.FleetError("tmux could not start the window")

    with of.monkeypatch.context() as patched:
        patched.setattr(fleet_service, "spawn", refuses)
        with pytest.raises(fleet_service.FleetError, match="could not start the window"):
            if how == "switch":
                fleet_service.switch(of.project, name, reason="session limit")
            else:
                fleet_service.restart(of.project, name, fresh=how == "restart fresh")
    return during


def _write(of: Pair, label: str, **columns: Any) -> None:
    """What the newest row of ``label`` says, as another release or another end left it."""
    with store_session() as store:
        row = store.fleet_agent_by_label(of.project.id, label, live_only=False)
        assert row is not None
        for column, value in columns.items():
            store._conn.execute(  # type: ignore[attr-defined]
                f"UPDATE fleet_agent SET {column} = ? WHERE id = ?", (value, row.id)
            )
        store._conn.commit()  # type: ignore[attr-defined]


@pytest.mark.parametrize("left", [True, False], ids=["an agent runs on", "none does"])
@pytest.mark.parametrize("how", ["restart", "restart fresh", "switch"])
@pytest.mark.parametrize("name", ["docs", "manager"])
def test_one_whose_replacement_did_not_start_reads_as_one_that_crashed(
    name: str, how: str, left: bool, pair: Pair
) -> None:
    """The first manager too: the other one, which runs, does not take it on."""
    was = pair.now()[name]
    if not left:
        fleet_service.stop(pair.project, "coder-2" if name == "docs" else "coder-1")
    assert _not_replaced(pair, name, how) == [([], [])], "it may run again yet"
    rows = fleet_service.list_agents(pair.project)
    assert [row.state for row in rows if row.agent.id == was.id] == ["exited"]
    assert [need.said for need in agent_needs(rows)] == [
        f"{name} didn't restart: open it to restart it"
    ]
    assert (_gone(pair), _stopped(pair)) == (([name], []) if left else ([], [name]))
    row = managers.gone_row(pair.project.id, name)
    assert row is not None and row.id == was.id
    again = fleet_service.restart(pair.project, name, agent_id=row.id).started
    assert (again.label, again.manager) == (name, name)
    rows = fleet_service.list_agents(pair.project)
    assert was.id not in {row.agent.id for row in rows} and agent_needs(rows) == []
    assert [seat.name for seat in _frame(pair) if seat.ended] == []
    assert managers.gone_row(pair.project.id, name) is None


@pytest.mark.parametrize(("hours", "listed"), [(23, True), (25, False)])
def test_one_whose_replacement_did_not_start_has_its_line_for_good(
    hours: int, listed: bool, pair: Pair
) -> None:
    """Its row is there for a day, as that of any that crashed; what the board and an open view
    say of it stands after that."""
    _not_replaced(pair, "docs", "restart")
    later = fleet_service._now() + timedelta(hours=hours)
    pair.monkeypatch.setattr(fleet_service, "_now", lambda: later)
    rows = fleet_service.list_agents(pair.project)
    assert (pair.docs.id in {row.agent.id for row in rows}) is listed
    assert len(agent_needs(rows)) == listed
    assert _gone(pair) == ["docs"]
    assert _it_ended(pair) == ({} if listed else {pair.docs.id: False})


@pytest.mark.parametrize("how", ["restart", "switch"])
@pytest.mark.parametrize(
    ("down", "needs_you", "woken"),
    [
        ((), False, ["docs"]),
        (("manager",), False, ["docs"]),
        (("docs",), True, []),
        (("docs", "manager"), True, []),
    ],
    ids=["both up", "the other down", "its own down", "both down"],
)
def test_an_agent_that_did_not_restart_is_its_own_managers_to_hear_of(
    down: tuple[str, ...], needs_you: bool, woken: list[str], how: str, pair: Pair
) -> None:
    """Where that one is down it is said to the person: another that runs takes nothing of it."""
    for name in down:
        fleet_service.stop(pair.project, name)
    pair.tmux.typed.clear()
    _not_replaced(pair, "coder-2", how)
    said = [need.said for need in agent_needs(fleet_service.list_agents(pair.project))]
    assert said == (["coder-2 didn't restart: open it to restart it"] if needs_you else [])
    assert pair.nudged() == woken
    with store_session() as store:
        [line] = [
            event
            for event in store.recent_events(pair.project.id, limit=10)
            if event.kind == "agent_exited" and event.text.startswith("coder-2 ")
        ]
    assert line.manager == "docs" and line.text.endswith(fleet_service.HANDOVER_FAILED)


def test_an_agent_of_no_managers_that_did_not_restart_is_any_ones_to_hear_of(pair: Pair) -> None:
    _write(pair, "coder-2", manager=None)
    fleet_service.stop(pair.project, "docs")
    pair.tmux.typed.clear()
    _not_replaced(pair, "coder-2", "restart")
    assert agent_needs(fleet_service.list_agents(pair.project)) == []
    assert pair.nudged() == ["manager"]


def test_the_first_manager_hears_of_its_agent_though_its_row_has_no_name(pair: Pair) -> None:
    """An older release that started it, after a move back, wrote none."""
    _write(pair, "manager", manager=None)
    pair.tmux.typed.clear()
    _not_replaced(pair, "coder-1", "restart")
    assert pair.nudged() == ["manager"]
    assert agent_needs(fleet_service.list_agents(pair.project)) == [], "it was told"


def _cards(of: Pair) -> list[tuple[str, str | None]]:
    """The phone's cards."""
    now = datetime.now(tz=UTC)
    found = remote_needs.scan_needs_you(remote_needs.live_needs_sources(), now=now, dismissed=())
    return [(card.kind, card.agent) for card in found]


def _exits(of: Pair, name: str) -> list[str]:
    """What the board says of each end of ``name``, the newest first."""
    with store_session() as store:
        events = store.recent_events(of.project.id, limit=50)
    lines = [one for one in events if one.kind == "agent_exited"]
    return [one.text for one in sorted(lines, key=lambda one: -(one.seq or 0)) if name in one.text]


@pytest.mark.parametrize("status", [0, None, 7], ids=["quit", "killed", "failed"])
@pytest.mark.parametrize("how", ["restart", "switch"])
@pytest.mark.parametrize("name", ["docs", "manager"])
def test_a_stop_now_of_one_that_did_not_restart_is_a_persons_stop(
    name: str, how: str, status: int | None, pair: Pair
) -> None:
    """They have decided: nothing asks them again, and with nothing open its board closes."""
    of_its = "coder-2" if name == "docs" else "coder-1"
    _not_replaced(pair, name, how)
    _write(pair, name, exit_status=status)
    assert _cards(pair) == [("manager_down", name)]
    done = fleet_service.stop_manager(pair.project, name)
    assert [(one.agent.label, one.marked_only) for one in done.receipts] == [
        (name, True),
        (of_its, False),
    ]
    rows = fleet_service.list_agents(pair.project)
    assert agent_needs(rows) == [] and name not in {row.agent.label for row in rows}
    assert _cards(pair) == []
    said = "?" if status is None else status
    assert _exits(pair, name)[0] == f"{name} exited ({said}) — stopped by user"
    assert not managers.several(pair.project), "its board is closed"
    with pytest.raises(fleet_service.NoSuchAgent):
        fleet_service.stop_manager(pair.project, name)
    assert len(_exits(pair, name)) == 2, "a second press adds nothing"


@pytest.mark.parametrize("door", ["stop", "stop now", "its row's stop"])
def test_with_no_agent_left_its_stop_is_a_persons_too(door: str, pair: Pair) -> None:
    """An open task keeps its board, and it is started again from there."""
    fleet_service.stop(pair.project, "coder-2")
    team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    _not_replaced(pair, "docs", "restart")
    assert len(agent_needs(fleet_service.list_agents(pair.project))) == 1
    if door == "stop now":
        fleet_service.stop_manager(pair.project, "docs")
    else:
        row = pair.docs.id if door == "its row's stop" else None
        assert fleet_service.stop(pair.project, "docs", agent_id=row).marked_only
    assert agent_needs(fleet_service.list_agents(pair.project)) == [] and _cards(pair) == []
    assert _stopped(pair) == ["docs"]
    gone = managers.gone_row(pair.project.id, "docs")
    assert gone is not None and gone.id == pair.docs.id
    again = fleet_service.restart(pair.project, "docs", agent_id=gone.id).started
    assert again.label == "docs" and _stopped(pair) == []


def test_a_stop_of_the_row_that_did_not_restart_is_not_that_of_the_one_after_it(pair: Pair) -> None:
    """A view left open, or a phone's card: docs has been started again since."""
    _not_replaced(pair, "docs", "restart")
    fleet_service.restart(pair.project, "docs", agent_id=pair.docs.id)
    with pytest.raises(fleet_service.NoSuchAgent):
        fleet_service.stop(pair.project, "docs", agent_id=pair.docs.id)
    assert _exits(pair, "docs") == [f"docs exited (0): {fleet_service.HANDOVER_FAILED}"]
    assert pair.now()["docs"].ended_at is None


def test_an_agent_that_did_not_restart_is_stopped_as_ever(pair: Pair) -> None:
    fleet_service.stop(pair.project, "docs")
    _not_replaced(pair, "coder-2", "restart")
    with pytest.raises(fleet_service.NoSuchAgent):
        fleet_service.stop(pair.project, "coder-2")
    assert _exits(pair, "coder-2") == [f"coder-2 exited (0): {fleet_service.HANDOVER_FAILED}"]


def test_the_one_left_of_several_is_still_said_not_to_have_restarted(pair: Pair) -> None:
    """Back to one manager, it keeps the name it had, and is told of as one of several is: more
    than is said of a manager that never had another beside it."""
    fleet_service.stop_manager(pair.project, "docs")
    assert not managers.several(pair.project)
    was = pair.now()["manager"]
    assert was.manager == "manager" and [seat.name for seat in _frame(pair)] == ["manager"]
    _not_replaced(pair, "manager", "restart")
    rows = fleet_service.list_agents(pair.project)
    assert [row.state for row in rows if row.agent.id == was.id] == ["exited"]
    assert [need.said for need in agent_needs(rows)] == [
        "manager didn't restart: open it to restart it"
    ]
    assert fleet_service.stop(pair.project, "manager").marked_only
    assert agent_needs(fleet_service.list_agents(pair.project)) == [] and _cards(pair) == []


@pytest.mark.parametrize("by", ["in its window", "by its session"])
def test_an_agent_does_not_take_back_that_its_manager_did_not_restart(by: str, pair: Pair) -> None:
    """Back to one manager, an agent may stop it as ever: what its person is asked stays asked."""
    fleet_service.stop_manager(pair.project, "docs")
    agent = pair.now()["coder-1"]
    _not_replaced(pair, "manager", "restart")
    asked, card = agent_needs(fleet_service.list_agents(pair.project)), _cards(pair)
    assert [need.kind for need in asked] == ["not_restarted"] and card == [
        ("manager_down", "manager")
    ]
    if by == "in its window":
        with _in_its_window(agent):
            code, said = _run(pair.project, pair.monkeypatch, "fleet", "stop", "manager")
    else:
        who = ("--as", agent.session_id or "")
        code, said = _run(pair.project, pair.monkeypatch, "fleet", "stop", "manager", *who)
    assert code != 0 and "manager" in said
    assert agent_needs(fleet_service.list_agents(pair.project)) == asked and _cards(pair) == card
    assert len(_exits(pair, "manager")) == 1
    code, _ = _run(pair.project, pair.monkeypatch, "fleet", "stop", "manager")
    assert code == 0, "its person's own does"
    assert agent_needs(fleet_service.list_agents(pair.project)) == [] and _cards(pair) == []


def test_a_projects_only_manager_that_did_not_restart_has_no_row_as_ever(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its page has *Start manager* then."""
    _started(project, tmux, monkeypatch, "manager")

    def refuses(*_a: Any, **_kw: Any) -> Any:
        raise fleet_service.FleetError("tmux could not start the window")

    with monkeypatch.context() as patched:
        patched.setattr(fleet_service, "spawn", refuses)
        with pytest.raises(fleet_service.FleetError):
            fleet_service.restart(project, "manager")
    assert fleet_service.list_agents(project) == []
    with pytest.raises(fleet_service.NoSuchAgent):
        fleet_service.stop(project, "manager")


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
    [(row, gone)] = _over(read, [pair.docs, pair.manager]).items()
    assert (row, gone.by_itself, gone.row.id) == (pair.docs.id, True, pair.docs.id)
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
    assert _it_ended(pair) == {pair.docs.id: False}


def test_the_view_of_an_earlier_row_is_told_when_the_later_one_has_ended_too(pair: Pair) -> None:
    fleet_service.wrap_up(pair.project, "docs")
    _turn_ends(pair, pair.docs, "All of it is done.")
    assert _look(pair.docs) == "wrapped up"
    fleet_service.restart(pair.project, "docs", agent_id=pair.docs.id)
    assert not _over(_read(pair), [pair.docs])
    fleet_service.stop_manager(pair.project, "docs", force=True)
    assert _it_ended(pair) == {pair.docs.id: False}, "a stop, this time"
    [gone] = _over(_read(pair), [pair.docs]).values()
    assert gone.row.id != pair.docs.id and gone.row.label == "docs", "the later one"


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
