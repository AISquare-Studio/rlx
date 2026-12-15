"""The TUI wakes on the store (#89, handoff 1.9; ``services.store_wake``): what wakes a view, what
does not, and what a commit that shows nothing costs.

The rules are held on a real store, turn by turn (``StoreWake.poll``), with no thread and no clock
but the test's; the app's and the board panel's own at the end, with the thread."""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import statistics
import threading
import time
import uuid
import warnings
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.cli.ui import app as ui_app
from aisquare.cli.ui import board as ui_board
from aisquare.cli.ui.app import _WorkerThreads
from aisquare.cli.ui.board import BoardPanel
from aisquare.core import paths
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo, TeamEvent, TeamSession, TeamTask
from aisquare.services import fleet as fleet_service
from aisquare.services import store_wake
from aisquare.services import team as team_service
from aisquare.services.store_wake import FLEET, Follower, StoreWake, board
from tests.test_ui_tick_budget import TMUX_ONLY, Panes, fleet  # noqa: F401 - the fixture, by name

HOUR = timedelta(hours=1)


class WakeCost(UserWarning):
    """A measurement, shown in CI's summary whether or not its test passes."""


def _now() -> datetime:
    return datetime.now(UTC)


def _agent(n: int, project: str = "prj_w", **more: Any) -> FleetAgent:
    return FleetAgent.model_validate(
        {
            "id": f"agt_{n:04d}",
            "project_id": project,
            "label": f"coder-{n}",
            "role": "coder",
            "pane_id": f"%{n}",
            "session_id": f"ses_{n:04d}",
            "cwd": "/w",
            "created_at": _now() - 3 * HOUR,
            **more,
        }
    )


def _session(n: int, project: str = "prj_w", **more: Any) -> TeamSession:
    return TeamSession.model_validate(
        {
            "id": f"ses_{n:04d}",
            "project_id": project,
            "role": "coder",
            "started_at": _now() - 3 * HOUR,
            "last_seen_at": _now(),
            "state": "working",
            **more,
        }
    )


class Home:
    """A store with three agents, one wake on it, and how often each view was woken."""

    def __init__(self, root: Path) -> None:
        paths.ensure_home()
        self.project = ProjectInfo(id="prj_w", root=root)
        with store_session() as store:
            store.onboard_project(self.project)
            for n in range(3):
                store.upsert_fleet_agent(_agent(n))
                store.upsert_session(_session(n))
        self.now = 100.0
        self.wake = StoreWake(paths.db_path(), fleet_service.RECENTLY_ENDED, clock=lambda: self.now)
        self.woken: list[str] = []
        self.fleet = self.follow("fleet", FLEET)

    def follow(self, name: str, look: store_wake.Look) -> Follower:
        follower = self.wake.follow(look, lambda: self.woken.append(name))
        with follower.reading():
            pass
        self.settle()
        return follower

    def settle(self) -> None:
        """Turns enough for all that is pending to be looked at."""
        for _ in range(4):
            self.now += store_wake.COALESCE
            self.wake.poll()

    def wakes(self, act: Callable[[], object]) -> list[str]:
        """Which views ``act`` woke."""
        self.woken.clear()
        act()
        self.settle()
        return list(self.woken)


@pytest.fixture
def home(tmp_path: Path) -> Iterator[Home]:
    made = Home(tmp_path)
    yield made
    made.wake.close()


def _do(method: str, *args: Any, **more: Any) -> Callable[[], None]:
    def act() -> None:
        with store_session() as store:
            getattr(store, method)(*args, **more)

    return act


# --- what wakes -----------------------------------------------------------------------------


def test_what_a_row_shows_wakes_the_fleet_once(home: Home) -> None:
    ends = _agent(1).model_copy(update={"ended_at": _now(), "exit_status": 1})
    for act in (
        _do("touch_session", "ses_0000", state="waiting"),  # a Stop hook's
        _do("upsert_fleet_agent", _agent(7)),
        _do("upsert_fleet_agent", ends),
        _do("set_project_nickname", "prj_w", "web"),
        _do("create_project_group", "apps"),
        _do("set_meta", "signal/prj_w/fleet-paused", "{}"),
        _do("set_meta", "autostop:parked:agt_0002", "{}"),
    ):
        assert home.wakes(act) == ["fleet"]
    assert home.wakes(lambda: None) == []


def test_a_heartbeat_wakes_nobody_though_it_commits(home: Home) -> None:
    home.follow("board", board("prj_w"))
    looks = home.wake.looks
    for _ in range(5):
        assert home.wakes(_do("touch_session", "ses_0000", cursor=9)) == []
    assert home.wake.looks > looks, "a commit nobody looked at proves nothing"
    assert home.wakes(_do("set_meta", "usage:other", "x")) == []


def test_a_heartbeat_wakes_nobody_and_still_leaves_the_tick_something_to_read(home: Home) -> None:
    """Taken for a quiet store, a busy one would leave a board's "seen" times where they were. And
    what a read judges by the time is judged again, though nobody writes."""
    assert home.fleet.quiet
    assert home.wakes(_do("touch_session", "ses_0000")) == []
    assert not home.fleet.quiet and not home.fleet.pending
    with home.fleet.reading():
        pass
    home.settle()
    assert home.fleet.quiet
    home.now += store_wake.QUIET
    assert not home.fleet.quiet


def test_however_many_commit_the_views_are_woken_twice_a_second_at_most(home: Home) -> None:
    """A fleet that starts: a row every 50 ms for two seconds, asked about every 250."""
    home.woken.clear()
    looks = home.wake.looks
    for n in range(40):
        _do("upsert_fleet_agent", _agent(100 + n))()
        home.now += 0.05
        if n % 5 == 4:
            home.wake.poll()
    assert 3 <= len(home.woken) <= 4 and home.wake.looks - looks <= 4
    home.settle()
    assert not home.fleet.pending, "the last of them was not looked at"


def test_a_board_is_woken_by_its_own_lines_and_tasks_and_no_other_boards(home: Home) -> None:
    home.follow("board", board("prj_w"))
    home.follow("other", board("prj_x"))
    task = _task()
    home.settle()
    assert home.wakes(lambda: _line(home, "a word")) == ["board"]
    assert home.wakes(_do("claim_task", task.id, "ses_0000", _now() + HOUR)) == ["board"]
    renewed = home.wakes(_do("renew_leases", "ses_0000", _now() + 2 * HOUR))
    assert renewed == [], "its claim was only renewed, as at every hook"
    assert home.wakes(_do("set_task_status", task.id, "done")) == ["board"]


def _line(home: Home, text: str) -> None:
    with store_session() as store:
        store.add_team_event(
            TeamEvent(
                id=f"evt_{uuid.uuid4().hex}",  # not the clock's: Windows' ticks every 15.6 ms
                project_id="prj_w",
                text=text,
                session_id="ses_0000",
                created_at=_now(),
            )
        )


def _task() -> TeamTask:
    task = TeamTask(
        id="tsk_w",
        key="wire-it",
        project_id="prj_w",
        title="wire it",
        created_by="ses_0000",
        created_at=_now(),
        updated_at=_now(),
    )
    with store_session() as store:
        return store.upsert_task(task)[0]


def test_a_view_that_is_gone_is_neither_looked_for_nor_woken(home: Home) -> None:
    """A project's view closed: the others are looked for as before."""
    gone = home.follow("gone", FLEET)
    assert home.wakes(_do("upsert_fleet_agent", _agent(50))) == ["fleet", "gone"], "control"
    gone.stop()
    looks = home.wake.looks

    assert home.wakes(_do("upsert_fleet_agent", _agent(51))) == ["fleet"]
    assert home.wake.looks == looks + 1
    gone.stop()  # once more is no error


def test_a_column_nobody_masked_counts_a_new_one_too(home: Home) -> None:
    """The mask is the list of what is left out. What is not on it can be seen."""
    assert dict(store_wake.MASKED) == {
        "team_session": {"last_seen_at", "cursor"},
        "team_task": {"claim_expires_at"},
        "team_meta": {"updated_at"},
    }
    raw = sqlite3.connect(paths.db_path())
    home.wake.close()
    for table, key in (("team_session", "ses_0000"), ("fleet_agent", "agt_0000")):
        raw.execute(f"ALTER TABLE {table} ADD COLUMN brand_new TEXT")
        raw.commit()
        looker = store_wake.Looker(paths.db_path(), fleet_service.RECENTLY_ENDED)
        before = looker.look(FLEET)
        raw.execute(f"UPDATE {table} SET brand_new = 'x' WHERE id = ?", (key,))
        raw.commit()
        after = looker.look(FLEET)
        assert before is not None and after is not None
        assert store_wake._differs(before, after, ())
        looker.close()
    for table, masked in store_wake.MASKED.items():
        names = {row[1] for row in raw.execute(f"PRAGMA table_info({table})")}
        assert masked <= names, f"{table} masks a column it does not have"
    raw.close()


def test_the_keys_it_reads_are_the_ones_the_services_write() -> None:
    assert team_service._SIGNALS == store_wake.SIGNALS
    assert fleet_service.AUTO_PARKED == store_wake.PARKED


# --- a read that runs -------------------------------------------------------------------------


def test_a_commit_while_a_read_runs_is_looked_at_when_it_ends(home: Home) -> None:
    home.woken.clear()
    with home.fleet.reading():
        _do("touch_session", "ses_0001", state="waiting")()
        home.settle()
        assert home.woken == [], "a read runs: what it will show is not known"
    home.settle()
    assert home.woken == ["fleet"]
    with home.fleet.reading():
        pass
    home.settle()
    assert home.woken == ["fleet"], "that read shows it"


def test_what_a_read_wrote_itself_costs_one_look_and_wakes_nobody(home: Home) -> None:
    """A tick ends the row of an agent whose pane died, and its frame shows that."""
    home.woken.clear()
    looks = home.wake.looks
    ends = _agent(1).model_copy(update={"ended_at": _now(), "exit_status": 1})
    with home.fleet.reading() as reading:
        _do("upsert_fleet_agent", ends)()
        _do("end_session", "ses_0001")()
        reading.wrote = {"agt_0001", "ses_0001"}
    home.settle()
    assert home.woken == [] and home.wake.looks == looks + 2, "the read's own, and one after it"
    # Somebody else's commit in that same read is news all the same.
    with home.fleet.reading() as reading:
        _do("upsert_fleet_agent", _agent(2).model_copy(update={"ended_at": _now()}))()
        _do("touch_session", "ses_0000", state="waiting")()
        reading.wrote = {"agt_0002", "ses_0002"}
    home.settle()
    assert home.woken == ["fleet"]


def test_two_tuis_on_one_home_do_not_wake_each_other_in_turns(home: Home) -> None:
    """Each ends what it finds dead as it reads: the second finds it ended, and writes nothing."""
    second = StoreWake(paths.db_path(), fleet_service.RECENTLY_ENDED, clock=lambda: home.now)
    reads = {"first": 0, "second": 0}
    dead = _agent(1).model_copy(update={"ended_at": _now(), "exit_status": 1})

    def read(name: str, follower: Follower) -> None:
        reads[name] += 1
        with follower.reading() as reading, store_session() as store:
            row = store.get_fleet_agent("agt_0001")
            assert row is not None
            if row.ended_at is None:
                store.upsert_fleet_agent(dead)
                reading.wrote = {"agt_0001", "ses_0001"}

    mine, other = home.fleet, second.follow(FLEET, lambda: read("second", other))
    mine.on_wake = lambda: read("first", mine)
    with other.reading():
        pass
    read("first", mine)
    for _ in range(20):
        home.now += store_wake.COALESCE
        home.wake.poll()
        second.poll()
    second.close()
    assert reads == {"first": 1, "second": 1}


def _bracketed(wake: StoreWake, woken: list[str]) -> Callable[[], ui_app._FleetRead]:
    """The app's read of the fleet as it makes it, for a view that notes its wakes."""
    follower = wake.follow(FLEET, lambda: woken.append("fleet"))

    def read() -> ui_app._FleetRead:
        with follower.reading() as reading:
            frame = ui_app._read_fleet(False, viewed=())
            reading.wrote = frame.wrote
        return frame

    return read


@TMUX_ONLY
def test_the_tick_that_finds_an_agent_dead_is_not_woken_by_ending_its_row(
    fleet: tuple[list[ProjectInfo], Panes],  # noqa: F811
) -> None:
    """30 agents on one tmux server, and two TUIs. One agent dies, and one is told to wait by its
    hook in the same moment: that one is news."""
    projects, panes = fleet
    fleet_service.take_census()
    now = [100.0]
    woken: dict[str, list[str]] = {"one": [], "two": []}
    wakes = [
        StoreWake(paths.db_path(), fleet_service.RECENTLY_ENDED, clock=lambda: now[0])
        for _ in woken
    ]
    one, two = (_bracketed(wake, seen) for wake, seen in zip(wakes, woken.values(), strict=True))

    def settle() -> None:
        for _ in range(4):
            now[0] += store_wake.COALESCE
            for wake in wakes:
                wake.poll()

    assert one().wrote == two().wrote == frozenset()
    settle()
    assert woken == {"one": [], "two": []}, "a tick that wrote nothing woke somebody"

    panes.panes[4]["pane_dead"] = "1"
    panes.panes[4]["pane_dead_status"] = "3"
    frame = one()
    [dead] = [s for s in frame.agents[projects[1].id] if s.state == "exited"]
    assert dead.agent.id == "agt_01_1" and dead.agent.ended_at is not None
    assert frame.wrote == {"agt_01_1", "ses_01_1"}
    settle()
    assert woken == {"one": [], "two": ["fleet"]}, "its own frame shows it; the other's does not"
    assert two().wrote == frozenset(), "ended already: nothing is written again"
    settle()
    assert woken == {"one": [], "two": ["fleet"]}

    panes.panes[7]["pane_dead"] = "1"
    real = fleet_service.list_agents_many

    def meanwhile(listings: Any) -> Any:
        many = real(listings)
        _do("touch_session", "ses_00_0", state="waiting")()  # a hook, as the tick runs
        return many

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(fleet_service, "list_agents_many", meanwhile)
        one()
    settle()
    assert woken["one"] == ["fleet"], "a hook's commit in the same read was taken for its own"
    for wake in wakes:
        wake.close()


# --- a store that can't be read ---------------------------------------------------------------


def test_a_store_that_cant_be_read_wakes_nobody_and_is_left_to_the_tick(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks = home.wake.looks

    def locked(*_: object) -> store_wake.Seen:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patched:
        patched.setattr(store_wake.Looker, "_look", locked)
        assert home.wakes(_do("touch_session", "ses_0000", state="waiting")) == []
        for _ in range(10):
            _do("touch_session", "ses_0000", state="working")()
            home.settle()
        assert home.wake.looks == looks + 1, "it was asked again and again"
        assert not home.fleet.quiet and not home.wake.watching
    with home.fleet.reading():  # the view's own tick
        pass
    assert home.wakes(_do("touch_session", "ses_0000", state="waiting")) == ["fleet"]


def test_a_store_replaced_by_another_file_is_watched_again(home: Home) -> None:
    """The connection to the old one hears nothing for good: a board told "quiet" by it would
    never be read again."""
    assert home.fleet.quiet
    copy = paths.db_path().with_name("copy.db")
    source, target = sqlite3.connect(paths.db_path()), sqlite3.connect(copy)
    source.backup(target)
    source.close()
    target.close()
    if os.name == "nt":
        home.wake._watch.close()  # Windows replaces no file that is open
        home.wake._looker.close()
    os.replace(copy, paths.db_path())
    for tail in ("-wal", "-shm"):
        paths.db_path().with_name(paths.db_path().name + tail).unlink(missing_ok=True)
    assert not home.fleet.quiet
    home.settle()
    with home.fleet.reading():
        pass
    home.settle()
    assert home.wakes(_do("touch_session", "ses_0000", state="waiting")) == ["fleet"]
    with home.fleet.reading():
        pass
    home.settle()
    assert home.fleet.quiet


# --- a thread that never ends by itself ------------------------------------------------------


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def test_a_wake_that_raises_is_told_once_the_other_views_are_woken_and_the_next_commit_wakes(
    home: Home, caplog: pytest.LogCaptureFixture
) -> None:
    """A view's wake that calls into a loop that is closing. It ended the thread: no view was woken
    again, and a board told "quiet" stayed so for 30 s while commits landed."""
    home.fleet.stop()
    raising = [RuntimeError("Event loop is closed")]

    def first(name: str) -> Callable[[], None]:
        def woken() -> None:
            if raising:
                raise raising.pop()
            home.woken.append(name)

        return woken

    board_view = home.wake.follow(board("prj_w"), first("board"))
    with board_view.reading():
        pass
    home.fleet = home.follow("fleet", FLEET)  # looked at after the one that raises
    caplog.set_level(logging.DEBUG, logger=store_wake.__name__)
    home.woken.clear()
    _do("touch_session", "ses_0000", state="waiting")()
    home.now += store_wake.COALESCE
    home.wake.poll()
    assert home.woken == ["fleet"], "the view after it was not woken in the same turn"
    home.settle()
    assert home.woken == ["fleet"] and len(_warnings(caplog)) == 1
    assert not board_view.quiet, "the view it did not wake reads on its own tick"
    assert home.wakes(_do("touch_session", "ses_0000", state="working")) == ["board", "fleet"]
    assert len(_warnings(caplog)) == 1
    raising.append(RuntimeError("Event loop is closed"))
    assert home.wakes(_do("touch_session", "ses_0000", state="waiting")) == ["fleet"]
    assert len(_warnings(caplog)) == 2, "a turn that looked and woke ended the streak"


def test_a_turn_that_raises_is_told_once_a_streak_and_leaves_the_views_to_their_ticks(
    home: Home, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger=store_wake.__name__)

    def broken() -> bool:
        raise ValueError("a bug")

    with monkeypatch.context() as patched:
        patched.setattr(home.wake._watch, "changed", broken)
        for _ in range(5):
            home.settle()  # never raises
        assert len(_warnings(caplog)) == 1, "once a streak, not once a turn"
        assert len(caplog.records) == 20
        assert not home.wake.watching and not home.fleet.quiet
    home.settle()
    with home.fleet.reading():  # the view's own tick
        pass
    assert home.wake.watching and home.fleet.quiet
    assert home.wakes(_do("touch_session", "ses_0000", state="waiting")) == ["fleet"]
    with monkeypatch.context() as patched:
        patched.setattr(home.wake._watch, "changed", broken)
        home.settle()
    assert len(_warnings(caplog)) == 2, "a streak after one that ended is told too"


def test_a_thread_that_ended_all_the_same_leaves_every_view_to_its_tick(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert home.fleet.quiet and home.wake.watching
    monkeypatch.setattr(home.wake._over, "wait", lambda _seconds: True)  # ends, never closed
    home.wake.open()
    assert home.wake._worker is not None
    home.wake._worker.join(5.0)
    assert not home.wake._worker.is_alive()
    assert not home.wake.watching and not home.fleet.quiet
    assert home.wake._looker._connection is None, "the store was not let go of"


def test_a_wake_polled_by_its_owner_lets_go_of_the_store_when_closed(home: Home) -> None:
    """Remote's: no thread of its own, and no handle on the store once nobody listens."""
    assert home.wake._looker._connection is not None
    watch = home.wake._watch._connection
    assert watch is not None
    home.wake.close()
    assert home.wake._looker._connection is None
    with pytest.raises(sqlite3.ProgrammingError):
        watch.execute("SELECT 1")


def test_a_look_that_raises_at_a_reads_start_is_told_and_the_view_still_wakes(
    home: Home, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """An error a look does not expect, as a read begins: it left the view's ``reads`` up for good,
    so it was never looked at or woken again, and the read itself raised (review of part 5, 7)."""
    caplog.set_level(logging.DEBUG, logger=store_wake.__name__)
    look = store_wake.Looker.look
    raising = [RuntimeError("a bug in a look")]

    def once(self: store_wake.Looker, at: store_wake.Look) -> store_wake.Seen | None:
        if raising:
            raise raising.pop()
        return look(self, at)

    monkeypatch.setattr(store_wake.Looker, "look", once)
    with home.fleet.reading():
        pass
    assert home.fleet.reads == 0 and not home.fleet.quiet
    assert len(_warnings(caplog)) == 1
    with home.fleet.reading():  # the view's own tick
        pass
    home.settle()
    assert home.wakes(_do("touch_session", "ses_0000", state="waiting")) == ["fleet"]


def test_a_wake_that_keeps_raising_is_told_once_however_quiet_the_turns_between(
    home: Home, caplog: pytest.LogCaptureFixture
) -> None:
    """A turn with nothing to look at ends no streak: a view whose wake raised at every commit
    warned, traceback and all, at every one (review of part 5, 5)."""
    home.fleet.stop()

    def broken() -> None:
        raise RuntimeError("Event loop is closed")

    view = home.wake.follow(FLEET, broken)
    with view.reading():
        pass
    home.settle()
    caplog.set_level(logging.DEBUG, logger=store_wake.__name__)
    for state in ("waiting", "working", "waiting"):
        _do("touch_session", "ses_0000", state=state)()
        home.settle()  # one turn looks; the rest have nothing to look at
    assert len(_warnings(caplog)) == 1
    assert len([r for r in caplog.records if r.levelno == logging.DEBUG]) == 2


def test_a_wake_closed_while_a_read_looked_lets_go_of_what_the_look_opened(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Remote's scans begin on other threads: one may pass the closed check just before the
    wake's owner closes it, and its look then opens the store again (review of part 5, 6)."""
    look = store_wake.Looker.look

    def closing(self: store_wake.Looker, at: store_wake.Look) -> store_wake.Seen | None:
        home.wake.close()
        return look(self, at)

    monkeypatch.setattr(store_wake.Looker, "look", closing)
    with home.fleet.reading():
        pass
    assert home.wake._looker._connection is None and home.fleet.seen is None


def test_a_read_that_begins_on_a_closed_wake_opens_nothing(home: Home) -> None:
    """Remote's scans run on other threads too: one may begin as the wake's owner closes it."""
    home.wake.close()
    looks = home.wake.looks
    with home.fleet.reading():
        pass
    assert home.wake._looker._connection is None and home.wake.looks == looks


def test_no_store_yet_is_no_error(tmp_path: Path) -> None:
    wake = StoreWake(tmp_path / "none.db", HOUR)
    follower = wake.follow(FLEET, lambda: None)
    with follower.reading():
        pass
    wake.poll()
    assert not follower.quiet and not wake.watching
    wake.close()


# --- what it costs ----------------------------------------------------------------------------


def test_a_look_does_not_read_ended_rows_again(home: Home) -> None:
    """Real homes have hundreds. 500 ended a day and more ago are not in it, and a commit that
    shows nothing, ten a second, costs under 0.5% of a core with them."""
    looker = home.wake._looker
    few = looker.look(FLEET)
    with store_session() as store:
        for n in range(1000, 1500):
            store.upsert_fleet_agent(
                _agent(
                    n, ended_at=_now() - timedelta(days=2), created_at=_now() - timedelta(days=3)
                )
            )
            store.upsert_session(_session(n, ended_at=_now() - timedelta(days=2)))
    many = looker.look(FLEET)
    assert few is not None and many is not None and few.keys() == many.keys()
    spent = []
    for _ in range(40):
        began = time.thread_time()
        looker.look(FLEET)
        spent.append(time.thread_time() - began)
    one = statistics.median(spent)
    a_second = one / store_wake.COALESCE
    said = f"a look: {one * 1000:.2f} ms with 500 ended agents, {a_second:.2%} of a core"
    warnings.warn(said, WakeCost, stacklevel=1)
    if not os.environ.get("CI"):
        assert a_second < 0.005, said


# --- the app and the board panel ----------------------------------------------------------------


def _app(**how: Any) -> ui_app.FleetApp:
    return ui_app.FleetApp(
        **{"refresh_seconds": 3600, "doctor": lambda: [], "accounts": None, "headroom": None, **how}
    )


async def _until(holds: Callable[[], bool], seconds: float = 10.0) -> float:
    began = time.monotonic()
    while not holds():
        assert time.monotonic() - began < seconds, "never"
        await asyncio.sleep(0.01)
    return time.monotonic() - began


def test_rlxd_push_a_hooks_change_is_on_screen_within_a_second_and_no_tick(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app's own 2 s tick is an hour away here: only the wake can show it."""
    home.wake.close()
    frames: list[float] = []
    paint = ui_app.FleetApp._paint_fleet

    def painted(self: ui_app.FleetApp, *args: Any, **more: Any) -> None:
        paint(self, *args, **more)
        frames.append(time.monotonic())

    monkeypatch.setattr(ui_app.FleetApp, "_paint_fleet", painted)
    late: list[float] = []

    async def drive() -> None:
        app = _app(wakes=True)
        async with app.run_test(size=(120, 40)):
            assert app.store_wake is not None
            await _until(lambda: app.store_wake is not None and app.store_wake.watching)
            await asyncio.sleep(1.5)
            start = len(frames)
            for n in range(4):
                await asyncio.sleep(0.3)
                count = len(frames)
                await asyncio.to_thread(_do("set_project_nickname", "prj_w", f"name-{n}"))
                late.append(await _until(lambda c=count: len(frames) > c))  # type: ignore[misc]
                assert app.snapshot is not None
                assert app.snapshot.projects[0].nickname == f"name-{n}"
            assert len(frames) == start + 4, "one frame each"
            for _ in range(5):  # heartbeats
                await asyncio.to_thread(_do("touch_session", "ses_0000", cursor=3))
                await asyncio.sleep(0.2)
            await asyncio.sleep(0.8)
            assert len(frames) == start + 4, "a heartbeat was painted"
        assert app.store_wake._over.is_set()

    asyncio.run(drive())
    said = f"commit to screen: {', '.join(f'{one * 1000:.0f}' for one in late)} ms"
    warnings.warn(said, WakeCost, stacklevel=1)
    assert max(late) < (3.0 if os.environ.get("CI") else 0.75), said


def test_an_app_a_test_builds_has_no_wake_and_the_one_a_person_opens_has(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _app().store_wake is None
    asked: list[dict[str, Any]] = []

    class App:
        unsaved: tuple[()] = ()

        def __init__(self, **how: Any) -> None:
            asked.append(how)

        def run(self) -> None: ...

    monkeypatch.setattr(ui_app, "FleetApp", App)
    ui_app._run_registered(None, {})
    assert asked[0]["wakes"] is True


class _Board(ui_board.BoardPanel):
    """A panel that counts its reads, and which thread each was on."""

    reads: list[bool]

    def _read_board(self, ask: Any) -> Any:
        self.reads.append(threading.current_thread() is threading.main_thread())
        return super()._read_board(ask)


def _board_app(home: Home, interval: float) -> tuple[Any, _Board]:
    from textual.app import App, ComposeResult

    panel = _Board(home.project, interval=interval, id="board-panel")
    panel.reads = []

    class Shown(App[None]):
        store_wake = StoreWake(paths.db_path(), fleet_service.RECENTLY_ENDED)

        def compose(self) -> ComposeResult:
            yield panel

        def on_mount(self) -> None:
            self.store_wake.open()

    return Shown(), panel


def test_a_board_reads_in_a_worker_when_it_is_woken_and_not_at_all_while_nobody_writes(
    home: Home,
) -> None:
    home.wake.close()

    async def drive() -> None:
        app, panel = _board_app(home, interval=0.1)
        async with app.run_test(size=(120, 40)):
            await _until(lambda: panel._follower is not None and panel._follower.quiet)
            first = len(panel.reads)
            assert panel.reads[0], "the first is on screen as it opens"
            await asyncio.sleep(1.0)  # ten ticks
            assert len(panel.reads) == first, "it read a store nobody wrote to"
            before = panel._sessions["ses_0001"].last_seen_at
            await asyncio.to_thread(_do("touch_session", "ses_0001"))
            await _until(lambda: panel._sessions["ses_0001"].last_seen_at > before)
            await asyncio.to_thread(_line, home, "a new line")
            await _until(lambda: any(e.text == "a new line" for e in panel._events_by_id.values()))
            assert not any(panel.reads[first:]), "a tick's read held the UI's thread up"
            panel.refresh_data()  # a person's act: here, and now
            assert panel.reads[-1]
        app.store_wake.close()

    asyncio.run(drive())


def test_a_board_read_that_a_newer_one_overtook_is_not_shown(home: Home) -> None:
    home.wake.close()

    async def drive() -> None:
        app, panel = _board_app(home, interval=3600)
        async with app.run_test(size=(120, 40)):
            task = _task()
            turn, ask = panel._begins_to_read()
            older = panel._read_board(ask)
            with store_session() as store:
                store.claim_task(task.id, "ses_0000", _now() + HOUR)
            panel.refresh_data()
            assert panel._statuses[task.id] == "doing"
            lines = list(panel._feed_order)
            panel._show_read(turn, ask, older)
            assert panel._statuses[task.id] == "doing", "the board went back"
            assert panel._feed_order == lines and len(set(lines)) == len(lines)
        app.store_wake.close()

    asyncio.run(drive())


def test_a_board_read_asked_for_while_one_runs_comes_after_it(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One at a time, however many wakes: and what the last was for is read."""
    home.wake.close()
    go = threading.Event()
    real = _Board._read_board

    def held(self: _Board, ask: Any) -> Any:
        read = real(self, ask)
        if threading.current_thread() is not threading.main_thread():
            go.wait(10)
        return read

    async def drive() -> None:
        app, panel = _board_app(home, interval=3600)
        async with app.run_test(size=(120, 40)):
            await _until(lambda: panel._follower is not None and panel._follower.quiet)
            assert panel._follower is not None
            panel._follower.stop()  # only what is asked here
            monkeypatch.setattr(_Board, "_read_board", held)
            before = len(panel.reads)
            panel._read_in_worker()
            await _until(lambda: len(panel.reads) == before + 1)
            await asyncio.to_thread(_line, home, "written meanwhile")
            for _ in range(3):
                panel._read_in_worker()
            go.set()
            await _until(
                lambda: any(e.text == "written meanwhile" for e in panel._events_by_id.values())
            )
            await asyncio.sleep(0.2)
            assert len(panel.reads) == before + 2, "one read for the three"
        app.store_wake.close()

    asyncio.run(drive())


def test_a_board_read_held_for_an_update_is_read_when_the_update_is_called_off(home: Home) -> None:
    """While asq waits to hand its terminal over, the board's read is held as every other is: the
    panel asks for no second, and goes on reading once the hand-over is called off."""
    home.wake.close()

    async def drive() -> None:
        app, panel = _board_app(home, interval=3600)
        held = app._workers = _WorkerThreads(app)
        app.hand_off = None
        async with app.run_test(size=(120, 40)):
            await _until(lambda: panel._follower is not None and panel._follower.quiet)
            app.hand_off = ("upgrade", "--reopen")
            before = len(panel.reads)
            for line in ("held", "held too"):
                await asyncio.to_thread(_line, home, line)
                panel._read_in_worker()
            await asyncio.sleep(0.3)
            assert len(panel.reads) == before, "a read began that the quit would cut off"
            app.hand_off = None
            assert held.release() == []
            await _until(
                lambda: (
                    any(e.text == "held too" for e in panel._events_by_id.values())
                    and not panel._worker_reads
                )
            )
            await asyncio.to_thread(_line, home, "and on")
            await _until(lambda: any(e.text == "and on" for e in panel._events_by_id.values()))
        app.store_wake.close()

    asyncio.run(drive())


def test_a_board_off_screen_is_not_looked_at(home: Home) -> None:
    home.wake.close()

    async def drive() -> None:
        app, panel = _board_app(home, interval=0.1)
        async with app.run_test(size=(120, 40)):
            await _until(lambda: panel._follower is not None and panel._follower.quiet)
            panel.display = False
            await _until(lambda: panel._follower is not None and panel._follower.seen is None)
            looks = app.store_wake.looks
            for n in range(3):
                await asyncio.to_thread(_line, home, f"unseen {n}")
                await asyncio.sleep(0.6)
            assert app.store_wake.looks == looks
            panel.display = True
            await _until(lambda: any(e.text == "unseen 2" for e in panel._events_by_id.values()))
        app.store_wake.close()

    asyncio.run(drive())


def test_a_panel_with_no_wake_reads_as_it_did(home: Home) -> None:
    """``rlx board -w`` hosts the same panel, in an app of its own."""
    from textual.app import App, ComposeResult

    panel = _Board(home.project, interval=0.1, id="board-panel")
    panel.reads = []

    class Shown(App[None]):
        def compose(self) -> ComposeResult:
            yield panel

    async def drive() -> None:
        async with Shown().run_test(size=(120, 40)):
            await asyncio.sleep(0.6)
            assert len(panel.reads) >= 3 and all(panel.reads)

    asyncio.run(drive())
    assert isinstance(panel, BoardPanel)
