"""The rail's four calls (``services.rr_source``), answered from this laptop's store.

A studio is a project the person added (``project list``), in the order they added it, pinned
ones first. A post is a task of its board, with the lines that belong to it: a line of the task,
or one that names this task and no other (``#12``, ``task 12``). Every other line stands in no
post, and is counted apart.

What waits is ``rlx pending``'s list (``services.pending.list_local_waiting``), read with
``since=`` from the last line it read, so the rail and ``rlx pending`` count the same: the
questions and the notes the person took as theirs, for the person or the team, now or older. A
note that only names the person is not in it. The rail passes no reader of panes (reading a
pane starts a process): a dialog is answered in its pane, in rlx. The board only grows: a line
that a newer line replaces (``meta.replaces``) waits no more.

Who asked is the seat's own name, as ``rlx note --to`` knows it (``fleet_labels_for_sessions``),
never its role: with no name it is ``an agent``, answered in its terminal.

A question waits until a line names it as the one it answers (``meta.reply_to``, also how
``rlx pending close`` ends one): never by age, and never because somebody wrote after it. It
waits for the person (:data:`~aisquare.services.rr_source.ME`) when it is addressed to
nobody or to the person (the owner, a user, a human), for the team
(:data:`~aisquare.services.rr_source.TEAM`) when it is addressed to all, everyone or the team:
the words of ``rlx pending`` (``services.pending.OWNER_ROLES``, ``TEAM_ROLES``). A question to
an agent waits for that agent, and the rail does not show it. A question asked more than
:data:`OLDER_AFTER` before the waiting list was first opened on this laptop is older: it still
waits, and is counted apart.

Nothing here writes. The first read takes every line of every board once; each read after it
asks the store for the newest position first, and reads only the lines after the one it read
last, so a read every second costs one small query while nothing happens.
"""

from __future__ import annotations

import bisect
import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from aisquare.core.store import ContextStore, store_session, task_numbers_named
from aisquare.models import ProjectInfo, TeamEvent, TeamTask
from aisquare.services import pending
from aisquare.services.pending import PendingSources, WaitingItem
from aisquare.services.rr_source import (
    ME,
    TEAM,
    Changes,
    Counts,
    Need,
    Post,
    Posts,
    Studio,
)

STORE = "local"
"""The name of this source in a position (``Changes.store``): a position read from another
source is never read as one of this store's."""

OLDER_AFTER = pending.OLDER_AFTER
"""A question asked longer than this before the first open is older: ``rlx pending``'s rule."""

FIRST_OPEN_KEY = pending.FIRST_OPEN_KEY
"""Where the laptop keeps when its waiting list was first read (written once, by
``rlx pending``). Until it is there, the first open is when this source was made: the rail
writes nothing."""

LINE_KINDS: frozenset[str] = frozenset({"note", "decision", "question", "result"})
"""The lines a person reads: what ``rlx note`` writes. A task's own events are not lines."""

PAGE = 1000
"""Lines read in one go from one board."""

KEEP = 2000
"""Letters of a line kept for the screen: the last line of a post, and of the lines in no post."""

YOU = "you"
"""Who wrote a line that no agent wrote."""

NO_NAME = "an agent"
"""Who wrote a line whose seat has no name: never its role, which several seats share."""


def one_line(text: str) -> str:
    """``text`` on one line: every run of white space, line breaks too, as one space."""
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class _Line:
    seq: int
    at: datetime
    by: str
    text: str

    def said(self) -> str:
        return f"{self.by}: {one_line(self.text)}"


@dataclass
class _Board:
    """What the reads so far found on one board."""

    project: ProjectInfo
    cursor: int = 0
    tasks: dict[str, TeamTask] = field(default_factory=dict)
    numbers: dict[int, str] = field(default_factory=dict)
    authors: dict[str, str] = field(default_factory=dict)
    seats: dict[str, str | None] = field(default_factory=dict)
    """Each session's own name, as ``rlx note --to`` knows it; ``None`` for none."""
    line_session: dict[str, str | None] = field(default_factory=dict)
    """Each line's session, by the line's id: who asked a question of the list."""
    replaced: set[str] = field(default_factory=set)
    answered: dict[str, int] = field(default_factory=dict)
    """Each question a line answers, by its id, with the position of that line."""
    post_lines: dict[str, tuple[int, _Line]] = field(default_factory=dict)
    unplaced: int = 0
    last_unplaced: _Line | None = None
    line_seqs: list[int] = field(default_factory=list)
    last_at: datetime | None = None

    def post_of(self, event: TeamEvent) -> str | None:
        """The task ``event`` belongs to: its own, or the one task its words name."""
        return self.post_of_words(event.task_id, event.text)

    def post_of_words(self, task_id: str | None, text: str) -> str | None:
        """The task of a line with ``task_id`` and ``text``: its own, or the one task its
        words name."""
        if task_id and task_id in self.tasks:
            return task_id
        named = {self.numbers[n] for n in task_numbers_named(text) if n in self.numbers}
        return next(iter(named)) if len(named) == 1 else None


class LocalRailSource:
    """:class:`~aisquare.services.rr_source.RailSource` over this laptop's store.

    One per screen. Its calls may come from different worker threads, one after another; a
    lock keeps two from reading at once."""

    def __init__(self) -> None:
        self._boards: dict[str, _Board] = {}
        self._order: list[str] = []
        self._newest = -1
        self._lock = threading.Lock()
        self._sources = PendingSources(dialogs=lambda now: [])
        """Made once and kept: ``rlx pending`` keeps the last good dialogs by it, in memory."""
        self._waiting: dict[str, WaitingItem] = {}
        self._waiting_seq: int | None = None

    # --- the four calls ------------------------------------------------------------------

    def studios(self) -> list[Studio]:
        with self._lock:
            self._catch_up()
            needs = self._needs()
            out = []
            for project_id in self._order:
                board = self._boards[project_id]
                mine = [n for n in needs if n.studio_id == project_id]
                counts = Counts(
                    me=sum(n.group == ME and not n.older for n in mine),
                    team=sum(n.group == TEAM and not n.older for n in mine),
                    older=sum(n.older for n in mine),
                )
                newest = board.line_seqs[-1] if board.line_seqs else 0
                out.append(
                    Studio(
                        project_id,
                        _name(board.project),
                        counts,
                        board.last_at,
                        newest,
                        str(board.project.root),
                    )
                )
            return out

    def needs(self) -> list[Need]:
        with self._lock:
            self._catch_up()
            return self._needs()

    def posts(self, studio_id: str, limit: int = 200) -> Posts:
        with self._lock:
            self._catch_up()
            board = self._boards.get(studio_id)
            if board is None:
                return Posts([], 0, "", None)
            return Posts(
                _posts(board)[:limit],
                board.unplaced,
                board.last_unplaced.said() if board.last_unplaced else "",
                board.last_unplaced.at if board.last_unplaced else None,
            )

    def changes(self, studio_id: str, since: tuple[str, int] | None) -> Changes:
        with self._lock:
            self._catch_up()
            board = self._boards.get(studio_id)
            if board is None:
                return Changes(STORE, self._newest, True, 0, [], [], [], 0)
            snapshot = since is None or since[0] != STORE
            seq = 0 if snapshot or since is None else since[1]
            lines = len(board.line_seqs) - bisect.bisect_right(board.line_seqs, seq)
            return Changes(
                STORE,
                self._newest,
                snapshot,
                lines,
                [p for p in _posts(board) if p.seq > seq],
                [n for n in self._needs() if n.studio_id == studio_id and n.seq > seq],
                [q for q, at in board.answered.items() if at > seq and q in self._waiting],
                board.unplaced,
            )

    # --- the reads -----------------------------------------------------------------------

    def _catch_up(self) -> None:
        """Read what is new since the last read, if anything is."""
        if self._read_boards():
            self._read_waiting()

    def _read_waiting(self) -> None:
        """``rlx pending``'s list, from the last line it read: it writes nothing."""
        read = pending.list_local_waiting(sources=self._sources, since=self._waiting_seq)
        if self._waiting_seq is None:
            self._waiting = {}
        for item in read.items:
            if item.source.type == "board":
                self._waiting[item.id] = item
        for ended in read.ended:
            self._waiting.pop(ended, None)
        self._waiting_seq = read.seq

    def _read_boards(self) -> bool:
        """The boards' lines since the last read: whether any came."""
        with store_session() as store:
            projects = _studio_order(store.list_projects())
            self._order = [p.id for p in projects]
            for project in projects:
                board = self._boards.get(project.id)
                if board is None:
                    self._boards[project.id] = _Board(project)
                    self._load_tasks(store, self._boards[project.id])
                else:
                    board.project = project
            newest = store.newest_event_seq()
            if newest == self._newest:
                return False
            for project_id in self._order:
                self._read_board(store, self._boards[project_id])
            self._newest = newest
            return True

    def _load_tasks(self, store: ContextStore, board: _Board) -> None:
        board.tasks = {task.id: task for task in store.team_tasks(board.project.id)}
        board.numbers = {t.number: t.id for t in board.tasks.values() if t.number is not None}

    def _read_board(self, store: ContextStore, board: _Board) -> None:
        while True:
            page = store.events_since(board.project.id, board.cursor, limit=PAGE)
            if not page:
                return
            self._learn_authors(store, board, page)
            if any(e.kind.startswith("task_") or _unknown_task(board, e) for e in page):
                self._load_tasks(store, board)
            for event in page:
                self._take(board, event)
                board.cursor = max(board.cursor, event.seq)
            if len(page) < PAGE:
                return

    def _learn_authors(self, store: ContextStore, board: _Board, page: Iterable[TeamEvent]) -> None:
        unknown = {e.session_id for e in page if e.session_id and e.session_id not in board.authors}
        if not unknown:
            return
        labels = store.fleet_labels_for_sessions(unknown)
        own = {s.id: s.label for s in store.board_sessions(board.project.id, unknown)}
        for session_id in unknown:
            name = labels.get(session_id) or own.get(session_id) or None
            board.seats[session_id] = name
            board.authors[session_id] = name or NO_NAME

    def _take(self, board: _Board, event: TeamEvent) -> None:
        meta = event.meta or {}
        reply_to, replaces = meta.get("reply_to"), meta.get("replaces")
        if isinstance(reply_to, str) and reply_to:
            board.answered.setdefault(reply_to, event.seq)
        if isinstance(replaces, str) and replaces:
            board.replaced.add(replaces)
        if event.kind not in LINE_KINDS:
            return
        board.line_session[event.id] = event.session_id
        at = event.created_at if event.created_at.tzinfo else event.created_at.replace(tzinfo=UTC)
        by = board.authors.get(event.session_id or "", YOU) if event.session_id else YOU
        line = _Line(event.seq, at, by, event.text[:KEEP])
        board.line_seqs.append(event.seq)
        board.last_at = at if board.last_at is None else max(board.last_at, at)
        post = board.post_of(event)
        if post is None:
            board.unplaced += 1
            board.last_unplaced = line
        else:
            count, _last = board.post_lines.get(post, (0, line))
            board.post_lines[post] = (count + 1, line)

    def _needs(self) -> list[Need]:
        out = []
        for item in self._waiting.values():
            board = self._boards.get(item.project)
            if (
                board is None
                or item.group == "not_sure"
                or item.id in board.answered
                or item.id in board.replaced
                or item.audience not in (ME, TEAM)
            ):
                continue
            session = board.line_session.get(item.id)
            seat = board.seats.get(session) if session else None
            at = item.created if item.created.tzinfo else item.created.replace(tzinfo=UTC)
            out.append(
                Need(
                    comment_id=item.id,
                    studio_id=item.project,
                    post_id=board.post_of_words(item.task_id, item.text),
                    group=ME if item.audience == ME else TEAM,
                    line=one_line(item.text),
                    words=item.text,
                    by=(seat or NO_NAME) if session else YOU,
                    at=at,
                    ends_with=item.ends_with,
                    version=item.words_version,
                    older=item.group == "older",
                    seq=item.seq or 0,
                    to=seat,
                )
            )
        return sorted(out, key=lambda n: (n.at, n.seq))


def _name(project: ProjectInfo) -> str:
    return project.nickname or project.root.name or project.id


def _studio_order(projects: list[ProjectInfo]) -> list[ProjectInfo]:
    """Pinned studios first, in pin order; then the others in the order they were added."""
    far = datetime.max.replace(tzinfo=UTC)

    def key(project: ProjectInfo) -> tuple[bool, datetime, datetime, str]:
        return (
            project.pinned_at is None,
            _aware(project.pinned_at) or far,
            _aware(project.onboarded_at) or far,
            _name(project),
        )

    return sorted(projects, key=key)


def _aware(moment: datetime | None) -> datetime | None:
    if moment is None:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _unknown_task(board: _Board, event: TeamEvent) -> bool:
    if event.task_id and event.task_id not in board.tasks:
        return True
    return any(n not in board.numbers for n in task_numbers_named(event.text))


def _posts(board: _Board) -> list[Post]:
    """The board's posts, newest first: each task with a line, and each open task."""
    out = []
    for task in board.tasks.values():
        count, last = board.post_lines.get(task.id, (0, None))
        if count == 0 and task.status not in ("todo", "doing", "review", "blocked"):
            continue
        updated = _aware(task.updated_at) or task.updated_at
        at = max(updated, last.at) if last else updated
        out.append(
            Post(
                id=task.id,
                title=one_line(task.title),
                last_activity_at=at,
                last=last.said() if last else "",
                comments=count,
                seq=last.seq if last else 0,
            )
        )
    return sorted(out, key=lambda p: (p.last_activity_at, p.seq), reverse=True)
