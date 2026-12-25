"""Who hears of a task, a note and a closed board among several managers (MM1): one question,
asked of the whole life of each. Is it ever nobody? And is a manager ever woken for what is not
its own, or is over?"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from aisquare.core.store import ContextStore, store_session
from aisquare.models import PROJECT_BOARD, FleetAgent, ManagerBoard, ProjectInfo, TeamTask
from aisquare.services import briefs, managers
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests.test_managers_add import _run, _starts_at_once
from tests.test_managers_fleet import (
    Pair,
    _at_rest,
    _hears_its_start,
    _waits_for,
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
]

pytestmark = pytest.mark.usefixtures("claude_box")


def _persons_task(pair: Pair, title: str = "chapter 3") -> TeamTask:
    """A task a person adds at their own shell: on the project board, for a manager to take."""
    task, _ = team_service.add_task(title, cwd=pair.project.root)
    assert task.manager == PROJECT_BOARD
    pair.read_all()
    return task


def _whose(task: TeamTask) -> str | None:
    with store_session() as store:
        found = store.get_task(task.id)
    assert found is not None
    return found.manager


def _in_window(pair: Pair, row: FleetAgent, *command: str) -> str:
    """What ``command`` says, run in ``row``'s own window, where it is let."""
    with pair.monkeypatch.context() as inside:
        inside.setenv("AISQUARE_FLEET_AGENT", row.id)
        code, said = _run(pair.project, inside, *command)
    assert code == 0, said
    return said


def _nobodys(pair: Pair, **kw: object) -> FleetAgent:
    """A coder a person starts at their shell, for no manager."""
    row = pair.start("coder", **kw)
    assert row.manager is None
    pair.read_all()
    return row


# --- a task of the project board's becomes a manager's ---------------------------------------


@pytest.mark.parametrize("who", ["docs", "coder-2"])
@pytest.mark.parametrize("how", ["claim", "next"])
def test_a_claimed_task_is_the_claimants_managers(how: str, who: str, pair: Pair) -> None:
    task = _persons_task(pair)
    me = pair.now()[who].session_id
    if how == "claim":
        assert team_service.claim_task(task.id, session_ref=me).manager == "docs"
    else:
        taken = team_service.next_task(claim=True, session_ref=me, task_ref=task.id)
        assert taken is not None and taken.manager == "docs"
    assert _whose(task) == "docs"
    pair.read_all()
    team_service.review_task(task.id, session_ref=pair.writer.session_id)
    assert pair.nudged() == ["docs"]


def test_a_task_an_agent_is_started_for_is_its_managers(pair: Pair) -> None:
    task = _persons_task(pair)
    _in_window(pair, pair.docs, "fleet", "spawn", "coder", "--task", str(task.number))
    assert _whose(task) == "docs"
    [row] = [one for one in pair.now().values() if one.task_id == task.id]
    _hears_its_start(row, pair.project, pair.monkeypatch)
    _at_rest(row, pair.tmux)
    pair.read_all()
    team_service.finish_task(task.id, session_ref=row.session_id)
    assert pair.nudged() == ["docs"]


def test_a_person_starts_a_managers_agent_for_it(pair: Pair) -> None:
    task = _persons_task(pair)
    code, said = _run(
        pair.project,
        pair.monkeypatch,
        *("fleet", "spawn", "tester", "--manager", "docs", "--task", str(task.number)),
    )
    assert code == 0, said
    assert _whose(task) == "docs"


def test_no_agent_is_started_for_another_managers_task(pair: Pair) -> None:
    """A person named `docs` and a task of `manager`'s: its agent could not claim it."""
    task, _ = team_service.add_task("the API", session_ref=pair.manager.session_id)
    before = set(pair.now())
    number = str(task.number)
    code, said = _run(
        pair.project,
        pair.monkeypatch,
        *("fleet", "spawn", "tester", "--manager", "docs", "--task", number),
    )
    assert code != 0 and f"task move {number} --to docs" in said, said
    assert set(pair.now()) == before and _whose(task) == "manager"


def test_one_being_worked_on_is_finished_or_released_before_it_moves(pair: Pair) -> None:
    """What the refusal names is what the person can do: a task in hand is not moved."""
    task, _ = team_service.add_task("the API", session_ref=pair.manager.session_id)
    team_service.claim_task(task.id, session_ref=pair.coder.session_id)
    number = str(task.number)
    spawn = ("fleet", "spawn", "tester", "--manager", "docs", "--task", number)
    code, said = _run(pair.project, pair.monkeypatch, *spawn)
    assert code != 0 and "coder-1 is working on it" in said, said
    assert "finished or released" in said and "task move" not in said, said
    team_service.release_task(task.id)
    code, said = _run(pair.project, pair.monkeypatch, *spawn)
    assert code != 0 and f"task move {number} --to docs" in said, said
    code, said = _run(pair.project, pair.monkeypatch, "task", "move", number, "--to", "docs")
    assert code == 0, said
    code, said = _run(pair.project, pair.monkeypatch, *spawn)
    assert code == 0, said


def test_whoever_holds_it_is_told_to_ask_its_manager(pair: Pair) -> None:
    """`docs` works on a task of `manager`'s: it may finish it, and move it nowhere."""
    task, _ = team_service.add_task("the API", session_ref=pair.manager.session_id)
    with store_session() as store:
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE team_task SET status = 'doing', claimed_by = ? WHERE id = ?",
            (pair.docs.session_id, task.id),
        )
        store._conn.commit()  # type: ignore[attr-defined]
    with pair.monkeypatch.context() as inside:
        inside.setenv("AISQUARE_FLEET_AGENT", pair.docs.id)
        code, said = _run(
            pair.project, inside, "fleet", "spawn", "coder", "--task", str(task.number)
        )
    assert code != 0 and "ask 'manager'" in said and "task move" not in said, said


def test_a_start_leaves_a_task_another_manager_has_taken_meanwhile(pair: Pair) -> None:
    """Both start an agent for one task of the project board. The first agent claims it, and
    only then does the slower start look whose it is."""
    task = _persons_task(pair)
    starts = managers.started_for

    def late(store: ContextStore, read: TeamTask, agent: FleetAgent) -> TeamTask:
        with pair.monkeypatch.context() as its_own_window:
            its_own_window.setenv("AISQUARE_FLEET_AGENT", pair.coder.id)
            team_service.claim_task(task.id)
        assert _whose(task) == "manager"
        return starts(store, read, agent)

    pair.monkeypatch.setattr(managers, "started_for", late)
    said = _in_window(pair, pair.docs, "fleet", "spawn", "coder", "--task", str(task.number))
    assert _whose(task) == "manager"
    assert f"#{task.number} went to 'manager' at the same moment" in said, said
    assert "cannot claim it" in said and "`rlx fleet stop" in said, said
    pair.read_all()
    team_service.finish_task(task.id, session_ref=pair.coder.session_id)
    assert pair.nudged() == ["manager"]


def test_a_board_a_task_left_meanwhile_is_not_taken_back(pair: Pair) -> None:
    task = _persons_task(pair)
    with store_session() as store:
        assert store.set_task_manager(task.id, "docs", only_from=PROJECT_BOARD).manager == "docs"
        kept = store.set_task_manager(task.id, "manager", only_from=PROJECT_BOARD)
        assert (kept.manager, store.get_task(task.id)) == ("docs", kept)


def test_a_spawn_that_fails_takes_no_task(pair: Pair) -> None:
    task = _persons_task(pair)
    with pair.monkeypatch.context() as inside:

        def fails(*_: object, **__: object) -> None:
            raise fleet_service.FleetError("no window")

        inside.setattr(fleet_service, "_record", fails)
        inside.setenv("AISQUARE_FLEET_AGENT", pair.docs.id)
        code, _ = _run(pair.project, inside, "fleet", "spawn", "coder", "--task", str(task.number))
    assert code != 0 and _whose(task) == PROJECT_BOARD


def test_a_persons_claim_moves_no_task(pair: Pair) -> None:
    task, _ = team_service.add_task("the API", session_ref=pair.manager.session_id)
    team_service.claim_task(task.id)
    assert _whose(task) == "manager"
    ours = _persons_task(pair)
    team_service.claim_task(ours.id)
    assert _whose(ours) == PROJECT_BOARD, "a person's claim takes it for no manager"


# --- the whole life of a task: is it ever nobody? --------------------------------------------

MOVES: dict[str, Callable[[str, str | None], object]] = {
    "review": lambda ref, me: team_service.review_task(ref, session_ref=me),
    "done": lambda ref, me: team_service.finish_task(ref, session_ref=me),
    "blocked": lambda ref, me: team_service.block_task(ref, reason="x", session_ref=me),
    "reopened": lambda ref, me: team_service.reopen_task(ref, reason="x", session_ref=me),
}


@pytest.mark.parametrize("move", MOVES)
@pytest.mark.parametrize("writer", ["a person", "nobody's agent", "coder-2", "docs"])
@pytest.mark.parametrize("board", ["the project's", "docs", "nobody's"])
def test_every_move_of_a_task_is_heard(board: str, writer: str, move: str, pair: Pair) -> None:
    """With one manager each of these wakes it. With two it wakes whose the task is; on the
    project board, its writer's manager, or, where it has none, every manager with work."""
    me = _nobodys(pair) if writer == "nobody's agent" else pair.now().get(writer)
    if board == "docs":
        task, _ = team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    else:
        task = _persons_task(pair)
    if board == "nobody's":  # as an older release leaves one
        with store_session() as store:
            store._conn.execute(  # type: ignore[attr-defined]
                "UPDATE team_task SET manager = NULL WHERE id = ?", (task.id,)
            )
            store._conn.commit()  # type: ignore[attr-defined]
    if move == "reopened":
        with store_session() as store:
            store.set_task_status(task.id, "review")
    pair.read_all()
    MOVES[move](task.id, me.session_id if me is not None else None)
    heard = set(pair.nudged())
    if board == "docs":
        assert heard == ({"docs"} if writer != "docs" else set())
    elif writer == "docs":
        assert "docs" not in heard, "its own"
    elif writer == "coder-2":
        assert heard == {"docs"}
    else:
        assert heard == {"docs", "manager"}
    for name in heard:
        assert _waits_for(pair, name) is not None, "and it is there to read"


def test_what_is_no_managers_wakes_those_that_have_work(pair: Pair) -> None:
    """An idle manager is not woken for what every manager is told (MM0, 11)."""
    fleet_service.stop(pair.project, "coder-1")
    row = _nobodys(pair, label="helper")
    task = _persons_task(pair)
    team_service.finish_task(task.id, session_ref=row.session_id)
    assert pair.nudged() == ["docs"]
    pair.read_all()
    team_service.add_note("which one?", kind="question", session_ref=row.session_id)
    assert pair.nudged() == ["docs"]
    pair.read_all()
    pair.tmux.die(row.pane_id, 1)
    fleet_service.list_agents(pair.project)
    assert pair.nudged() == ["docs"], "and its crash"
    assert _waits_for(pair, "manager") is None


def test_what_is_no_managers_does_not_wait_for_a_stopped_one(pair: Pair) -> None:
    """`docs` was stopped with a task in hand, and `manager` has none: `manager` is told."""
    row = _nobodys(pair, label="helper")
    task, _ = team_service.add_task("the guide", session_ref=pair.docs.session_id)
    team_service.claim_task(task.id, session_ref=pair.writer.session_id)
    fleet_service.stop(pair.project, "coder-1")
    fleet_service.stop(pair.project, "docs")
    pair.read_all()
    team_service.finish_task(_persons_task(pair).id, session_ref=row.session_id)
    assert pair.nudged() == ["manager"]


def test_a_persons_post_that_names_nobody_still_wakes_nobody(pair: Pair) -> None:
    for kind in ("note", "decision", "result", "question"):
        team_service.add_note("lunch", kind=kind, cwd=pair.project.root)
    assert pair.nudged() == []


@pytest.mark.parametrize("who", ["a person", "coder-2", "nobody's agent"])
@pytest.mark.parametrize("board", ["the project's", "docs", "a closed one"])
def test_a_brief_that_sends_a_task_back_is_heard(board: str, who: str, pair: Pair) -> None:
    """Correcting a brief reopens its finished tasks, in a write of its own."""
    writer = pair.writer.session_id if who == "coder-2" else None
    if who == "nobody's agent":
        writer = _nobodys(pair, label="helper").session_id
    adder = pair.docs.session_id if board != "the project's" else None
    task, _ = team_service.add_task("the page", session_ref=adder, cwd=pair.project.root)
    brief = briefs.create("Launch", ["it says when"], cwd=pair.project.root)
    briefs.link(brief.id, task.id, ["R1"], cwd=pair.project.root)
    with store_session() as store:
        store.set_task_status(task.id, "review")
    if board == "a closed one":
        with store_session() as store:
            store.set_task_status(task.id, "done")
        _third(pair)
        if who != "coder-2":
            fleet_service.stop(pair.project, "coder-2")
        fleet_service.stop(pair.project, "docs")
        with store_session() as store:
            store.close_manager_board(pair.project.id, "docs", datetime.now(tz=UTC))
    pair.read_all()
    changes = {"R1": "it says when and where"}
    briefs.update(brief.id, changes=changes, session_ref=writer, cwd=pair.project.root)
    heard = set(pair.nudged())
    if board == "docs" or (who == "coder-2" and board == "the project's"):
        assert heard == {"docs"}
    else:
        assert (heard and "docs" not in heard) or heard == {"manager", "docs"}
    if board == "a closed one":
        assert _whose(task) == PROJECT_BOARD


@pytest.mark.parametrize("named", [True, False])
def test_a_tester_started_for_a_review_on_the_project_board_picks_it_up(
    named: bool, pair: Pair
) -> None:
    task = _persons_task(pair)
    team_service.claim_task(task.id)
    team_service.review_task(task.id)
    _in_window(pair, pair.docs, "fleet", "spawn", "tester", "--task", str(task.number))
    [tester] = [one for one in pair.now().values() if one.task_id == task.id]
    _hears_its_start(tester, pair.project, pair.monkeypatch)
    assert (tester.manager, _whose(task)) == ("docs", "docs")
    picked = team_service.next_task(
        role="tester",
        status="review",
        session_ref=tester.session_id,
        task_ref=task.id if named else None,
    )
    assert picked is not None and picked.id == task.id


def test_news_that_is_no_managers_reaches_all_of_them_when_none_has_work(pair: Pair) -> None:
    for label in ("coder-1", "coder-2"):
        fleet_service.stop(pair.project, label)
    task = _persons_task(pair)
    pair.read_all()
    with store_session() as store:
        assert managers.at_work(store, pair.project.id) == ["manager", "docs"]
    team_service.block_task(task.id, reason="no key")
    assert sorted(pair.nudged()) == ["docs", "manager"]


def test_the_last_board_stays_open_when_every_manager_is_stopped(pair: Pair) -> None:
    """Both done with at the same look, as after a stop of the whole fleet."""
    with pair.monkeypatch.context() as inside:
        inside.setattr(managers, "settle", lambda *_: [])
        for label in ("coder-1", "coder-2", "docs", "manager"):
            fleet_service.stop(pair.project, label)
    assert len(managers.boards(pair.project)) == 2
    fleet_service.tend_managers()
    assert len(managers.boards(pair.project)) == 1


# --- a closed board ----------------------------------------------------------------------------


def _third(pair: Pair) -> FleetAgent:
    now = datetime.now(tz=UTC)
    board = ManagerBoard(
        project_id=pair.project.id, name="api", board_id=pair.project.id, added_at=now
    )
    with store_session() as store:
        store.open_manager_boards(None, board)
    return pair.start("manager", label="api", manager="api")


def _close_docs(pair: Pair) -> None:
    for label in ("docs", "coder-2"):
        fleet_service.stop(pair.project, label)
    fleet_service.tend_managers()
    assert "docs" not in [board.name for board in managers.boards(pair.project)]


def test_a_task_reopened_after_its_board_closed_goes_to_the_project_board(pair: Pair) -> None:
    task, _ = team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    team_service.finish_task(task.id, session_ref=pair.writer.session_id)
    _third(pair)
    _close_docs(pair)
    pair.read_all()
    assert team_service.reopen_task(task.id, reason="a typo").manager == PROJECT_BOARD
    assert pair.nudged() == ["manager"], "the one with work"
    assert _whose(task) == PROJECT_BOARD


def test_open_work_an_older_release_left_on_a_closed_board_is_said_once(pair: Pair) -> None:
    task, _ = team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    team_service.finish_task(task.id, session_ref=pair.writer.session_id)
    _third(pair)
    _close_docs(pair)
    with store_session() as store:  # 0.10.6 reopens it, and knows no boards
        store.reopen_task(task.id)
    pair.read_all()
    fleet_service.tend_managers()
    assert _whose(task) == PROJECT_BOARD
    assert pair.nudged() == ["manager"]
    with store_session() as store:
        said = [e.text for e in store.recent_events(pair.project.id, limit=9) if e.kind == "watch"]
    assert len(said) == 1 and f"#{task.number}" in said[0]
    pair.read_all()
    fleet_service.tend_managers()
    assert pair.nudged() == [], "once"


def test_with_one_manager_left_a_reopened_task_is_the_next_ones_to_see(pair: Pair) -> None:
    task, _ = team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    team_service.finish_task(task.id, session_ref=pair.writer.session_id)
    _close_docs(pair)
    pair.read_all()
    team_service.reopen_task(task.id, reason="a typo")
    assert pair.nudged() == ["manager"]
    _third(pair)
    assert _whose(task) == "manager", "never on a board that nobody reads"


@pytest.mark.parametrize(("added", "whose"), [("api", "manager"), ("docs", "docs")])
def test_open_work_an_older_release_left_goes_with_the_next_manager_added(
    added: str, whose: str, pair: Pair
) -> None:
    """0.10.6 reopened it while one manager was left, which no net looks at. Another added: it
    is the first's, as all its project is; `docs` itself back: it has its own again."""
    task, _ = team_service.add_task("chapter 3", session_ref=pair.docs.session_id)
    team_service.finish_task(task.id, session_ref=pair.writer.session_id)
    _close_docs(pair)
    now = datetime.now(tz=UTC)
    board = ManagerBoard(
        project_id=pair.project.id, name=added, board_id=pair.project.id, added_at=now
    )
    with store_session() as store:
        store.reopen_task(task.id)
        store.open_manager_boards(None, board)
    assert _whose(task) == whose


def test_an_agent_started_again_after_its_board_closed_is_heard(pair: Pair) -> None:
    _third(pair)
    _close_docs(pair)
    row = fleet_service.restart(pair.project, "coder-2").started
    _hears_its_start(row, pair.project, pair.monkeypatch)
    _at_rest(row, pair.tmux)
    pair.read_all()
    team_service.add_note("done", kind="result", session_ref=row.session_id)
    assert pair.nudged() == ["manager"], "the one with work"


def test_the_manager_that_is_left_starts_from_now(pair: Pair) -> None:
    """The closed board's old news is history, not unread: the one left is not woken for it, nor
    is its own news behind it. What was unread of its own still is."""
    for n in range(12):
        team_service.add_note(f"old {n}", kind="result", session_ref=pair.writer.session_id)
    own = team_service.add_note("ours", kind="result", session_ref=pair.coder.session_id)
    named = team_service.add_note("for you", session_ref=pair.docs.session_id, to_role="manager")
    pair.tmux.typed.clear()
    _close_docs(pair)
    with store_session() as store:
        session = store.get_session(pair.manager.session_id or "")
        assert session is not None
        found = team_service.pending_wake(store, session).now
    assert found is not None and found.seq == own.seq
    told = team_service.hook_prompt_heartbeat(pair.manager.session_id or "", pair.project.root)
    assert "ours" in told and "for you" in told and "old " not in told
    assert own.seq < named.seq
    pair.read_all()
    assert _waits_for(pair, "manager") is None
    fleet_service.tend_managers()
    assert pair.nudged() == []


def test_a_closed_board_wakes_the_one_left_for_nothing(pair: Pair) -> None:
    for n in range(3):
        team_service.add_note(f"old {n}", kind="result", session_ref=pair.writer.session_id)
    pair.tmux.typed.clear()
    _close_docs(pair)
    assert _waits_for(pair, "manager") is None and pair.nudged() == []
    team_service.add_note("new", kind="result", session_ref=pair.coder.session_id)
    assert pair.nudged() == ["manager"] and _waits_for(pair, "manager") == "result"


def test_opened_again_its_own_manager_reads_what_it_had_not(pair: Pair) -> None:
    team_service.add_note("unread", kind="result", session_ref=pair.writer.session_id)
    _close_docs(pair)
    row = fleet_service.restart(pair.project, "docs").started
    with store_session() as store:
        page = store.events_since(
            pair.project.id, 0, managers=("docs", PROJECT_BOARD), closed_boards=False, limit=200
        )
    assert row.manager == "docs" and "unread" in [event.text for event in page]


@pytest.mark.parametrize("others", [1, 2])
def test_a_note_to_a_closed_manager_says_so_and_whom_to_write_to(others: int, pair: Pair) -> None:
    """Whoever is left reads it at its next prompt; it wakes nobody."""
    if others == 2:
        _third(pair)
    for label in ("coder-2", "docs"):
        fleet_service.stop(pair.project, label)
    code, said = _run(pair.project, pair.monkeypatch, "note", "Up.", "--to", "docs")
    assert code == 0 and "docs has stopped, and its board is closed" in said, said
    left = " or ".join(one.name for one in managers.boards(pair.project)) or "manager"
    assert f"write to {left}" in " ".join(said.split()), said


def test_a_note_to_all_managers_names_the_one_that_is_left(pair: Pair) -> None:
    for label in ("coder-2", "docs"):
        fleet_service.stop(pair.project, label)
    code, said = _run(pair.project, pair.monkeypatch, "note", "Up.", "--to", "managers")
    assert code == 0 and "one manager is left: write to manager" in " ".join(said.split()), said


def test_a_project_that_never_had_two_is_told_nothing_of_it(project: ProjectInfo) -> None:
    for to in ("docs", "managers", "someone"):
        note = team_service.add_note("Up.", to_role=to, cwd=project.root)
        assert team_service.unheard(note) is None
