"""The mount points Codex's Linux sandbox makes in a checkout while one of its commands runs.

Codex keeps each path its sandbox profile holds read-only, even one the checkout does not
have, so that its commands cannot create it: aisquare's launch inputs at the top of every tree
a launch touches (``services.store_broker.launch_paths``). Up to 0.179.0, bwrap made the mount
point of each missing file on the disk it binds, the checkout's, as an empty file no one may
write (0444 under the umask), which a brokered call reads as no file
(``core.source_revision.mount_targets``). From 0.180.0 Codex makes it itself before bwrap
starts, so that concurrent sandboxes can share one (openai/codex #68890, "Keep shared Linux
sandbox mount points alive across concurrent runs"): an empty file its owner may write
(``O_CREAT | O_EXCL``, mode 0600), entered under a lock in its own registry and removed once
the last command using it has ended. A board call that command made through its broker read
those files as new ones, and ``brief evidence --report`` refused every report the sandbox
saved as changed since it ran (the Codex latest leg on 0.180.0, run 51236868045).

Only Codex's own record says such a file is its: the registry's entry for that very file,
keyed by the directory's and the file's device and inode, naming it and held by a live
process, every part of it this user's and no one else's to write (:func:`mount_point`). A
file a check, a person or another program put there has no such entry, and stays source.
"""

from __future__ import annotations

import os
import stat
import sys
from contextlib import suppress
from pathlib import Path

#: Codex's registry of the mount points its Linux sandbox made: one per effective user, under
#: the real ``/tmp`` whatever ``TMPDIR`` says (``synthetic_mount_registry_root`` in its
#: ``linux-sandbox`` crate, 0.180.0).
REGISTRY = "codex-bwrap-synthetic-mount-targets-{uid}"

#: What the marker of a live owner holds for a mount point Codex made, not one it found there.
MADE = b"synthetic\n"

#: More than any marker or name holds: a larger file is no marker of Codex's.
_MARKER_LIMIT = 4096


def _bwrap_host() -> bool:
    """Codex's bwrap sandbox runs on Linux only; asked at each call."""
    return sys.platform.startswith("linux")


def registry_root(uid: int) -> Path:
    """Where Codex keeps its registry for the effective user ``uid``."""
    return Path(os.path.realpath("/tmp")) / REGISTRY.format(uid=uid)


def mount_point(path: Path) -> bool:
    """Whether ``path`` is an empty file Codex's Linux sandbox made, as the mount point of a
    path its profile holds read-only, for a command of that sandbox still running.

    It is, when ``path`` is an empty regular file of this user's with one link, and the
    registry (:func:`registry_root`) holds an entry for this file
    (``object-<dev>-<inode>-<dev>-<inode>``, the directory's then the file's), whose ``name``
    is the file's, with the marker of a process still running in it, holding :data:`MADE`.
    The registry and the entry are directories no one but this user may write, and the name
    and the marker regular files of this user's, none of them followed through a link.
    ``False`` off Linux, and for anything that cannot be read."""
    geteuid = getattr(os, "geteuid", None)
    if not _bwrap_host() or geteuid is None:
        return False
    uid: int = geteuid()
    root = registry_root(uid)
    try:
        leaf = os.lstat(path)
        parent = os.stat(path.parent)
    except OSError:
        return False
    if not stat.S_ISREG(leaf.st_mode) or leaf.st_size != 0 or leaf.st_nlink != 1:
        return False
    if leaf.st_uid != uid:
        return False
    entry = root / f"object-{parent.st_dev}-{parent.st_ino}-{leaf.st_dev}-{leaf.st_ino}"
    if not (_registry_directory(root, uid) and _registry_directory(entry, uid)):
        return False
    if _read_own(entry / "name", uid) != os.fsencode(path.name):
        return False
    return any(_live_owner(entry, name, uid) for name in _marker_names(entry))


def _registry_directory(path: Path, uid: int) -> bool:
    """A directory, no link, this user's, that no one else may write."""
    try:
        status = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(status.st_mode) and status.st_uid == uid and not status.st_mode & 0o022


def _read_own(path: Path, uid: int) -> bytes | None:
    """A small regular file of this user's, opened without following a link and without
    waiting on a FIFO; ``None`` for anything else."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return None
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode) or status.st_uid != uid:
            return None
        if status.st_size > _MARKER_LIMIT:
            return None
        return os.read(descriptor, _MARKER_LIMIT + 1)
    except OSError:
        return None
    finally:
        os.close(descriptor)


def _marker_names(entry: Path) -> list[str]:
    """The names in ``entry``; none where it cannot be listed."""
    with suppress(OSError), os.scandir(entry) as found:
        return [each.name for each in found]
    return []


def _live_owner(entry: Path, name: str, uid: int) -> bool:
    """Whether ``name`` in ``entry`` is the marker of a running process (its id) that made
    the mount point (:data:`MADE`)."""
    if not (name.isascii() and name.isdigit()) or int(name) <= 0:
        return False
    return _read_own(entry / name, uid) == MADE and _marker_pid_runs(int(name))


def _marker_pid_runs(pid: int) -> bool:
    """Whether a process ``pid`` exists, as Codex asks (signal 0: nothing is sent)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False
    return True
