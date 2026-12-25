"""The Page tab, driven headless by its keys: the first run, every change, and what it says."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any, ClassVar, TypeVar

import pytest
from rich.text import Text
from textual.app import App, ComposeResult
from textual.pilot import Pilot
from textual.widgets import Input, Static

from aisquare.cli.ui.views import page as page_view
from aisquare.cli.ui.views.page import BoxView, PageView, Pickers
from aisquare.core import atomic, experimental, paths
from aisquare.services import page_read, pages
from aisquare.services.page_source import PageSource, SampleSource
from aisquare.services.pages import PageFile
from tests.budgets import budget
from tests.page_sources import NOW, Scripted, feed, item

T = TypeVar("T")

READY = """\
name = "My page"
columns = [["waits"]]

[box.waits]
title = "What waits for me"
feeds = ["asks", "dialogs", "github-reviews"]
owner = "me"
state = "open"
order = "oldest first"
view = "list"
"""


class Host(App[None]):
    """A bare app around one page. It binds the page's letters too, as the fleet UI does."""

    BINDINGS: ClassVar = [("a", "said('a')", ""), ("w", "said('w')", ""), ("r", "said('r')", "")]

    def __init__(self, source: PageSource, *, limit_s: float, refresh_seconds: float) -> None:
        super().__init__()
        self.page = PageView(source=source, limit_s=limit_s, refresh_seconds=refresh_seconds)
        self.heard: list[str] = []
        self.toasts: list[str] = []

    def compose(self) -> ComposeResult:
        yield self.page

    def action_said(self, key: str) -> None:
        self.heard.append(key)

    def notify(self, message: str, **kwargs: Any) -> None:
        self.toasts.append(message)
        super().notify(message, **kwargs)


class Hand:
    """A person at the page: keys in, what is on the screen out."""

    def __init__(self, pilot: Pilot[None], host: Host) -> None:
        self.pilot, self.host, self.page = pilot, host, host.page

    async def until(self, holds: Callable[[], bool], what: str) -> None:
        end = time.monotonic() + budget(10)
        while not holds():
            assert time.monotonic() < end, f"waited for {what}; the screen says:\n{self.screen}"
            await self.pilot.pause(0.01)

    async def press(self, *keys: str) -> None:
        """Press the keys, then wait until every change they asked for is made and drawn."""
        await self.pilot.press(*keys)
        await self.settled()

    async def settled(self) -> None:
        done = threading.Event()

        def last() -> None:
            done.set()

        self.page.post_message(self.page.Asked(last))
        await self.until(done.is_set, "the changes")
        await self.until(lambda: not self.page.reader._busy, "the reads")
        await self.pilot.pause()

    def text(self, where: str) -> str:
        return str(self.page.query_one(where, Static).content)

    @property
    def screen(self) -> str:
        """What is drawn, a line for each row of the terminal."""
        rows = self.host.screen._compositor.render_strips()
        return "\n".join(row.text.rstrip() for row in rows)

    def box(self, key: str) -> str:
        return next(str(v.content) for v in self.page.query(BoxView) if v.key == key)

    @property
    def file(self) -> str:
        return self.page.file.path.read_text(encoding="utf-8")


def drive(
    scenario: Callable[[Hand], Coroutine[Any, Any, T]],
    *,
    source: PageSource | None = None,
    size: tuple[int, int] = (80, 40),
    limit_s: float = 5.0,
    refresh_seconds: float = 60.0,
) -> T:
    async def run() -> T:
        host = Host(source or SampleSource(), limit_s=limit_s, refresh_seconds=refresh_seconds)
        async with host.run_test(size=size) as pilot:
            hand = Hand(pilot, host)
            await hand.until(lambda: host.page._looked, "the first look at the file")
            await hand.settled()
            host.page.focus()
            await pilot.pause()
            return await scenario(hand)

    return asyncio.run(run())


FIRST_RUN = ("a", "space", "down", "space", "down", "space", "enter", "enter")
"""Add a list, tick three feeds, take the name offered, and add it."""


def test_the_first_run_by_keys_gives_exactly_the_documented_file() -> None:
    async def scenario(hand: Hand) -> str:
        assert "This page is empty" in hand.text("#page-first")
        await hand.press("a")
        await hand.press("space")
        assert "Which port should the preview use?" in hand.box(page_view.DRAFT), "live rows"
        assert not hand.page.file.path.exists(), "nothing is saved before the last Enter"
        assert "Enter to the name" in hand.text("#page-keys")
        await hand.press("down", "space", "down", "space", "enter")
        assert hand.page.query_one(Input).value == "What waits for me"
        assert "Enter add it" in hand.text("#page-keys")
        await hand.press("enter")
        assert "Which port should the preview use?" in hand.box("waits")
        return hand.file

    assert drive(scenario) == READY


def test_a_name_that_is_typed_replaces_the_one_offered() -> None:
    async def scenario(hand: Hand) -> str:
        await hand.press("a", "space", "enter", *"Port", "enter")
        return hand.file

    assert 'columns = [["port"]]' in drive(scenario)


def test_the_ready_page_by_one_key_gives_the_same_file() -> None:
    async def scenario(hand: Hand) -> str:
        await hand.press("w")
        return hand.file

    assert drive(scenario) == READY


def test_the_ready_page_draws_from_the_feeds_there_are() -> None:
    async def scenario(hand: Hand) -> str:
        await hand.press("w")
        return hand.file

    made = drive(scenario, source=Scripted([feed("asks"), feed("mail")], []))
    assert made == READY.replace(', "dialogs", "github-reviews"', "")


def test_the_first_screen_names_each_feed_how_it_is_read_and_when() -> None:
    source = Scripted(
        [
            feed("asks"),
            feed("github", "stale", minutes=61, why="unreachable"),
            feed("slack", "off", why="not a feed yet", minutes=None),
        ],
        [item("asks:1", "Which [/x] port?")],
    )

    async def scenario(hand: Hand) -> str:
        first = hand.text("#page-first")
        assert "Asks · read at" in first and "how asks is read" in first
        assert "Github · not read since" in first and "(unreachable)" in first
        assert "Slack · not a feed yet" in first
        assert "Which [/x] port?" in first
        assert "w  What waits for me" in first
        assert "w ready-made list" in hand.text("#page-keys")
        return first

    drive(scenario, source=source)


def test_every_common_change_is_a_key_and_is_in_the_file_at_once() -> None:
    async def scenario(hand: Hand) -> None:
        await hand.press("w")
        await hand.press("a", "space", "enter", *"Alpha", "enter")
        columns = [hand.page.file.page.columns]
        for keys in (("e", "shift+up"), ("shift+right",)):
            await hand.press(*keys)
            columns.append(hand.page.file.page.columns)
        assert columns == [(("waits", "alpha"),), (("alpha", "waits"),), (("waits",), ("alpha",))]
        await hand.press("enter", "down", "down", "down", "down", "right")
        assert hand.page.file.page.boxes["alpha"].owner == "anyone", "no key saves a picker"
        await hand.press("down", "left", "down", "right", "escape")
        alpha = hand.page.file.page.boxes["alpha"]
        assert (alpha.state, alpha.order) == ("any", "newest first")
        await hand.press("r", *"Mine", "enter")
        assert hand.page.file.page.name == "Mine"
        await hand.press("d")
        assert hand.page.file.page.order == ("waits",)
        assert pages.parse(hand.file) == hand.page.file.page
        assert "Mine" in hand.text("#page-name")

    drive(scenario)


def test_a_change_shows_in_under_a_second() -> None:
    async def scenario(hand: Hand) -> float:
        began = time.monotonic()
        await hand.press("w")
        return time.monotonic() - began

    assert drive(scenario) < budget(1.0)


def test_undo_and_redo_by_keys_go_over_fifty_changes() -> None:
    async def scenario(hand: Hand) -> None:
        await hand.press("w", "a", "space", "enter", *"Alpha", "enter", "e")
        moved = hand.file
        for _ in range(24):  # by the keys' own actions: a scripted key press is slow, not a change
            hand.page.action_move("up")
            hand.page.action_move("down")
        await hand.press("shift+up", "shift+down")
        last = hand.file
        for _ in range(48):
            hand.page.action_undo()
        await hand.press("u", "u")
        assert hand.file == moved
        await hand.press("u", "u")
        assert not hand.page.file.path.exists() and "This page is empty" in hand.screen
        await hand.press("u")
        assert hand.host.toasts[-1] == "There is nothing to undo."
        for _ in range(50):
            hand.page.action_redo()
        await hand.press("U", "U")
        assert hand.file == last

    drive(scenario)


def test_keys_pressed_faster_than_the_disk_are_all_made_in_their_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write = atomic.write_replacing

    def slowly(*args: Any, **kwargs: Any) -> bool:
        time.sleep(0.05)
        return write(*args, **kwargs)

    monkeypatch.setattr(pages, "write_replacing", slowly)

    async def scenario(hand: Hand) -> None:
        for name in ("Alpha", "Beta", "Gamma"):
            await hand.press("a", "space", "enter", *name, "enter")
        await hand.press("e", "shift+up", "shift+up", "shift+down", "d", "u")
        assert hand.page.file.page.columns == (("alpha", "gamma", "beta"),)

    drive(scenario)


def test_a_change_in_the_file_is_on_the_open_page_and_a_wrong_one_is_named_by_line() -> None:
    async def scenario(hand: Hand) -> None:
        await hand.press("w")
        path = hand.page.file.path
        path.write_text(READY.replace("What waits for me", "Mine [/b]"), encoding="utf-8")
        await hand.until(lambda: "Mine [/b]" in hand.screen, "the change in the file")
        path.write_text(READY.replace('"dialogs"', '"githb"'), encoding="utf-8")
        await hand.until(lambda: "line 6" in hand.screen, "the mistake in the file")
        assert '"githb" is no feed rlx knows here' in hand.text("#page-wrong")
        assert "Mine [/b]" in hand.screen, "the last page that was right stays"
        await hand.press("u")
        assert "line 6" not in hand.screen and "Mine [/b]" in hand.file

    drive(scenario, refresh_seconds=0.05, size=(100, 40))


def test_a_change_that_cannot_be_saved_is_said_and_the_page_stays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario(hand: Hand) -> None:
        await hand.press("w")

        def full(*_: object, **__: object) -> bool:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(pages, "write_replacing", full)
        await hand.press("e", "r", *"Other", "enter")
        assert "No space left on device" in hand.host.toasts[-1]
        assert "No space left on device" in hand.text("#page-wrong")
        assert hand.page.file.page.name == "My page" and "What waits for me" in hand.screen

    drive(scenario)


def test_a_file_that_is_wrong_at_the_start_is_named_and_kept() -> None:
    path = paths.pages_dir() / "my-page.toml"
    path.parent.mkdir(parents=True)
    path.write_text("half a", encoding="utf-8")

    async def scenario(hand: Hand) -> None:
        assert "line 1" in hand.text("#page-wrong")
        await hand.press("w")
        assert "line 1" in hand.host.toasts[-1]
        await hand.press("u")
        assert path.read_text(encoding="utf-8") == "half a"

    drive(scenario)


def two_boxes() -> None:
    path = paths.pages_dir() / "my-page.toml"
    path.parent.mkdir(parents=True)
    path.write_text(
        'columns = [["one", "two"]]\n[box.one]\nfeeds = ["asks"]\n[box.two]\nfeeds = ["github"]\n',
        encoding="utf-8",
    )


def test_a_box_that_raises_keeps_its_rows_and_the_rest_of_the_page_lives() -> None:
    two_boxes()
    source = Scripted(
        [feed("asks"), feed("github")], [item("asks:1", "First"), item("github:1", "Second")]
    )

    async def scenario(hand: Hand) -> None:
        assert "First" in hand.box("one")
        source.raises[("asks",)] = "the [store] is locked"
        source.all_items.append(item("github:2", "Third"))
        await hand.until(lambda: "stopped" in hand.box("one"), "the box that stopped")
        await hand.until(lambda: "Third" in hand.box("two"), "the other box")
        assert "First" in hand.box("one") and "the [store] is locked" in hand.box("one")
        await hand.press("e", "down", "shift+up")
        assert hand.page.file.page.columns == (("two", "one"),), "the page still answers"
        source.raises.clear()
        await hand.until(lambda: "stopped" not in hand.box("one"), "the box to come back")

    drive(scenario, source=source, refresh_seconds=0.05)


def test_a_box_that_never_answers_says_so_while_the_keys_go_on() -> None:
    two_boxes()
    source = Scripted([feed("asks"), feed("github")], [item("github:1", "Second")])
    source.hangs.add(("asks",))

    async def run() -> None:
        host = Host(source, limit_s=0.3, refresh_seconds=0.1)
        async with host.run_test(size=(80, 40)) as pilot:
            hand = Hand(pilot, host)
            await hand.until(lambda: "Second" in hand.screen, "the other box")
            await hand.until(lambda: "no answer in 0.3 seconds" in hand.screen, "the slow box")
            host.page.focus()
            await pilot.press("e")
            await hand.until(lambda: "Esc done" in hand.screen, "the keys")
        source.release.set()

    asyncio.run(run())
    assert threading.get_ident() not in source.threads, "no read runs on the UI thread"


def test_a_row_of_a_feed_that_is_down_stays_and_is_drawn_dim() -> None:
    two_boxes()
    source = Scripted(
        [feed("asks"), feed("github", "error", minutes=9)],
        [item("asks:1", "First"), item("github:1", "Second")],
    )

    async def scenario(hand: Hand) -> None:
        views = {v.key: v.content for v in hand.page.query(BoxView)}
        assert "not read since" in str(views["two"]) and "not read since" not in str(views["one"])
        titles = {
            key: [str(span.style) for span in text.spans if span.start == 0]
            for key, text in views.items()
            if isinstance(text, Text)
        }
        assert titles == {"one": [], "two": ["dim"]}

    drive(scenario, source=source)


def test_the_last_line_is_always_there_and_follows_the_boxes() -> None:
    async def scenario(hand: Hand) -> None:
        assert "Which port should the preview use?" in hand.text("#page-last")
        await hand.press("w")
        last = hand.text("#page-last")
        assert last.startswith("Nothing hidden, read at") and last.endswith("Slack: not a feed yet")
        await hand.press("e", "enter", "space", "escape")
        assert "Which port should the preview use?" in hand.text("#page-last"), "asks are unticked"
        assert hand.page.query_one("#page-last").region.height > 0

    drive(scenario)


def test_an_agents_words_stay_words_in_every_place_they_are_drawn() -> None:
    odd = "[/dev] or [b]8750[/b]? [link=x] \x1b[31m" + "word " * 1000
    source = Scripted(
        [feed("asks"), feed("github")],
        [item("asks:1", odd, sender="[/red]"), item("github:1", odd, minutes=90)],
    )

    async def scenario(hand: Hand) -> None:
        assert "[/dev] or [b]8750[/b]? [link=x]" in hand.text("#page-first")
        await hand.press("a", "space", "enter", *"[/b]x", "enter")
        assert "[/dev] or [b]8750[/b]? [link=x]" in hand.screen
        assert "[/red]" in hand.screen and "[/b]x" in hand.screen
        assert "\x1b" not in hand.screen
        assert "[/dev] or [b]8750[/b]?" in hand.text("#page-last")
        await hand.press("e", "enter", "escape")

    drive(scenario, source=source)


@pytest.mark.parametrize("width", [44, 50, 80, 160])
def test_no_question_is_cut_at_any_width(width: int) -> None:
    question = "Should the preview use the port of the last run or ask for a free one each time?"
    source = Scripted([feed("asks")], [item("asks:1", question, sender="coder-1")])

    async def scenario(hand: Hand) -> None:
        await hand.press("a", "space", "enter", "enter")
        drawn = " ".join(hand.box("waits").split())
        assert question in drawn and "coder-1" in drawn
        widest = max(len(line) for line in hand.box("waits").splitlines())
        view = hand.page.query(BoxView).first()
        assert widest <= view.content_size.width

    drive(scenario, source=source, size=(width, 40))


def test_columns_are_drawn_one_under_another_when_there_is_no_room() -> None:
    path = paths.pages_dir() / "my-page.toml"
    path.parent.mkdir(parents=True)
    path.write_text(
        'columns = [["one"], ["two"]]\n[box.one]\nfeeds = ["asks"]\n[box.two]\nfeeds = ["asks"]\n',
        encoding="utf-8",
    )

    async def places(hand: Hand) -> tuple[bool, bool]:
        one, two = (view.region for view in hand.page.query(BoxView))
        return one.y == two.y, one.x == two.x

    assert drive(places, size=(100, 40)) == (True, False)
    assert drive(places, size=(50, 40)) == (False, True)


def test_enter_opens_a_rows_link_and_the_rows_are_gone_over_by_arrows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(page_view, "open_url", opened.append)
    source = Scripted(
        [feed("asks")],
        [
            item("asks:1", minutes=9, link="https://example.com/1"),
            item("asks:2", minutes=5, link="file:///etc/passwd"),
        ],
    )

    async def scenario(hand: Hand) -> None:
        await hand.press("a", "space", "enter", "enter", "down", "enter")
        await hand.until(lambda: opened == ["https://example.com/1"], "the link")
        await hand.press("down", "down", "enter")
        assert opened == ["https://example.com/1"], "only a web address is opened"
        assert "nothing to open" in hand.host.toasts[-1]

    drive(scenario, source=source)


def test_a_key_the_page_has_no_use_for_goes_on_to_the_app() -> None:
    async def scenario(hand: Hand) -> list[str]:
        await hand.press("w")
        await hand.press("w", "r")  # the page has a box: neither key is the page's now
        await hand.press("a", "escape")
        return hand.host.heard

    assert drive(scenario) == ["w", "r"]


def test_leaving_the_form_adds_nothing_and_a_box_without_a_feed_is_refused() -> None:
    async def scenario(hand: Hand) -> None:
        await hand.press("a", "space", "escape")
        assert not hand.page.file.path.exists() and "This page is empty" in hand.screen
        await hand.press("a", "enter", "enter")
        assert hand.host.toasts[-1] == "Tick at least one feed first."
        assert isinstance(hand.host.focused, Pickers)

    drive(scenario)


def test_two_views_of_the_page_share_its_undo() -> None:
    async def first(hand: Hand) -> PageFile:
        await hand.press("w")
        return hand.page.file

    async def second(hand: Hand) -> PageFile:
        await hand.press("u")
        return hand.page.file

    assert drive(first) is drive(second)
    assert not (paths.pages_dir() / "my-page.toml").exists()


def test_a_page_that_is_not_shown_reads_nothing() -> None:
    source = Scripted([feed("asks")], [])

    async def scenario(hand: Hand) -> None:
        hand.page.display = False
        await hand.pilot.pause(0.2)
        asked = len(source.asked)
        await hand.pilot.pause(0.3)
        assert len(source.asked) == asked
        hand.page.display = True
        await hand.until(lambda: len(source.asked) > asked, "a read when it shows again")

    drive(scenario, source=source, refresh_seconds=0.05)


def test_the_switch_is_off_by_default_and_its_variable_wins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv(experimental.PAGE_ENV, raising=False)
    assert experimental.page_enabled() is False
    monkeypatch.setenv(experimental.PAGE_ENV, "1")
    assert experimental.page_enabled() is True
    config = paths.config_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("[experimental]\npage = true\n", encoding="utf-8")
    monkeypatch.delenv(experimental.PAGE_ENV)
    assert experimental.page_enabled() is True
    monkeypatch.setenv(experimental.PAGE_ENV, "0")
    assert experimental.page_enabled() is False


def test_the_clock_of_the_tests_is_the_sources() -> None:
    assert page_read.clock(NOW, NOW).count(":") == 1
