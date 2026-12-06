"""OA6 PR 3 (A7, the owner's yes of 2026-12-05): over its limit, tidy frees ENDED pytest runs.

pytest makes each run's folder, ``pytest-<N>``, in ``pytest-of-<user>`` in the system temp,
holds a ``.lock`` naming its pid while it runs, and removes the lock as its session ends. A
periodic pass that begins over its limit frees the runs there that have ended: no lock, or a
lock naming a process that runs no more, and nothing at their top two levels moved for ten
minutes. Never the newest three (pytest's own keep), never another user's, and nothing else in
the system temp. They are counted with rlx's folders, freed largest first with the rest of the
pass, and said in tidy's and the Doctor's words. ``rlx tidy`` by hand, and a pass under the
limit, free none.

Every test is in the suite's sandbox: its home, its store, its system temp dir
(``no_tidy_of_the_machine``, a folder of the test's own) and a stubbed free space. The runs are
real folders there; the walk sizes them as the test says (``cachedir.allocated_bytes``), so no
gigabyte is written. A live run's lock names this test's own process: a pytest that runs.
"""

from __future__ import annotations

import getpass
import os
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import cachedir, procs
from aisquare.core.config import TidySettings, load_config, save_config
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import diagnostics, tidy
from aisquare.services import fleet as fleet_service

GB = 10**9
T0 = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
QUIET = T0 - timedelta(hours=1)
"""When an ended run last moved: well past the ten minutes a run must be quiet."""
DEAD = 2**30
"""A pid no process has: past every system's highest (macOS 99,998; Linux 4,194,304 at most)."""
BOARD = "prj_oa6pytestruns01"
PERIODIC_PASS = tidy.periodic_pass
PASS_DUE = tidy.pass_due
"""The real job, kept before the suite's fixture turns it off for every other test."""

frees_here = pytest.mark.skipif(
    sys.platform == "win32",
    reason="tidy deletes nothing on native Windows (manager #3647): this pins what a pass frees",
)
links_here = pytest.mark.skipif(
    sys.platform == "win32",
    reason="it makes a symlink, which native Windows allows only with a privilege",
)
uids_here = pytest.mark.skipif(
    not hasattr(os, "getuid"), reason="native Windows has no uid: a folder's owner is not read"
)


def _age(path: Path, when: datetime) -> None:
    """``path`` and each entry in it last moved at ``when``: its top two levels."""
    stamp = when.timestamp()
    for entry in [*path.iterdir(), path]:
        os.utime(entry, (stamp, stamp))


@dataclass
class Temp:
    """The system temp as the test sets it: this user's ``pytest-of-<user>``, each run in it
    with the size the walk says, and the free space the volume reports."""

    system: Path
    root: Path
    free: dict[str, int]
    sizes: dict[Path, int] = field(default_factory=dict)
    trees: Path | None = None
    ended_trees: dict[str, int] = field(default_factory=dict)
    """Ended agents' trees the plan frees (class A), by name, with their size."""

    def run(
        self,
        number: int,
        size: int,
        *,
        lock: int | str | None = None,
        moved: datetime = QUIET,
        root: Path | None = None,
    ) -> Path:
        """A run's folder, ``pytest-<number>``, holding one test's folder, and its lock naming
        ``lock`` (none: the run finished); everything in it last moved at ``moved``."""
        path = (root or self.root) / f"pytest-{number}"
        path.mkdir()
        (path / "test_it0").mkdir()
        (path / "test_it0" / "out.txt").write_text("output\n")
        if lock is not None:
            (path / ".lock").write_text(str(lock))
        _age(path, moved)
        self.sizes[path.resolve()] = size
        self.free["bytes"] -= size
        return path

    def tree(self, name: str, size: int) -> Path:
        """An ended agent's tree the plan frees (class A)."""
        assert self.trees is not None
        path = self.trees / name
        path.mkdir()
        self.sizes[path.resolve()] = size
        self.ended_trees[name] = size
        self.free["bytes"] -= size
        return path


@pytest.fixture
def project(tmp_path: Path) -> ProjectInfo:
    root = tmp_path / "proj"
    (root / tidy.WORKTREES_DIR).mkdir(parents=True)
    with store_session() as store:
        return store.onboard_project(ProjectInfo(id=BOARD, root=root))


@pytest.fixture
def temp(
    no_tidy_of_the_machine: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Temp]:
    """The real job back, over the suite's own system temp, with the free space, the walk's
    sizes and the limit the test's: 10 GB, set as a number (the automatic one moves with the
    free space). The plan is the real one, with the ended trees the test adds."""
    monkeypatch.setattr(tidy, "periodic_pass", PERIODIC_PASS)
    monkeypatch.setattr(tidy, "pass_due", PASS_DUE)
    system = no_tidy_of_the_machine
    root = system / f"pytest-of-{getpass.getuser()}"
    root.mkdir(parents=True, mode=0o700)
    made = Temp(
        system=system,
        root=root,
        free={"bytes": 500 * GB},
        trees=(project.root / tidy.WORKTREES_DIR).resolve(),
    )
    monkeypatch.setattr(tidy, "_volume_free", lambda path: (1, made.free["bytes"]))
    size_of = cachedir.allocated_bytes

    def allocated(path: Any, *args: Any, **kwargs: Any) -> int:
        found = Path(path).resolve()
        return made.sizes[found] if found in made.sizes else size_of(path, *args, **kwargs)

    real_plan = tidy.plan

    def plan(
        *, now: datetime | None = None, size_kept: bool = True, into: tidy.Plan | None = None
    ) -> tidy.Plan:
        result = real_plan(now=now, size_kept=size_kept, into=into)
        assert made.trees is not None
        for name, size in made.ended_trees.items():
            path = made.trees / name
            if path.exists():
                item = tidy.Item(tidy.ENDED_WORKTREE, path, size, BOARD)
                result.add([item], _freer(path, result.roots))
        return result

    monkeypatch.setattr(cachedir, "allocated_bytes", allocated)
    monkeypatch.setattr(tidy, "plan", plan)
    _limit(10)
    yield made


def _freer(path: Path, roots: tidy.Roots) -> Any:
    def run() -> str | None:
        tidy._remove(path, roots)
        return None

    return run


def _limit(gb: float) -> None:
    config = load_config()
    config.tidy = TidySettings(limit_gb=gb)
    save_config(config)


@pytest.fixture
def nudges(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def record(project_id: str, *, reason: str, board: str | None = None) -> bool:
        calls.append(project_id)
        return True

    monkeypatch.setattr(fleet_service, "nudge_manager", record)
    return calls


def _seat_manager(project: ProjectInfo) -> None:
    agent = FleetAgent(
        id=f"agt_{uuid.uuid4().hex[:26]}",
        project_id=BOARD,
        label=fleet_service.MANAGER_LABEL,
        role="manager",
        pane_id="%9",
        session_id=str(uuid.uuid4()),
        cwd=project.root,
        created_at=T0 - timedelta(hours=5),
    )
    with store_session() as store:
        store.upsert_fleet_agent(agent)


def _live_coder(tree: Path) -> None:
    """A live coder whose worktree is ``tree``: held, for its manager to be asked about."""
    agent = FleetAgent(
        id=f"agt_{uuid.uuid4().hex[:26]}",
        project_id=BOARD,
        label="coder-1",
        role="coder",
        pane_id="%8",
        session_id=str(uuid.uuid4()),
        cwd=tree,
        created_at=T0 - timedelta(hours=5),
    )
    with store_session() as store:
        store.upsert_fleet_agent(agent)


def _board_lines() -> list[str]:
    with store_session() as store:
        return [event.text for event in store.recent_events(BOARD, limit=200)]


def _everything(system: Path) -> list[str]:
    """Every path in the system temp, but the pass's own lock (``tidy.pass_lock``)."""
    return sorted(
        str(path.relative_to(system))
        for path in system.rglob("*")
        if not path.name.startswith(tidy.PASS_LOCK_PREFIX)
    )


def _left(temp: Temp) -> list[str]:
    """The runs still there, by name, in pytest's order."""
    return sorted(
        (path.name for path in temp.root.iterdir() if tidy.PYTEST_RUN_NAME.fullmatch(path.name)),
        key=lambda name: int(name.removeprefix("pytest-")),
    )


# --- what is freed, and what never is -----------------------------------------------------------


@frees_here
def test_over_the_limit_an_ended_run_goes_and_a_live_one_never_does(
    temp: Temp, project: ProjectInfo, nudges: list[str]
) -> None:
    """The held fixture: pytest-2's lock names this test's own process, a pytest that runs. It
    stays, whatever the pass needs. pytest-1's lock names a process that runs no more (a run
    killed mid-way), and pytest-3 holds none (a run that finished): both go."""
    _seat_manager(project)
    temp.run(1, 6 * GB, lock=DEAD)
    live = temp.run(2, 9 * GB, lock=os.getpid())
    temp.run(3, 5 * GB)
    for number in (4, 5, 6):
        temp.run(number, 2 * GB, lock=DEAD)

    done = tidy.periodic_pass(T0)

    assert done is not None
    assert _left(temp) == ["pytest-2", "pytest-4", "pytest-5", "pytest-6"]
    assert (live / "test_it0" / "out.txt").read_text() == "output\n", "the live run, whole"
    assert done.freed == {tidy.PYTEST_RUN: 2} and done.freed_bytes == 11 * GB
    assert (done.limit, done.began, done.ended) == (10 * GB, 26 * GB, 15 * GB)
    assert done.receipt == (
        "tidy freed 11.0 GB: 2 pytest runs. rlx's folders were over their 10.0 GB limit; now "
        "15.0 GB"
    )
    assert done.board is None and _board_lines() == [], "a run is no board's: said on none"
    # What is left over is pytest's: no agent's work, so no manager is asked about it.
    assert done.held == 0 and done.asked is None and nudges == []
    reading = tidy.size_reading()
    assert reading.ask is None
    assert tidy.held_said(reading) == (
        "the last pass left them over their 10.0 GB limit, at 15.0 GB, with no agents' work "
        "held, so no one was asked"
    )
    counted = tidy.last_count()
    assert counted is not None and counted.bytes == 15 * GB, "counted with rlx's folders"


def test_the_live_and_the_dead_pid_these_tests_use_are_so_on_every_platform() -> None:
    """What the guard asks (``procs.alive``; Windows asks ``OpenProcess``, never a signal)
    says this test's process runs, and :data:`DEAD` does not."""
    assert procs.alive(os.getpid()) is True
    assert procs.alive(DEAD) is False


@frees_here
def test_the_newest_three_runs_by_number_are_never_freed_whatever_their_state(
    temp: Temp,
) -> None:
    """pytest's own keep (``tmp_path_retention_count``, 3): the three highest numbers stay,
    ended or not, gaps and all. 50 GB against 10: the pass would take all it may."""
    for number in (2, 5, 9, 10, 11):
        temp.run(number, 10 * GB)

    done = tidy.periodic_pass(T0)

    assert done is not None and done.freed == {tidy.PYTEST_RUN: 2}
    assert _left(temp) == ["pytest-9", "pytest-10", "pytest-11"]


@frees_here
def test_a_run_that_moved_lately_or_whose_lock_cannot_be_told_is_kept(temp: Temp) -> None:
    """Ended means told so now: nothing at its top two levels moved for ten minutes (the
    instant between pytest making a run's folder and its lock; an xdist worker's folder, where
    the tests' own go), and a lock that names a pid that runs no more, or none at all."""
    lately = T0 - timedelta(minutes=5)
    made = temp.run(1, 4 * GB, moved=lately)  # the run's own folder moved
    worker = temp.run(2, 4 * GB, lock=DEAD)
    (worker / "popen-gw0").mkdir()
    _age(worker, QUIET)
    os.utime(worker / "popen-gw0", (lately.timestamp(), lately.timestamp()))  # a test's, inside
    temp.run(3, 4 * GB, lock="not a pid")
    temp.run(4, 4 * GB, lock="")  # made, and its pid not written yet
    temp.run(5, 4 * GB, moved=T0 + timedelta(hours=1))  # after the pass's time: a clock set back
    temp.run(6, 4 * GB, lock=DEAD)
    for number in (7, 8, 9):
        temp.run(number, 1 * GB)

    done = tidy.periodic_pass(T0)

    assert done is not None and done.freed == {tidy.PYTEST_RUN: 1}
    assert not made.with_name("pytest-6").exists(), "the one ended run there"
    assert _left(temp) == ["pytest-1", "pytest-2", "pytest-3", "pytest-4", "pytest-5"] + [
        f"pytest-{number}" for number in (7, 8, 9)
    ]


@frees_here
def test_another_user_s_runs_and_everything_else_in_the_system_temp_are_never_touched(
    temp: Temp,
) -> None:
    """Only ``pytest-<N>`` folders directly in this user's ``pytest-of-<user>``: never another
    user's, never a run by that name anywhere else, never pytest's half-deleted ``garbage-``
    folders, never a file by a run's name, never an agent's scratch folder in the temp."""
    stranger = temp.system / "pytest-of-someone-else"
    stranger.mkdir()
    for number in range(1, 6):
        temp.run(number, 10 * GB, root=stranger)
    loose = temp.run(1, 10 * GB, root=temp.system)  # a run's name, outside any pytest-of-<user>
    scratch = temp.system / "rlx-scratch-coder-1"
    scratch.mkdir()
    (scratch / "pytest-1").mkdir()
    garbage = temp.root / "garbage-0b5d"
    garbage.mkdir()
    _age(garbage, QUIET)
    temp.sizes[garbage.resolve()] = 10 * GB
    (temp.root / "pytest-0").write_text("a file by a run's name\n")
    for number in (7, 8, 9):
        temp.run(number, 1 * GB)
    before = _everything(temp.system)

    done = tidy.periodic_pass(T0)

    assert done is not None and done.began is not None and done.began > 10 * GB, "over it"
    assert done.freed == {}, "nothing here is an ended run of this user's"
    assert _everything(temp.system) == before
    assert loose.is_dir() and garbage.is_dir() and (scratch / "pytest-1").is_dir()


@uids_here
@frees_here
def test_a_pytest_of_folder_another_uid_owns_is_never_looked_in(
    temp: Temp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """pytest's own check before it uses one: the folder is this user's. One by this user's
    name that another uid owns is not this user's runs."""
    if sys.platform == "win32":  # mypy narrows on this, not on the skipif that keeps it off
        pytest.skip("no user ids on Windows")
    for number in range(1, 6):
        temp.run(number, 10 * GB)
    mine = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: mine + 1)

    assert tidy._pytest_roots() == []
    done = tidy.periodic_pass(T0)

    assert done is not None and done.freed == {}
    assert _left(temp) == [f"pytest-{number}" for number in range(1, 6)]


@links_here
@frees_here
def test_a_pytest_of_link_and_a_run_that_is_a_link_are_never_followed(
    temp: Temp, tmp_path: Path
) -> None:
    """A ``pytest-of-<user>`` that is a link is not looked in (pytest refuses one too), and a
    ``pytest-<N>`` that is a link is no run: what either points at stays."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    for number in range(1, 6):
        temp.run(number, 10 * GB, root=elsewhere)
    temp.root.rename(tmp_path / "set-aside")
    temp.root.symlink_to(elsewhere, target_is_directory=True)

    assert tidy._pytest_roots() == []
    assert tidy.periodic_pass(T0) is not None
    assert sorted(path.name for path in elsewhere.iterdir()) == [
        f"pytest-{number}" for number in range(1, 6)
    ]

    temp.root.unlink()
    (tmp_path / "set-aside").rename(temp.root)
    target = tmp_path / "a-run-elsewhere"
    target.mkdir()
    link = temp.root / "pytest-1"
    link.symlink_to(target, target_is_directory=True)
    # Quiet and lockless, the link and what it points at: only the link check keeps it (review
    # of #872, MINOR 1). Its own time is set as a link's (POSIX alone, as is this test).
    _age(target, QUIET)
    os.utime(link, (QUIET.timestamp(), QUIET.timestamp()), follow_symlinks=False)
    for number in (7, 8, 9):
        temp.run(number, 10 * GB)
    assert tidy._ended_runs(temp.root.resolve(), T0) == []
    assert target.is_dir()


@links_here
@frees_here
def test_a_link_inside_an_ended_run_goes_as_a_link_and_what_it_points_at_stays(
    temp: Temp, tmp_path: Path
) -> None:
    """Manager #8668: nothing is followed or deleted through a link. A run that goes takes a
    link in it as a link (tidy's one delete, ``cachedir.remove_dir``); pytest's own
    ``pytest-current`` link stays, as does what either points at."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("not the run's\n")
    run = temp.run(1, 10 * GB)
    (run / "test_it0" / "to-outside").symlink_to(outside, target_is_directory=True)
    _age(run, QUIET)
    for number in (2, 3, 4):
        temp.run(number, 1 * GB)
    (temp.root / "pytest-current").symlink_to(temp.root / "pytest-4", target_is_directory=True)

    done = tidy.periodic_pass(T0)

    assert done is not None and done.freed == {tidy.PYTEST_RUN: 1} and not run.exists()
    assert (outside / "keep.txt").read_text() == "not the run's\n"
    assert (temp.root / "pytest-current").is_symlink()


# --- only over the limit, and largest first with the rest ---------------------------------------


@frees_here
def test_under_the_limit_no_run_is_freed_and_rlx_tidy_by_hand_frees_none(temp: Temp) -> None:
    """The note's A7: only while over the limit. Under it the runs are counted and left to
    pytest's own cleanup; ``rlx tidy`` by hand runs the rules that free always, never this one."""
    temp.run(1, 1 * GB)
    for number in (2, 3, 4):
        temp.run(number, 1 * GB)

    done = tidy.periodic_pass(T0)

    assert done is not None and done.freed == {} and done.limit is None, "4 GB of 10: under"
    counted = tidy.last_count()
    assert counted is not None and counted.bytes == 4 * GB, "counted all the same"
    _limit(1)
    made = tidy.plan(now=T0)
    assert [item for item in made.items if item.rule == tidy.PYTEST_RUN] == []
    tidy.apply(made)
    assert _left(temp) == ["pytest-1", "pytest-2", "pytest-3", "pytest-4"]


@frees_here
def test_runs_go_largest_first_with_the_rest_of_the_pass_down_to_its_stop_line(
    temp: Temp,
) -> None:
    """One order for the whole pass (the contract: largest first, like the rest): 23 GB
    against 20, down to 16. pytest-2 (9 GB) goes first and brings it to 14 GB; the ended tree
    (7 GB) and pytest-1 (4 GB) are left for a later pass."""
    _limit(20)
    temp.tree("ended-1", 7 * GB)
    temp.run(1, 4 * GB)
    temp.run(2, 9 * GB, lock=DEAD)
    for number in (3, 4, 5):
        temp.run(number, 1 * GB)

    done = tidy.periodic_pass(T0)

    assert done is not None and done.freed == {tidy.PYTEST_RUN: 1}
    assert _left(temp) == ["pytest-1", "pytest-3", "pytest-4", "pytest-5"]
    assert temp.trees is not None and (temp.trees / "ended-1").is_dir()
    assert (done.began, done.ended, done.left) == (23 * GB, 14 * GB, 2)
    assert done.receipt == (
        "tidy freed 9.0 GB: 1 pytest run. rlx's folders were over their 20.0 GB limit; now 14.0 GB"
    )
    assert done.board is None, "said, but on no board: a run is no board's"
    stamp = tidy.read_stamp()
    assert stamp["freed"] == {tidy.PYTEST_RUN: 1} and stamp["left"] == 2


@frees_here
def test_the_manager_is_asked_only_where_rlx_s_own_folders_alone_are_over_the_limit(
    temp: Temp, project: ProjectInfo, nudges: list[str]
) -> None:
    """Review of #872, MINOR 3: pytest's runs count toward a pass that frees them, but the ask
    about agents' work waits until rlx's own folders alone are over. A live coder's tree holds
    6 GB; a live run and the newest three hold 6 GB more: 12 GB against 10, and nothing the
    pass may free. No one is asked, and that is said. Once the tree alone is over, it asks."""
    _seat_manager(project)
    assert temp.trees is not None
    tree = temp.trees / "coder-1"
    tree.mkdir()
    temp.sizes[tree.resolve()] = 6 * GB
    temp.free["bytes"] -= 6 * GB
    _live_coder(tree)
    temp.run(1, 3 * GB, lock=os.getpid())
    for number in (2, 3, 4):
        temp.run(number, 1 * GB)

    done = tidy.periodic_pass(T0)

    assert done is not None and done.freed == {} and tree.is_dir()
    assert (done.limit, done.began, done.ended, done.held) == (10 * GB, 12 * GB, 12 * GB, 6 * GB)
    assert done.asked is None and nudges == [] and _board_lines() == []
    reading = tidy.size_reading()
    assert reading.ask is None and reading.over is not None
    assert reading.over["runs_bytes"] == 6 * GB
    assert tidy.held_said(reading) == (
        "the last pass left them over their 10.0 GB limit, at 12.0 GB: 6.0 GB of it is held "
        "(live or paused agents' work, or work not pushed yet), which rlx never frees by "
        "itself; pytest's runs take 6.0 GB of it, and rlx's own folders are under the limit "
        "without them, so no one was asked"
    )

    temp.sizes[tree.resolve()] = 11 * GB  # the tree alone over: 11 GB against 10
    temp.free["bytes"] -= 5 * GB
    grown = tidy.periodic_pass(T0 + timedelta(days=1))

    assert grown is not None and grown.asked == fleet_service.MANAGER_LABEL
    assert nudges == [BOARD], "asked once rlx's own folders alone are over"


@frees_here
def test_a_pass_that_frees_a_run_and_stays_over_asks_by_what_the_runs_still_take(
    temp: Temp, project: ProjectInfo, nudges: list[str]
) -> None:
    """Review delta of #872, MINOR A: what the runs still take is the walk's size less the runs
    the pass freed. A live coder's 11 GB tree, an ended 5 GB run and the newest three at 1 GB:
    19 GB against 10. The pass frees the 5 GB run and ends at 14 GB; the runs left take 3 GB,
    so rlx's own folders alone are 11 GB, over: the manager is asked."""
    _seat_manager(project)
    assert temp.trees is not None
    tree = temp.trees / "coder-1"
    tree.mkdir()
    temp.sizes[tree.resolve()] = 11 * GB
    temp.free["bytes"] -= 11 * GB
    _live_coder(tree)
    temp.run(1, 5 * GB)
    for number in (2, 3, 4):
        temp.run(number, 1 * GB)

    done = tidy.periodic_pass(T0)

    assert done is not None and done.freed == {tidy.PYTEST_RUN: 1} and tree.is_dir()
    assert _left(temp) == ["pytest-2", "pytest-3", "pytest-4"]
    assert (done.limit, done.began, done.ended, done.held) == (10 * GB, 19 * GB, 14 * GB, 11 * GB)
    reading = tidy.size_reading()
    assert reading.over is not None and reading.over["runs_bytes"] == 3 * GB
    assert done.asked == fleet_service.MANAGER_LABEL and nudges == [BOARD]


def test_where_tidy_deletes_nothing_pytest_s_runs_are_not_counted(
    temp: Temp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #872, MINOR 2: on native Windows (``DELETES`` off; here on every platform)
    rlx frees no run, so none counts: not in the pass's count, not in the Doctor's look, and
    the Doctor never warns that a size it cannot free is over the limit."""
    monkeypatch.setattr(tidy, "DELETES", False)
    temp.run(1, 4 * GB)
    for number in (2, 3, 4):
        temp.run(number, 3 * GB)

    assert tidy._disk_roots().runs == frozenset()
    assert tidy.periodic_pass(T0) is not None
    counted = tidy.last_count()
    assert counted is not None and counted.bytes == 0, "13 GB of runs, none counted"
    assert _left(temp) == ["pytest-1", "pytest-2", "pytest-3", "pytest-4"]
    use = tidy.disk_use(budget_s=30, now=T0)
    assert (use.pytest_runs, use.total) == (0, 0)
    assert not diagnostics._over_the_limit(use)
    assert "pytest" not in diagnostics._disk_detail(use)


@frees_here
def test_a_run_that_comes_back_before_it_goes_is_skipped_and_kept(temp: Temp) -> None:
    """Each run is asked again just before it goes: one whose lock names a live process now (a
    pytest's own cleanup holds it, or a pid read late) stays, said as skipped, not failed."""
    run = temp.run(1, 4 * GB)
    for number in (2, 3, 4):
        temp.run(number, 1 * GB)
    made = tidy.Plan(roots=tidy._disk_roots())
    tidy._pytest_runs(T0, made, {})
    assert [(item.rule, item.path) for item in made.items] == [(tidy.PYTEST_RUN, run.resolve())]
    assert made.items[0].bytes == 4 * GB, "sized by the walk where the count did not"

    (run / ".lock").write_text(str(os.getpid()))
    _age(run, QUIET)
    report = tidy.apply(made)

    assert run.is_dir() and report.freed == [] and report.failed == []
    assert [why for _item, why in report.not_freed] == ["skipped: the run is no longer ended"]


def test_only_a_run_s_name_in_this_user_s_pytest_of_folder_is_allowed(tmp_path: Path) -> None:
    """``_remove``'s own check: a ``pytest-<N>`` directly in a runs root, that name alone; never
    the root itself, another name there, anything deeper, or a run's name elsewhere."""
    root = (tmp_path / "pytest-of-me").resolve()
    roots = tidy.Roots(runs=frozenset({root}))
    assert roots.allows(root / "pytest-12")
    assert not roots.allows(root)
    for refused in ("pytest-current", "garbage-1", "pytest-1x", ".lock", "pytest-12/test_it0"):
        assert not roots.allows(root / refused), refused
    assert not roots.allows(tmp_path / "pytest-12")
    inside = tidy.Roots(runs=frozenset({root}), checkouts=frozenset({root / "pytest-3" / "p"}))
    assert not inside.allows(root / "pytest-3"), "it holds a project's own checkout"


# --- the words ------------------------------------------------------------------------------------


@frees_here
def test_the_doctor_names_pytest_runs_apart_from_rlx_s_folders_and_when_rlx_frees_them(
    temp: Temp,
) -> None:
    """Measured after the temp roots in what is left of the budget, and said apart from rlx's
    folders, after them (review of #872, NIT 6: they are not rlx's), where there are any: with
    a limit, the two against it together, and when rlx frees them (manager #8668). None, and
    nothing is said of them; no limit, their size alone."""
    temp.run(1, 4 * GB)
    temp.run(2, 9 * GB, lock=os.getpid())

    use = tidy.disk_use(budget_s=30, now=T0)

    assert use.pytest_runs == 13 * GB and use.total == 13 * GB
    assert use.would_free == 0, "rlx tidy by hand frees no run"
    detail = diagnostics._disk_detail(use)
    assert detail.startswith(
        "rlx's folders take 0 B: worktrees 0 B (build caches 0 B of it), session and agent temp "
        "0 B; pytest's runs in the system temp take 13.0 GB, which count with them: 13.0 GB of "
        "their 10.0 GB limit (rlx frees the ended runs while over it); "
    ), detail
    none = diagnostics._disk_detail(tidy.DiskUse(**{**use.__dict__, "pytest_runs": 0}))
    assert "pytest" not in none, none
    assert none.startswith("rlx's folders take 0 B of their 10.0 GB limit: "), none
    unlimited = diagnostics._disk_detail(tidy.DiskUse(**{**use.__dict__, "limit": None}))
    assert "temp 0 B; pytest's runs in the system temp take 13.0 GB; " in unlimited, unlimited


@frees_here
def test_rlx_tidy_says_when_rlx_frees_pytest_runs_and_that_it_frees_none_by_hand(
    temp: Temp,
) -> None:
    """Manager #8668: the rule named in ``rlx tidy``'s words, after the size line, where this
    user has a ``pytest-of-<user>``: a dry run lists no run, and that says why."""
    temp.run(1, 4 * GB)
    for number in (2, 3, 4):
        temp.run(number, 1 * GB)

    shown = CliRunner().invoke(app, ["tidy", "--dry-run"])

    assert shown.exit_code == 0, shown.output
    assert "pytest-1" not in shown.output, "listed nowhere: tidy by hand frees no run"
    lines = shown.output.splitlines()
    said = lines.index(f"{tidy.RUNS_SAID}.")
    assert lines[said - 1].startswith("rlx's folders "), "right after the size line"
    assert "rlx config" not in tidy.RUNS_SAID and "limit_gb" not in tidy.RUNS_SAID, "R13"

    temp.root.rename(temp.root.with_name("set-aside"))
    without = CliRunner().invoke(app, ["tidy", "--dry-run"])
    assert without.exit_code == 0 and tidy.RUNS_SAID not in without.output, without.output
