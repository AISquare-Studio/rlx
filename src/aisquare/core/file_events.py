"""macOS's file-event service, ``fseventsd``: how much memory it holds (#92).

On the owner's Mac (2026-12-01) fseventsd held 11 GB after ten days up: swap ran out, memory
pressure sat at warn, and the fleet's admission held projects at their busy floor while the
agents themselves used about 3 GB. macOS keeps that memory until the service restarts, which
takes an administrator (``sudo killall fseventsd``; launchd starts it again at once), and rlx
never runs sudo. So rlx says it: a Doctor row, the reason a busy hold gives, and one quiet
watcher line a day (``services.file_events``).

Measured with the fleet's own work and with bounded workloads (#92's phase 1): file churn,
cargo, pytest, git worktrees, stuck or dying FSEvents clients, volume mounts. None of them
grew it by more than about 2 MB per 100,000 file changes, so the cause is not one rlx can
switch off, and this module only reads. ``ps`` reads a root process's resident size without
root. Nothing on Linux or Windows, whose file-change services keep no such daemon.
"""

from __future__ import annotations

import os
import subprocess
import sys

SERVICE = "fseventsd"
"""The daemon's process name, as ``ps -o comm=`` ends it."""

WARN_BYTES = 2_000_000_000
"""Resident memory from which rlx says it (2 GB, as :func:`size_said` writes it). A fresh
fseventsd holds about 10 MB, and about 20 MB after an hour of the fleet's work."""

_PS = "/bin/ps"


def resident_bytes() -> int | None:
    """fseventsd's resident memory now, on macOS. ``None`` on any other platform, or when it
    cannot be read (no ``ps``, no fseventsd running). Never raises."""
    if sys.platform != "darwin":
        return None
    try:
        return parse(_ps())
    except Exception:  # a probe is an answer or unknown, never a crash
        return None


def parse(text: str | None) -> int | None:
    """The resident size, in bytes, of the fseventsd line in ``ps -A -o rss=,comm=``'s output
    (its RSS is in KiB); ``None`` when no line is fseventsd's."""
    for line in (text or "").splitlines():
        rss, _, command = line.strip().partition(" ")
        if rss.isdigit() and command.strip().rpartition("/")[2] == SERVICE:
            return int(rss) * 1024
    return None


def heavy(found: int | None) -> bool:
    """Whether ``found`` (from :func:`resident_bytes`) is :data:`WARN_BYTES` or more."""
    return found is not None and found >= WARN_BYTES


def size_said(count: int) -> str:
    """``count`` bytes as rlx writes a size: decimal units, one decimal place from MB."""
    value = float(count)
    for unit in ("B", "KB", "MB"):
        if value < 1000:
            return f"{value:.0f} {unit}" if unit != "MB" else f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} GB"


def _ps() -> str | None:
    """``ps -A -o rss=,comm=``: every process's resident size and executable. Its own
    environment, less our identity: it is a listing, not a session. ``None`` when it cannot
    run or fails."""
    from aisquare.core import spawn

    if not os.access(_PS, os.X_OK):
        return None
    try:
        completed = subprocess.run(
            [_PS, "-A", "-o", "rss=,comm="],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            env={**spawn.untraced_env(), "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout if completed.returncode == 0 else None
