"""The copy of rlx's plugin that a launch loads, kept in its account's folder.

opencode follows a plugin's files while it runs and loads it again when one changes (2.7.0,
``plugin/src/source.bun.ts``). In rlx's own install an update would change them under every agent
at work. So a launch loads ``rlx-plugin/<hash of the files>``, which no other version writes to.

A launch holds a lock on its copy, beside the others that use it. The lock goes on over ``exec``
and ends with its opencode, however that ends. The account's policies allow the copies that are
held and are as an rlx wrote them, each by its path, and nothing else in the folder
(:func:`allowed`): a launch of another rlx leaves the others theirs, and what somebody puts there
is no plugin. What nobody holds is removed, and a copy is put right at each launch.

All of it is done under one lock of the account's (:func:`changing`), the policies' writing too.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from pathlib import Path

from aisquare.core import locking
from aisquare.core.atomic import write_replacing

PLUGIN = Path(__file__).with_name("opencode_plugin")
FOLDER = "rlx-plugin"
_LOCK = "lock"
_WAIT_S = 20.0
_held: dict[Path, int] = {}
"""The copies this process holds, each by its open folder."""


def place(home: Path) -> Path:
    """Where this rlx's copy is on the account at ``home``, made or not."""
    return _folder(home) / _named(_files())


def _folder(home: Path) -> Path:
    """By the one name every launch has for it: opencode follows no link in a policy's path."""
    return Path(os.path.realpath(home)) / FOLDER


@contextmanager
def changing(home: Path) -> Iterator[Path]:
    """The folder of the copies of the account at ``home``, the user's alone, while no other rlx
    changes what is there. ``ValueError`` where that cannot be."""
    folder = _folder(home)
    lock: int | None = None
    try:
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        if folder.is_symlink():
            folder.unlink()
        folder.mkdir(mode=0o700, exist_ok=True)
        folder.chmod(0o700)
        lock = locking.open_lock_file(folder / _LOCK, mode=0o600)
        locking.acquire(lock, wait_s=_WAIT_S)
    except OSError as exc:
        if lock is not None:
            os.close(lock)
        raise _refused(folder, exc) from exc
    try:
        yield folder
    finally:
        os.close(lock)


def hold(home: Path) -> Path:
    """This rlx's copy on the account at ``home``, there and as it should be, and held for as long
    as this process runs, or the opencode it becomes. ``ValueError`` where it cannot be."""
    with changing(home) as folder:
        try:
            files = _files()
            at = folder / _named(files)
            _write(at, files)
            _keep(at)
        except OSError as exc:
            raise _refused(folder, exc) from exc
    return at


def _refused(folder: Path, exc: OSError) -> ValueError:
    why = exc.strerror or str(exc)
    return ValueError(f"rlx's plugin for opencode cannot be kept in {folder} ({why})")


def allowed(folder: Path, before: Collection[str]) -> list[Path]:
    """The copies in ``folder`` that the policies are to allow: those a launch holds, as an rlx
    wrote them. One that cannot be read is allowed where it was ``before``, by its path. Anything
    nobody holds is removed. Asked under :func:`changing`, as a launch makes its copy and holds it
    there."""
    found = []
    for each in sorted(folder.iterdir()):
        if each.name == _LOCK:
            continue
        if not _in_use(each):
            _remove(each)
        elif (as_written := _as_written(each)) or (as_written is None and str(each) in before):
            found.append(each)
    return found


def _as_written(copy: Path) -> bool | None:
    """Whether ``copy`` holds what its name says; ``None`` where that cannot be read."""
    files = {}
    try:
        for each in copy.iterdir():
            if each.name == ".DS_Store":  # the Finder's
                continue
            if each.is_symlink() or not each.is_file():
                return False
            files[each.name] = each.read_bytes()
    except OSError:
        return None
    return _named(files) == copy.name


def _files() -> dict[str, bytes]:
    return {each.name: each.read_bytes() for each in sorted(PLUGIN.glob("*.js"))}


def _named(files: dict[str, bytes]) -> str:
    return hashlib.sha256(repr(sorted(files.items())).encode()).hexdigest()[:16]


def _write(at: Path, files: dict[str, bytes]) -> None:
    """``at`` with ``files`` in it, plain ones, and nothing else. Each is replaced whole, so that
    an opencode that runs it never reads half of one."""
    if at.is_symlink() or not at.is_dir():
        _remove(at)
    at.mkdir(mode=0o700, exist_ok=True)
    for each in at.iterdir():
        if each.name not in files or each.is_symlink() or not each.is_file():
            _remove(each)
    for name, body in files.items():
        file = at / name
        if not file.exists() or file.read_bytes() != body:
            write_replacing(file, body, durable=False, owner_only=True)


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


def _keep(at: Path) -> None:
    if sys.platform == "win32" or at in _held:  # no folder can be opened there: none is removed
        return
    copy = os.open(at, os.O_RDONLY)
    try:
        locking.acquire(copy, wait_s=0, shared=True)
        os.set_inheritable(copy, True)  # over `exec`; a child started beside it closes it
    except BaseException:
        os.close(copy)
        raise
    _held[at] = copy


def _in_use(copy: Path) -> bool:
    """Whether ``copy`` is a folder that a launch holds: yes, too, where that cannot be told."""
    if copy.is_symlink() or not copy.is_dir():
        return False
    try:
        found = os.open(copy, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return True
    try:
        locking.lock_exclusive(found)
    except OSError:
        return True
    finally:
        os.close(found)
    return False
