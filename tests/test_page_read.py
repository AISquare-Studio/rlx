"""What a page says it read: rows, honest states, and the last line that no box can hide."""

from __future__ import annotations

import threading
import time

import pytest

from aisquare.services import page_read, pages
from aisquare.services.page_read import PageReader, answer
from aisquare.services.page_source import Filter, SampleSource, one_line
from aisquare.services.pages import Box, Page
from tests.page_sources import NOW, Scripted, feed, item


def page_of(*boxes: Box) -> Page:
    return Page(columns=(tuple(b.id for b in boxes),), boxes={b.id: b for b in boxes})


def box(id_: str, *feeds: str, **fields: str) -> Box:
    return Box(id=id_, title=id_, feeds=feeds, **fields)


def reader_of(source: Scripted, limit_s: float = 5.0) -> PageReader:
    return PageReader(source, limit_s=limit_s, clock=lambda: NOW)


def said(reader: PageReader, one: Box) -> str:
    return " | ".join(page_read.said_of(reader.state(one), NOW))


def at(minutes: int = 0) -> str:
    """The clock ``minutes`` before the tests' now, as this machine's own time reads."""
    return page_read.clock(item("x:1", minutes=minutes).at, NOW)


def test_rows_come_in_the_order_the_box_asks_for() -> None:
    source = Scripted([feed("asks")], [item("asks:1", minutes=5), item("asks:2", minutes=50)])
    reader = reader_of(source)
    old, new = box("a", "asks"), box("b", "asks", order="newest first")
    reader.read_now(page_of(old, new))
    assert [i.id for i in reader.state(old).rows] == ["asks:2", "asks:1"]
    assert [i.id for i in reader.state(new).rows] == ["asks:1", "asks:2"]


def test_an_answer_of_nothing_new_keeps_the_rows_and_takes_the_new_time() -> None:
    source = Scripted([feed("asks", minutes=9)], [item("asks:1")])
    reader, one = reader_of(source), box("a", "asks")
    reader.read_now(page_of(one))
    source.all_feeds = [feed("asks")]
    reader.read_now(page_of(one))
    assert source.asked[-1][1] or source.asked[-2][1], "the cursor went back to the source"
    assert [i.id for i in reader.state(one).rows] == ["asks:1"]
    assert said(reader, one) == f"Read at {at()}"


def test_an_empty_box_says_nothing_only_when_each_of_its_feeds_was_read() -> None:
    source = Scripted([feed("asks"), feed("github", "stale", minutes=61)], [])
    reader = reader_of(source)
    whole, partly = box("a", "asks"), box("b", "asks", "github")
    reader.read_now(page_of(whole, partly))
    assert said(reader, whole) == f"Nothing here, read at {at()}"
    assert said(reader, partly) == (
        f"No rows from the feeds that were read | Github: not read since {at(61)}"
    )


def test_a_box_on_a_feed_that_is_not_connected_never_says_nothing_is_there() -> None:
    source = Scripted([feed("asks"), feed("slack", "off", why="signed out", minutes=None)], [])
    reader, one = reader_of(source), box("a", "asks", "slack")
    reader.read_now(page_of(one))
    assert said(reader, one) == "No rows from the feeds that were read | Slack: signed out"


def test_the_rows_of_a_feed_that_is_down_stay_and_are_old() -> None:
    source = Scripted(
        [feed("asks"), feed("github", "error", why="unreachable", minutes=3)],
        [item("asks:1"), item("github:1")],
    )
    reader, one = reader_of(source), box("a", "asks", "github")
    reader.read_now(page_of(one))
    state = reader.state(one)
    assert {i.id: state.dimmed(i) for i in state.rows} == {"asks:1": False, "github:1": True}
    assert f"Github: not read since {at(3)} (unreachable)" in said(reader, one)


def test_a_box_whose_source_raises_keeps_its_rows_and_the_others_go_on() -> None:
    source = Scripted([feed("asks"), feed("github")], [item("asks:1"), item("github:1")])
    reader, bad, good = reader_of(source), box("a", "asks"), box("b", "github")
    reader.read_now(page_of(bad, good))
    source.raises[("asks",)] = "the [store] is\nlocked"
    source.all_items = [item("asks:1"), item("github:1"), item("github:2", minutes=1)]
    reader.read_now(page_of(bad, good))
    assert [i.id for i in reader.state(bad).rows] == ["asks:1"]
    assert said(reader, bad) == f"stopped {at()}: the [store] is locked"
    assert [i.id for i in reader.state(good).rows] == ["github:1", "github:2"]
    source.raises.clear()
    reader.read_now(page_of(bad, good))
    assert said(reader, bad) == f"Read at {at()}", "the next good read brings it back"


def test_a_box_that_never_answers_is_stopped_and_holds_nothing_up() -> None:
    source = Scripted([feed("asks"), feed("github")], [item("asks:1"), item("github:1")])
    source.hangs.add(("asks",))
    reader, slow, good = reader_of(source, 0.2), box("a", "asks"), box("b", "github")
    began = time.monotonic()
    reader.read_now(page_of(slow, good))
    assert time.monotonic() - began < 3
    assert said(reader, slow) == f"stopped {at()}: no answer in 0.2 seconds"
    assert [i.id for i in reader.state(good).rows] == ["github:1"]
    reader.read_now(page_of(slow, good))
    reader.read_now(page_of(slow, good))
    asked = [wanted for wanted, _ in source.asked if wanted.feeds == ("asks",)]
    assert len(asked) == 1, "a read that hangs is not started again beside itself"
    source.release.set()
    until = time.monotonic() + 5
    while reader.state(slow).stopped_at is not None and time.monotonic() < until:
        time.sleep(0.01)
    assert [i.id for i in reader.state(slow).rows] == ["asks:1"], "its late answer still counts"


def test_no_read_runs_on_the_thread_that_asks() -> None:
    source = Scripted([feed("asks")], [])
    reader_of(source).read_now(page_of(box("a", "asks")))
    assert source.threads and threading.get_ident() not in source.threads


def last(source: Scripted, *boxes: Box) -> str:
    reader = reader_of(source)
    reader.read_now(page_of(*boxes))
    return answer(reader, page_of(*boxes), NOW).last.said


def test_the_last_line_names_the_oldest_open_item_that_no_box_shows() -> None:
    source = Scripted(
        [feed("asks"), feed("github"), feed("slack", "off", why="not a feed yet")],
        [
            item("asks:1", minutes=300),
            item("github:1", "Merge [/x] it?", minutes=60),
            item("github:2", minutes=5),
            item("github:3", minutes=900, owner="coder-1"),
            item("github:4", minutes=900, state="closed"),
        ],
    )
    assert last(source, box("a", "asks")) == (
        "Also open for you, in no box here: Merge [/x] it? · 1h · Slack: not a feed yet"
    )


def test_the_last_line_says_nothing_hidden_with_the_oldest_time_of_all_feeds() -> None:
    source = Scripted(
        [feed("asks", minutes=2), feed("github"), feed("slack", "off", why="not a feed yet")],
        [item("asks:1"), item("github:1")],
    )
    both = box("a", "asks", "github")
    assert last(source, both) == f"Nothing hidden, read at {at(2)} · Slack: not a feed yet"


def test_the_last_line_never_says_nothing_hidden_over_a_feed_that_was_not_read() -> None:
    source = Scripted([feed("asks"), feed("github", "stale", minutes=20)], [item("asks:1")])
    assert last(source, box("a", "asks", "github")) == (
        f"Nothing hidden in the feeds that were read · Github: not read since {at(20)}"
    )


def test_the_last_line_says_that_it_could_not_check() -> None:
    source = Scripted([feed("asks")], [item("asks:1")])
    source.raises[()] = "locked"
    assert last(source, box("a", "asks")) == (f"Not checked since {at()} what is in no box: locked")


def test_an_item_on_its_way_to_a_box_is_not_hidden_and_one_a_stopped_box_asks_for_is() -> None:
    source = Scripted([feed("asks")], [item("asks:1")])
    reader, one = reader_of(source), box("a", "asks")
    reader.read_now(page_of(one))
    everything = reader.everything
    empty = page_read.BoxState(read=True)
    assert page_read.last_line(everything, [(one, empty)], NOW).item is None
    down = page_read.stopped(empty, "locked", NOW)
    found = page_read.last_line(everything, [(one, down)], NOW).item
    assert found is not None and found.id == "asks:1"


def test_rows_past_the_most_a_box_draws_are_said_and_count_as_hidden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(page_read, "ROWS", 2)
    rows = [item(f"asks:{n}", minutes=100 - n) for n in range(4)]
    source = Scripted([feed("asks")], rows)
    reader, one = reader_of(source), box("a", "asks")
    reader.read_now(page_of(one))
    assert "Only the first 2 rows are drawn." in said(reader, one)
    assert last(source, one) == "Nothing hidden, read at " + at()
    monkeypatch.setattr(page_read, "ROWS", 100)
    assert len(reader_of(source).state(one).rows) == 0


def test_a_long_title_with_controls_is_one_short_printable_line() -> None:
    line = one_line("[b]Pick\x1b[31m one\r\nof\u202e these[/b] " + "x" * 5000)
    assert line.startswith("[b]Pick [31m one of these[/b] xxx") and line.endswith("…")
    assert len(line) == 140 and line.isprintable()
    assert one_line(" " * 5000 + "late") == "…"


def test_the_sample_rows_say_that_they_are_samples_and_need_no_feed() -> None:
    source = SampleSource(clock=lambda: NOW)
    assert source.sample
    reading = source.items(Filter(pages.WAITS_FEEDS))
    assert reading.items and {i.feed for i in reading.items} == set(pages.WAITS_FEEDS)
    assert all(not i.link for i in reading.items)
    assert source.items(Filter(pages.WAITS_FEEDS), reading.cursor).items is None
