"""A scripted source for the page's tests. Not a test module."""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from aisquare.services.page_source import Feed, Filter, Item, Reading, matches

NOW = datetime(2026, 12, 25, 10, 42, tzinfo=UTC)


def item(id_: str, title: str = "", *, minutes: int = 5, **fields: object) -> Item:
    feed = id_.partition(":")[0]
    made = Item(id_, feed, "ask", title or id_, NOW - timedelta(minutes=minutes), owner="owner")
    return replace(made, **fields)  # type: ignore[arg-type]


def feed(id_: str, state: str = "ok", *, why: str = "", minutes: int | None = 0) -> Feed:
    as_of = None if minutes is None else NOW - timedelta(minutes=minutes)
    return Feed(id_, id_.capitalize(), f"how {id_} is read", state=state, as_of=as_of, why=why)


class Scripted:
    """Feeds and rows that a test sets, a filter that raises, and one that never answers."""

    sample = False

    def __init__(self, feeds: list[Feed], items: list[Item]) -> None:
        self.all_feeds = feeds
        self.all_items = items
        self.raises: dict[tuple[str, ...], str] = {}
        """What a read of exactly these feeds raises."""
        self.hangs: set[tuple[str, ...]] = set()
        self.release = threading.Event()
        self.asked: list[tuple[Filter, str]] = []
        self.threads: set[int] = set()

    def feeds(self) -> tuple[Feed, ...]:
        return tuple(self.all_feeds)

    def items(self, wanted: Filter, since: str = "") -> Reading:
        self.asked.append((wanted, since))
        self.threads.add(threading.get_ident())
        if wanted.feeds in self.hangs:
            self.release.wait(30)
        if wanted.feeds in self.raises:
            raise RuntimeError(self.raises[wanted.feeds])
        found = tuple(i for i in self.all_items if matches(i, wanted))
        feeds = tuple(f for f in self.all_feeds if not wanted.feeds or f.id in wanted.feeds)
        cursor = str(hash(found))
        return Reading(None if since == cursor else found, cursor, feeds)
