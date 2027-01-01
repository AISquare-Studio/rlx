"""The one rule for deleting a folder with rlx's files in it (``services.home_delete``, 0.10.8):
never a home, never one that holds a home, never one that was used as one after it was copied.

The walk at the end ends a move at each of its steps and then does each thing a person may do next.
The home with the newest work is there after every one. On ``test_home_change``'s ``fleet``.
"""

from __future__ import annotations

import ast
import contextlib
import os
import shutil
import sqlite3
import stat
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare import statusline
from aisquare.cli.app import app
from aisquare.core import home_away, home_mark, paths, swap
from aisquare.core.store import store_session
from aisquare.services import (
    home_change,
    home_copy,
    home_delete,
    home_forecast,
    home_migration,
    home_place,
    lifecycle,
)
from aisquare.services.home_delete import MustStay
from aisquare.services.home_place import PlaceRefused
from tests.test_home_change import Fleet, _run_until, fleet, login, note, notes, whole

__all__ = ["fleet"]  # a fixture

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a link and POSIX modes")


def rlx(*words: str) -> str:
    done = CliRunner().invoke(app, list(words))
    assert done.exit_code == 0, done.output
    return done.output


def work(home: Path) -> list[str]:
    with contextlib.suppress(sqlite3.Error):
        return notes(home) if (home / "rlx.db").is_file() else []
    return []  # a store that no agent of these tests wrote in


# --- the rule -------------------------------------------------------------------------------------


def test_only_the_one_module_deletes_a_folder_of_rlx_s_files() -> None:
    """What deletes a whole tree in the modules of the move is named here, with what it is."""
    known = {
        "home_change.py": set(),
        "home_forecast.py": set(),
        "home_place.py": {"_refuse_by_trying"},  # the folder it made a moment before, to try in
        "home_copy.py": {"_remove_copied"},  # one thing in the copy it is making
        "home_delete.py": {"_remove_tree"},
    }
    services = Path(home_delete.__file__).parent
    for name, expected in known.items():
        tree = ast.parse((services / name).read_text(encoding="utf-8"))
        found = {
            function.name
            for function in ast.walk(tree)
            if isinstance(function, ast.FunctionDef)
            for call in ast.walk(function)
            if isinstance(call, ast.Attribute) and call.attr in ("rmtree", "removedirs")
        }
        assert found == expected, name


def _a_part(fleet: Fleet) -> Path:
    """Part of a copy, as a run that was ended leaves it on a disk."""
    part = fleet.disk("one") / f"{home_delete.PART}12345678"
    part.mkdir()
    steps = home_change.Steps("copying", "out", "", "", "", "", "1" * 32, 3, "")
    home_change._write_part_mark(part, steps)
    (part / "accounts").mkdir()
    return part


def test_part_of_a_copy_goes_and_one_that_is_whole_stays(fleet: Fleet) -> None:
    part = _a_part(fleet)
    home_mark.write_mark(part, home_mark.Mark("1" * 32, 2))  # the home's own, of one move earlier
    home_delete.delete_part_of_a_copy(part)
    assert not part.exists()
    for mark in (home_mark.Mark("1" * 32, 3), home_mark.Mark("2" * 32, 1)):
        part = _a_part(fleet)
        home_mark.write_mark(part, mark)
        with pytest.raises(MustStay, match="whole copy"):
            home_delete.delete_part_of_a_copy(part)
        assert (part / "accounts").is_dir()
        shutil.rmtree(part)
    part = _a_part(fleet)
    (part / paths.MARK).write_text("{", encoding="utf-8")
    with pytest.raises(MustStay, match="whole copy"):
        home_delete.delete_part_of_a_copy(part)


@pytest.mark.parametrize("which", ["in use", "gone on without", "found in it", "with a store"])
def test_a_folder_that_holds_a_home_stays(fleet: Fleet, which: str) -> None:
    """However it came to be there: rlx puts none there."""
    older = fleet.move(fleet.disk("one")).before
    inside = older / ("mine" if which == "with a store" else "cache/deep/rlx-home")
    inside.parent.mkdir(parents=True, exist_ok=True)
    if which in ("in use", "gone on without"):
        fleet.home.resolve().rename(inside)
        fleet.home.unlink()
        fleet.home.symlink_to(inside)
        place = home_mark.read_place()
        assert place is not None
        place = home_mark.Place(inside, place.id, place.count)
        home_mark.write_place(place)
        if which == "gone on without":
            fleet.home.unlink()
            shutil.copytree(inside, fleet.home)
            mark = home_mark.read_mark(fleet.home)
            assert mark is not None
            home_mark.write_mark(fleet.home, home_mark.Mark("2" * 32, 1, older=mark.older))
            home_place.set_the_record_aside(place)
    else:
        inside.mkdir()
        (inside / "rlx.db").write_bytes(b"")
        if which == "found in it":
            home_mark.write_mark(inside, home_mark.Mark("3" * 32, 1))
    for delete in (home_forecast.delete_older, home_delete.delete_an_older_copy):
        with pytest.raises((PlaceRefused, MustStay), match=r"stays$"):
            delete(older)
    assert (inside / "rlx.db").is_file() and login(older) == "1"


def test_what_agents_try_rlx_with_in_the_home_s_scratch_holds_nothing_up(fleet: Fleet) -> None:
    tried = fleet.home / "cache" / "scratch" / "kit" / ".rlx"
    tried.mkdir(parents=True)
    (tried / "rlx.db").write_bytes(b"")
    closed = fleet.home / "cache" / "closed"
    closed.mkdir()
    older = fleet.move(fleet.disk("one")).before
    (older / "cache" / "closed").chmod(0)
    home_forecast.delete_older(older)
    assert not older.exists()


def test_an_older_copy_that_took_writes_since_stays(fleet: Fleet) -> None:
    older = fleet.move(fleet.disk("one")).before
    home_change.open_the_store_again(older / "rlx.db")
    note(older, "work in it")
    with pytest.raises(PlaceRefused, match="may have been used since"):
        home_forecast.delete_older(older)
    assert notes(older) == ["before", "work in it"]


def test_the_home_in_use_is_asked_for_again_before_each_thing_that_goes(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Looking through a folder takes minutes, in which a person may take it back by hand."""
    older = fleet.move(fleet.disk("one")).before
    real = home_delete._homes_in

    def and_it_is_taken_back(*args: object) -> object:
        yield from real(*args)  # type: ignore[arg-type]
        fleet.home.unlink()
        fleet.home.symlink_to(older)

    monkeypatch.setattr(home_delete, "_homes_in", and_it_is_taken_back)
    with pytest.raises(MustStay, match="rlx's files are in"):
        home_delete.delete_an_older_copy(older)
    assert login(older) == "1" and (older / "rlx.db").is_file()


def test_a_start_is_taken_away_only_while_there_is_nothing_in_it(fleet: Fleet) -> None:
    started = fleet.disk("one") / "rlx-home"
    started.mkdir()
    home_mark.write_mark(started, home_mark.Mark("1" * 32))
    (started / ".DS_Store").write_bytes(b"")
    (started / "rlx.db").write_bytes(b"")
    with pytest.raises(MustStay, match="has files in it"):
        home_delete.take_away_an_empty_start(started)
    assert sorted(os.listdir(started)) == [".DS_Store", "place.json", "rlx.db"]
    (started / "rlx.db").unlink()
    home_delete.take_away_an_empty_start(started)
    assert not started.exists()


# --- a home inside another ------------------------------------------------------------------------


@pytest.mark.parametrize("which", ["beside ~/.rlx", "on the disk"])
def test_a_home_is_never_put_into_an_older_copy(fleet: Fleet, which: str) -> None:
    """A person who wants to go back names exactly that folder, as Settings shows it."""
    older = fleet.move(fleet.disk("one")).before
    if which == "on the disk":
        older = fleet.move("~/.rlx").before
    for named in (older, older / "cache"):
        with pytest.raises(PlaceRefused, match=r"in an older copy of rlx's files.* name ~/\.rlx$"):
            fleet.move(named)
    with pytest.raises(PlaceRefused, match="in a folder of rlx's own files"):
        home_place.look_at(str(_a_part(fleet) / "accounts"))
    whole(fleet.home)


@pytest.mark.parametrize("how", ["start empty", "the older folder put back by hand"])
def test_a_home_on_a_disk_outlives_a_crash_right_behind_the_switch(fleet: Fleet, how: str) -> None:
    """Weeks later its disk is away, the person goes on without it, and then does what Doctor
    says."""
    disk, away = fleet.disk("one"), fleet.root / "unplugged"
    assert _run_until(fleet, lambda: fleet.move(disk), 1, after=True, at="_exchange")
    whole(fleet.home)
    rlx("status")
    note(fleet.home, "weeks of work")
    disk.rename(away)
    if how == "start empty":
        home_place.start_empty()
    else:
        _by_hand(fleet)
    rlx("status")
    away.rename(disk)
    rlx("move-home")
    assert notes(disk / "rlx-home") == ["before", "weeks of work"]


# --- the disk and the small files behind the switch -----------------------------------------------


def _pulled_behind_the_switch(fleet: Fleet, monkeypatch: pytest.MonkeyPatch, disk: Path) -> Path:
    real, away = home_copy.flush, fleet.root / "unplugged"

    def pulled(folder: Path) -> None:
        real(folder)
        if folder == fleet.home.parent and disk.is_dir():
            disk.rename(away)

    monkeypatch.setattr(home_copy, "flush", pulled)
    return away


@pytest.mark.parametrize("mount_stays", [False, True])
def test_the_disk_pulled_right_behind_the_switch_is_said_and_made_good_once_it_is_back(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, mount_stays: bool
) -> None:
    disk = fleet.disk("one")
    away = _pulled_behind_the_switch(fleet, monkeypatch, disk)
    if mount_stays:  # a file to bring over, and a folder where the disk was
        close = home_change._close_for_good

        def and_a_new_file(store: sqlite3.Connection) -> None:
            close(store)
            (fleet.home / "accounts" / "codex").mkdir()
            (fleet.home / "accounts" / "codex" / "auth.json").write_text("new", encoding="utf-8")

        monkeypatch.setattr(home_change, "_close_for_good", and_a_new_file)
    with pytest.raises(home_change.DiskGoneBehindIt, match="Nothing is lost: connect it again"):
        fleet.move(disk)

    assert not disk.exists(), "nothing is made where the disk was"
    gone = home_away.why_no_home()
    assert gone is not None and gone.kind == "away"
    assert [one.folder for one in home_forecast.older()] == fleet.older(), "it may be gone back to"
    place = home_mark.read_place()
    assert place is not None and place.highest == 2 and not fleet.runs

    away.rename(disk)
    whole(fleet.home)
    assert lifecycle.home_move_left()[0] is not None, "the app offers to resume"
    rlx("move-home")
    assert fleet.runs and fleet.leftovers() == []
    if mount_stays:
        assert (fleet.home / "accounts" / "codex" / "auth.json").read_text("utf-8") == "new"
    whole(fleet.home)


@pytest.mark.parametrize("full", ["the small file", "every small file"])
def test_what_was_paused_comes_back_with_no_room_for_the_small_files(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, full: str
) -> None:
    def no_room(*_: object) -> None:
        raise OSError(28, "No space left on device", str(paths.place_record_path()))

    saved = home_change._save_steps
    with monkeypatch.context() as patched:
        patched.setattr(home_change, "write_place", no_room)
        if full == "every small file":
            patched.setattr(
                home_change,
                "_save_steps",
                lambda steps: no_room() if fleet.home.is_symlink() else saved(steps),
            )
        changed = fleet.move(fleet.disk("one"))
    assert fleet.runs and any("No space left" in line for line in changed.notes)
    assert home_away.why_no_home() is None
    rlx("status")
    rlx("move-home")
    if full == "the small file":
        place = home_mark.read_place()
        assert place is not None and place.folder == changed.folder
        assert [one.folder for one in home_forecast.older()] == fleet.older()
    assert fleet.leftovers() == []
    whole(fleet.home)


def test_new_accounts_go_on_above_the_old_ones_after_a_crash_behind_the_switch(
    fleet: Fleet,
) -> None:
    disk = fleet.disk("one")
    assert _run_until(fleet, lambda: fleet.move(disk), 1, after=True, at="_exchange")
    disk.rename(fleet.root / "unplugged")
    home_place.start_empty()
    mark = home_mark.read_mark(fleet.home)
    assert mark is not None and mark.numbers_from == 3
    (fleet.root / "unplugged").rename(disk)
    fleet.home.rename(fleet.person / "aside")
    rlx("move-home", "--to", str(disk))
    whole(fleet.home)
    assert fleet.home.resolve() == disk.resolve() / "rlx-home", "the way back to the disk"


def test_nothing_is_open_to_others_while_it_is_copied(fleet: Fleet) -> None:
    """The names of the files are in a file of their own meanwhile."""
    disk, seen = fleet.disk("one"), set()
    before = os.umask(0o022)

    def look(progress: object) -> None:
        for one in (*fleet.person.iterdir(), *disk.iterdir()):
            if one != fleet.home and not one.is_symlink():
                seen.add((one.name.split("-part-")[0], stat.S_IMODE(one.stat().st_mode) & 0o077))

    try:
        fleet.move(disk, progress=look)
    finally:
        os.umask(before)
    assert {name for name, _ in seen} >= {".rlx-home", paths.place_listing_path().name}
    assert {mode for _, mode in seen} == {0}
    assert stat.S_IMODE((disk / "rlx-home").stat().st_mode) == 0o700


def test_an_uninstall_with_the_disk_away_leaves_no_steps(fleet: Fleet) -> None:
    disk = fleet.disk("one")
    _run_until(fleet, lambda: fleet.move(disk), 1, after=True, at="_exchange")
    disk.rename(fleet.root / "unplugged")
    home_place.drop_the_link(fleet.home)
    assert not os.path.lexists(fleet.home) and fleet.leftovers(free_lock_too=True) == []


def test_nothing_is_made_where_the_disk_was_while_that_folder_stays(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folder a disk is attached at may stay when it goes, and may be one to write in."""
    disk = fleet.disk("one")
    fleet.move(disk)
    (disk / "rlx-home").rename(fleet.root / "unplugged")
    beside = sorted(one.name for one in fleet.person.iterdir())
    for words in (
        ["status"],
        ["init", "--local", "--yes", "--no-project"],
        ["note", "x"],
        ["doctor"],
        ["tidy", "--dry-run"],
        ["hook", "session-start"],
        ["config", "set", "fleet.max_agents", "3"],
        ["watch", "--once"],
        ["upgrade", "--yes"],
        ["move-home"],
        ["move-home", "--to", str(disk)],
        ["uninstall", "--dry-run"],
    ):
        CliRunner().invoke(app, words)
        assert list(disk.iterdir()) == [], words
    with contextlib.suppress(Exception):
        paths.ensure_home()
    with contextlib.suppress(Exception), store_session():
        pass
    with contextlib.suppress(Exception):
        kept = statusline.home() / "cache" / "statusline"
        statusline.write_record(kept, {"session_id": "a"})
    assert list(disk.iterdir()) == []
    for named in (str(disk / "rlx-home"), str(fleet.home), f"{fleet.home}/"):
        monkeypatch.setenv("RLX_HOME", named)
        assert CliRunner().invoke(app, ["status"]).exit_code != 0, named
        assert list(disk.iterdir()) == [], named
    assert sorted(one.name for one in fleet.person.iterdir()) == beside


def test_move_home_with_the_disk_away_says_where_the_files_are(fleet: Fleet) -> None:
    disk = fleet.disk("one")
    fleet.move(disk)
    disk.rename(fleet.root / "unplugged")
    for more in ([], ["--dry-run"], ["--rollback"]):
        done = CliRunner().invoke(app, ["move-home", *more])
        assert done.exit_code == 1 and "that disk is not connected" in done.output, done.output


# --- a crash at every step, and what a person does next -------------------------------------------


def _doctors_advice(fleet: Fleet, newest: Path) -> None:
    rlx("move-home")


def _start_empty(fleet: Fleet, newest: Path) -> None:
    _without_the_disk(fleet, home_place.start_empty)


def _older_by_the_page(fleet: Fleet, newest: Path) -> None:
    def newest_older() -> None:
        home_change.mend()
        older = [one for one in home_forecast.older() if one.folder.parent == fleet.person]
        if older:
            home_change.use_older(older[-1].folder)
        else:  # nothing says yet that it was left: then it is taken back by hand
            _by_hand(fleet)

    _without_the_disk(fleet, newest_older)


def _older_by_hand(fleet: Fleet, newest: Path) -> None:
    _without_the_disk(fleet, lambda: _by_hand(fleet))


def _a_further_move(fleet: Fleet, newest: Path) -> None:
    """Right away, to another disk, and then where the one that broke off went."""
    fleet.runs = True
    fleet.move(fleet.disk("third"))


def _settings_delete(fleet: Fleet, newest: Path) -> None:
    _delete_all_older()


NEXT: list[Callable[[Fleet, Path], None]] = [
    _doctors_advice,
    _start_empty,
    _older_by_the_page,
    _older_by_hand,
    _a_further_move,
    _settings_delete,
]


def _by_hand(fleet: Fleet) -> None:
    older = fleet.older()
    fleet.home.unlink()
    if older:
        older[0].rename(fleet.home)


def _delete_all_older() -> None:
    for one in home_forecast.older():
        with contextlib.suppress(PlaceRefused):
            home_forecast.delete_older(one.folder)


def _without_the_disk(fleet: Fleet, act: Callable[[], object]) -> None:
    """The home's disk is away, ``act``, and it is back: only for a home that is on one."""
    if not fleet.home.is_symlink():
        for refused in (home_place.start_empty, lambda: home_change.use_older(fleet.home)):
            with pytest.raises(PlaceRefused):
                refused()
        return
    disk, away = Path(os.readlink(fleet.home)).parent, fleet.root / "unplugged"
    disk.rename(away)
    act()
    if fleet.home.exists():
        rlx("status")
    away.rename(disk)


def _everybody_goes_on(fleet: Fleet) -> None:
    """All else that may be done after it, each of which deletes what it may."""
    for act in (
        lambda: rlx("status"),
        lambda: rlx("move-home"),
        _delete_all_older,
        lambda: fleet.move(fleet.disk("target")),
        lambda: fleet.move(fleet.disk("fourth")),
        _delete_all_older,
        lambda: rlx("move-home"),
    ):
        fleet.runs = True
        with contextlib.suppress(PlaceRefused):
            act()


def _where(fleet: Fleet, body: str) -> list[Path]:
    """Every folder with a store that has ``body`` in it: by what is in them, not by their names."""
    return [
        store.parent
        for store in fleet.root.rglob("rlx.db")
        if not store.parent.is_symlink() and body in work(store.parent)
    ]


PARTS = 4


@pytest.mark.parametrize("part", range(PARTS))
@pytest.mark.parametrize("way", ["out", "between", "back"])
def test_the_newest_work_outlives_a_crash_at_any_step_and_whatever_is_done_next(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch, way: str, part: int
) -> None:
    """A move ended after each of its steps, somebody works on, then each of :data:`NEXT`, and then
    everything else that may be done. A crash that leaves what another left is one case with it."""
    monkeypatch.setattr(home_place, "_refuse_by_trying", lambda folder, disk: None)
    monkeypatch.setattr(swap, "can_exchange", lambda folder: True)
    monkeypatch.setattr(home_copy, "flush", lambda folder: None)  # a program ends, no computer
    if way != "out":
        fleet.move(fleet.disk("start"))
    target = "~/.rlx" if way == "back" else str(fleet.disk("target"))
    before, crashed = (tmp_path.with_name(f"{tmp_path.name}-{name}") for name in ("was", "is"))
    _copy_all(fleet.root, before)
    states: list[tuple[object, ...]] = []
    number = 0
    while _run_until(fleet, lambda: fleet.move(target), (number := number + 1), after=True):
        assert number < 200
        state = _told_apart(fleet)
        if state not in states:
            states.append(state)
            if len(states) % PARTS == part:
                _copy_all(fleet.root, crashed)
                for then in NEXT:
                    at = f"{way}, after step {number}, then {then.__name__}: {state}"
                    try:
                        _one_way_on(fleet, then, at)
                    except Exception as exc:
                        raise AssertionError(at) from exc
                    _copy_all(crashed, fleet.root)
        _copy_all(before, fleet.root)
        fleet.runs = True
    assert len(states) > 8, states


def _one_way_on(fleet: Fleet, then: Callable[[Fleet, Path], None], at: str) -> None:
    rlx("status")
    newest = fleet.home.resolve()
    note(newest, "newest work")
    then(fleet, newest)
    assert _where(fleet, "newest work"), at
    _everybody_goes_on(fleet)
    assert _where(fleet, "newest work"), f"{at}, and everything else"


def _told_apart(fleet: Fleet) -> tuple[object, ...]:
    """All that any later run can go by: what the small files say, where ``~/.rlx`` leads and what
    each folder says it is. Two crashes with the same of it are one case."""
    steps = home_change.read_steps()
    folders = []
    for found in sorted(fleet.root.iterdir()):
        for one in sorted(found.iterdir()) if found.is_dir() else []:
            if one.is_symlink() or not (one.is_dir() and "rlx" in one.name):
                continue
            mark = home_mark.read_mark(one)
            store = one / "rlx.db"
            folders.append(
                (
                    one.name.split("-part-")[0],
                    found.name,
                    None if mark is None else (mark.count, mark.left is None, len(mark.older)),
                    (one / paths.PART_MARK).exists(),
                    store.exists(),
                    store.exists() and home_delete.is_closed(store),
                    home_migration._read_pause(one) is not None,
                )
            )
    return (
        None if steps is None else (steps.stage, steps.settled, bool(steps.made)),
        fleet.home.is_symlink() and os.readlink(fleet.home).replace(str(fleet.root), ""),
        home_mark.read_place() is not None,
        paths.place_listing_path().exists(),
        tuple(folders),
    )


def _copy_all(there: Path, here: Path) -> None:
    """``here`` is what ``there`` is, links as links."""
    here.mkdir(exist_ok=True)
    for one in here.iterdir():
        shutil.rmtree(one) if one.is_dir() and not one.is_symlink() else one.unlink()
    shutil.copytree(there, here, symlinks=True, dirs_exist_ok=True)
