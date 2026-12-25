"""What a page draws from: items out of feeds, through one small interface.

A page (``services.pages``) is boxes, and a box is a filter over feeds plus a view. This module
says what a feed and an item are to a page, and :class:`PageSource` is all a page asks of
whatever holds them: ``feeds()`` for the picker, and ``items(filter, since)`` for the rows. A
page never reads a feed itself, so a source can be replaced without a change to the page.

:func:`page_source` is the one place that names the source a page gets. It is
:class:`SampleSource` for now: made-up rows that say so (:attr:`PageSource.sample`), so a page
can be shaped before any feed is connected.

**What a source owes its reader.** The state it returns is the present one. A feed that could
not be read keeps the rows it had, and says so in its own ``state``: a row leaves only when its
feed was read and no longer has it. ``since`` is the cursor of an earlier reading of the same
filter; when nothing changed, ``items`` is ``None`` and the feeds' times are still fresh.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Protocol

TITLE_CELLS = 140
"""The most characters of an item's title that a page keeps."""

OPEN_STATES = frozenset({"open", "replied"})
"""What "open" means in a filter. A reply is a mark on a row and never takes it away: agents
post from the person's own account, so a reply proves nothing."""

OWNERS = ("me", "anyone", "nobody")
STATES = ("open", "deferred", "closed", "any")

OFF_WHY = "not connected"
"""What an ``off`` feed says when it gives no reason of its own."""


def one_line(text: str, limit: int = TITLE_CELLS) -> str:
    """``text`` as one printable line of at most ``limit`` characters.

    What agents and other people write reaches the screen through here: line breaks, escape
    sequences and direction marks become spaces, and a text that is too long ends in ``…``.
    """
    head = text[: limit * 8]  # enough to fill the line whatever is blank in it
    line = " ".join("".join(c if c.isprintable() else " " for c in head).split())
    if len(line) > limit or len(text) > len(head):
        return line[: limit - 1].rstrip() + "…"
    return line


@dataclass(frozen=True)
class Item:
    """One thing a feed holds: an ask, an agent at a dialog, a review."""

    id: str
    feed: str
    kind: str
    title: str
    at: datetime
    owner: str = ""
    """``owner`` for the person, ``@handle``, a label or a role; empty for nobody yet."""
    sender: str = ""
    state: str = "open"
    """``open``, ``replied``, ``deferred`` or ``closed``."""
    link: str = ""
    """Where it opens; empty when its source gives none."""
    project: str = ""
    by: str = "rule"
    """Who made the row: ``rule``, ``agent`` or ``model``."""
    maybe: bool = False
    """A guess, not a fact."""


@dataclass(frozen=True)
class Feed:
    """One feed as a page shows it."""

    id: str
    name: str
    said: str
    """How it is read, what it covers and how a row leaves, in one line of words."""
    state: str = "ok"
    """``ok``, ``stale``, ``error`` or ``off``."""
    as_of: datetime | None = None
    """When it was last read whole; ``None`` for never."""
    why: str = ""
    """What keeps it from being read: *signed out*, *unreachable*."""

    @property
    def read(self) -> bool:
        """Whether what it says now can be relied on."""
        return self.state == "ok"

    @property
    def off(self) -> bool:
        return self.state == "off"


@dataclass(frozen=True)
class Filter:
    """What a box asks for: flat fields, so that each can be a picker."""

    feeds: tuple[str, ...] = ()
    """The feeds by id; empty for every feed there is."""
    owner: str = "me"
    state: str = "open"


@dataclass(frozen=True)
class Reading:
    """One answer: the items a filter matches now, and how each feed asked for is."""

    items: tuple[Item, ...] | None
    """``None``: nothing changed since the cursor given."""
    cursor: str
    feeds: tuple[Feed, ...]


class PageSource(Protocol):
    """All a page asks of whatever holds the feeds. Both calls may be slow or raise: a page
    makes them off the UI thread and guards each (``services.page_read``)."""

    @property
    def sample(self) -> bool:
        """Whether the rows are made up."""
        ...

    def feeds(self) -> tuple[Feed, ...]:
        """Every feed by name, the ones that are ``off`` too."""
        ...

    def items(self, wanted: Filter, since: str = "") -> Reading:
        """What ``wanted`` matches now."""
        ...


def matches(item: Item, wanted: Filter) -> bool:
    """Whether ``item`` is one ``wanted`` asks for, with ``me`` read as the owner alone."""
    if wanted.feeds and item.feed not in wanted.feeds:
        return False
    if wanted.owner == "me" and item.owner != "owner":
        return False
    if wanted.owner == "nobody" and item.owner:
        return False
    if wanted.state == "any":
        return True
    if wanted.state == "open":
        return item.state in OPEN_STATES
    return item.state == wanted.state


# --- sample rows -----------------------------------------------------------------------------

_SAMPLE_FEEDS = (
    Feed("asks", "Asks on this board", "read from the board · leaves when you answer or drop it"),
    Feed("dialogs", "Agents at a dialog", "read from each pane · leaves when the agent goes on"),
    Feed("github-reviews", "GitHub reviews", "read through gh · leaves when the review is done"),
    Feed("slack", "Slack", "mentions of you", state="off", why="not a feed yet"),
)

_SAMPLE_ROWS: tuple[tuple[str, str, str, str, str, str, int], ...] = (
    ("asks:1", "ask", "Which port should the preview use?", "owner", "coder-1", "open", 125),
    ("asks:2", "decision", "Keep the old name as an alias?", "owner", "manager", "replied", 48),
    ("asks:3", "ask", "Is the test fixture safe to share?", "coder-2", "coder-1", "open", 30),
    ("asks:4", "ask", "Which day does the release go out?", "owner", "manager", "deferred", 1500),
    ("asks:5", "ask", "May the log keep the file name?", "owner", "tester-1", "closed", 2900),
    ("dialogs:1", "dialog", "coder-2 asks to run the tests", "owner", "coder-2", "open", 6),
    ("github-reviews:1", "review", "Show the last read time", "owner", "coder-1", "open", 71),
    ("github-reviews:2", "review", "Rename the settings page", "", "coder-2", "open", 200),
)


class SampleSource:
    """Made-up rows with the shape of real ones: three feeds that are read, and one that is not
    connected. Every row's age is counted from when the source was made."""

    sample = True

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or (lambda: datetime.now(tz=UTC))
        started = self._clock()
        self._items = tuple(
            Item(
                id=id_,
                feed=id_.partition(":")[0],
                kind=kind,
                title=title,
                at=started - timedelta(minutes=minutes),
                owner=owner,
                sender=sender,
                state=state,
            )
            for id_, kind, title, owner, sender, state, minutes in _SAMPLE_ROWS
        )

    def feeds(self) -> tuple[Feed, ...]:
        now = self._clock()
        return tuple(feed if feed.off else replace(feed, as_of=now) for feed in _SAMPLE_FEEDS)

    def items(self, wanted: Filter, since: str = "") -> Reading:
        feeds = tuple(f for f in self.feeds() if not wanted.feeds or f.id in wanted.feeds)
        cursor = "1"  # the rows never change
        if since == cursor:
            return Reading(None, cursor, feeds)
        return Reading(tuple(i for i in self._items if matches(i, wanted)), cursor, feeds)


def page_source() -> PageSource:
    """The source a page draws from."""
    return SampleSource()
