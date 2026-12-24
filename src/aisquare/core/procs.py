"""What one process is: its parent, when it started, and what it runs.

The proof behind a session's own MCP server row (``services/mcp_host``, option B of
docs/plans/mcp-own-row.md) is about processes: the server runs as a child of the Claude Code
process that registered the session, and a pid alone proves nothing, because pids are
recycled. So a process is a :class:`ProcessRef` (its pid and a *start token*), and one that
cannot be inspected is ``None``, never a guess: every caller reads ``None`` as "no proof",
which is the safe side (the hard rule of the plan: no member of a team may read as solo).

One question, three sources, the same answer:

- **Linux and WSL**: ``/proc/<pid>/stat`` (the parent, and ``starttime`` in clock ticks
  since boot) and ``/proc/<pid>/exe``. The token carries this boot's id, so a pid and a tick
  count from another boot do not match.
- **macOS and the BSDs**: ``ps -o ppid=,lstart=,comm=`` (one run per question, with the
  locale AND the time zone pinned: ``lstart`` is written in the reader's zone, and a hook
  and a server that disagree on it would never match). ``lstart`` has a second's
  resolution: a pid recycled inside the second its holder started is what that cannot see.
- **Windows**: the Toolhelp snapshot for the parent and the image, ``GetProcessTimes`` for
  the creation time (a ``FILETIME``). Windows keeps the pid of whoever *created* a process,
  and does not clear it when that process exits, so a "parent" that started after its child
  is a recycled pid, not a parent (read as ``None``).

Measured on macOS with Claude Code 2.1.310 (docs/plans/mcp-own-row.md, *What was measured*).
Linux and Windows are read from their documented interfaces and run by CI's legs.
"""

from __future__ import annotations

import itertools
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

#: Deep enough for every launcher chain measured (a shell, ``uv``, a trampoline) and the
#: hook's own ``sh -c``; a walk that is longer than this is not one worth trusting.
MAX_DEPTH = 6


class ProcessRef(NamedTuple):
    """A process the way a recycled pid cannot be: its pid and when it started."""

    pid: int
    started: str
    """An opaque token, equal for the same process and different for another that got its
    pid later. Compare it; do not parse it."""


class ProcInfo(NamedTuple):
    """What :func:`inspect` learns of one process."""

    ppid: int
    started: str
    image: str
    """The executable's path where the platform gives one, else its name. ``""``: unknown."""


class Invocation(NamedTuple):
    """What a process was started with, as the kernel keeps it: each argument and each variable
    apart, so a space, or an argument that looks like a variable, never moves a boundary."""

    argv: tuple[str, ...]
    env: dict[str, str]
    """Empty where the kernel shows none: macOS shows no one that of its own programs
    (``/bin/bash``, ``/usr/bin/tail``)."""


Inspect = Callable[[int], ProcInfo | None]


def image_stem(image: str) -> str:
    """The name an image goes by, lower case, without the directory or ``.exe``:
    ``C:\\Tools\\UV.EXE`` and ``/usr/local/bin/uv`` are both ``uv``."""
    name = image.replace("\\", "/").rsplit("/", 1)[-1].strip().lower()
    return name.removesuffix(".exe")


def inspect(pid: int) -> ProcInfo | None:
    """The process ``pid`` is, or ``None`` when it cannot be told (gone, not ours to read,
    the platform's tool missing): never an exception, never a partial answer."""
    if pid <= 0:
        return None
    try:
        if sys.platform == "win32":
            return _inspect_windows(pid)
        if sys.platform.startswith("linux"):
            return _inspect_proc(pid)
        return _inspect_ps(pid)
    except Exception:
        return None


def invocation(pid: int) -> Invocation | None:
    """What this user's process ``pid`` was started with; ``None`` when it cannot be told
    (gone, another user's, Windows). Never an exception, and nothing is run to ask."""
    if pid <= 0:
        return None
    try:
        if sys.platform == "darwin":
            return parse_procargs(_procargs(pid))
        if sys.platform.startswith("linux"):
            words = (Path("/proc") / str(pid) / "cmdline").read_bytes().rstrip(b"\0")
            environ = (Path("/proc") / str(pid) / "environ").read_bytes()
            return _invocation(words.split(b"\0"), environ.split(b"\0"))
    except Exception:
        return None
    return None


def parse_procargs(data: bytes | None) -> Invocation | None:
    """macOS's ``KERN_PROCARGS2``: the count of arguments, the program's path filled with NULs to
    whole 8-byte words, then each argument and each variable, all ended by a NUL; an empty one
    ends the variables, and the kernel's own words for the process follow.

    A program that renames itself (``process.title`` in Node) writes the name over its arguments
    and NULs over the rest of them, so the empty words before the first variable end nothing."""
    if not data or len(data) < 4:
        return None
    count = int.from_bytes(data[:4], sys.byteorder)
    path, _, _ = data[4:].partition(b"\0")
    # by the fill's own length: stripping the NULs would take an empty first argument's too
    words = data[4 + len(path) + 8 - len(path) % 8 :].split(b"\0")
    rest = itertools.dropwhile(lambda word: not word, words[count:])
    # The first of the kernel's own words is what follows where there is no variable at all.
    environ = itertools.takewhile(lambda word: word and not word.startswith(b"ptr_munge="), rest)
    return _invocation(words[:count], list(environ))


def _invocation(argv: list[bytes], environ: list[bytes]) -> Invocation:
    pairs = (os.fsdecode(pair).partition("=") for pair in environ if b"=" in pair)
    return Invocation(tuple(map(os.fsdecode, argv)), {name: value for name, _, value in pairs})


def _procargs(pid: int) -> bytes | None:
    """``sysctl kern.procargs2.<pid>``, which the kernel answers of this user's own processes."""
    import ctypes  # here, not at module scope: every hook imports this module

    libc = ctypes.CDLL(None, use_errno=True)
    name = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
    size = ctypes.c_size_t(0)
    if libc.sysctl(name, 3, None, ctypes.byref(size), None, ctypes.c_size_t(0)) != 0:
        return None
    buffer = ctypes.create_string_buffer(size.value + 4096)  # it may have grown since
    size.value = len(buffer)
    if libc.sysctl(name, 3, buffer, ctypes.byref(size), None, ctypes.c_size_t(0)) != 0:
        return None
    return buffer.raw[: size.value]


_STILL_ACTIVE = 259
"""``GetExitCodeProcess``'s answer for a process that has not exited."""


def alive(pid: int) -> bool:
    """Whether process ``pid`` runs. Never ``os.kill(pid, 0)`` on Windows: signal 0 is
    ``CTRL_C_EVENT`` there, sent to the console group ``pid`` is in (rc/p3's Windows leg: adopt,
    asked about the test runner's own pid, interrupted the whole suite). A process this user may
    not look at is someone else's, alive. Where a pid is recycled, a live answer says only that
    *a* process has it: callers that must not wait on a stranger add an age.

    One that ended and whose parent has not read its exit (a zombie) does not run, though
    signal 0 reaches it (:func:`_ended_unread`). The service a failed one-click update starts
    again is a child of the process that then becomes the app, which never reads the exit of a
    child it did not start: the next update asked that service to stop, it did, and the wait
    for it read it as alive until it gave up."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        return _alive_on_windows(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # someone else's process, alive
    except OSError:
        return False
    return not _ended_unread(pid)


_SHORT_INFO = 13
"""``PROC_PIDT_SHORTBSDINFO``: ``proc_pidinfo``'s short answer, its fourth word the status."""
_SHORT_INFO_BYTES = 64
_SZOMB = 5
"""``<sys/proc.h>``'s status of a process that ended and waits for its parent."""


def _ended_unread(pid: int) -> bool:
    """Whether ``pid`` is a zombie: ended, its exit not read by its parent. ``False`` wherever
    it cannot be told, so that a process is never called gone on a guess."""
    try:
        if sys.platform == "darwin":
            import ctypes  # here, not at module scope: every hook imports this module

            words = (ctypes.c_uint32 * (_SHORT_INFO_BYTES // 4))()
            # The argument 1 asks for a zombie too, which the call says nothing of otherwise.
            got = ctypes.CDLL(None).proc_pidinfo(
                pid, _SHORT_INFO, ctypes.c_uint64(1), ctypes.byref(words), _SHORT_INFO_BYTES
            )
            return bool(got == _SHORT_INFO_BYTES and words[3] == _SZOMB)
        if sys.platform.startswith("linux"):
            stat = (_PROC / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
            # The state is the first field after the command, in parentheses it may hold too,
            # and the thread count the 18th. A process whose first thread ended while another
            # runs reads Z as well, and counts them both: it runs.
            fields = stat[stat.rfind(")") + 1 :].split()
            return fields[0] in ("Z", "X") and int(fields[17]) <= 1
    except Exception:
        return False
    return False


def _alive_on_windows(pid: int) -> bool:
    """Ask Windows whether ``pid`` runs: open it for a query and read its exit code. A
    process this user may not open (``ERROR_ACCESS_DENIED``) is someone else's, alive."""
    if sys.platform != "win32":  # the guard mypy reads: WinDLL exists on Windows only
        return False
    import ctypes  # Windows only, off every other platform's import

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return bool(ctypes.get_last_error() == 5)  # ERROR_ACCESS_DENIED
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == _STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


# --- Linux and WSL ----------------------------------------------------------------------

#: Where Linux keeps its processes; a test points it at a tree of its own.
_PROC = Path("/proc")


def parse_stat(text: str) -> tuple[int, str] | None:
    """``(ppid, starttime)`` out of a ``/proc/<pid>/stat`` line, or ``None`` if it is not one.

    The command is in parentheses and may hold spaces and parentheses itself, so the
    fields are counted from the LAST ``)``: ``state`` is the first after it, ``ppid`` the
    second, and ``starttime`` (field 22 of the file) the twentieth."""
    close = text.rfind(")")
    if close < 0:
        return None
    fields = text[close + 1 :].split()
    if len(fields) < 20 or not fields[1].lstrip("-").isdigit() or not fields[19].isdigit():
        return None
    return int(fields[1]), fields[19]


def _inspect_proc(pid: int) -> ProcInfo | None:
    where = _PROC / str(pid)
    stat = parse_stat((where / "stat").read_text(encoding="utf-8", errors="replace"))
    if stat is None:
        return None
    ppid, ticks = stat
    try:
        boot = (_PROC / "sys/kernel/random/boot_id").read_text(encoding="ascii").strip()[:8]
    except OSError:
        boot = ""
    try:
        # a binary replaced while it runs (``uv self update``) reads ``/path/uv (deleted)``
        image = os.readlink(where / "exe").removesuffix(" (deleted)")
    except OSError:  # another user's process, or a kernel thread
        image = ""
    return ProcInfo(ppid, f"{boot}.{ticks}", image)


# --- macOS and the BSDs -------------------------------------------------------------------


def parse_ps(text: str) -> ProcInfo | None:
    """A ``ps -o ppid=,lstart=,comm=`` line as a :class:`ProcInfo`, or ``None``.

    ``lstart`` is five words (``Mon Oct 26 00:01:10 2026``, the day padded with a space
    below 10), so the command is everything after the sixth word, spaces and all."""
    words = text.split()
    if len(words) < 7 or not words[0].isdigit():
        return None
    return ProcInfo(int(words[0]), " ".join(words[1:6]), " ".join(words[6:]))


#: Where macOS and the BSDs keep ``ps``. Not found on PATH: a ``procps`` a package manager put
#: first writes its columns another way, and the token must read the same in every process.
_PS = "/bin/ps"


def _inspect_ps(pid: int) -> ProcInfo | None:
    from aisquare.core.spawn import spawn_close_fds

    argv = [_PS, "-o", "ppid=,lstart=,comm=", "-p", str(pid)]
    result = subprocess.run(
        argv,
        stdin=subprocess.DEVNULL,  # an MCP server's own stdin is the protocol pipe
        capture_output=True,
        text=True,
        timeout=5,
        env={**os.environ, "LC_ALL": "C", "LANG": "C", "TZ": "UTC"},
        close_fds=spawn_close_fds(argv),  # asked of each agent as asq draws: no fork on macOS
    )
    if result.returncode != 0:
        return None
    return parse_ps(result.stdout)


# --- Windows ------------------------------------------------------------------------------


def _inspect_windows(pid: int) -> ProcInfo | None:
    if sys.platform != "win32":  # also tells mypy the ctypes names below exist
        return None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _Entry(ctypes.Structure):
        _fields_ = (
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        )

    class _FileTime(ctypes.Structure):
        _fields_ = (("low", wintypes.DWORD), ("high", wintypes.DWORD))

    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Entry)]
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Entry)]
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(_FileTime)] * 4)]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    def created(process_id: int) -> int | None:
        handle = kernel32.OpenProcess(
            0x1000, False, process_id
        )  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            made, spent = _FileTime(), (_FileTime(), _FileTime(), _FileTime())
            if not kernel32.GetProcessTimes(handle, made, *spent):
                return None
            return int((made.high << 32) | made.low)
        finally:
            kernel32.CloseHandle(handle)

    def image_of(process_id: int, fallback: str) -> str:
        handle = kernel32.OpenProcess(0x1000, False, process_id)
        if not handle:
            return fallback
        try:
            size = wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return buffer.value
            return fallback
        finally:
            kernel32.CloseHandle(handle)

    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:  # NULL, or INVALID_HANDLE_VALUE
        return None
    entry = _Entry()
    entry.dwSize = ctypes.sizeof(_Entry)
    ppid, exe = None, ""
    try:
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            if entry.th32ProcessID == pid:
                ppid, exe = int(entry.th32ParentProcessID), entry.szExeFile
                break
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    started = created(pid)
    if ppid is None or started is None:
        return None
    parent_started = created(ppid)
    if parent_started is None or parent_started > started:
        ppid = 0  # the pid of a parent that has gone, taken by a newer process
    return ProcInfo(ppid, str(started), image_of(pid, exe))
