"""What every feed adapter must pass, one of rlx's own or of a service elsewhere.

A suite for an adapter is a subclass of :class:`AdapterChecks` with one fixture, ``source``: a
:class:`Source` with one item in it, which the checks read, take down and bring back. An
adapter that passes can take another's place with no change for a page or a reader."""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from aisquare.services import feeds
from aisquare.services.feeds import Adapter, Filter, Reach


@dataclass(frozen=True)
class Source:
    """An adapter whose source holds one item."""

    adapter: Adapter
    reach: Callable[[], Reach]
    """What the checks read the adapter with, as :func:`feeds.items` would now."""
    down: Callable[[], AbstractContextManager[object]]
    """The source cannot be read while this is entered."""
    private: str
    """Words the source holds beside its item, which no item may carry."""


class AdapterChecks:
    """The checks. Each reads through :func:`feeds.items`, as a page does, or the adapter."""

    def _read(self, source: Source, since: str = "") -> feeds.Reading:
        return feeds.items(Filter(feeds=source.adapter.id), since)

    def test_the_same_item_read_twice_is_one_item_and_unchanged(self, source: Source) -> None:
        first = self._read(source)
        assert first.items is not None and len(first.items) == 1
        again = self._read(source, first.cursor)
        assert again.unchanged and again.cursor == first.cursor
        assert self._read(source).items == first.items

    def test_a_cursor_it_does_not_know_gets_the_whole_present_state(self, source: Source) -> None:
        fresh = source.adapter.read(source.reach(), "")
        stale = source.adapter.read(source.reach(), "a cursor of another life")
        assert fresh.items is not None and len(fresh.items) == 1
        assert stale.items == fresh.items
        assert self._read(source, "a cursor of another life").items == fresh.items

    def test_a_source_that_is_down_at_first_says_so_and_claims_nothing(
        self, source: Source
    ) -> None:
        with source.down():
            (feed,) = self._read(source).feeds
        assert feed.state == "error" and feed.why
        assert feed.as_of is None, "it was never read"

    def test_a_source_that_goes_down_loses_no_row_and_keeps_its_last_time(
        self, source: Source
    ) -> None:
        good = self._read(source)
        with source.down():
            bad = self._read(source)
        (was,), (now,) = good.feeds, bad.feeds
        assert bad.items == good.items, "its rows stay"
        assert (now.state, now.as_of) == ("error", was.as_of)
        assert now.why in feeds.WHYS or now.why.startswith("wait until ")
        assert bad.cursor != good.cursor, "a page draws the change"
        (back,) = self._read(source).feeds
        assert (back.state, back.why) == ("ok", "")

    def test_a_feed_says_what_it_covers_and_whose_connection_reads_it(self, source: Source) -> None:
        (feed,) = self._read(source).feeds
        assert feed.name and feed.said and feed.connection and feed.adapter
        assert feed.shape in ("list", "stream")
        assert feed.as_of is not None
        assert datetime.now(UTC) - feed.as_of < timedelta(minutes=1)

    def test_no_item_carries_what_its_source_holds_beside_it(self, source: Source) -> None:
        (item,) = self._read(source).items or ()
        line = item.as_json()
        assert source.private not in json.dumps(line)
        assert feeds.check(line) == item, "what it gives is a line rlx takes"
        for forbidden in ("text", "body", "message"):
            with pytest.raises(feeds.Refused, match=f"unknown field: {forbidden}") as refused:
                feeds.check({**line, forbidden: source.private})
            assert source.private not in str(refused.value)
