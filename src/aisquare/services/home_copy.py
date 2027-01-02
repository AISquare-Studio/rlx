"""A folder copied to another disk while it is in use, in two rounds (0.10.8, the home in a folder
of the person's choice: ``services.home_change``).

The first round (:meth:`Copy.first_round`) copies everything while the folder is worked in. It may
take an hour. The second (:meth:`Copy.second_round`), once nothing works in it, brings the copy up
to date: what changed is copied again, and what was deleted since is deleted there too. Then
:meth:`Copy.finish` sets what had to wait (folders' modes) and flushes the disk.

What changed is told by the source's own listing (:class:`_Listing`), never by the copy: size, both
times, mode and number on its disk, read BEFORE each file was copied. A file changed during its
copy, or rewritten with its old time put back, differs from its line there. The listing is a file
of its own, as there can be millions.

Databases outside the part named ``loose`` (the home's cache) wait for the second round, where
SQLite's own backup copies them, whatever their times say, and each copy is checked. One SQLite
cannot read is copied as it is, with its log.

What may be left out: sockets and pipes, which mean nothing in a copy, and, under ``loose``,
what cannot be read, which is counted and named. Anything else that cannot be copied stops it.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import os
import shutil
import sqlite3
import stat
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from aisquare.core import disks
from aisquare.core.paths import shown

CHUNK = 4 << 20
COMPARED_CHUNK = 1 << 20
MAGIC = b"SQLite format 3\x00"
BESIDE_A_DATABASE = (b"-wal", b"-shm", b"-journal")
SAID_EVERY = 0.5
"""Seconds between two reports of how far the copy is."""
NAMED_AT_MOST = 20
"""How many of the things left out are kept by name; all are counted."""


class CopyFailed(Exception):
    """The copy cannot be made whole: why, for the person."""


class CopyStopped(Exception):
    """The person stopped it."""


@dataclass(frozen=True)
class Progress:
    """How far a copy is."""

    files: int
    bytes: int


@dataclass
class Left:
    """What was left out of the copy."""

    count: int = 0
    names: list[str] = field(default_factory=list)
    pipes: list[str] = field(default_factory=list)
    """Named pipes, by their names in the home: they hold nothing, and no copy is made."""

    def add(self, name: bytes) -> None:
        self.count += 1
        if len(self.names) < NAMED_AT_MOST:
            self.names.append(os.fsdecode(name))


Seen = tuple[int, int, int, int, int]
"""A file as its folder tells it: size, the time of its content, the time of its entry, mode and
number."""


def _seen(info: os.stat_result) -> Seen:
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode, info.st_ino


def _as_made(database: bytes) -> tuple[int, int, int]:
    """What tells whether a copied database was written to since: it, and what its log holds."""
    now, log = os.lstat(database), 0
    with contextlib.suppress(FileNotFoundError):
        log = os.stat(database + b"-wal").st_size
    return now.st_size, now.st_mtime_ns, log


class _Listing:
    """The source as it was when each thing in it was copied: one line for each path."""

    _closed = False

    def __init__(self, path: Path) -> None:
        os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))  # it has the name of every file
        self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self._db.executescript(
            "PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;"
            "CREATE TABLE IF NOT EXISTS listed (path BLOB PRIMARY KEY, kind TEXT, size INTEGER,"
            " mtime INTEGER, ctime INTEGER, mode INTEGER, ino INTEGER, round INTEGER)"
            " WITHOUT ROWID;"
            "CREATE TABLE IF NOT EXISTS made (path BLOB PRIMARY KEY, size INTEGER,"
            " mtime INTEGER, log INTEGER) WITHOUT ROWID;"
        )

    def get(self, path: bytes) -> tuple[str, Seen] | None:
        row = self._db.execute(
            "SELECT kind, size, mtime, ctime, mode, ino FROM listed WHERE path = ?", (path,)
        ).fetchone()
        return None if row is None else (row[0], tuple(row[1:]))

    def put(self, path: bytes, kind: str, seen: Seen, number: int) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO listed VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (path, kind, *seen, number),
        )

    def made(self, path: bytes) -> tuple[int, int, int] | None:
        """:func:`_as_made` of a database or a link, as the copy left it."""
        row = self._db.execute(
            "SELECT size, mtime, log FROM made WHERE path = ?", (path,)
        ).fetchone()
        return None if row is None else (row[0], row[1], row[2])

    def put_made(self, path: bytes, made: tuple[int, int, int]) -> None:
        self._db.execute("INSERT OR REPLACE INTO made VALUES (?, ?, ?, ?)", (path, *made))

    def still(self, path: bytes, number: int) -> None:
        self._db.execute("UPDATE listed SET round = ? WHERE path = ?", (number, path))

    def forget(self, path: bytes) -> None:
        self._db.execute("DELETE FROM listed WHERE path = ?", (path,))

    def not_since(self, number: int) -> list[tuple[bytes, str]]:
        """What the round ``number`` did not find any more, the deepest first."""
        return list(
            self._db.execute(
                "SELECT path, kind FROM listed WHERE round < ? ORDER BY path DESC", (number,)
            )
        )

    def of_kind(self, kind: str) -> Iterator[tuple[bytes, Seen]]:
        """Every one of ``kind``, the deepest first."""
        for row in self._db.execute(
            "SELECT path, size, mtime, ctime, mode, ino FROM listed WHERE kind = ?"
            " ORDER BY path DESC",
            (kind,),
        ).fetchall():
            yield row[0], tuple(row[1:])

    def begin(self) -> None:
        self._db.execute("BEGIN")

    def commit(self) -> None:
        if self._db.in_transaction:
            self._db.execute("COMMIT")

    def close(self) -> None:
        if not self._closed:
            self.commit()
            self._db.close()
            self._closed = True


def _which(folder: Path) -> tuple[int, int] | None:
    """Which folder it is, whatever its name; ``None`` for none."""
    with contextlib.suppress(OSError):
        found = os.stat(folder)
        return found.st_dev, found.st_ino
    return None


class Copy:
    """One copy of ``source`` in ``target``, which must be there and empty. ``loose`` is the name
    of the folder in it that may lose what cannot be read. ``rewrite`` gives a link's new text."""

    def __init__(
        self,
        source: Path,
        target: Path,
        listing: Path,
        *,
        loose: str = "cache",
        progress: Callable[[Progress], None] = lambda progress: None,
        stop: Callable[[], bool] = lambda: False,
        rewrite: Callable[[str], str] = lambda text: text,
    ) -> None:
        self.source, self.target = source, target
        self.left = Left()
        self._from, self._to = os.fsencode(source), os.fsencode(target)
        self._loose = os.fsencode(loose)
        self._listing = _Listing(listing)
        self._progress, self._stop, self._rewrite = progress, stop, rewrite
        self._files = self._bytes = 0
        self._said_at = 0.0
        self._round = 0
        self._linked: dict[tuple[int, int], bytes] = {}
        self.kept: list[str] = []
        self._top, self._target_top = _which(source), _which(target)

    def close(self) -> None:
        self._listing.close()

    # --- the rounds ------------------------------------------------------------------------

    def first_round(self) -> None:
        """Copy everything but the databases, while the source is worked in."""
        self._one_round(databases=False)

    def second_round(self, *, held: frozenset[bytes] = frozenset()) -> None:
        """Bring the copy up to date, the databases among it, once nothing works in the source.
        ``held``: databases the caller copies itself (the store, whose lock it holds)."""
        self._one_round(databases=True, held=held)
        for path, kind in self._listing.not_since(self._round):
            if kind != "beside":
                self._remove_copied(path, kind)
            self._listing.forget(path)

    def now_at(self, source: Path, target: Path) -> None:
        """The two folders have other names now, and are the same folders."""
        self.source, self.target = source, target
        self._from, self._to = os.fsencode(source), os.fsencode(target)

    def finish(self) -> None:
        """Give every folder its own mode, then flush the copy to its disk: after this, and not
        before, it may be relied on."""
        for path, seen in self._listing.of_kind("folder"):
            there = os.path.join(self._to, path)
            os.chmod(there, stat.S_IMODE(seen[3]))
            with contextlib.suppress(OSError):
                os.utime(there, ns=(seen[1], seen[1]))
        flush(self.target)

    def changed_since(
        self, *, first: str = "accounts", but: frozenset[bytes] = frozenset()
    ) -> list[bytes]:
        """What outside ``loose`` is newer in the source than it was when it was copied: changed
        or new. What is under ``first`` comes first. ``but``: databases that are not asked about.
        A database counts by its log too, where a write may be all there is of it."""
        changed = set()
        for path, info in self._walk_the_home(skip_loose=True):
            kind, was = self._kind(path, info), self._listing.get(path)
            if kind in (None, "folder") or (was is not None and was == (kind, _seen(info))):
                continue
            if kind == "beside":
                if path.endswith(b"-shm") or not info.st_size:
                    continue
                path = path[: path.rindex(b"-")]
            if path not in but:
                changed.add(path)
        ahead = os.fsencode(first) + b"/"
        return sorted(changed, key=lambda path: (not path.startswith(ahead), path))

    def bring_over(self, paths: list[bytes]) -> list[str]:
        """Copy those of ``paths`` again, each in one step, and only where the copy still has what
        the rounds put there: one that is in use by then may have changed too, and keeps its own
        (:attr:`kept`). What was brought over, by name."""
        brought = []
        for path in paths:
            info = self._look_at_one(path)
            if info is None or stat.S_ISDIR(info.st_mode):
                continue
            there = os.path.join(self._to, path)
            if _which(self.target) != self._target_top:  # else folders are made where a disk was
                raise CopyFailed("a disk is not connected any more")
            if not self._as_it_was_left(path, there):
                self.kept.append(os.fsdecode(path))
                continue
            os.makedirs(os.path.dirname(there), mode=0o700, exist_ok=True)
            made = there + b".rlx-new"
            with contextlib.suppress(FileNotFoundError):
                os.unlink(made)
            here = os.path.join(self._from, path)
            if stat.S_ISLNK(info.st_mode):
                text = self._rewrite(os.fsdecode(os.readlink(here)))
                os.symlink(text, os.fsdecode(made))
            elif self._kind(path, info) == "database":
                copy_database(Path(os.fsdecode(here)), Path(os.fsdecode(made)))
                os.chmod(made, stat.S_IMODE(info.st_mode))
                for ending in BESIDE_A_DATABASE:
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(there + ending)
            else:
                copy_bytes(here, made, info)
                os.chmod(made, stat.S_IMODE(info.st_mode))
                os.utime(made, ns=(info.st_atime_ns, info.st_mtime_ns))
            os.replace(made, there)
            brought.append(os.fsdecode(path))
        return brought

    def _as_it_was_left(self, path: bytes, there: bytes) -> bool:
        """Whether the copy's own ``path`` is what the rounds made it: nothing, for one they did
        not have."""
        was = self._listing.get(path)
        try:
            now = os.lstat(there)
        except FileNotFoundError:
            return was is None
        if was is None:
            return False
        if was[0] != "file":
            return self._listing.made(path) == _as_made(there)
        whole_seconds = was[1][1] - was[1][1] % 1_000_000_000  # HFS+ keeps no more
        return now.st_size == was[1][0] and now.st_mtime_ns in (was[1][1], whole_seconds)

    # --- one pass --------------------------------------------------------------------------

    def _one_round(self, *, databases: bool, held: frozenset[bytes] = frozenset()) -> None:
        self._round += 1
        self._linked.clear()
        self.left.pipes.clear()  # those of an agent are gone once it is paused
        self._listing.begin()
        since = 0
        try:
            for path, info in self._walk_the_home():
                if self._stop():
                    raise CopyStopped
                self._copy_one(path, info, databases=databases, held=held)
                since += 1
                if since >= 2000:
                    self._listing.commit()
                    self._listing.begin()
                    since = 0
                self._say_how_far()
        finally:
            self._listing.commit()
        self._both_are_there()
        self._say_how_far(now=True)

    def _both_are_there(self) -> None:
        """A disk that was pulled out looks like a folder with nothing in it: never taken for
        one from which everything was deleted."""
        try:
            top = os.stat(self._from)
            os.stat(self._to)
        except OSError as exc:
            raise CopyFailed("a disk is not connected any more") from exc
        if (top.st_dev, top.st_ino) != self._top:
            raise CopyFailed(f"{self._name_said(b'')} is another folder now")

    def _walk_the_home(self, *, skip_loose: bool = False) -> Iterator[tuple[bytes, os.stat_result]]:
        """Every path of the source but its top, a folder before what is in it."""
        waiting = [b""]
        while waiting:
            folder = waiting.pop()
            try:
                names = sorted(os.listdir(os.path.join(self._from, folder)))
            except FileNotFoundError:
                continue
            except OSError as exc:
                self._cannot(folder, exc)
                continue
            inside = []
            for name in names:
                path = os.path.join(folder, name) if folder else name
                if skip_loose and path == self._loose:
                    continue
                info = self._look_at_one(path)
                if info is None:
                    continue
                yield path, info
                if stat.S_ISDIR(info.st_mode):
                    inside.append(path)
            waiting.extend(reversed(inside))

    def _look_at_one(self, path: bytes) -> os.stat_result | None:
        try:
            return os.lstat(os.path.join(self._from, path))
        except (FileNotFoundError, NotADirectoryError):
            return None

    def _copy_one(
        self, path: bytes, info: os.stat_result, *, databases: bool, held: frozenset[bytes]
    ) -> None:
        seen, kind = _seen(info), self._kind(path, info)
        if kind is None:
            if stat.S_ISFIFO(info.st_mode):
                self.left.pipes.append(os.fsdecode(path))
            return
        was = self._listing.get(path)
        waits = kind == "beside" or (kind == "database" and (not databases or path in held))
        if waits:
            if was is not None and was[0] != kind:
                self._remove_copied(path, was[0])
            self._listing.put(path, kind, seen, self._round)
            return
        if was is not None and was == (kind, seen) and kind != "database":
            self._listing.still(path, self._round)
            if kind == "file" and info.st_nlink > 1:
                self._linked.setdefault((info.st_dev, info.st_ino), path)
            return
        if was is not None and was[0] == kind == "folder":
            self._listing.put(path, kind, seen, self._round)
            return
        if was is not None:
            self._remove_copied(path, was[0])
        there = os.path.join(self._to, path)
        try:
            if kind == "folder":
                os.mkdir(there, 0o700)
            elif kind == "link":
                text = os.fsdecode(os.readlink(os.path.join(self._from, path)))
                os.symlink(self._rewrite(text), os.fsdecode(there))
                self._listing.put_made(path, _as_made(there))
            elif kind == "database":
                self._database(path, info)
                seen = _seen(self._look_at_one(path) or info)
            else:
                self._file(path, info)
        except FileNotFoundError as exc:
            self._both_are_there()
            if os.path.lexists(os.path.join(self._from, path)):
                self._cannot(path, exc)
            self._remove_copied(path, kind)  # gone while it was copied
            return
        except OSError as exc:
            if exc.errno == errno.EEXIST:
                raise CopyFailed(
                    f"two names in {self._name_said(path)} are one name on that disk"
                ) from exc
            self._cannot(path, exc)
            self._remove_copied(path, kind)
            return
        self._listing.put(path, kind, seen, self._round)

    def _kind(self, path: bytes, info: os.stat_result) -> str | None:
        mode = info.st_mode
        if stat.S_ISDIR(mode):
            return "folder"
        if stat.S_ISLNK(mode):
            return "link"
        if not stat.S_ISREG(mode):
            return None
        if self._in_loose(path):
            return "file"
        for ending in BESIDE_A_DATABASE:
            if path.endswith(ending) and self._is_database(path[: -len(ending)]):
                return "beside"
        return "database" if self._is_database(path) else "file"

    def _is_database(self, path: bytes) -> bool:
        try:
            with open(os.path.join(self._from, path), "rb") as file:
                return file.read(len(MAGIC)) == MAGIC
        except OSError:
            return False

    def _in_loose(self, path: bytes) -> bool:
        return path == self._loose or path.startswith(self._loose + b"/")

    def _cannot(self, path: bytes, exc: OSError) -> None:
        """What could not be copied: left and counted under ``loose``, where it can be made again
        or nobody can read it; the end of the copy anywhere else, and for a disk that is full or
        gone."""
        its_own = exc.errno in (errno.EACCES, errno.EPERM, errno.EILSEQ, errno.ENAMETOOLONG)
        if its_own and self._in_loose(path):
            self.left.add(path)
            return
        if exc.errno == errno.ENOSPC:
            raise CopyFailed("the disk is full") from exc
        raise CopyFailed(
            f"{self._name_said(path)} could not be copied ({exc.strerror or exc})"
        ) from exc

    def _name_said(self, path: bytes) -> str:
        return shown(Path(os.fsdecode(os.path.join(self._from, path))))

    # --- one thing -------------------------------------------------------------------------

    def _file(self, path: bytes, info: os.stat_result) -> None:
        there = os.path.join(self._to, path)
        if info.st_nlink > 1:
            same = self._linked.get((info.st_dev, info.st_ino))
            if same is not None:
                with contextlib.suppress(OSError):  # a copy of its own, where it cannot be
                    os.link(os.path.join(self._to, same), there)
                    return
            self._linked[info.st_dev, info.st_ino] = path
        here = os.path.join(self._from, path)
        copy_bytes(here, there, info, stop=self._stop, copied=self._add)
        if not self._in_loose(path) and not same_bytes(here, there):
            now = self._look_at_one(path)
            if now is not None and _seen(now) == _seen(info):
                raise CopyFailed(f"{self._name_said(path)} is not the same on that disk")
        os.chmod(there, stat.S_IMODE(info.st_mode))
        os.utime(there, ns=(info.st_atime_ns, info.st_mtime_ns))
        self._files += 1

    def _database(self, path: bytes, info: os.stat_result) -> None:
        here, there = (os.path.join(root, path) for root in (self._from, self._to))
        try:
            copy_database(Path(os.fsdecode(here)), Path(os.fsdecode(there)))
        except sqlite3.Error:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(there)
            for ending in (b"", b"-wal", b"-journal"):  # as it is, whatever it is
                with contextlib.suppress(FileNotFoundError):
                    beside = os.stat(here + ending)
                    copy_bytes(here + ending, there + ending, beside, stop=self._stop)
                    os.chmod(there + ending, stat.S_IMODE(beside.st_mode))
        os.chmod(there, stat.S_IMODE(info.st_mode))
        self._listing.put_made(path, _as_made(there))
        self._files += 1
        self._bytes += info.st_size

    def _remove_copied(self, path: bytes, kind: str) -> None:
        """Nothing at ``path`` in the copy, where a ``kind`` was put: a database with its log."""
        there = os.path.join(self._to, path)
        for ending in (b"", *(BESIDE_A_DATABASE if kind == "database" else ())):
            with contextlib.suppress(FileNotFoundError, NotADirectoryError):
                if os.path.isdir(there + ending) and not os.path.islink(there + ending):
                    shutil.rmtree(there + ending)
                else:
                    os.unlink(there + ending)

    # --- saying how far it is --------------------------------------------------------------

    def _add(self, count: int) -> None:
        self._bytes += count
        self._say_how_far()

    def _say_how_far(self, *, now: bool = False) -> None:
        at = time.monotonic()
        if now or at - self._said_at >= SAID_EVERY:
            self._said_at = at
            self._progress(Progress(self._files, self._bytes))


# --- bytes, databases, disks ---------------------------------------------------------------------


def copy_bytes(
    here: bytes,
    there: bytes,
    info: os.stat_result,
    *,
    stop: Callable[[], bool] = lambda: False,
    copied: Callable[[int], None] = lambda count: None,
) -> None:
    """The content of ``here`` in a new file ``there``. Empty stretches of a file that has any are
    left empty, so that it takes no more room than it did."""
    hollow = disks.room_taken(info) < info.st_size
    source = os.open(here, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        target = os.open(there, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            length = 0
            while chunk := os.read(source, CHUNK):
                length += len(chunk)
                if hollow and chunk.count(0) == len(chunk):
                    os.lseek(target, len(chunk), os.SEEK_CUR)
                else:
                    view = memoryview(chunk)
                    while view:
                        view = view[os.write(target, view) :]
                copied(len(chunk))
                if stop():
                    raise CopyStopped
            if hollow:
                os.ftruncate(target, length)
        finally:
            os.close(target)
    finally:
        os.close(source)


def same_bytes(one: bytes, other: bytes) -> bool:
    with open(one, "rb") as first, open(other, "rb") as second:
        while True:
            a, b = first.read(COMPARED_CHUNK), second.read(COMPARED_CHUNK)
            if a != b:
                return False
            if not a:
                return True


LOCKED_SECONDS = 60.0
"""How long a database that somebody writes to is waited for."""


def copy_database(here: Path, there: Path) -> None:
    """The database ``here`` in a new file ``there`` by SQLite's own backup, and the copy checked.
    Raises ``sqlite3.Error`` for one SQLite cannot read, that stays locked, or whose copy is not
    whole.

    Opened to be read only: opened otherwise, SQLite deletes the log beside a file it does not
    know, and that log may be all there is of what a program wrote last. And by a connection of
    its own also where the caller holds the write lock: SQLite reads no backup through the one
    that holds it."""
    waits_until = time.monotonic() + LOCKED_SECONDS

    def told(status: int, _left: int, _all: int) -> None:
        # Python tries a locked one again for ever.
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and (
            time.monotonic() > waits_until
        ):
            raise sqlite3.OperationalError("it stays locked by another program")

    source = sqlite3.connect(f"{here.absolute().as_uri()}?mode=ro", uri=True, timeout=10.0)
    try:
        target = sqlite3.connect(there)
        try:
            source.backup(target, progress=told)
            found = target.execute("PRAGMA quick_check(1)").fetchone()
            if found is None or found[0] != "ok":
                raise sqlite3.DatabaseError(f"the copy is not whole: {found}")
        finally:
            target.close()
    finally:
        source.close()


def flush(folder: Path) -> None:
    """Everything written to the disk ``folder`` is on, on the disk itself, past its own cache."""
    if sys.platform == "darwin":
        whole, wait = 0x01, 0x02
        with contextlib.suppress(AttributeError, OSError):
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.sync_volume_np(os.fsencode(folder), whole | wait) == 0:
                return
    elif sys.platform == "linux":
        with contextlib.suppress(AttributeError, OSError):
            libc = ctypes.CDLL(None, use_errno=True)
            fd = os.open(folder, os.O_RDONLY)
            try:
                if libc.syncfs(fd) == 0:
                    return
            finally:
                os.close(fd)
    if sys.platform != "win32":
        os.sync()


@dataclass(frozen=True)
class Speed:
    """What a folder's disk took just now."""

    bytes_a_second: float
    files_a_second: float

    def seconds_for(self, size: int, files: int) -> float:
        return size / self.bytes_a_second + files / self.files_a_second


def speed_of(folder: Path, *, size: int = 64 << 20, files: int = 200) -> Speed:
    """Write a little in ``folder`` and take it away again, to say how long a copy may take."""
    import tempfile

    block = os.urandom(1 << 20)
    with tempfile.TemporaryDirectory(prefix=".rlx-speed-", dir=folder) as made:
        at = time.monotonic()
        with open(os.path.join(made, "one"), "wb") as file:
            for _ in range(size >> 20):
                file.write(block)
            file.flush()
            os.fsync(file.fileno())
        wrote = max(time.monotonic() - at, 1e-3)
        small = os.fsencode(os.path.join(made, "small"))
        with open(small, "wb") as file:
            file.write(block[:4096])
        info = os.stat(small)
        at = time.monotonic()
        for number in range(files):  # with all that a file of the copy takes
            there = small + str(number).encode()
            copy_bytes(small, there, info)
            os.lstat(there)
            os.chmod(there, 0o600)
            os.utime(there, ns=(info.st_atime_ns, info.st_mtime_ns))
        made_files = max(time.monotonic() - at, 1e-3)
    return Speed(size / wrote, files / made_files)
