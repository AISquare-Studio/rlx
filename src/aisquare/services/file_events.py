"""What rlx does about macOS's file-event service: the watcher's line, at most once a day
(#92), and the restart a person asks for in the Doctor (FS1).

fseventsd keeps the memory it grows to until it restarts (:mod:`aisquare.core.file_events`).
When it holds 1 GB or more, the watcher says so once, quietly: one plain ``note`` on the board
of the project running the most live agents (theirs is the work a busy hold stops), never
addressed to a manager and never a nudge, so it wakes no one. Then not again for a day, the
stamp ``~/.rlx/watch/file-events.json`` and this process's memory both saying when it last
did, so a stamp that cannot be written still keeps it to once a day while the watcher runs.

The line is in rlx's words and names no command (R13): it shows on the board in asq and on
the phone. The command is the Doctor's ``file events`` row's, for the shell. Nothing happens
off macOS, where :func:`aisquare.core.file_events.footprint_bytes` reads nothing.

**The restart** (:func:`free`) is the Doctor's *Free it* button, and only that: no command of
rlx's runs it, nothing calls it on its own, and it refuses inside an agent's session. fseventsd
is root's, so macOS itself asks for an administrator, in its own dialog, every time
(AppleScript's ``do shell script … with administrator privileges``). rlx never sees, types or
keeps the password, and what is run as the administrator is one fixed line with nothing of
rlx's or the person's put into it (:data:`RESTART`). launchd starts the service again at once.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from aisquare.core import atomic, paths
from aisquare.core import file_events as file_events_core

LOOK_EVERY_S = 600.0
"""How often the watcher's tick looks at fseventsd (one ``ps``, one ``top``): every ten
minutes."""

SAY_EVERY = timedelta(days=1)
"""The least time between two lines."""

RESTART = (
    'do shell script "/usr/bin/killall fseventsd" with prompt '
    '"rlx would like to restart macOS\'s file-event service, to free the memory it holds." '
    "with administrator privileges"
)
"""The whole of what *Free it* asks macOS to run: a constant, so nothing can be put into it."""

_OSASCRIPT = "/usr/bin/osascript"

ANSWER_WITHIN_S = 300.0
"""How long macOS's dialog waits for the person before *Free it* gives up and closes it."""

_last_said: datetime | None = None
"""When this process last said the line: the day's limit holds while a stamp can't be written."""


def stamp_path() -> Path:
    """This home's record of the last line: when, and what fseventsd held then."""
    return paths.watch_dir() / "file-events.json"


def line(found: int) -> str:
    """The board's line for fseventsd holding ``found`` bytes (R13: no command). What to do
    comes first: the board's stream shows about the first 80 cells of a line."""
    return (
        f"macOS's file-event service holds {file_events_core.size_said(found)}: press Free it in "
        "rlx's Doctor to get it back. It is a known macOS problem: after days of activity the "
        f"service ({file_events_core.SERVICE}) keeps memory it no longer needs until it restarts. "
        "This line comes at most once a day."
    )


def free() -> str | None:
    """Restart fseventsd, once the person has allowed it in macOS's own administrator dialog
    (see the module). ``None`` when it restarted; otherwise why not, in rlx's words (R13).
    Waits for the person, so never called on a UI's own thread. Never raises."""
    from aisquare.core import spawn

    if sys.platform != "darwin":
        return "only macOS has this service"
    if spawn.run_agents():  # a dialog on the person's screen is theirs to ask for, never an agent's
        return "an agent's session never asks for this: press it in your own rlx"
    try:
        status, said = _ask_macos()
    except subprocess.TimeoutExpired:
        return "macOS's dialog had no answer for 5 minutes, so nothing changed"
    except (OSError, subprocess.SubprocessError):
        return "this Mac could not show its administrator dialog"
    if status == 0:
        return None
    if "(-128)" in said:  # AppleScript's "User canceled."
        return "macOS's dialog was closed, so nothing changed"
    return "macOS did not restart it; restarting the Mac gives the memory back too"


def _ask_macos() -> tuple[int, str]:
    """Run :data:`RESTART`: its exit status and what it said. No shell, no input of ours."""
    from aisquare.core import spawn

    completed = subprocess.run(
        [_OSASCRIPT, "-e", RESTART],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=ANSWER_WITHIN_S,
        check=False,
        env={**spawn.untraced_env(), "LC_ALL": "C"},
    )
    return completed.returncode, completed.stderr


def after_tick(now: datetime) -> str | None:
    """One look, from the watcher's tick: when fseventsd holds
    :data:`~aisquare.core.file_events.WARN_BYTES` or more and no line was said in the last
    :data:`SAY_EVERY`, the line, on :func:`busiest_board`. The line said, or ``None``: under
    the threshold, said within the day, off macOS, no live agent, or the team is off. A board
    that will not take it raises, and the next look tries again."""
    global _last_said
    found = file_events_core.footprint_bytes()
    if found is None or not file_events_core.heavy(found):
        return None
    for last in (_said_at(), _last_said):
        if last is not None and last <= now and now - last < SAY_EVERY:
            return None
    from aisquare.core import orchestrator

    if not orchestrator.team_enabled():
        return None
    board = busiest_board()
    if board is None:
        return None
    from aisquare.core.store import store_session
    from aisquare.services import team as team_service

    said = line(found)
    with store_session() as store:
        team_service._emit(store, board, "note", said)
    _last_said = now
    with contextlib.suppress(OSError):  # this process's memory still keeps it to once a day
        _write_stamp({"said_at": now.isoformat(timespec="seconds"), "bytes": found})
    return said


def busiest_board() -> str | None:
    """The project running the most live agents (the captain not counted), the first by id
    on a tie; ``None`` when none runs one."""
    from aisquare.services import fleet as fleet_service

    counts, _rows = fleet_service._live_by_project()
    if not counts:
        return None
    return min(counts, key=lambda project: (-counts[project], project))


_STAMP_READ = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
"""Opened never blocking, as tidy's stamp is: a FIFO at its path is never waited on."""


def _said_at() -> datetime | None:
    """When the stamp says the last line was said; ``None`` with no stamp, or none that can be
    read: a folder (its read raises), a FIFO (read empty, never waited on), a torn one, one
    with no aware time."""
    try:
        fd = os.open(stamp_path(), _STAMP_READ)
    except OSError:
        return None
    try:
        with open(fd, "rb", closefd=False) as opened:
            data: Any = json.loads(opened.read().decode("utf-8"))
        found = datetime.fromisoformat(str(data["said_at"]))
    except (OSError, ValueError, TypeError, KeyError):
        return None
    finally:
        os.close(fd)
    return found if found.tzinfo is not None else None


def _write_stamp(data: dict[str, Any]) -> None:
    path = stamp_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic.write_replacing(path, json.dumps(data), durable=False, keep_mode=False)
