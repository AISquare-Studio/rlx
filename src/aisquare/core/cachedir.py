"""Directories the Cache Directory Tagging spec marks regenerable, and what they hold on disk.

A directory holding a ``CACHEDIR.TAG`` file that starts with the spec's signature is a cache
by its own word (https://bford.info/cachedir/): its contents can be made again, so deleting it
loses no work. Cargo's ``target/``, uv's caches and virtualenvs, pytest's ``.pytest_cache``,
ruff's and Go's caches write one. ``rlx tidy`` (``services.tidy``) and ``fleet reap``'s
judgement of an ended agent's tree (``services.fleet._why_kept``) read it here, by the tag and
never by a directory's name, so no language's build output is special.

Every walk here is ``lstat``-based and follows no symlink, so a link out of a tree is never
read through, and a tagged directory is not descended into: its contents are the cache's. A
Windows junction is a link here too (``paths.is_folder_of_its_own``, JF2): its ``lstat`` and
its listing say it is a directory, so the walks went where it leads, judged what lies there,
and walked a cycle of junctions (two workspace packages linked to each other) without end.

**A tag never authorises a root, nor anything holding a git checkout** (review of #58, C2): a
``CACHEDIR.TAG`` at the root of what is judged (a tree, a checkout, a scratchpad, a session)
counts for nothing, since ``CARGO_TARGET_DIR``, ``UV_CACHE_DIR`` or ``pytest -o cache_dir=.``
can put one there over real work; and a tagged directory with a ``.git`` anywhere under it is
no cache. Git judges those, never the tag.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import stat
import sys
import time
from collections.abc import Callable, Collection, Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from aisquare.core import paths

TAG = "CACHEDIR.TAG"
SIGNATURE = b"Signature: 8a477f597d28d172789f06886806bc55"
"""What a ``CACHEDIR.TAG`` starts with, by the spec; a file without it tags nothing."""
ENVIRONMENT_MARKER = "pyvenv.cfg"
"""PEP 405's file at a virtual environment's root. uv tags the environments it makes, but a
live agent runs its commands from one: the one standard-marker exception ``rlx tidy`` makes,
for a live coder's tree only (``services.tidy``)."""


def _is_dir(path: Path) -> bool:
    try:
        return paths.is_folder_of_its_own(os.lstat(path))
    except OSError:
        return False


def is_cache_dir(path: Path) -> bool:
    """Whether ``path`` is a directory (not a link to one) tagged by the spec."""
    if not _is_dir(path):
        return False
    tag = path / TAG
    try:
        if not stat.S_ISREG(os.lstat(tag).st_mode):
            return False
        with tag.open("rb") as handle:
            return handle.read(len(SIGNATURE)) == SIGNATURE
    except OSError:
        return False


def is_environment(path: Path) -> bool:
    """Whether ``path`` is a virtual environment: PEP 405's ``pyvenv.cfg`` at its root."""
    try:
        return stat.S_ISREG(os.lstat(path / ENVIRONMENT_MARKER).st_mode)
    except OSError:
        return False


def _is_bare_repository(path: Path) -> bool:
    """A bare repository's own shape: ``HEAD``, ``objects`` and ``refs`` at its root, any of them
    a link too (a ``HEAD`` linked elsewhere is still a repository's, review of #58)."""
    return (
        os.path.lexists(path / "HEAD")
        and os.path.lexists(path / "objects")
        and os.path.lexists(path / "refs")
    )


def _device(path: Path | str) -> int | None:
    """The filesystem ``path`` itself is on (``os.lstat``, never following a link), or ``None``
    when it cannot be read. Not ``DirEntry.stat``, whose ``st_dev`` is 0 on Windows (review of
    #58, M1: every folder read as a mount, and reap kept every tree)."""
    try:
        return os.lstat(path).st_dev
    except OSError:
        return None


def same_filesystem(path: Path, root: Path) -> bool:
    """Whether ``path`` is on ``root``'s filesystem, both readable: no rule crosses a mount
    (review of #58, M3), whether the mount is ``path`` itself or a folder between them."""
    device = _device(path)
    return device is not None and device == _device(root)


BUNDLE_SIGNATURES = (b"# v2 git bundle\n", b"# v3 git bundle\n")
"""A git bundle's first line (git's bundle format, v2 and v3): a repository in one file."""
_BUNDLE_HEAD = len(BUNDLE_SIGNATURES[0])
_READ_ONLY = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_BINARY", 0)
)


def is_bundle(path: Path | str) -> bool:
    """Whether ``path`` is a git bundle (manager #3697: a repository in one file): a regular
    file, no link followed, whose first line is a bundle's (:data:`BUNDLE_SIGNATURES`). Read
    without blocking (never a FIFO's reader), its first line alone."""
    return _bundle_or_unread(path) is True


def _bundle_or_unread(path: Path | str) -> bool | None:
    """``True`` for a bundle (:func:`is_bundle`), ``False`` for a file that is none or is gone,
    ``None`` for one that could not be read: what it holds is not known."""
    try:
        fd = os.open(path, _READ_ONLY)
    except FileNotFoundError:
        return False
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        head = os.read(fd, _BUNDLE_HEAD)
    except OSError:
        return None
    finally:
        os.close(fd)
    return head in BUNDLE_SIGNATURES


def _is_git(name: str) -> bool:
    """``.git`` as git finds it, whatever its case on a case-insensitive disk (``.GIT``)."""
    return name.lower() == ".git"


def _is_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


class OutOfTime(BaseException):
    """A walk went past the deadline :func:`walking_until` set (the Doctor's budgeted look at
    the disk, #60). A ``BaseException``, so no ``except Exception`` on the way swallows it: the
    look ends where it is, and what it had measured is a lower bound."""


_DEADLINE: ContextVar[float | None] = ContextVar("cachedir_walk_deadline", default=None)


@contextlib.contextmanager
def walking_until(deadline: float) -> Iterator[None]:
    """Every walk in this module (and ``rlx tidy``'s, which ask :func:`in_time`) raises
    :class:`OutOfTime` once ``time.monotonic()`` passes ``deadline``, in this thread alone: a
    context variable, which no other thread (the watcher's pass) shares."""
    token = _DEADLINE.set(deadline)
    try:
        yield
    finally:
        _DEADLINE.reset(token)


def in_time() -> None:
    """:class:`OutOfTime` past the deadline :func:`walking_until` set, if any: asked once per
    folder a walk lists."""
    deadline = _DEADLINE.get()
    if deadline is not None and time.monotonic() >= deadline:
        raise OutOfTime


class ReadBefore:
    """The folders whose files :func:`holds_repository` has opened and found to be no bundles,
    so that a walk made again and again opens only what is new (WT1). Whether a file is a git
    bundle, whatever its name, is in its first line alone, so each hourly pass of Tidy's opened
    every file under every folder it judged: ten times what sizing it cost.

    A folder is known by one digest of its files, each by its device, number, size and both its
    times. Any write to any of them, a new file and one that is gone change it, and the whole
    folder is read again. A folder with a file changed in the last :data:`SETTLED_S` is not
    kept: a second write could leave the same time on some file systems. In memory alone, of the
    process that walks, and only what the last two walks saw (:meth:`begin`), up to
    :data:`MOST` folders: one scratch folder alone can hold hundreds of thousands, and a folder
    that is not known is only read again."""

    SETTLED_S = 5.0
    MOST = 100_000

    def __init__(self) -> None:
        self._last: set[bytes] = set()
        self._now: set[bytes] = set()

    def begin(self) -> None:
        """A new walk of everything: what the one before last saw, and the last did not, goes."""
        self._last, self._now = self._now, set()

    def key(self, files: list[os.DirEntry[str]]) -> bytes | None:
        """The digest of a folder's regular ``files``; ``None`` where it says too little: one of
        them just written or unreadable, or a system whose listing has no file numbers."""
        settled = time.time() - self.SETTLED_S
        said = []
        for entry in files:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                return None
            if not info.st_ino or max(info.st_mtime, info.st_ctime) > settled:
                return None
            said.append(
                (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            )
        return hashlib.blake2b(repr(sorted(said)).encode("ascii"), digest_size=16).digest()

    def knows(self, key: bytes) -> bool:
        if key in self._now:
            return True
        if key not in self._last:
            return False
        self.add(key)
        return True

    def add(self, key: bytes) -> None:
        if len(self._now) < self.MOST:
            self._now.add(key)


_READ_BEFORE: ContextVar[ReadBefore | None] = ContextVar("read_before", default=None)


@contextlib.contextmanager
def remembering(files: ReadBefore) -> Iterator[None]:
    """Every :func:`holds_repository` in this thread asks ``files`` before it opens any."""
    token = _READ_BEFORE.set(files)
    try:
        yield
    finally:
        _READ_BEFORE.reset(token)


def _a_file_may_be_a_repository(files: list[os.DirEntry[str]]) -> bool:
    """Whether one of a folder's regular ``files`` is a bundle (manager #3697), or could not be
    read, as an unreadable folder is: taken to hold one (#3804)."""
    known = _READ_BEFORE.get() if files else None
    key = known.key(files) if known is not None else None  # before they are read
    if known is not None and key is not None and known.knows(key):
        return False
    if any(_bundle_or_unread(entry.path) is not False for entry in files):
        return True
    if known is not None and key is not None:
        known.add(key)
    return False


def bundles_in(files: list[os.DirEntry[str]]) -> list[str]:
    """Which of a folder's regular ``files`` are git bundles (:func:`is_bundle`), by path; none
    is opened again under :func:`remembering`, where none was one."""
    known = _READ_BEFORE.get() if files else None
    key = known.key(files) if known is not None else None
    if known is not None and key is not None and known.knows(key):
        return []
    read = {entry.path: _bundle_or_unread(entry.path) for entry in files}
    if known is not None and key is not None and all(said is False for said in read.values()):
        known.add(key)
    return [path for path, said in read.items() if said]


def holds_repository(
    path: Path,
    *,
    below_only: bool = False,
    names_none: Callable[[Path], bool] | None = None,
    marks: Collection[str] = (),
) -> bool:
    """Whether a git repository of any kind is at or anywhere under ``path``: a ``.git`` (a
    clone's directory, a worktree's or a submodule's file, ``.GIT`` on a case-insensitive disk),
    a bare repository or a bundle (:func:`is_bundle`), ignored by git or not, links not
    followed (review of #58, C-a).
    ``below_only``: ``path``'s own ``.git`` (a checkout's) is neither counted nor walked into, a
    repository inside it counts. A folder or a file that cannot be read (#3804), or a folder
    on another filesystem (a mount: no rule crosses one, M3), is taken to hold one: kept.
    ``names_none``: asked of each ``.git``, by its path; one it says yes of is a file like any
    other, and the walk goes on past it. ``marks``: names that mark a repository as ``.git``
    does, of other systems. Only ``rlx tidy``'s rule for a session's whole folder passes either:
    for everyone else any ``.git`` is a repository's, and nothing else."""
    device = _device(path)
    if device is None:
        return True
    if not below_only and _is_bare_repository(path):
        return True
    pending: list[tuple[Path, bool]] = [(path, True)]
    while pending:
        here, top = pending.pop()
        in_time()
        try:
            with os.scandir(here) as listing:
                entries = list(listing)
        except OSError:
            return True
        files: list[os.DirEntry[str]] = []
        if marks and any(entry.name in marks for entry in entries):
            return True
        for entry in entries:
            if _is_git(entry.name):
                if top and below_only:
                    continue  # the checkout's own repository: never walked into, nor counted
                if names_none is None or not names_none(Path(entry.path)):
                    return True
            if not paths.lists_a_folder_of_its_own(entry):
                if entry.is_file(follow_symlinks=False):
                    files.append(entry)
                continue
            inner = Path(entry.path)
            if _device(inner) != device:
                return True  # a mount, or unreadable: not ours to walk, so taken to hold one
            if _is_bare_repository(inner):
                return True
            pending.append((inner, False))
        if _a_file_may_be_a_repository(files):
            return True
    return False


def newest_mtime(path: Path, *, until: float | None = None) -> float | None:
    """The newest modification time of ``path`` and everything under it, links not followed;
    ``None`` at a mount (never crossed, M3), or where something cannot be read: a caller then
    takes it to be recent. With ``until`` the walk ends at the first thing newer than that, and
    gives its time. It counts nothing: one that gave up after 200,000 entries called the largest
    folders recent for good, and ``lstat`` alone goes through a million in about ten seconds."""
    device = _device(path)
    try:
        newest = os.lstat(path).st_mtime
    except OSError:
        return None
    if until is not None and newest > until:
        return newest
    pending = [path]
    while pending:
        here = pending.pop()
        in_time()
        try:
            with os.scandir(here) as listing:
                entries = list(listing)
        except OSError:
            return None
        for entry in entries:
            try:
                info = os.lstat(entry.path)
            except OSError:
                return None
            if until is not None and info.st_mtime > until:
                return info.st_mtime
            newest = max(newest, info.st_mtime)
            if paths.is_folder_of_its_own(info):
                if _device(entry.path) != device:
                    return None  # a mount: what is on it is not ours to date (M3)
                pending.append(Path(entry.path))
    return newest


def holds_environment(path: Path) -> bool:
    """Whether a virtual environment (PEP 405's ``pyvenv.cfg``) is at or anywhere under
    ``path``, links not followed."""
    pending = [path]
    while pending:
        here = pending.pop()
        if is_environment(here):
            return True
        pending.extend(_subdirectories(here))
    return False


def _entries(path: Path) -> Iterator[os.DirEntry[str]]:
    in_time()
    try:
        with os.scandir(path) as listing:
            yield from listing
    except OSError:
        return


def is_cache(path: Path) -> bool:
    """Whether ``path`` is a removable cache: tagged by the spec, holding no repository of any
    kind and crossing no mount (:func:`holds_repository`)."""
    return is_cache_dir(path) and not holds_repository(path)


def cache_dirs(root: Path, *, skip: Callable[[Path], bool] | None = None) -> list[Path]:
    """Every cache STRICTLY under ``root`` (:func:`is_cache`; never ``root`` itself, whose tag
    authorises nothing), outermost only, links not followed, never inside a nested checkout (a
    directory holding a ``.git``) nor inside a directory ``skip`` says to pass over."""
    device = _device(root)
    found: list[Path] = []
    pending = [entry for entry in _subdirectories(root)]
    while pending:
        here = pending.pop()
        if device is None or _device(here) != device:
            continue  # a mount: no rule crosses one (review of #58, M3)
        if skip is not None and skip(here):
            continue
        if is_cache_dir(here):
            if not holds_repository(here):
                found.append(here)
            continue
        if _there(here / ".git") or _is_bare_repository(here):
            continue  # a repository: git judges it, never a tag
        pending.extend(_subdirectories(here))
    return sorted(found)


def _subdirectories(path: Path) -> list[Path]:
    return [Path(entry.path) for entry in _entries(path) if paths.lists_a_folder_of_its_own(entry)]


def _there(path: Path) -> bool:
    try:
        os.lstat(path)
    except OSError:
        return False
    return True


def only_caches(root: Path) -> bool:
    """Whether everything under ``root`` (an untracked entry of a tree, never the tree itself)
    lies inside caches (:func:`is_cache`): no file, link, ``.git`` or anything else outside one.
    An empty directory holds nothing; one that cannot be read is taken to hold something, the
    side that keeps it."""
    if is_cache_dir(root):
        return not holds_repository(root)
    if not _is_dir(root):
        return False
    try:
        with os.scandir(root) as listing:
            entries = list(listing)
    except OSError:
        return False
    device = _device(root)
    return all(
        entry.is_dir(follow_symlinks=False)
        and _device(entry.path) == device  # a mount holds what tidy will not judge (M3)
        and only_caches(Path(entry.path))
        for entry in entries
    )


class Pace:
    """Rests in a long delete: called after each folder that goes, it sleeps for
    :data:`REST_S` once :data:`WORK_S` of work has passed since the last rest. macOS's
    file-event service spends nearly as long on a deleted file as the delete itself does, and
    every program that watches files waits behind it: for minutes, where a scratch folder holds
    more than a million. A delete shorter than :data:`WORK_S` never rests."""

    WORK_S = 0.2
    REST_S = 0.2
    LEVELS = 12
    """How many folders deep a delete stops to rest; what lies deeper goes with its folder. Each
    level holds one file open while the ones under it go, as ``shutil.rmtree`` does too."""

    def __init__(self) -> None:
        self._since = time.monotonic()

    def __call__(self) -> None:
        if time.monotonic() - self._since >= self.WORK_S:
            time.sleep(self.REST_S)
            self._since = time.monotonic()


def remove_dir(
    path: Path | str, *, dir_fd: int | None = None, pace: Pace | None = None, _level: int = 0
) -> None:
    """Delete the directory ``path`` and all it holds, following no link (``shutil.rmtree``
    unlinks a link it meets, and refuses one given as ``path``). With ``dir_fd``, ``path`` is a
    name in that folder, opened and checked by the caller (``rlx tidy``'s pinned delete). What
    refuses (a read-only folder) is made writable, inside ``path`` alone and never through a
    link, and a second pass removes it; what still refuses is raised then.

    A cache's own :data:`TAG` goes last (:func:`_all_but_the_tag`, #59): a delete ended
    mid-way, its process killed, leaves a cache still tagged, which the next tidy or reap
    frees, never an untagged rest that no rule judges again and that keeps its tree.

    With ``pace`` the folders in it go one by one the same way, and it may rest after each."""
    _all_but_the_tag(path, dir_fd, pace if _level < Pace.LEVELS else None, _level)
    top = None if dir_fd is not None else os.path.realpath(path)

    def loosen(_function: Callable[..., object], name: str, _exc: BaseException | object) -> None:
        """Never makes the failed call again: rmtree's ``os.open`` takes flags this hook does
        not have (review of #58, a TypeError that aborted tidy and reap)."""
        for target in (name, os.path.dirname(name)):
            if not target:
                continue
            try:
                if dir_fd is not None:
                    info = os.lstat(target, dir_fd=dir_fd)
                    if stat.S_ISLNK(info.st_mode):
                        continue
                    os.chmod(target, _writable(info), dir_fd=dir_fd)
                    continue
                real = os.path.realpath(target)
                if os.path.islink(target) or os.path.commonpath([real, str(top)]) != top:
                    continue
                os.chmod(target, _writable(os.lstat(target)))
            except (OSError, NotImplementedError):
                continue

    def gone() -> bool:
        try:
            os.lstat(path, dir_fd=dir_fd) if dir_fd is not None else os.lstat(path)
        except OSError:
            return True
        return False

    kwargs: dict[str, Any] = {} if dir_fd is None else {"dir_fd": dir_fd}
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=loosen, **kwargs)
    else:  # pragma: no cover - 3.11 names the hook onerror
        shutil.rmtree(path, onerror=loosen, **kwargs)
    if not gone():
        shutil.rmtree(path, **kwargs)  # what still refuses is raised now
    if pace is not None:
        pace()


def _all_but_the_tag(
    path: Path | str, dir_fd: int | None, pace: Pace | None = None, level: int = 0
) -> None:
    """Everything in the folder ``path`` but its own :data:`TAG`, when it holds one (or there is
    a ``pace`` to keep), deleted first, as :func:`remove_dir` deletes (no link followed: the
    folder is opened without following one, and must be the one looked at). What refuses here
    (a read-only folder) is left to ``remove_dir``'s rmtree, which loosens it, the order then
    its own. Only where rmtree deletes by descriptor (not on Windows, where tidy deletes nothing
    and reap frees no cache)."""
    if not shutil.rmtree.avoids_symlink_attacks:  # pragma: no cover - not on POSIX
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        looked = os.lstat(path, dir_fd=dir_fd)
        if not stat.S_ISDIR(looked.st_mode):
            return
        inner = os.open(path, flags, dir_fd=dir_fd)
    except OSError:
        return
    try:
        if not os.path.samestat(looked, os.fstat(inner)):
            return  # moved since it was looked at: rmtree's own check judges it
        with os.scandir(inner) as listing:
            entries = [(entry.name, entry.is_dir(follow_symlinks=False)) for entry in listing]
        if pace is None and TAG not in {name for name, _ in entries}:
            return
        for name, is_dir in entries:
            if name == TAG:
                continue
            if is_dir:
                remove_dir(name, dir_fd=inner, pace=pace, _level=level + 1)
            else:
                os.unlink(name, dir_fd=inner)
    except OSError:
        return
    finally:
        os.close(inner)


def _writable(info: os.stat_result) -> int:
    return stat.S_IRWXU if stat.S_ISDIR(info.st_mode) else stat.S_IRUSR | stat.S_IWUSR


def remove_within(path: Path, root: Path, *, allows: Callable[[Path], bool] | None = None) -> None:
    """Delete the cache ``path``, refusing (``ValueError``) a link, ``root`` itself, a path that
    holds a repository or crosses a mount, one whose real place is not strictly inside
    ``root``'s (a tree reached through a link deletes nothing outside it), and one ``allows``
    (a caller's own roots: ``rlx tidy``'s) refuses (review of #58)."""
    info = os.lstat(path)
    if paths.is_link_or_junction(info):
        raise ValueError(f"{path} is a link")
    if allows is not None and not allows(path):
        raise ValueError(f"{path} is outside the folders the caller may delete in")
    parent, top = os.path.realpath(path.parent), os.path.realpath(root)
    here = os.path.join(parent, path.name)
    if here == top or os.path.commonpath([here, top]) != top:
        raise ValueError(f"{path} is not inside {root}")
    if not same_filesystem(path, root):
        raise ValueError(f"{path} is on another filesystem than {root}")
    if holds_repository(path):
        raise ValueError(f"{path} holds a repository, or crosses a mount")
    remove_dir(path)


def allocated_bytes(root: Path) -> int:
    """What ``root`` takes on disk: each file, link and directory under it once, by inode, as
    the blocks it holds (its size where the system says no blocks, as Windows does). Links are
    counted as links, never followed; a mount is not walked (it is not this disk's, M3); what
    cannot be read counts nothing. Only a file with more than one name can turn up twice, so
    only those are remembered: a walk of millions of files kept each one's number, and the
    watcher held 160 MB more while Tidy counted (WT1). Folders have several on
    macOS and most of Linux, so they are remembered too: there are far fewer of them. Windows'
    listing has neither a file's number nor how many names it has, so there each name counts, as
    it always did: to tell would take a look at every file by itself."""
    seen: set[tuple[int, int]] = set()

    def counted(info: os.stat_result) -> int:
        if info.st_nlink != 1 and info.st_ino:  # both are 0 in Windows' listing
            key = (info.st_dev, info.st_ino)
            if key in seen:
                return 0
            seen.add(key)
        blocks = getattr(info, "st_blocks", None)
        return blocks * 512 if blocks is not None else info.st_size

    try:
        top = os.lstat(root)
    except OSError:
        return 0
    total = counted(top)
    if not paths.is_folder_of_its_own(top):
        return total
    pending = [root]
    while pending:
        here = pending.pop()
        for entry in _entries(here):
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            total += counted(info)
            if paths.is_folder_of_its_own(info) and _device(entry.path) == top.st_dev:
                pending.append(Path(entry.path))
    return total
