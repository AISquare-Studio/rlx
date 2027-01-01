"""What a move of rlx's files to another folder would take, before it is made: how much there is,
how long the copy takes at the speed of the disk it goes to, what pauses, and what Tidy would free
first. And the folders such moves have left, which only the person deletes.

Said in the same words by ``rlx move-home --to`` and by App settings (``cli.ui.move_files``).
"""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from aisquare.core import home_away, paths
from aisquare.core.home_mark import read_mark
from aisquare.services import home_change, home_copy, home_place, tidy
from aisquare.services.home_change import Change
from aisquare.services.home_migration import WhatPauses
from aisquare.services.home_place import PlaceRefused, shown_bytes

SAID_EVERY = 0.5
"""How often a count says how far it is, in seconds."""


@dataclass(frozen=True)
class Size:
    """What a folder holds."""

    bytes: int = 0
    files: int = 0


class CountStopped(Exception):
    """The person did not wait for it."""


def count_files(
    folder: Path,
    *,
    said: Callable[[Size], None] = lambda size: None,
    stop: Callable[[], bool] = lambda: False,
) -> Size:
    """What ``folder`` takes on its disk, each file once; what cannot be read counts nothing."""
    total = files = 0
    twice: set[tuple[int, int]] = set()
    told = time.monotonic()
    waiting = [str(folder)]
    while waiting:
        if stop():
            raise CountStopped
        try:
            listing = list(os.scandir(waiting.pop()))
        except OSError:
            continue
        for entry in listing:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISDIR(info.st_mode):
                waiting.append(entry.path)
            elif info.st_nlink > 1:
                if (info.st_dev, info.st_ino) in twice:
                    continue
                twice.add((info.st_dev, info.st_ino))
            total += info.st_blocks * 512
            files += 1
        if time.monotonic() - told >= SAID_EVERY:
            told = time.monotonic()
            said(Size(total, files))
    return Size(total, files)


@dataclass(frozen=True)
class Forecast:
    """A move that can be made, in what it takes."""

    change: Change
    size: Size
    seconds: float
    pauses: WhatPauses

    def in_words(self) -> list[str]:
        """What the person reads before they say yes."""
        said = [
            f"Copies {shown_bytes(self.size.bytes)} to {paths.shown(self.change.folder)} first, "
            f"in {how_long(self.seconds)}. Everything goes on running, and you can stop it.",
        ]
        if self.change.other_disk:
            said.append(home_place.WHO_CAN_READ)
        said.append(
            f"The files as they are now stay in {paths.shown(self.change.before)}, until you "
            "delete them."
        )
        what = self.pauses.said()
        if what:
            said.append("After the copy it pauses these for a short while, and resumes them:")
            said += what
        return said


def how_long(seconds: float) -> str:
    if seconds < 50:
        return "less than a minute"
    minutes = round(seconds / 60)
    if minutes < 90:
        return f"about {minutes} minute{'s' if minutes != 1 else ''}"
    return f"about {round(seconds / 3600)} hours"


def forecast(change: Change, size: Size) -> Forecast:
    """What ``change`` takes: writes a little beside the new folder and takes it away again, to
    know the speed. Raises :class:`PlaceRefused` where that cannot be done."""
    from aisquare.services import home_migration

    beside = change.folder.parent
    while not beside.is_dir():
        beside = beside.parent
    try:
        speed = home_copy.speed_of(beside)
    except OSError as exc:
        raise PlaceRefused(f"rlx could not write in {beside} ({exc.strerror or exc})") from exc
    return Forecast(
        change, size, speed.seconds_for(size.bytes, size.files), home_migration.what_pauses()
    )


def freed_first(made: tidy.Plan) -> int:
    """How much less there is to copy once Tidy has freed what it would free by itself: of its own
    list, what lies in the home."""
    top = os.path.realpath(paths.aisquare_home())
    return sum(
        item.bytes for item in made.items if os.path.realpath(item.path).startswith(top + os.sep)
    )


# --- the folders a move left ----------------------------------------------------------------------


@dataclass(frozen=True)
class Older:
    """A folder rlx's files were in until ``left``."""

    folder: Path
    left: str


def older() -> list[Older]:
    """Every one of them that is there, and that says itself what it is: no other is ever offered
    to be deleted."""
    found = []
    for folder in home_place.folders_left():
        mark = read_mark(folder)
        if mark is not None and mark.left is not None:
            found.append(Older(folder, mark.left))
    return found


def delete_older(folder: Path, *, stop: Callable[[], bool] = lambda: False) -> None:
    """Delete one of :func:`older`, which the person asked for by its name; :class:`PlaceRefused`
    while rlx's files themselves are not where they belong. Its sign-ins in the system's own store
    are the home's still, so nothing but the folder goes. Its mark goes last: one that is stopped
    is offered again."""
    away = home_away.why_no_home()
    if away is not None:
        raise PlaceRefused(away.said)
    if home_change.left_by_a_crash() is not None:
        raise PlaceRefused("a move of rlx's files stopped before its end: finish it first")
    here = paths.aisquare_home()
    if not (here / "rlx.db").is_file() or os.path.realpath(folder) == os.path.realpath(here):
        raise PlaceRefused("rlx's files themselves are not there")
    if folder not in [one.folder for one in older()]:
        raise PlaceRefused(f"{folder} is not an older copy of rlx's files")
    for entry in sorted(os.scandir(folder), key=lambda entry: entry.name):
        if stop():
            return
        if entry.name == paths.MARK:
            continue
        if entry.is_dir(follow_symlinks=False):
            home_change.remove_tree(Path(entry.path))
        else:
            os.unlink(entry.path)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(folder / paths.MARK)
    try:
        folder.rmdir()
    except OSError as exc:
        raise PlaceRefused(f"{folder} could not be deleted whole ({exc.strerror})") from exc


def room_in(folder: Path) -> int | None:
    """The free room on the disk ``folder`` is on."""
    try:
        return shutil.disk_usage(folder).free
    except OSError:
        return None
