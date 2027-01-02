"""The one rule for deleting a folder with rlx's files in it, and the only code that does (0.10.8).
The move to another folder, the run that mends one which broke off (what Doctor advises), a start
without the disk and *Delete…* in Settings all come here.

THE RULE. Nothing in rlx deletes a folder that is a home, that holds one, or that was used as one
after it was copied. Where that cannot be told the folder stays, and the person is told why
(:class:`MustStay`).

Two kinds of folder may go, each by what it says itself, never by its name or where it is:

- PART of a copy. Its first file says so (``paths.PART_MARK``), and goes before the copy can be the
  home. A copy that is whole has the home's own mark (``paths.MARK``, written last), and is no part
  any more, whatever else it says: nobody can know later whether it was used;
- an OLDER copy, which the home left on a known day (``Mark.left``) and whose store was closed then,
  so that nothing was written to it since. Only when the person asks for it by its name.

A home may be in the folder without being the folder, so the whole of it is looked through before
anything goes (:func:`_homes_in`). That can take minutes, so which home is in use is asked again
before each thing that goes. Uninstalling rlx is not here: it deletes the home itself, by rules of
its own (``home_place.to_delete``).
"""

from __future__ import annotations

import contextlib
import os
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from aisquare.core import disks, paths
from aisquare.core.home_mark import (
    Mark,
    read_mark,
    read_place,
    records_kept_aside,
)

PART = ".rlx-home-part-"
"""How the name of a copy begins while it is made."""

OWN_FOLDER = "rlx-home"
"""rlx's own folder in the one a person chose (``home_place.FOLDER``)."""

STORE_NAME = "rlx.db"


class MustStay(Exception):
    """The folder is not deleted: why, for the person."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# --- the two kinds --------------------------------------------------------------------------------


def delete_part_of_a_copy(folder: Path, *, of: str | None = None) -> None:
    """Delete ``folder`` where it is part of a copy of this home. Nothing happens to any other, and
    :class:`MustStay` is raised only for one that is rlx's own: a whole copy (``of``: the id of the
    home it would be of), or a part that holds a home. One that is broken off goes on with the next
    call, as the file that says what it is goes last."""
    if folder.is_symlink() or not folder.is_dir():
        return
    said, mark = _part_says(folder), read_mark(folder)
    if said is None and folder.name.startswith(PART) and _only_begun(folder):
        return
    if _may_be_whole(folder, said, mark):
        ours = folder.name.startswith(PART) or (mark is not None and mark.id == of)
        if ours and not is_the_home_in_use(folder):
            raise MustStay(
                f"{folder} holds a whole copy of rlx's files, which may have been used, so rlx "
                "leaves it there. Delete it yourself if you do not need it"
            )
        return
    if said is None:
        return
    _refuse_one_with_a_home(folder)
    _delete_all_but(folder, paths.PART_MARK)


def delete_an_older_copy(folder: Path, *, stop: Callable[[], bool] = lambda: False) -> None:
    """Delete a folder the home left on a known day, which the person asked for. One that is
    stopped says what it is still, and is offered again."""
    if folder.is_symlink() or not folder.is_dir():
        raise MustStay(f"{folder} is not an older copy of rlx's files")
    _refuse_one_in_use(folder)
    mark = read_mark(folder)
    if mark is None or mark.left is None:
        raise MustStay(f"{folder} is not an older copy of rlx's files")
    store = folder / STORE_NAME
    try:
        used = store.exists() and not is_closed(store)
    except (OSError, sqlite3.Error):
        used = True
    if used:
        raise MustStay(f"{folder} may have been used since {mark.left}, so rlx leaves it there")
    _refuse_one_with_a_home(folder, stop=stop)
    _delete_all_but(folder, paths.MARK, stop=stop)


def take_away_an_empty_start(folder: Path) -> None:
    """Take away ``folder`` where it holds nothing but the mark of a home that was never used and
    what the system puts into every folder. ``FileNotFoundError`` where there is none."""
    held = os.listdir(folder)
    more = [name for name in held if name != paths.MARK and not put_there_by_the_system(name)]
    if more or folder.is_symlink():
        raise MustStay(f"{folder} has files in it already")
    _refuse_one_in_use(folder)
    for name in held:
        os.unlink(folder / name)
    os.rmdir(folder)


def put_there_by_the_system(name: str) -> bool:
    """What macOS puts into a folder by itself: one with nothing else is empty."""
    return name.startswith("._") or name in (".DS_Store", ".localized")


# --- what tells them ------------------------------------------------------------------------------


def _part_says(folder: Path) -> dict[str, object] | None:
    """What the first file of a copy of this home says, made on this computer."""
    said = paths.read_small_object(folder / paths.PART_MARK)
    mine = (str(Path.home() / paths.HOME_NAME), disks.computer_id())
    return said if said is not None and (said.get("home"), said.get("computer")) == mine else None


def _may_be_whole(folder: Path, said: dict[str, object] | None, mark: Mark | None) -> bool:
    """Whether the copy got its own mark, or that cannot be told. A home that has moved before has
    a mark already, which is copied with everything else and is of one move earlier."""
    if not os.path.lexists(folder / paths.MARK):
        return False
    if said is None or mark is None:
        return True
    count = said.get("count")
    earlier = isinstance(count, int) and mark.count < count
    return not (mark.id == said.get("id") and mark.left is None and earlier)


def _only_begun(folder: Path) -> bool:
    """Take away a part that ended before it said what it is, with nothing in it but tries at that:
    whether it was one."""
    held = list(folder.iterdir())
    if not all(paths.PART_MARK in one.name and one.is_file() for one in held):
        return False
    for one in held:
        one.unlink()
    folder.rmdir()
    return True


def is_closed(store: Path) -> bool:
    """Whether a move closed the store when the home left its folder
    (``home_change._close_for_good``)."""
    if not store.is_file():
        return False
    looking = sqlite3.connect(f"{store.absolute().as_uri()}?mode=ro", uri=True, timeout=10.0)
    try:
        return bool(
            looking.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'rlx_left_%'"
            ).fetchone()
        )
    finally:
        looking.close()


# --- a home in it ---------------------------------------------------------------------------------


def _in_use() -> set[str]:
    """Where the home is now, and the one a variable names, by their real folders."""
    return {os.path.realpath(home) for home in (Path.home() / paths.HOME_NAME, paths.home_of()[0])}


def is_the_home_in_use(folder: Path) -> bool:
    """By its real path, whatever name leads there."""
    return os.path.realpath(folder) in _in_use()


def _holds(folder: Path, other: str) -> bool:
    real = os.path.realpath(folder)
    return other == real or other.startswith(real + os.sep)


def _refuse_one_in_use(folder: Path) -> None:
    for home in _in_use():
        if _holds(folder, home):
            raise MustStay(f"rlx's files are in {home}, so {folder} stays")


def _refuse_one_with_a_home(folder: Path, *, stop: Callable[[], bool] = lambda: False) -> None:
    """Refuse a folder that is or holds a home: the one in use, one that a small file beside
    ``~/.rlx`` tells of (its disk was away, and the person went on without it), and any that is
    found in it."""
    _refuse_one_in_use(folder)
    ids = {
        mark.id for mark in (read_mark(folder), read_mark(Path.home() / paths.HOME_NAME)) if mark
    }
    for record in (None, *records_kept_aside()):
        place = read_place(record)
        if place is None:
            continue
        ids.add(place.id)
        known = os.path.realpath(place.folder)
        if known != os.path.realpath(folder) and _holds(folder, known) and os.path.isdir(known):
            raise MustStay(f"rlx's files are in {known}, so {folder} stays")
    for found in _homes_in(folder, ids, stop):
        raise MustStay(f"{found} holds rlx's files too, so {folder} stays")


def _homes_in(folder: Path, ids: set[str], stop: Callable[[], bool]) -> Iterator[str]:
    """Every home somewhere in ``folder``, but not it: a folder with the mark of a home rlx knows,
    one that rlx made (:data:`OWN_FOLDER`) with any mark, and one right in ``folder`` with a store.
    Other folders with a store are what agents try rlx out with, in the scratch a home keeps.
    :class:`MustStay` for a folder that cannot be looked into."""
    top, waiting = str(folder), [str(folder)]
    while waiting and not stop():
        at = waiting.pop()
        try:
            held = _look_into(at)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise MustStay(
                f"{at} cannot be looked into ({exc.strerror}), so {folder} stays"
            ) from exc
        names = {entry.name for entry in held}
        if at != top:
            mark = read_mark(Path(at)) if paths.MARK in names else None
            known = mark is not None and (os.path.basename(at) == OWN_FOLDER or mark.id in ids)
            if known or (STORE_NAME in names and os.path.dirname(at) == top):
                yield at
        waiting += [entry.path for entry in held if entry.is_dir(follow_symlinks=False)]


def _look_into(folder: str) -> list[os.DirEntry[str]]:
    """What is in it, opened first where its own mode keeps its owner out."""
    try:
        with os.scandir(folder) as listing:
            return list(listing)
    except PermissionError:
        os.chmod(folder, 0o700)
        with os.scandir(folder) as listing:
            return list(listing)


# --- deleting -------------------------------------------------------------------------------------


def _delete_all_but(folder: Path, last: str, *, stop: Callable[[], bool] = lambda: False) -> None:
    """Delete it, the file ``last``, which says what it is, after everything else."""
    for name in sorted(os.listdir(folder)):
        if stop():
            return
        if name == last:
            continue
        _refuse_one_in_use(folder)
        at = folder / name
        if at.is_dir() and not at.is_symlink():
            _remove_tree(at)
        else:
            at.unlink(missing_ok=True)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(folder / last)
    os.rmdir(folder)


def _remove_tree(folder: Path) -> None:
    """Delete a folder in a copy, folders nobody may write in included."""

    def open_and_again(act: Callable[..., Any], path: str, exc: object) -> None:
        with contextlib.suppress(OSError):
            os.chmod(os.path.dirname(path), 0o700)
            os.chmod(path, 0o700)
            act(path)

    shutil.rmtree(folder, onerror=open_and_again)
