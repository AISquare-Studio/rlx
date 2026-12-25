"""Adding a manager to a project from the command line (MM1): by a person's word alone, with a
name and its work; and the refusals that keep one manager, and its agents, off another's."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core.agent_adapters import transcripts
from aisquare.core.store import store_session
from aisquare.models import PROJECT_BOARD, FleetAgent, ProjectInfo, TurnMetric
from aisquare.services import fleet as fleet_service
from aisquare.services import managers
from aisquare.services import team as team_service
from tests.test_fleet_service import FakeTmux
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

__all__ = ["claude_box", "claude_on_path", "pair", "project", "repo", "tmux"]

pytestmark = pytest.mark.usefixtures("claude_box")


@pytest.fixture
def one(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> FleetAgent:
    """The project's one manager, up."""
    monkeypatch.delenv("CLAUDECODE", raising=False)
    return _started(project, tmux, monkeypatch, "manager")


@pytest.fixture(autouse=True)
def _starts_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """No agent runs here to take a first message, which a command waits for; a test may start
    more agents in a minute than the machine is let to; and its prompts come milliseconds apart,
    which a transcript is asked for by their time. What it does not hold it never will."""
    monkeypatch.setattr(transcripts, "_AS_NEAR", timedelta(milliseconds=1))
    monkeypatch.setattr(managers, "_sleep", lambda seconds: None)
    now = fleet_service.settings
    monkeypatch.setattr(
        fleet_service,
        "settings",
        lambda *a, **k: now(*a, **k).model_copy(
            update={"prompt_ack_seconds": 0.0, "max_agents_per_project": 20}
        ),
    )


def _run(project: ProjectInfo, monkeypatch: pytest.MonkeyPatch, *args: str) -> tuple[int, str]:
    monkeypatch.chdir(project.root)
    result = CliRunner().invoke(app, list(args), env={"COLUMNS": "240"})
    return result.exit_code, " ".join(result.output.split())


def _turn_of(row: FleetAgent, origin: str | None, *, over: bool = False) -> None:
    """``row``'s newest turn, started by ``origin``: a person's own words, where it says so."""
    now = datetime.now(tz=UTC)
    with store_session() as store:
        theirs = origin in ("human:typed", "human:tell")
        managers.prompt_came(store, row.session_id or "", now, agent_id=row.id, theirs=theirs)
        store.open_turn(
            TurnMetric(
                trace_id=f"trc_{origin}_{now.timestamp()}",
                session_id=row.session_id,
                project_id=row.project_id,
                started_at=now,
                arm="baseline",
                client_reason="disabled",
                origin=origin,
            )
        )
        if over:
            store.close_turn(row.session_id or "", ended_at=now)


def _boards(project: ProjectInfo) -> list[tuple[str, str | None]]:
    return [(board.name, board.work) for board in managers.boards(project)]


# --- by a person -------------------------------------------------------------------------------


def test_a_person_adds_a_manager_with_a_name_and_its_work(
    one: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    theirs, _ = team_service.add_task("fix the parser", session_ref=one.session_id)
    code, said = _run(
        project, monkeypatch, "fleet", "spawn", "manager", "--label", "docs",
        "--work", "The user guide\n\nAll of docs/, in plain words.",
    )  # fmt: skip
    assert code == 0, said
    assert "spawned docs" in said
    assert _boards(project) == [("manager", None), ("docs", "The user guide")]
    with store_session() as store:
        row = store.fleet_agent_by_label(project.id, "docs", live_only=True)
        old = store.fleet_agent_by_label(project.id, "manager", live_only=True)
        task = store.get_task(theirs.id)
        [told] = store.recent_events(project.id, limit=1)
        brief = store.manager_boards(project.id)[1].brief
    assert row is not None and old is not None and task is not None
    assert (row.role, row.manager) == ("manager", "docs")
    assert (old.manager, task.manager) == ("manager", "manager"), "all there was is the first's"
    assert brief == "The user guide\n\nAll of docs/, in plain words."
    assert (told.kind, told.manager, told.to_role) == ("note", PROJECT_BOARD, None)
    assert "docs was added" in told.text and "The user guide" in told.text


def test_the_new_manager_is_given_its_work_as_its_first_message(
    one: FleetAgent, project: ProjectInfo, tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _started(project, tmux, monkeypatch, "manager", label="docs", part=managers.part_of("x"))
    assert row.first_prompt is not None
    told = fleet_service.add_manager(project, "infra", "The CI", brief="Keep CI green.").agent
    assert (told.label, told.manager) == ("infra", "infra")
    assert _boards(project)[-1] == ("infra", "The CI")


@pytest.mark.parametrize(
    ("label", "why"),
    [
        ("managers", "means something else"),
        ("project", "means something else"),
        ("coder", "means something else"),
        ("Docs!", "not valid"),
        ("coder-1", "an agent is called 'coder-1' already"),
    ],
)
def test_a_name_no_manager_may_have(
    label: str, why: str, one: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet_service.spawn(project, "coder", label="coder-1", worktree=False)
    code, said = _run(
        project, monkeypatch, "fleet", "spawn", "manager", "--label", label, "--work", "x"
    )
    assert code != 0 and why in said, said
    assert _boards(project) == [], "refused before anything is written down"


def test_without_its_work_a_second_is_refused_as_ever_and_told_how(
    one: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    for more in ((), ("--label", "docs")):
        code, said = _run(project, monkeypatch, "fleet", "spawn", "manager", *more)
        assert code == 1 and "already has a manager" in said and "one per project" in said
        assert "--work" in said
    assert _boards(project) == []


def test_a_project_with_no_manager_starts_with_its_first(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, said = _run(
        project, monkeypatch, "fleet", "spawn", "manager", "--label", "docs", "--work", "x"
    )
    assert code == 1 and "has no manager yet" in said


def test_one_that_does_not_come_up_leaves_one_manager(
    one: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_: object, **__: object) -> None:
        raise fleet_service.FleetError("no room")

    monkeypatch.setattr(fleet_service, "_record", full)
    with pytest.raises(fleet_service.FleetError, match="no room"):
        fleet_service.add_manager(project, "docs", "The guide")
    assert not managers.several(project)


def test_a_stopped_one_is_started_again_by_its_name(pair: Pair) -> None:
    fleet_service.stop(pair.project, "docs")
    assert fleet_service.spawn(pair.project, "manager", label="docs").agent.manager == "docs"
    with pytest.raises(fleet_service.FleetError, match="no manager called 'guide'"):
        fleet_service.spawn(pair.project, "manager", label="guide")
    with pytest.raises(fleet_service.FleetError, match="already has a manager called manager"):
        fleet_service.spawn(pair.project, "manager")
    fleet_service.stop(pair.project, "manager")
    assert fleet_service.spawn(pair.project, "manager").agent.label == "manager"


# --- by an agent -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("origin", "over", "may"),
    [
        ("human:typed", False, True),
        ("human:tell", False, True),
        ("human:typed", True, False),
        ("agent:tell", False, False),
        ("agent:wake", False, False),
        ("human:wake", False, False),
        ("agent:continuation", False, False),
        (None, False, False),
    ],
)
def test_a_manager_adds_one_only_when_a_person_asked_it(
    origin: str | None,
    over: bool,
    may: bool,
    one: FleetAgent,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A manager never does it unasked (MM0, 8): only in the turn a person's message started."""
    _turn_of(one, "human:typed", over=True)
    _turn_of(one, origin, over=over)
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", one.id)
    code, said = _run(
        project, monkeypatch, "fleet", "spawn", "manager", "--label", "docs", "--work", "x",
        "--as", one.session_id or "",
    )  # fmt: skip
    assert (code == 0) is may, said
    assert may or "a person's decision" in said
    assert managers.several(project) is may


def test_no_other_agent_adds_one(
    one: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch, tmux: FakeTmux
) -> None:
    coder = _started(project, tmux, monkeypatch, "coder", spawned_by=one.session_id)
    _turn_of(coder, "human:typed")
    for env, as_session in (
        ({"AISQUARE_FLEET_AGENT": coder.id}, coder.session_id),
        ({"AISQUARE_FLEET_AGENT": coder.id}, one.session_id),
        ({"AISQUARE_FLEET_AGENT": coder.id}, None),
        ({"CLAUDECODE": "1"}, None),
        ({}, coder.session_id),
    ):
        with monkeypatch.context() as inside:
            for name, value in env.items():
                inside.setenv(name, value)
            args = ["fleet", "spawn", "manager", "--label", "docs", "--work", "x"]
            code, said = _run(project, inside, *args, *(["--as", as_session] if as_session else []))
        assert code == 1 and "a person's decision" in said, (env, as_session, said)
    assert _boards(project) == []


# --- off another's agents ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        ("fleet", "stop", "coder-2"),
        ("fleet", "stop", "docs"),
        ("fleet", "restart", "coder-2"),
        ("fleet", "switch", "coder-2"),
        ("fleet", "relabel", "coder-2", "other"),
        ("fleet", "tell", "coder-2", "do this"),
        ("note", "do this", "--to", "coder-2"),
        ("fleet", "stop", "--all"),
        ("fleet", "restart", "--all"),
        ("fleet", "pause"),
        ("fleet", "resume"),
        ("fleet", "shutdown", "--yes"),
        ("fleet", "spawn", "coder", "--manager", "docs"),
    ],
    ids=" ".join,
)
@pytest.mark.parametrize("who", ["manager", "coder-1"])
def test_one_manager_and_its_agents_leave_anothers_alone(
    who: str, command: tuple[str, ...], pair: Pair
) -> None:
    before = pair.now()
    with pair.monkeypatch.context() as inside:
        inside.setenv("AISQUARE_FLEET_AGENT", before[who].id)
        code, said = _run(pair.project, inside, *command)
    assert code == 1, said
    asks = "you are 'manager'" if who == "manager" else "coder-1 belongs to 'manager'"
    assert "docs" in said and asks in said, "whose it is, and who asks"
    after = pair.now()
    assert {label: row.id for label, row in after.items()} == {
        label: row.id for label, row in before.items()
    }
    assert all(row.ended_at is None for row in after.values()) and not pair.tmux.typed


def test_its_own_it_commands_as_ever(pair: Pair) -> None:
    with pair.monkeypatch.context() as inside:
        inside.setenv("AISQUARE_FLEET_AGENT", pair.docs.id)
        assert _run(pair.project, inside, "note", "do this", "--to", "coder-2")[0] == 0
        assert _run(pair.project, inside, "note", "what of the API?", "--to", "manager")[0] == 0
        assert _run(pair.project, inside, "fleet", "stop", "coder-2")[0] == 0
    assert pair.now()["coder-2"].ended_at is not None


@pytest.mark.parametrize("who", ["docs", "coder-2"])
@pytest.mark.parametrize("says", ["its session", "nothing"])
def test_an_agent_started_from_a_managers_window_is_that_managers(
    who: str, says: str, pair: Pair
) -> None:
    """Also with no ``--as``: a manager that leaves it out had its agent be no manager's, whose
    news woke every one of them."""
    row = pair.now()[who]
    named = ["--as", row.session_id or ""] if says == "its session" else []
    with pair.monkeypatch.context() as inside:
        inside.setenv("AISQUARE_FLEET_AGENT", row.id)
        code, said = _run(pair.project, inside, "fleet", "spawn", "tester", "--no-worktree", *named)
    assert code == 0 and "no manager's" not in said, said
    assert pair.now()["tester-1"].manager == "docs"


def test_a_person_is_never_limited(pair: Pair) -> None:
    for command in (
        ("note", "do this", "--to", "coder-2"),
        ("fleet", "tell", "coder-1", "do this"),
        ("fleet", "stop", "coder-2"),
        ("fleet", "stop", "docs"),
        ("fleet", "pause"),
    ):
        code, said = _run(pair.project, pair.monkeypatch, *command)
        assert code == 0, said


def test_no_command_is_limited_in_a_project_with_one_manager(
    one: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch, tmux: FakeTmux
) -> None:
    coder = _started(project, tmux, monkeypatch, "coder", label="coder-1")
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", coder.id)
    assert _run(project, monkeypatch, "fleet", "stop", "manager")[0] == 0


# --- off another's tasks -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "act",
    [
        lambda ref, me: team_service.claim_task(ref, session_ref=me),
        lambda ref, me: team_service.finish_task(ref, session_ref=me),
        lambda ref, me: team_service.review_task(ref, session_ref=me),
        lambda ref, me: team_service.block_task(ref, reason="x", session_ref=me),
        lambda ref, me: team_service.drop_task(ref, session_ref=me),
        lambda ref, me: team_service.reopen_task(ref, reason="x", session_ref=me),
        lambda ref, me: team_service.release_task(ref, session_ref=me),
        lambda ref, me: team_service.move_task(ref, to="project", session_ref=me),
    ],
    ids=["claim", "finish", "review", "block", "drop", "reopen", "release", "move"],
)
def test_no_one_changes_anothers_task(act: Callable[[str, str], object], pair: Pair) -> None:
    task, _ = team_service.add_task("the guide", session_ref=pair.docs.session_id)
    for who in (pair.manager, pair.coder):
        with pytest.raises(managers.NotYours, match="belongs to 'docs'"):
            act(task.id, who.session_id or "")
    assert team_service.show_task(task.id, session_ref=pair.coder.session_id).status == "todo"
    team_service.claim_task(task.id, session_ref=pair.writer.session_id)
    team_service.finish_task(task.id, session_ref=pair.writer.session_id)


def test_whoever_holds_a_task_finishes_it(pair: Pair) -> None:
    task, _ = team_service.add_task("the guide", session_ref=pair.manager.session_id)
    team_service.claim_task(task.id, session_ref=pair.coder.session_id)
    with store_session() as store:
        store.set_task_manager(task.id, "docs")
    team_service.finish_task(task.id, session_ref=pair.coder.session_id)
    done = team_service.show_task(task.id)
    assert (done.status, done.manager) == ("done", "docs")


# --- whose a new task and a new agent are ---------------------------------------------------------


def test_a_persons_task_goes_to_the_project_board_and_says_how_to_hand_it_on(pair: Pair) -> None:
    code, said = _run(pair.project, pair.monkeypatch, "task", "add", "tidy the README")
    assert code == 0 and "on the project board" in said and "task move" in said, said
    with store_session() as store:
        [task] = [t for t in store.team_tasks(pair.project.id) if t.title == "tidy the README"]
    assert task.manager == PROJECT_BOARD and pair.nudged() == []
    code, said = _run(
        pair.project, pair.monkeypatch, "task", "move", str(task.number), "--to", "docs"
    )
    assert code == 0 and "moved to docs" in said, said
    assert pair.nudged() == ["docs"], "it is told, and no other is"
    assert team_service.show_task(task.id).manager == "docs"
    code, said = _run(
        pair.project, pair.monkeypatch, "task", "add", "the index", "--manager", "docs"
    )
    assert code == 0 and "project board" not in said
    assert _run(pair.project, pair.monkeypatch, "task", "add", "x", "--manager", "nobody")[0] == 1


def test_a_manager_gives_no_task_to_another_and_takes_from_the_project_board(pair: Pair) -> None:
    task, _ = team_service.add_task("the API pages", session_ref=pair.manager.session_id)
    with pytest.raises(managers.NotYours, match="gives no task to another"):
        team_service.move_task(task.id, to="docs", session_ref=pair.manager.session_id)
    with pytest.raises(managers.NotYours):
        team_service.add_task("y", session_ref=pair.manager.session_id, manager="docs")
    team_service.move_task(task.id, to="project", session_ref=pair.manager.session_id)
    assert pair.nudged() == [], "it wakes nobody by itself"
    taken = team_service.move_task(task.id, to="docs", session_ref=pair.docs.session_id)
    assert taken.manager == "docs"


def test_a_task_being_worked_on_is_not_moved(pair: Pair) -> None:
    task, _ = team_service.add_task("the guide", session_ref=pair.docs.session_id)
    team_service.claim_task(task.id, session_ref=pair.writer.session_id)
    with pytest.raises(ValueError, match="being worked on"):
        team_service.move_task(task.id, to="manager")
    team_service.finish_task(task.id, session_ref=pair.writer.session_id)
    with pytest.raises(ValueError, match="only an open task"):
        team_service.move_task(task.id, to="manager")


def test_a_title_is_one_task_on_each_managers_board(pair: Pair) -> None:
    ours, new = team_service.add_task("write the tests", session_ref=pair.manager.session_id)
    theirs, also = team_service.add_task("write the tests", session_ref=pair.docs.session_id)
    assert new and also and ours.id != theirs.id
    for who, task in ((pair.manager, ours), (pair.docs, theirs), (pair.writer, theirs)):
        again, created = team_service.add_task("write the tests", session_ref=who.session_id)
        assert not created and again.id == task.id
    assert (ours.manager, theirs.manager) == ("manager", "docs")


def test_whose_a_new_agent_is(pair: Pair) -> None:
    task, _ = team_service.add_task("the guide", session_ref=pair.docs.session_id, role="coder")

    def spawned(*args: str) -> FleetAgent:
        code, said = _run(pair.project, pair.monkeypatch, "fleet", "spawn", *args, "--no-worktree")
        assert code == 0, said
        with store_session() as store:
            return max(store.fleet_agents(pair.project.id), key=lambda row: row.created_at)

    assert spawned("tester", "--manager", "docs").manager == "docs"
    assert spawned("coder", "--task", str(task.number)).manager == "docs", "its task's"
    assert spawned("reviewer").manager is None, "nobody said: every manager hears of it"
    code, said = _run(pair.project, pair.monkeypatch, "fleet", "spawn", "coder", "--manager", "x")
    assert code == 1 and "manager, docs" in said


# --- what the commands print ---------------------------------------------------------------


def test_each_reads_its_own_board_and_may_read_every_other(pair: Pair) -> None:
    team_service.add_task("fix the parser", session_ref=pair.manager.session_id)
    team_service.add_task("write the guide", session_ref=pair.docs.session_id)
    team_service.add_task("for anyone", cwd=pair.project.root)

    def titles(command: tuple[str, ...], who: FleetAgent | None, *more: str) -> set[str]:
        with pair.monkeypatch.context() as inside:
            if who is not None:
                inside.setenv("AISQUARE_FLEET_AGENT", who.id)
            code, said = _run(pair.project, inside, *command, *more)
        assert code == 0, said
        every = {"fix the parser", "write the guide", "for anyone"}
        return {title for title in every if title in said}

    ours, theirs, shared = "fix the parser", "write the guide", "for anyone"
    for command in (("board",), ("task", "list"), ("team", "log")):
        assert titles(command, None) == {ours, theirs, shared}, "a person sees all"
        assert titles(command, pair.docs) == {theirs, shared}
        assert titles(command, pair.coder) == {ours, shared}
        assert titles(command, pair.docs, "--manager", "manager") == {ours}
        assert titles(command, pair.docs, "--manager", "all") == {ours, theirs, shared}
        assert titles(command, None, "--manager", "project") == {shared}
        assert _run(pair.project, pair.monkeypatch, *command, "--manager", "x")[0] == 1


def test_a_board_read_is_of_one_board_when_asked(pair: Pair) -> None:
    done, _ = team_service.add_task("fix the parser", session_ref=pair.manager.session_id)
    team_service.finish_task(done.id, session_ref=pair.manager.session_id)
    team_service.add_task("write the guide", session_ref=pair.docs.session_id)
    team_service.add_note("the guide is half done", session_ref=pair.writer.session_id)
    for read in (
        team_service.board_read(project=pair.project, manager="docs"),
        team_service.board_read(project=pair.project, manager="docs", closed=False, sessions=()),
    ):
        assert [task.title for task in read.tasks] == ["write the guide"]
        assert {session.id for session in read.sessions} == {
            pair.docs.session_id,
            pair.writer.session_id,
        }
        assert {event.manager for event in read.events} == {"docs"}
        assert not read.closed
    whole = team_service.board_read(project=pair.project)
    assert len(whole.sessions) == 4 and len(whole.tasks) == 2


def test_a_persons_note_to_nobody_says_it_wakes_nobody(pair: Pair) -> None:
    code, said = _run(pair.project, pair.monkeypatch, "note", "lunch")
    assert code == 0 and "wakes none" in said and "manager, docs" in said, said
    code, said = _run(pair.project, pair.monkeypatch, "note", "stop", "--to", "docs")
    assert code == 0 and "wakes none" not in said
