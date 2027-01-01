"""Whether rlx's home can be used now, asked before any command, hook or window touches it
(0.10.8, the home in a folder of the person's choice: ``services.home_place``).

``~/.rlx`` may lead to a folder on a disk that can be pulled out. While it is away rlx does
nothing: it makes no new home, reads no other one, and says in one sentence where the home is.
:func:`why_no_home` tells five cases apart, as each has another way out:

- ``away``: the link leads to nothing. The disk is not connected, or has another name now;
- ``closed``: the system does not let this program look (macOS asks for removable disks);
- ``other``: a folder is there, and it is not the home that was: another disk, an older copy;
- ``unlinked``: ``~/.rlx`` is gone, and the file beside it says where the home is;
- ``moving``: another rlx is moving the home right now, in the short part where nothing may
  be written (``services.home_change``).

A home that is a plain folder costs two looks at the disk. Reads only, and imports only
small modules of ``core``: every hook asks it.
"""

from __future__ import annotations

import errno
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from aisquare.core import disks, paths
from aisquare.core import program as prog
from aisquare.core.home_mark import Mark, Place, read_mark, read_place
from aisquare.core.locking import is_locked
from aisquare.core.shell_line import command_line

Kind = Literal["away", "closed", "other", "unlinked", "moving"]


@dataclass(frozen=True)
class Away:
    """Why the home cannot be used now."""

    kind: Kind
    folder: Path
    """Where the home is."""
    fact: str
    """What a person is told, in one or two sentences."""
    advice: str = ""
    """The command that helps, where one does, for a person at a shell: the app has a button."""
    usable: bool = False
    """``other`` only: it is the home that was, on another disk or computer than before, and the
    person may say that it is to be used (``rlx move-home --to``)."""

    @property
    def said(self) -> str:
        return f"{self.fact} {self.advice}".strip()


def why_no_home() -> Away | None:
    """Why this process's home cannot be used now; ``None`` when it can, and for a home a
    variable names, which is that variable's to say."""
    if paths.home_of()[0] != Path.home() / paths.HOME_NAME:
        return None
    return _being_moved() or not_there()


def not_there() -> Away | None:
    """:func:`why_no_home` but for a move that runs: what the move itself asks, or the run that
    takes up one which broke off, each of which holds its lock."""
    home = Path.home() / paths.HOME_NAME
    try:
        link = stat.S_ISLNK(os.lstat(home).st_mode)
    except FileNotFoundError:
        return _unlinked()
    except OSError:
        return None  # its own folder cannot be read: every command says that in its own way
    return _through_the_link(home) if link else None


_NOTHING_THERE = (errno.ENOENT, errno.ENOTDIR, errno.ENXIO, errno.ENODEV)
"""What a folder on a disk that was taken away answers."""


def _through_the_link(home: Path) -> Away | None:
    folder = _leads_to(home)
    try:
        os.stat(home)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EPERM):
            return Away("closed", folder, _closed(folder))
        if exc.errno not in _NOTHING_THERE:
            return Away(
                "closed",
                folder,
                f"rlx's files are in {folder}, and that folder cannot be read "
                f"({exc.strerror}). Look after that disk, then try again.",
            )
        return Away(
            "away",
            folder,
            f"rlx's files are in {folder}, and that disk is not connected. Connect it, then try "
            "again.",
        )
    mark = read_mark(home)
    place = where_it_is()
    if place is None:
        return None  # a link the person made themselves: whatever it leads to is the home
    if mark is None and not os.access(home, os.R_OK | os.X_OK):
        return Away("closed", folder, _closed(folder))
    wrong = not_the_home(place, mark, folder)
    if wrong is not None:
        return Away(
            "other",
            folder,
            f"{folder} is there, but {wrong}. rlx leaves it alone. Connect the disk that has "
            "them, then try again.",
        )
    changed = what_changed(home, place, mark)
    if changed is None:
        return None
    return Away(
        "other",
        folder,
        f"rlx's files are in {folder}, but {changed}.",
        _to_lead_there("If that is right, run `{}`.", folder.parent),
        usable=True,
    )


def where_it_is() -> Place | None:
    """Where the home is, its disk connected or not: by the file beside ``~/.rlx``. Where that
    names another folder than ``~/.rlx`` leads to, or is not there, by the steps of a move that
    switched ``~/.rlx`` and stopped before it wrote that file."""
    home, place = Path.home() / paths.HOME_NAME, read_place()
    if place is not None and _leads_to(home) == place.folder:
        return place
    return _by_the_steps(home) or place


def _by_the_steps(home: Path) -> Place | None:
    """Only where ``~/.rlx`` leads to the very folder the move was to switch it to: it did, and
    the link says so with the disk away too."""
    steps = paths.read_small_object(paths.place_steps_path())
    if steps is None:
        return None
    folder, which, count = steps.get("folder"), steps.get("id"), steps.get("count")
    volume, highest = steps.get("volume"), steps.get("highest")
    if not (isinstance(folder, str) and isinstance(which, str) and isinstance(count, int)):
        return None
    try:
        if os.readlink(home) != folder:
            return None
    except OSError:
        return None
    return Place(
        Path(folder),
        which,
        count,
        volume if isinstance(volume, str) else None,
        highest if isinstance(highest, int) else 0,
    )


def not_the_home(place: Place, mark: Mark | None, folder: Path) -> str | None:
    """What tells the folder that is there from the home that was; ``None``: it is that home.
    In the very folder the small file names, a higher number is the home's too: its own mark is
    written first (``home_change._count_on_from``)."""
    if mark is None or mark.id != place.id:
        return "it does not hold rlx's files"
    later = mark.count > place.count and folder == place.folder
    if mark.left is not None or not (later or mark.count == place.count):
        return "it holds an older copy of rlx's files"
    return None


def what_changed(home: Path, place: Place, mark: Mark | None) -> str | None:
    """What is not as it was around the home, which is there: its disk, or the computer. Two
    disks can hold the same home once one was copied, and a home used on two computers is two
    homes; so the person says it, never rlx."""
    if mark is not None and mark.computer is not None and mark.computer != disks.computer_id():
        return "they were last used on another computer"
    if place.volume is not None:
        disk = disks.disk_of(home)
        now = disks.volume_id(disk) if disk is not None else None
        if now is not None and now != place.volume:
            return "on another disk than before, maybe a copy of it"
    return None


def _closed(folder: Path) -> str:
    said = f"rlx's files are in {folder}, and this computer does not let rlx read them."
    if sys.platform == "darwin":
        return (
            f"{said} Allow it in System Settings, Privacy & Security, Files and Folders, under "
            "Removable Volumes, then try again."
        )
    return f"{said} Check who may open that folder, then try again."


def _unlinked() -> Away | None:
    place = read_place()
    if place is None:
        record = paths.place_record_path()
        if not os.path.lexists(record):
            return None  # no home here yet
        return Away(
            "closed",
            record,
            f"~/{paths.HOME_NAME} is gone, and {record}, which says where rlx's files are, cannot "
            "be read. Put it right, then try again.",
        )
    return Away(
        "unlinked",
        place.folder,
        f"rlx's files are in {place.folder}, and ~/{paths.HOME_NAME}, which led there, is gone.",
        _to_lead_there("`{}` leads there again.", place.folder.parent),
    )


def _leads_to(home: Path) -> Path:
    try:
        return Path(os.path.normpath(home.parent / os.readlink(home)))
    except OSError:
        return home


def _to_lead_there(words: str, folder: Path) -> str:
    """``words`` with the command that leads ``~/.rlx`` to the home in ``folder``, as a shell takes
    it; nothing in the app, which has a button for it."""
    return prog.shell_advice(
        words.format(command_line([prog.word(), "move-home", "--to", str(folder)]))
    )


def needs_mending() -> bool:
    """Whether the home in use is one that a move left behind, that a move which broke off may
    have closed for writing, or that still says it is part of a copy: ``services.home_change.mend``
    makes it a home again. A few looks at small files, as every command asks."""
    home = Path.home() / paths.HOME_NAME
    if os.path.lexists(paths.place_steps_path()) or os.path.lexists(home / paths.PART_MARK):
        return True
    mark = read_mark(home)
    return mark is not None and mark.left is not None


# --- a program that runs on ----------------------------------------------------------------------

Folder = tuple[int, int, bool]
"""Which folder ``~/.rlx`` is at one moment: its device, its number there, and whether a link led
to it."""


class Watch:
    """Whether the home a long-running rlx opened is still the one it would open now: the app, the
    service and the watcher ask at every pass, and let go of a home that is not. Two looks at the
    disk, and only a home that is, or was, a link is ever said to be gone."""

    def __init__(self) -> None:
        self._home = paths.aisquare_home()
        self._was = _which_folder(self._home)

    def left(self) -> str | None:
        """Why this program must let the home go, in a sentence; ``None`` while it is the same."""
        now = _which_folder(self._home)
        if self._was is None:
            self._was = now  # a home made since
        if now == self._was:
            return None
        if now is None:
            away = why_no_home()
            return None if away is None else away.fact
        if self._was is not None and not (self._was[2] or now[2]):
            return None
        away = why_no_home()
        return "rlx's files are in another folder now." if away is None else away.fact


def _which_folder(home: Path) -> Folder | None:
    try:
        there = os.stat(home)
        return there.st_dev, there.st_ino, stat.S_ISLNK(os.lstat(home).st_mode)
    except OSError:
        return None


def moves_now() -> bool:
    """Whether a move of this home to another folder runs, its long first part included."""
    steps = paths.read_small_object(paths.place_steps_path())
    lock = None if steps is None else steps.get("lock")
    return isinstance(lock, str) and bool(is_locked(Path(lock)))


# --- a move of the home that runs ----------------------------------------------------------------

SWITCHING = "switching"
"""The one part of a move in which nothing may be written to the home."""


def _being_moved() -> Away | None:
    """The move that is switching the home now: by its steps file, and only while the process
    that wrote it lives on holding the move's lock. One that broke off holds nothing."""
    steps = paths.read_small_object(paths.place_steps_path())
    if steps is None or steps.get("stage") != SWITCHING:
        return None
    lock, folder = steps.get("lock"), steps.get("folder")
    if not isinstance(lock, str) or not isinstance(folder, str) or not is_locked(Path(lock)):
        return None
    return Away(
        "moving",
        Path(folder),
        f"rlx's files are moving to {folder} right now. Try again in a few minutes.",
    )
