"""The rail: ``rlx rr``, and F3 in rlx while ``[experimental] rr`` is on.

One screen in three columns: the person's studios on the left, each with what waits there (◆
for you, ◇ for the team); the open studio's list in the middle, what waits for you on top and
then its posts by their newest line; and the time of each row. From 140 columns a fourth column
shows the words of the marked row; narrower, Enter shows them in the list's place.

**What I read stands still.** A new line changes the numbers at once, the studios' and the top
row's, and nothing in the list: the bar at its top counts what came in and what ended
(``3 new · 1 ended``), and ``n`` lets it in. Another studio with news says so with ``+``.

Every row is drawn here, as text, by :meth:`RailModel.draw`: each one exactly as wide as the
window, at every size, with the marked row's ``>`` there without colour. The screen around it
(:class:`RailScreen`) only passes keys on and reads the source on a thread, every second; a
read that fails keeps the rows and says since when.

The rail reads, and writes nothing. It is a modal screen: under it the keys of rlx do nothing,
so ``x``, ``R`` or ``+`` there can never stop an agent or open a page.
"""

from __future__ import annotations

import contextlib
import re
import textwrap
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import PurePath
from typing import Any, ClassVar, NamedTuple

from rich.cells import cell_len, set_cell_size
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.worker import Worker, WorkerState

from aisquare.services.rr_source import ME, TEAM, Need, Post, Posts, RailSource, Studio

READ_SECONDS = 1.0
"""How often the rail reads its source."""

READ_WORKER = "rr-read"
"""The worker of the rail's read: it only reads, so a hand-over may wait for it."""

MIN_WIDTH, MIN_HEIGHT = 40, 10
WORDS_FROM = 140
"""From this width the words of the marked row stand in a column of their own."""

TIME = 5
RULE = "─"
KEYS = "1-9 ←→ studio · ↑↓ row · Enter its words · m t next · n new · ? keys · Esc back · q {q}"
SHORT_KEYS = "1-9 ←→ studio · ↑↓ · Enter · m t next · n new · ? · Esc back · q {q}"
TINY_KEYS = "1-9 ←→ · ↑↓ · Enter · m t · n · ? · q {q}"

HELP = (
    "The rail: what waits for you, and the posts.",
    "",
    "1-9      open that studio",
    "← → Tab  the studio before or after",
    "↑ ↓      move the mark; PgUp PgDn a page",
    "Enter    the words of the marked row",
    "m        the next question for you",
    "t        the next question for the team",
    "n        let the new lines in, take out what ended",
    "r        read again now",
    "Esc      back",
    "",
    "◆ waits for you, ◇ for the team, + news.",
    "A new line changes the numbers at once;",
    "the list waits for n.",
    "",
)


class Ways:
    """Where an answer goes and what ends a question, as the rail says it. These words are the
    F3 door's, inside rlx: they name a place and never a command to type, as nothing in the app
    does (R13): the asker's pane, or a shell when no session wrote the question, and a shell
    for the close. ``rlx rr``, started from a shell, hands in its own (``cli.rr``), which
    name the commands."""

    dialogs = "dialogs: in their panes"
    """Beside every number on top: the rail reads no pane, so a dialog that waits in an agent's
    pane is in none of its numbers."""

    help_close: tuple[str, ...] = (
        "A reply in a pane does not close a question.",
        "You close it from a shell, by its number.",
    )

    def answer_row(self, need: Need) -> str:
        """The row under a marked question: where its answer goes, or, for his own question,
        who answers it."""
        if need.by == "you":
            return "asked by you: the team answers" if need.group == TEAM else "asked by you"
        if not need.pane:  # no session wrote it: rlx knows no pane of its asker
            return "to answer: from a shell"
        return f"to answer: in {_pane_of(need)}"

    def close_row(self, need: Need) -> str:
        """The row after it: what ends the question today."""
        return f"then: close {need.seq}, from a shell"

    def ends(self, need: Need) -> tuple[str, ...]:
        """The words column's last lines: where to answer, and what ends the question."""
        if need.by == "you":
            where: tuple[str, ...] = ()
        elif need.pane:
            where = (f"To answer: type it in {_pane_of(need)}, here in rlx.",)
        else:  # no session wrote it: rlx knows no pane of its asker
            where = ("Its asker has no pane here.", "To answer: from a shell.")
        return (*where, "A reply in a pane does not close it.", f"Close {need.seq} from a shell.")


def _pane_of(need: Need) -> str:
    """The asker's pane, by the seat's own name; the asker's, when the seat has none."""
    return f"{need.by}'s pane" if need.to else "the asker's pane"


PLACES = Ways()

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def fit(text: str, width: int) -> str:
    """``text`` as exactly ``width`` cells: cut with ``…`` when it is longer, padded when it is
    shorter. Control characters become spaces: a line from a board never moves the cursor."""
    if width <= 0:
        return ""
    clean = _CONTROL.sub(" ", text)
    if cell_len(clean) <= width:
        return set_cell_size(clean, width)
    return set_cell_size(clean, width - 1) + "…"


def apart(left: str, right: str, width: int) -> str:
    """``left`` and ``right`` on one row of ``width`` cells, ``right`` at its end; ``left`` is
    cut first."""
    room = width - cell_len(right) - 1
    if room < 8:
        return fit(left, width)
    return fit(left, room) + " " + right


def when(moment: datetime | None, now: datetime) -> str:
    """A row's time in five cells: the hour today, the day this week, else the date."""
    if moment is None:
        return ""
    local, today = moment.astimezone(), now.astimezone()
    if local.date() == today.date():
        return local.strftime("%H:%M")
    if today - local < timedelta(days=6):
        return local.strftime("%a")
    return local.strftime("%m-%d")


class RailFrame(NamedTuple):
    """One read of the source, handed to the screen's thread whole."""

    studios: list[Studio]
    needs: list[Need]
    posts: dict[str, Posts]
    store: str
    asked: tuple[str | None, int | None]
    """The open studio and the position the read counted new lines after."""
    new: int
    """How many lines came in after that position."""
    at: datetime
    seq: int = 0
    """The source's newest position: a read at the same one, with as many studios read, brings
    nothing new to draw."""
    ended: int = 0
    """How many of the open studio's questions ended after that position: what left, which the
    bar counts apart from what came in."""
    removed: tuple[str, ...] = ()
    """The same questions, by id: the bar counts only those its list still shows."""


def start_studio(
    studios: Sequence[Studio], folder: str | None, wish: str | None = None
) -> str | None:
    """The studio to open first: the one wished for (F3: the project in view), else the one of
    the start folder (the deepest that holds it), else the first."""
    ids = [s.id for s in studios]
    if wish in ids:
        return wish
    here = PurePath(folder) if folder else None
    inside = [
        s
        for s in studios
        if s.folder
        and here is not None
        and (here == PurePath(s.folder) or PurePath(s.folder) in here.parents)
    ]
    if inside:
        return max(inside, key=lambda s: len(s.folder)).id
    return ids[0] if ids else None


def read_frame(
    source: RailSource,
    open_id: str | None,
    since: int | None,
    *,
    folder: str | None = None,
    wish: str | None = None,
) -> RailFrame:
    """Read what the screen shows, off its thread: the open studio's posts whole (the first
    read: the start studio's), the others' as far as the source has read them. A source that
    can (``reading``) is asked once for the whole read."""
    reading = getattr(source, "reading", None)
    with reading() if callable(reading) else contextlib.nullcontext():
        return _read_rail_frame(source, open_id, since, folder=folder, wish=wish)


def _read_rail_frame(
    source: RailSource,
    open_id: str | None,
    since: int | None,
    *,
    folder: str | None,
    wish: str | None,
) -> RailFrame:
    studios = source.studios()
    looked = (
        open_id if open_id is not None and wish is None else start_studio(studios, folder, wish)
    )
    posts = {studio.id: source.posts(studio.id, wait=studio.id == looked) for studio in studios}
    needs = source.needs()  # after the posts: the start studio's board is read, its posts known
    store, new, ended, seq = "", 0, 0, 0
    removed: tuple[str, ...] = ()
    if looked is not None:
        whole = source.changes(looked, None)
        store, seq = whole.store, whole.seq
        if since is not None:
            changed = source.changes(looked, (store, since))
            new, ended, removed = changed.lines, len(changed.removed), tuple(changed.removed)
    at = datetime.now(UTC)
    return RailFrame(studios, needs, posts, store, (open_id, since), new, at, seq, ended, removed)


@dataclass
class _Shown:
    """The open studio's list as it was let in."""

    studio_id: str
    needs: list[Need]
    posts: Posts
    seq: int


class _Row(NamedTuple):
    key: str | None
    text: str
    style: str
    time: str


_NO_POSTS = Posts([], 0, "", None)


@dataclass
class RailModel:
    """What the rail shows, and the person's place in it. Pure: no Textual, no store."""

    standalone: bool = True
    """``rlx rr`` (``q`` quits) or F3 in rlx (``q`` goes back)."""
    start_folder: str | None = None
    """The folder ``rlx rr`` started in: the first read opens the studio it is part of."""
    wish: str | None = None
    """The studio to open as soon as it is read: the project in view, for F3."""
    ways: Ways = field(default_factory=lambda: PLACES)
    """How the rail says where an answer goes: places at F3; commands from a shell."""
    studios: list[Studio] = field(default_factory=list)
    needs: list[Need] = field(default_factory=list)
    posts: dict[str, Posts] = field(default_factory=dict)
    store: str = ""
    open_id: str | None = None
    shown: _Shown | None = None
    new: int = 0
    ended: int = 0
    seen: dict[str, int] = field(default_factory=dict)
    mark: str | None = None
    top: int = 0
    older_open: bool = False
    words_open: bool = False
    help_open: bool = False
    read_at: datetime | None = None
    failed_at: datetime | None = None
    _digest: tuple[object, ...] = ()

    # --- what the source said --------------------------------------------------------------

    def take(self, frame: RailFrame) -> bool:
        """A read landed: the numbers change at once, the list waits behind the bar. Whether
        anything on the screen can be other than before: a read with nothing new draws
        nothing."""
        ready = sum(p.ready for p in frame.posts.values())
        digest = (frame.seq, ready, frame.asked, frame.new, len(frame.studios))
        same = digest == self._digest and self.failed_at is None and self.wish is None
        self._digest = digest
        if same:
            self.read_at = frame.at
            return False
        self._take(frame)
        return True

    def _take(self, frame: RailFrame) -> None:
        self.studios, self.needs, self.posts = frame.studios, frame.needs, frame.posts
        self.store, self.read_at, self.failed_at = frame.store, frame.at, None
        for studio in frame.studios:
            self.seen.setdefault(studio.id, studio.seq)
        ids = [studio.id for studio in frame.studios]
        if self.wish in ids:
            self.open_id, self.wish = self.wish, None
            self.mark, self.top = None, 0
            self.let_in()
            return
        if self.open_id not in ids:
            self.open_id = start_studio(frame.studios, self.start_folder)
            self.let_in()
            return
        if self.shown is not None and not self.shown.posts.ready:
            posts = self.posts.get(self.shown.studio_id)
            if posts is not None and posts.ready:
                self.shown.posts = posts  # nothing was there to read: the posts come in now
                # and its questions with them: the same ones, now with their post, no news
                fresh = {need.comment_id: need for need in self.needs}
                self.shown.needs = [fresh.get(n.comment_id, n) for n in self.shown.needs]
                self._mark_first()
        if frame.asked == (self.open_id, self.since):
            # What ended counts only while his list still shows it: after the key, a question
            # whose ending stands past the position the key let in is not counted again.
            shown = {need.comment_id for need in self.shown.needs} if self.shown else set()
            self.new, self.ended = frame.new, sum(q in shown for q in frame.removed)

    def failed(self, at: datetime) -> None:
        """A read failed: the rows stay, and the top row says since when."""
        if self.failed_at is None:
            self.failed_at = at

    @property
    def since(self) -> int | None:
        """The position the open studio's list was let in at."""
        return None if self.shown is None else self.shown.seq

    def let_in(self) -> None:
        """``n``: the open studio's list as it is now; the bar goes back to nothing."""
        studio = self.studio(self.open_id)
        if studio is None:
            self.shown = None
            return
        self.shown = _Shown(
            studio.id,
            [n for n in self.needs if n.studio_id == studio.id],
            self.posts.get(studio.id, _NO_POSTS),
            studio.seq,
        )
        self.new = self.ended = 0
        self.seen[studio.id] = studio.seq
        if self.mark is not None and self.mark not in self._keys():
            self.mark = None
        self._mark_first()

    def _mark_first(self) -> None:
        """A studio opens with its first row marked, so Enter shows something at once."""
        if self.mark is None:
            keys = self._keys()
            self.mark = keys[0] if keys else None

    def studio(self, studio_id: str | None) -> Studio | None:
        return next((s for s in self.studios if s.id == studio_id), None)

    # --- the person's keys -----------------------------------------------------------------

    def open_studio(self, index: int) -> bool:
        if not 0 <= index < len(self.studios):
            return False
        self.open_id = self.studios[index].id
        self.mark, self.top = None, 0
        self.words_open = self.help_open = self.older_open = False
        self.let_in()
        return True

    def step_studio(self, step: int) -> bool:
        """← → Tab: the studio before or after the open one, round the ends."""
        if not self.studios:
            return False
        ids = [studio.id for studio in self.studios]
        here = ids.index(self.open_id) if self.open_id in ids else 0
        return self.open_studio((here + step) % len(ids))

    def move(self, step: int) -> None:
        keys = self._keys()
        if not keys:
            return
        if self.mark not in keys:
            self.mark = keys[0] if step > 0 else keys[-1]
            return
        at = keys.index(self.mark) + step
        self.mark = keys[max(0, min(len(keys) - 1, at))]

    def next_need(self, group: str) -> bool:
        """``m`` and ``t``: the next question for you, or for the team, after the marked one;
        in this studio first, then in the next studio that has one."""
        order = {studio.id: i for i, studio in enumerate(self.studios)}
        waiting = sorted(
            (n for n in self.needs if n.group == group and not n.older and n.studio_id in order),
            key=lambda n: (order[n.studio_id], n.at, n.seq),
        )
        if not waiting:
            return False
        ids = [f"need:{n.comment_id}" for n in waiting]
        if self.mark in ids:
            target = waiting[(ids.index(self.mark) + 1) % len(waiting)]
        else:
            here = order.get(self.open_id or "", 0)
            target = next((n for n in waiting if order[n.studio_id] >= here), waiting[0])
        if target.studio_id != self.open_id:
            self.open_id = target.studio_id
            self.top = 0
            self.words_open = self.older_open = False
        if f"need:{target.comment_id}" not in self._keys():
            self.let_in()
        self.help_open = False
        self.mark = f"need:{target.comment_id}"
        return True

    def enter(self, wide: bool) -> None:
        if self.mark == "older":
            self.older_open = not self.older_open
        elif not wide and self.mark is not None:
            self.words_open = not self.words_open

    def back(self) -> bool:
        """Esc: close what is open; ``False`` when nothing was, and the rail itself goes."""
        if self.help_open or self.words_open:
            self.help_open = self.words_open = False
            return True
        if self.older_open:
            self.older_open = False
            if self.mark is not None and self.mark not in self._keys():
                self.mark = "older"
            return True
        return False

    # --- the rows ----------------------------------------------------------------------------

    def _mine(self) -> tuple[list[Need], list[Need], list[Need]]:
        """What waits in the list as let in: for me, for the team, and older."""
        needs = self.shown.needs if self.shown else []
        return (
            [n for n in needs if n.group == ME and not n.older],
            [n for n in needs if n.group == TEAM and not n.older],
            [n for n in needs if n.older],
        )

    def _keys(self) -> list[str]:
        return [row.key for row in self._list_rows(80, datetime.now(UTC)) if row.key is not None]

    def _need_rows(self, need: Need, width: int, now: datetime) -> list[_Row]:
        key = f"need:{need.comment_id}"
        marked = key == self.mark
        glyph = "◆" if need.group == ME else "◇"
        post = self._post_title(need.post_id)
        about = f"   {need.by}" + (f" · in {post}" if post else "")
        rows = [
            _Row(key, (">" if marked else " ") + glyph + " " + need.line, "", when(need.at, now)),
            _Row(key, about, "dim", ""),
        ]
        if marked:
            rows.append(_Row(key, f"   {self.ways.answer_row(need)}", "", ""))
            rows.append(_Row(key, f"   {self.ways.close_row(need)}", "dim", ""))
        return rows

    def _post_title(self, post_id: str | None) -> str:
        if post_id is None or self.shown is None:
            return ""
        return next((p.title for p in self.shown.posts.posts if p.id == post_id), "")

    def _list_rows(self, width: int, now: datetime) -> list[_Row]:
        """The open studio's list below its bar, every row of it."""
        if self.shown is None:
            return [_Row(None, "Reading the boards on this laptop…", "dim", "")]
        mine, team, older = self._mine()
        rows: list[_Row] = []
        if mine:
            rows.append(
                _Row(None, apart(f"WAITS FOR YOU HERE  {len(mine)}", "m next", width), "bold", "")
            )
            for need in mine:
                rows += self._need_rows(need, width, now)
        if team:
            rows.append(
                _Row(None, apart(f"FOR THE TEAM HERE  {len(team)}", "t next", width), "bold", "")
            )
            for need in team:
                rows += self._need_rows(need, width, now)
        if older:
            fold = "Enter folds them" if self.older_open else "Enter shows them"
            rows.append(
                _Row(
                    "older",
                    (">" if self.mark == "older" else " ") + f"  older: {len(older)} · {fold}",
                    "dim",
                    "",
                )
            )
            if self.older_open:
                for need in older:
                    rows += self._need_rows(need, width, now)
        if not (mine or team or older):
            rows.append(_Row(None, "   Nothing waits for you here.", "dim", ""))
        rows.append(_Row(None, RULE * width, "dim", RULE * TIME))
        posts = self.shown.posts
        if not posts.ready:
            rows.append(_Row(None, "   Reading the posts of this studio…", "dim", ""))
            return rows
        for post in posts.posts:
            rows += self._post_rows(post, now)
        if not posts.posts:
            rows.append(_Row(None, "   No post yet: a post is a task of this board.", "dim", ""))
        if posts.unplaced:
            key = "unplaced"
            mark = ">" if self.mark == key else " "
            rows.append(_Row(None, "", "", ""))
            rows.append(
                _Row(
                    key,
                    f"{mark}  In no post yet: {_lines_said(posts.unplaced)}",
                    "",
                    when(posts.last_unplaced_at, now),
                )
            )
            rows.append(_Row(key, f"   {posts.last_unplaced}", "dim", ""))
        return rows

    def _post_rows(self, post: Post, now: datetime) -> list[_Row]:
        key = f"post:{post.id}"
        mark = ">" if key == self.mark else " "
        return [
            _Row(key, f"{mark}  {post.title}", "", when(post.last_activity_at, now)),
            _Row(key, f"   {post.last}" if post.last else "   no line yet", "dim", ""),
        ]

    def _words(self, now: datetime) -> list[str]:
        """The words of the marked row, for the fourth column or for Enter."""
        if self.help_open:
            return [*HELP, *self.ways.help_close]
        mark, shown = self.mark, self.shown
        if mark is None or shown is None:
            studio = self.studio(self.open_id)
            if studio is None:
                return []
            return [
                studio.name,
                "",
                f"◆ {studio.counts.me} for you · ◇ {studio.counts.team} for the team",
                f"older: {studio.counts.older}",
                "",
                "↑ ↓ mark a row, and its words stand here.",
            ]
        if mark.startswith("need:"):
            need = next((n for n in shown.needs if f"need:{n.comment_id}" == mark), None)
            if need is None:
                return []
            post = self._post_title(need.post_id)
            return [
                ("◆ " if need.group == ME else "◇ ") + need.words,
                "",
                f"{need.by} · {when(need.at, now).strip()}" + (f" · in {post}" if post else ""),
                "It waits for your answer."
                if need.group == ME
                else "It waits for the team's answer.",
                "",
                *self.ways.ends(need),
            ]
        if mark.startswith("post:"):
            post_ = next((p for p in shown.posts.posts if f"post:{p.id}" == mark), None)
            if post_ is None:
                return []
            words = [post_.title, "", _lines_said(post_.comments), ""]
            return [*words, post_.last or "no line yet"]
        if mark == "unplaced":
            unplaced = _lines_said(shown.posts.unplaced)
            return [f"In no post yet: {unplaced}", "", shown.posts.last_unplaced]
        return []

    # --- the screen ------------------------------------------------------------------------

    def draw(self, width: int, height: int, *, mark_style: str = "bold") -> list[Text]:
        """Every row of the screen, each exactly ``width`` cells, ``height`` of them."""
        now = datetime.now(UTC)
        if width < MIN_WIDTH or height < MIN_HEIGHT:
            said = _wrap(
                [f"The rail needs a window of {MIN_WIDTH} by {MIN_HEIGHT} at least."], width
            )
            return [Text(fit(line, width)) for line in (said + [""] * height)[:height]]
        wide = width >= WORDS_FROM
        widths = _widths(width)
        body = height - 4
        studio_cells = self._studio_cells(widths[0], body)
        list_cells, time_cells = self._list_cells(widths[1], body, now, wide)
        columns: list[list[tuple[str, str]]] = [studio_cells, list_cells]
        if len(widths) > 2:
            columns.append([(fit(t, TIME), "dim") for t in time_cells])
        if wide:
            words = _wrap(self._words(now), widths[3])
            columns.append([(fit(w, widths[3]), "") for w in (words + [""] * body)[:body]])
        rows = [self._top_row(width, mark_style), self._rule(widths, "┬")]
        for i in range(body):
            row = Text()
            for c, column in enumerate(columns):
                if c:
                    row.append(" │ ", style="dim")
                text, style = column[i]
                row.append(text, style=style)
            row.highlight_regex("◆", mark_style)
            rows.append(row)
        rows.append(self._rule(widths, "┴"))
        q = "quit" if self.standalone else "back"
        keys = next(
            (
                k.format(q=q)
                for k in (KEYS, SHORT_KEYS, TINY_KEYS)
                if cell_len(k.format(q=q)) <= width
            ),
            TINY_KEYS.format(q=q),
        )
        rows.append(Text(fit(keys, width), style="dim"))
        return rows

    def _top_row(self, width: int, mark_style: str) -> Text:
        studio = self.studio(self.open_id)
        left = "rlx / rr" + (f" / {studio.name}" if studio else "")
        if self.failed_at is not None:
            since = when(self.read_at, self.failed_at) if self.read_at else "the start"
            failed = when(self.failed_at, self.failed_at)
            right = f"read failed at {failed}: the rows are of {since} · r"
        elif self.read_at is None:
            right = "reading the boards…"
        else:
            me = sum(n.group == ME and not n.older for n in self.needs)
            team = sum(n.group == TEAM and not n.older for n in self.needs)
            # The rail reads no pane (it starts no process), so a dialog that waits in an agent's
            # terminal is in none of its numbers: every form of the numbers says so.
            forms = (
                f"m ◆{me} for you    t ◇{team} for the team    {self.ways.dialogs}",
                f"m ◆{me} for you · t ◇{team} for the team · {self.ways.dialogs}",
                f"◆{me} for you · ◇{team} for the team · {self.ways.dialogs}",
                f"◆{me} ◇{team} · {self.ways.dialogs}",
            )
            whole = width - cell_len(left) - 1  # the studio's name whole, if a form leaves room
            cut = width - min(cell_len(left), 16) - 1  # else the name cut, the words kept
            right = next(
                (f for f in forms if cell_len(f) <= whole),
                next((f for f in forms if cell_len(f) <= cut), forms[-1]),
            )
        row = Text(apart(left, right, width))
        row.stylize("bold", 0, cell_len(left))
        row.highlight_regex("◆", mark_style)
        if self.failed_at is not None:
            row.highlight_regex("read failed.*", "bold red")
        return row

    @staticmethod
    def _rule(widths: Sequence[int], joint: str) -> Text:
        last = len(widths) - 1
        parts = [RULE * (w + (1 if i in (0, last) else 2)) for i, w in enumerate(widths)]
        return Text(joint.join(parts), style="dim")

    def _studio_cells(self, width: int, height: int) -> list[tuple[str, str]]:
        index = next((i for i, s in enumerate(self.studios) if s.id == self.open_id), 0)
        start = (
            max(0, min(index - height + 1, len(self.studios) - height)) if index >= height else 0
        )
        cells = []
        for i, studio in enumerate(self.studios[start : start + height], start):
            here = studio.id == self.open_id
            news = not here and studio.seq > self.seen.get(studio.id, studio.seq)
            counts = studio.counts
            marks = (
                ("+" if news else "")
                + (f"◆{counts.me}" if counts.me else "")
                + (f"◇{counts.team}" if counts.team else "")
            )
            head = (">" if here else " ") + (str(i + 1) if i < 9 else " ") + " "
            room = width - len(head) - (cell_len(marks) + 1 if marks else 0)
            name = fit(studio.name, room).rstrip() if room > 0 else ""
            line = head + name
            cells.append(
                (apart(line, marks, width) if marks else fit(line, width), "bold" if here else "")
            )
        return cells + [(fit("", width), "")] * (height - len(cells))

    def _list_cells(
        self, width: int, height: int, now: datetime, wide: bool
    ) -> tuple[list[tuple[str, str]], list[str]]:
        if self.new or self.ended:
            said = [f"{self.new} new"] * bool(self.new) + [f"{self.ended} ended"] * bool(self.ended)
            label = fit(f" {' · '.join(said)}  n ", width)
            left = (width - cell_len(label)) // 2
            bar = (RULE * left + label + RULE * (width - left - cell_len(label)), "bold")
        else:
            bar = (RULE * width, "dim")
        cells, times = [bar], [RULE * TIME]
        room = height - 1
        if (self.words_open and not wide) or (self.help_open and not wide):
            words = _wrap(self._words(now), width - 3)
            for line in (words + [""] * room)[:room]:
                cells.append((fit(("   " + line) if line else "", width), ""))
                times.append("")
            return cells, times
        rows = self._list_rows(width, now)
        marked = [i for i, row in enumerate(rows) if row.key is not None and row.key == self.mark]
        if marked:
            first, last = marked[0], marked[-1]
            if first < self.top:
                self.top = first
            elif last >= self.top + room:
                self.top = last - room + 1
        self.top = max(0, min(self.top, max(0, len(rows) - room)))
        for row in rows[self.top : self.top + room]:
            style = (
                "reverse"
                if row.key is not None and row.key == self.mark and row.text.startswith(">")
                else row.style
            )
            cells.append((fit(row.text, width), style))
            times.append(row.time)
        while len(cells) < height:
            cells.append((fit("", width), ""))
            times.append("")
        return cells, times


def _widths(width: int) -> list[int]:
    """The columns' widths at ``width``: studios, list, time, and from :data:`WORDS_FROM` the
    words. Each pair is apart by `` │ ``, so they add up to the window."""
    if width >= WORDS_FROM:
        left, words = 22, min(60, max(36, width - 116))
        return [left, width - left - TIME - words - 9, TIME, words]
    if width >= 60:
        left = 17 if width < 100 else 20
        return [left, width - left - TIME - 6, TIME]
    return [12, width - 12 - 3]


def _lines_said(count: int) -> str:
    """A count of lines in words: ``1 line``, ``2 lines``."""
    return "1 line" if count == 1 else f"{count} lines"


def _wrap(lines: Sequence[str], width: int) -> list[str]:
    out: list[str] = []
    for line in lines:
        out += textwrap.wrap(line, max(8, width)) or [""]
    return out


# --- the Textual side ---------------------------------------------------------------------------


class RailView(Widget):
    """The rail's rows, drawn by its model at the size the screen gives it."""

    DEFAULT_CSS = "RailView { width: 1fr; height: 1fr; }"

    def __init__(self, model: RailModel) -> None:
        super().__init__()
        self.model = model
        self.drawn = 0
        """How many times the rows were drawn: the first read waits for the first."""

    def lines(self) -> list[Text]:
        from aisquare.cli.ui.theme import needs_you_style

        return self.model.draw(
            self.size.width, self.size.height, mark_style=needs_you_style(self.app)
        )

    def render(self) -> Text:
        self.drawn += 1
        text = Text("\n").join(self.lines())
        text.no_wrap = True
        text.overflow = "crop"
        return text


class RailScreen(ModalScreen[None]):
    """The rail over whatever was open: opaque, with keys of its own and none of rlx's."""

    DEFAULT_CSS = "RailScreen { background: $background; }"
    BINDINGS: ClassVar = [
        *(Binding(str(i), f"studio({i - 1})", show=False) for i in range(1, 10)),
        Binding("right", "step_studio(1)", show=False),
        Binding("left", "step_studio(-1)", show=False),
        Binding("tab", "step_studio(1)", show=False),
        Binding("shift+tab", "step_studio(-1)", show=False),
        Binding("up", "move(-1)", show=False),
        Binding("down", "move(1)", show=False),
        Binding("pageup", "page(-1)", show=False),
        Binding("pagedown", "page(1)", show=False),
        Binding("enter", "enter", show=False),
        Binding("m", "next_need('me')", show=False),
        Binding("t", "next_need('team')", show=False),
        Binding("n", "let_in", show=False),
        Binding("r", "read", show=False),
        Binding("question_mark", "help", show=False),
        Binding("escape", "back", show=False),
        Binding("q", "leave", show=False),
    ]

    def __init__(self, source: RailSource, model: RailModel) -> None:
        super().__init__()
        self.source = source
        self.model = model
        self._reading: Worker[RailFrame] | None = None
        self._drawn_minute: datetime | None = None

    def compose(self) -> ComposeResult:
        yield RailView(self.model)

    def on_mount(self) -> None:
        # The frame first, with "reading" where the lists come; the first read starts once it
        # is on the screen, so the window is never empty while a store is read.
        self.call_after_refresh(self.read_source)
        self.set_interval(READ_SECONDS, self.read_source)

    def read_source(self) -> None:
        """Read the source on a thread, unless a read still runs."""
        if self._reading is not None and not self._reading.is_finished:
            return
        model = self.model
        open_id, since, folder, wish = model.open_id, model.since, model.start_folder, model.wish
        self._reading = self.run_worker(
            lambda: read_frame(self.source, open_id, since, folder=folder, wish=wish),
            name=READ_WORKER,
            group=READ_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is not self._reading:
            return
        if event.state == WorkerState.SUCCESS and isinstance(event.worker.result, RailFrame):
            minute = datetime.now(UTC).replace(second=0, microsecond=0)
            if self.model.take(event.worker.result) or minute != self._drawn_minute:
                self._drawn_minute = minute  # the times and ages on screen move with the minute
                self._draw_rows_again()
        elif event.state == WorkerState.ERROR:
            self.model.failed(datetime.now(UTC))
            self._draw_rows_again()

    def _draw_rows_again(self) -> None:
        view = self.query_one(RailView)
        view.refresh()

    @property
    def _wide(self) -> bool:
        return self.size.width >= WORDS_FROM

    def action_studio(self, index: int) -> None:
        if self.model.open_studio(index):
            self._draw_rows_again()
            self.read_source()

    def action_step_studio(self, step: int) -> None:
        if self.model.step_studio(step):
            self._draw_rows_again()
            self.read_source()

    def action_move(self, step: int) -> None:
        self.model.move(step)
        self._draw_rows_again()

    def action_page(self, step: int) -> None:
        self.model.move(step * max(1, (self.size.height - 6) // 2))
        self._draw_rows_again()

    def action_enter(self) -> None:
        self.model.enter(self._wide)
        self._draw_rows_again()

    def action_next_need(self, group: str) -> None:
        if self.model.next_need(group):
            self._draw_rows_again()

    def action_let_in(self) -> None:
        self.model.let_in()
        self._draw_rows_again()
        self.read_source()

    def action_read(self) -> None:
        self.read_source()

    def action_help(self) -> None:
        self.model.help_open = not self.model.help_open
        self._draw_rows_again()

    def action_back(self) -> None:
        if self.model.back():
            self._draw_rows_again()
        elif not self.model.standalone:
            self.dismiss()

    def action_leave(self) -> None:
        if self.model.standalone:
            self.app.exit()
        else:
            self.dismiss()


class RailApp(App[None]):
    """``rlx rr``: the rail alone. It reads the store and nothing else: no fleet read, no
    check for a release, no usage read, no Remote, no service, and no other process."""

    ENABLE_COMMAND_PALETTE = False
    TITLE = "rlx · the rail"

    def __init__(
        self,
        source: RailSource | None = None,
        *,
        start_folder: str | None = None,
        ways: Ways = PLACES,
    ) -> None:
        super().__init__()
        from aisquare.cli.ui.theme import register_themes

        register_themes(self)
        self.source: RailSource = source or _local_source()
        self.model = RailModel(standalone=True, start_folder=start_folder, ways=ways)

    def on_mount(self) -> None:
        from aisquare.cli.ui.theme import restore_theme

        restore_theme(self)
        self.push_screen(RailScreen(self.source, self.model))


def _local_source() -> RailSource:
    from aisquare.services.rr_local import LocalRailSource

    return LocalRailSource()


def rail_screen(app: Any) -> RailScreen:
    """The rail for F3 in rlx: one source and one model per app, so a second F3 opens the rail
    where the first left it."""
    source = getattr(app, "_rail_source", None)
    if source is None:
        source = app._rail_source = _local_source()
    model = getattr(app, "_rail_model", None)
    if model is None:
        model = app._rail_model = RailModel(standalone=False)
    in_view = getattr(app, "doctor_scope", None)
    if isinstance(in_view, str) and in_view:
        model.wish = in_view  # the project in view, as soon as it is read
    return RailScreen(source, model)


def run_rail(start_folder: str | None = None, ways: Ways = PLACES) -> None:
    """Run ``rlx rr`` until ``q``, open on the studio of ``start_folder``, saying ``ways``."""
    RailApp(start_folder=start_folder, ways=ways).run()
