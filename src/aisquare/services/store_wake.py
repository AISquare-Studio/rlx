"""The TUI wakes on the store (#89, handoff 1.9): what an agent's hook or another ``rlx`` writes is
on screen in under a second, and nothing is read that nothing changed.

The store is the thing to watch, and not rlxd's events: rlxd sees none of these changes. Agents'
hooks write them to the store, as every ``rlx`` command does, and a process that can read the
store needs nobody to tell it about it.

**A commit is not a change.** Each hook of each agent commits, its heartbeat alone most often, and
in a busy fleet one lands every moment. A full read of the fleet asks tmux and paints: for each
commit, it cost four times what the 2 s tick does. So a commit costs a :class:`Look`: the rows a
view is made from, as the store has them, and no others. Only one that differs from the last wakes
its view.

- **What is left out is named** (:data:`MASKED`): a column nobody masked counts, a new one too.
- **Ended rows are not read again**: only those the fleet still shows (:data:`FLEET`).
- **A wrong mask, or a table no look reads, costs time and nothing else.** The view's own tick
  goes on as it did, and shows it then.

**One thread for all the views** (:class:`StoreWake`): it asks SQLite whether anybody committed
(``fleet_follow.StoreWatch``) every :data:`POLL` seconds, and looks at most once in
:data:`COALESCE`. A store that can't be read says nothing: no view is woken, nothing is shown of
it, and the next look waits for a view's own tick. One that was replaced by another file is
opened anew (:func:`_file_at`): the connection to the old one would be silent for good.

**The thread never ends by itself.** Anything a turn raises, a view's wake that calls into a loop
that is closing among it, is told once a streak and the next turn goes on. Until a turn works
again, and for good if the thread ended all the same, the store counts as not watched
(:attr:`StoreWake.watching`): every view reads on its own tick, as with no wake.

Remote polls its wake from its own scanning thread (``remote_needs``), and :meth:`StoreWake.open`
is the TUI's.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType

from aisquare.services.fleet_follow import StoreWatch

log = logging.getLogger(__name__)

POLL = 0.25
"""Seconds between the questions whether anybody committed."""
COALESCE = 0.5
"""The fewest seconds between two looks, and so between two wakes of a view."""
QUIET = 30.0
"""The most seconds a view may go without a read of a store nobody writes to
(:attr:`Follower.quiet`)."""

MASKED: Mapping[str, frozenset[str]] = {
    "team_session": frozenset({"last_seen_at", "cursor"}),
    "team_task": frozenset({"claim_expires_at"}),
    "team_meta": frozenset({"updated_at"}),
}
"""What a look leaves out, by table: what every hook writes whether or not anything happened. A
session's heartbeat and its place in the stream say nothing a row shows that its ``state`` does
not, but for how long it was silent, which the tick reads; and each heartbeat renews the claim
of the session's task."""

SIGNALS = "signal/"
PARKED = "autostop:parked:"
"""The store meta keys the fleet's frame is made from: the named states, a fleet's pause among
them (``team._SIGNALS``), and the agents auto-stop parked (``fleet.AUTO_PARKED``)."""

Row = tuple[object, ...]
Key = tuple[str, object]
"""A row: its table, and its first column."""


@dataclass(frozen=True)
class Look:
    """What one view is made from: for each table, the rows of it, as SQL after ``FROM``. Named
    parameters: ``:recent``, the start of the time an ended row is still shown for, and those in
    ``given``."""

    tables: tuple[tuple[str, str], ...]
    given: Mapping[str, str] = field(default_factory=dict)
    sums: tuple[tuple[str, str], ...] = ()
    """What is counted and not read, by name: one row each, as a whole ``SELECT``."""


def _under(prefix: str) -> str:
    """The keys that begin with ``prefix``, as a range of the primary key."""
    after = prefix[:-1] + chr(ord(prefix[-1]) + 1)
    return f"key >= '{prefix}' AND key < '{after}'"


FLEET = Look(
    (
        (
            "fleet_agent",
            "fleet_agent WHERE ended_at IS NULL OR ended_at >= :recent OR paused_at IS NOT NULL",
        ),
        (
            "team_session",
            "team_session WHERE id IN (SELECT session_id FROM fleet_agent WHERE ended_at IS NULL)",
        ),
        ("project", "project"),
        ("project_group", "project_group"),
        ("team_meta", f"team_meta WHERE {_under(SIGNALS)} OR {_under(PARKED)}"),
    )
)
"""The sidebar's and the agents' views': the agents that run, are paused or ended lately, the
sessions of those that run, the projects and their groups, and the named states."""


def board(project_id: str) -> Look:
    """One project's board's: its live sessions, its agents that run, its open tasks, its closed
    ones counted, and its newest line."""
    return Look(
        (
            (
                "team_session",
                "team_session WHERE project_id = :project AND ended_at IS NULL",
            ),
            ("fleet_agent", "fleet_agent WHERE project_id = :project AND ended_at IS NULL"),
            (
                "team_task",
                "team_task WHERE project_id = :project AND status NOT IN ('done', 'dropped')",
            ),
        ),
        {"project": project_id},
        (
            (
                "closed tasks",
                "SELECT COUNT(*), MAX(updated_at) FROM team_task "
                "WHERE project_id = :project AND status IN ('done', 'dropped')",
            ),
            ("newest line", "SELECT MAX(seq) FROM team_event WHERE project_id = :project"),
        ),
    )


NEEDS = Look(
    (
        *FLEET.tables,
        ("team_task", "team_task WHERE status NOT IN ('done', 'dropped')"),
    ),
    sums=(("newest line", "SELECT MAX(seq) FROM team_event"),),
)
"""The phone's needs' (``remote_needs``): the fleet's, every open task, whose close ends a card,
and the newest line of every board, whatever its kind: the scan reads a board's newest lines as
they come. What no commit says, a dialog on a screen or tmux gone, is the 3 s scan's."""


Seen = dict[Key, Row]


class Looker:
    """Looks, over one read-only connection kept open. ``None`` for a store that can't be read:
    locked, gone, or of another shape."""

    def __init__(self, database: Path, recent: timedelta) -> None:
        self._database = database
        self._recent = recent
        self._connection: sqlite3.Connection | None = None
        self._columns: dict[str, str] = {}
        self._lock = threading.Lock()

    def look(self, at: Look) -> Seen | None:
        with self._lock:
            try:
                return self._look(at)
            except (sqlite3.Error, OSError, ValueError):
                self._close()  # opened again at the next look: it may be another file by then
                return None
            except Exception:
                self._close()  # and the wake tells it, once a streak
                raise

    def _look(self, at: Look) -> Seen:
        if self._connection is None:
            uri = f"{self._database.resolve(strict=True).as_uri()}?mode=ro"
            self._connection = sqlite3.connect(uri, uri=True, check_same_thread=False, timeout=0.2)
            self._columns = {}
        connection = self._connection
        given = {**at.given, "recent": (datetime.now(UTC) - self._recent).isoformat()}
        seen: Seen = {}
        for table, rows in at.tables:
            for row in connection.execute(f"SELECT {self._visible(table)} FROM {rows}", given):
                seen[(table, row[0])] = row
        for name, query in at.sums:
            seen[(name, "")] = connection.execute(query, given).fetchone()
        return seen

    def _visible(self, table: str) -> str:
        """``table``'s columns but the masked ones, its first one first: read from the store, so a
        column added to it counts from the first look on."""
        known = self._columns.get(table)
        if known is None:
            assert self._connection is not None
            named = [row[1] for row in self._connection.execute(f"PRAGMA table_info({table})")]
            masked = MASKED.get(table, frozenset())
            known = ", ".join(name for name in named if name not in masked)
            self._columns[table] = known
        return known

    def close(self) -> None:
        with self._lock:
            self._close()

    def _close(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            with contextlib.suppress(sqlite3.Error):
                connection.close()


class Follower:
    """One view that is woken: what it last read, and whether it reads now.

    A read is bracketed (``with follower.reading() as read``), so a commit that lands while it runs
    is looked at once it is over, and what the read wrote itself (``read.wrote``) wakes nobody."""

    def __init__(self, wake: StoreWake, look: Look, on_wake: Callable[[], object]) -> None:
        self._wake = wake
        self.look = look
        self.on_wake = on_wake
        self.seen: Seen | None = None
        """The store as the view's last read found it, or the wake it was last sent for."""
        self.wrote: frozenset[object] = frozenset()
        self.reads = 0
        """How many reads run now."""
        self.pending = True
        """Somebody committed since the last look, or may have."""
        self.news = True
        """Somebody committed since the view's last read began, whatever a look made of it."""
        self.read_at = 0.0
        """When that read began, on the wake's clock."""

    def rest(self) -> None:
        """The view is off screen: nothing is looked at for it until its next read."""
        self.seen = None

    def reading(self) -> Reading:
        return Reading(self)

    @property
    def quiet(self) -> bool:
        """Nobody committed since the view's last read began: it has nothing new to read. Not so
        after a commit a look saw nothing in: what is masked is the tick's to read. Nor for longer
        than :data:`QUIET`, for what a read judges by the time. A store that can't be watched is
        never quiet."""
        return (
            self._wake.watching
            and self.seen is not None
            and not self.news
            and self._wake.clock() - self.read_at < QUIET
        )

    def stop(self) -> None:
        self._wake.unfollow(self)


class Reading:
    """One read of a view's, from before it opens the store to after it wrote."""

    def __init__(self, follower: Follower) -> None:
        self._follower = follower
        self.wrote: Collection[object] = ()
        """The first columns of the rows this read wrote itself: a dead agent's, its session's."""

    def __enter__(self) -> Reading:
        self._follower._wake._read_begins(self._follower)
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self._follower._wake._read_ended(self._follower, frozenset(self.wrote))


class Unwatched:
    """A read of a view that nothing wakes: :class:`Reading`'s shape, and no more."""

    wrote: Collection[object] = ()

    def __enter__(self) -> Unwatched:
        return self

    def __exit__(self, *_: object) -> None:
        return None


def reading(follower: Follower | None) -> Reading | Unwatched:
    """The brackets of one read of ``follower``'s view, or of one that has none."""
    return Unwatched() if follower is None else follower.reading()


def _file_at(database: Path) -> tuple[int, int] | None:
    """Which file the store is now, ``None`` for none."""
    try:
        found = os.stat(database)
    except OSError:
        return None
    return found.st_dev, found.st_ino


class StoreWake:
    """The views woken by ``database``'s commits, on one thread of its own."""

    def __init__(
        self, database: Path, recent: timedelta, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._database = database
        self._file = _file_at(database)
        self._watch = StoreWatch(database)
        self._looker = Looker(database, recent)
        self.clock = clock
        self._followers: list[Follower] = []
        self._lock = threading.Lock()
        self._over = threading.Event()
        self._looked_at = -COALESCE
        self._read = False
        """The store was read at the last look, and no turn failed since."""
        self._failing = False
        """A turn failed, and none worked since: told once (:meth:`_failure_told`)."""
        self._worker: threading.Thread | None = None
        self.looks = 0
        """How many looks were taken, for the tests and the cost."""

    @property
    def watching(self) -> bool:
        """Every commit to the store is heard: it is read, it is the file that was opened, and the
        thread that hears it, when one was opened, is alive."""
        if self._worker is not None and not self._worker.is_alive():
            return False
        return self._read and self._watch.readable and _file_at(self._database) == self._file

    def follow(self, look: Look, on_wake: Callable[[], object]) -> Follower:
        """``on_wake`` is called, on this one's thread, when ``look`` differs."""
        follower = Follower(self, look, on_wake)
        with self._lock:
            self._followers.append(follower)
        return follower

    def unfollow(self, follower: Follower) -> None:
        with self._lock:
            self._followers = [each for each in self._followers if each is not follower]

    def open(self) -> None:
        """A thread of its own takes a turn every :data:`POLL` seconds."""
        worker = threading.Thread(target=self._keep_looking, name="store-wake", daemon=True)
        self._worker = worker
        worker.start()  # a local's: the config-write guard reads self._worker.start() as start()

    def close(self) -> None:
        """No view is woken from now on. The store is let go of now, or by the thread as it ends."""
        self._over.set()
        with self._lock:
            self._followers = []
        if self._worker is None:
            self._store_let_go()

    def _keep_looking(self) -> None:
        try:
            while not self._over.wait(POLL):
                self.poll()
        finally:
            self._store_let_go()

    def _store_let_go(self) -> None:
        self._watch.close()
        self._looker.close()

    def poll(self) -> None:
        """One turn: whether anybody committed, and the looks that are due. It never raises: what
        fails is told once a streak (:meth:`_failure_told`), and the next turn goes on."""
        try:
            failed = self._turn_taken()
        except Exception:
            self._failure_told()
        else:
            if failed is not None:  # a streak ends at a look that worked, not at a quiet turn
                self._failing = failed

    def _failure_told(self) -> None:
        """Tell a failure once a streak; till a turn works, the store counts as not watched."""
        self._read = False
        level = logging.DEBUG if self._failing else logging.WARNING
        self._failing = True
        log.log(level, "the store's wake failed; it goes on at its next turn", exc_info=True)

    def _turn_taken(self) -> bool | None:
        """The turn; whether a view's look or wake failed, ``None`` when nothing was looked at."""
        file = _file_at(self._database)
        if file != self._file:
            self._watch.close()
            self._looker.close()
            self._file, self._watch = file, StoreWatch(self._database)
            with self._lock:
                for follower in self._followers:
                    follower.pending = follower.news = True
        with self._lock:
            followers = list(self._followers)
            if self._watch.changed():
                for follower in followers:
                    follower.pending = follower.news = True
            due = [f for f in followers if f.pending and not f.reads and f.seen is not None]
        if not due or self.clock() - self._looked_at < COALESCE:
            return None
        self._looked_at = self.clock()
        failed = False
        for follower in due:
            try:
                self._look(follower)
            except Exception:  # one view's wake: the others are looked at all the same
                failed = True
                self._failure_told()
        return failed

    def _look(self, follower: Follower) -> None:
        with self._lock:
            if follower.reads:
                return  # one began meanwhile, and takes its own look
            follower.pending = False
            wrote, follower.wrote = follower.wrote, frozenset()
            before = follower.seen
        now = self._seen(follower.look)
        with self._lock:
            if follower.reads:
                return
            if now is None:
                # Not tried again until the view's own tick, which is what is left then.
                follower.seen = None
                return
            follower.seen = now
        if before is None or not _differs(before, now, wrote):
            return
        if follower in self._followers and not self._over.is_set():
            follower.on_wake()

    def _seen(self, look: Look) -> Seen | None:
        self.looks += 1
        seen = self._looker.look(look)
        self._read = seen is not None
        return seen

    def _read_begins(self, follower: Follower) -> None:
        """A read's start. It never raises: one that did left ``reads`` up for good, so the view
        was never woken again, and Remote's scan, which it brackets, ran again at once and on
        without end. What fails is told once a streak, and the view reads on its own tick."""
        with self._lock:
            follower.reads += 1
            follower.pending = follower.news = False
            follower.read_at = self.clock()
            follower.wrote = frozenset()
        try:
            seen = self._look_before_read(follower)
        except Exception:
            self._failure_told()
            seen = None
        with self._lock:
            follower.seen = seen

    def _look_before_read(self, follower: Follower) -> Seen | None:
        """The look a read begins with: what lands between it and the read is looked at twice.
        Nothing once closed: a read on another thread (Remote's) may begin as the wake's owner
        closes it, and one that closed it while it looked lets go of what the look opened."""
        with self._lock:
            if not self._watch.readable:
                self._watch.changed()  # its first look: a commit after this read began counts
        if self._over.is_set():
            return None
        seen = self._seen(follower.look)
        if self._over.is_set():
            self._looker.close()
            return None
        if seen is not None:
            self._failing = False
        return seen

    def _read_ended(self, follower: Follower, wrote: frozenset[object]) -> None:
        with self._lock:
            follower.reads -= 1
            follower.wrote |= wrote


def _differs(before: Seen, now: Seen, wrote: Collection[object]) -> bool:
    """Whether a row a person could see is not what it was, but for those the view's own last read
    ``wrote``."""
    if before == now:
        return False
    return any(
        key[1] not in wrote and before.get(key) != now.get(key)
        for key in before.keys() | now.keys()
    )
