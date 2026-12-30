"""Several managers in one project (MM1): whose a row is, what each reads, what wakes whom."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core.store import SCHEMA_VERSION, SqliteStore, _migrate, _run_step, store_session
from aisquare.models import (
    PROJECT_BOARD,
    FleetAgent,
    ManagerBoard,
    ProjectInfo,
    TeamEvent,
    TeamSession,
    TeamTask,
)
from aisquare.services import managers

T0 = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)
P = "prj_a"
_counter = iter(range(1, 100_000))


def _project(root: Path, project_id: str = P) -> ProjectInfo:
    project = ProjectInfo(id=project_id, root=root)
    with store_session() as store:
        store.ensure_project(project)
    return project


def _row(
    label: str,
    role: str = "coder",
    *,
    project: str = P,
    board: str | None = None,
    session: str | None = None,
    ended: bool = False,
    **over: object,
) -> FleetAgent:
    """One fleet row with its session, as a spawn records them; its session is ``ses-<label>``."""
    n = next(_counter)
    at = T0 + timedelta(seconds=n)
    session = session or f"ses-{label}"
    board = board or project
    with store_session() as store:
        store.upsert_session(
            TeamSession(id=session, project_id=board, role=role, started_at=at, last_seen_at=at)
        )
        agent = store.upsert_fleet_agent(
            FleetAgent.model_validate(
                {
                    "id": f"agt_{n:05d}",
                    "project_id": project,
                    "label": label,
                    "role": role,
                    "binary": "claude",
                    "tmux_socket": "asq",
                    "pane_id": f"%{n}",
                    "session_id": session,
                    "cwd": Path("/w"),
                    "created_at": at,
                    "board": board,
                    **over,
                }
            )
        )
        if ended:
            store.end_fleet_agent(agent.id, exit_status=0, ended_by="stopped")
        return agent


def _task(key: str, *, by: str | None = None, board: str = P, **over: object) -> TeamTask:
    with store_session() as store:
        task, _ = store.upsert_task(
            TeamTask.model_validate(
                {
                    "id": f"tsk_{key}",
                    "project_id": board,
                    "key": key,
                    "title": key,
                    "created_by": by,
                    "created_at": T0,
                    "updated_at": T0,
                    **over,
                }
            )
        )
    return task


def _board(name: str, *, project: str = P, board: str | None = None) -> ManagerBoard:
    return ManagerBoard(
        project_id=project, name=name, board_id=board or project, added_at=T0, added_by="user"
    )


def _add_docs(*, project: str = P, board: str | None = None) -> None:
    with store_session() as store:
        store.open_manager_boards(
            _board("manager", project=project, board=board),
            _board("docs", project=project, board=board),
        )


def _owner(kind: str, **said: str | None) -> str | None:
    with store_session() as store:
        return managers.owner_of_event(store, P, kind, **said)


@pytest.fixture
def one(tmp_path: Path) -> ProjectInfo:
    """A project with its one manager, a coder, a task of each and an event."""
    project = _project(tmp_path / "a")
    _row("manager", "manager")
    _row("coder-1", spawned_by="ses-manager")
    _task("first", by="ses-manager")
    with store_session() as store:
        store.add_team_event(
            TeamEvent(id="evt_0", project_id=P, session_id="ses-coder-1", text="hi", created_at=T0)
        )
    return project


# --- the store ---------------------------------------------------------------------------------


def test_the_step_is_v52_only_adds_and_is_idempotent() -> None:
    from tests.test_store import _built, _shape

    added = _built(52) - _built(51)
    assert _built(51) < _built(52)
    assert {name for kind, name in added if kind == "table"} == {"manager_board"}
    assert {name for kind, name in added if kind == "column" and "manager_board" not in name} == {
        "team_task.manager",
        "team_event.manager",
        "fleet_agent.manager",
    }
    conn = sqlite3.connect(":memory:")
    try:
        for step in (*range(52), 51):
            _run_step(conn, step)
        assert _shape(conn) == _built(52)
        triggers = {
            name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
        }
        assert "team_task_manager" in triggers
    finally:
        conn.close()


def test_a_store_that_has_todays_v52_ends_up_as_a_new_one() -> None:
    """A store in use got v52 on 2026-12-24, before its release, so the step is as good as
    released. Its text that day is kept (``fixtures/store_schemas``): that store, opened by this
    build, has the schema of a store this build makes, SQL and all. A change to v52 itself fails
    here, as no store that has it would ever get the change: a later step brings it, as v55 has
    another trigger for the agents in the place of v52's."""
    kept = Path(__file__).parent / "fixtures" / "store_schemas" / "v52_in_use_2026-12-24.sql"

    def schema(conn: sqlite3.Connection) -> list[tuple[str, ...]]:
        found = conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master").fetchall()
        return sorted((kind, name, table, sql or "") for kind, name, table, sql in found)

    in_use, new = sqlite3.connect(":memory:"), sqlite3.connect(":memory:")
    try:
        for step in range(51):
            _run_step(in_use, step)
        in_use.executescript(kept.read_text(encoding="utf-8"))
        in_use.execute("PRAGMA user_version = 52")
        for conn in (in_use, new):
            _migrate(conn)
        assert schema(in_use) == schema(new)
        assert in_use.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
    finally:
        in_use.close()
        new.close()


def test_with_one_manager_nothing_says_whose_a_row_is(one: ProjectInfo) -> None:
    """Not on a row, not in its JSON, and no board is written down."""
    with store_session() as store:
        [task] = store.team_tasks(P)
        [event] = store.events_since(P, 0)
        agents = store.fleet_agents(P)
        assert store.manager_boards(P) == [] and store.board_managers(P) == []
        assert managers.seat_of(store, "ses-manager") is None
        assert managers.seat_of(store, "ses-coder-1") is None
    assert not managers.several(one)
    assert (task.manager, event.manager, {a.manager for a in agents}) == (None, None, {None})
    for row in (task, event, *agents):
        assert "manager" not in row.model_dump(mode="json")
    assert "manager" not in event.as_envelope().payload
    assert _owner("result", session_id="ses-coder-1") is None


def test_adding_a_second_gives_all_there_is_to_the_first(one: ProjectInfo) -> None:
    _add_docs()
    _row("docs", "manager", manager="docs")
    with store_session() as store:
        [task] = store.team_tasks(P)
        [event] = store.events_since(P, 0)
        owners = {a.label: a.manager for a in store.fleet_agents(P)}
    assert [board.name for board in managers.boards(one)] == ["manager", "docs"]
    assert managers.several(one)
    assert (task.manager, event.manager) == ("manager", "manager")
    assert owners == {"manager": "manager", "coder-1": "manager", "docs": "docs"}
    assert task.model_dump(mode="json")["manager"] == "manager"


def test_on_a_shared_board_only_the_projects_own_rows_are_given(tmp_path: Path) -> None:
    """Under a hub: another project's agents write on the same board, and are nobody's there."""
    _project(tmp_path / "a")
    _project(tmp_path / "b", "prj_b")
    _project(tmp_path / "hub", "prj_hub")
    _row("manager", "manager", board="prj_hub")
    _row("manager", "manager", project="prj_b", board="prj_hub", session="ses-b")
    _task("ours", by="ses-manager", board="prj_hub")
    _task("theirs", by="ses-b", board="prj_hub")
    _add_docs(board="prj_hub")
    late = _task("late", by="ses-b", board="prj_hub")
    with store_session() as store:
        owners = {task.key: task.manager for task in store.team_tasks("prj_hub")}
        theirs = managers.owner_of_event(store, "prj_hub", "result", session_id="ses-b")
        ours = managers.owner_of_event(store, "prj_hub", "result", session_id="ses-manager")
    assert owners == {"ours": "manager", "theirs": None, "late": None}
    assert (late.manager, theirs, ours) == (None, None, "manager")


def test_back_to_one_the_next_second_finds_everything_where_it_was(one: ProjectInfo) -> None:
    """docs closes: what is written then says nobody; it opens again: that is `manager`'s, and
    docs has what it had."""
    _add_docs()
    _row("docs", "manager", manager="docs")
    _task("docs-1", by="ses-docs")
    with store_session() as store:
        assert store.close_manager_board(P, "docs", T0)
        assert not store.close_manager_board(P, "docs", T0), "closed once"
    alone = _task("alone", by="ses-manager")
    assert alone.manager is None and not managers.several(one)
    with store_session() as store:
        store.open_manager_boards(None, _board("docs"))
        owners = {task.key: task.manager for task in store.team_tasks(P)}
    assert owners == {"first": "manager", "docs-1": "docs", "alone": "manager"}


# What an older release writes names no manager: the triggers say whose it is.


def test_a_row_that_names_no_manager_gets_the_one_it_goes_on_from(one: ProjectInfo) -> None:
    _add_docs()
    _row("docs", "manager", manager="docs")
    _row("writer", spawned_by="ses-docs", ended=True)
    with store_session() as store:
        found = {a.label: a.manager for a in store.fleet_agents(P)}
    assert found["writer"] == "docs", "by who started it"
    # A restart by the other manager, in its own session: the session it goes on with wins.
    again = _row("writer", session="ses-writer", spawned_by="ses-manager", ended=True)
    # A fresh one a person started: by its label.
    fresh = _row("writer", session="ses-new", spawned_by="user")
    # A restarted manager an older release labels `manager`: still the one it was.
    unknown = _row("stray", spawned_by="user")
    with store_session() as store:
        rows = {a.id: a.manager for a in store.fleet_agents(P)}
        store.end_fleet_agent(
            next(a.id for a in store.fleet_agents(P) if a.label == "docs"), ended_by="stopped"
        )
    assert (rows[again.id], rows[fresh.id], rows[unknown.id]) == ("docs", "docs", None)
    relabelled = _row("docs-back", "manager", session="ses-docs")
    with store_session() as store:
        row = store.get_fleet_agent(relabelled.id)
    assert row is not None and row.manager == "docs"


DOCS, OTHER = "5f0c1a2b-1111-4222-8333-444444444444", "9d8e7f60-1111-4222-8333-444444444444"


@pytest.fixture
def real_ids(one: ProjectInfo) -> ProjectInfo:
    """The same project once docs has joined, each manager in a session with a real one's id, and
    a writer of docs."""
    _add_docs()
    with store_session() as store:
        was = next(a.id for a in store.fleet_agents(P) if a.label == "manager")
        store.end_fleet_agent(was, ended_by="stopped")
    _row("manager", "manager", session=OTHER, manager="manager")
    _row("docs", "manager", session=DOCS, manager="docs")
    _row("writer", session="7a7a7a7a-0001", manager="docs", ended=True)
    return one


@pytest.mark.parametrize(
    ("spawned_by", "whose"),
    [
        (DOCS[:8], "docs"),
        (OTHER[:8], "manager"),
        (DOCS[:3], "docs"),
        ("7a7a7a7a", "docs"),  # an agent of docs that starts another
        (DOCS, "docs"),
        ("5f0c1a2c", None),  # no session's
        ("%", None),  # no pattern: read as it is
        ("user", None),
    ],
)
def test_a_starter_written_by_the_start_of_its_id_is_the_one_it_means(
    real_ids: ProjectInfo, spawned_by: str, whose: str | None
) -> None:
    """rlx up to 0.10.6 writes who starts an agent as it was given, the eight characters every
    agent is told to go by. On a project with several managers such an agent was nobody's after
    the next update: its question woke the wrong manager, and its own one's stop left it."""
    assert _stored(_row("helper", spawned_by=spawned_by)).manager == whose


def test_the_start_of_an_id_that_could_mean_two_managers_means_none(real_ids: ProjectInfo) -> None:
    """Ids that begin alike are no wonder where they begin with the time, as Codex's do."""
    _row("early", session="019a2b3c-0001", manager="docs", ended=True)
    assert _stored(_row("a", spawned_by="019a2b3c")).manager == "docs"
    _row("early", session="019a2b3c-0002", manager="docs")
    assert _stored(_row("b", spawned_by="019a2b3c")).manager == "docs", "either is docs'"
    _row("late", session="019a2b3c-0003", manager="manager")
    assert _stored(_row("c", spawned_by="019a2b3c")).manager is None, "two managers'"
    assert _stored(_row("d", spawned_by="019a2b3c-0003")).manager == "manager", "the whole id"
    _row("stray", session="028b3c4d-0001")
    _row("own", session="028b3c4d-0002", manager="docs")
    assert _stored(_row("e", spawned_by="028b3c4d")).manager is None, "or an agent of nobody's"


def test_who_starts_an_agent_comes_before_its_label_by_a_short_id_too(
    real_ids: ProjectInfo,
) -> None:
    again = _row("writer", session="ses-new", spawned_by=OTHER[:8])
    assert _stored(again).manager == "manager"


def _stored(agent: FleetAgent) -> FleetAgent:
    """``agent`` as the store has it, whatever a trigger wrote into it."""
    with store_session() as store:
        row = store.get_fleet_agent(agent.id)
    assert row is not None
    return row


@pytest.mark.parametrize("stamped", [52, SCHEMA_VERSION], ids=["v52", "anothers-v55"])
def test_the_update_gives_an_agent_left_with_nobody_to_its_manager(stamped: int) -> None:
    """A store that has v52 of 2026-12-24 left the agents that 0.10.6 started by a short id with
    nobody. v55 gives each to its manager, with what it started and what goes on from it; one
    that nothing tells of stays as it is, as does one whose manager's board is closed. So does a
    store that another branch's step of that number has stamped."""
    kept = Path(__file__).parent / "fixtures" / "store_schemas" / "v52_in_use_2026-12-24.sql"
    conn = sqlite3.connect(":memory:", isolation_level=None)

    def put(label: str, session: str, by: str, role: str = "coder", owner: str = "") -> None:
        conn.execute(
            "INSERT INTO fleet_agent (id, project_id, label, role, binary, tmux_socket, pane_id, "
            "session_id, cwd, worktree, spawned_by, created_at, manager) VALUES "
            "(?, 'prj', ?, ?, 'claude', 'asq', '%1', ?, '/w', 0, ?, ?, NULLIF(?, ''))",
            (f"agt-{next(_counter):05d}", label, role, session, by, str(next(_counter)), owner),
        )

    def whose() -> dict[str, str | None]:
        return dict(conn.execute("SELECT label, manager FROM fleet_agent").fetchall())

    try:
        for step in range(51):
            _run_step(conn, step)
        conn.executescript(kept.read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO project (id, name, root, created_at) VALUES ('prj', 'w', '/w', '2026')"
        )
        conn.executemany(
            "INSERT INTO manager_board (project_id, name, board_id, added_at, closed_at) "
            "VALUES ('prj', ?, 'prj', '2026', ?)",
            [("manager", None), ("docs", None), ("gone", "2026")],
        )
        put("manager", OTHER, "user", "manager", "manager")
        put("docs", DOCS, "user", "manager", "docs")
        put("gone", "0b0b0b0b-0001", "user", "manager", "gone")
        put("helper", "11111111-0001", DOCS[:8])
        put("helper again", "11111111-0001", "user")  # restarted by a person
        put("its own", "22222222-0001", "11111111-0001")
        put("its own by a short id", "33333333-0001", "22222222")
        put("of the one that has gone", "44444444-0001", "0b0b0b0b")
        put("a person's", "55555555-0001", "user")
        put("bossman", "66666666-0001", DOCS[:8], "bossman")
        put("the other's", "77777777-0001", OTHER)
        before = whose()
        conn.execute(f"PRAGMA user_version = {stamped}")
        _migrate(conn)
        after = whose()
        put("new", "88888888-0001", DOCS[:8])
        assert whose() == after | {"new": "docs"}, "and the next one is its manager's at once"
        after = whose()
        _run_step(conn, 54)
        assert whose() == after, "a second time it changes nothing"
    finally:
        conn.close()

    given = {"helper", "helper again", "its own", "its own by a short id"}
    assert {label for label in before if before[label] is None} == given | {
        "of the one that has gone",
        "a person's",
        "bossman",
    }
    assert after == before | dict.fromkeys(given | {"new"}, "docs")


def test_a_task_that_names_no_manager_is_its_adders_and_a_persons_is_the_projects(
    one: ProjectInfo,
) -> None:
    _add_docs()
    _row("docs", "manager", manager="docs")
    _row("writer", manager="docs")
    _row("stray")
    assert _task("a", by="ses-docs").manager == "docs"
    assert _task("b", by="ses-writer").manager == "docs"
    assert _task("c").manager == PROJECT_BOARD
    assert _task("d", by="ses-stray").manager is None, "nobody's, so everyone's"
    assert _task("e", manager="manager").manager == "manager", "as its writer said"


def test_a_brief_that_reopens_a_task_says_so_on_the_tasks_board(one: ProjectInfo) -> None:
    _add_docs()
    task = _task("t", manager="docs", status="review")
    with store_session() as store:
        assert isinstance(store, SqliteStore)
        event = store._insert_event(
            TeamEvent(
                id="evt_r", project_id=P, kind="task_reopened", text="x", task_id=task.id,
                created_at=T0,
            )
        )  # fmt: skip
        store._conn.commit()
        stored = store.get_event(event.id)
    assert stored is not None and stored.manager == "docs"


# --- whose board an event goes on ------------------------------------------------------------


@pytest.fixture
def two(one: ProjectInfo) -> ProjectInfo:
    """`manager` with coder-1 and task `first`; `docs` with `writer` and task `docs-1`."""
    _add_docs()
    _row("docs", "manager", manager="docs")
    _row("writer", spawned_by="ses-docs")
    _task("docs-1", by="ses-docs")
    return one


@pytest.mark.parametrize(
    ("said", "board"),
    [
        # An agent's news is its manager's, whatever it is.
        ({"kind": "result", "session_id": "ses-writer"}, "docs"),
        ({"kind": "question", "session_id": "ses-coder-1"}, "manager"),
        ({"kind": "limited", "session_id": "ses-writer"}, "docs"),
        # `manager`, from an agent, is its own; so is its manager's name.
        ({"kind": "note", "session_id": "ses-writer", "to_role": "manager"}, "docs"),
        ({"kind": "note", "session_id": "ses-writer", "to_role": " Docs "}, "docs"),
        ({"kind": "note", "session_id": "ses-docs", "to_role": "docs"}, "docs"),
        # One that names another manager, or all, is on the board they share.
        ({"kind": "note", "session_id": "ses-docs", "to_role": "manager"}, PROJECT_BOARD),
        ({"kind": "result", "session_id": "ses-coder-1", "to_role": "docs"}, PROJECT_BOARD),
        ({"kind": "note", "session_id": "ses-docs", "to_role": "managers"}, PROJECT_BOARD),
        ({"kind": "note", "to_role": "All managers"}, PROJECT_BOARD),
        ({"kind": "note", "to_role": "manager"}, PROJECT_BOARD),
        # To an agent: on the board it reads. To a role: the writer's own agents of it.
        ({"kind": "note", "to_role": "writer"}, "docs"),
        ({"kind": "note", "session_id": "ses-manager", "to_role": "writer"}, "docs"),
        ({"kind": "note", "session_id": "ses-docs", "to_role": "coder"}, "docs"),
        # A task's move is on the task's board, whoever made it; a word about it, the writer's.
        ({"kind": "task_done", "task_id": "tsk_docs-1"}, "docs"),
        ({"kind": "task_done", "session_id": "ses-coder-1", "task_id": "tsk_docs-1"}, "docs"),
        ({"kind": "note", "session_id": "ses-coder-1", "task_id": "tsk_docs-1"}, "manager"),
        ({"kind": "note", "task_id": "tsk_docs-1"}, "docs"),
        # A person's word to nobody is on the project board.
        ({"kind": "question"}, PROJECT_BOARD),
        ({"kind": "note"}, PROJECT_BOARD),
        # A session no row holds, or a line whose writer said nothing: everyone's.
        ({"kind": "result", "session_id": "ses-by-hand"}, None),
        ({"kind": "agent_exited"}, None),
    ],
)
def test_the_board_an_event_goes_on(
    two: ProjectInfo, said: dict[str, str], board: str | None
) -> None:
    said = dict(said)
    assert _owner(said.pop("kind"), **said) == board


def test_an_exit_is_its_managers_once_its_row_has_ended(two: ProjectInfo) -> None:
    with store_session() as store:
        row = store.fleet_agent_by_label(P, "writer")
        assert row is not None
        store.end_fleet_agent(row.id, exit_status=1, ended_by="died")
    assert _owner("agent_exited", session_id="ses-writer") == "docs"


# --- what a manager is woken for -------------------------------------------------------------


@pytest.mark.parametrize(
    ("event", "docs", "first"),
    [
        ({"manager": "docs"}, None, False),
        ({"manager": None}, None, None),
        ({"manager": "docs", "to_role": "docs"}, True, False),
        ({"manager": PROJECT_BOARD}, False, False),
        ({"manager": PROJECT_BOARD, "to_role": "docs"}, True, False),
        ({"manager": PROJECT_BOARD, "to_role": "manager"}, False, True),
        ({"manager": PROJECT_BOARD, "to_role": "managers"}, True, True),
        ({"manager": None, "to_role": "docs"}, True, None),
        (
            {"manager": PROJECT_BOARD, "to_role": "managers", "meta": managers.for_these(["docs"])},
            True,
            False,
        ),
    ],
)
def test_whose_an_event_is_to_act_on(
    two: ProjectInfo, event: dict[str, object], docs: bool | None, first: bool | None
) -> None:
    said = TeamEvent.model_validate(
        {"id": "e", "project_id": P, "text": "x", "created_at": T0, **event}
    )
    with store_session() as store:
        seats = [managers.seat_of(store, f"ses-{name}") for name in ("docs", "manager")]
        agent = managers.seat_of(store, "ses-writer")
    assert [managers.concerns(said, seat) for seat in seats] == [docs, first]
    assert seats[0] is not None and seats[0].leads and seats[0].reads == ("docs", PROJECT_BOARD)
    assert agent == managers.Seat("docs", False, ("manager",))


def test_to_manager_is_everyones_once_nobody_is_called_that(two: ProjectInfo) -> None:
    said = TeamEvent(
        id="e", project_id=P, text="x", created_at=T0, to_role="manager", manager=PROJECT_BOARD
    )
    assert managers.concerns(said, managers.Seat("docs", True, ("api",))) is True


def test_a_projects_one_manager_of_another_name_reads_everything(tmp_path: Path) -> None:
    _project(tmp_path / "a")
    _row("docs", "manager")
    with store_session() as store:
        seat = managers.seat_of(store, "ses-docs")
        assert managers.names_a_manager(store, P, "Docs")
        assert not managers.names_a_manager(store, P, "coder")
        assert not managers.names_a_manager(store, P, "managers")
    assert seat == managers.Seat("docs", True) and seat.reads is None
