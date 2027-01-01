"""OA6, PR 2: over the limit, rlx frees what is safe by itself and asks the manager about the rest.

A pass that begins over the limit frees what tidy's rules already allow (class A) largest first,
down to 80% of the limit read when it began. One that ends over it asks the project's manager
about what is held (class B), sized: once per crossing, then a day on while still over, or once
the held bytes grow by a tenth of the limit. Never the person, the needs-you lane or the bell.
The tick's estimate (the last full count plus how far the free space has dropped since) starts
a pass early when it crosses the limit, at most every ten minutes.

Every test is in the suite's sandbox: its home, its store, its system temp dir
(``no_tidy_of_the_machine``) and a stubbed free space. The plan is faked with folders in
``tmp_path``, freed by tidy's own delete; the real walk sizes them as the test says
(``cachedir.allocated_bytes``), so no gigabyte is written.
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui.views.doctor import COMMAND
from aisquare.core import cachedir, claude_accounts, paths
from aisquare.core.config import TidySettings, WatchSettings, load_config, save_config
from aisquare.core.store import store_session
from aisquare.models import CheckStatus, FleetAgent, ProjectInfo, TeamEvent, TeamSession
from aisquare.services import diagnostics, remote_needs, tidy
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services import watch as watch_service
from tests.test_remote_needs import Fleet, _sources

GB = 10**9
T0 = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
BOARD = "prj_oa6overlimit01"
PERIODIC_PASS = tidy.periodic_pass
PASS_DUE = tidy.pass_due
"""The real job, kept before the suite's fixture turns it off for every other test."""
KEPT_WHY = "commits on no remote branch yet — push them, then reap again"
"""Reap's words for an ended tree it keeps (``fleet._why_kept``)."""

frees_here = pytest.mark.skipif(
    sys.platform == "win32",
    reason="tidy deletes nothing on native Windows (manager #3647): this pins what a pass frees",
)
asks_here = pytest.mark.skipif(
    sys.platform == "win32",
    reason="rlx asks no one on native Windows, where its pass frees nothing (the manager's "
    "ruling on the Windows fix): this pins the ask",
)
links_here = pytest.mark.skipif(
    sys.platform == "win32",
    reason="it makes a symlink, which native Windows allows only with a privilege",
)


@dataclass
class Disk:
    """rlx's folders as the test sets them: each folder in the project's worktrees with the
    size the walk says, which of them the plan frees (class A, in the plan's order) or keeps
    and why, which delete fails, and the free space the volume reports."""

    trees: Path
    free: dict[str, int]
    sizes: dict[str, int] = field(default_factory=dict)
    freeable: list[str] = field(default_factory=list)
    kept: dict[str, str] = field(default_factory=dict)
    failing: set[str] = field(default_factory=set)
    freed: list[str] = field(default_factory=list)
    """Each folder freed, in the order it went."""
    walks: int = 0
    """Each walk of the worktrees."""
    other: dict[Path, int] = field(default_factory=dict)
    """Folders elsewhere in rlx's folders (the temp roots), by their real path: what each takes
    by the walk."""

    def add(self, name: str, size: int, *, freeable: bool = False, kept: str | None = None) -> Path:
        """A folder that takes ``size`` bytes, written now: the free space drops by as much."""
        path = self.trees / name
        path.mkdir()
        self.sizes[name] = size
        self.free["bytes"] -= size
        if freeable:
            self.freeable.append(name)
        if kept is not None:
            self.kept[name] = kept
        return path

    def grow(self, name: str, by: int) -> None:
        self.sizes[name] += by
        self.free["bytes"] -= by

    def temp(self, folder: Path, size: int) -> Path:
        """A folder in a temp root that takes ``size`` bytes, written now; its real path."""
        folder.mkdir(parents=True)
        real = folder.resolve()
        self.other[real] = size
        self.free["bytes"] -= size
        return real


@pytest.fixture(autouse=True)
def project(tmp_path: Path) -> ProjectInfo:
    root = tmp_path / "proj"
    (root / tidy.WORKTREES_DIR).mkdir(parents=True)
    (tmp_path / "system-temp").mkdir(exist_ok=True)  # where the pass's lock is
    with store_session() as store:
        return store.onboard_project(ProjectInfo(id=BOARD, root=root))


@pytest.fixture
def disk(project: ProjectInfo, monkeypatch: pytest.MonkeyPatch) -> Iterator[Disk]:
    """The real job back, with the free space, the plan and the walk the test's. The limit is
    25 GB, set as a number: the automatic one would move with the free space."""
    monkeypatch.setattr(tidy, "periodic_pass", PERIODIC_PASS)
    monkeypatch.setattr(tidy, "pass_due", PASS_DUE)
    made = Disk(trees=(project.root / tidy.WORKTREES_DIR).resolve(), free={"bytes": 500 * GB})
    monkeypatch.setattr(tidy, "_volume_free", lambda path: (1, made.free["bytes"]))

    def freer(name: str, path: Path, roots: tidy.Roots) -> Any:
        def run() -> str | None:
            if name in made.failing:
                raise PermissionError(13, "Permission denied", str(path))
            tidy._remove(path, roots)
            made.freed.append(name)
            made.free["bytes"] += made.sizes.pop(name)
            return None

        return run

    def plan(
        *, now: datetime | None = None, size_kept: bool = True, into: tidy.Plan | None = None
    ) -> tidy.Plan:
        result = into if into is not None else tidy.Plan()
        result.roots = tidy._disk_roots()
        for name in made.freeable:
            path = made.trees / name
            if path.exists():
                item = tidy.Item(tidy.ENDED_WORKTREE, path, made.sizes[name], BOARD)
                result.add([item], freer(name, path, result.roots))
        for name, why in made.kept.items():
            result.kept.append(tidy.Kept(tidy.ENDED_WORKTREE, made.trees / name, why))
        return result

    walk = tidy._measure
    size_of = cachedir.allocated_bytes

    def measure(roots: Any, deadline: float, *, caches: bool = False) -> Any:
        if made.trees in roots:
            made.walks += 1
        return walk(roots, deadline, caches=caches)

    def allocated(path: Any, *args: Any, **kwargs: Any) -> int:
        """What a folder in the worktrees takes, as the test says; else what it does take."""
        found = Path(path)
        if found.parent == made.trees:
            return made.sizes.get(found.name, 0)
        if found in made.other:
            return made.other[found]
        return size_of(path, *args, **kwargs)

    monkeypatch.setattr(tidy, "plan", plan)
    monkeypatch.setattr(tidy, "_measure", measure)
    monkeypatch.setattr(cachedir, "allocated_bytes", allocated)
    config = load_config()
    config.tidy = TidySettings(limit_gb=25)
    save_config(config)
    yield made


@pytest.fixture
def nudges(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str | None]]:
    calls: list[tuple[str, str | None]] = []

    def record(project_id: str, *, reason: str, board: str | None = None) -> bool:
        calls.append((project_id, board))
        return True

    monkeypatch.setattr(fleet_service, "nudge_manager", record)
    return calls


def _row(label: str, role: str, cwd: Path, **fields: Any) -> FleetAgent:
    agent = FleetAgent(
        id=f"agt_{uuid.uuid4().hex[:26]}",
        project_id=BOARD,
        label=label,
        role=role,
        pane_id="%9",
        session_id=str(uuid.uuid4()),
        cwd=cwd,
        created_at=T0 - 5 * HOUR,
        **fields,
    )
    with store_session() as store:
        return store.upsert_fleet_agent(agent)


def _seat_manager(project: ProjectInfo) -> FleetAgent:
    return _row(fleet_service.MANAGER_LABEL, "manager", project.root)


def _events() -> list[TeamEvent]:
    with store_session() as store:
        return [
            event
            for listed in store.list_projects(all=True, include_forgotten=True)
            for event in store.recent_events(listed.id, limit=200)
        ]


def _asks() -> list[TeamEvent]:
    return [event for event in _events() if event.kind == "watch"]


def _receipts() -> list[str]:
    return [event.text for event in _events() if event.kind == "note"]


def _watcher() -> watch_service.Watcher:
    fleet = Fleet(agents=[])
    return watch_service.Watcher(
        WatchSettings(auto_stop=False),
        needs_sources=lambda: replace(_sources(fleet), list_projects=list),
        stale=False,
    )


def _pass_of(watcher: watch_service.Watcher, now: datetime) -> tidy.PassReport | None:
    """A tick, the pass it started let finish, and the tick that reads what it did."""
    watcher.tick(now)
    job = watcher.tidy_job
    assert job is not None
    if job.thread is not None:
        job.thread.join(10)
        assert not job.thread.is_alive()
    return watcher.tick(now).tidied


# --- the estimate, and the early pass ----------------------------------------------------------


@frees_here
def test_an_estimate_that_crosses_starts_a_pass_early_that_frees_largest_first_down_to_80(
    disk: Disk, project: ProjectInfo, nudges: list[tuple[str, str | None]]
) -> None:
    disk.add("coder-1", 18 * GB)
    _row("coder-1", "coder", disk.trees / "coder-1")
    _seat_manager(project)
    watcher = _watcher()
    assert _pass_of(watcher, T0) is not None
    assert "early" not in tidy.read_stamp() and "over" not in tidy.read_stamp(), "under it"
    counted = tidy.last_count()
    assert counted is not None and counted.bytes == 18 * GB

    # Three ended agents' trees, 18 GB, written since: the free space drops by as much.
    for name, size in (("ended-3", 2 * GB), ("ended-2", 6 * GB), ("ended-1", 10 * GB)):
        disk.add(name, size, freeable=True)
    assert tidy.pass_due(T0 + 9 * timedelta(minutes=1)) is False, "ten minutes after a pass"
    early = _pass_of(watcher, T0 + timedelta(minutes=15))

    assert early is not None and early.early, "36 GB by the estimate: over 25 GB, an hour early"
    assert disk.freed == ["ended-1", "ended-2"], "largest first, down to 20 GB: 36 - 10 - 6"
    assert (disk.trees / "ended-3").is_dir() and early.left == 1, "left for a later pass"
    assert (early.limit, early.began, early.ended) == (25 * GB, 36 * GB, 20 * GB)
    assert early.held is None and _asks() == [] and nudges == [], "under the limit: no ask"
    assert disk.walks == 2, "one walk a pass: what went came off its total by its own size"
    counted = tidy.last_count()
    assert counted is not None and counted.bytes == 20 * GB
    assert counted.free == disk.free["bytes"], "the tick's baseline: the free space after"
    assert _receipts() == [
        "tidy freed 16.0 GB: 2 worktrees. rlx's folders were over their 25.0 GB limit; now 20.0 GB"
    ]
    stamp = tidy.read_stamp()
    assert stamp["early"] is True and stamp["left"] == 1
    assert tidy.fresh_pass(T0 + timedelta(minutes=16)) is None, "what it left, a dry run says"
    assert tidy.pass_due(T0 + timedelta(minutes=30)) is False, "the estimate is 20 GB now"


@frees_here
def test_the_stop_line_is_80_of_the_limit_where_80_and_100_part(
    disk: Disk, project: ProjectInfo, nudges: list[tuple[str, str | None]]
) -> None:
    """Review of PR 2, MINOR 2: sizes where a stop at 80% and one at the limit itself part. 36
    GB against 25: 10, 4 and 3 GB go, largest first, to 19 GB, the first total at or under
    20 GB. A stop at 25 GB would end at 22 GB, after two."""
    disk.add("coder-1", 19 * GB)
    _row("coder-1", "coder", disk.trees / "coder-1")
    for name, size in (("ended-3", 3 * GB), ("ended-2", 4 * GB), ("ended-1", 10 * GB)):
        disk.add(name, size, freeable=True)

    done = tidy.periodic_pass(T0)

    assert done is not None and disk.freed == ["ended-1", "ended-2", "ended-3"]
    assert (done.limit, done.began, done.ended, done.left) == (25 * GB, 36 * GB, 19 * GB, 0)
    assert done.held is None and _asks() == [] and nudges == []


@frees_here
def test_under_automatic_a_disk_filled_from_outside_lowers_the_limit_and_rlx_frees_and_asks(
    disk: Disk, project: ProjectInfo, nudges: list[tuple[str, str | None]]
) -> None:
    """The review of PR 2: under Automatic the limit is a tenth of the free space, so a disk
    filled from outside lowers it, and rlx's own folders, unchanged, can be over it then. By
    design (the note's §5): one early pass frees class A down to 80% of the new limit and asks
    the manager about what is held; the next ticks wait on a rise, so nothing loops."""
    config = load_config()
    config.tidy = TidySettings(limit_gb="auto")
    save_config(config)
    disk.add("coder-1", 12 * GB)
    _row("coder-1", "coder", disk.trees / "coder-1")
    _seat_manager(project)
    watcher = _watcher()
    assert _pass_of(watcher, T0) is not None
    assert "over" not in tidy.read_stamp(), "12 GB against 25 GB (a tenth of 488 GB, at most 25)"

    disk.add("ended-1", 4 * GB, freeable=True)
    disk.free["bytes"] = 100 * GB  # filled by something else: the limit is 10 GB now
    early = _pass_of(watcher, T0 + timedelta(minutes=15))

    assert early is not None and early.early and disk.freed == ["ended-1"]
    assert (early.limit, early.began, early.ended, early.held) == (
        10 * GB,
        16 * GB,
        12 * GB,
        12 * GB,
    )
    assert early.asked == fleet_service.MANAGER_LABEL and nudges == [(BOARD, BOARD)]
    [ask] = _asks()
    assert ask.text.startswith(
        "rlx's folders are over their 10.0 GB limit: 12.0 GB after tidy freed what it may by "
        "itself. Of that, the work of this project (proj) holds 12.0 GB, which rlx frees none "
        "of by itself: coder-1's worktree, 12.0 GB (coder-1 is live)."
    ), ask.text
    for minutes in (25, 40, 70):
        assert tidy.pass_due(T0 + timedelta(minutes=minutes)) is False, "no loop at the line"


def test_early_passes_are_ten_minutes_apart_and_wait_on_a_rise_once_one_ended_over(
    disk: Disk, project: ProjectInfo, nudges: list[tuple[str, str | None]]
) -> None:
    disk.add("coder-1", 30 * GB)
    _row("coder-1", "coder", disk.trees / "coder-1")
    _seat_manager(project)
    assert tidy.periodic_pass(T0) is not None
    counted = tidy.last_count()
    assert counted is not None and counted.bytes == 30 * GB, "it ended over: nothing to free"

    later = T0 + timedelta(minutes=15)
    disk.free["bytes"] -= GB // 2
    assert tidy.pass_due(later) is False, "half a GB more: no pass loops at the line"
    disk.free["bytes"] -= GB // 2
    assert tidy.pass_due(T0 + timedelta(minutes=9)) is False, "within ten minutes of a pass"
    assert tidy.pass_due(later) is True, "1 GB above where the last pass left them"
    assert tidy.pass_due(later, last_attempt=later - timedelta(minutes=5)) is False


def test_after_a_pass_that_raised_the_size_starts_none_early(disk: Disk) -> None:
    """A pass that raised is tried again on its interval, never every ten minutes (#59)."""
    disk.add("coder-1", 4 * GB)
    count = tidy.Count(4 * GB, T0, 1.0, disk.free["bytes"]).as_json()
    disk.free["bytes"] -= 30 * GB
    for failed in (False, True):
        stamp = {"last_pass_at": T0.isoformat(), "count": count}
        tidy._write_stamp({**stamp, "failed": True} if failed else stamp)
        assert tidy._early(T0 + timedelta(minutes=15), load_config().tidy, None) is not failed


@frees_here
def test_a_pass_its_stop_line_cut_short_leaves_reap_s_branch_sweep_for_later(
    tmp_path: Path,
) -> None:
    """A branch the sweep planned to delete may be a left tree's: it waits for the pass that
    frees that tree. A pass that frees all it planned sweeps as before."""
    made = tidy.Plan(roots=tidy.Roots(trees=frozenset({tmp_path.resolve()})))
    swept: list[str] = []

    def remover(path: Path) -> Any:
        def run() -> str | None:
            path.rmdir()
            return None

        return run

    for name, size in (("small", GB), ("large", 9 * GB)):
        path = tmp_path / name
        path.mkdir()
        made.add([tidy.Item(tidy.ENDED_WORKTREE, path, size)], remover(path))
    made.sweeps.append(lambda reaped: swept.append("swept"))

    cut = tidy.apply(made, down_to=(10 * GB, 2 * GB))
    assert [item.path.name for item in cut.freed] == ["large"]
    assert [item.path.name for item in cut.left] == ["small"] and swept == []
    (tmp_path / "large").mkdir()
    whole = tidy.apply(made)
    assert len(whole.freed) == 2 and whole.left == [] and swept == ["swept"]


def test_a_disk_filled_from_outside_rlx_s_folders_is_one_early_pass_with_no_ask_and_no_line(
    disk: Disk, project: ProjectInfo, nudges: list[tuple[str, str | None]]
) -> None:
    disk.add("coder-1", 4 * GB)
    _row("coder-1", "coder", disk.trees / "coder-1")
    _seat_manager(project)
    watcher = _watcher()
    assert _pass_of(watcher, T0) is not None

    disk.free["bytes"] -= 30 * GB  # written by something else, outside rlx's folders
    done = _pass_of(watcher, T0 + timedelta(minutes=15))

    assert done is not None and done.early, "34 GB by the estimate: one early pass"
    assert done.freed_bytes == 0 and done.limit is None and done.held is None
    assert _events() == [] and nudges == [], "rlx cannot free it: no ask, no line"
    assert not tidy.held_path().exists()
    counted = tidy.last_count()
    assert counted is not None and counted.bytes == 4 * GB
    assert counted.free == disk.free["bytes"], "the baseline reset: the estimate is 4 GB"
    assert tidy.pass_due(T0 + timedelta(minutes=30)) is False


def test_on_native_windows_a_pass_over_the_limit_reads_the_size_frees_nothing_and_asks_no_one(
    disk: Disk,
    project: ProjectInfo,
    nudges: list[tuple[str, str | None]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The manager's ruling on the Windows fix: where tidy deletes nothing (``DELETES``), the
    pass reads the size as anywhere else, the early pass and its ten minutes included, and
    then deletes nothing, frees nothing and asks nobody. The Doctor's row and ``rlx tidy`` say
    the size against the limit, and that rlx frees none of it by itself there."""
    monkeypatch.setattr(tidy, "DELETES", False)
    disk.add("ended-1", 10 * GB, freeable=True)
    _held_trees(disk, project)
    _seat_manager(project)

    first = tidy.periodic_pass(T0)

    assert first is not None and first.freed_bytes == 0 and first.not_freed == 1
    assert disk.freed == [] and (disk.trees / "ended-1").is_dir(), "no delete is called"
    assert first.held is None and first.asked is None and first.receipt is None
    stamp = tidy.read_stamp()
    assert stamp["count"]["bytes"] == 45 * GB and stamp["limit_bytes"] == 25 * GB
    assert "ask" not in stamp and "over" not in stamp
    assert _events() == [] and nudges == [] and not tidy.held_path().exists()

    disk.grow("coder-1", GB)  # 1 GB above where the pass left them: an early pass is due
    assert tidy.pass_due(T0 + timedelta(minutes=9)) is False, "ten minutes apart there too"
    assert tidy.pass_due(T0 + timedelta(minutes=15)), "the tick sees it due there too"
    early = tidy.periodic_pass(T0 + timedelta(minutes=15))
    assert early is not None and early.early and early.freed_bytes == 0
    assert tidy.read_stamp()["count"]["bytes"] == 46 * GB
    assert _events() == [] and nudges == [] and not tidy.held_path().exists()

    reading = tidy.size_reading()
    shown = CliRunner().invoke(app, ["tidy", "--dry-run"])
    row = diagnostics._check_disk()
    assert tidy.held_said(reading) is None, "nothing is said held where rlx asks no one"
    assert shown.exit_code == 0, shown.output
    assert f"their limit is 25.0 GB; {tidy.FREES_NOTHING_HERE}" in shown.output, shown.output
    assert row.detail.endswith(f"; {tidy.FREES_NOTHING_HERE}"), row.detail
    assert "would free" not in row.detail, "tidy frees nothing there either (reviewer #8372)"
    assert row.status is CheckStatus.warn, "over the limit: the row's one warning there (#8395)"
    assert row.ui_fix == "rlx only reports this here: on native Windows it frees nothing"
    assert shown.output.startswith(f"{tidy.REPORTS_ONLY}\n"), "rlx tidy's words lead with it"
    for words in (shown.output, row.detail, row.ui_fix or ""):
        assert "manager" not in words and "is held" not in words, words


# --- what is held, and the ask -----------------------------------------------------------------


def _held_trees(disk: Disk, project: ProjectInfo) -> None:
    """coder-1 live with 30 GB, coder-2 live with 3 GB, reviewer-1 ended with 2 GB that reap
    keeps (an unpushed commit): 35 GB, all held, over the 25 GB limit."""
    disk.add("coder-1", 30 * GB)
    disk.add("coder-2", 3 * GB)
    disk.add("reviewer-1", 2 * GB, kept=KEPT_WHY)
    _row("coder-1", "coder", disk.trees / "coder-1")
    _row("coder-2", "coder", disk.trees / "coder-2")
    _row("reviewer-1", "reviewer", disk.trees / "reviewer-1", ended_at=T0 - HOUR)


def _ask_said(file: Path) -> str:
    return (
        "rlx's folders are over their 25.0 GB limit: 35.0 GB after tidy freed what it may by "
        "itself. Of that, the work of this project (proj) holds 35.0 GB, which rlx frees none "
        "of by itself: coder-1's worktree, 30.0 GB (coder-1 is live); coder-2's worktree, "
        f"3.0 GB (coder-2 is live); reviewer-1's worktree, 2.0 GB (reviewer-1 ended; {KEPT_WHY})."
        f" Every held folder, with its path, size and why: {paths.shown(file)}"
    )


@asks_here
def test_a_held_tree_is_asked_about_once_again_a_day_on_or_once_it_grows_a_tenth(
    disk: Disk, project: ProjectInfo, nudges: list[tuple[str, str | None]]
) -> None:
    _held_trees(disk, project)
    _seat_manager(project)

    first = tidy.periodic_pass(T0)

    assert len(_asks()) == 1, "over the limit with only held trees: the manager is asked"
    assert first is not None and first.asked == fleet_service.MANAGER_LABEL
    assert (first.limit, first.began, first.ended, first.held) == (
        25 * GB,
        35 * GB,
        35 * GB,
        35 * GB,
    )
    file = tidy.held_path()
    [ask] = _asks()
    assert ask.text == _ask_said(file)
    assert nudges == [(BOARD, BOARD)], "the manager woken once, on the board it reads"
    listed = file.read_text()
    for name, why in (
        ("coder-1's worktree", "coder-1 is live"),
        ("coder-2's worktree", "coder-2 is live"),
        ("reviewer-1's worktree", f"reviewer-1 ended; {KEPT_WHY}"),
    ):
        assert name in listed and why in listed, name
    assert listed.index("coder-1's") < listed.index("coder-2's") < listed.index("reviewer-1's")

    assert tidy.periodic_pass(T0 + HOUR) is not None
    disk.grow("coder-1", 2 * GB)  # less than a tenth of the limit: 2.5 GB
    again = tidy.periodic_pass(T0 + 2 * HOUR)
    assert again is not None and again.asked is None and again.held == 37 * GB
    assert len(_asks()) == 1 and len(nudges) == 1, "not again within the day"

    disk.grow("coder-1", GB // 2)  # 2.5 GB more than when it asked
    grown = tidy.periodic_pass(T0 + 3 * HOUR)
    assert grown is not None and grown.asked == fleet_service.MANAGER_LABEL
    assert len(_asks()) == 2 and len(nudges) == 2

    assert tidy.periodic_pass(T0 + 3 * HOUR + timedelta(hours=23)) is not None
    assert len(_asks()) == 2, "a day after the last ask, not before"
    day = tidy.periodic_pass(T0 + 3 * HOUR + timedelta(days=1))
    assert day is not None and day.asked == fleet_service.MANAGER_LABEL and len(_asks()) == 3

    disk.grow("coder-1", -25 * GB)  # 12.5 GB held: under the limit, so the crossing is over
    under = tidy.periodic_pass(T0 + 4 * HOUR + timedelta(days=1))
    assert under is not None and under.limit is None and "ask" not in tidy.read_stamp()
    disk.grow("coder-1", 25 * GB)
    crossed = tidy.periodic_pass(T0 + 5 * HOUR + timedelta(days=1))
    assert crossed is not None and crossed.asked is not None, "a new crossing: asked at once"
    assert len(_asks()) == 4
    assert tidy.read_stamp()["ask"]["held_bytes"] == 37 * GB + GB // 2


@asks_here
def test_a_count_that_breaks_is_no_new_crossing(
    disk: Disk,
    project: ProjectInfo,
    nudges: list[tuple[str, str | None]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A walk that raised keeps the last ask: the next pass, still over, asks no sooner."""
    _held_trees(disk, project)
    _seat_manager(project)
    assert tidy.periodic_pass(T0) is not None and len(_asks()) == 1
    asked = tidy.read_stamp()["ask"]

    with monkeypatch.context() as broken:
        broken.setattr(tidy, "_volume_free", lambda path: 1 / 0)
        assert tidy.periodic_pass(T0 + HOUR) is not None
        assert tidy.read_stamp()["ask"] == asked
    assert tidy.periodic_pass(T0 + 2 * HOUR) is not None
    assert len(_asks()) == 1, "asked once, as the day between two asks holds"


@asks_here
def test_the_ask_is_addressed_to_the_manager_and_wakes_no_one_else(
    disk: Disk, project: ProjectInfo, nudges: list[tuple[str, str | None]]
) -> None:
    _held_trees(disk, project)
    manager = _seat_manager(project)

    assert tidy.periodic_pass(T0) is not None

    [ask] = _asks()
    assert (ask.kind, ask.to_role, ask.project_id) == ("watch", "manager", BOARD)
    assert ask.session_id is None and ask.meta is not None
    assert ask.meta.get("urgent") is False, "a manager in standby reads it when it is due"
    session = TeamSession(
        id=str(manager.session_id), project_id=BOARD, role="manager", started_at=T0, last_seen_at=T0
    )
    assert team_service.wake_class(ask, session) == "wake"
    assert nudges == [(BOARD, fleet_service.board_of_row(manager))]


OTHER = "prj_oa6overlimit02"


@asks_here
def test_the_manager_is_told_only_of_its_own_project_s_held_folders_and_given_no_target(
    disk: Disk, project: ProjectInfo, nudges: list[tuple[str, str | None]], tmp_path: Path
) -> None:
    """T2, the release risk review's MAJOR 2: on a Mac with several projects, the ask woke one
    manager with every project's held folders, named by agent label alone, which is unique only
    within a project, and "To bring them to …" read as a target. Project A's manager was told
    of project B's live coder-1 as if it were its own. Now the manager of the project holding
    the most is told of its own project's folders alone, the project named, as information:
    what the other projects' work holds is one size, never a label. Still one wake."""
    with store_session() as store:
        other = store.onboard_project(ProjectInfo(id=OTHER, root=tmp_path.resolve() / "other"))
    # The largest held folder is the other project's: the old ask named it first, to this
    # project's manager, as "coder-1's worktree".
    theirs = disk.temp(other.root / tidy.WORKTREES_DIR / "coder-1", 12 * GB)
    disk.add("coder-1", 9 * GB)
    disk.add("coder-2", 8 * GB)
    _row("coder-1", "coder", disk.trees / "coder-1")
    _row("coder-2", "coder", disk.trees / "coder-2")
    for project_id, label, role, cwd in (
        (OTHER, "coder-1", "coder", theirs),
        (OTHER, fleet_service.MANAGER_LABEL, "manager", other.root),
    ):
        with store_session() as store:
            store.upsert_fleet_agent(
                FleetAgent(
                    id=f"agt_{uuid.uuid4().hex[:26]}",
                    project_id=project_id,
                    label=label,
                    role=role,
                    pane_id="%8",
                    session_id=str(uuid.uuid4()),
                    cwd=cwd,
                    created_at=T0 - 5 * HOUR,
                )
            )
    _seat_manager(project)

    done = tidy.periodic_pass(T0)

    assert done is not None and done.asked == fleet_service.MANAGER_LABEL
    assert done.held == 29 * GB
    assert nudges == [(BOARD, BOARD)], "one manager woken, the one whose project holds the most"
    assert tidy.read_stamp()["ask"]["project"] == BOARD
    [ask] = _asks()
    assert ask.project_id == BOARD
    assert ask.text == (
        "rlx's folders are over their 25.0 GB limit: 29.0 GB after tidy freed what it may by "
        "itself. Of that, the work of this project (proj) holds 17.0 GB, which rlx frees none "
        "of by itself: coder-1's worktree, 9.0 GB (coder-1 is live); coder-2's worktree, 8.0 GB "
        "(coder-2 is live). Work that is not this project's holds 12.0 GB more. Every held "
        f"folder, with its path, size and why: {paths.shown(tidy.held_path())}"
    ), ask.text
    assert "12.0 GB (coder-1" not in ask.text, "the other project's coder-1 is not named here"
    assert "bring them" not in ask.text, "information, not a target"
    lines = tidy.held_path().read_text().splitlines()
    for tree in (disk.trees / "coder-1", theirs):
        [line] = [line for line in lines if paths.shown(tree) in line]
        assert "coder-1's worktree" in line, "the file tells the two apart by their paths"


@asks_here
def test_the_ask_names_its_project_s_three_largest_held_folders_and_counts_the_rest(
    disk: Disk, project: ProjectInfo, nudges: list[tuple[str, str | None]]
) -> None:
    """T2 (review of #867, MINOR 1): past three, the asked project's held folders are counted,
    not named, largest first: five held, three named, "and 2 more". The file names all five."""
    for number, size in enumerate((8, 7, 6, 5, 4), start=1):
        disk.add(f"coder-{number}", size * GB)
        _row(f"coder-{number}", "coder", disk.trees / f"coder-{number}")
    _seat_manager(project)

    done = tidy.periodic_pass(T0)

    assert done is not None and done.asked == fleet_service.MANAGER_LABEL
    assert done.held == 30 * GB
    [ask] = _asks()
    assert ask.text == (
        "rlx's folders are over their 25.0 GB limit: 30.0 GB after tidy freed what it may by "
        "itself. Of that, the work of this project (proj) holds 30.0 GB, which rlx frees none "
        "of by itself: coder-1's worktree, 8.0 GB (coder-1 is live); coder-2's worktree, 7.0 GB "
        "(coder-2 is live); coder-3's worktree, 6.0 GB (coder-3 is live); and 2 more. Every "
        f"held folder, with its path, size and why: {paths.shown(tidy.held_path())}"
    ), ask.text
    assert "coder-4" not in ask.text and "coder-5" not in ask.text, "counted, not named"
    listed = tidy.held_path().read_text()
    for number in range(1, 6):
        assert paths.shown(disk.trees / f"coder-{number}") in listed, number


@asks_here
def test_no_event_written_is_of_a_kind_that_reaches_the_person(
    disk: Disk, project: ProjectInfo, nudges: list[tuple[str, str | None]]
) -> None:
    """The relax principle: the bell and the needs-you lane are for rlx failing where a person
    must act. Over the limit is waiting on agents. Every event the passes write is scanned: the
    receipt (a plain note) and the ask (the watcher's line to the manager), and nothing else.
    A note with no session addressed to the manager would be the person's reply to the phone,
    which would close the manager's own open question to the person: that card stays."""
    manager = _seat_manager(project)
    with store_session() as store:
        team_service._emit(
            store,
            BOARD,
            "question",
            "merge #819 now or after INT-5?",
            session_id=manager.session_id,
        )
    disk.add("ended-1", 12 * GB, freeable=True)
    _held_trees(disk, project)
    before = [event.id for event in _events()]

    for at in (T0, T0 + timedelta(days=1)):
        assert tidy.periodic_pass(at) is not None

    with store_session() as store:
        events = store.recent_events(BOARD, limit=200)
        sessions = [
            TeamSession(
                id=str(manager.session_id),
                project_id=BOARD,
                role="manager",
                label="manager",
                started_at=T0 - HOUR,
                last_seen_at=T0,
            )
        ]
        cards = remote_needs.needs_from_board(
            events, sessions, [manager], project=project, now=datetime.now(UTC)
        )
    assert [card.kind for card in cards] == ["board_question"], "the manager's card stays"

    written = [event for event in _events() if event.id not in before]
    assert sorted(event.kind for event in written) == ["note", "watch", "watch"]
    for event in written:
        assert event.kind not in team_service.HUMAN_BOARD_KINDS, event
        assert event.kind not in ("question", "result", "attention"), event
        if event.kind == "note":
            assert event.to_role is None and event.session_id is None, event
        else:
            assert event.to_role == "manager", event
        assert not (
            event.session_id is None and event.kind in remote_needs._NEEDS_REPLIED and event.to_role
        ), f"a reply of the person's to the phone: {event}"


@asks_here
def test_with_no_manager_seated_nothing_is_written_and_the_doctor_and_tidy_say_so(
    disk: Disk, project: ProjectInfo, nudges: list[tuple[str, str | None]]
) -> None:
    _held_trees(disk, project)

    done = tidy.periodic_pass(T0)

    assert done is not None
    assert _events() == [] and nudges == [], "no note, no one woken"
    row = diagnostics._check_disk()
    said = (
        "the last pass left them over their 25.0 GB limit, at 35.0 GB: 35.0 GB of it is held "
        "(live or paused agents' work, or work not pushed yet), which rlx never frees by "
        "itself; no manager is seated to ask, so no one was asked"
    )
    assert said in row.detail, row.detail
    assert row.status is CheckStatus.ok, "over the limit is no warning: nothing failed"
    assert COMMAND.search(row.detail) is None, "R13: asq's row names no command"
    shown = CliRunner().invoke(app, ["tidy", "--dry-run"])
    assert f"{said[0].upper()}{said[1:]}." in shown.stdout, shown.stdout
    assert f"What is held, and why: {paths.shown(tidy.held_path())}" in shown.stdout
    assert done.held == 35 * GB and done.asked is None

    _seat_manager(project)
    later = tidy.periodic_pass(T0 + HOUR)
    assert later is not None and later.asked == fleet_service.MANAGER_LABEL, "seated: asked now"
    assert len(_asks()) == 1
    row = diagnostics._check_disk()
    assert "; the project's manager was asked " in row.detail, row.detail


def _session_folder(project_slug: str, session_id: str) -> Path:
    """A session's own temp folder in the accounts' temp root: ``<slot>/claude-<uid>/<project>/
    <session>``, as a launch on slot 2 leaves it."""
    return claude_accounts.tmp_root() / "2" / "claude-501" / project_slug / session_id


@asks_here
def test_the_accounts_temp_is_held_per_session_and_asked_of_its_session_s_project(
    disk: Disk, project: ProjectInfo, nudges: list[tuple[str, str | None]]
) -> None:
    """Review of PR 2, MINOR 1: the accounts' temp was sized by slot (``…/claude-accounts/2``),
    which no row names, so a seated manager was never asked, and the Doctor said none was
    seated. Each session's own folder is sized now, named by its session's row, and counts to
    that row's project, or, with no row, to the board the session is on. A folder no session
    names is held by its path, said once."""
    _seat_manager(project)
    reviewer = _row("reviewer-1", "reviewer", disk.trees / "reviewer-1", ended_at=T0 - HOUR)
    by_hand = str(uuid.uuid4())
    with store_session() as store:
        store.upsert_session(
            TeamSession(id=by_hand, project_id=BOARD, started_at=T0 - HOUR, last_seen_at=T0)
        )
    mine = disk.temp(_session_folder("-proj", str(reviewer.session_id)), 20 * GB)
    on_board = disk.temp(_session_folder("-proj", by_hand), 3 * GB)
    stranger = disk.temp(_session_folder("-elsewhere", str(uuid.uuid4())), 8 * GB)

    done = tidy.periodic_pass(T0)

    assert done is not None and done.asked == fleet_service.MANAGER_LABEL
    assert done.held is not None and 31 * GB <= done.held < 31 * GB + 10**6
    assert nudges == [(BOARD, BOARD)] and tidy.read_stamp()["ask"]["project"] == BOARD
    [ask] = _asks()
    assert (
        "which rlx frees none of by itself: reviewer-1's session temp, 20.0 GB (reviewer-1 "
        "ended; tidy keeps its session's temp for now); "
    ) in ask.text, ask.text
    assert paths.shown(on_board) in ask.text, "the session on this board is this project's"
    assert paths.shown(stranger) not in ask.text, "no project is named for it: not this one's"
    assert " Work that is not this project's holds 8.0 GB more." in ask.text, ask.text
    lines = tidy.held_path().read_text().splitlines()
    assert lines[2].endswith(f"20.0 GB  reviewer-1's session temp  {paths.shown(mine)}"), lines
    for folder in (stranger, on_board):
        [line] = [line for line in lines if paths.shown(folder) in line]
        assert line.count(paths.shown(folder)) == 1, f"named once, by its path: {line}"
    slot = paths.shown(claude_accounts.tmp_root().resolve() / "2")
    assert not any(line.endswith(slot) for line in lines), "a slot is no held folder"


@asks_here
def test_a_session_s_temp_no_row_names_counts_to_the_board_its_session_is_on(
    disk: Disk, project: ProjectInfo, nudges: list[tuple[str, str | None]]
) -> None:
    """A session launched by hand has no fleet row, and its board is known: what its temp holds
    is asked of that board's manager."""
    _seat_manager(project)
    by_hand = str(uuid.uuid4())
    with store_session() as store:
        store.upsert_session(
            TeamSession(id=by_hand, project_id=BOARD, started_at=T0 - HOUR, last_seen_at=T0)
        )
    folder = disk.temp(_session_folder("-proj", by_hand), 30 * GB)

    done = tidy.periodic_pass(T0)

    assert done is not None and done.asked == fleet_service.MANAGER_LABEL
    assert nudges == [(BOARD, BOARD)] and tidy.read_stamp()["ask"]["project"] == BOARD
    [ask] = _asks()
    assert f"which rlx frees none of by itself: {paths.shown(folder)}, 30.0 GB (" in ask.text, (
        ask.text
    )


@links_here
def test_a_walk_of_the_accounts_temp_sizes_each_session_and_totals_what_its_slots_take(
    tmp_path: Path,
) -> None:
    """The walk's entries under the accounts' temp root are each session's own folder and
    whatever else lies on the way, never a slot; its total is what the slots take whole, the
    folders on the way counted for themselves. Links are never followed."""
    root = claude_accounts.tmp_root()
    user = root / "2" / "claude-501"
    session = user / "-proj" / str(uuid.uuid4())
    other = root / "3" / "claude-501" / "-other" / str(uuid.uuid4())
    for folder in (session, other, user / "s" / "29922988", root / "2" / "cc-socks"):
        folder.mkdir(parents=True)
    (session / "a.bin").write_bytes(b"a" * 50_000)
    (user / "-proj" / "notes.txt").write_bytes(b"n" * 30_000)
    (root / "2" / "cc-socks" / "sock").write_bytes(b"s" * 20_000)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "big.bin").write_bytes(b"b" * 400_000)
    (user / "-proj" / "link").symlink_to(outside)
    real = root.resolve()

    walked = tidy._measure([real], float("inf"))

    slots = [real / "2", real / "3"]
    assert walked.bytes == sum(cachedir.allocated_bytes(slot) for slot in slots)
    shown = {path.relative_to(real).as_posix() for path, _size in walked.sizes}
    assert shown == {
        f"2/claude-501/-proj/{session.name}",
        "2/claude-501/-proj/notes.txt",
        "2/claude-501/-proj/link",
        "2/claude-501/s/29922988",
        "2/cc-socks",
        f"3/claude-501/-other/{other.name}",
    }
    sizes = dict(walked.sizes)
    assert sizes[real / "2/claude-501/-proj/link"] < 400_000, "a link counts for itself alone"


@asks_here
def test_where_no_project_can_be_named_for_what_is_held_rlx_says_that_and_asks_no_one(
    disk: Disk, project: ProjectInfo, nudges: list[tuple[str, str | None]]
) -> None:
    """With a manager seated, a session's temp no row or board names: no one is asked, and the
    Doctor and ``rlx tidy`` say that no project could be named, never that no manager is
    seated (review of PR 2, MINOR 1, the reviewer's probe P3). A folder named by no session id
    is never looked up: the store reads an id's prefix too."""
    _seat_manager(project)
    prefixed = f"29922988{str(uuid.uuid4())[8:]}"  # a session on the board whose id starts so
    with store_session() as store:
        store.upsert_session(
            TeamSession(id=prefixed, project_id=BOARD, started_at=T0 - HOUR, last_seen_at=T0)
        )
    disk.temp(_session_folder("-elsewhere", str(uuid.uuid4())), 29 * GB)
    disk.temp(_session_folder("s", "29922988"), GB)

    done = tidy.periodic_pass(T0)

    assert done is not None and done.asked is None and done.held is not None
    assert _events() == [] and nudges == [], "no one is asked, no one is woken"
    assert tidy.read_stamp()["ask"]["project"] is None
    said = "; rlx could not tell which project it belongs to, so no one was asked"
    row = diagnostics._check_disk()
    assert said in row.detail and "no manager is seated" not in row.detail, row.detail
    assert row.status is CheckStatus.ok, "over the limit is no warning: nothing failed"
    shown = CliRunner().invoke(app, ["tidy", "--dry-run"]).stdout
    assert f"{said[2:]}." in shown.replace("\n", " "), shown


# --- a delete that fails --------------------------------------------------------------------------


@frees_here
def test_a_delete_that_fails_is_said_once_and_the_pass_goes_on(disk: Disk) -> None:
    disk.add("ended-1", 2 * GB, freeable=True)
    disk.add("ended-2", 3 * GB, freeable=True)
    disk.failing.add("ended-1")

    first = tidy.periodic_pass(T0)

    assert first is not None and disk.freed == ["ended-2"], "the pass goes on past it"
    disk.add("ended-3", 4 * GB, freeable=True)
    second = tidy.periodic_pass(T0 + HOUR)
    assert second is not None and disk.freed == ["ended-2", "ended-3"]
    assert sorted(_receipts()) == [
        "tidy freed 3.0 GB: 1 worktree. 1 path could not be freed",
        "tidy freed 4.0 GB: 1 worktree",
    ], "said once"
    assert (first.not_freed, first.failed_anew, second.failed_anew) == (1, 1, 0)

    failed = disk.trees / "ended-1"
    row = diagnostics._check_disk()
    assert f"the last pass could not free 1 path: {paths.shown(failed)}" in row.detail
    assert row.status is CheckStatus.warn, "ruled (NIT 2): rlx failed, a person may have to act"
    assert row.ui_fix is not None and row.ui_fix.endswith(
        f"; A path rlx could not free {diagnostics.DISK_FAILED_BY_HAND}"
    ), "no watcher here: nothing tries it again by itself, so that is not said"
    assert row.fix is not None and row.fix.endswith(
        "; rlx tidy --dry-run says why each was not freed"
    )
    assert diagnostics._disk_failed_in_app(60, True).startswith("rlx tries each again at its next")
    for words in (row.detail, row.ui_fix):
        assert COMMAND.search(words) is None, words
    shown = CliRunner().invoke(app, ["tidy", "--dry-run"]).stdout
    tail = shown[shown.index("the last periodic pass could not free:") :]
    assert paths.shown(failed) in tail and "Permission denied" in tail, shown


@frees_here
def test_a_path_under_1_gb_that_could_not_be_freed_is_the_doctor_s_warning_by_itself(
    disk: Disk,
) -> None:
    """Review of PR 2 at bcb718f1, MINOR 1: a path the last pass could not free warns the Doctor's
    disk row by itself (ruled on NIT 2 of the first review: rlx failed, and a person may have to
    act), not only beside 1 GB tidy would free. Under 1 GB, the 1 GB rule says nothing, so the
    warning, the shell's fix and asq's words are the failed path's alone."""
    disk.add("ended-1", GB // 2, freeable=True)
    disk.failing.add("ended-1")
    done = tidy.periodic_pass(T0)
    assert done is not None and done.failed_anew == 1 and disk.freed == []

    row = diagnostics._check_disk()

    failed = disk.trees / "ended-1"
    assert f"the last pass could not free 1 path: {paths.shown(failed)}" in row.detail
    assert "tidy would free 500.0 MB" in row.detail, "under the 1 GB rule"
    assert row.status is CheckStatus.warn, "the failed path alone"
    assert row.ui_fix == f"A path rlx could not free {diagnostics.DISK_FAILED_BY_HAND}"
    assert row.fix == "rlx tidy --dry-run says why each was not freed"


@frees_here
def test_a_delete_that_fails_in_a_pass_that_frees_under_a_gb_is_said_on_the_board_once(
    disk: Disk,
) -> None:
    """Review of PR 2, NIT 1: a receipt is said for 1 GB freed; a failed delete in a pass that
    freed less went unsaid, and the next pass took it as known, so it was never said on a
    board. It is said whatever the pass freed, once; where the pass freed nothing, on the board
    of what it could not free."""
    disk.add("ended-1", 2 * GB, freeable=True)
    disk.failing.add("ended-1")
    first = tidy.periodic_pass(T0)
    disk.add("ended-2", GB // 2, freeable=True)
    second = tidy.periodic_pass(T0 + HOUR)
    disk.add("ended-3", GB // 2, freeable=True)
    disk.add("ended-4", GB // 4, freeable=True)
    disk.failing.add("ended-4")
    third = tidy.periodic_pass(T0 + 2 * HOUR)
    fourth = tidy.periodic_pass(T0 + 3 * HOUR)

    assert disk.freed == ["ended-2", "ended-3"]
    passes = [done for done in (first, second, third, fourth) if done is not None]
    assert [done.failed_anew for done in passes] == [1, 0, 1, 0]
    assert [done.receipt for done in passes] == [
        "tidy could not free 1 path",
        None,
        "tidy freed 500.0 MB: 1 worktree. 1 path could not be freed",
        None,
    ]
    assert passes[0].board == BOARD, "freed nothing: the board of what it could not free"
    assert sorted(_receipts()) == [
        "tidy could not free 1 path",
        "tidy freed 500.0 MB: 1 worktree. 1 path could not be freed",
    ], "each failed delete said once on the board"


def test_a_re_check_that_declines_is_no_failed_delete(disk: Disk) -> None:
    """What a re-check keeps (its agent back, reap's reason) is rlx's choice, not a failure: not
    said as one, nor named by the Doctor."""
    tree = disk.add("ended-1", 2 * GB)
    made = tidy.Plan()
    made.roots = tidy._disk_roots()
    made.add(
        [tidy.Item(tidy.ENDED_WORKTREE, tree, 2 * GB, BOARD)],
        lambda: "skipped: the agent is paused or back since the plan",
    )
    done = tidy.apply(made)
    assert len(done.not_freed) == 1 and done.failed == []


# --- the words ------------------------------------------------------------------------------------


def test_the_receipt_says_why_and_rlx_tidy_s_words_name_no_key_or_command() -> None:
    report = tidy.PassReport(
        at=T0,
        freed_bytes=14_200_000_000,
        freed={tidy.ENDED_WORKTREE: 3, tidy.IDLE_BUILD_CACHE: 8},
        not_freed=2,
        kept=0,
        failed_anew=2,
        limit=25 * GB,
        began=63 * GB,
        ended=49 * GB,
    )
    said = tidy.receipt_text(report)
    assert said == (
        "tidy freed 14.2 GB: 3 worktrees, 8 build caches. rlx's folders were over their 25.0 GB "
        "limit; now 49.0 GB. 2 paths could not be freed"
    )
    reading = tidy.SizeReading(
        "auto",
        267 * GB,
        25 * GB,
        None,
        over={"limit": 25 * GB, "began": 30 * GB, "ended": 19_800_000_000},
    )
    found = tidy.held_said(reading, T0)
    assert found == (
        "the last pass found them over their 25.0 GB limit, at 30.0 GB, and freed them down to "
        "19.8 GB"
    )
    for words in (said, found):
        assert "limit_gb" not in words and COMMAND.search(words) is None, words
