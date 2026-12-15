"""macOS: a host rlx starts is its own responsible process (#88, after rlxd's #869).

macOS holds one process responsible for each process: TCC asks about, and grants, access in
the responsible process's name, and RunningBoard counts a process against it. A process's own
children inherit it, across ``fork``, ``exec`` and ``setsid``. So an app (rlx.app, a terminal,
an IDE) that ran ``rlx fleet spawn`` stayed responsible for the tmux server that spawn started,
and for every agent in it, though the server outlives the app, and a force-quit of the app
could take them down. A terminal app starts each shell with its responsibility disclaimed
instead: ``posix_spawn`` with ``responsibility_spawnattrs_setdisclaim``, so that the shell is
its own. :func:`spawn_disclaimed` does the same for a host rlx starts (``core.tmux``'s server:
``TmuxServer.start_disclaimed``); rlxd does it for itself (``rlxd serve --detach``,
``rlxd/crates/rlxd/src/responsible.rs``).

Both functions are private to macOS (libquarantine's), so they are looked up with ``dlsym``
(:func:`find`). If either is missing, rlx says so in one line of its log (:func:`missing_line`)
and the host starts as before, its starter's. Nothing here makes a start fail. Elsewhere (Linux,
Windows) there is no such thing, and nothing here runs.

Made once, for TS1 to take (the 0.10.4 train's disclaimed tmux start): the doctor reads who is
responsible for each running host with :func:`owner`.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import NamedTuple

GET = "responsibility_get_pid_responsible_for_pid"
"""``pid_t responsibility_get_pid_responsible_for_pid(pid_t)``."""
DISCLAIM = "responsibility_spawnattrs_setdisclaim"
"""``int responsibility_spawnattrs_setdisclaim(posix_spawnattr_t *, int)``."""

POSIX_SPAWN_SETSID = 0x0400
"""macOS's ``<spawn.h>``: the child is the leader of a session of its own, as ``setsid``."""
POSIX_SPAWN_CLOEXEC_DEFAULT = 0x4000
"""macOS's ``<spawn.h>``: every descriptor the file actions do not name is closed."""

Resolve = Callable[[str], int | None]
"""A function's address by name, ``None`` when this macOS has none (``dlsym``, or a test's)."""


class Functions(NamedTuple):
    """The two private functions, found (:func:`find`)."""

    get: Callable[[int], int]
    disclaim: Callable[[ctypes.c_void_p, int], int]


def _libc() -> ctypes.CDLL:
    return ctypes.CDLL(None, use_errno=True)


def _dlsym(name: str) -> int | None:
    """``dlsym(RTLD_DEFAULT, name)``: every image this process has loaded, libSystem's
    libquarantine among them."""
    try:
        return ctypes.cast(getattr(_libc(), name), ctypes.c_void_p).value
    except AttributeError:
        return None


def find(resolve: Resolve | None = None) -> Functions | str:
    """Both functions, or the name of the first one this macOS lacks."""
    look = resolve or _dlsym
    get = look(GET)
    if not get:
        return GET
    disclaim = look(DISCLAIM)
    if not disclaim:
        return DISCLAIM
    return Functions(
        ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int)(get),
        ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_int)(disclaim),
    )


def available() -> bool:
    """Whether a host can be started disclaimed here: macOS with both functions."""
    return sys.platform == "darwin" and not isinstance(find(), str)


def missing_line(what: str, name: str) -> str:
    """The one log line for a macOS that lacks ``name``: ``what`` starts as before."""
    return (
        f"responsibility: this macOS has no {name}, so {what} starts as before, belonging to "
        "the process that started it (macOS may end it with that app)"
    )


def responsible_for(pid: int, resolve: Resolve | None = None) -> int | None:
    """The pid macOS holds responsible for ``pid``; ``None`` where it cannot be read (not
    macOS, the function missing, the process gone)."""
    if sys.platform != "darwin":
        return None
    functions = find(resolve)
    if isinstance(functions, str):
        return None
    owner = functions.get(pid)
    return owner if owner > 0 else None


def named(pid: int) -> str:
    """``pid``, with its program's name where it can be read: ``pid 88101 (iTerm2)``."""
    name = ctypes.create_string_buffer(256)
    try:
        length = _libc().proc_name(pid, name, len(name))
    except AttributeError:
        length = 0
    return f"pid {pid} ({name.value.decode(errors='replace')})" if length > 0 else f"pid {pid}"


def _path_of(pid: int) -> str:
    """``proc_pidpath``: the program ``pid`` runs; ``""`` where it cannot be read."""
    path = ctypes.create_string_buffer(4096)
    try:
        length = _libc().proc_pidpath(pid, path, len(path))
    except AttributeError:
        return ""
    return path.value.decode(errors="replace") if length > 0 else ""


class Owner(NamedTuple):
    """Who macOS holds responsible for a host (:func:`owner`): ``own`` when the host itself,
    else ``name`` (``pid 88101 (iTerm2)``), ``app`` when that is an app bundle's program, which a
    force-quit can take down with the host."""

    own: bool
    name: str
    app: bool = False

    def word(self) -> str:
        """``own``, or the owner's name, as the doctor's row says it."""
        return "own" if self.own else self.name


def owner(pid: int, resolve: Resolve | None = None) -> Owner | None:
    """Who is responsible for ``pid``, a running host; ``None`` where it cannot be read."""
    held = responsible_for(pid, resolve)
    if held is None:
        return None
    if held == pid:
        return Owner(own=True, name="own")
    return Owner(own=False, name=named(held), app=".app/Contents/" in _path_of(held))


def spawn_disclaimed(
    argv: Sequence[str], env: Mapping[str, str], resolve: Resolve | None = None
) -> int:
    """``argv[0]`` (a path) run with ``argv``, its responsibility disclaimed, so it is its own
    responsible process; in a session of its own (``setsid``), its standard streams on
    ``/dev/null`` and every other descriptor closed: a host started away from its starter. Its
    pid; reaped by a thread of this process when it ends, so it is never left a zombie under a
    long-lived starter (asq). ``OSError`` when it could not be started, ``LookupError`` naming
    the function this macOS lacks."""
    functions = find(resolve)
    if isinstance(functions, str):
        raise LookupError(functions)
    libc = _libc()
    attributes = ctypes.c_void_p()
    actions = ctypes.c_void_p()
    if failed := libc.posix_spawnattr_init(ctypes.byref(attributes)):
        raise OSError(failed, os.strerror(failed))
    try:
        if failed := libc.posix_spawn_file_actions_init(ctypes.byref(actions)):
            raise OSError(failed, os.strerror(failed))
        try:
            flags = ctypes.c_short(POSIX_SPAWN_SETSID | POSIX_SPAWN_CLOEXEC_DEFAULT)
            failed = libc.posix_spawnattr_setflags(ctypes.byref(attributes), flags)
            if not failed:
                held = ctypes.cast(ctypes.pointer(attributes), ctypes.c_void_p)
                failed = functions.disclaim(held, 1)
            for fd in (0, 1, 2):
                if not failed:
                    failed = libc.posix_spawn_file_actions_addopen(
                        ctypes.byref(actions), fd, b"/dev/null", os.O_RDWR, 0
                    )
            if failed:
                raise OSError(failed, os.strerror(failed))
            words = [os.fsencode(word) for word in argv]
            pairs = [os.fsencode(f"{name}={value}") for name, value in env.items()]
            arguments = (ctypes.c_char_p * (len(words) + 1))(*words, None)
            environment = (ctypes.c_char_p * (len(pairs) + 1))(*pairs, None)
            pid = ctypes.c_int()
            failed = libc.posix_spawn(
                ctypes.byref(pid),
                words[0],
                ctypes.byref(actions),
                ctypes.byref(attributes),
                arguments,
                environment,
            )
            if failed:
                raise OSError(failed, f"{os.strerror(failed)}: {argv[0]}")
        finally:
            libc.posix_spawn_file_actions_destroy(ctypes.byref(actions))
    finally:
        libc.posix_spawnattr_destroy(ctypes.byref(attributes))
    started = pid.value
    # Its own name first: the config-write guard reads a call by its name, and a bare
    # `.start()` would be every function called `start` (tests/test_config_writes_stay_in_the_cli).
    reaper = threading.Thread(target=_reap, args=(started,), name=f"reap-{started}", daemon=True)
    reaper.start()
    return started


def _reap(pid: int) -> None:
    """Wait for ``pid``, this process's child, so its end leaves no zombie."""
    with contextlib.suppress(ChildProcessError):
        os.waitpid(pid, 0)
