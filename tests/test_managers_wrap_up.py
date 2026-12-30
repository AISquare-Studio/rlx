"""Wrap up and Stop now (MM1; MM0, 10 and C): a person tells one of several managers to finish
what it has, and rlx ends it once it has, never before; or stops it and its agents at once."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from aisquare.core.store import store_session
from aisquare.models import PROJECT_BOARD, FleetAgent, ManagerBoard, TeamEvent
from aisquare.services import autostop, hooks, managers, wrap_up
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.board_words import said_in_rlx
from aisquare.services.captain import actions, words
from aisquare.services.captain.errors import Refused
from tests import test_fleet_autostop as autostop_suite
from tests.test_first_prompt_delivery import _box
from tests.test_managers_add import _run, _starts_at_once, _turn_of
from tests.test_managers_fleet import (
    Pair,
    _at_rest,
    _hears_its_start,
    _read_up,
    claude_box,
    claude_on_path,
    pair,
    project,
    repo,
    tmux,
)

__all__ = [
    "_starts_at_once",
    "claude_box",
    "claude_on_path",
    "pair",
    "project",
    "repo",
    "tmux",
    "tree",
]
tree = autostop_suite.tree

pytestmark = pytest.mark.usefixtures("claude_box", "tree")


@pytest.fixture(autouse=True)
def workers(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The workers the hooks started, none of which runs, and no wait in one a test runs."""
    started: list[list[str]] = []
    monkeypatch.setattr(hooks, "_detach", started.append)
    monkeypatch.setattr(wrap_up, "_sleep", lambda seconds: None)
    return started


def _board(pair: Pair, name: str = "docs", *, open_only: bool = True) -> ManagerBoard | None:
    with store_session() as store:
        boards = store.manager_boards(pair.project.id, open_only=open_only)
    return next((board for board in boards if board.name == name), None)


def _is_wrapping(pair: Pair, name: str = "docs") -> bool:
    board = _board(pair, name)
    return board is not None and board.wrapping_since is not None


def _turn_ends(pair: Pair, row: FleetAgent, last: str = "Done.") -> None:
    """``row`` read its board, took a turn and ended it with ``last``."""
    _read_up(row)
    hooks.turn_stopped(pair.project.root, session_id=row.session_id, last_message=last)
    pair.tmux.typed.clear()


def _told(pair: Pair) -> None:
    """docs is told to wrap up, and has read it."""
    fleet_service.wrap_up(pair.project, "docs")
    pair.read_all()


def _events(pair: Pair, kind: str) -> list[TeamEvent]:
    with store_session() as store:
        return [e for e in store.recent_events(pair.project.id, limit=60) if e.kind == kind]


def _look(row: FleetAgent) -> str:
    return wrap_up.check(row.session_id or "")


# --- a person says so ------------------------------------------------------------------------


def test_a_person_tells_a_manager_to_wrap_up_and_it_alone_is_woken(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    pair.read_all()
    code, said = _run(pair.project, monkeypatch, "fleet", "wrap-up", "docs")
    assert code == 0 and "docs is wrapping up" in said, said
    assert "1 open task, and running: coder-2" in said
    assert _is_wrapping(pair) and not _is_wrapping(pair, "manager")
    assert pair.nudged() == ["docs"]
    [told] = [e for e in _events(pair, "note") if e.to_role == "docs"]
    assert "A person tells you to wrap up" in told.text and "take on nothing new" in told.text
    assert managers.open_tasks(pair.project) == {"manager": 0, "docs": 1, PROJECT_BOARD: 0}


def test_told_twice_it_is_woken_once_and_keeps_its_first_time(pair: Pair) -> None:
    fleet_service.wrap_up(pair.project, "docs")
    first = _board(pair)
    pair.read_all()
    assert not fleet_service.wrap_up(pair.project, "docs").begun
    assert pair.nudged() == [] and _board(pair) == first


def test_a_person_takes_it_back(pair: Pair, monkeypatch: pytest.MonkeyPatch) -> None:
    _told(pair)
    code, said = _run(pair.project, monkeypatch, "fleet", "wrap-up", "docs", "--cancel")
    assert code == 0 and "docs carries on" in said, said
    assert not _is_wrapping(pair) and pair.nudged() == ["docs"]
    _turn_ends(pair, pair.docs)
    assert _look(pair.docs) == "it is not wrapping up"
    code, said = _run(pair.project, monkeypatch, "fleet", "wrap-up", "docs", "--cancel")
    assert code == 0 and "was not wrapping up" in said


def test_a_manager_does_it_only_when_its_person_asks_and_for_itself(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    me = pair.docs.session_id or ""
    _turn_of(pair.docs, "agent:nudge", over=True)
    code, said = _run(pair.project, monkeypatch, "fleet", "wrap-up", "--as", me)
    assert code != 0 and "a person's decision" in said and not _is_wrapping(pair)
    _turn_of(pair.docs, "human:typed")
    code, said = _run(pair.project, monkeypatch, "fleet", "wrap-up", "manager", "--as", me)
    assert code != 0 and "ask 'manager'" in said and not _is_wrapping(pair, "manager")
    code, said = _run(pair.project, monkeypatch, "fleet", "wrap-up", "--as", me)
    assert code == 0 and "take on nothing new" in said, said
    assert _is_wrapping(pair) and pair.nudged() == [], "the command told it"
    code, said = _run(pair.project, monkeypatch, "fleet", "wrap-up", "--cancel", "--as", me)
    assert code == 0 and "docs carries on" in said and not _is_wrapping(pair), said
    assert pair.nudged() == []
    _turn_of(pair.docs, "agent:nudge")
    fleet_service.wrap_up(pair.project, "docs")
    code, said = _run(pair.project, monkeypatch, "fleet", "wrap-up", "--cancel", "--as", me)
    assert code != 0 and "a person's decision" in said and _is_wrapping(pair)


def test_the_one_manager_of_a_project_has_no_wrap_up(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    with store_session() as store:
        store.close_manager_board(pair.project.id, "docs", datetime.now(tz=UTC))
    code, said = _run(pair.project, monkeypatch, "fleet", "wrap-up", "manager")
    assert code != 0 and "one manager" in said and not _is_wrapping(pair, "manager")
    code, said = _run(pair.project, monkeypatch, "fleet", "wrap-up", "nobody")
    assert code != 0 and "no manager called 'nobody'" in said


@pytest.mark.parametrize("state", ["limited", "paused", "stopped"])
def test_one_that_is_not_there_to_hear_it(pair: Pair, state: str) -> None:
    if state == "limited":
        with store_session() as store:
            store.mark_limited(
                pair.docs.session_id or "", datetime.now(tz=UTC) + timedelta(hours=2)
            )
        assert "usage limit" in (fleet_service.wrap_up(pair.project, "docs").waits or "")
    elif state == "paused":
        fleet_service.pause_agent(pair.project, "docs")
        assert "once it is resumed" in (fleet_service.wrap_up(pair.project, "docs").waits or "")
    else:
        fleet_service.stop(pair.project, "docs")
        with pytest.raises(fleet_service.FleetError, match="docs is not running"):
            fleet_service.wrap_up(pair.project, "docs")
        assert not _is_wrapping(pair)
        return
    assert _is_wrapping(pair)
    note = next(e for e in _events(pair, "note") if e.to_role == "docs")
    with store_session() as store:
        session = store.get_session(pair.docs.session_id or "")
    assert session is not None and session.cursor < note.seq, "it waits on its board, unread"


# --- it ends when it has finished ------------------------------------------------------------


def test_once_it_has_finished_rlx_ends_it_and_its_agents_and_closes_its_board(
    pair: Pair, workers: list[list[str]]
) -> None:
    task, _ = team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    _told(pair)
    _turn_ends(pair, pair.docs)
    assert workers == [], "a task of its is open"
    team_service.finish_task(task.id, session_ref=pair.docs.session_id)
    _turn_ends(pair, pair.docs, "All of it is done.")
    assert [argv[-2:] for argv in workers] == [["wrap-up", pair.docs.session_id]]

    assert _look(pair.docs) == "wrapped up"
    now = pair.now()
    assert now["docs"].ended_by == now["coder-2"].ended_by == "stopped"
    assert now["manager"].ended_at is now["coder-1"].ended_at is None
    assert _board(pair) is None
    closed = _board(pair, open_only=False)
    assert closed is not None and closed.closed_at is not None and closed.wrapping_since is None
    assert {e.actor for e in _events(pair, "agent_exited")} == {wrap_up.ACTOR}
    assert pair.nudged() == [], "it is news to no other manager"


def test_one_line_stays_for_the_person_saying_what_it_finished(pair: Pair) -> None:
    for title in ("chapter 1", "chapter 2"):
        task, _ = team_service.add_task(title, session_ref=pair.docs.session_id)
        team_service.finish_task(task.id, session_ref=pair.docs.session_id)
    team_service.add_task("the parser", session_ref=pair.manager.session_id)
    _told(pair)
    _turn_ends(pair, pair.docs)
    assert _look(pair.docs) == "wrapped up"
    [line] = _events(pair, wrap_up.KIND)
    assert (line.manager, line.to_role) == (PROJECT_BOARD, None)
    assert f"It finished 2 tasks, the last #{task.number} chapter 2" in line.text
    assert "Its conversation is kept" in line.text
    pair.tmux.typed.clear()
    fleet_service.nudge_manager(pair.project.id, reason="probe")
    assert pair.nudged() == [], "it wakes nobody"

    # What a screen reads it from, with one manager left: no other list has it any more.
    assert not managers.several(pair.project)
    [ended] = wrap_up.ended(pair.project)
    assert (ended.name, ended.finished, ended.session_id) == ("docs", 2, pair.docs.session_id)
    assert [title for _, title in ended.tasks] == ["chapter 2", "chapter 1"]
    assert ended.seq == line.seq

    # The app and the phone say these lines with no command in them, and a task's title whole.
    assert said_in_rlx(line.kind, line.text) == line.text
    stops = {said_in_rlx(e.kind, e.text).split(" — ")[1] for e in _events(pair, "agent_exited")}
    assert stops == {"stopped: docs has wrapped up", "stopped: docs is wrapping up"}

    fleet_service.restart(pair.project, "docs")
    assert wrap_up.ended(pair.project) == [], "it is back"


def _task_in(pair: Pair, status: str) -> None:
    task, _ = team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    if status == "todo":
        return
    team_service.claim_task(task.id, session_ref=pair.writer.session_id)
    if status == "review":
        team_service.review_task(task.id, note="up", session_ref=pair.writer.session_id)
    elif status == "blocked":
        team_service.block_task(task.id, reason="needs it", session_ref=pair.writer.session_id)


def _an_agent_works(pair: Pair) -> None:
    _read_up(pair.writer, state="working")
    pair.tmux.output_at[pair.writer.pane_id] = datetime.now(tz=UTC)


def _an_agent_has_a_task_of_the_project_board(pair: Pair) -> None:
    """Claimed under 0.10.6, which knows no boards and leaves it where it was."""
    task, _ = team_service.add_task("shared", session_ref=pair.manager.session_id)
    team_service.claim_task(task.id, session_ref=pair.coder.session_id)
    with store_session() as store:
        store.set_task_manager(task.id, PROJECT_BOARD)
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE team_task SET claimed_by = ? WHERE id = ?", (pair.writer.session_id, task.id)
        )
        store._conn.commit()  # type: ignore[attr-defined]


def _an_agent_is_paused(pair: Pair) -> None:
    fleet_service.pause_agent(pair.project, "coder-2", actor="user")


@pytest.mark.parametrize(
    ("before", "why"),
    [
        (lambda pair: _task_in(pair, "todo"), "#1"),
        (lambda pair: _task_in(pair, "doing"), "#1"),
        (lambda pair: _task_in(pair, "review"), "#1"),
        (lambda pair: _task_in(pair, "blocked"), "#1"),
        (_an_agent_has_a_task_of_the_project_board, "coder-2 to finish #1"),
        (_an_agent_is_paused, "coder-2, paused"),
        (_an_agent_works, "coder-2's turn to end"),
    ],
)
def test_it_does_not_end_with_something_still_to_do(
    pair: Pair, before: Callable[[Pair], None], why: str
) -> None:
    _told(pair)
    before(pair)
    pair_docs = pair.docs
    _turn_ends(pair, pair_docs)
    assert _look(pair_docs) == f"kept: it waits for {why}"
    assert pair.now()["docs"].ended_at is None and _is_wrapping(pair)


def test_nor_before_a_turn_of_its_own_nor_on_a_question(pair: Pair) -> None:
    _told(pair)
    assert _look(pair.docs) == "kept: it waits for its turn to end"
    _turn_ends(pair, pair.docs, "Shall I drop chapter 4?")
    assert _look(pair.docs) == "kept: it waits for your answer"
    _turn_of(pair.docs, "human:typed")
    _turn_ends(pair, pair.docs, "Dropped.")
    assert _look(pair.docs) == "wrapped up"


def test_nor_with_news_it_has_not_read(pair: Pair) -> None:
    _told(pair)
    _turn_ends(pair, pair.docs)
    team_service.add_note("One more thing.", to_role="docs", session_ref=pair.manager.session_id)
    assert _look(pair.docs) == "kept: it waits for its next turn"
    assert pair.now()["docs"].ended_at is None


@pytest.mark.parametrize("whose", ["docs", "coder-2"])
def test_nor_over_what_a_person_is_typing_or_what_still_runs(
    pair: Pair, whose: str, tree: list[tuple[int, int, str]]
) -> None:
    row = pair.now()[whose]
    _told(pair)
    _turn_ends(pair, pair.docs)
    pair.tmux.screens[row.pane_id] = _box("wait, one more")
    assert "a draft is in its input box" in _look(pair.docs)
    pair.tmux.screens[row.pane_id] = _box()
    tree += [(98, pair.tmux.pids[row.pane_id], "/bin/zsh"), (99, 98, "pytest")]
    assert "work of its own may be running" in _look(pair.docs)
    assert pair.now()["docs"].ended_at is None and pair.now()["coder-2"].ended_at is None
    tree.clear()
    assert _look(pair.docs) == "wrapped up"


def test_an_agent_that_auto_stop_parked_ends_with_it(pair: Pair) -> None:
    fleet_service.pause_agent(
        pair.project, "coder-2", actor=autostop.ACTOR, finished="its verdict is in"
    )
    _told(pair)
    _turn_ends(pair, pair.docs)
    assert _look(pair.docs) == "wrapped up"
    with store_session() as store:
        parked = store.fleet_agent_by_label(pair.project.id, "coder-2", live_only=False)
        assert parked is not None and fleet_service.auto_parked(store, parked) is None
    assert parked.paused_at is None and _board(pair) is None


def test_the_last_manager_ends_too_and_the_project_keeps_its_board(pair: Pair) -> None:
    fleet_service.wrap_up(pair.project, "docs")
    fleet_service.wrap_up(pair.project, "manager")
    pair.read_all()
    for row in (pair.docs, pair.manager):
        _turn_ends(pair, row)
        assert _look(row) == "wrapped up"
    left = _board(pair, "manager")
    assert left is not None and left.wrapping_since is None
    assert _board(pair) is None
    assert [one.name for one in wrap_up.ended(pair.project)] == ["manager", "docs"]


# --- nothing depends on one worker, or on one session ----------------------------------------


def test_the_net_looks_when_no_stop_does_and_once_a_minute(
    pair: Pair, workers: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet_service.pause_agent(pair.project, "coder-2", actor="user")
    _told(pair)
    _turn_ends(pair, pair.docs)
    fleet_service.tend_managers()
    assert workers == [], "a paused agent of its is a person's to end"
    fleet_service.stop(pair.project, "coder-2", actor="user")
    pair.read_all()
    fleet_service.tend_managers()
    fleet_service.tend_managers()
    assert [argv[-2:] for argv in workers] == [["wrap-up", pair.docs.session_id]]
    later = datetime.now(tz=UTC) + timedelta(minutes=2)
    monkeypatch.setattr(wrap_up, "_now", lambda: later)
    fleet_service.tend_managers()
    assert len(workers) == 2


def test_no_other_agents_stop_starts_a_worker(pair: Pair, workers: list[list[str]]) -> None:
    _told(pair)
    for row in (pair.manager, pair.coder, pair.writer):
        _turn_ends(pair, row)
    assert [argv for argv in workers if "wrap-up" in argv] == []


def test_a_start_of_its_session_says_it_is_wrapping_up(pair: Pair) -> None:
    def pack(row: FleetAgent) -> str:
        return _hears_its_start(row, pair.project, pair.monkeypatch, "compact")

    assert "wrap up" not in pack(pair.docs)
    _told(pair)
    assert "A person told you to wrap up" in pack(pair.docs)
    assert "wrap up" not in pack(pair.manager)


def test_a_crash_or_a_restart_does_not_end_the_wrap_up_and_a_stop_does(pair: Pair) -> None:
    team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    _told(pair)
    pair.tmux.die(pair.docs.pane_id, 1)
    fleet_service.reap(pair.project)
    assert pair.now()["docs"].ended_by == "died" and _is_wrapping(pair)
    fleet_service.restart(pair.project, "docs")
    _at_rest(pair.now()["docs"], pair.tmux)
    assert _is_wrapping(pair)
    fleet_service.stop(pair.project, "docs", actor="user")
    assert not _is_wrapping(pair) and _board(pair) is not None, "its task is open"


# --- Stop, with agents running ---------------------------------------------------------------


def test_a_stop_of_a_manager_with_agents_running_says_the_two_ways(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, said = _run(pair.project, monkeypatch, "fleet", "stop", "docs")
    assert code != 0 and "1 agent running (coder-2): nothing was stopped" in said, said
    assert "wrap-up" in said and "--now" in said
    assert "their conversations are kept" in said and "open task" not in said
    assert pair.now()["docs"].ended_at is None
    fleet_service.pause_agent(pair.project, "docs")
    code, said = _run(pair.project, monkeypatch, "fleet", "stop", "docs")
    assert code != 0 and "nothing was stopped" in said, "paused, it is still their manager"
    assert pair.now()["docs"].paused_at is not None


def test_a_stop_of_a_manager_with_open_tasks_alone_says_the_two_ways(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet_service.stop(pair.project, "coder-2")
    task, _ = team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    team_service.add_task("the other's", session_ref=pair.now()["manager"].session_id)
    code, said = _run(pair.project, monkeypatch, "fleet", "stop", "docs")
    assert code != 0 and "docs has 1 open task: nothing was stopped" in said, said
    assert "To stop it now" in said and "fleet wrap-up" in said
    assert "its conversation is kept, and its open tasks stay on its board" in said
    fleet_service.wrap_up(pair.project, "docs", said_by_a_person=True)
    code, said = _run(pair.project, monkeypatch, "fleet", "stop", "docs")
    assert code != 0 and "docs is wrapping up, and has 1 open task" in said, said
    assert "fleet wrap-up" not in said and "quits by itself once it is done" in said
    assert pair.now()["docs"].ended_at is None
    code, said = _run(pair.project, monkeypatch, "fleet", "stop", "docs", "--now")
    assert code == 0 and pair.now()["docs"].ended_at is not None, said
    with store_session() as store:
        left = store.get_task(task.id)
    assert left is not None and (left.status, left.manager) == ("todo", "docs")


def test_a_manager_with_neither_agents_nor_open_tasks_stops_as_ever(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet_service.stop(pair.project, "coder-2")
    task, _ = team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    team_service.finish_task(task.id, session_ref=pair.docs.session_id)
    team_service.add_task("the other's", session_ref=pair.now()["manager"].session_id)
    assert fleet_service.leaves_agents(pair.project, "docs") is None
    code, said = _run(pair.project, monkeypatch, "fleet", "stop", "docs")
    assert code == 0 and pair.now()["docs"].ended_at is not None, said


def test_stop_now_stops_it_and_its_agents_and_leaves_its_tasks_on_its_board(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, _ = team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    team_service.claim_task(task.id, session_ref=pair.writer.session_id)
    _told(pair)
    code, said = _run(pair.project, monkeypatch, "fleet", "stop", "docs", "--now")
    assert code == 0 and said.index("stopped docs") < said.index("stopped coder-2"), said
    now = pair.now()
    assert {label for label, row in now.items() if row.ended_at is not None} == {"docs", "coder-2"}
    with store_session() as store:
        left = store.get_task(task.id)
    assert left is not None and (left.status, left.manager) == ("todo", "docs")
    board = _board(pair)
    assert board is not None and board.wrapping_since is None
    assert pair.nudged() == [], "nobody else has a part in it"
    assert now["coder-2"].session_id == pair.writer.session_id, "kept, to bring it back with"


def test_a_stop_is_as_ever_for_one_manager_and_for_any_other_agent(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert fleet_service.leaves_agents(pair.project, "coder-2") is None
    fleet_service.stop(pair.project, "coder-2")
    assert fleet_service.leaves_agents(pair.project, "docs") is None, "it leaves none"
    code, said = _run(pair.project, monkeypatch, "fleet", "stop", "docs")
    assert code == 0 and _board(pair) is None, said
    assert fleet_service.leaves_agents(pair.project, "manager") is None, "it is alone now"
    code, said = _run(pair.project, monkeypatch, "fleet", "stop", "manager")
    assert code == 0 and pair.now()["coder-1"].ended_at is None, said


def test_one_that_will_not_stop_is_named_and_the_rest_stop(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    second = pair.start("coder", spawned_by=pair.docs.session_id)
    now = fleet_service.stop

    def refuses(project: object, label: str, **how: object) -> object:
        if label == "coder-2":
            raise fleet_service.FleetError("tmux did not answer")
        return now(project, label, **how)  # type: ignore[arg-type]

    monkeypatch.setattr(fleet_service, "stop", refuses)
    done = fleet_service.stop_manager(pair.project, "docs")
    assert [receipt.agent.label for receipt in done.receipts] == ["docs", second.label]
    assert done.failed == (("coder-2", "tmux did not answer"),)


# --- a task for one that wraps up ------------------------------------------------------------


def test_only_a_person_gives_it_more_to_do(pair: Pair) -> None:
    fleet_service.add_manager(
        pair.project, "guide", "The guide", split_from="docs", brief="Chapter 3."
    )
    guide = pair.now()["guide"]
    _hears_its_start(guide, pair.project, pair.monkeypatch)
    fleet_service.wrap_up(pair.project, "guide")
    task, _ = team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    with pytest.raises(managers.NotYours, match="guide is wrapping up"):
        team_service.move_task(task.id, to="guide", session_ref=pair.docs.session_id)
    assert team_service.move_task(task.id, to="guide").manager == "guide"


# --- the captain asks the same ---------------------------------------------------------------


def _captain_stops(pair: Pair, said: str, label: str = "docs", *, confirm: bool = True) -> str:
    """The owner says ``said`` to the captain, which calls its stop with their words."""
    words.owner_said(said)
    return actions.stop(pair.project.id, label, confirm=confirm, utterance=said)


@pytest.mark.parametrize("said", ["let it finish first", "stop them now"])
def test_the_owners_word_to_the_captain_is_a_persons(said: str, pair: Pair) -> None:
    """The captain runs in a pane of the fleet, and is no manager of the project."""
    captain = pair.start("coder", label="helper")
    pair.monkeypatch.setenv("AISQUARE_FLEET_AGENT", captain.id)
    with pytest.raises(Refused):
        _captain_stops(pair, "stop docs")
    _captain_stops(pair, said)
    assert _is_wrapping(pair) or pair.now()["docs"].ended_at is not None


def _nothing_done(pair: Pair) -> bool:
    now = pair.now()
    return not _is_wrapping(pair) and all(now[one].ended_at is None for one in ("docs", "coder-2"))


QUESTION = "docs has 1 agent running (coder-2). Let it wrap up first, or stop it and them now?"


def test_news_that_is_no_managers_goes_to_one_that_stays(pair: Pair) -> None:
    """`docs` wraps up with an agent still at work, `manager` has none: `manager` is told."""
    fleet_service.stop(pair.project, "coder-1")
    helper = pair.start("coder", label="helper")
    _told(pair)
    task, _ = team_service.add_task("shared", cwd=pair.project.root)
    pair.read_all()
    team_service.finish_task(task.id, session_ref=helper.session_id)
    assert pair.nudged() == ["manager"]


def test_one_that_wrapped_up_comes_back_on_a_persons_word(pair: Pair) -> None:
    fleet_service.wrap_up(pair.project, "docs")
    for label in ("coder-2", "docs"):
        fleet_service.stop(pair.project, label, actor=wrap_up.ACTOR)
    fleet_service.tend_managers()
    _turn_of(pair.manager, "agent:wake")
    with pair.monkeypatch.context() as inside:
        inside.setenv("AISQUARE_FLEET_AGENT", pair.manager.id)
        code, said = _run(pair.project, inside, "fleet", "restart", "docs")
    assert code != 0 and "a person's decision" in said, said


@pytest.mark.parametrize("said", ["stop docs", "stop docs now", "Stop it.", "yes", "not now"])
def test_the_captain_asks_which_way_and_does_nothing(pair: Pair, said: str) -> None:
    for confirm in (False, True):
        with pytest.raises(Refused) as asked:
            _captain_stops(pair, said, confirm=confirm)
        assert str(asked.value) == QUESTION
        words.owner_said("what else is up?")  # closes the question: each is a first one
    assert _nothing_done(pair)


def test_the_owners_answer_stops_it_and_its_agents(pair: Pair) -> None:
    with pytest.raises(Refused, match="wrap up first, or stop"):
        _captain_stops(pair, "stop docs")
    with pytest.raises(Refused, match="wrap up first, or stop"):
        _captain_stops(pair, "yes")
    with pytest.raises(Refused, match="wrap up first, or stop"):
        _captain_stops(pair, "not now")
    assert _nothing_done(pair), "neither chooses"
    assert '"stopped": ["docs", "coder-2"]' in _captain_stops(pair, "stop them now")
    now = pair.now()
    assert now["docs"].ended_at is not None and now["coder-2"].ended_at is not None
    assert now["manager"].ended_at is None and now["coder-1"].ended_at is None


def test_the_captain_asks_too_where_only_tasks_are_open(pair: Pair) -> None:
    fleet_service.stop(pair.project, "coder-2")
    team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    with pytest.raises(Refused) as asked:
        _captain_stops(pair, "stop docs")
    assert str(asked.value) == ("docs has 1 open task. Let it wrap up first, or stop it now?")
    assert pair.now()["docs"].ended_at is None and not _is_wrapping(pair)
    _captain_stops(pair, "stop it now")
    assert pair.now()["docs"].ended_at is not None


@pytest.mark.parametrize("asked", [True, False])
def test_the_owner_has_it_wrap_up_by_the_captain(
    pair: Pair, monkeypatch: pytest.MonkeyPatch, asked: bool
) -> None:
    # The captain runs in its own window, and is no manager: the owner's words are the word.
    monkeypatch.setattr(managers, "asked_by_a_person", lambda *_: False)
    if asked:
        with pytest.raises(Refused, match="wrap up first, or stop"):
            _captain_stops(pair, "stop docs")
    _captain_stops(pair, "let it finish first" if asked else "wrap up docs")
    assert _is_wrapping(pair) and pair.nudged() == ["docs"]
    assert pair.now()["docs"].ended_at is None


@pytest.mark.parametrize(
    "said", ["no, leave docs running", "stop docs now but keep coder-2", "don't stop it now"]
)
def test_a_no_to_the_captain_does_nothing_and_closes_the_question(pair: Pair, said: str) -> None:
    with pytest.raises(Refused, match="wrap up first, or stop"):
        _captain_stops(pair, "stop docs")
    with pytest.raises(Refused, match="the owner said no"):
        _captain_stops(pair, said)
    with pytest.raises(Refused, match="wrap up first, or stop"):
        _captain_stops(pair, "now")
    assert _nothing_done(pair)


def test_an_answer_that_names_another_managers_agent_is_none(pair: Pair) -> None:
    with pytest.raises(Refused, match="wrap up first, or stop"):
        _captain_stops(pair, "stop docs")
    with pytest.raises(Refused, match="wrap up first, or stop"):
        _captain_stops(pair, "stop docs, coder-2 and coder-1 now")
    assert _nothing_done(pair)
    _captain_stops(pair, "stop docs and coder-2 now")
    assert pair.now()["coder-2"].ended_at is not None


def test_the_captain_stops_any_other_agent_as_it_did(pair: Pair) -> None:
    _captain_stops(pair, "stop coder-2", "coder-2")
    assert pair.now()["coder-2"].ended_at is not None
    _captain_stops(pair, "stop docs")
    assert pair.now()["docs"].ended_at is not None, "none of its agents runs: nothing to ask"
