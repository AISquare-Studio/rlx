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

import aisquare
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


SOURCE = Path(aisquare.__file__).parent

DELETES_A_TREE = {
    "core/agent_adapters/opencode_copy.py": {"_remove"},  # a copy of opencode's settings
    "core/cachedir.py": {"_all_but_the_tag", "remove_dir"},  # a tagged cache
    "core/claude_accounts.py": {"discard_account", "remove_account"},  # one account's folder
    "core/store.py": {"_remove_old_packs"},  # old packs of the store
    "services/agent_tmp.py": {"remove_dir"},  # an ended agent's own temp
    "services/command_reports.py": {
        "_adopt",
        "_prune_orphaned_pending",
        "prune_reports",
        "run_command",
    },  # reports of commands
    "services/git_clone.py": {"_remove_partial"},  # a clone that failed, in the folder it made
    "services/fresh.py": {"_clear_on_disk"},  # what the person asked to clear, in the home
    "services/home_copy.py": {"_remove_copied"},  # one thing in the copy it is making
    "services/home_delete.py": {"_remove_tree"},  # THE ONE RULE
    "services/home_migration.py": {
        "_copy_aside",
        "_remove_the_cache",
        "_undo_aside",
        "_undo_folder",
    },  # its own backup, and the cache of a home from before 0.10.2
    "services/home_place.py": {"_refuse_by_trying"},  # the folder it made to try the disk in
    "services/lifecycle.py": {"_purge"},  # uninstall, by rules of its own
    "services/personas.py": {"_discard"},  # a persona's copy
    "services/project.py": {"_remove_data_dir"},  # a project's own folder
    "services/remote_server.py": {"_page_copy_removed"},  # a copy of its page
    "services/store_broker.py": {"_remove", "prune", "serve", "start_for_launch"},  # its sockets
    "services/tidy.py": {"_remove"},  # what ended agents and sessions left
}
"""Every function of rlx that deletes a whole folder, and what that is. None but ``home_delete``
may ever be given a folder that rlx's home is, or was, in. A new one is added once that is sure."""


def _uses(wanted: Callable[[ast.AST], bool]) -> dict[str, set[str]]:
    """The innermost function around each place in rlx's source that is ``wanted``, by module."""
    found: dict[str, set[str]] = {}

    def look(node: ast.AST, name: str, module: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = child.name if isinstance(child, ast.FunctionDef) else name
            if wanted(child):
                found.setdefault(module, set()).add(inner)
            look(child, inner, module)

    for path in SOURCE.rglob("*.py"):
        module = path.relative_to(SOURCE).as_posix()
        look(ast.parse(path.read_text(encoding="utf-8")), "", module)
    return found


def test_what_deletes_a_whole_folder_is_known_by_name() -> None:
    names = (
        "rmtree",
        "removedirs",
        "remove_dir",
    )  # the last is ``core.cachedir``'s, for any folder

    def deletes(node: ast.AST) -> bool:
        if isinstance(node, ast.ImportFrom):
            return any(one.name in names for one in node.names)
        return isinstance(node, ast.Attribute) and node.attr in names

    assert _uses(deletes) == DELETES_A_TREE


def test_only_one_function_shuts_a_folder_that_was_left() -> None:
    """The twin of the rule: nothing closes the home in use or marks it as left. The switch closes
    the old store as well, in the transaction it holds."""

    def closes(node: ast.AST) -> bool:
        called = node.func if isinstance(node, ast.Call) else None
        return isinstance(called, ast.Name) and called.id == "_close_for_good"

    def marks(node: ast.AST) -> bool:
        return (
            isinstance(node, ast.keyword)
            and node.arg == "left"
            and not (isinstance(node.value, ast.Constant) and node.value.value is None)
        )

    module, one = "services/home_change.py", "_shut_what_was_left"
    assert _uses(closes) == {module: {"_switch_homes", one}}
    assert _uses(marks)[module] == {one}


def test_the_home_in_use_is_never_shut_by_whatever_name(fleet: Fleet) -> None:
    fleet.move(fleet.disk("one"))
    steps = home_change.Steps("switched", "out", "", "", "", "", "1" * 32, 3, "")
    another = fleet.person / "another name"
    another.symlink_to(fleet.home)
    for name in (fleet.home, fleet.home.resolve(), another):
        home_change._shut_what_was_left(name, steps, wait=1.0)
    mark = home_mark.read_mark(fleet.home)
    assert mark is not None and mark.left is None
    assert not home_delete.is_closed(fleet.home / "rlx.db")
    whole(fleet.home)


def test_a_folder_that_took_the_old_one_s_name_is_not_taken_for_it(fleet: Fleet) -> None:
    """Another rlx's files, put where the old folder was before the move is finished."""
    fleet.move(fleet.disk("start"))
    fleet.runs, disk = True, fleet.disk("one")
    assert _run_until(fleet, lambda: fleet.move(disk), 1, after=True, at="_exchange")
    old = fleet.root / "start" / "rlx-home"
    shutil.copytree(old, fleet.person / "foreign")
    shutil.rmtree(old)
    home_mark.write_mark(fleet.person / "foreign", home_mark.Mark("3" * 32, 1))
    (fleet.person / "foreign").rename(old)
    rlx("status")
    rlx("move-home")
    mark = home_mark.read_mark(old)
    assert mark is not None and (mark.id, mark.left) == ("3" * 32, None)
    assert not home_delete.is_closed(old / "rlx.db")
    whole(fleet.home)


def test_a_whole_copy_that_stays_reads_as_an_older_one(fleet: Fleet) -> None:
    """The home gets a number above the copy's, so the two are never the same by id and number."""
    fleet.move(fleet.disk("start"))
    fleet.runs, disk = True, fleet.disk("one")
    assert _run_until(fleet, lambda: fleet.move(disk), 1, after=False, at="_exchange")
    rlx("move-home")
    home, copy = home_mark.read_mark(fleet.home), home_mark.read_mark(disk / "rlx-home")
    place = home_mark.read_place()
    assert home is not None and copy is not None and place is not None
    assert home.id == copy.id and place.count == home.count == copy.count + 1
    fleet.home.unlink()
    fleet.home.symlink_to(disk / "rlx-home")
    away = home_away.why_no_home()
    assert away is not None and "it holds an older copy of rlx's files" in away.said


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


def _the_others(fleet: Fleet) -> list[Path]:
    """Every folder with rlx's files in it but the home in use."""
    home = fleet.home.resolve()
    found = [store.parent for store in fleet.root.rglob("rlx.db")]
    return [one for one in found if one.resolve() != home and not one.is_symlink()]


def _the_others_deleted(fleet: Fleet, newest: Path) -> None:
    """A full disk is a usual reason for a move, and Finder is what a person deletes with."""
    for one in _the_others(fleet):
        shutil.rmtree(one)
    rlx("status")
    rlx("move-home")


def _the_others_put_elsewhere(fleet: Fleet, newest: Path) -> None:
    kept = fleet.person / "kept"
    kept.mkdir(exist_ok=True)
    for number, one in enumerate(_the_others(fleet)):
        one.rename(kept / f"{number}-{one.name}")
    rlx("status")
    rlx("move-home")


@pytest.mark.parametrize("by_hand", [_the_others_deleted, _the_others_put_elsewhere])
@pytest.mark.parametrize("a_command_first", [False, True])
@pytest.mark.parametrize("way", ["out", "between", "back"])
def test_the_home_in_use_is_never_taken_for_the_folder_that_was_left(
    fleet: Fleet, way: str, a_command_first: bool, by_hand: Callable[[Fleet, Path], None]
) -> None:
    """The old folder is gone before the move that broke off behind the switch is finished."""
    if way != "out":
        fleet.move(fleet.disk("start"))
    target = "~/.rlx" if way == "back" else str(fleet.disk("one"))
    fleet.runs = True
    assert _run_until(fleet, lambda: fleet.move(target), 1, after=True, at="_exchange")
    if a_command_first:
        rlx("status")
    by_hand(fleet, fleet.home.resolve())
    assert home_away.why_no_home() is None and fleet.leftovers() == []
    assert not home_delete.is_closed(fleet.home / "rlx.db")
    mark = home_mark.read_mark(fleet.home)
    assert mark is not None and mark.left is None
    assert not [one for one in mark.older if os.path.realpath(one) == str(fleet.home.resolve())]
    note(fleet.home, "goes on")
    whole(fleet.home)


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
    assert home_mark.put_back_at(fleet.home) is not None, "agents of the other files may run"


def test_taken_back_by_hand_on_a_full_disk_the_home_is_opened_once_there_is_room(
    fleet: Fleet,
) -> None:
    """Killed right behind the switch, the old folder put back before any command, and no room:
    its store is still shut, and nothing but the move's steps says that it is to be opened."""
    disk = fleet.disk("one")
    assert _run_until(fleet, lambda: fleet.move(disk), 1, after=True, at="_exchange")
    _by_hand(fleet)
    with contextlib.closing(sqlite3.connect(fleet.home / "rlx.db", isolation_level=None)) as held:
        home_change._close_for_good(held)

    def full(store: Path) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(home_change, "open_the_store_again", full)
        CliRunner().invoke(app, ["status"])
        said = CliRunner().invoke(app, ["move-home"]).output
        assert "could not be finished" in said and "disk is full" in said
    assert home_change.read_steps() is not None and home_delete.is_closed(fleet.home / "rlx.db")
    rlx("status")
    note(fleet.home, "there is room again")
    rlx("move-home")
    assert home_change.read_steps() is None
    whole(fleet.home)


def test_the_copy_that_a_first_move_left_is_known_as_the_home_s_own(fleet: Fleet) -> None:
    """A home that was never moved had no mark, and its own copy read as another rlx's."""
    disk = fleet.disk("one")
    assert home_mark.read_mark(fleet.home) is None, "the premise"
    assert _run_until(fleet, lambda: fleet.move(disk), 1, after=False, at="_exchange")
    assert "whole copy" in rlx("move-home")
    with pytest.raises(PlaceRefused, match="holds a whole copy of rlx's files"):
        fleet.move(disk)
    shutil.rmtree(disk / "rlx-home")
    fleet.move(disk)
    whole(fleet.home)


def test_an_old_disk_that_answers_with_an_error_does_not_stop_the_move(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pulled out in the seconds after the switch; before Python 3.14 the question raises."""
    real = Path.is_dir

    def is_dir(self: Path, **words: bool) -> bool:
        if fleet.home.is_symlink() and self.name.startswith(".rlx-before-"):
            raise OSError(5, "Input/output error")
        return real(self, **words)

    monkeypatch.setattr(Path, "is_dir", is_dir)
    changed = fleet.move(fleet.disk("one"))
    assert changed.before_is_gone and fleet.runs, "what was paused came back"
    assert [note for note in changed.notes if "could not be looked at" in note]


def test_a_later_command_says_that_the_old_folder_could_not_be_looked_through(
    fleet: Fleet,
) -> None:
    disk = fleet.disk("one")
    assert _run_until(fleet, lambda: fleet.move(disk), 1, after=True, at="_exchange")
    shutil.rmtree(fleet.older()[0])
    said = " ".join(rlx("move-home").split())
    assert "at the last moment could not be looked at (it is not there any more)" in said
    assert "could not be looked at" not in rlx("status")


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


def _no_room_at_that_moment(fleet: Fleet, newest: Path) -> None:
    """The next commands find the disk full, and the person makes room after."""

    def no_room(*_: object, **__: object) -> None:
        raise OSError(28, "No space left on device")

    def full(store: object) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    with pytest.MonkeyPatch.context() as patched:
        for where in (home_mark, home_change):
            patched.setattr(where, "write_replacing", no_room)
        patched.setattr(home_change, "_close_for_good", full)
        rlx("status")
        done = CliRunner().invoke(app, ["move-home"])
        assert done.exception is None or isinstance(done.exception, SystemExit), done.output
    rlx("status")
    rlx("move-home")


Act = Callable[[Fleet, Path], None]

AT_ONCE: list[Act] = [_the_others_deleted, _the_others_put_elsewhere, _no_room_at_that_moment]
"""What may come before any other command of rlx's, the first of which settles the homes."""

NEXT: list[Act] = [
    _doctors_advice,
    _start_empty,
    _older_by_the_page,
    _older_by_hand,
    _a_further_move,
    _settings_delete,
    _the_others_deleted,
    _the_others_put_elsewhere,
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
    """Every home that has ``body`` in it: by what is in them, not by their names. One that takes
    no more writes, or that says it was left, is none."""
    found = [one.parent for one in fleet.root.rglob("rlx.db") if not one.parent.is_symlink()]
    marks = {one: home_mark.read_mark(one) for one in found if body in work(one)}
    return [
        one
        for one, mark in marks.items()
        if not home_delete.is_closed(one / "rlx.db") and (mark is None or mark.left is None)
    ]


PARTS = 4


@pytest.mark.parametrize("part", range(PARTS))
@pytest.mark.parametrize("way", ["out", "between", "back"])
def test_the_newest_work_outlives_a_crash_at_any_step_and_whatever_is_done_next(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch, way: str, part: int
) -> None:
    """A move ended after each of its steps, somebody works on, then each of :data:`NEXT` (or of
    :data:`AT_ONCE`, with no command of rlx's before it), and then everything else that may be
    done. A crash that leaves what another left is one case with it."""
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
                ways = [(then, False) for then in AT_ONCE] + [(then, True) for then in NEXT]
                for then, later in ways:
                    when = "later" if later else "at once"
                    at = f"{way}, after step {number}, {when} {then.__name__}: {state}"
                    try:
                        _one_way_on(fleet, then, at, later=later)
                    except Exception as exc:
                        raise AssertionError(at) from exc
                    _copy_all(crashed, fleet.root)
        _copy_all(before, fleet.root)
        fleet.runs = True
    assert len(states) > 8, states


def _one_way_on(fleet: Fleet, then: Act, at: str, *, later: bool) -> None:
    if later:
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
