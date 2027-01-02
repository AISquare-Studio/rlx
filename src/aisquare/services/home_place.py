"""The person's own place for rlx's home: another folder, often on another disk, with ``~/.rlx``
leading to it (0.10.8).

``~/.rlx`` stays the home's one name. It becomes a link to the folder the person chose, so every
path rlx, its hooks and its agents hold stays as it is spelled, and so does every name made from
one (Claude Code names a login's Keychain item by its folder's path). Nothing else says where the
home is: no setting, no variable. Two small files tell one home from another
(``core.home_mark``), one in the home and one beside the link.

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
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from aisquare.core import disks, home_away, paths
from aisquare.core.home_mark import (
    Mark,
    Place,
    read_mark,
    read_place,
    record_kept_aside,
    records_kept_aside,
    write_mark,
    write_place,
)
from aisquare.core.spawn import untraced_env
from aisquare.services import home_delete

FOLDER = home_delete.OWN_FOLDER
"""rlx's own folder in the one the person chose."""

LEAST_ROOM = 1_000_000_000
"""The free room a disk needs for a home, whatever its size: 1 GB."""

WHO_CAN_READ = "Whoever holds that disk can read your sign-ins on it, so encrypt it."
"""What the person is told of a home on another disk."""

EVERY_USER_CAN_READ = (
    "As that disk is set up now, every user of this Mac can read them too, encrypted or not. To "
    "change that, open its Get Info window in Finder and untick Ignore ownership on this volume."
)
"""And of one on a disk that forgets whose each file is (``core.disks.Disk.for_every_user``)."""

_TRY_TIMEOUT = 60.0
"""The longest the tries on a disk may take, in seconds: a disk that sleeps wakes in it."""


class PlaceUnsure(Exception):
    """Something has changed around the home, and only the person can say that it is right."""

    def __init__(self, changed: str) -> None:
        super().__init__(changed)
        self.changed = changed


class PlaceRefused(Exception):
    """The folder will not do, or the home cannot go there now: why, and the way out."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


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

    @property
    def for_every_user(self) -> bool:
        return self.disk is not None and self.disk.for_every_user


def who_can_read(*, other_disk: bool, for_every_user: bool) -> list[str]:
    """What the person is told, before they say yes, of who else can read the home there."""
    return [WHO_CAN_READ] * other_disk + [EVERY_USER_CAN_READ] * for_every_user


# --- which folder ---------------------------------------------------------------------------------


def chosen_folder(text: str) -> Path:
    """The folder the person named, whole: ``~`` read as theirs, and a folder dropped on a
    terminal as the terminal writes it (quoted, or a backslash before each space)."""
    said = text.strip()
    if said and not os.path.lexists(_tilde_written_out(said)):
        with contextlib.suppress(ValueError):
            words = shlex.split(said)
            if len(words) == 1:
                said = words[0]
    if not said:
        raise PlaceRefused("name a folder")
    folder = Path(_tilde_written_out(said))
    if not folder.is_absolute():
        raise PlaceRefused(f"{said} is not a whole path: start it with / or ~")
    return folder


def _tilde_written_out(text: str) -> str:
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
    stands = _nearest_folder_there(folder, chosen)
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


def _nearest_folder_there(folder: Path, chosen: Path) -> Path:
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
    raise PlaceRefused(f"{chosen.parent} is not there. Its disk may not be connected")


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
        if real in folder.parents or Path(os.path.normpath(chosen)) == name:
            raise PlaceRefused(f"{chosen} is in rlx's own folder, {paths.shown(name)}")
    _refuse_a_place_in_a_home(folder, chosen)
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


def _refuse_a_place_in_a_home(folder: Path, chosen: Path) -> None:
    """Refuse a folder somewhere in an older copy of the home, in any other home or in part of a
    copy: whoever deletes that one would delete this home with it."""
    for at in folder.parents:
        mark = read_mark(at)
        if mark is not None and mark.left is not None:
            raise PlaceRefused(
                f"{chosen} is in an older copy of rlx's files, {paths.shown(at)}, which you may "
                f"want to delete. To have rlx's files in your own folder again, name "
                f"~/{paths.HOME_NAME}"
            )
        if mark is not None or any(
            os.path.lexists(at / name) for name in (home_delete.STORE_NAME, paths.PART_MARK)
        ):
            raise PlaceRefused(f"{chosen} is in a folder of rlx's own files, {paths.shown(at)}")


def _refuse_what_is_there(folder: Path) -> None:
    """Refuse a folder with something in it. One that holds only the mark of a home that was
    never used is a start that did not finish, and is taken up."""
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise PlaceRefused(f"{folder} is there already, and it is not a folder")
    if not folder.exists():
        return
    try:
        held = {
            name for name in os.listdir(folder) if not home_delete.put_there_by_the_system(name)
        }
    except OSError as exc:
        raise PlaceRefused(f"{folder} cannot be opened ({os.strerror(exc.errno or 0)})") from exc
    if held <= {paths.MARK}:
        return
    mark = read_mark(folder)
    if mark is not None and mark.left is not None:
        raise PlaceRefused(
            f"{folder} holds an older copy of rlx's files, left there on {mark.left}: delete it "
            "first, or choose another folder"
        )
    mine = read_mark(Path.home() / paths.HOME_NAME)
    if mark is not None and mine is not None and mark.id == mine.id:
        raise PlaceRefused(
            f"{folder} holds a whole copy of rlx's files, which rlx never deletes by itself: take "
            "it away yourself, or choose another folder"
        )
    if paths.MARK in held or held & {*paths.NEW_LAYOUT_MARKERS, *paths.OLD_LAYOUT_MARKERS}:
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
            env=untraced_env(),
        )
        short = json.loads(run.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise PlaceRefused(f"the disk of {folder} did not answer. It may not be connected") from exc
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
    for_every_user: bool = False


def _started_in(home: Path, folder: Path) -> Started:
    disk = disks.disk_of(folder)
    return Started(home, folder, _on_another_disk(folder), disk is not None and disk.for_every_user)


def start_home_in(text: str, *, sure: bool = False) -> Started:
    """A new home in the folder the person named, with ``~/.rlx`` leading to it. Only on a
    machine that has no home: :class:`PlaceRefused` where there is one, or a variable names it.
    One that is there and could not be used is taken back (:func:`_start_on_what_is_there`;
    ``sure``: the person said that what changed around it is right).

    The link is made last and in one step. Stopped before it, the run leaves a folder that
    holds only its mark, which the next run takes up, and no home."""
    variable = paths.home_variable()
    if variable is not None:
        raise PlaceRefused(f"{variable} says where rlx's files are: change it there")
    home = Path.home() / paths.HOME_NAME
    away = home_away.why_no_home()
    if away is not None:
        return _start_on_what_is_there(text, away, sure=sure)
    here = read_place()
    if here is not None and home.is_symlink() and _wants(text) == here.folder:
        return _started_in(home, here.folder)
    for name in (home, Path.home() / paths.OLD_HOME_NAME):
        if os.path.lexists(name):
            raise PlaceRefused(f"rlx's files are in {paths.shown(name)} already")
    _bring_out_the_record(text)
    away = home_away.why_no_home()
    if away is not None:
        return _start_on_what_is_there(text, away, sure=sure)
    target = look_at(text)
    folder = target.folder
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    begun = read_mark(folder)
    mark = _new_mark(home)
    if begun is not None:
        mark = replace(mark, id=begun.id)
    write_mark(folder, mark)
    volume = disks.volume_id(target.disk) if target.disk is not None else None
    write_place(Place(folder, mark.id, mark.count, volume))
    try:
        home.symlink_to(folder, target_is_directory=True)
    except OSError as exc:
        raise PlaceRefused(
            f"{paths.shown(home)} could not be made ({os.strerror(exc.errno or 0)})"
        ) from exc
    return Started(home, folder, target.other_disk, target.for_every_user)


def _new_mark(home: Path) -> Mark:
    """The mark of a home that begins now, known by ``home`` as ids spell it."""
    return Mark(
        id=uuid4().hex,
        known_as=str(Path(os.path.realpath(home.parent)) / home.name),
        computer=disks.computer_id(),
    )


def _bring_out_the_record(text: str) -> None:
    """The small file of a home the person once started without (:func:`start_empty`), in its
    place again, when the folder they name is that one's and there is no other home now."""
    folder, record = _wants(text), paths.place_record_path()
    for kept in records_kept_aside():
        place, mark = read_place(kept), None if folder is None else read_mark(folder)
        if place is None or mark is None or place.folder != folder:
            continue
        if home_away.not_the_home(place, mark, folder) is None:
            os.rename(kept, record)
            return


def _start_on_what_is_there(text: str, away: home_away.Away, *, sure: bool) -> Started:
    """The home that is there again, in the folder the person named: ``~/.rlx`` leads to it once
    more, and what changed around it is taken as right once the person says so. Only the home
    that was there: the same id and the same count."""
    home, place = Path.home() / paths.HOME_NAME, read_place()
    if place is None or away.kind not in ("unlinked", "other") or _wants(text) != place.folder:
        raise PlaceRefused(away.said)
    mark = read_mark(place.folder)
    if mark is None or home_away.not_the_home(place, mark, place.folder) is not None:
        raise PlaceRefused(
            f"{place.folder} does not hold rlx's files as they were: connect the disk that has them"
        )
    changed = home_away.what_changed(place.folder, place, mark)
    if changed is not None and not sure:
        raise PlaceUnsure(changed)
    # Agents that went on from other files meanwhile may still run (``Mark.put_back``).
    now = datetime.now(UTC).isoformat()
    write_mark(place.folder, replace(mark, computer=disks.computer_id(), put_back=now))
    disk = disks.disk_of(place.folder)
    volume = disks.volume_id(disk) if disk is not None else None
    write_place(replace(place, count=mark.count, volume=volume))
    if not os.path.lexists(home):
        home.symlink_to(place.folder, target_is_directory=True)
    return _started_in(home, place.folder)


def use_what_is_there(*, sure: bool = False) -> Started:
    """The home that was, where it was: what the app's page does when it says that something has
    changed around it, or that the link is gone (:func:`_start_on_what_is_there`)."""
    away, place = home_away.why_no_home(), read_place()
    if away is None or place is None:
        raise PlaceRefused("nothing is wrong with rlx's files")
    return _start_on_what_is_there(str(place.folder.parent), away, sure=sure)


START_EMPTY = "start empty"
"""What a person types to start without the disk their home is on."""


def start_empty() -> Path:
    """A new, empty home in ``~/.rlx`` in place of the one whose disk is away, which the person
    has asked for in words (:data:`START_EMPTY`). What is on the disk is left alone: only the link
    goes, and the small file is kept under another name. New accounts are numbered above the old
    ones, whose logins the system still keeps under their numbers. The way back to the old one is
    the person's: with no home in ``~/.rlx``, ``move-home --to`` its disk takes it up.

    The new home is made whole beside the link first, so that a crash leaves the one or the
    other."""
    home, place = Path.home() / paths.HOME_NAME, home_away.where_it_is()
    away = home_away.why_no_home()
    if away is None or away.kind == "moving" or home_away.moves_now():
        raise PlaceRefused("rlx's files are there again" if away is None else away.said)
    made = home.with_name(f"{home.name}-new-{uuid4().hex[:8]}")
    made.mkdir(mode=0o700)
    try:
        above = 0 if place is None else place.highest + 1
        write_mark(made, replace(_new_mark(home), numbers_from=above))
        if os.path.islink(home):
            os.unlink(home)  # the link, never what it leads to
        os.rename(made, home)  # refused where a folder with anything in it stands
    except OSError as exc:
        with contextlib.suppress(OSError, home_delete.MustStay):
            home_delete.take_away_an_empty_start(made)
        raise PlaceRefused(f"{home} could not be made ({exc.strerror or exc})") from exc
    set_the_record_aside(place)
    set_the_steps_aside()
    return home


def set_the_record_aside(place: Place | None) -> None:
    """Keep what the small file says of a home the person goes on without under another name."""
    if place is not None:
        with contextlib.suppress(OSError):
            write_place(place, record_kept_aside(place))
            paths.place_record_path().unlink(missing_ok=True)


def set_the_steps_aside() -> None:
    """The steps of a move that broke off are of a home the person goes on without."""
    for path in (paths.place_steps_path(), paths.place_listing_path()):
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)


@dataclass(frozen=True)
class Leads:
    """What an uninstall that deletes the home may take of one that ``~/.rlx`` leads to."""

    folder: Path | None
    """The home's own folder, when it is there and is the one rlx put there; else the link goes
    alone."""
    stays: Path | None = None
    """Where rlx's files are left, when they are."""
    why: str | None = None
    """Why they are, in a few words."""


def to_delete(home: Path) -> Leads | None:
    """What ``--purge`` takes of ``home``; ``None`` for a home that is no link of rlx's own (a
    plain folder, a link the person made). Only the folder rlx made and went on using is ever
    deleted: a link somebody changed by hand, another disk in its place and an older copy lead
    a delete nowhere."""
    place = read_place()
    if place is None or home != Path.home() / paths.HOME_NAME or not os.path.islink(home):
        return None
    leads = Path(os.path.normpath(home.parent / os.readlink(home)))
    if leads != place.folder:
        return Leads(None, place.folder, f"{paths.shown(home)} leads to {leads} now")
    away = home_away.why_no_home()
    if away is not None:
        why = "that disk is not connected" if away.kind == "away" else away.fact
        return Leads(None, place.folder, why)
    real = Path(os.path.realpath(home))
    if real.name != FOLDER:
        return Leads(None, place.folder, f"{real} is not a folder rlx made")
    return Leads(real)


def drop_the_link(home: Path) -> None:
    """Take ``~/.rlx`` away, a link, and the small files beside it, never what it leads to."""
    if os.path.islink(home):
        os.unlink(home)
    for record in (paths.place_record_path(), *records_kept_aside()):
        record.unlink(missing_ok=True)
    set_the_steps_aside()


def folders_left() -> list[Path]:
    """The folders this home has left that are there still (``~/.rlx-before-<date>``, or one on a
    disk that is connected): each holds the person's files and logins as they were that day."""
    home = Path.home() / paths.HOME_NAME
    beside = Path.home().glob(f"{paths.HOME_NAME}-before-*")
    now = read_mark(home)
    elsewhere = []
    for name in () if now is None else now.older:
        mark = read_mark(Path(name))
        if now is not None and mark is not None and mark.left is not None and mark.id == now.id:
            elsewhere.append(Path(name))
    return sorted(
        found
        for found in {*beside, *elsewhere}
        if found.is_dir()
        and not found.is_symlink()
        and os.path.realpath(found) != os.path.realpath(home)
    )


def _wants(text: str) -> Path | None:
    try:
        return own_folder_in(chosen_folder(text))
    except PlaceRefused:
        return None
