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

Who asked is the seat's own name, as ``rlx note --to`` knows it (``pending.asker_name``, the one
rule for the list and the rail), never its role: with no name it is ``an agent``, answered in its
terminal.

A question waits until ``rlx pending`` ends it (today ``rlx pending close N``): one rule, in
that list, so the two never disagree. Never by age, and never because somebody wrote after it. It
waits for the person (:data:`~aisquare.services.rr_source.ME`) when it is addressed to
nobody or to the person (the owner, a user, a human), for the team
(:data:`~aisquare.services.rr_source.TEAM`) when it is addressed to all, everyone or the team:
the words of ``rlx pending`` (``services.pending.OWNER_ROLES``, ``TEAM_ROLES``). A question to
an agent waits for that agent, and the rail does not show it. A question asked more than
:data:`OLDER_AFTER` before the waiting list was first opened on this laptop is older: it still
waits, and is counted apart.

Nothing here writes. A studio's board is read whole the first time it is asked for (the open
one first, then one more at each read, so the first screen waits for one board, not all); each
read after it
asks the store for the newest position first, and reads only the lines after the one it read
last, so a read every second costs one small query while nothing happens.
"""

from __future__ import annotations

import bisect
import contextlib
import re
import threading
from collections.abc import Iterable, Iterator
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

NO_NAME = pending.NO_NAME
"""Who wrote a line whose seat has no name: never its role, which several seats share."""


def one_line(text: str) -> str:
    """``text`` on one line: every run of white space, line breaks too, as one space."""
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class _Line:
    seq: int
    at: datetime
    said: str
    """``by: words``, on one line, made once as the line is read."""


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
    loaded: bool = False
    """Whether the board's lines are read: posts and lines in no post exist only then."""
    version: int = 0
    """Moves with each line or task read: the posts are built again only then."""
    posts_cache: tuple[int, list[Post]] | None = None
    latest: int = 0
    """The board's newest event, of any kind: what a studio's news is measured by."""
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
        self._in_read = False
        self._fresh = False
        """Inside :meth:`reading`, whether the store was asked already: the calls of one read
        ask it once."""
        self._needs_cache: tuple[int, list[Need]] | None = None
        self._waiting_version = 0
        self._ended: dict[str, tuple[str, int]] = {}
        self._in_a_session: dict[str, bool] = {}
        """The questions ``rlx pending`` ended while the rail read: their studio and where."""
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
                out.append(
                    Studio(
                        project_id,
                        _name(board.project),
                        counts,
                        board.last_at,
                        board.latest,
                        str(board.project.root),
                    )
                )
            self._load_one_more()
            return out

    def needs(self) -> list[Need]:
        with self._lock:
            self._catch_up()
            return self._needs()

    def posts(self, studio_id: str, limit: int = 200, *, wait: bool = True) -> Posts:
        with self._lock:
            self._catch_up()
            board = self._boards.get(studio_id)
            if board is None:
                return Posts([], 0, "", None)
            if not board.loaded:
                if not wait:
                    return Posts([], 0, "", None, ready=False)
                self._load(board)
            return Posts(
                _posts(board)[:limit],
                board.unplaced,
                board.last_unplaced.said if board.last_unplaced else "",
                board.last_unplaced.at if board.last_unplaced else None,
            )

    def changes(self, studio_id: str, since: tuple[str, int] | None) -> Changes:
        with self._lock:
            self._catch_up()
            board = self._boards.get(studio_id)
            if board is None:
                return Changes(STORE, self._newest, True, 0, [], [], [], 0)
            if not board.loaded:
                self._load(board)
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
                [q for q, (where, at) in self._ended.items() if where == studio_id and at > seq],
                board.unplaced,
            )

    # --- the reads -----------------------------------------------------------------------

    @contextlib.contextmanager
    def reading(self) -> Iterator[None]:
        """One read of the screen: its calls ask the store once, so a read with nothing new
        opens the store once and reads nothing more. Outside it, every call asks."""
        with self._lock:
            self._in_read, self._fresh = True, False
        try:
            yield
        finally:
            with self._lock:
                self._in_read = False

    def _catch_up(self) -> None:
        """Read what is new since the last read, if anything is."""
        if self._in_read and self._fresh:
            return
        self._fresh = True
        if self._read_boards():
            self._read_waiting()

    def _written_in_a_session(self, line_id: str) -> bool:
        """Whether a session wrote the line of an asker with no name (a seat with no label has a
        terminal; a line with no session has none): one look in the store for each such line."""
        if line_id not in self._in_a_session:
            with store_session() as store:
                event = store.get_event(line_id)
            self._in_a_session[line_id] = event is not None and event.session_id is not None
        return self._in_a_session[line_id]

    def _read_waiting(self) -> None:
        """``rlx pending``'s list, from the last line it read: it writes nothing."""
        read = pending.list_local_waiting(sources=self._sources, since=self._waiting_seq)
        if self._waiting_seq is None:
            self._waiting = {}
        for item in read.items:
            if item.source.type == "board":
                self._waiting[item.id] = item
        for ended in read.ended:
            gone = self._waiting.pop(ended, None)
            if gone is not None:  # where it ended: its own board's position, not any board's
                self._ended[ended] = (gone.project, _newest_of_its_board(gone.project))
        self._waiting_seq = read.seq
        self._waiting_version += 1

    def _read_boards(self) -> bool:
        """The boards' lines since the last read: whether any came."""
        with store_session() as store:
            projects = _studio_order(store.list_projects())
            self._order = [p.id for p in projects]
            for project in projects:
                board = self._boards.get(project.id)
                if board is None:
                    self._boards[project.id] = _Board(project)
                else:
                    board.project = project
            newest = store.newest_event_seq()
            if newest == self._newest:
                return False
            for project_id in self._order:
                board = self._boards[project_id]
                board.latest = store.latest_seq(project_id)
                if board.loaded and board.latest > board.cursor:
                    self._load_tasks(store, board)
                    self._read_board(store, board)
            self._newest = newest
            return True

    def _load(self, board: _Board) -> None:
        """Read one board whole: its tasks and every line of it."""
        with store_session() as store:
            self._load_tasks(store, board)
            self._read_board(store, board)
        board.loaded = True

    def _load_one_more(self) -> None:
        """One board not read yet, in the studios' order: all of them fill in, one per read.
        Not at the first read, which waits for the studio it opens on alone."""
        if not any(board.loaded for board in self._boards.values()):
            return
        board = next((self._boards[i] for i in self._order if not self._boards[i].loaded), None)
        if board is not None:
            self._load(board)

    def _load_tasks(self, store: ContextStore, board: _Board) -> None:
        board.version += 1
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
        for session_id in unknown:
            name = pending.asker_name(store, session_id)
            board.seats[session_id] = name
            board.authors[session_id] = name or NO_NAME

    def _take(self, board: _Board, event: TeamEvent) -> None:
        if event.kind not in LINE_KINDS:
            return
        at = event.created_at if event.created_at.tzinfo else event.created_at.replace(tzinfo=UTC)
        by = (  # a session's seat first; with none, the agent's mark, else the person
            board.authors.get(event.session_id, YOU)
            if event.session_id
            else NO_NAME
            if event.actor == "agent"
            else YOU
        )
        line = _Line(event.seq, at, f"{by}: {one_line(event.text[:KEEP])}")
        board.version += 1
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
        """What waits, built once for each read of the list (and when a board is read: a post's
        title)."""
        version = self._waiting_version + sum(b.version for b in self._boards.values())
        if self._needs_cache is not None and self._needs_cache[0] == version:
            return self._needs_cache[1]
        out = []
        for item in self._waiting.values():
            board = self._boards.get(item.project)
            if board is None or item.group == "not_sure" or item.audience not in (ME, TEAM):
                continue
            at = item.created if item.created.tzinfo else item.created.replace(tzinfo=UTC)
            out.append(
                Need(
                    comment_id=item.id,
                    studio_id=item.project,
                    post_id=board.post_of_words(item.task_id, item.text),
                    group=ME if item.audience == ME else TEAM,
                    line=one_line(item.text),
                    words=item.text,
                    by=item.asker,
                    at=at,
                    ends_with=item.ends_with,
                    version=item.words_version,
                    older=item.group == "older",
                    seq=item.seq or 0,
                    to=None if item.asker in (NO_NAME, YOU) else item.asker,
                    pane=item.asker != NO_NAME or self._written_in_a_session(item.id),
                )
            )
        needs = sorted(out, key=lambda n: (n.at, n.seq))
        self._needs_cache = (version, needs)
        return needs


def _name(project: ProjectInfo) -> str:
    return project.nickname or project.root.name or project.id


def _studio_order(projects: list[ProjectInfo]) -> list[ProjectInfo]:
    """Pinned studios first, in pin order; then the others in the order they were added."""
    far = datetime.max.replace(tzinfo=UTC)

    def key(project: ProjectInfo) -> tuple[bool, datetime, datetime, str]:
        return (
            project.pinned_at is None,
            _as_utc(project.pinned_at) or far,
            _as_utc(project.onboarded_at) or far,
            _name(project),
        )

    return sorted(projects, key=key)


def _as_utc(moment: datetime | None) -> datetime | None:
    if moment is None:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _unknown_task(board: _Board, event: TeamEvent) -> bool:
    if event.task_id and event.task_id not in board.tasks:
        return True
    return any(n not in board.numbers for n in task_numbers_named(event.text))


def _newest_of_its_board(project_id: str) -> int:
    """The newest line of a question's board, looked up right after rlx pending's read found
    that the question ended: at or after the line that ended it, even one written after the
    boards were read, so a bar can still say that it ended. rlx pending's rule says WHETHER it
    ended; this says only WHERE. One look in the store for each question that ended."""
    with store_session() as store:
        return store.latest_seq(project_id)


def _posts(board: _Board) -> list[Post]:
    """The board's posts, newest first: each task with a line, and each open task. Built again
    only when the board moved (:attr:`_Board.version`)."""
    if board.posts_cache is not None and board.posts_cache[0] == board.version:
        return board.posts_cache[1]
    out = []
    for task in board.tasks.values():
        count, last = board.post_lines.get(task.id, (0, None))
        if count == 0 and task.status not in ("todo", "doing", "review", "blocked"):
            continue
        updated = _as_utc(task.updated_at) or task.updated_at
        at = max(updated, last.at) if last else updated
        out.append(
            Post(
                id=task.id,
                title=one_line(task.title),
                last_activity_at=at,
                last=last.said if last else "",
                comments=count,
                seq=last.seq if last else 0,
            )
        )
    posts = sorted(out, key=lambda p: (p.last_activity_at, p.seq), reverse=True)
    board.posts_cache = (board.version, posts)
    return posts
