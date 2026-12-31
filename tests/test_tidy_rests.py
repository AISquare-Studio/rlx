"""WT1: Tidy's periodic pass costs the watcher little, however much rlx's folders hold.

A watcher used a third of a CPU core all day. Its own looks took 4 %. The rest was Tidy's pass on
its thread: 217 GB of live agents' work, over a 50 GB limit that no pass could bring it under, was
counted anew for ten minutes, and the next pass began three minutes after. Now a pass rests from
its end, a count rests twenty times as long as it took, and the look for repositories opens only
the files it has not read. What is never freed is as before; what may be is freed every hour.

A resting count is an old one. What came and went since is no part of it, and where the free space
says that a new one could answer differently, it is taken (review of #1079).
"""

from __future__ import annotations

import os
import sys
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aisquare.core import cachedir
from aisquare.core.config import load_config, save_config
from aisquare.models import ProjectInfo
from aisquare.services import tidy
from tests.test_tidy_over_the_limit import (
    GB,
    HOUR,
    T0,
    Disk,
    _asks,
    _held_trees,
    _row,
    _seat_manager,
    asks_here,
    disk,  # noqa: F401 — a fixture
    frees_here,
    nudges,  # noqa: F401 — a fixture
    project,  # noqa: F401 — a fixture, autouse
)

MINUTE = timedelta(minutes=1)
SIGNATURE = b"# v2 git bundle\n"
numbers_here = pytest.mark.skipif(
    sys.platform == "win32", reason="a folder's listing says no file numbers there: none is kept"
)


def _took(seconds: float) -> None:
    """The last pass's count, as if it had taken ``seconds``."""
    stamp = tidy.read_stamp()
    stamp["count"]["seconds"] = seconds
    tidy._write_stamp(stamp)


def _counted() -> tidy.Count:
    found = tidy.last_count()
    assert found is not None
    return found


def _ended(at: Any) -> None:
    stamp = tidy.read_stamp()
    stamp["ended_at"] = at.isoformat()
    tidy._write_stamp(stamp)


# --- the pause --------------------------------------------------------------------------------


def test_the_pause_before_an_early_pass_is_counted_from_the_last_ones_end(disk: Disk) -> None:  # noqa: F811
    disk.add("coder-1", 30 * GB)
    assert tidy.periodic_pass(T0) is not None
    assert tidy.read_stamp()["ended_at"] >= T0.isoformat(timespec="seconds")
    disk.grow("coder-1", 2 * GB)
    _ended(T0 + 13 * MINUTE)
    assert tidy.pass_due(T0 + 16 * MINUTE) is False, "three minutes after its end: as it was"
    assert tidy.pass_due(T0 + 22 * MINUTE) is False
    assert tidy.pass_due(T0 + 23 * MINUTE) is True


def test_a_stamp_that_does_not_say_when_the_pass_ended_counts_from_its_start(disk: Disk) -> None:  # noqa: F811
    """0.10.6's stamp, read by the release after it."""
    disk.add("coder-1", 30 * GB)
    assert tidy.periodic_pass(T0) is not None
    stamp = tidy.read_stamp()
    del stamp["ended_at"]
    tidy._write_stamp(stamp)
    disk.grow("coder-1", 2 * GB)
    assert tidy.pass_due(T0 + 9 * MINUTE) is False and tidy.pass_due(T0 + 10 * MINUTE) is True


# --- the count --------------------------------------------------------------------------------


@asks_here
def test_a_dear_count_rests_and_the_ask_about_it_stays(
    disk: Disk,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    nudges: list[tuple[str, str | None]],  # noqa: F811
) -> None:
    _held_trees(disk, project)
    _seat_manager(project)
    assert tidy.periodic_pass(T0) is not None and disk.walks == 1
    _took(600)
    asked = tidy.read_stamp()["ask"]
    disk.grow("coder-1", 3 * GB)
    assert tidy.pass_due(T0 + 30 * MINUTE) is False, "none early: it would be there to count"
    for hours in (1, 2):
        assert tidy.periodic_pass(T0 + hours * HOUR) is not None, "the hourly pass goes on"
    stamp = tidy.read_stamp()
    assert disk.walks == 1 and stamp["ask"] == asked and stamp["over"]["ended"] == 35 * GB
    assert stamp["count"]["bytes"] == 35 * GB, "as counted"
    assert len(_asks()) == 1 and len(nudges) == 1, "no second ask for the same crossing"
    late = tidy.periodic_pass(T0 + 3 * HOUR)  # 20 x 600 s is 3 h 20 min: three hours at most
    assert late is not None and disk.walks == 2 and late.held == 38 * GB
    assert late.asked is not None and len(_asks()) == 2, "3 GB more held: said at the next count"


@frees_here
def test_while_a_count_rests_what_ended_is_freed_every_hour(
    disk: Disk,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    disk.add("coder-1", 30 * GB)
    assert tidy.periodic_pass(T0) is not None
    _took(600)
    before = tidy.last_count()
    disk.add("ended-1", 4 * GB, freeable=True)
    done = tidy.periodic_pass(T0 + HOUR)
    assert done is not None and disk.freed == ["ended-1"] and disk.walks == 1
    after = tidy.last_count()
    assert before is not None and after is not None and before.free is not None
    assert after.at == before.at and after.seconds == 600, "the same count, resting on"
    assert after.bytes == before.bytes, "what came since was never in it"
    assert tidy.estimate(after, disk.free["bytes"]) == 30 * GB, "4 GB came and went: as it was"


@frees_here
def test_what_a_resting_count_held_comes_off_it_once_freed(disk: Disk) -> None:  # noqa: F811
    disk.add("coder-1", 22 * GB)
    disk.add("ended-1", 6 * GB, freeable=True)
    disk.failing.add("ended-1")
    assert tidy.periodic_pass(T0) is not None
    _took(600)
    disk.failing.clear()
    disk.grow("coder-1", 1 * GB)
    assert tidy.periodic_pass(T0 + HOUR) is not None and disk.freed == ["ended-1"]
    assert disk.walks == 1 and _counted().bytes == 23 * GB
    assert tidy.estimate(_counted(), disk.free["bytes"]) == 23 * GB, "28 counted, 1 came, 6 went"
    assert "over" not in tidy.read_stamp(), "under the limit now"
    disk.grow("coder-1", 1 * GB)
    assert tidy.estimate(_counted(), disk.free["bytes"]) == 24 * GB, "and what comes next is seen"


@asks_here
def test_what_came_and_was_freed_while_a_count_rests_makes_no_second_ask(
    disk: Disk,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    nudges: list[tuple[str, str | None]],  # noqa: F811
) -> None:
    """11 GB came and went, and came off the 35 GB counted before: 24 GB, under the limit, so the
    ask was dropped, and the next count asked again three hours after the first."""
    _held_trees(disk, project)
    _seat_manager(project)
    assert tidy.periodic_pass(T0) is not None
    _took(600)
    asked = tidy.read_stamp()["ask"]
    disk.add("ended-1", 11 * GB, freeable=True)
    assert tidy.periodic_pass(T0 + HOUR) is not None and disk.freed == ["ended-1"]
    stamp = tidy.read_stamp()
    assert disk.walks == 1 and stamp["ask"] == asked and stamp["count"]["bytes"] == 35 * GB
    assert tidy.periodic_pass(T0 + 3 * HOUR) is not None and disk.walks == 2
    assert len(_asks()) == 1 and len(nudges) == 1, "still the same crossing, within the day"


@frees_here
def test_the_stop_line_under_a_resting_count_is_met_by_what_there_is_now(disk: Disk) -> None:  # noqa: F811
    """42 GB now, 26 GB of it counted: freed down to the line at 20 GB, not to 26 GB."""
    disk.add("coder-1", 10 * GB)
    disk.add("ended-0", 16 * GB, freeable=True)
    disk.failing.add("ended-0")
    assert tidy.periodic_pass(T0) is not None
    _took(600)
    disk.failing.clear()
    for name in ("ended-1", "ended-2"):
        disk.add(name, 8 * GB, freeable=True)
    assert tidy.periodic_pass(T0 + HOUR) is not None and disk.walks == 1
    assert disk.freed == ["ended-0", "ended-1"], "18 GB left: under the line, and no further"
    assert tidy.estimate(_counted(), disk.free["bytes"]) == 18 * GB


@asks_here
def test_what_other_programs_wrote_is_not_said_to_be_rlxs(
    disk: Disk,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    nudges: list[tuple[str, str | None]],  # noqa: F811
) -> None:
    """35 GB counted, then a download of 100 GB: the Doctor said the folders were at 135 GB."""
    _held_trees(disk, project)
    _seat_manager(project)
    assert tidy.periodic_pass(T0) is not None
    before = tidy.held_said(tidy.size_reading(), T0 + HOUR)
    _took(600)
    disk.free["bytes"] -= 100 * GB
    assert tidy.periodic_pass(T0 + HOUR) is not None and disk.walks == 1
    assert before is not None and "at 35.0 GB" in before and "was asked" in before
    assert tidy.held_said(tidy.size_reading(), T0 + HOUR) == before


def test_nor_does_it_turn_the_reason_why_no_one_was_asked(disk: Disk) -> None:  # noqa: F811
    disk.add("coder-1", 30 * GB)
    assert tidy.periodic_pass(T0) is not None
    _took(600)
    stamp = tidy.read_stamp()
    stamp["over"] = {
        "limit": 25 * GB,
        "began": 30 * GB,
        "ended": 30 * GB,
        "held_bytes": 15 * GB,
        "runs_bytes": 15 * GB,
    }
    tidy._write_stamp(stamp)
    disk.free["bytes"] -= 12 * GB
    assert tidy.periodic_pass(T0 + HOUR) is not None and disk.walks == 1
    said = tidy.held_said(tidy.size_reading())
    assert said is not None and "pytest's runs take 15.0 GB of it" in said, said


# --- when a rest ends -------------------------------------------------------------------------


@asks_here
def test_room_that_was_made_is_seen_by_the_next_hourly_pass(
    disk: Disk,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    nudges: list[tuple[str, str | None]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _held_trees(disk, project)
    _seat_manager(project)
    assert tidy.periodic_pass(T0) is not None and "ask" in tidy.read_stamp()
    _took(600)
    runs: list[Any] = []
    monkeypatch.setattr(tidy, "_pytest_runs", lambda at, made, sizes: runs.append(at))
    disk.grow("coder-1", -5 * GB)
    assert tidy.periodic_pass(T0 + HOUR) is not None
    assert disk.walks == 1 and "ask" in tidy.read_stamp(), "30 GB at the least: over all the same"
    disk.grow("coder-1", -8 * GB)
    runs.clear()
    assert tidy.periodic_pass(T0 + 2 * HOUR) is not None
    stamp = tidy.read_stamp()
    assert disk.walks == 2 and stamp["count"]["bytes"] == 22 * GB
    assert "ask" not in stamp and "over" not in stamp and runs == [], "under it, and known to be"


@asks_here
def test_room_made_after_a_crossing_counted_out_of_turn_is_seen_too(
    disk: Disk,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    nudges: list[tuple[str, str | None]],  # noqa: F811
) -> None:
    """A rest that ended for good reason uses nothing up: the manager was asked, and did it."""
    disk.add("coder-1", 20 * GB)
    _row("coder-1", "coder", disk.trees / "coder-1")
    _seat_manager(project)
    assert tidy.periodic_pass(T0) is not None
    _took(600)
    disk.grow("coder-1", 6 * GB)
    assert tidy.periodic_pass(T0 + 15 * MINUTE) is not None and disk.walks == 2
    _took(600)
    assert len(_asks()) == 1 and not _counted().out_of_turn
    disk.grow("coder-1", -8 * GB)
    assert tidy.periodic_pass(T0 + 75 * MINUTE) is not None
    assert disk.walks == 3 and "ask" not in tidy.read_stamp()


@asks_here
@pytest.mark.parametrize("how", ["they grew", "the limit was set lower"])
def test_a_first_crossing_is_counted_and_asked_about_as_before(
    disk: Disk,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    nudges: list[tuple[str, str | None]],  # noqa: F811
    how: str,
) -> None:
    disk.add("coder-1", 20 * GB)
    _row("coder-1", "coder", disk.trees / "coder-1")
    _seat_manager(project)
    assert tidy.periodic_pass(T0) is not None and _asks() == []
    _took(600)
    at = T0 + HOUR
    if how == "they grew":
        disk.grow("coder-1", 6 * GB)
        at = T0 + 15 * MINUTE
        assert tidy.pass_due(at) is True, "early, though the count rests"
    else:
        config = load_config()
        config.tidy.limit_gb = 15.0
        save_config(config)
    assert tidy.periodic_pass(at) is not None
    assert disk.walks == 2 and len(_asks()) == 1


@pytest.mark.parametrize("what", ["filled", "emptied"])
def test_another_programs_files_end_one_rest_and_no_more(
    disk: Disk,  # noqa: F811
    what: str,
) -> None:
    """The free space is the whole disk's. A count that it ended the rest of, for nothing, rests
    its three hours, or a busy disk would bring back a count at every pass."""
    disk.add("coder-1", (20 if what == "filled" else 30) * GB)
    by = (-8 if what == "filled" else 8) * GB
    assert tidy.periodic_pass(T0) is not None
    _took(600)
    disk.free["bytes"] += by
    assert tidy.periodic_pass(T0 + HOUR) is not None and disk.walks == 2
    _took(600)
    for hours in (2, 3):
        disk.free["bytes"] += by
        assert tidy.pass_due(T0 + hours * HOUR - 30 * MINUTE) is False, "nor one early"
        assert tidy.periodic_pass(T0 + hours * HOUR) is not None and disk.walks == 2, hours
    assert tidy.periodic_pass(T0 + 4 * HOUR) is not None and disk.walks == 3


@frees_here
def test_a_pass_over_the_limit_by_a_resting_count_frees_the_ended_test_runs_too(
    disk: Disk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disk.add("coder-1", 30 * GB)
    assert tidy.periodic_pass(T0) is not None
    asked: list[Any] = []
    monkeypatch.setattr(tidy, "_pytest_runs", lambda at, made, sizes: asked.append(at))
    _took(600)
    assert tidy.periodic_pass(T0 + HOUR) is not None and asked == [T0 + HOUR]


@pytest.mark.parametrize(("seconds", "rests"), [(120, 40), (600, 180), (858, 180), (7200, 180)])
def test_a_count_rests_twenty_times_its_cost_and_three_hours_at_most(
    seconds: float, rests: int
) -> None:
    count = tidy.Count(1, T0, seconds, None)
    assert tidy._rests(count, T0) and tidy._rests(count, T0 + (rests - 1) * MINUTE)
    assert not tidy._rests(count, T0 + rests * MINUTE)
    assert not tidy._rests(count, T0 - MINUTE), "a clock set back: taken anew"


def test_a_count_of_seconds_is_taken_as_often_as_before(disk: Disk) -> None:  # noqa: F811
    disk.add("coder-1", 30 * GB)
    for hours in range(4):
        assert tidy.periodic_pass(T0 + hours * HOUR) is not None
        _took(30)
    assert disk.walks == 4


# --- the look for a repository ---------------------------------------------------------------


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each file the look for a repository opens."""
    names: list[str] = []
    real = cachedir._bundle_or_unread

    def read(path: Path | str) -> bool | None:
        names.append(Path(path).name)
        return real(path)

    monkeypatch.setattr(cachedir, "_bundle_or_unread", read)
    return names


def _aged(root: Path) -> None:
    """Every file of ``root`` last written an hour ago, by the clock the memory goes by."""
    hour = time.time() - 3600
    for path in root.rglob("*"):
        if path.is_file():
            os.utime(path, (hour, hour))


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "work"
    for where in ("a", "a/b", "c"):
        (root / where).mkdir(parents=True)
        for name in ("one", "two"):
            (root / where / f"{name}.txt").write_bytes(b"x" * len(SIGNATURE))
    _aged(root)
    monkeypatch.setattr(cachedir.ReadBefore, "SETTLED_S", -60.0)  # a changed time is just now
    return root


@numbers_here
def test_a_folder_read_before_is_not_opened_again(folder: Path, opened: list[str]) -> None:
    files = cachedir.ReadBefore()
    for walk in range(4):
        files.begin()
        with cachedir.remembering(files):
            assert cachedir.holds_repository(folder) is False
        assert len(opened) == 6, f"walk {walk}"
    assert cachedir.holds_repository(folder) is False and len(opened) == 12, "as ever outside it"


@numbers_here
@pytest.mark.parametrize("how", ["written over", "new", "put in its place", "renamed in"])
def test_a_bundle_that_came_since_is_found(
    folder: Path, opened: list[str], how: str, tmp_path: Path
) -> None:
    """Same size, and its time set back to what it was: git's own file is never missed."""
    files = cachedir.ReadBefore()
    files.begin()
    with cachedir.remembering(files):
        assert cachedir.holds_repository(folder) is False
    old = folder / "a" / "b" / "one.txt"
    times = old.stat()
    if how == "written over":
        old.write_bytes(SIGNATURE)
        os.utime(old, ns=(times.st_atime_ns, times.st_mtime_ns))
    elif how == "new":
        (folder / "a" / "b" / "three").write_bytes(SIGNATURE)
    else:
        made = tmp_path / "made"
        made.write_bytes(SIGNATURE)
        os.utime(made, ns=(times.st_atime_ns, times.st_mtime_ns))
        made.replace(old if how == "put in its place" else old.with_name("four"))
    files.begin()
    with cachedir.remembering(files):
        assert cachedir.holds_repository(folder) is True


@numbers_here
def test_a_folder_written_a_moment_ago_and_one_with_an_unreadable_file_are_read_each_time(
    folder: Path, opened: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cachedir.ReadBefore, "SETTLED_S", 5.0)
    files = cachedir.ReadBefore()
    files.begin()
    (folder / "c" / "one.txt").write_bytes(b"y" * 16)
    with cachedir.remembering(files):
        cachedir.holds_repository(folder)
        opened.clear()
        assert cachedir.holds_repository(folder) is False
    assert {"one.txt", "two.txt"} == set(opened), "c's two at least: just written"
    monkeypatch.setattr(cachedir, "_bundle_or_unread", lambda path: None)
    with cachedir.remembering(cachedir.ReadBefore()):
        for _ in range(2):
            assert cachedir.holds_repository(folder) is True, "unread: taken to hold one"


@numbers_here
def test_what_two_walks_did_not_see_is_forgotten(folder: Path) -> None:
    files = cachedir.ReadBefore()
    files.begin()
    with cachedir.remembering(files):
        cachedir.holds_repository(folder)
    assert len(files._now) == 3
    files.begin()
    files.begin()
    assert not files._now and not files._last


# --- the size ---------------------------------------------------------------------------------


def test_a_file_with_two_names_counts_once_and_only_such_are_remembered(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    (root / "sub").mkdir(parents=True)
    (root / "one").write_bytes(b"x" * 100_000)
    alone = cachedir.allocated_bytes(root)
    try:
        os.link(root / "one", root / "sub" / "again")
    except OSError:
        pytest.skip("no hard links here")
    # Windows' listing has no file numbers: there each name counts, as it always did.
    again = 100_000 if sys.platform == "win32" else 0
    assert cachedir.allocated_bytes(root) == alone + again
    (root / "sub" / "other").write_bytes(b"x" * 100_000)
    assert cachedir.allocated_bytes(root) >= alone + again + 100_000


def test_a_listing_with_no_file_numbers_counts_every_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows': number, device and names are 0 for all, and two files are not one for that."""

    class Unnumbered:
        def __init__(self, entry: os.DirEntry[str]) -> None:
            self.path, self._entry = entry.path, entry

        def stat(self, *, follow_symlinks: bool = True) -> SimpleNamespace:
            info = self._entry.stat(follow_symlinks=follow_symlinks)
            none = dict.fromkeys(("st_dev", "st_ino", "st_nlink", "st_file_attributes"), 0)
            return SimpleNamespace(st_mode=info.st_mode, st_size=info.st_size, **none)

    for name in ("one", "two", "three"):
        (tmp_path / name).write_bytes(b"x" * 100_000)
    alone = cachedir.allocated_bytes(tmp_path / "one")
    listed = cachedir._entries
    monkeypatch.setattr(cachedir, "_entries", lambda here: map(Unnumbered, listed(here)))
    assert cachedir.allocated_bytes(tmp_path) >= 300_000 > alone
