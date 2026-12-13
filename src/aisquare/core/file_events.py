"""macOS's file-event service, ``fseventsd``: how much memory it really holds (#92, FS1).

**What goes wrong.** After days of file activity fseventsd can stop freeing what it has
finished with, and then it grows by gigabytes until it restarts: 11 GB on one Mac after ten
days up (2026-12-01), 63 GB after eight (2026-12-12), with swap full and the fleet held. It
is reported to Apple (FB25090184, https://developer.apple.com/forums/thread/849819): the
routine that frees finished event records keeps a 32-bit position that only goes up, and near
the top of its range every later pass returns without freeing anything. fseventsd 1433.0
(macOS 27.2.1) still holds that code, read from its disassembly. A pass runs for each batch of
changes the kernel hands over, not for each change, so what counts is how long the Mac has
been busy since the service started. That is why a test of minutes on a fresh service (#92's)
saw nothing. rlx cannot fix it: it can read the size truly, say it, and offer the restart
that starts the count again (``services.file_events.free``).

**What is read.** The service's footprint, as ``top`` prints it (``MEM``): the memory that is
its own, resident, compressed or swapped out. ``ps``'s resident size, which rlx read until
0.10.5, leaves out what macOS has compressed: it said 10 GB of those 63. ``top`` reads a root
process without root, in about 0.15 s. Nothing on Linux or Windows, whose file-change services
keep no such daemon.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

SERVICE = "fseventsd"
"""The daemon's process name, as ``ps -o comm=`` ends it and ``top`` prints it."""

CHECK = "file events"
"""The Doctor's row for it, which *Free it* belongs to (``onboarding.fix_commands``)."""

WARN_BYTES = 1_000_000_000
"""Footprint from which rlx says it (1 GB, as :func:`size_said` writes it). A healthy
fseventsd holds 3 to 30 MB however busy the fleet is, and one that has stopped freeing can
grow by gigabytes in minutes, so this is far above the one and early in the other."""

_PS = "/bin/ps"
_TOP = "/usr/bin/top"

_SIZE = re.compile(r"(\d+(?:\.\d+)?)([BKMGT])[+-]?")
"""A size as ``top`` writes it: ``3632K``, ``63G``; a ``+`` or ``-`` after it says it moved."""
_UNITS = {"B": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


def footprint_bytes() -> int | None:
    """fseventsd's memory now, compressed and swapped pages counted, on macOS. ``None`` on any
    other platform, or when it cannot be read (no ``top``, no fseventsd running). Never
    raises."""
    if sys.platform != "darwin":
        return None
    try:
        return parse(_sample())
    except Exception:  # a probe is an answer or unknown, never a crash
        return None


def parse(text: str | None) -> int | None:
    """The size, in bytes, in fseventsd's row of ``top -l 1 -stats pid,command,mem``'s output
    (its units are powers of 1024); ``None`` when no row is fseventsd's."""
    for line in (text or "").splitlines():
        words = line.split()
        if len(words) != 3 or not words[0].isdigit() or words[1] != SERVICE:
            continue
        size = _SIZE.fullmatch(words[2])
        if size is not None:
            return int(float(size[1]) * _UNITS[size[2]])
    return None


def service_pid(listing: str | None) -> int | None:
    """fseventsd's pid in ``ps -A -o pid=,comm=``'s output; ``None`` when it is not there."""
    for line in (listing or "").splitlines():
        pid, _, command = line.strip().partition(" ")
        if pid.isdigit() and command.strip().rpartition("/")[2] == SERVICE:
            return int(pid)
    return None


def heavy(found: int | None) -> bool:
    """Whether ``found`` (from :func:`footprint_bytes`) is :data:`WARN_BYTES` or more."""
    return found is not None and found >= WARN_BYTES


def size_said(count: int) -> str:
    """``count`` bytes as rlx writes a size: decimal units, one decimal place from MB."""
    value = float(count)
    for unit in ("B", "KB", "MB"):
        if value < 1000:
            return f"{value:.0f} {unit}" if unit != "MB" else f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} GB"


def holds_said(count: int) -> str:
    """``fseventsd, macOS's file-event service, holds 67.6 GB``: the cause, as a hold, the
    fleet's capacity and power saver name it."""
    return f"{SERVICE}, macOS's file-event service, holds {size_said(count)}"


def _sample() -> str | None:
    """``top``'s one sample of fseventsd alone, found by name in a ``ps`` listing first (``top``
    picks a process by pid only). ``None`` when either cannot run, or it is not running."""
    pid = service_pid(_run([_PS, "-A", "-o", "pid=,comm="]))
    if pid is None:
        return None
    return _run([_TOP, "-l", "1", "-pid", str(pid), "-stats", "pid,command,mem"])


def _run(argv: list[str]) -> str | None:
    """What ``argv`` (``ps`` or ``top``, by its full path) prints. Its own environment, less
    our identity: it is a reading, not a session. ``None`` when it cannot run or fails."""
    from aisquare.core import spawn

    if not os.access(argv[0], os.X_OK):
        return None
    try:
        completed = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            env={**spawn.untraced_env(), "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout if completed.returncode == 0 else None
