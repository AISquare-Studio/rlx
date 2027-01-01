"""The person's own place for rlx's home: another folder, often on another disk, with ``~/.rlx``
leading to it (0.10.8).

``~/.rlx`` stays the home's one name. It becomes a link to the folder the person chose, so every
path rlx, its hooks and its agents hold stays as it is spelled, and so does every name made from
one (Claude Code names a login's Keychain item by its folder's path). Nothing else says where the
home is: no setting, no variable. Two small files are for telling one home from another:

- :data:`MARK`, in the home: its id, how many times it has moved, the name it is known by and
  the computer it belongs to (:class:`Mark`);
- ``~/.rlx-place.json``, beside the link: the folder, and the id and the count that were there
  (:class:`Place`). It is there only while the home is elsewhere.

rlx always has a folder of its own, :data:`FOLDER`, in what the person chose: a disk's own top
folder holds other things, and nobody can tell its folder from an empty one once the disk is
gone. :func:`look_at` says whether a folder will do, in plain words (:class:`PlaceRefused`), by
trying there what rlx needs of a disk. :func:`start_home_in` makes a new home there, on a machine
that has none.
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from aisquare.core import disks, paths
from aisquare.core.atomic import write_replacing

FOLDER = "rlx-home"
"""rlx's own folder in the one the person chose."""

MARK = "place.json"
"""The home's own file that says which home it is."""

LEAST_ROOM = 1_000_000_000
"""The free room a disk needs for a home, whatever its size: 1 GB."""

WHO_CAN_READ = "Whoever holds that disk can read your sign-ins on it, so encrypt it."
"""What the person is told of a home on another disk."""

_VERSION = 1

_TRY_TIMEOUT = 60.0
"""The longest the tries on a disk may take, in seconds: a disk that sleeps wakes in it."""

_LEFT_BY_FINDER = frozenset({".DS_Store", ".localized"})
"""What macOS puts into a folder by itself: one with nothing else is empty."""


class PlaceRefused(Exception):
    """The folder will not do, or the home cannot go there now: why, and the way out."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Mark:
    """Which home a folder holds (:data:`MARK`)."""

    id: str
    count: int = 1
    """How many places it has had: raised at each move, so the folder it left is told from the
    one it lives in."""
    known_as: str = ""
    """The name everything in it is spelled from: ``/Users/name/.rlx``."""
    computer: str | None = None
    """The computer it belongs to (``core.disks.computer_id``)."""
    left: str | None = None
    """When the home moved away from this folder, if it did: what is here is the old one."""


@dataclass(frozen=True)
class Place:
    """Where the home is, as ``~/.rlx-place.json`` keeps it."""

    folder: Path
    id: str
    count: int = 1
    volume: str | None = None
    """The disk it is on (``core.disks.volume_id``)."""


@dataclass(frozen=True)
class Target:
    """A folder that will do."""

    folder: Path
    """rlx's own folder in the chosen one, made or not."""
    free: int
    """The free room on its disk, in bytes."""
    disk: disks.Disk | None
    other_disk: bool
    """Whether it is on another disk than the person's own folder."""


# --- the two small files --------------------------------------------------------------------------


def _object_in(path: Path) -> dict[str, Any] | None:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def read_mark(home: Path) -> Mark | None:
    """Which home is in the folder ``home``; ``None`` where none says so."""
    found = _object_in(home / MARK)
    if found is None or not isinstance(found.get("id"), str):
        return None
    count, computer, left = found.get("count"), found.get("computer"), found.get("left")
    return Mark(
        id=found["id"],
        count=count if isinstance(count, int) else 0,
        known_as=str(found.get("known_as") or ""),
        computer=computer if isinstance(computer, str) else None,
        left=left if isinstance(left, str) else None,
    )


def write_mark(home: Path, mark: Mark) -> None:
    _write_small(home / MARK, {"version": _VERSION, **asdict(mark)})


def read_place() -> Place | None:
    """Where ``~/.rlx`` leads, by the file beside it; ``None`` for a home that is not elsewhere."""
    found = _object_in(paths.place_record_path())
    if found is None or not all(isinstance(found.get(key), str) for key in ("folder", "id")):
        return None
    count, volume = found.get("count"), found.get("volume")
    return Place(
        folder=Path(found["folder"]),
        id=found["id"],
        count=count if isinstance(count, int) else 0,
        volume=volume if isinstance(volume, str) else None,
    )


def write_place(place: Place) -> None:
    _write_small(
        paths.place_record_path(),
        {"version": _VERSION, **asdict(place), "folder": str(place.folder)},
    )


def _write_small(path: Path, body: dict[str, Any]) -> None:
    write_replacing(path, json.dumps(body, indent=1) + "\n", keep_mode=False, owner_only=True)


# --- which folder ---------------------------------------------------------------------------------


def chosen_folder(text: str) -> Path:
    """The folder the person named, whole: ``~`` read as theirs, and a folder dropped on a
    terminal as the terminal writes it (quoted, or a backslash before each space)."""
    said = text.strip()
    if said and not os.path.lexists(_from_home(said)):
        with contextlib.suppress(ValueError):
            words = shlex.split(said)
            if len(words) == 1:
                said = words[0]
    if not said:
        raise PlaceRefused("name a folder")
    folder = Path(_from_home(said))
    if not folder.is_absolute():
        raise PlaceRefused(f"{said} is not a whole path: start it with / or ~")
    return folder


def _from_home(text: str) -> str:
    return str(Path.home()) + text[1:] if text == "~" or text.startswith("~/") else text


def own_folder_in(chosen: Path) -> Path:
    """rlx's own folder in the ``chosen`` one, which may name it already."""
    real = Path(os.path.realpath(chosen))
    return real if real.name == FOLDER else real / FOLDER


def look_at(text: str, *, needs: int = 0) -> Target:
    """Whether a home of ``needs`` bytes can live in the folder the person named: where exactly,
    or :class:`PlaceRefused`. Writes only into a folder of its own, which it removes."""
    if sys.platform == "win32":
        raise PlaceRefused("rlx cannot keep its files in another folder on Windows yet")
    chosen = chosen_folder(text)
    folder = own_folder_in(chosen)
    stands = _nearest_there(folder, chosen)
    _refuse_by_name(folder, chosen)
    _refuse_what_is_there(folder)
    disk = disks.disk_of(stands)
    if disk is not None and disk.network:
        raise PlaceRefused(
            f"{chosen} is a folder of another computer, and rlx needs its files on a disk of "
            "this one"
        )
    free = shutil.disk_usage(stands).free
    wanted = max(LEAST_ROOM, needs + needs // 20)
    if free < wanted:
        raise PlaceRefused(
            f"there is not enough room: {shown_bytes(free)} free, and rlx needs "
            f"{shown_bytes(wanted)}"
        )
    _refuse_by_trying(stands, disk)
    return Target(folder, free, disk, other_disk=_on_another_disk(stands))


def _nearest_there(folder: Path, chosen: Path) -> Path:
    """The folder that is there already, in which rlx's own is made: itself, the chosen one, or
    the one that holds it. Any further up, and a disk that is not connected would be read as
    a folder to make."""
    for at in dict.fromkeys((folder, folder.parent, folder.parent.parent)):
        try:
            is_folder = stat.S_ISDIR(os.stat(at).st_mode)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            raise PlaceRefused(f"{at} cannot be opened ({os.strerror(exc.errno or 0)})") from exc
        if not is_folder:
            raise PlaceRefused(f"{at} is a file, not a folder")
        if _where_a_disk_was(at):
            raise PlaceRefused(f"no disk is connected at {chosen}")
        if not os.access(at, os.W_OK | os.X_OK):
            raise PlaceRefused(f"you may not write in {at}")
        return at
    raise PlaceRefused(f"{chosen.parent} is not there: is the disk connected?")


def _where_a_disk_was(folder: Path) -> bool:
    """Whether ``folder`` is, or is in, a place where the system attaches disks, with none
    there: an empty folder a disk left behind, or the folder of those places itself."""
    for holder, depth in ((Path("/Volumes"), 1), (Path("/media"), 2), (Path("/run/media"), 2)):
        if folder == holder:
            return True
        if holder in folder.parents:
            below = folder.relative_to(holder).parts
            tops = [holder.joinpath(*below[:n]) for n in range(1, depth + 1)]
            return not any(os.path.ismount(top) for top in tops)
    return False


_CLOUD_MARKS = {".dropbox": "Dropbox", ".dropbox.cache": "Dropbox"}
"""What a service leaves in the folder it copies, wherever that is."""

_CLOUD_NAMES = {
    "box": "Box",
    "box sync": "Box",
    "dropbox": "Dropbox",
    "google drive": "Google Drive",
    "googledrive": "Google Drive",
    "icloud drive": "iCloud",
    "mega": "MEGA",
    "my drive": "Google Drive",
    "nextcloud": "Nextcloud",
    "onedrive": "OneDrive",
    "owncloud": "ownCloud",
    "pcloud drive": "pCloud",
}


def _cloud_of(folder: Path) -> str | None:
    """The cloud service that copies ``folder`` to other computers, by where it is."""
    user = Path(os.path.realpath(Path.home()))
    library = user / "Library"
    if library / "Mobile Documents" in (folder, *folder.parents):
        return "iCloud"
    if library / "CloudStorage" in folder.parents:
        name = folder.relative_to(library / "CloudStorage").parts[0].split("-")[0]
        return _CLOUD_NAMES.get(name.casefold(), name)
    synced = library / "Mobile Documents" / "com~apple~CloudDocs"
    for name in ("Desktop", "Documents"):
        # iCloud's own folder names these two once it copies them too.
        if user / name in (folder, *folder.parents) and os.path.lexists(synced / name):
            return "iCloud"
    if user in folder.parents:
        # "Dropbox (Work)" and "OneDrive - Work" are the same services.
        first = folder.relative_to(user).parts[0].casefold()
        name = first.split(" (")[0].split(" - ")[0]
        if name in _CLOUD_NAMES:
            return _CLOUD_NAMES[name]
    for at in folder.parents:
        for left, service in _CLOUD_MARKS.items():
            if os.path.lexists(at / left):
                return service
    return None


def _refuse_by_name(folder: Path, chosen: Path) -> None:
    home = Path.home() / paths.HOME_NAME
    for name in (home, Path.home() / paths.OLD_HOME_NAME):
        real = Path(os.path.realpath(name))
        if real in folder.parents or Path(os.path.abspath(chosen)) == name:
            raise PlaceRefused(f"{chosen} is in rlx's own folder, {paths.shown(name)}")
    for at in folder.parents:
        if os.path.lexists(at / ".git"):
            raise PlaceRefused(
                f"{chosen} is in the git repository {paths.shown(at)}, where rlx's files could "
                "be committed"
            )
    cloud = _cloud_of(folder)
    if cloud is not None:
        raise PlaceRefused(
            f"{cloud} copies {chosen} to other computers, and that would break rlx's files and "
            "send your sign-ins along"
        )


def _refuse_what_is_there(folder: Path) -> None:
    """Refuse a folder with something in it. One that holds only the mark of a home that was
    never used is a start that did not finish, and is taken up."""
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise PlaceRefused(f"{folder} is there already, and it is not a folder")
    if not folder.exists():
        return
    try:
        held = {name for name in os.listdir(folder) if not name.startswith("._")}
    except OSError as exc:
        raise PlaceRefused(f"{folder} cannot be opened ({os.strerror(exc.errno or 0)})") from exc
    held -= _LEFT_BY_FINDER
    if held <= {MARK}:
        return
    if MARK in held or held & {*paths.NEW_LAYOUT_MARKERS, *paths.OLD_LAYOUT_MARKERS}:
        raise PlaceRefused(f"{folder} holds the files of another rlx: choose another folder")
    raise PlaceRefused(f"{folder} has files in it already: choose another folder")


def _on_another_disk(folder: Path) -> bool:
    try:
        return os.stat(folder).st_dev != os.stat(Path.home()).st_dev
    except OSError:
        return True


# --- what rlx needs of a disk ---------------------------------------------------------------------

_TRIES = r"""
import fcntl, json, os, socket, sqlite3, stat, subprocess, sys

def modes():
    for name, mode in (("secret", 0o600), ("tool", 0o755)):
        with open(name, "w"):
            pass
        os.chmod(name, mode)
        if stat.S_IMODE(os.stat(name).st_mode) != mode:
            return False
    os.mkdir("private", 0o700)
    os.chmod("private", 0o700)
    return stat.S_IMODE(os.stat("private").st_mode) == 0o700

def links():
    os.symlink("secret", "link")
    return os.readlink("link") == "secret"

def names():
    os.link("tool", "second")
    return os.stat("tool").st_nlink == 2

def replaces():
    for name in ("new", "old"):
        with open(name, "w") as out:
            out.write(name)
    os.replace("new", "old")
    with open("old") as back:
        return back.read() == "new"

def sockets():
    one = socket.socket(socket.AF_UNIX)
    one.bind("s")
    one.listen(1)
    two = socket.socket(socket.AF_UNIX)
    two.connect("s")
    two.close()
    one.close()
    return True

def other(code):
    command = [sys.executable, "-I", "-c", code]
    return subprocess.run(command, capture_output=True, text=True, timeout=30).stdout.strip()

def locks():
    held = os.open("lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX)
    return other(
        "import fcntl, os\n"
        "one = os.open('lock', os.O_RDWR)\n"
        "try:\n    fcntl.flock(one, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "except BlockingIOError:\n    print('held')\n"
    ) == "held"

def store():
    one = sqlite3.connect("store.db", timeout=5)
    if one.execute("pragma journal_mode=wal").fetchone()[0] != "wal":
        return False
    one.execute("create table t(a)")
    one.commit()
    one.execute("begin immediate")
    one.execute("insert into t values(1)")
    seen = other(
        "import sqlite3\n"
        "one = sqlite3.connect('store.db', timeout=5)\n"
        "print(one.execute('select count(*) from t').fetchone()[0])\n"
    )
    one.commit()
    kept = one.execute("select count(*) from t").fetchone()[0]
    one.close()
    return seen == "0" and kept == 1

short = []
for one in (modes, links, names, replaces, sockets, locks, store):
    try:
        if not one():
            short.append(one.__name__)
    except Exception:
        short.append(one.__name__)
print(json.dumps(short))
"""
"""What rlx needs of the disk its home is on, each tried in the folder this runs in, by a process
of its own: a disk that is pulled out ends that one and not rlx. It prints what did not work."""


def _refuse_by_trying(folder: Path, disk: disks.Disk | None) -> None:
    """Refuse a disk that cannot hold a home, by trying in a folder of its own there."""
    try:
        at = Path(tempfile.mkdtemp(prefix=".rlx-try-", dir=folder))
    except OSError as exc:
        raise PlaceRefused(
            f"rlx could not write in {folder} ({os.strerror(exc.errno or 0)})"
        ) from exc
    try:
        run = subprocess.run(
            [sys.executable, "-I", "-c", _TRIES],
            cwd=at,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=_TRY_TIMEOUT,
        )
        short = json.loads(run.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise PlaceRefused(f"the disk of {folder} did not answer: is it connected?") from exc
    finally:
        shutil.rmtree(at, ignore_errors=True)
    if not short:
        return
    kind = disk.shown_kind if disk is not None else None
    better = "APFS" if sys.platform == "darwin" else "ext4"
    formatted = f" It is formatted as {kind}." if kind else ""
    what = (
        "cannot keep your sign-ins private"
        if "modes" in short
        else "lacks what rlx's files need (" + ", ".join(_SHORT_OF[one] for one in short) + ")"
    )
    raise PlaceRefused(
        f"this disk {what}.{formatted} Choose a folder on a disk formatted as {better}"
    )


_SHORT_OF = {
    "modes": "private files",
    "links": "links",
    "names": "second names of a file",
    "replaces": "replacing a file",
    "sockets": "sockets",
    "locks": "locks",
    "store": "a database two programs use",
}


def shown_bytes(size: int) -> str:
    """``size`` as a person reads it: ``5.6 GB``, ``340 MB``."""
    from aisquare.services.home_migration import shown_size

    return shown_size(size)


# --- a new home -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Started:
    """A new home's place."""

    home: Path
    folder: Path
    other_disk: bool


def start_home_in(text: str) -> Started:
    """A new home in the folder the person named, with ``~/.rlx`` leading to it. Only on a
    machine that has no home: :class:`PlaceRefused` where there is one, or a variable names it.

    The link is made last and in one step. Stopped before it, the run leaves a folder that
    holds only its mark, which the next run takes up, and no home."""
    variable = paths.home_variable()
    if variable is not None:
        raise PlaceRefused(f"{variable} says where rlx's files are: change it there")
    home = Path.home() / paths.HOME_NAME
    here = read_place()
    if here is not None and home.is_symlink() and _wants(text) == here.folder:
        return Started(home, here.folder, _on_another_disk(here.folder))
    for name in (home, Path.home() / paths.OLD_HOME_NAME):
        if os.path.lexists(name):
            raise PlaceRefused(f"rlx's files are in {paths.shown(name)} already")
    target = look_at(text)
    folder = target.folder
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    begun = read_mark(folder)
    mark = Mark(
        id=begun.id if begun is not None else uuid.uuid4().hex,
        known_as=str(home),
        computer=disks.computer_id(),
    )
    write_mark(folder, mark)
    volume = disks.volume_id(target.disk) if target.disk is not None else None
    write_place(Place(folder, mark.id, mark.count, volume))
    try:
        home.symlink_to(folder, target_is_directory=True)
    except OSError as exc:
        raise PlaceRefused(
            f"{paths.shown(home)} could not be made ({os.strerror(exc.errno or 0)})"
        ) from exc
    return Started(home, folder, target.other_disk)


def _wants(text: str) -> Path | None:
    try:
        return own_folder_in(chosen_folder(text))
    except PlaceRefused:
        return None
