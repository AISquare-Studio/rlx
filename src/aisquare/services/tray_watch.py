"""How the tray's process learns that ``config.toml`` changed (#93): the kernel says so.

App settings saves ``[tray]`` (its icon, its colour, the terminal *Open rlx* uses) the moment it
changes, and the tray redraws from it at once, in its own process, with no restart: macOS's
kqueue, Linux's inotify. Nothing polls. The service once followed the file every 30 s by
stopping the tray and starting another, which looked like no change at all for up to half a
minute, then an icon that left the menu bar and came back elsewhere in it.

A :class:`Watch` is a file descriptor that is readable when the file may have changed, and
:meth:`Watch.saw_a_change` empties it: the OS's half waits on it (a thread beside AppKit's run
loop on macOS, the bus loop's selector on Linux), then reads ``[tray]`` again
(``tray.Tray.follow_config``).
A save that rewrites the file in place, or one that replaces it whole (``core.atomic``), each
counts; so does the file's removal, and its return.

Imported by the tray's process alone (``tests/test_tray_imports.py``); stdlib only. Its names
are its own: the config-write and remote guards build their call graphs by bare name
(``tests/test_config_writes_stay_in_the_cli.py``), where a ``changed`` or a ``close`` that
called on would join every other function so named; and the kernel's objects are called through
locals, which those graphs read as the stdlib's.
"""

from __future__ import annotations

import ctypes
import errno
import os
import select
import struct
import sys
from pathlib import Path
from typing import Protocol


class Watch(Protocol):
    """A file the kernel watches: :meth:`fileno` turns readable when it may have changed."""

    def fileno(self) -> int: ...

    def saw_a_change(self) -> bool:
        """Whether the file may have changed since this was last asked: the kernel's news,
        read without waiting, and the watch set again for what comes next."""
        ...

    def close(self) -> None: ...


def config_watch(path: Path, platform: str = sys.platform) -> Watch | None:
    """The kernel's watch on ``path`` here, or ``None`` where there is none (an OS without
    kqueue or inotify, or a folder that will not open): the tray then reads the file again only
    as its menu opens and on its timer."""
    try:
        if platform == "darwin":
            return _kqueue_watch(path)
        if platform.startswith("linux"):
            return InotifyWatch(path)
    except OSError:
        return None
    return None


# --- macOS: kqueue -------------------------------------------------------------------------------

if sys.platform == "darwin":

    class KqueueWatch:
        """kqueue on the file itself, or on its folder while it does not exist.

        A file replaced whole is a new vnode, so each event sets the watch again on whatever
        the path names now. ``O_EVTONLY``: opened to be watched, which holds no volume."""

        FILE_EVENTS = (
            select.KQ_NOTE_DELETE
            | select.KQ_NOTE_WRITE
            | select.KQ_NOTE_EXTEND
            | select.KQ_NOTE_ATTRIB
            | select.KQ_NOTE_RENAME
            | select.KQ_NOTE_REVOKE
        )

        def __init__(self, path: Path) -> None:
            self.path = path
            self.on_folder = False
            """Whether the folder is watched, for the file's return, rather than the file."""
            self._kq = select.kqueue()
            self._fd: int | None = None
            try:
                self._set_watch()
            except OSError:
                kq = self._kq
                kq.close()
                raise

        def fileno(self) -> int:
            kq = self._kq
            return kq.fileno()

        def _set_watch(self) -> None:
            self._watch_one()
            if self.on_folder and self.path.exists():  # back before the folder was watched
                self._watch_one()

        def _watch_one(self) -> None:
            self._unwatch_vnode()
            try:
                fd, events, self.on_folder = os.open(self.path, _EVTONLY), self.FILE_EVENTS, False
            except FileNotFoundError:
                fd, events = os.open(self.path.parent, _EVTONLY), select.KQ_NOTE_WRITE
                self.on_folder = True
            kevent = select.kevent(
                fd,
                filter=select.KQ_FILTER_VNODE,
                flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                fflags=events,
            )
            kq = self._kq
            try:
                kq.control([kevent], 0, 0)
            except OSError:
                os.close(fd)
                raise
            self._fd = fd

        def _unwatch_vnode(self) -> None:
            if self._fd is not None:
                os.close(self._fd)  # its kevent goes with it
                self._fd = None

        def saw_a_change(self) -> bool:
            kq = self._kq
            if not kq.control(None, 16, 0):
                return False
            if self.on_folder and not self.path.exists():
                # A neighbour came or went (rlx.db's journal, as every hook writes): the file
                # is still away, so nothing is read and no redraw is asked of the main thread.
                # kqueue names no entry, so this wake itself stays until the file is back;
                # rlx init writes it, as does App settings' first save.
                return False
            self._set_watch()  # a file replaced whole is a new vnode: watch what the path names
            return True

        def close(self) -> None:
            self._unwatch_vnode()
            kq = self._kq
            kq.close()

    _EVTONLY = getattr(os, "O_EVTONLY", os.O_RDONLY)

    def _kqueue_watch(path: Path) -> Watch:
        return KqueueWatch(path)

else:

    def _kqueue_watch(path: Path) -> Watch:
        raise OSError(errno.ENOSYS, "kqueue is macOS's")


# --- Linux: inotify ------------------------------------------------------------------------------

IN_ATTRIB = 0x00000004
IN_CLOSE_WRITE = 0x00000008
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_Q_OVERFLOW = 0x00004000
IN_IGNORED = 0x00008000
FILE_EVENTS = IN_CLOSE_WRITE | IN_ATTRIB | IN_DELETE_SELF | IN_MOVE_SELF
"""What the file is watched for: written and closed (a save in place); its links changed (a
save that replaces it, which unlinks this one, says so at once); gone. Not its reads, which
asq makes often: a watch here wakes the tray for its own file alone, never for ``rlx.db``
beside it, which every hook writes."""
FOLDER_EVENTS = IN_CREATE | IN_MOVED_TO | IN_DELETE_SELF | IN_MOVE_SELF
"""What the folder is watched for while the file is not there: its return."""
_EVENT = struct.Struct("iIII")
"""``struct inotify_event``'s head: wd, mask, cookie, then the name's length."""


def news_for(data: bytes, wd: int, name: bytes | None = None) -> bool:
    """Whether the ``inotify_event`` records in ``data`` concern the watch ``wd``: any of its
    events, or, ``name`` given (the folder's watch), one naming the file or its folder gone.
    News lost (``IN_Q_OVERFLOW``) counts; a watch this has since replaced, saying it is gone,
    does not."""
    at = 0
    while at + _EVENT.size <= len(data):
        their_wd, mask, _cookie, length = _EVENT.unpack_from(data, at)
        named = data[at + _EVENT.size : at + _EVENT.size + length].rstrip(b"\0")
        at += _EVENT.size + length
        if mask & IN_Q_OVERFLOW:
            return True
        if their_wd != wd:
            continue
        if name is None or named == name or mask & (IN_DELETE_SELF | IN_MOVE_SELF | IN_IGNORED):
            return True
    return False


class InotifyWatch:
    """inotify on the file itself (through a link, as ``save_config`` writes through one), or
    on its folder while it is not there. A save that replaces the file is a new inode: each
    event sets the watch again on whatever the path names now."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._name = os.fsencode(path.name)
        libc = ctypes.CDLL(None, use_errno=True)
        init = libc.inotify_init1
        init.argtypes, init.restype = [ctypes.c_int], ctypes.c_int
        add = libc.inotify_add_watch
        add.argtypes, add.restype = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32], ctypes.c_int
        remove = libc.inotify_rm_watch
        remove.argtypes, remove.restype = [ctypes.c_int, ctypes.c_int], ctypes.c_int
        self._inotify_add_watch, self._inotify_rm_watch = add, remove
        # inotify_init1 takes O_NONBLOCK and O_CLOEXEC, as the platform's os module has them.
        fd = int(init(int(getattr(os, "O_NONBLOCK", 0o4000)) | int(getattr(os, "O_CLOEXEC", 0))))
        if fd < 0:
            raise OSError(ctypes.get_errno(), "inotify_init1")
        self._fd = fd
        self._wd = -1
        self.on_folder = False
        """Whether the folder is watched, for the file's return, rather than the file."""
        try:
            self._set_watch()
        except OSError:
            self.close()
            raise

    def _watch_one(self, target: Path, events: int) -> int:
        add = self._inotify_add_watch
        wd = int(add(self._fd, os.fsencode(target), events))
        if wd < 0:
            problem = ctypes.get_errno()
            raise OSError(problem, f"inotify_add_watch {target}", str(target))
        return wd

    def _set_watch(self) -> None:
        for _ in range(2):  # the file came back as the folder's watch was set: watch it
            try:
                wd = self._watch_one(self.path, FILE_EVENTS)
            except FileNotFoundError:
                if not self.on_folder:
                    folder = self._watch_one(self.path.parent, FOLDER_EVENTS)
                    self._wd, self.on_folder = folder, True
                if not self.path.exists():
                    return
                continue
            if self.on_folder:
                remove = self._inotify_rm_watch
                remove(self._fd, self._wd)  # its goodbye is a watch replaced: not news
            self._wd, self.on_folder = wd, False
            return

    def fileno(self) -> int:
        return self._fd

    def saw_a_change(self) -> bool:
        data = b""
        while True:
            try:
                read = os.read(self._fd, 64 * 1024)
            except BlockingIOError:
                break
            if not read:
                break
            data += read
        if not news_for(data, self._wd, self._name if self.on_folder else None):
            return False
        self._set_watch()
        return True

    def close(self) -> None:
        fd, self._fd = self._fd, -1
        if fd >= 0:
            os.close(fd)
