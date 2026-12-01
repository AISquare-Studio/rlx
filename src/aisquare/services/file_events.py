"""The watcher's one line about macOS's file-event service (#92), at most once a day.

fseventsd keeps the memory it grows to until it restarts (:mod:`aisquare.core.file_events`).
When it holds 2 GB or more, the watcher says so once, quietly: one plain ``note`` on the board
of the project running the most live agents (theirs is the work a busy hold stops), never
addressed to a manager and never a nudge, so it wakes no one. Then not again for a day, the
stamp ``~/.rlx/watch/file-events.json`` and this process's memory both saying when it last
did, so a stamp that cannot be written still keeps it to once a day while the watcher runs.

The line is in rlx's words and names no command (R13): it shows on the board in asq and on
the phone. The command is the Doctor's ``file events`` row's, for the shell. Nothing happens
off macOS, where :func:`aisquare.core.file_events.resident_bytes` reads nothing.
"""

from __future__ import annotations

import contextlib
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from aisquare.core import atomic, paths
from aisquare.core import file_events as file_events_core

LOOK_EVERY_S = 600.0
"""How often the watcher's tick looks at fseventsd (one ``ps``): every ten minutes."""

SAY_EVERY = timedelta(days=1)
"""The least time between two lines."""

_last_said: datetime | None = None
"""When this process last said the line: the day's limit holds while a stamp can't be written."""


def stamp_path() -> Path:
    """This home's record of the last line: when, and what fseventsd held then."""
    return paths.watch_dir() / "file-events.json"


def line(found: int) -> str:
    """The board's line for fseventsd holding ``found`` bytes (R13: no command)."""
    return (
        f"macOS's file-event service ({file_events_core.SERVICE}) is using "
        f"{file_events_core.size_said(found)} of memory, and keeps it until it restarts. rlx's "
        "Doctor says how to get it back. This line comes at most once a day."
    )


def after_tick(now: datetime) -> str | None:
    """One look, from the watcher's tick: when fseventsd holds
    :data:`~aisquare.core.file_events.WARN_BYTES` or more and no line was said in the last
    :data:`SAY_EVERY`, the line, on :func:`busiest_board`. The line said, or ``None``: under
    the threshold, said within the day, off macOS, no live agent, or the team is off. A board
    that will not take it raises, and the next look tries again."""
    global _last_said
    found = file_events_core.resident_bytes()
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
