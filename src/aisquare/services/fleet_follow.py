"""``rlx --json fleet ls --follow`` and ``--every-project`` (#91): the fleet as NDJSON, live.

One long-lived reader for rlx.app's dev app, which would otherwise start ``rlx`` every 2 s per
project (~0.41 s of CPU each, mostly start-up). It prints a full snapshot at once, then a new
one only when an app-visible fact changes; with ``--every-project``, one line per sidebar
project, a ``removed`` line for a project gone from it, and once, after the start batch, a
``synced`` line. Each snapshot line is exactly what ``fleet ls`` prints for that project,
derived by the same functions as ``fleet ls`` and asq's tick (``fleet.read_fleet``), and it
writes nothing: no dead row is ended and no failed turn recorded (``fleet._statuses``'s
``write=False``), so a row that died since the last ``fleet ls``, ``reap`` or asq tick reads
``exited`` with its ``ended_at`` and ``exit_status`` still unset until one of them records it.

When it reads (:class:`Follower`): at once; on a commit to the store by another process
(hooks), seen by ``PRAGMA data_version`` on one read-only connection, checked every
:data:`POLL` seconds; and every :data:`TICK` seconds, asq's own cadence, for what changes with
time or with tmux alone (a board row going stale, recent output, a limit's reset, a pane that
died, a window that came). Each read is ONE store session for every project and ONE pane
listing per tmux server. Reads are :data:`COALESCE` seconds apart at least, so no stream prints
more than one line per project in that time.

It ends, exit 0 and nothing on stderr, when its parent process is gone, on SIGTERM or SIGINT,
or when its reader closes stdout: at the next write anywhere, and within :data:`POLL` seconds
with nothing to write on macOS (kqueue's ``EV_EOF``) and Linux (``POLLERR``). Windows can't see
a quiet closed pipe: an app there ends the process itself. stdin is never read.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import select
import signal
import sqlite3
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any

from aisquare.core import paths, procs
from aisquare.core.store import ContextStore
from aisquare.models import FleetAgentStatus, ProjectInfo
from aisquare.services import fleet as fleet_service

POLL = 0.25
"""Seconds between the cheap checks: a commit to the store, the parent, the reader."""

TICK = 2.0
"""Seconds between reads when nothing woke one: asq's refresh (``cli.ui.app``, 2.0 s)."""

COALESCE = 0.5
"""The fewest seconds between two reads, and so between two lines for one project."""

REFRESH = 30.0
"""The most seconds a read's store half is taken again (``fleet.read_fleet``'s ``reuse``) with
no commit to the store: a bound for any judgement by time the store's half holds."""

COUNTDOWN = re.compile(r"limit resets (?:in [0-9dhm ]+|now)")
"""The one part of a snapshot that changes with the clock alone: a limited agent's
``agents[].detail``, ``limit resets in 2h 10m (12:30)``, whose distance counts down. It is
left out of the comparison (:func:`_facts`), so it prints no line by itself; its clock time,
and the session's ``limit_resets_at``, stay in it."""

Render = Callable[[ProjectInfo, list[FleetAgentStatus]], dict[str, Any]]
"""A project's snapshot as ``fleet ls --json`` prints it (``cli.fleet.agents_json``)."""


def removed_line(project_id: str, codename: str | None) -> dict[str, Any]:
    """The line of a project gone from the sidebar (``--every-project``)."""
    return {"project": {"id": project_id}, "codename": codename, "removed": True}


def synced_line(projects: int) -> dict[str, Any]:
    """The line after ``--every-project --follow``'s start batch: every project is said."""
    return {"synced": True, "projects": projects}


class StoreWatch:
    """Whether another process committed to the store since the last look: ``PRAGMA
    data_version`` on one read-only connection, held open, which changes on another
    connection's commit and never on this process's own reads (``fleet.read_fleet`` writes
    nothing). A store that can't be opened read-only never says so, leaving the reads to the
    timer's cadence."""

    def __init__(self, database: Path) -> None:
        self._database = database
        self._connection: sqlite3.Connection | None = None
        self._version: int | None = None
        self.readable = False
        """The store answered the last look: one that does not never says it changed."""

    def _connect(self) -> None:
        """Opened at the first look, once the store exists (the first read made it)."""
        if self._connection is not None or not self._database.exists():
            return
        with contextlib.suppress(sqlite3.Error):
            uri = f"{self._database.resolve().as_uri()}?mode=ro"
            self._connection = sqlite3.connect(uri, uri=True, check_same_thread=False)
            self._version = self._read()

    def _read(self) -> int | None:
        if self._connection is None:
            return None
        try:
            row = self._connection.execute("PRAGMA data_version").fetchone()
        except sqlite3.Error:
            return None
        return int(row[0]) if row else None

    def changed(self) -> bool:
        if self._connection is None:
            self._connect()
            self.readable = self._version is not None
            return False
        now = self._read()
        self.readable = now is not None
        if now is None:
            return False
        moved = now != self._version
        self._version = now
        return moved

    def close(self) -> None:
        if self._connection is not None:
            with contextlib.suppress(sqlite3.Error):
                self._connection.close()


class ReaderWatch:
    """Whether the reader of ``fd`` (stdout) closed it, asked with nothing to write: kqueue's
    ``EV_EOF`` on macOS, ``POLLERR``/``POLLHUP`` elsewhere on POSIX (Linux). Neither waits. On
    Windows, or for a stdout that is no pipe, it never says so: the next write does."""

    def __init__(self, fd: int) -> None:
        self._fd = fd
        self._kqueue: Any = None
        self._poll: Any = None
        if sys.platform == "win32":
            return
        with contextlib.suppress(OSError, ValueError):
            if sys.platform == "darwin":
                self._kqueue = select.kqueue()
                change = select.kevent(fd, filter=select.KQ_FILTER_WRITE, flags=select.KQ_EV_ADD)
                self._kqueue.control([change], 0, 0)
            else:
                self._poll = select.poll()
                self._poll.register(fd, select.POLLERR | select.POLLHUP)

    def closed(self) -> bool:
        if sys.platform == "win32":
            return False
        try:
            if sys.platform == "darwin":
                if self._kqueue is not None:
                    events = self._kqueue.control(None, 1, 0)
                    return any(event.flags & select.KQ_EV_EOF for event in events)
            elif self._poll is not None:
                said = self._poll.poll(0)
                return any(events & (select.POLLERR | select.POLLHUP) for _, events in said)
        except (OSError, ValueError):
            return True
        return False

    def close(self) -> None:
        if self._kqueue is not None:
            with contextlib.suppress(OSError):
                self._kqueue.close()


class ParentWatch:
    """Whether the process that started this one is gone: re-parented (POSIX), or no longer
    alive (``core.procs.alive``, which never signals it: ``os.kill(pid, 0)`` ends a process
    on Windows)."""

    def __init__(self) -> None:
        self._parent = os.getppid()

    def gone(self) -> bool:
        if sys.platform != "win32" and os.getppid() != self._parent:
            return True
        return not procs.alive(self._parent)


@dataclass
class Follower:
    """The loop (:func:`run`): reads, compares, prints. ``choose`` picks the projects in a
    store session (one project, or the sidebar's), ``render`` makes each line, ``write``
    prints one (raising ``BrokenPipeError`` or ``OSError`` once the reader is gone).

    ``every``: ``--every-project``'s lines (a removed line, the synced line once); else one
    project's snapshot alone. The clocks and checks are seams for the tests."""

    choose: Callable[[ContextStore], Sequence[ProjectInfo]]
    render: Render
    write: Callable[[dict[str, Any]], None]
    live_only: bool = True
    every: bool = False
    store: StoreWatch | None = None
    reader: ReaderWatch | None = None
    parent: ParentWatch | None = None
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    read: Callable[..., fleet_service.FleetRead] | None = None
    """The read (``fleet.read_fleet``, looked up at each read when ``None``)."""
    wall: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    stop: bool = False
    printed: dict[str, str] = field(default_factory=dict)
    """Project id → the facts of the line last printed for it."""
    codenames: dict[str, str | None] = field(default_factory=dict)
    reads: int = 0
    """How many reads, and of them how many read the store."""
    ended_by: str = ""
    """Why :meth:`run` returned: ``parent``, ``reader``, ``stop`` (a signal), or empty."""
    store_reads: int = 0
    last: fleet_service.FleetRead | None = None
    settled: dict[str, fleet_service.Settled] = field(default_factory=dict)
    """The ended rows derived once (``fleet._statuses``), kept across reads."""
    derived: dict[str, list[FleetAgentStatus]] = field(default_factory=dict)
    """Project id → the statuses its last line was made of: the same again is no new line,
    and is not rendered again."""

    def batch(self, *, fresh: bool = True) -> int:
        """One read, and a line for each project whose facts changed since its last line (all
        of them, the first time); a removed line for each project gone, with ``every``. How
        many projects the read covered. Unless ``fresh``, the last read's store half is taken
        again while it holds (:meth:`_reusable`)."""
        reuse = None if fresh else self._reusable()
        reader = self.read or fleet_service.read_fleet
        read = reader(self.choose, live_only=self.live_only, reuse=reuse, settled=self.settled)
        self.last = read
        self.reads += 1
        self.store_reads += reuse is None
        projects, many = read.projects, read.many
        seen: set[str] = set()
        for project in projects:
            statuses = many.agents.get(project.id)
            if statuses is None:
                failure = many.errors.get(project.id)
                if not self.every and project.id not in self.printed and failure is not None:
                    raise failure  # at the start: `fleet ls`'s own error
                seen.add(project.id)  # mid-stream: its last line stands, as asq keeps it
                continue
            seen.add(project.id)
            if (
                project.id in self.printed
                and self.derived.get(project.id) == statuses
                and self.codenames.get(project.id) == project.codename
            ):
                continue  # nothing derived differently: no line, and nothing to render
            line = self.render(project, statuses)
            facts = _facts(line)
            if self.printed.get(project.id) != facts:
                self.write(line)
                self.printed[project.id] = facts
            self.derived[project.id] = statuses
            self.codenames[project.id] = project.codename
        if self.every:
            for gone in [project_id for project_id in self.printed if project_id not in seen]:
                self.write(removed_line(gone, self.codenames.pop(gone, None)))
                del self.printed[gone]
                self.derived.pop(gone, None)
        return len(seen)

    def _reusable(self) -> fleet_service.FleetRead | None:
        """The last read, for its store half to be taken again: younger than :data:`REFRESH`
        and before its own ``stale_at``."""
        last = self.last
        if last is None:
            return None
        now = self.wall()
        if (now - last.read_at).total_seconds() >= REFRESH:
            return None
        if last.stale_at is not None and now >= last.stale_at:
            return None
        return last

    def run(self, *, follow: bool = True) -> None:
        """The start batch (with ``every`` and ``follow``, then the synced line), then, while
        following, a read on each wake. Returns when it should end."""
        if self.store is not None:
            self.store.changed()  # its first look, before the first read: a commit after counts
        count = self.batch()
        if not follow:
            return
        if self.every:
            self.write(synced_line(count))
        cpu_mark("synced")
        last = self.clock()
        due = last + TICK
        pending = False
        while not self.stop:
            if self.parent is not None and self.parent.gone():
                self.ended_by = "parent"
                return
            if self.reader is not None and self.reader.closed():
                self.ended_by = "reader"
                return
            if self.store is not None and self.store.changed():
                pending = True
            now = self.clock()
            if (pending or now >= due) and now - last >= COALESCE:
                self.batch(fresh=pending)
                last = self.clock()
                due = last + TICK
                pending = False
            self.sleep(POLL)
        self.ended_by = "stop"


def _facts(line: Mapping[str, Any]) -> str:
    """A line's app-visible facts, to compare: the whole line, a limited agent's countdown
    aside (:data:`COUNTDOWN`)."""
    return COUNTDOWN.sub("limit resets", json.dumps(line, sort_keys=True, default=str))


def follow(
    follower: Follower,
    *,
    keep_following: bool = True,
) -> None:
    """Runs ``follower`` until it should end: SIGTERM and SIGINT end it quietly, a closed
    reader too. Once the reader is gone, stdout is pointed at the null device, so nothing the
    interpreter's exit flushes reaches a pipe no one reads (or says so on stderr)."""

    def stop(signum: int, frame: FrameType | None) -> None:
        follower.stop = True

    previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        follower.run(follow=keep_following)
    except (BrokenPipeError, ConnectionResetError):
        follower.ended_by = "reader"
    except OSError as exc:
        if exc.errno not in (errno.EPIPE, errno.EINVAL):
            raise
        follower.ended_by = "reader"
    finally:
        for sig, handler in previous.items():
            with contextlib.suppress(ValueError, TypeError):
                signal.signal(sig, handler)
        for watch in (follower.store, follower.reader):
            if watch is not None:
                watch.close()
    if keep_following:
        cpu_mark("end")
    if follower.ended_by == "reader":
        quiet_stdout()


CPU_FILE_ENV = "RLX_TEST_FOLLOW_CPU_FILE"
"""Tests only (#91's cost check, on an OS with no ``/proc``): when set, a following process
appends its CPU so far to this file, one JSON line after its start batch (``synced``) and one
as it ends (``end``), so a test reads its steady cost from the one process, its start aside."""


def cpu_mark(mark: str) -> None:
    """``{"mark", "own", "children"}``: this process's CPU seconds and its waited-for children's
    (its tmux clients), as ``resource.getrusage`` says, appended to :data:`CPU_FILE_ENV`'s file
    when that is set; nothing otherwise, and nothing on Windows."""
    path = os.environ.get(CPU_FILE_ENV)
    if not path or sys.platform == "win32":
        return
    import resource

    own = resource.getrusage(resource.RUSAGE_SELF)
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    line = {
        "mark": mark,
        "own": own.ru_utime + own.ru_stime,
        "children": children.ru_utime + children.ru_stime,
    }
    with contextlib.suppress(OSError), open(path, "a", encoding="utf-8") as file:
        file.write(json.dumps(line) + "\n")


def quiet_stdout() -> None:
    """stdout pointed at the null device: what the interpreter flushes at its exit goes
    nowhere, rather than raising ``BrokenPipeError`` on stderr for a reader that left."""
    with contextlib.suppress(OSError, ValueError):
        null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null, sys.stdout.fileno())
        os.close(null)


def watches() -> tuple[StoreWatch, ReaderWatch, ParentWatch]:
    """The three checks a real follower makes, on this process: the store, stdout, the
    parent."""
    return StoreWatch(paths.db_path()), ReaderWatch(sys.stdout.fileno()), ParentWatch()
