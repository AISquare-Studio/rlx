"""Reading a page's boxes: each on its own, guarded, and honest about what it could not read.

:class:`PageReader` holds what each box last read. :meth:`PageReader.start` begins a read of
every box in a thread of its own and returns at once, so a slow box holds up neither the caller
nor another box. A box whose source raises, or has not answered after :data:`LIMIT_S`, is
*stopped*: it says since when and why, and keeps its rows. The next read that answers brings it
back.

:func:`said_of` is the line a box says about itself, and :func:`last_line` the one rlx draws
under every page. Both follow one rule: **"nothing" is said only of feeds that were read.** The
last line is made from a read of its own, over every feed, so that no box, filter or file can
hide an open item in silence.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from aisquare.services.page_source import (
    OFF_WHY,
    Feed,
    Filter,
    Item,
    PageSource,
    Reading,
    one_line,
)
from aisquare.services.pages import Box, Page

LIMIT_S = 5.0
"""How long one read may take before its box is stopped."""
ROWS = 100
"""The most rows a box draws."""

EVERYTHING = Filter(feeds=(), owner="me", state="open")
"""What the last line is made from: all that is open for the person, on every feed."""


@dataclass(frozen=True)
class BoxState:
    """What one box read last, and what is wrong with its newest read."""

    rows: tuple[Item, ...] = ()
    feeds: tuple[Feed, ...] = ()
    cursor: str = ""
    read: bool = False
    """Whether any read has answered."""
    more: bool = False
    """Whether there were more rows than :data:`ROWS`."""
    stopped_at: datetime | None = None
    why: str = ""

    @property
    def whole(self) -> bool:
        """Whether the newest read answered, and every feed of it was read."""
        return self.read and self.stopped_at is None and all(f.read for f in self.feeds)

    @property
    def as_of(self) -> datetime | None:
        """The oldest time among its feeds that were read: what their rows are true for."""
        return min((f.as_of for f in self.feeds if f.read and f.as_of is not None), default=None)

    def dimmed(self, item: Item) -> bool:
        """Whether a row is an old one: its feed, or the whole box, was not read just now."""
        return self.stopped_at is not None or any(
            f.id == item.feed and not f.read for f in self.feeds
        )


def taken(state: BoxState, reading: Reading, order: str) -> BoxState:
    """``state`` after an answer."""
    if reading.items is None:
        rows, more = state.rows, state.more
    else:
        found = sorted(reading.items, key=lambda i: i.at, reverse=order == "newest first")
        rows, more = tuple(found[:ROWS]), len(found) > ROWS
    return BoxState(rows=rows, feeds=reading.feeds, cursor=reading.cursor, read=True, more=more)


def stopped(state: BoxState, why: str, now: datetime) -> BoxState:
    """``state`` after a read that failed: its rows stay, and so does the time it first failed."""
    return replace(state, stopped_at=state.stopped_at or now, why=one_line(why, 100))


class PageReader:
    """Reads the boxes of one page from one source.

    ``changed`` is called after each answer, on the thread that got it. :meth:`start` and
    :meth:`overdue` return at once; :meth:`read_now` waits, for a command.
    """

    def __init__(
        self,
        source: PageSource,
        *,
        changed: Callable[[], None] | None = None,
        limit_s: float = LIMIT_S,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.source = source
        self.limit_s = limit_s
        self._changed = changed or (lambda: None)
        self._clock = clock or (lambda: datetime.now(tz=UTC))
        self._lock = threading.Lock()
        self._states: dict[Part, BoxState] = {}
        self._busy: dict[Part, float] = {}
        self._threads: list[threading.Thread] = []

    def state(self, box: Box) -> BoxState:
        """What ``box`` read last, by what it asks for: a changed filter starts empty."""
        with self._lock:
            return self._states.get(_part(box), BoxState())

    @property
    def everything(self) -> BoxState:
        with self._lock:
            return self._states.get(_ALL, BoxState())

    def start(self, page: Page, *, again: bool = True) -> bool:
        """Read every box of ``page`` that is not being read already, and the last line's own
        read; whether there was one to read. What boxes no longer on the page had read is
        forgotten. ``again=False`` reads only what has read nothing yet."""
        wanted = [_ALL, *(_part(box) for box in page.boxes.values() if box.feeds)]
        with self._lock:
            self._states = {p: s for p, s in self._states.items() if p in wanted}
            self._threads = [t for t in self._threads if t.is_alive()]
            free = [
                part
                for part in dict.fromkeys(wanted)
                if part not in self._busy and (again or part not in self._states)
            ]
            for part in free:
                self._busy[part] = time.monotonic()
        for part in free:
            # Daemon threads: a source that never answers must not hold up the quit.
            thread = threading.Thread(
                target=self._read, args=(part,), name="page-read", daemon=True
            )
            self._threads.append(thread)
            thread.start()
        return bool(free)

    def _read(self, part: Part) -> None:
        with self._lock:
            before = self._states.get(part, BoxState())
        try:
            answer = self.source.items(part.wanted, before.cursor)
            after = taken(before, answer, part.order)
        except Exception as exc:  # whatever a source raises stops its own box alone
            after = stopped(before, str(exc) or type(exc).__name__, self._clock())
        with self._lock:
            self._busy.pop(part, None)
            self._states[part] = after
        self._changed()

    def overdue(self) -> bool:
        """Stop each box whose read has taken longer than the limit; whether there was one. Its
        read goes on, and its answer still counts when it comes."""
        found = False
        with self._lock:
            for part, since in self._busy.items():
                state = self._states.get(part, BoxState())
                if time.monotonic() - since >= self.limit_s and state.stopped_at is None:
                    why = f"no answer in {self.limit_s:g} seconds"
                    self._states[part] = stopped(state, why, self._clock())
                    found = True
        return found

    def read_now(self, page: Page) -> None:
        """Read ``page`` once and wait for it, at most the limit."""
        self.start(page)
        until = time.monotonic() + self.limit_s
        for thread in list(self._threads):
            thread.join(max(0.0, until - time.monotonic()))
        self.overdue()


@dataclass(frozen=True)
class Part:
    """What one read is for: two boxes that ask the same share it."""

    wanted: Filter
    order: str = "oldest first"
    all: bool = False


_ALL = Part(EVERYTHING, all=True)


def _part(box: Box) -> Part:
    return Part(box.wanted, box.order)


# --- words -----------------------------------------------------------------------------------


def clock(when: datetime, now: datetime) -> str:
    """``10:41`` today, ``Thu 10:41`` in the week before, else with its date."""
    here, today = when.astimezone(), now.astimezone().date()
    days = (today - here.date()).days
    return here.strftime("%H:%M" if days == 0 else "%a %H:%M" if 0 < days < 7 else "%d %b %H:%M")


def age(when: datetime, now: datetime) -> str:
    """How long ago, as one short word: ``now``, ``6m``, ``2h``, ``3d``."""
    minutes = int((now - when).total_seconds() // 60)
    if minutes < 1:
        return "now"
    if minutes < 60:
        return f"{minutes}m"
    return f"{minutes // 60}h" if minutes < 48 * 60 else f"{minutes // (24 * 60)}d"


def feed_said(feed: Feed, now: datetime) -> str:
    """What to know of a feed that was not read just now; empty for one that was."""
    if feed.read:
        return ""
    if feed.off:
        return f"{feed.name}: {feed.why or OFF_WHY}"
    since = f"not read since {clock(feed.as_of, now)}" if feed.as_of else "not read yet"
    return f"{feed.name}: {since}" + (f" ({feed.why})" if feed.why else "")


def said_of(state: BoxState, now: datetime) -> tuple[str, ...]:
    """What a box says under its rows: when they were read, or why they are old."""
    if state.stopped_at is not None:
        return (f"stopped {clock(state.stopped_at, now)}: {state.why}",)
    if not state.read:
        return ("Reading…",)
    unread = tuple(said for said in (feed_said(feed, now) for feed in state.feeds) if said)
    lines = []
    if state.more:
        lines.append(f"Only the first {ROWS} rows are drawn.")
    read = f"read at {clock(state.as_of, now)}" if state.as_of is not None else ""
    if state.rows:
        lines += [read.capitalize()] if read else []
    elif state.whole:
        lines.append(f"Nothing here, {read}" if read else "Nothing here")
    else:
        lines.append("No rows from the feeds that were read")
    return (*lines, *unread)


@dataclass(frozen=True)
class LastLine:
    """The line rlx draws under every page."""

    parts: tuple[str, ...]
    item: Item | None = None
    """The oldest open item that no box shows."""

    @property
    def said(self) -> str:
        return " · ".join(self.parts)


def last_line(
    everything: BoxState, boxes: Iterable[tuple[Box, BoxState]], now: datetime
) -> LastLine:
    """What the page does not show: the oldest open item for the person that is in no box, or
    that there is none, and every feed that was not read.

    An item that a box asks for and will show with its next read is not hidden. One that a
    stopped box asks for, or that is past the rows a box draws, is.
    """
    if everything.stopped_at is not None:
        since = clock(everything.stopped_at, now)
        return LastLine((f"Not checked since {since} what is in no box: {everything.why}",))
    if not everything.read:
        return LastLine(("Reading every feed…",))
    boxes = list(boxes)
    shown = {item.id for _, state in boxes for item in state.rows}
    coming = [box for box, state in boxes if state.stopped_at is None and not state.more]
    hidden = next(
        (
            item
            for item in everything.rows
            if item.id not in shown and not any(_asks_for(box, item) for box in coming)
        ),
        None,
    )
    unread = tuple(said for said in (feed_said(feed, now) for feed in everything.feeds) if said)
    if hidden is not None:
        title = one_line(hidden.title)
        first = f"Also open for you, in no box here: {title} · {age(hidden.at, now)}"
    elif everything.as_of is not None and all(f.read or f.off for f in everything.feeds):
        first = f"Nothing hidden, read at {clock(everything.as_of, now)}"
    else:
        first = "Nothing hidden in the feeds that were read"
    return LastLine((first, *unread), hidden)


def _asks_for(box: Box, item: Item) -> bool:
    """Whether ``box`` asks for ``item``, one that is open and the person's."""
    return item.feed in box.feeds and box.owner in ("me", "anyone") and box.state in ("open", "any")


# --- as data -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class PageAnswer:
    """A page with what its boxes read: ``rlx page --json``, and what another surface draws."""

    page: Page
    states: Mapping[str, BoxState]
    everything: BoxState
    now: datetime
    sample: bool = False
    extra: Mapping[str, Any] = field(default_factory=dict)

    @property
    def last(self) -> LastLine:
        boxes = [(self.page.boxes[key], self.states[key]) for key in self.page.order]
        return last_line(self.everything, boxes, self.now)

    def as_json(self) -> dict[str, Any]:
        last = self.last
        return {
            **self.extra,
            "name": self.page.name,
            "columns": [list(column) for column in self.page.columns],
            "sample": self.sample,
            "boxes": [
                _box_json(self.page.boxes[key], self.states[key], self.now)
                for key in self.page.order
            ],
            "feeds": [_feed_json(feed) for feed in self.everything.feeds],
            "last_line": {
                "said": last.said,
                "item": None if last.item is None else _item_json(last.item),
            },
        }


def answer(reader: PageReader, page: Page, now: datetime, **extra: Any) -> PageAnswer:
    """What ``reader`` last read of ``page``."""
    states = {key: reader.state(box) for key, box in page.boxes.items()}
    return PageAnswer(page, states, reader.everything, now, reader.source.sample, extra)


def _box_json(box: Box, state: BoxState, now: datetime) -> dict[str, Any]:
    if state.stopped_at is not None:
        how = "stopped"
    elif not state.read:
        how = "reading"
    else:
        how = "ok" if state.whole else "partly read"
    return {
        "id": box.id,
        "title": box.title,
        "view": box.view,
        "feeds": list(box.feeds),
        "owner": box.owner,
        "state": box.state,
        "order": box.order,
        "read": how,
        "as_of": _iso(state.as_of),
        "said": list(said_of(state, now)),
        "rows": [_item_json(item) | {"old": state.dimmed(item)} for item in state.rows],
    }


def _item_json(item: Item) -> dict[str, Any]:
    return {
        "id": item.id,
        "feed": item.feed,
        "kind": item.kind,
        "title": one_line(item.title),
        "owner": item.owner,
        "from": item.sender,
        "state": item.state,
        "link": item.link,
        "project": item.project,
        "at": _iso(item.at),
        "by": item.by,
        "maybe": item.maybe,
    }


def _feed_json(feed: Feed) -> dict[str, Any]:
    return {
        "id": feed.id,
        "name": feed.name,
        "said": feed.said,
        "state": feed.state,
        "as_of": _iso(feed.as_of),
        "why": feed.why,
    }


def _iso(when: datetime | None) -> str | None:
    return None if when is None else when.isoformat(timespec="seconds")


def oldest(rows: Sequence[Item], feed: str) -> Item | None:
    """The first of ``rows`` that came from ``feed``."""
    return next((item for item in rows if item.feed == feed), None)
