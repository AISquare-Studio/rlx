"""Several managers in one project (MM1), door by door: the lines rlx writes itself (watch, a
held spawn, a member's news), the work an agent takes, and what is left when the project is
cleared. ``tests/test_managers.py`` has the rules they ask."""

from __future__ import annotations

import sqlite3
import time
from datetime import timedelta
from pathlib import Path

import pytest

from aisquare.core.store import ContextStore, SqliteStore, store_session
from aisquare.models import PROJECT_BOARD, ProjectInfo, TeamEvent, TeamSession
from aisquare.services import autostop, managers, parent, watch
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests.test_managers import T0, P, _add_docs, _project, _row, _task


@pytest.fixture
def two(tmp_path: Path) -> ProjectInfo:
    """`manager` with `coder-1`, and `docs` with `coder-2` on a branch of its own."""
    project = _project(tmp_path / "a")
    _row("manager", "manager")
    _row("coder-1", spawned_by="ses-manager", branch="aisquare/fleet/a/coder-1")
    _add_docs()
    _row("docs", "manager", manager="docs")
    _row("coder-2", spawned_by="ses-docs", branch="aisquare/fleet/a/coder-2")
    return project


def _item(kind: str = "agent_asking", **over: object) -> watch.WatchItem:
    base: dict[str, object] = {
        "id": f"{kind}:{sorted(over)}",
        "project_id": P,
        "project_name": "a",
        "kind": kind,
        "summary": f"{kind} news",
    }
    return watch.WatchItem(**{**base, **over})  # type: ignore[arg-type]


def _sql(store: ContextStore) -> sqlite3.Connection:
    """The store's own connection, for rows no command writes."""
    assert isinstance(store, SqliteStore)
    return store._conn


def _asked(to: managers.Address | None) -> tuple[str | None, object] | None:
    return None if to is None else (to.manager, to.meta.get(managers.FOR_META))


# --- the lines watch writes ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("item", "whose"),
    [
        (_item(detail={"agent": "coder-2"}), ("docs", None)),
        (_item(detail={"agent": "coder-1"}), ("manager", None)),
        (_item("pr_checks", branch="aisquare/fleet/a/coder-2"), ("docs", None)),
        (_item("pr_checks", branch="feat/by-hand"), (PROJECT_BOARD, ["docs", "manager"])),
        (_item("capacity", held=("docs",)), (PROJECT_BOARD, ["docs"])),
        (_item("capacity", held=()), (PROJECT_BOARD, ["docs", "manager"])),
        (_item("capacity", held=("gone",)), (PROJECT_BOARD, ["docs", "manager"])),
        (_item(detail={"agent": "nobody"}), (PROJECT_BOARD, ["docs", "manager"])),
    ],
    ids=["agent", "other", "pull request", "by hand", "held", "held whose", "held gone", "unknown"],
)
def test_whose_a_watch_line_is(
    two: ProjectInfo, item: watch.WatchItem, whose: tuple[str, object]
) -> None:
    with store_session() as store:
        assert _asked(watch._whose(store, item)) == whose


def test_a_tick_writes_one_line_for_each_manager_that_has_news(two: ProjectInfo) -> None:
    found = [
        _item(id="1", detail={"agent": "coder-1"}),
        _item(id="2", detail={"agent": "coder-2"}),
        _item(id="3", detail={"agent": "coder-2"}),
        _item(id="4", kind="source"),
    ]
    lines = list(watch._lines({P: found}, set(), []))
    assert [(_asked(to), [item.id for item in items]) for _, to, items in lines] == [
        (("manager", None), ["1"]),
        (("docs", None), ["2", "3"]),
        ((PROJECT_BOARD, ["docs", "manager"]), ["4"]),
    ]


def test_with_one_manager_a_tick_writes_the_one_line_it_always_wrote(tmp_path: Path) -> None:
    _project(tmp_path / "a")
    _row("manager", "manager")
    found = [_item(id="1", detail={"agent": "coder-1"}), _item(id="2", kind="source")]
    [(project_id, to, items)] = watch._lines({P: found}, set(), [])
    assert (project_id, to, items) == (P, None, found)


def test_a_line_that_is_no_ones_goes_to_those_with_work(two: ProjectInfo) -> None:
    """An idle manager is left alone (MM0, 11): a line it could do nothing about is not its."""
    with store_session() as store:
        row = store.fleet_agent_by_label(P, "coder-2", live_only=True)
        assert row is not None
        store.end_fleet_agent(row.id, exit_status=0, ended_by="stopped")
        assert managers.at_work(store, P) == ["manager"]
    task = _task("guide", by="ses-docs")
    with store_session() as store:
        assert managers.at_work(store, P) == ["manager"], "a task nobody has started is no work"
        assert store.claim_task(task.id, "ses-docs", T0 + timedelta(days=9999))
        assert managers.at_work(store, P) == ["manager", "docs"]


# --- a spawn that was held ------------------------------------------------------------------


def _hold(monkeypatch: pytest.MonkeyPatch, by: str | None) -> fleet_service.Hold:
    with store_session() as store:
        row = store.fleet_agent_by_label(P, by, live_only=True) if by else None
        if row is None:
            monkeypatch.delenv("AISQUARE_FLEET_AGENT", raising=False)
        else:
            monkeypatch.setenv("AISQUARE_FLEET_AGENT", row.id)
        now = fleet_service._now()
        fresh = fleet_service.Hold(P, now, now + timedelta(minutes=5), "load 12", "a")
        fleet_service._hold_project(store, fresh, live=4, floor=2)
        text = store.get_meta(fleet_service._BUSY_HOLD_META + P)
    kept = fleet_service.Hold.from_meta(P, text or "")
    assert kept is not None
    return kept


def test_a_hold_remembers_every_manager_it_held(
    two: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _hold(monkeypatch, "docs").managers == ("docs",)
    assert _hold(monkeypatch, "docs").managers == ("docs",)
    assert _hold(monkeypatch, "manager").managers == ("docs", "manager")
    assert _hold(monkeypatch, None).managers == (), "nothing says whose: every one's"


def test_a_hold_of_one_manager_is_written_as_ever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _project(tmp_path / "a")
    _row("manager", "manager")
    hold = _hold(monkeypatch, "manager")
    assert hold.managers is None and "managers" not in hold.as_meta()


# --- a member's news, on its parent's board --------------------------------------------------


def test_a_members_news_goes_to_the_manager_whose_task_it_is(two: ProjectInfo) -> None:
    _project(two.root.parent / "b", "prj_b")
    ours = _task("the guide", by="ses-docs")
    theirs = _task("a part of it", board="prj_b")
    alone = _task("something else", board="prj_b")

    def whose(task_id: str) -> tuple[str | None, object] | None:
        event = TeamEvent(
            id="evt", project_id="prj_b", kind="task_done", text="", task_id=task_id, created_at=T0
        )
        with store_session() as store:
            return _asked(parent._whose(store, event, P))

    with store_session() as store:
        store.set_task_origin(theirs.id, ours.id, P)
    assert whose(theirs.id) == ("docs", None)
    assert whose(alone.id) == (PROJECT_BOARD, ["docs", "manager"])


# --- the work an agent takes, and what keeps it up --------------------------------------------


def test_an_agent_takes_its_own_managers_tasks_alone(two: ProjectInfo) -> None:
    first = _task("older, the other manager's", by="ses-manager", role="coder")
    shared = _task("on the project board", role="coder")
    with store_session() as store:
        store.set_task_manager(shared.id, PROJECT_BOARD)

    def next_of(session: str) -> str | None:
        found = team_service.next_task(role="coder", session_ref=session)
        return found.id if found is not None else None

    def queued(label: str) -> bool:
        with store_session() as store:
            row = store.fleet_agent_by_label(P, label, live_only=True)
            seat = managers.seat_of(store, row.session_id if row else None)
            assert seat is not None
            return autostop._queued(store, P, "coder", seat.works)

    assert (next_of("ses-coder-1"), next_of("ses-coder-2")) == (first.id, None)
    assert (queued("coder-1"), queued("coder-2")) == (True, False)
    ours = _task("docs' own", by="ses-docs", role="coder")
    assert (next_of("ses-coder-1"), next_of("ses-coder-2")) == (first.id, ours.id)
    with store_session() as store:  # one an older release added says nobody's: anyone's
        store.set_task_manager(ours.id, "manager")
        _sql(store).execute("UPDATE team_task SET manager = NULL WHERE id = ?", (first.id,))
        _sql(store).commit()
    assert next_of("ses-coder-2") == first.id


# --- the project cleared ----------------------------------------------------------------------


@pytest.mark.parametrize("how", ["purged", "reset"])
def test_a_project_cleared_has_one_manager_again(two: ProjectInfo, how: str) -> None:
    with store_session() as store:
        for row in store.fleet_agents(P, live_only=True):
            store.end_fleet_agent(row.id, exit_status=0, ended_by="stopped")
        gone = store.purge_project(P) if how == "purged" else store.reset_project(P, apply=True)
        assert "manager_board" not in gone, "said to nobody: it is not a person's data"
        assert store.manager_boards(P) == [] and not store.projects_with_several_managers()


# --- a large board ----------------------------------------------------------------------------


def test_a_second_manager_on_a_large_board_is_added_at_once(tmp_path: Path) -> None:
    """Everything there is given to the first in one transaction, which every other rlx
    process waits for: 60,000 lines and 2,000 tasks, more than any board has yet."""
    _project(tmp_path / "a")
    _row("manager", "manager")
    with store_session() as store:
        store.upsert_session(
            TeamSession(id="ses-x", project_id=P, role="coder", started_at=T0, last_seen_at=T0)
        )
        at = T0.isoformat()
        _sql(store).executemany(
            "INSERT INTO team_event (id, project_id, session_id, kind, text, created_at) "
            "VALUES (?, ?, 'ses-x', 'note', 'a line of news', ?)",
            ((f"evt_{n}", P, at) for n in range(60_000)),
        )
        _sql(store).executemany(
            "INSERT INTO team_task (id, project_id, key, title, status, created_at, updated_at) "
            "VALUES (?, ?, ?, 'a task', 'done', ?, ?)",
            ((f"tsk_{n}", P, f"k{n}", at, at) for n in range(2_000)),
        )
        _sql(store).commit()
    began = time.perf_counter()
    _add_docs()
    took = time.perf_counter() - began
    with store_session() as store:
        left = _sql(store).execute("SELECT COUNT(*) FROM team_event WHERE manager IS NULL")
        assert left.fetchone()[0] == 0
    assert took < 5.0, f"{took:.2f}s"
