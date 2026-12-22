"""While rlx draws on macOS, no child it starts is ``fork``ed (:func:`while_drawing`).

A forked child runs its parent's fork handlers before its ``exec``. On macOS, once a process
has a malloc stack logger (macOS can turn one on by itself), libmalloc's handler prints
``MallocStackLogging: can't turn off malloc stack logging because it was not enabled.`` on
fd 2 in the child, before the child's fd 2 is its pipe. No ``capture_output`` or ``DEVNULL``
holds that line, nor does an environment without the ``Malloc*`` variables, and rlx draws on
that fd: each fork put a line over the fleet view.

``posix_spawn`` is one system call on macOS and runs no handler. CPython takes it only for some
children: 3.11 to 3.14 alike fork for a bare name (``git``), a ``cwd``, ``close_fds`` or a new
session. ``core.spawn.spawn_close_fds`` keeps one call within those terms; this covers every
call, a library's too. CPython starts every other child through one function,
``_posixsubprocess.fork_exec`` (``subprocess``, and ``multiprocessing`` for a pool's workers),
and :func:`while_drawing` answers it with macOS's own ``posix_spawn``, which can do all of
that: ``POSIX_SPAWN_CLOEXEC_DEFAULT`` closes in the child every descriptor it is not given, so
a tmux server that outlives rlx keeps none of rlx's; ``POSIX_SPAWN_SETSID`` starts the session;
``addchdir_np`` moves to the ``cwd``. ``os.posix_spawn`` offers neither the first nor the last,
hence ``ctypes``.

What it cannot do still forks, as before: ``preexec_fn``, ``user``, ``group``,
``extra_groups``, ``umask`` and ``process_group``, and ``os.fork`` itself. Nothing in rlx uses
one (``tests/test_no_fork.py`` fails when something does). Linux and Windows are left alone:
CPython ``vfork``s on the one, which runs no handler, and the other has no fork.
"""

from __future__ import annotations

import contextlib
import errno
import functools
import os
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from typing import Any

_SETSIGDEF = 0x0004
_SETSID = 0x0400
_CLOEXEC_DEFAULT = 0x4000
"""``<spawn.h>``'s flags on macOS, the last two Apple's own."""

_IGNORED = [int(getattr(signal, name, 0)) for name in ("SIGPIPE", "SIGXFSZ")]
"""The signals Python ignores, which a child gets back (``_Py_RestoreSignals``); none of them
is on Windows."""

_ARGUMENTS = (22, 23)
"""How many arguments CPython calls ``fork_exec`` with: 22 on 3.14, and on 3.11 to 3.13 one
more, whether it may ``vfork``. A call of another shape is a CPython this was not written for,
and is forked."""

_NEEDED = (
    "posix_spawn",
    "posix_spawn_file_actions_addchdir_np",
    "posix_spawn_file_actions_addinherit_np",
)

ForkExec = Callable[..., int]


@contextlib.contextmanager
def while_drawing() -> Iterator[None]:
    """For the block, in every thread of this process: a child starts without a ``fork`` on
    macOS. Does nothing elsewhere, nor where CPython was told not to ``posix_spawn``
    (``_PYTHON_SUBPROCESS_USE_POSIX_SPAWN=0``), nor on a CPython or a macOS without what it
    needs: children are forked there as before, line and all."""
    if sys.platform != "darwin" or not getattr(subprocess, "_USE_POSIX_SPAWN", False):
        yield
        return
    import _posixsubprocess

    # Each module holds the function by a name of its own.
    holders: list[tuple[Any, str]] = [(_posixsubprocess, "fork_exec"), (subprocess, "_fork_exec")]
    before: list[Any] = [getattr(module, name, None) for module, name in holders]
    if None in before or not all(hasattr(_libc(), name) for name in _NEEDED):
        yield
        return
    for (module, name), fork_exec in zip(holders, before, strict=True):
        setattr(module, name, _without_fork(fork_exec))
    try:
        yield
    finally:
        for (module, name), fork_exec in zip(holders, before, strict=True):
            setattr(module, name, fork_exec)


@functools.cache
def _libc() -> Any:
    import ctypes  # only a Mac that draws needs it

    return ctypes.CDLL(None)


def _without_fork(fork_exec: ForkExec) -> ForkExec:
    """``fork_exec``, with every child ``posix_spawn`` can start started by it."""

    def start(*call: Any) -> int:
        if len(call) not in _ARGUMENTS:
            return fork_exec(*call)
        args, paths, close_fds, keep, cwd, env = call[:6]
        stdin, _, _, stdout, _, stderr, _, errpipe = call[6:14]
        restore_signals, new_session, group, gid, gids, uid, umask, preexec_fn = call[14:22]
        # What the child's 0, 1 and 2 are: a descriptor of ours, its own number when inherited.
        asked = (stdin, stdout, stderr)
        std = [n if fd == -1 else fd for n, fd in enumerate(asked)]
        overwritten = any(fd < 3 and std[fd] != fd for fd in std)
        others = any(value is not None for value in (preexec_fn, gid, gids, uid))
        if overwritten or others or group != -1 or umask >= 0:
            return fork_exec(*call)
        # An inherited one that is closed, or closes on exec, stays so.
        same = [n for n, fd in enumerate(std) if fd == n and (asked[n] == n or _inheritable(n))]
        return _posix_spawn(
            args,
            paths,
            env,
            cwd=cwd,
            moves=[(fd, n) for n, fd in enumerate(std) if fd != n],
            # Never the pipe a forked child reports on: CPython reads it until every copy closes.
            inherit=[*same, *(fd for fd in keep if fd != errpipe)],
            flags=(_CLOEXEC_DEFAULT if close_fds else 0) | (_SETSID if new_session else 0),
            restore_signals=restore_signals,
        )

    return start


def _inheritable(fd: int) -> bool:
    try:
        return os.get_inheritable(fd)
    except OSError:  # closed
        return False


def _c_string(value: Any) -> bytes:
    raw = os.fsencode(value)
    if b"\0" in raw:  # C would stop at it, and run something else
        raise ValueError("embedded null byte")
    return raw


def _posix_spawn(
    args: Sequence[Any],
    paths: Sequence[Any],
    env: Sequence[bytes] | None,
    *,
    cwd: Any,
    moves: Sequence[tuple[int, int]],
    inherit: Sequence[int],
    flags: int,
    restore_signals: bool,
) -> int:
    """Start the first of ``paths`` that runs, and return its pid. Raises the ``OSError``
    CPython raises for a forked child that could not ``exec``, or not enter its ``cwd``."""
    import ctypes

    def strings(values: Sequence[Any]) -> Any:
        return (ctypes.c_char_p * (len(values) + 1))(*map(_c_string, values), None)

    def done(number: int) -> None:
        if number:
            raise OSError(number, os.strerror(number))

    if env is None:
        env = [os.fsencode(f"{name}={value}") for name, value in os.environ.items()]
    argv, envp, programs = strings(args), strings(env), [_c_string(path) for path in paths]
    folder = None if cwd is None else _c_string(cwd)
    libc, pid = _libc(), ctypes.c_int()
    actions, attributes = ctypes.c_void_p(), ctypes.c_void_p()
    done(libc.posix_spawn_file_actions_init(ctypes.byref(actions)))
    try:
        done(libc.posix_spawnattr_init(ctypes.byref(attributes)))
        try:
            for fd in inherit:
                done(libc.posix_spawn_file_actions_addinherit_np(ctypes.byref(actions), fd))
            for fd, target in moves:
                done(libc.posix_spawn_file_actions_adddup2(ctypes.byref(actions), fd, target))
            if folder is not None:
                done(libc.posix_spawn_file_actions_addchdir_np(ctypes.byref(actions), folder))
            if restore_signals:
                flags |= _SETSIGDEF
                ignored = ctypes.c_uint32(sum(1 << (number - 1) for number in _IGNORED))
                done(
                    libc.posix_spawnattr_setsigdefault(
                        ctypes.byref(attributes), ctypes.byref(ignored)
                    )
                )
            done(libc.posix_spawnattr_setflags(ctypes.byref(attributes), ctypes.c_short(flags)))
            failed = 0
            for program in programs:
                number = libc.posix_spawn(
                    ctypes.byref(pid),
                    program,
                    ctypes.byref(actions),
                    ctypes.byref(attributes),
                    argv,
                    envp,
                )
                if number == 0:
                    return pid.value
                # As CPython's child: the first failure that is not "not there" is the one said.
                if failed in (0, errno.ENOENT, errno.ENOTDIR):
                    failed = number
        finally:
            libc.posix_spawnattr_destroy(ctypes.byref(attributes))
    finally:
        libc.posix_spawn_file_actions_destroy(ctypes.byref(actions))
    missing = cwd is not None and not os.path.isdir(cwd)
    # ``paths`` holds a bare name once for each folder of PATH: the name is what was asked for.
    asked = os.path.basename(programs[0]) if len(programs) > 1 else programs[0]
    raise OSError(failed, os.strerror(failed), cwd if missing else os.fsdecode(asked))
