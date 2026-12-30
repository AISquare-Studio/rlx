"""*Your week* in asq (SHR1): the card that points it out (``cli.ui.share_ask``) and the page
(``cli.ui.views.your_week``).

The card has the star card's manners (``tests/test_star_card.py`` holds those); what is its own is
here: when it shows, what it says, its three answers, and that it fits at 80x24. The page: that it
opens on what got done and on nothing about sharing, what each choice does to the card and the
words, that nothing of the person's is written over, and what each button lets out, each on its
click alone. Every way out (a browser, the clipboard, GitHub, an agent, a folder's window) is a
stand-in, and every figure is made up (``tests/share_weeks.py``).
"""

from __future__ import annotations

import asyncio
import errno
import functools
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, TypeVar

import pytest
from textual.app import App
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Button, Checkbox, Collapsible, Input, Select, Static, TextArea

from aisquare.cli.ui import share_ask
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.share_ask import ShareAsk, ShareCard
from aisquare.cli.ui.sidebar import YourWeekSelected
from aisquare.cli.ui.star_card import CardButton
from aisquare.cli.ui.views import your_week as page
from aisquare.cli.ui.views.your_week import CardPreview, MakeItYourOwnScreen, YourWeekView
from aisquare.core import folders
from aisquare.core.config import PowerSaverSettings, load_config
from aisquare.models import FleetAgent, FleetAgentState, FleetAgentStatus
from aisquare.services.share import card, maker, places, state, words
from aisquare.services.share.card import CardChoices
from aisquare.services.share.highlight import NO_HOURS, Highlight, Period
from tests.share_weeks import week
from tests.test_star_ask_ui import (
    START,
    Host,
    Seams,
    _row,
    _state,
    drive,
    said,
    seams,  # noqa: F401
    until,
)
from tests.test_ui_shell import Script, no_real_tmux, script, seed  # noqa: F401
from tests.ui_workers import laid_out, settle_page

T = TypeVar("T")
REAL_DRAW = card.draw_card
OFF_STAYS_FOR = page.OFF_STAYS_FOR
FOUND = state.Milestone("record", "record:2026-W50", "Your agents' biggest week yet: 96 hours.")


# --- the offer --------------------------------------------------------------------------------


@pytest.fixture
def offer(monkeypatch: pytest.MonkeyPatch, seams: Seams) -> Seams:  # noqa: F811
    """A milestone to offer, on the star's stand-in clock, in a home rlx has known for long."""
    monkeypatch.setattr(state, "_now", seams.clock)
    monkeypatch.setattr(state, "milestone", lambda **_kwargs: FOUND)
    _state(first_seen=START - timedelta(days=90))
    return seams


def _offers(app: App[Any]) -> list[ShareCard]:
    return [found for found in app.screen.query(ShareCard) if not found.gone]


async def _asked(app: Host, pilot: Pilot[None], seams: Seams) -> tuple[ShareAsk, ShareCard]:  # noqa: F811
    """The engine opened, its first minutes gone, its agents come to rest: the offer shown."""
    asker = ShareAsk(app, measurer=lambda _found: week())
    asker.share_opened()
    seams.clock.move(minutes=5)
    asker.share_frame({"prj_a": [_row("working")]})
    asker.share_frame({"prj_a": [_row("waiting")]})
    assert await until(pilot, lambda: asker.waiting is not None)
    assert _offers(app) == [], "nobody has pressed anything: nobody may be there"
    asker.person_is_here()
    assert await until(pilot, lambda: bool(_offers(app)) and laid_out(app))
    return asker, _offers(app)[0]


def test_the_offer_comes_when_the_fleet_comes_to_rest_and_once_a_run(offer: Seams) -> None:
    async def go(app: Host, pilot: Pilot[None]) -> dict[str, Any]:
        asker, shown = await _asked(app, pilot, offer)
        said = f"{shown._headline.render()} {shown._ask.render()}"
        shown.card_not_now()
        assert await until(pilot, lambda: state.load_state().not_nows == 1)
        offer.clock.move(days=400)
        asker.share_frame({"prj_a": [_row("working")]})
        asker.share_frame({"prj_a": [_row("waiting")]})
        await settle_page(app)
        asker.person_is_here()
        return {"said": said, "again": _offers(app), "asked": state.load_state().asked}

    got = drive(go)
    assert got["said"] == (
        f"{FOUND.headline} 14 pull requests merged and 23 tasks done. See what got done, and keep "
        "a card of it."
    )
    assert "shar" not in got["said"].lower(), "it points out the week; sharing is the page's"
    assert got["again"] == []
    assert got["asked"] == [FOUND.key]
    assert offer.rang == offer.pushed == offer.pages == []
    assert offer.gh.calls == [], "its figures are this machine's alone"


@pytest.mark.parametrize("blocked", ["working", "need", "off", "silenced", "saver", "starred"])
def test_no_offer_where_a_rule_says_no(
    offer: Seams, monkeypatch: pytest.MonkeyPatch, blocked: str
) -> None:
    measured: list[object] = []

    async def go(app: Host, pilot: Pilot[None]) -> list[ShareCard]:
        def measurer(found: state.Milestone) -> Highlight:
            measured.append(found)
            return week()

        asker = ShareAsk(app, measurer=measurer)
        asker.share_opened()
        offer.clock.move(minutes=5)
        agents = {"prj_a": [_row("waiting")]}
        if blocked == "working":
            agents = {"prj_a": [_row("waiting"), _row("working", "coder-2")]}
        elif blocked == "need":
            agents = {"prj_a": [_row("waiting"), _row("attention", "coder-2")]}
        elif blocked == "off":
            app.ui_shown = app.ui_shown.model_copy(update={"offer_your_week": False})
        elif blocked == "silenced":
            app.silenced = True
        elif blocked == "saver":
            app.snapshot.power_saver = PowerSaverSettings(enabled=True)
        else:
            _state(first_seen=START - timedelta(days=90), last_ask_at=offer.clock())
        asker.share_frame({"prj_a": [_row("working")]})
        asker.share_frame(agents)
        await settle_page(app)
        asker.person_is_here()
        await pilot.pause()
        return _offers(app)

    assert drive(go) == []
    assert measured == [], "nothing is measured for an offer that may not be made"


def test_no_answer_is_not_a_no(offer: Seams) -> None:
    """The time running out rests the offer (``state.record_ask``) and counts for nothing."""

    async def go(app: Host, pilot: Pilot[None]) -> None:
        _, shown = await _asked(app, pilot, offer)
        assert await until(pilot, lambda: state.load_state().asked == [FOUND.key])
        shown._card_time_up()
        await settle_page(app)
        assert _offers(app) == []

    drive(go)
    kept = state.load_state()
    assert (kept.not_nows, kept.rest_until) == (0, offer.clock() + state.REST)


def test_an_offer_waits_out_a_need_and_not_for_ever(offer: Seams) -> None:
    async def go(app: Host, pilot: Pilot[None]) -> None:
        asker = ShareAsk(app, measurer=lambda _found: week())
        asker.share_opened()
        offer.clock.move(minutes=5)
        asker.share_frame({"prj_a": [_row("working")]})
        asker.share_frame({"prj_a": [_row("waiting")]})
        assert await until(pilot, lambda: asker.waiting is not None)
        asker.share_frame({"prj_a": [_row("attention")]})
        asker.person_is_here()
        assert _offers(app) == [] and asker.waiting is not None, "a need first"
        offer.clock.move(hours=13)
        asker.share_frame({"prj_a": [_row("waiting")]})
        asker.person_is_here()
        assert _offers(app) == [] and asker.waiting is None, "yesterday's figures are not shown"

    drive(go)


def test_see_your_week_opens_the_page_on_the_milestones_period(offer: Seams) -> None:
    opened: list[str | None] = []

    class Shell(Host):
        def on_your_week_selected(self, event: YourWeekSelected) -> None:
            opened.append(event.when)

    async def run() -> None:
        app = Shell()
        async with app.run_test(size=(120, 40), notifications=True) as pilot:
            _, shown = await _asked(app, pilot, offer)
            await pilot.click(shown.star_button)
            assert await until(pilot, lambda: bool(opened) and not _offers(app))

    asyncio.run(run())
    assert opened == ["this-week"]


def test_dont_ask_again_turns_the_setting_off_and_says_where_the_card_is(
    offer: Seams,
    tmp_path: Path,
    script: Script,  # noqa: F811
) -> None:
    """In the app itself: saved, applied to the running app, and said in the card."""
    seed(tmp_path, ("prj_a", "a", "able-ant"))

    async def go(app: FleetApp, pilot: Pilot[None]) -> str:
        app._share = ShareAsk(app, measurer=lambda _found: week())
        app._share.share_opened()
        offer.clock.move(minutes=5)
        app._share.share_frame({"prj_a": [_row("working")]})
        app._share.share_frame({"prj_a": [_row("waiting")]})
        assert await until(pilot, lambda: app._share is not None and app._share.waiting is not None)
        await settle_page(app)
        assert _offers(app) == []
        await pilot.press("down")  # the person is back
        assert await until(pilot, lambda: bool(_offers(app)) and laid_out(app))
        shown = _offers(app)[0]
        await pilot.click(shown.never_button)
        assert await until(pilot, lambda: shown.outcome is not None)
        assert await until(pilot, lambda: app.ui_shown.offer_your_week is False)
        return str(shown._headline.render())

    assert _fleet(go, (140, 44)) == share_ask.NEVER_SAID
    assert load_config().ui.offer_your_week is False
    assert state.load_state().not_nows == 0


def _fleet(fn: Callable[[FleetApp, Pilot[None]], Awaitable[T]], size: tuple[int, int]) -> T:
    async def run() -> T:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [])
        async with app.run_test(size=size, notifications=True) as pilot:
            await settle_page(app)
            return await fn(app, pilot)

    return asyncio.run(run())


def _show(app: App[Any]) -> ShareCard | None:
    nothing: Callable[[], object] = lambda: None  # noqa: E731
    return share_ask.show_share_card(
        app,
        FOUND.headline,
        week(),
        pressed=nothing,
        closed=nothing,
        never=nothing,
        timeout=600,
    )


@pytest.mark.parametrize("size", [(80, 24), (140, 44)])
def test_the_offer_fits_with_its_three_answers_whole_and_takes_no_keyboard(
    tmp_path: Path,
    script: Script,  # noqa: F811
    size: tuple[int, int],
) -> None:
    seed(tmp_path, ("prj_a", "a", "able-ant"))
    script["prj_a"] = [_row("waiting")]

    async def go(app: FleetApp, pilot: Pilot[None]) -> None:
        before = app.focused
        shown = _show(app)
        assert shown is not None
        assert await until(pilot, lambda: shown.never_button.region.area > 0 and laid_out(app))
        inner = shown.content_region
        labels = (share_ask.SEE_LABEL, share_ask.NOT_NOW_LABEL, share_ask.NEVER_LABEL)
        for button, label in zip(shown.query(CardButton), labels, strict=True):
            assert inner.contains_region(button.region), label
            assert button.content_region.width >= len(label)
        assert app.screen.region.contains_region(shown.region)
        assert app.focused is before
        if size[1] < share_ask.SHORT_UNDER:
            assert shown._picture.region.height == 0
            clear = size[1] - shown.region.bottom
            assert clear >= share_ask.PROMPT_ROOM, "the prompt at the bottom stays in view"
        else:
            assert shown._picture.region.height == share_ask.PICTURE_ROWS

    _fleet(go, size)


def test_too_small_a_screen_shows_no_offer(tmp_path: Path, script: Script) -> None:  # noqa: F811
    seed(tmp_path, ("prj_a", "a", "able-ant"))

    async def go(app: FleetApp, pilot: Pilot[None]) -> ShareCard | None:
        return _show(app)

    assert _fleet(go, (80, 18)) is None


# --- the page ---------------------------------------------------------------------------------


class Out:
    """What the page let out, by the stand-ins."""

    def __init__(self) -> None:
        self.opened: list[str] = []
        self.copied: list[str] = []
        self.pictures: list[str] = []
        self.saved: list[str] = []
        self.pngs: list[bytes] = []
        """Each picture's bytes, copied or saved, in turn."""
        self.shown: list[Path] = []
        self.browser = True
        self.clipboard = True


@pytest.fixture
def out(monkeypatch: pytest.MonkeyPatch) -> Out:
    got = Out()

    def opener(url: str) -> bool:
        got.opened.append(url)
        return got.browser

    def copy(png: bytes, name: str) -> bool:
        got.pngs.append(png)
        got.pictures.append(name)
        return got.clipboard

    def save(png: bytes, name: str) -> Path:
        got.pngs.append(png)
        got.saved.append(name)
        return Path.home() / "Downloads" / name

    def show(file: Path) -> bool:
        got.shown.append(file)
        return True

    monkeypatch.setattr(places, "_open_url", opener)
    monkeypatch.setattr(places, "copy_picture", copy)
    monkeypatch.setattr(places, "save_picture", save)
    monkeypatch.setattr(folders, "can_show", lambda: True)
    monkeypatch.setattr(folders, "show_in_folder", show)
    monkeypatch.setattr(
        page, "copy_and_tell", lambda _app, text, _said, **_kwargs: got.copied.append(text)
    )
    monkeypatch.setattr(card, "draw_card", lambda *args: repr(args[1:]).encode())
    return got


class Shelf(Host):
    """The page alone, its figures made up: the second read has the pull requests."""

    def __init__(self, weeks: dict[tuple[Period, int], Highlight] | None = None) -> None:
        super().__init__()
        self.weeks = weeks if weeks is not None else {("week", 0): week()}
        self.asked: list[tuple[Period, int, bool]] = []
        self.went: list[object] = []

    def load(self, period: Period, back: int, use_gh: bool) -> Highlight:
        self.asked.append((period, back, use_gh))
        found = self.weeks.get((period, back), week(agent_hours=0.0, tasks_done=0))
        return found if use_gh else replace(found, prs_merged=None)

    def compose(self) -> Any:
        yield YourWeekView(loader=self.load, id="your-week")

    def on_maker_started(self, event: object) -> None:
        self.went.append(event)

    def on_agent_selected(self, event: object) -> None:
        self.went.append(event)


def _page(
    fn: Callable[[Shelf, Pilot[None], YourWeekView], Awaitable[T]],
    *,
    size: tuple[int, int] = (160, 60),
    app: Shelf | None = None,
) -> T:
    async def run() -> T:
        shelf = app if app is not None else Shelf()
        async with shelf.run_test(size=size, notifications=True) as pilot:
            await settle_page(shelf)
            return await fn(shelf, pilot, shelf.query_one(YourWeekView))

    return asyncio.run(run())


async def _press(app: App[Any], selector: str) -> None:
    app.query_one(selector, Button).press()
    await settle_page(app)


async def _share(app: App[Any], view: YourWeekView) -> None:
    """The share part opened, as a person opens it."""
    view.query_one("#week-share", Collapsible).collapsed = False
    await settle_page(app)


def _text(view: YourWeekView) -> str:
    return view.query_one("#week-post", TextArea).text


def _said(view: YourWeekView, selector: str) -> str:
    return str(view.query_one(selector, Static).render())


def _line(view: YourWeekView) -> str:
    return view.query_one("#week-line", Input).value


def test_it_opens_on_what_got_done_and_says_nothing_of_sharing(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        assert app.asked == [("week", 0, False), ("week", 0, True)]
        assert view.week == week(), "the pull requests came with the second read"
        figures = _said(view, "#week-figures")
        assert figures.splitlines()[0].split("   ")[0] == "14  pull requests merged"
        assert "23  tasks done   5 more than the week before" in figures
        assert "71  of those while you typed nothing" in figures
        assert "Your agents' biggest week on record." in _said(view, "#week-notes")
        done = _said(view, "#week-done")
        assert "atlas-api   9 pull requests merged, 2 tasks done" in done
        assert "  Rate-limit the public API" in done
        fold = view.query_one("#week-share", Collapsible)
        assert fold.collapsed and fold.title == "Share it, if you like"
        for hidden in ("#week-open", "#week-post", "#week-make"):
            assert view.query_one(hidden).region.area == 0

    _page(go)
    assert (out.opened, out.copied, out.pictures, out.saved) == ([], [], [], [])


def test_copy_summary_gives_the_week_as_text(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        await _press(app, "#week-summary")

    _page(go)
    assert out.copied == [words.summary(week())]


def test_the_line_is_filled_in_from_their_figures_and_marked_as_theirs(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        offered = [one.line for one in words.suggestions(week())]
        assert _line(view) == offered[0]
        assert view.query_one(CardPreview).choices.line == offered[0]
        marks = [str(mark.render()) for mark in view.query(".week-edit").results(Static)]
        assert marks == [page.EDIT_LINE, page.EDIT_WORDS]
        assert all(mark.startswith(page.EDIT) for mark in marks)
        select = view.query_one("#week-suggest", Select)
        rows = [str(label) for label, value in select._options if value is not Select.NULL]
        assert rows == [*offered[1:], page.NO_LINE_LABEL]

    _page(go)


def test_another_line_is_one_pick_away_and_none_is_a_choice(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        select = view.query_one("#week-suggest", Select)
        select.value = "day"
        await settle_page(app)
        assert _line(view) == "Thursday alone was 20 hours."
        assert view.query_one(CardPreview).choices.line == "Thursday alone was 20 hours."
        select.value = page.NO_LINE
        await settle_page(app)
        assert (_line(view), view.choices.line) == ("", "")
        view.load_the_period()
        await settle_page(app)
        assert _line(view) == "", "left out, it stays out"

    _page(go)


def test_what_they_type_takes_its_place_and_is_never_written_over(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        box = view.query_one("#week-line", Input)
        box.focus()
        await settle_page(app)
        await pilot.press("o", "k")
        await settle_page(app)
        assert box.value == "ok", "typing replaces the whole line: it is selected at the focus"
        view.query_one("#week-angle", Select).value = "tasks"
        await settle_page(app)
        assert _line(view) == "ok"
        assert "ok." in _text(view)

    _page(go)


def test_a_line_the_first_one_says_now_gives_way(out: Out) -> None:
    """The second line was the pull requests; the first is made to say them: another is offered."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        view.query_one("#week-suggest", Select).value = "merged"
        await settle_page(app)
        view.query_one("#week-angle", Select).value = "merged"
        await settle_page(app)
        assert _line(view) == "71 hours while I typed nothing."

    _page(go)


def test_the_picture_is_saved_and_shown_where_it_went(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        assert not view.query_one("#week-show").display
        await _press(app, "#week-save")
        where = str(Path("~") / "Downloads" / "rlx-2026-W50-portrait.png")
        assert _said(view, "#week-saved") == f"Saved to {where}"
        await _press(app, "#week-show")

    _page(go)
    assert out.saved == ["rlx-2026-W50-portrait.png"]
    assert out.shown == [Path.home() / "Downloads" / "rlx-2026-W50-portrait.png"]


def test_a_picture_that_cannot_be_saved_says_why(out: Out, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(_png: bytes, _name: str) -> Path:
        raise OSError("No space left on device")

    monkeypatch.setattr(places, "save_picture", full)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        await _press(app, "#week-save")
        assert "No space left on device" in _said(view, "#week-saved")
        assert not view.query_one("#week-show").display

    _page(go)


SIZES = [(49, 20), (69, 26), (129, 44)]


@pytest.mark.parametrize("period", ["week", "month"])
@pytest.mark.parametrize("size", SIZES)
def test_a_key_under_the_preview_says_what_the_lights_are(
    out: Out, size: tuple[int, int], period: Period
) -> None:
    """Whole at any width, while the picture shows them; a month's rows are its weekdays."""
    shelf = Shelf({("week", 0): week(), ("month", 0): week(period="month")})

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        if period == "month":
            await _press(app, "#week-this-month")
        key = view.query_one("#week-key", Static)
        assert await until(pilot, lambda: laid_out(app))
        said = str(key.render())
        assert said == page.KEY[period] and key.display
        assert ("averaged over the month" in said) == (period == "month")
        assert view.query_one("#week-picture").content_region.contains_region(key.region)
        assert key.region.height >= len(textwrap.wrap(said, key.content_region.width)), (
            "all of it shows"
        )
        view.query_one("#week-hours", Checkbox).value = False
        await settle_page(app)
        assert not key.display, "plain water has no lights to explain"

    _page(go, size=size, app=shelf)


@pytest.mark.parametrize("size", SIZES)
def test_the_switch_for_the_hours_is_in_plain_view_by_save_and_by_share(
    out: Out, size: tuple[int, int]
) -> None:
    """Never in a fold of its own, each saying what off does, and the two are one switch."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        await _share(app, view)
        by_save, by_share = (
            view.query_one(f"#week-{tick}", Checkbox) for tick in ("hours", "hours-too")
        )
        for tick, button in ((by_save, "#week-save"), (by_share, "#week-open")):
            assert not any(fold.id == "week-change" for fold in tick.ancestors)
            assert tick.region.width >= len(page.HOURS_LABEL), "its words are whole"
            assert abs(tick.region.y - view.query_one(button).region.y) <= 4, "on the same screen"
        says = list(view.query(".week-hours-says").results(Static))
        assert says[0].region.y == by_save.region.bottom, "what off does, right under its switch"
        assert [str(one.render()) for one in says] == [page.HOURS_SAYS] * 2
        for one in says:
            assert one.region.height >= len(
                textwrap.wrap(page.HOURS_SAYS, one.content_region.width)
            )
        for turned, other, value in ((by_share, by_save, False), (by_save, by_share, True)):
            turned.value = value
            await settle_page(app)
            assert other.value is value and view.choices.hours is value

    _page(go, size=size)


@pytest.mark.parametrize("hours", [True, False])
def test_what_leaves_the_page_is_the_card_alone_never_its_key(
    out: Out, monkeypatch: pytest.MonkeyPatch, hours: bool
) -> None:
    """Saved, copied, or taken to a place: the very bytes ``card.draw_card`` draws, which knows
    nothing of the page. ``test_share.py`` pins every word that is on it."""
    monkeypatch.setattr(card, "draw_card", REAL_DRAW)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        await _share(app, view)
        view.query_one("#week-hours-too", Checkbox).value = hours
        await settle_page(app)
        choices = view.choices
        assert choices.hours is hours and view.shape == "portrait"
        for button in ("#week-save", "#week-copy-picture", "#week-open"):
            await _press(app, button)
        await _press(app, "#week-to-instagram")
        await _press(app, "#week-open")
        portrait = REAL_DRAW(week(), "portrait", choices)
        assert out.pngs == [portrait] * 3 + [REAL_DRAW(week(), "story", choices)]

    _page(go)


# --- sharing, once they open it -----------------------------------------------------------------


def test_the_words_they_edited_are_never_written_over(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        await _share(app, view)
        view.query_one("#week-post", TextArea).load_text("my own words")
        await settle_page(app)
        view.query_one("#week-suggest", Select).value = "day"
        await settle_page(app)
        assert _text(view) == "my own words"
        await _press(app, "#week-voice-calm")
        line = "Thursday alone was 20 hours."
        assert _text(view) == words.post(week(), "linkedin", "calm", line=line)
        await _press(app, "#week-voice-playful")
        assert _text(view) == "my own words", "kept for the voice it was written in"

    _page(go)


def test_the_choices_reach_the_card(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        await _share(app, view)
        for field, value in (("names", True), ("hours", False), ("mark", False)):
            view.query_one(f"#week-{field}", Checkbox).value = value
        view.query_one("#week-sky", Select).value = "dawn"
        view.query_one("#week-angle", Select).value = "tasks"
        await settle_page(app)
        await _press(app, "#week-shape-wide")
        preview = view.query_one(CardPreview)
        assert preview.shape == "wide"
        assert preview.choices == CardChoices(
            "71 hours while I typed nothing.", "tasks", "dawn", hours=False, names=True, mark=False
        )
        assert "atlas-api" in _text(view)

    _page(go)


@pytest.mark.parametrize("network", ["linkedin", "x"])
def test_open_puts_the_picture_on_the_clipboard_and_the_words_in_the_page(
    out: Out, network: words.Network
) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        await _share(app, view)
        await _press(app, f"#week-to-{network}")
        assert "You paste the picture, and you post." in _said(view, "#week-how")
        await _press(app, "#week-open")
        assert out.opened == [places.composer_link(network, _text(view))]
        assert out.copied == [], "the words would take the picture's place"
        assert _said(view, "#week-next") == places.NETWORKS[network].next_step

    _page(go)
    assert out.pictures == ["rlx-2026-W50-portrait.png"]
    assert state.load_state().last_shared_at is not None


def test_an_instagram_story_is_saved_with_its_words_copied(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        await _share(app, view)
        await _press(app, "#week-voice-numbers")
        await _press(app, "#week-to-instagram")
        assert (view.shape, view.voice) == ("story", "playful"), "a caption has no Numbers"
        assert str(view.query_one("#week-open", Button).label) == "Open Instagram"
        await _press(app, "#week-open")
        assert out.copied == [_text(view)]
        assert "Send the picture to your phone" in _said(view, "#week-next")

    _page(go)
    assert (out.saved, out.pictures) == (["rlx-2026-W50-story.png"], [])
    assert out.opened == ["https://www.instagram.com/"]


def test_where_nothing_can_be_opened_or_copied_nothing_is_lost(out: Out) -> None:
    out.browser = out.clipboard = False

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        await _share(app, view)
        await _press(app, "#week-open")
        assert out.copied == [_text(view)]
        assert "No browser can be opened from here. Your words are copied." in _said(
            view, "#week-next"
        )
        await _press(app, "#week-copy-picture")
        assert "Save picture keeps it as a file" in _said(view, "#week-next")

    _page(go)
    assert out.saved == ["rlx-2026-W50-portrait.png"]


def test_too_long_for_x_cannot_be_opened_and_says_by_how_much(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        await _share(app, view)
        await _press(app, "#week-to-x")
        view.query_one("#week-post", TextArea).load_text("y" * 287)
        await settle_page(app)
        assert view.query_one("#week-open", Button).disabled
        assert _said(view, "#week-count") == "7 too many for X"

    _page(go)


def test_numbers_asks_what_helped_and_only_linkedins(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        await _share(app, view)
        line = view.query_one("#week-helped-line")
        assert not line.display
        await _press(app, "#week-voice-numbers")
        assert line.display
        view.query_one("#week-helped", Input).value = "smaller tasks"
        await settle_page(app)
        assert "What helped most: smaller tasks." in _text(view)
        await _press(app, "#week-to-x")
        assert not line.display

    _page(go)


# --- the period --------------------------------------------------------------------------------


def test_a_period_with_nothing_in_it_says_so_and_another_is_one_press_away(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        await _press(app, "#week-last-week")
        assert _said(view, "#week-status") == page.EMPTY
        assert not view.query_one("#week-body").display
        await _press(app, "#week-this-week")
        assert view.query_one("#week-body").display

    _page(go)


def test_another_week_starts_from_its_own_figures(out: Out) -> None:
    """A line typed for one week is not the next one's."""
    before = week(since=week().since - timedelta(days=7), unattended_hours=40.0, agent_hours=60.0)
    shelf = Shelf({("week", 0): week(), ("week", 1): before})

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        view.query_one("#week-line", Input).value = "I planted tomatoes."
        await settle_page(app)
        await _press(app, "#week-last-week")
        assert _line(view) == "40 of them while I typed nothing."

    _page(go, app=shelf)


def test_figures_that_cannot_be_read_say_why(out: Out) -> None:
    class Broken(Shelf):
        def load(self, period: Period, back: int, use_gh: bool) -> Highlight:
            raise OSError("the store is locked")

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> str:
        return _said(view, "#week-status")

    assert "the store is locked" in _page(go, app=Broken())


@pytest.mark.parametrize("size", [(49, 24), (69, 30), (129, 48)])
def test_every_button_is_whole_at_every_width(out: Out, size: tuple[int, int]) -> None:
    """The main pane of a terminal 80, 100 and 160 columns wide; both folds open, and a story,
    whose button has the longest name."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        await _share(app, view)
        view.query_one("#week-change", Collapsible).collapsed = False
        await _press(app, "#week-save")
        await _press(app, "#week-to-instagram")
        assert await until(pilot, lambda: laid_out(app))
        room = view.scrollable_content_region
        for button in view.query(Button):
            if not button.region.area:
                continue
            label = str(button.label)
            assert button.region.x >= room.x and button.region.right <= room.right, label
            assert button.content_region.width >= len(label), label

    _page(go, size=size)


@pytest.mark.parametrize("size", [(129, 48), (160, 48), (200, 60), (140, 44), (110, 30), (69, 30)])
@pytest.mark.parametrize(("when", "saves"), [("this-month", 1), ("this-week", 2)])
def test_where_a_picture_went_can_always_be_reached(
    monkeypatch: pytest.MonkeyPatch, out: Out, size: tuple[int, int], when: str, saves: int
) -> None:
    """Beside the outcomes the card is docked, so in no height of the page's: a month's longer key,
    or a second save's longer name, put *Show in folder* past the last row there was."""
    names = iter(["rlx-2026-W50-portrait.png", "rlx-2026-W50-portrait-2.png"])
    monkeypatch.setattr(
        places, "save_picture", lambda _png, _name: Path.home() / "Downloads" / next(names)
    )

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        if when != "this-week":
            await _press(app, f"#week-{when}")
        for _ in range(saves):
            await _press(app, "#week-save")
        assert await until(pilot, lambda: laid_out(app))
        button = view.query_one("#week-show", Button)
        saved = view.query_one("#week-saved", Static)

        def reached(part: Widget) -> bool:
            """Scrolled to: a save grows the card, and the page grows with it a message later,
            which a slow runner (Windows CI's) had not handled before a single look."""
            view.scroll_to_widget(part, animate=False)
            return bool(part.region.area) and view.scrollable_content_region.contains_region(
                part.region
            )

        keepsake, body = view.query_one(page.Keepsake), view.query_one("#week-body")
        margins = keepsake.styles.margin.top + keepsake.styles.margin.bottom
        assert await until(
            pilot, lambda: body.outer_size.height >= keepsake.outer_size.height + margins
        ), (body.outer_size, keepsake.outer_size, margins)
        for part in (saved, button):
            done = functools.partial(reached, part)
            assert await until(pilot, done), (
                part, view.scrollable_content_region, keepsake.outer_size, keepsake.region,
                body.outer_size, body.styles.min_height, view.max_scroll_y,
                str(saved.render()),
            )  # fmt: skip
            for row in range(part.region.y, part.region.bottom):
                found, _ = app.screen.get_widget_at(part.region.x, row)
                assert found is part, (part, row)

    _page(go, size=size, app=Shelf({("week", 0): week(), ("month", 0): week(period="month")}))


def test_a_period_with_no_agent_time_shows_no_lights_and_no_key(out: Out) -> None:
    quiet = week(
        agent_hours=0.0, prompts=0, minutes_per_prompt=None, hours=NO_HOURS, notes=(),
        night_hours=0.0, unattended_hours=0.0, hands_off=timedelta(0), busiest_day=None,
    )  # fmt: skip

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        assert not view.query_one("#week-key").display
        await _share(app, view)
        assert "minute" not in _text(view) and "hour" not in _text(view)

    _page(go, app=Shelf({("week", 0): quiet}))


# --- Make it your own ---------------------------------------------------------------------------

THEIRS = FleetAgent(
    id="agt_yw",
    project_id="prj_yw",
    label="your-week",
    role="agent",
    pane_id="%9",
    cwd=Path.cwd(),
    created_at=START,
)
MADE = maker.Made(
    "2026-W50",
    "hands-off",
    "I was not missed.",
    "night",
    "square",
    tuple(maker.Version(f"V{at}", f"linkedin {at}", f"x {at}", f"story {at}") for at in (1, 2, 3)),
    check=("12 is not in your figures",),
)


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[CardChoices]:
    """*Start*, the spawn a stand-in: what each was started with."""
    got: list[CardChoices] = []

    def start(_week: Highlight, choices: CardChoices) -> Any:
        got.append(choices)
        return SimpleNamespace(agent=THEIRS)

    monkeypatch.setattr(maker, "start", start)
    monkeypatch.setattr(maker, "runs_on", lambda: "Claude Code on work")
    return got


def test_make_it_your_own_says_what_happens_before_anything_does(
    out: Out, started: list[CardChoices]
) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        await _share(app, view)
        await _press(app, "#week-make")
        dialog = app.screen
        assert isinstance(dialog, MakeItYourOwnScreen)
        given = dialog.given_text().plain
        for label, value in maker.given(week()):
            assert f"{label}: {value}" in given
        assert "atlas-api" not in given and "No project is named" in given
        what = str(dialog.query_one("#make-what", Static).render())
        said = " ".join(what.split())
        assert "It opens nothing by itself and never posts" in said
        told = said.partition("\u201c")[2].partition("\u201d")[0]
        assert maker.go_ahead_in(told) == maker.GoAhead(("linkedin",)), "what it says to type works"
        assert "It runs as Claude Code on work" in str(
            dialog.query_one("#make-where", Static).render()
        )
        assert started == []
        dialog.query_one("#make-cancel", Button).press()
        await settle_page(app)
        assert view.query_one("#week-make").display
        assert app.went == []

    _page(go)
    assert started == []


def test_start_needs_no_typing_and_leaves_them_on_the_page(
    out: Out, started: list[CardChoices]
) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        await _share(app, view)
        await _press(app, "#week-make")
        app.screen.query_one("#make-start", Button).press()
        await settle_page(app)
        assert started == [view.choices]
        assert [type(event).__name__ for event in app.went] == ["MakerStarted"]
        assert _said(view, "#week-maker-says") == page.AT_WORK
        assert not view.query_one("#week-make").display
        await _press(app, "#week-agent")
        assert [type(event).__name__ for event in app.went][1:] == ["AgentSelected"]

    _page(go)
    assert out.opened == []


def test_a_start_that_fails_says_why_and_can_be_tried_again(
    out: Out, started: list[CardChoices], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(*_args: object) -> Any:
        raise maker.MakerError("the fleet is full")

    monkeypatch.setattr(maker, "start", refused)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        await _share(app, view)
        await _press(app, "#week-make")
        app.screen.query_one("#make-start", Button).press()
        await settle_page(app)
        assert "the fleet is full" in str(app.screen.query_one("#make-where", Static).render())
        assert not app.screen.query_one("#make-start", Button).disabled

    _page(go)


def test_what_it_made_shows_on_the_page_and_opens_nothing(
    out: Out, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        monkeypatch.setattr(maker, "made_for", lambda key: MADE if key == MADE.key else None)
        view.made_came()
        await settle_page(app)
        assert not view.query_one("#week-share", Collapsible).collapsed
        assert [str(b.label) for b in view.query(".week-version").results(Button)] == [
            "V1",
            "V2",
            "V3",
        ]
        assert _text(view) == "linkedin 1"
        assert (_line(view), view.shape, view.choices.sky) == (
            "I was not missed.",
            "square",
            "night",
        )
        assert view.choices.angle == "hands-off"
        assert view.query_one("#week-by", Static).display
        assert _said(view, "#week-by") == page.BY_AGENT
        assert "12 is not in your figures" in _said(view, "#week-count")
        view.query(".week-version").last(Button).press()
        await settle_page(app)
        await _press(app, "#week-to-x")
        assert _text(view) == "x 3"
        await _press(app, "#week-voice-calm")
        assert not view.query_one("#week-by", Static).display

    _page(go)
    assert (out.opened, out.copied, out.pictures) == ([], [], [])


@pytest.fixture
def making(monkeypatch: pytest.MonkeyPatch) -> None:
    """A card of the page's week being made, its agent there: the spawn a stand-in."""
    monkeypatch.setattr(maker, "_start", lambda _message, _size: None)
    monkeypatch.setattr(page, "_agent_there", lambda: THEIRS)
    monkeypatch.setattr(maker, "TURNS_ON_FOR", 60.0)  # a slow machine is no old press
    monkeypatch.setattr(page, "OFF_STAYS_FOR", 0.0)  # nor is a test's next press a late one
    maker.start(week(), CardChoices(hours=True, names=True))
    from tests import test_share_maker as agent

    agent._there()  # its row in the fleet: a card is being made while it is there


def test_what_is_ticked_on_the_page_is_what_its_agent_opens(out: Out, making: None) -> None:
    """Both privacy ticks taken off after *Start*, with nothing else pressed."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        # A page opens with names off: the more private of it and what was kept wins.
        assert not view.query_one("#week-names", Checkbox).value
        view.query_one("#week-names", Checkbox).value = True  # their press turns it on again
        await settle_page(app)
        kept = maker.ticks_kept()
        assert kept is not None and kept.names
        view.query_one("#week-hours", Checkbox).value = False
        view.query_one("#week-names", Checkbox).value = False
        await settle_page(app)

    _page(go)
    kept = maker.ticks_kept()
    assert kept is not None and (kept.hours, kept.names) == (False, False)
    found, _ = maker._making()
    assert found.projects == ()

    async def again(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> tuple[bool, ...]:
        ticks = ("hours", "hours-too", "names")
        return tuple(view.query_one(f"#week-{tick}", Checkbox).value for tick in ticks)

    assert _page(again) == (False, False, False), "and the page opens as they left it"


def test_a_page_that_opens_with_a_tick_off_takes_it_off_for_the_agent(
    out: Out, making: None
) -> None:
    """Started with names on. A page opened since shows names off, as every page opens: with no
    press at all, what the agent opens names nothing either."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        assert not view.query_one("#week-names", Checkbox).value

    _page(go)
    kept = maker.ticks_kept()
    assert kept is not None and (kept.hours, kept.names) == (True, False)
    assert maker._making()[0].projects == ()
    from tests import test_share_maker as agent

    agent._there()
    maker.hand_in(agent._write_draft())
    agent._turn("post it on linkedin")
    maker.open_for_person("linkedin", 1, environ=agent.ENV)
    (png,) = out.pngs
    assert b"names=False" in png and b"atlas-api" not in png


def test_a_reload_of_the_same_period_takes_a_tick_another_window_took_off(
    out: Out, making: None
) -> None:
    """Not only a period read afresh: the same one read again shows what was kept since."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> bool:
        assert view.query_one("#week-hours", Checkbox).value
        maker.page_now(week(), CardChoices(hours=False))  # another window, meanwhile
        view.load_the_period()
        await settle_page(app)
        return view.query_one("#week-hours", Checkbox).value

    assert _page(go) is False


def test_what_is_kept_for_the_agent_is_the_page_as_it_is_when_it_is_kept(
    out: Out, making: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A keep runs after the presses that came before it: it keeps the page as it is then, not as
    it was when it was asked for, so the last one kept is the latest."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        held: list[Callable[[], None]] = []
        monkeypatch.setattr(view, "run_worker", lambda work, **_kw: held.append(work))
        view.query_one("#week-hours", Checkbox).value = False  # a press: asks for a keep
        await settle_page(app)
        assert held, "a keep was asked for"
        view.choices = replace(view.choices, hours=True)  # their next press, not kept yet
        for keep in held:
            keep()

    _page(go)
    kept = maker.ticks_kept()
    assert kept is not None and kept.hours is True, "as the page is, not as it was"


def test_the_place_pressed_on_the_page_is_the_one_they_last_chose(out: Out, making: None) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        assert maker.last_chosen() is None, "LinkedIn is only where the page starts"
        await _share(app, view)
        await _press(app, "#week-to-x")

    _page(go)
    assert maker.last_chosen() == "x"


def test_a_tick_taken_off_on_the_month_holds_for_the_weeks_agent(
    out: Out, making: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its card is of this week. Both ticks taken off with the page on This month: back on the
    week they stay off, and what the agent opens has neither."""
    from tests import test_share_maker as agent

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> tuple[bool, ...]:
        await _press(app, "#week-this-month")
        view.query_one("#week-hours", Checkbox).value = False
        view.query_one("#week-names", Checkbox).value = False
        await settle_page(app)
        await _press(app, "#week-this-week")
        ticks = ("hours", "hours-too", "names")
        return tuple(view.query_one(f"#week-{tick}", Checkbox).value for tick in ticks)

    shelf = Shelf({("week", 0): week(), ("month", 0): week(period="month")})
    assert _page(go, app=shelf) == (False, False, False), "nothing turns one back on"
    agent._there()
    maker.hand_in(agent._write_draft())
    agent._turn("post it on linkedin")
    maker.open_for_person("linkedin", 1, environ=agent.ENV)
    (png,) = out.pngs
    assert b"hours=False" in png and b"names=False" in png
    (link,) = out.opened
    assert "atlas-api" not in link and "harbor-web" not in link


def test_a_place_pressed_with_no_agent_there_is_chosen_for_nothing(out: Out) -> None:
    """A look at X's shape, with no card being made: no later card's place."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        await _share(app, view)
        await _press(app, "#week-to-x")

    _page(go)
    assert maker.last_chosen() is None


class TwoWindows(Shelf):
    """Two windows on one home: two pages, each with the ticks it was shown."""

    def compose(self) -> Any:
        yield YourWeekView(loader=self.load, id="first")
        yield YourWeekView(loader=self.load, id="second")


def test_a_stale_window_turns_on_no_tick_but_the_one_pressed(out: Out, making: None) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        first, second = (
            app.query_one("#first", YourWeekView),
            app.query_one("#second", YourWeekView),
        )
        second.query_one("#week-names", Checkbox).value = True  # their press, in the second
        await settle_page(app)
        first.query_one("#week-hours", Checkbox).value = False  # the first takes the hours off
        await settle_page(app)
        assert second.query_one("#week-hours", Checkbox).value, "the second still shows them"
        second.query_one("#week-mark", Checkbox).value = False  # and presses the mark alone
        await settle_page(app)

    _page(go, app=TwoWindows())
    kept = maker.ticks_kept()
    # The first opened with names off, as every page does: the more private of the two.
    assert kept is not None and (kept.hours, kept.names, kept.mark) == (False, False, False)
    found, _ = maker._making()
    assert found.projects == (), "no project came back with the mark"


def test_a_window_open_before_another_started_the_agent_still_keeps_its_ticks(
    out: Out, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This window opened on This week with names ticked, before the other pressed *Start*. With
    no period pressed since, it unticks both: they reach the agent all the same."""
    from tests import test_share_maker as agent

    monkeypatch.setattr(maker, "_start", lambda _message, _size: None)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        view.query_one("#week-names", Checkbox).value = True
        await settle_page(app)
        assert view.agent is None, "no agent yet"
        maker.start(week(), CardChoices(hours=True, names=True))  # the other window's Start
        agent._there()
        view.query_one("#week-hours", Checkbox).value = False
        view.query_one("#week-names", Checkbox).value = False
        await settle_page(app)
        assert view.agent is None, "this page has not looked again"

    _page(go)
    kept = maker.ticks_kept()
    assert kept is not None and (kept.hours, kept.names) == (False, False)
    assert maker._making()[0].projects == ()
    maker.hand_in(agent._write_draft())
    agent._turn("post it on linkedin")
    maker.open_for_person("linkedin", 1, environ=agent.ENV)
    (png,) = out.pngs
    assert b"hours=False" in png and b"names=False" in png
    (link,) = out.opened
    assert "atlas-api" not in link and "harbor-web" not in link


def test_a_place_is_chosen_for_an_agent_another_window_started(
    out: Out, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        assert view.agent is None
        monkeypatch.setattr(page, "_agent_there", lambda: THEIRS)  # started meanwhile
        await _share(app, view)
        await _press(app, "#week-to-x")

    _page(go)
    assert maker.last_chosen() == "x"


def test_every_window_learns_of_the_agent_from_the_apps_frame(
    out: Out, making: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MakerStarted reaches the window that pressed *Start* alone. The frame every window paints
    lists the agent: a page learns of it there, reads its ticks as kept, and its work is watched
    for; once it is gone, the page knows that too."""
    monkeypatch.setattr(page, "_agent_there", lambda: None)  # not there when the page first read
    ours = THEIRS.model_copy(update={"cwd": maker.project().root, "label": maker.LABEL})
    maker.page_now(week(), CardChoices(hours=False))  # another window took the hours off
    at_work = maker.at_work
    monkeypatch.setattr(maker, "at_work", lambda: None)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        assert view.agent is None and view.query_one("#week-hours", Checkbox).value
        monkeypatch.setattr(maker, "at_work", at_work)
        monkeypatch.setattr(page, "_agent_there", lambda: ours)
        asked = ShareAsk(app)
        asked.share_frame({"prj_yw": [FleetAgentStatus(agent=ours, state="working")]})
        await settle_page(app)
        assert view.agent == ours
        assert not view.query_one("#week-hours", Checkbox).value, "its ticks, as kept"
        assert view.query_one("#week-agent").display, "See your agent"
        assert asked._made_timer is not None, "what it hands in is watched for"
        asked.share_frame({"prj_yw": [FleetAgentStatus(agent=ours, state="exited")]})
        await settle_page(app)
        assert view.agent is None and view.query_one("#week-make").display

    _page(go)


def _listed(
    agent: FleetAgent, state: FleetAgentState = "working"
) -> dict[str, list[FleetAgentStatus]]:
    """One frame of the app's, listing ``agent`` as ``state``."""
    return {agent.project_id: [FleetAgentStatus(agent=agent, state=state)]}


@pytest.mark.parametrize(
    ("set_before", "shown"),
    [
        ({"names": False}, {"hours": True, "names": False, "mark": True}),
        ({}, {"hours": True, "names": False, "mark": True}),  # names off, as a page opens
        ({"hours": False}, {"hours": False, "names": False, "mark": True}),
        ({"names": True, "hours": False}, {"hours": False, "names": True, "mark": True}),
        ({"names": True, "mark": False}, {"hours": True, "names": True, "mark": False}),
    ],
    ids=[
        "names off by a press", "nothing pressed", "hours off by a press",
        "hours alone, names on in both", "the mark alone, names on in both",
    ],
)  # fmt: skip
def test_a_window_more_private_than_the_start_keeps_the_agent_to_it(
    out: Out,
    monkeypatch: pytest.MonkeyPatch,
    set_before: dict[str, bool],
    shown: dict[str, bool],
) -> None:
    """This window shows a tick off before any agent; another, still showing it on, presses
    *Start*. The frame tells this one of the agent: what reaches the agent is what it shows, for
    each tick, not only the names."""
    from tests import test_share_maker as agent

    monkeypatch.setattr(maker, "_start", lambda _message, _size: None)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        for tick, on in set_before.items():
            view.query_one(f"#week-{tick}", Checkbox).value = on
            await settle_page(app)
        maker.start(week(), CardChoices(hours=True, names=True, mark=True))  # the other's Start
        agent._there()
        theirs = maker.at_work()
        assert theirs is not None
        ShareAsk(app).share_frame(_listed(theirs))
        await settle_page(app)
        assert view.agent == theirs
        for tick, on in shown.items():
            assert view.query_one(f"#week-{tick}", Checkbox).value is on, tick

    _page(go)
    kept = maker.ticks_kept()
    assert kept is not None
    assert (kept.hours, kept.names, kept.mark) == (shown["hours"], shown["names"], shown["mark"])
    named = ("atlas-api", "harbor-web") if shown["names"] else ()
    assert maker._making()[0].projects == named
    maker.hand_in(agent._write_draft())
    agent._turn("post it on linkedin")
    maker.open_for_person("linkedin", 1, environ=agent.ENV)
    (png,) = out.pngs
    for tick, on in shown.items():
        assert f"{tick}={on}".encode() in png, tick
    (link,) = out.opened
    assert "atlas-api" not in link and "harbor-web" not in link


@pytest.fixture
def keep_soon(monkeypatch: pytest.MonkeyPatch) -> None:
    """A keep that cannot be written is tried again at once, not in a second."""
    monkeypatch.setattr(page, "KEEP_AGAIN", 0.05, raising=False)


async def _kept_off(app: Shelf, pilot: Pilot[None], tick: str = "names") -> bool:
    """Until what was kept for the agent has ``tick`` off, at most a bounded wait."""

    def off() -> bool:
        kept = maker.ticks_kept()
        return kept is not None and getattr(kept, tick) is False

    return await until(pilot, off, seconds=10)


def _go_ahead_names_nothing(out: Out) -> None:
    """Words that name a project are refused, and the picture names none."""
    from tests import test_share_maker as agent

    rows = [dict(row) for row in agent.DRAFT["versions"]]
    rows[0]["x"] = "14 pull requests merged in atlas-api."
    maker.hand_in(agent._write_draft(versions=rows))
    agent._turn("post it on x")
    with pytest.raises(maker.MakerError, match="names atlas-api, and Name my projects is off"):
        maker.open_for_person("x", 1, environ=agent.ENV)
    assert out.opened == []


def test_a_store_that_cannot_say_whether_the_agent_is_there_loses_no_press(
    out: Out, making: None, keep_soon: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store fails once as the press is kept (locked, unreadable): taken for the agent there,
    the press is kept all the same. A write with no agent is harmless; a lost untick is not."""
    looks = {"n": 0}
    real = maker.at_work

    def failing_once(store: Any = None) -> Any:
        looks["n"] += 1
        if looks["n"] == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(store)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        view.query_one("#week-names", Checkbox).value = True
        await settle_page(app)
        monkeypatch.setattr(maker, "at_work", failing_once)
        view.query_one("#week-names", Checkbox).value = False
        assert await _kept_off(app, pilot)

    _page(go)
    assert looks["n"] >= 1
    _go_ahead_names_nothing(out)


def test_a_store_held_past_its_wait_by_another_connection_loses_no_press(
    out: Out, making: None, keep_soon: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.core import paths as core_paths

    monkeypatch.setenv("AISQUARE_DB_BUSY_MS", "100")

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        view.query_one("#week-names", Checkbox).value = True
        await settle_page(app)
        other = sqlite3.connect(core_paths.db_path(), timeout=1)
        try:
            # The store is in WAL mode: only an exclusive locking mode keeps its readers out.
            other.execute("PRAGMA locking_mode=EXCLUSIVE")
            other.execute("BEGIN EXCLUSIVE")
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                maker.at_work()
            view.query_one("#week-names", Checkbox).value = False
            assert await _kept_off(app, pilot), "kept while the store is held"
        finally:
            other.rollback()
            other.close()

    _page(go)
    _go_ahead_names_nothing(out)


def test_making_lock_held_past_the_wait_by_another_process_loses_no_press(
    out: Out, making: None, keep_soon: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another window's process holds the lock past the wait: the keep is tried again, and lands
    once it is free. Nothing is said: nothing was lost."""
    from aisquare.core import paths as core_paths

    monkeypatch.setattr(maker, "KEEP_WAIT", 0.2)
    said: list[str] = []
    lock = core_paths.share_dir() / "making.lock"
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLD_THE_LOCK, str(lock), "1.0"],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "held"

        async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
            monkeypatch.setattr(app, "notify", lambda message, **_kw: said.append(str(message)))
            view.query_one("#week-names", Checkbox).value = True
            view.query_one("#week-names", Checkbox).value = False
            assert await _kept_off(app, pilot), "kept once the other let go"

        _page(go)
    finally:
        holder.wait(timeout=30)
    assert page.NOT_KEPT not in said
    _go_ahead_names_nothing(out)


def test_a_page_that_opens_more_private_while_the_lock_is_held_keeps_it_once_free(
    out: Out, making: None, keep_soon: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Started with names on; a page opens, with names off as every page does, while another
    window holds the lock. That keep had nothing pressed in it: tried again, it must not be taken
    for one already made."""
    from aisquare.core import paths as core_paths

    monkeypatch.setattr(maker, "KEEP_WAIT", 0.2)
    lock = core_paths.share_dir() / "making.lock"
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLD_THE_LOCK, str(lock), "1.0"],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "held"

        async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
            assert not view.query_one("#week-names", Checkbox).value
            assert await _kept_off(app, pilot), "kept once the other let go"

        _page(go)
    finally:
        holder.wait(timeout=30)
    _go_ahead_names_nothing(out)


HOLD_THE_LOCK = """
import sys, time
from pathlib import Path
from aisquare.core import locking
with locking.holding(Path(sys.argv[1]), wait_s=5):
    print("held", flush=True)
    time.sleep(float(sys.argv[2]))
"""
"""Another rlx window's process, writing ``making.json``: it holds the lock for a while."""


def test_a_keep_that_never_lands_is_said_and_tried_again_on_the_next_change(
    out: Out, making: None, keep_soon: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Past the last try the page says so, once, and counts nothing as kept: its next change
    keeps again."""
    from aisquare.core import locking as core_locking
    from aisquare.core import paths as core_paths

    monkeypatch.setattr(maker, "KEEP_WAIT", 0.02)
    said: list[str] = []

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        monkeypatch.setattr(app, "notify", lambda message, **_kw: said.append(str(message)))
        lock = core_paths.share_dir() / "making.lock"
        with core_locking.holding(lock, wait_s=1):
            view.query_one("#week-hours", Checkbox).value = False
            assert await until(pilot, lambda: page.NOT_KEPT in said, seconds=10)
        kept = maker.ticks_kept()
        assert kept is not None and kept.hours is True, "nothing landed while it was held"
        assert said.count(page.NOT_KEPT) == 1
        view.query_one("#week-names", Checkbox).value = True  # their next change
        assert await _kept_off(app, pilot, "hours"), "kept with it, now that it is free"

    _page(go)


class Keeps:
    """``maker.page_now`` as the page calls it: refused with ``error`` while ``refusing``, or for
    the next ``left`` calls; else the real one. ``log`` has each call's end, and what was said."""

    def __init__(self) -> None:
        self.real = maker.page_now
        self.error: Exception = TimeoutError("making.lock is held by another window")
        self.refusing = False
        self.left = 0
        self.log: list[str] = []
        self.pressed: list[str | None] = []
        """The tick each call was asked to keep a press of; ``None``: the page alone."""
        self.hold_at: int | None = None
        """With this many in ``log`` refused, the next call waits for :attr:`go_on`."""
        self.held, self.go_on = threading.Event(), threading.Event()

    def __call__(self, *args: Any, **kwargs: Any) -> CardChoices | None:
        if self.refused() == self.hold_at and not self.go_on.is_set():
            self.held.set()
            assert self.go_on.wait(timeout=30)
        self.pressed.append(kwargs.get("pressed"))
        if self.refusing or self.left > 0:
            self.left -= 1
            self.log.append("refused")
            raise self.error
        reads = self.real(*args, **kwargs)
        self.log.append("kept")
        return reads

    def refused(self) -> int:
        return self.log.count("refused")

    def said(self) -> list[str]:
        return [one for one in self.log if one not in ("refused", "kept")]


@pytest.fixture
def keeps(making: None, keep_soon: None, monkeypatch: pytest.MonkeyPatch) -> Keeps:
    stand_in = Keeps()
    monkeypatch.setattr(maker, "page_now", stand_in)
    return stand_in


def _hear(app: App[Any], keeps: Keeps, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app, "notify", lambda message, **_kw: keeps.log.append(str(message)))


def _tick(view: YourWeekView, tick: str, on: bool) -> None:
    view.query_one(f"#week-{tick}", Checkbox).value = on


NAMES_OFF = page.off_for_the_agent(["names"])


def _ticks_kept() -> dict[str, bool]:
    kept = maker.ticks_kept()
    assert kept is not None
    return {tick: getattr(kept, tick) for tick in maker.TICKS}


refused_by = pytest.mark.parametrize(
    "error",
    [
        TimeoutError("making.lock is held by another window"),
        PermissionError(13, "Permission denied"),
        OSError(28, "No space left on device"),
    ],
    ids=["another window's lock", "a folder that refuses", "a full disk"],
)


@refused_by
@pytest.mark.parametrize(
    ("before", "presses"),
    [
        ({"names": True}, [("names", False)]),
        ({}, [("mark", False)]),
        ({"names": True}, [("names", False), ("hours", False)]),
    ],
    ids=["names off", "the mark alone", "two off"],
)
def test_a_tick_taken_off_whose_keep_is_refused_is_tried_again_and_lands(
    out: Out,
    keeps: Keeps,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    before: dict[str, bool],
    presses: list[tuple[str, bool]],
) -> None:
    """Pressed while the write is refused, by another window's lock or by the disk: tried again as
    any change is, until the agent reads what the page shows."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        for tick, on in before.items():
            _tick(view, tick, on)
            await settle_page(app)
        keeps.error, keeps.refusing = error, True
        was = _ticks_kept()
        for tick, on in presses:
            _tick(view, tick, on)
        assert await until(pilot, lambda: keeps.refused() >= 3, seconds=10)
        assert _ticks_kept() == was, "nothing landed yet"
        keeps.refusing = False
        shown = {**was, **dict(presses)}
        assert await until(pilot, lambda: _ticks_kept() == shown, seconds=10), _ticks_kept()

    _page(go)
    assert keeps.said() == []


@refused_by
@pytest.mark.parametrize("together", [False, True], ids=["one by one", "in one write"])
@pytest.mark.parametrize(
    ("before", "presses"),
    [
        ({}, {"names": True}),
        ({"hours": False}, {"names": True, "hours": True}),
        ({}, {"names": True, "mark": False}),
    ],
    ids=["names on", "two on", "names on and the mark off"],
)
def test_a_tick_turned_on_whose_keep_is_refused_is_off_again_and_said(
    out: Out,
    keeps: Keeps,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    before: dict[str, bool],
    presses: dict[str, bool],
    together: bool,
) -> None:
    """Not tried again: a later press that took it off in another window, refused as well, would
    be on no record. The page shows what the agent has, says so once, and one press turns it on
    again. A tick taken off with it is still tried until it lands.

    ``together``: every press was made before the write that takes them began, as on a machine
    that starts a thread late; else the first one's was under way by the next."""
    ons = [tick for tick, on in presses.items() if on]

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        for tick, on in before.items():
            _tick(view, tick, on)
            await settle_page(app)
        was = _ticks_kept()
        keeps.log.clear()
        keeps.pressed.clear()
        keeps.error, keeps.refusing, keeps.hold_at = error, True, 0
        if together:
            view.query_one("#week-line", Input).value = "A line of mine"  # a write of no press
            assert await until(pilot, keeps.held.is_set, seconds=10)
        shown = dict(was)
        for tick, on in presses.items():
            shown[tick] = on
            _tick(view, tick, on)  # the page has each before the next: two boxes keep no order
            assert await until(
                pilot, lambda: {t: getattr(view.choices, t) for t in maker.TICKS} == shown
            )
            assert await until(pilot, keeps.held.is_set, seconds=10)
        keeps.go_on.set()  # every press is made by the time the first is refused
        assert await until(pilot, lambda: bool(keeps.said()), seconds=10)
        for tick in ons:
            assert not view.query_one(f"#week-{tick}", Checkbox).value, "off on the page too"
            assert not getattr(view.query_one(CardPreview).choices, tick), "and in its picture"
        assert _ticks_kept() == was
        keeps.refusing = False
        left = {
            **was,
            **dict.fromkeys(ons, False),
            **{t: on for t, on in presses.items() if not on},
        }
        assert await until(pilot, lambda: _ticks_kept() == left, seconds=10), _ticks_kept()
        await settle_page(app)
        # One try each; refused at the first of a write's, the write takes the others with it.
        assert [t for t in keeps.pressed if t in ons] == (ons[:1] if together else ons)
        for tick in ons:
            _tick(view, tick, True)  # their press again
            await settle_page(app)
        assert _ticks_kept() == {**left, **dict.fromkeys(ons, True)}

    _page(go)
    assert keeps.said() == [page.off_for_the_agent([t for t in maker.TICKS if t in ons])]


def test_a_second_press_has_tries_of_its_own(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two presses while the write is refused shared one count, and the page said that choices
    which then landed could not be passed."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        _tick(view, "names", True)
        await settle_page(app)
        keeps.refusing, keeps.hold_at = True, page.KEEP_TRIES - 2
        _tick(view, "names", False)
        assert await until(pilot, keeps.held.is_set, seconds=10)
        assert keeps.refused() == page.KEEP_TRIES - 2, "and the next waits"
        _tick(view, "hours", False)
        assert await until(pilot, lambda: not view.choices.hours, seconds=10)
        # Its own try, under way, and as many again as were left of the first press's.
        keeps.left, keeps.refusing = page.KEEP_TRIES - 2, False
        keeps.go_on.set()
        shown = {"hours": False, "names": False, "mark": True}
        assert await until(pilot, lambda: _ticks_kept() == shown, seconds=10)
        await settle_page(app)

    _page(go)
    assert keeps.said() == []


def test_nothing_is_said_of_a_tick_taken_off_and_put_back(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No try lands, but the agent reads what the page shows: there is nothing to say."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        _tick(view, "names", True)
        await settle_page(app)
        keeps.refusing = True
        _tick(view, "names", False)
        _tick(view, "names", True)
        assert await until(pilot, lambda: keeps.refused() >= page.KEEP_TRIES, seconds=10)
        await pilot.pause(page.KEEP_AGAIN * 4)  # past the last try
        await settle_page(app)
        assert _ticks_kept()["names"] and view.query_one("#week-names", Checkbox).value

    _page(go)
    assert keeps.said() == []


def test_a_choice_that_never_lands_is_said_once_after_its_last_try(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not a word at each failed try, and none after."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        keeps.log.clear()
        keeps.refusing = True
        _tick(view, "hours", False)
        assert await until(pilot, lambda: page.NOT_KEPT in keeps.log, seconds=10)
        await pilot.pause(page.KEEP_AGAIN * 4)
        await settle_page(app)

    _page(go)
    assert keeps.log == ["refused"] * page.KEEP_TRIES + [page.NOT_KEPT]


def test_the_next_change_after_the_warning_passes_everything_the_page_shows(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ "Change one again", it says: any one. What the page shows off goes with it."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        _tick(view, "names", True)
        await settle_page(app)
        keeps.refusing = True
        _tick(view, "names", False)
        assert await until(pilot, lambda: page.NOT_KEPT in keeps.log, seconds=10)
        assert _ticks_kept()["names"] is True
        keeps.refusing = False
        keeps.pressed.clear()
        _tick(view, "hours", False)
        shown = {"hours": False, "names": False, "mark": True}
        assert await until(pilot, lambda: _ticks_kept() == shown, seconds=10), _ticks_kept()
        await settle_page(app)

    _page(go)
    assert keeps.pressed == ["hours"], "the press given up is not carried"


def test_a_tick_given_up_is_passed_by_the_next_look_at_the_page(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Given up, the page counts nothing as kept: another shape alone, which is no choice of the
    agent's, has it kept again."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        keeps.refusing = True
        _tick(view, "hours", False)
        assert await until(pilot, lambda: page.NOT_KEPT in keeps.log, seconds=10)
        keeps.refusing = False
        await _press(app, "#week-shape-square")
        assert await _kept_off(app, pilot, "hours")

    _page(go)


@pytest.mark.parametrize(
    ("code", "seconds"),
    [(errno.EACCES, 2.0), (errno.EMFILE, 0.0)],
    ids=["unreadable for 2 s", "one read with no file handle left"],
)
def test_a_tick_taken_off_while_the_choices_cannot_be_read_lands_once_they_can(
    out: Out, making: None, monkeypatch: pytest.MonkeyPatch, code: int, seconds: float
) -> None:
    """With the real waits between tries. Read as a file with nothing in it, there was no card to
    keep the press for: the page showed names off, the agent had them on, and nobody was told."""
    real = Path.read_text
    failed: list[int] = []
    said: list[str] = []
    until_then = {"at": 0.0}

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        held = time.monotonic() < until_then["at"] or not failed
        if self == maker._kept_path() and until_then["at"] and held:
            failed.append(code)
            raise OSError(code, "cannot be read")
        return real(self, *args, **kwargs)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        monkeypatch.setattr(app, "notify", lambda message, **_kw: said.append(str(message)))
        _tick(view, "names", True)
        await settle_page(app)
        assert _ticks_kept()["names"] is True
        monkeypatch.setattr(Path, "read_text", read_text)
        until_then["at"] = time.monotonic() + seconds
        _tick(view, "names", False)
        assert await until(pilot, lambda: bool(failed), seconds=10)
        assert await until(pilot, lambda: _idle(view), seconds=15)
        assert time.monotonic() >= until_then["at"] and _ticks_kept()["names"] is False
        assert not view.query_one("#week-names", Checkbox).value

    _page(go)
    assert said == []
    _go_ahead_names_nothing(out)


def test_a_page_read_while_the_choices_cannot_be_shows_its_figures_and_follows_later(
    out: Out, making: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither the figures nor the page are lost with them: the next frame that can reads the
    ticks, as at any first meeting, with nothing said; and one that cannot changes nothing."""
    said: list[str] = []
    real = Path.read_text
    unreadable = {"now": True}
    maker.page_now(week(), CardChoices(hours=False), pressed="hours")

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if unreadable["now"] and self in (maker._kept_path(), maker.made_path()):
            raise OSError(errno.EMFILE, "cannot be read")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(App, "notify", lambda _app, message, **_kw: said.append(str(message)))
    monkeypatch.setattr(page, "KEEP_AGAIN", 60.0)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        hours = view.query_one("#week-hours", Checkbox)
        assert view.week is not None and view.query_one("#week-body").display
        assert hours.value, "its ticks are not read yet"
        view.look_again(THEIRS)
        view.made_came()
        await settle_page(app)
        assert hours.value
        unreadable["now"] = False
        view.look_again(THEIRS)
        await settle_page(app)
        assert not hours.value
        maker.page_now(week(), CardChoices(hours=False, mark=False), pressed="mark")
        view.look_again(THEIRS)
        await settle_page(app)

    _page(go)
    assert said == [page.off_for_the_agent(["mark"])]


def test_a_choice_nobody_can_tell_has_landed_is_said(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the agent reads cannot be held against the page: taken for a choice that is lost."""

    def unreadable(*_args: Any, **_kwargs: Any) -> bool:
        raise ValueError("unreadable")

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        keeps.log.clear()
        monkeypatch.setattr(maker, "page_kept", unreadable)
        keeps.refusing = True
        _tick(view, "hours", False)
        assert await until(pilot, lambda: page.NOT_KEPT in keeps.log, seconds=10)

    _page(go)
    assert keeps.said() == [page.NOT_KEPT]


def test_a_failure_no_wait_would_mend_is_said_at_once(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a busy lock and a disk that refuses are tried again: both may pass."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        keeps.log.clear()
        keeps.error, keeps.refusing = TypeError("a bug"), True
        _tick(view, "hours", False)
        assert await until(pilot, lambda: page.NOT_KEPT in keeps.log, seconds=10)
        await pilot.pause(page.KEEP_AGAIN * 4)
        await settle_page(app)

    _page(go)
    assert keeps.log == ["refused", page.NOT_KEPT]


def test_a_keep_still_to_be_tried_lands_though_the_page_moved_to_a_period_with_no_card(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Their agent's card is this week's whatever the page shows: last week has nothing in it, and
    the press made before they looked at it was dropped there without a word."""
    nothing = replace(week(), agent_hours=0.0, tasks_done=0, prs_merged=None, done=())
    assert nothing.empty

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        _tick(view, "names", True)
        await settle_page(app)
        keeps.refusing = True
        _tick(view, "names", False)
        assert await until(pilot, lambda: keeps.refused() >= 1, seconds=10)
        await _press(app, "#week-last-week")
        assert view.week is None, "no card there"
        keeps.refusing = False
        assert await _kept_off(app, pilot)

    _page(go, app=Shelf({("week", 0): week(), ("week", 1): nothing}))
    assert keeps.said() == []
    _go_ahead_names_nothing(out)


def _quit_with(
    keeps: Keeps, caplog: pytest.LogCaptureFixture, *ticks: tuple[str, bool]
) -> list[str]:
    """rlx closed while the keep of ``ticks`` waits to be tried again: what the log says."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _tick(view, "names", True)
        await settle_page(app)
        keeps.refusing = True
        for tick, on in ticks:
            _tick(view, tick, on)
        assert await until(pilot, lambda: view._keep_timer is not None, seconds=10)

    with caplog.at_level("WARNING", logger=page.__name__):
        _page(go)
    return [one.getMessage() for one in caplog.records if one.name == page.__name__]


def test_a_quit_before_a_keep_could_be_tried_again_is_said(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Their agent runs on after rlx closes, and opens with the choices before: the log, which at
    quit is the terminal they are back at, says so."""
    monkeypatch.setattr(page, "KEEP_AGAIN", 60.0)
    assert _quit_with(keeps, caplog, ("names", False)) == [page.NOT_KEPT_AT_QUIT]


def test_a_quit_with_nothing_owed_says_nothing(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(page, "KEEP_AGAIN", 60.0)
    assert _quit_with(keeps, caplog, ("names", False), ("names", True)) == []


@pytest.mark.parametrize("on", [False, True], ids=["names off", "names on"])
@pytest.mark.parametrize("end", ["refused", "lands", "lands too late"])
def test_a_quit_during_a_write_is_said_only_when_a_choice_is_lost(
    out: Out,
    making: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    end: str,
    on: bool,
) -> None:
    """The write is under way, waiting for another window, as rlx closes: its end is known only
    after the page has gone. Written, but too late to turn its tick on, it is lost as well."""
    lands = end == "lands" or (end == "lands too late" and not on)
    real, writing, closed = maker.page_now, threading.Event(), threading.Event()
    waited: list[bool] = []
    unmount = YourWeekView.on_unmount

    def unmounted(view: YourWeekView) -> None:
        unmount(view)
        closed.set()

    monkeypatch.setattr(YourWeekView, "on_unmount", unmounted)

    def held(*args: Any, **kwargs: Any) -> CardChoices | None:
        writing.set()
        waited.append(closed.wait(timeout=30))
        if end == "refused":
            raise TimeoutError("making.lock is held by another window")
        if end == "lands too late":
            monkeypatch.setattr(maker, "TURNS_ON_FOR", -1.0)  # no press is as young as that
        return real(*args, **kwargs)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _tick(view, "names", not on)
        await settle_page(app)
        monkeypatch.setattr(maker, "page_now", held)
        _tick(view, "names", on)
        assert await until(pilot, writing.is_set, seconds=10)

    with caplog.at_level("WARNING", logger=page.__name__):
        _page(go)
    assert waited == [True], "the write ended after the page had gone"
    said = [one.getMessage() for one in caplog.records if one.name == page.__name__]
    assert said == ([] if lands else [page.NOT_KEPT_AT_QUIT])
    assert _ticks_kept()["names"] is (on if lands else not on)


def test_a_tick_turned_on_and_lost_at_quit_is_said_though_a_later_press_lands(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Names on is refused as rlx closes, and the mark, pressed meanwhile, lands in the same
    breath: the names are lost all the same."""
    unmount = YourWeekView.on_unmount

    def unmounted(view: YourWeekView) -> None:
        unmount(view)
        keeps.left = 1
        keeps.go_on.set()

    monkeypatch.setattr(YourWeekView, "on_unmount", unmounted)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        keeps.log.clear()
        keeps.hold_at = 0
        _tick(view, "names", True)
        assert await until(pilot, keeps.held.is_set, seconds=10)
        _tick(view, "mark", False)
        assert await until(pilot, lambda: not view.choices.mark, seconds=10)

    with caplog.at_level("WARNING", logger=page.__name__):
        _page(go)
    assert keeps.log == ["refused", "kept"]
    assert _ticks_kept() == {"hours": True, "names": False, "mark": False}
    said = [one.getMessage() for one in caplog.records if one.name == page.__name__]
    assert said == [page.NOT_KEPT_AT_QUIT]


def test_a_tick_turned_on_and_off_again_as_rlx_closes_is_no_loss(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Names on is refused as rlx closes, and off, pressed meanwhile, lands: the agent has what
    the page showed last."""
    unmount = YourWeekView.on_unmount

    def unmounted(view: YourWeekView) -> None:
        unmount(view)
        keeps.left = 1
        keeps.go_on.set()

    monkeypatch.setattr(YourWeekView, "on_unmount", unmounted)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        keeps.log.clear()
        keeps.hold_at = 0
        _tick(view, "names", True)
        assert await until(pilot, keeps.held.is_set, seconds=10)
        _tick(view, "names", False)
        assert await until(pilot, lambda: not view.choices.names, seconds=10)

    with caplog.at_level("WARNING", logger=page.__name__):
        _page(go)
    assert keeps.log == ["refused", "kept"] and _ticks_kept()["names"] is False
    assert [one for one in caplog.records if one.name == page.__name__] == []


@pytest.mark.parametrize("young", [True, False], ids=["just now", "longer ago"])
@pytest.mark.parametrize("quits", [False, True], ids=["given up", "rlx closes"])
def test_a_tick_taken_off_and_lost_is_said_while_an_older_press_may_still_land(
    out: Out,
    keeps: Keeps,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    young: bool,
    quits: bool,
) -> None:
    """On, then off, both refused, and the agent reads it off as the page shows it. But no file
    says it was taken off, so another window's older press, its write still waiting, turns it on:
    the person is told, for as long as such a press lasts."""
    if not young:
        monkeypatch.setattr(maker, "TURNS_ON_FOR", -maker.KEEP_WAIT)
    if quits:
        monkeypatch.setattr(page, "KEEP_AGAIN", 60.0)
    else:
        keeps.error = ValueError("a bug")  # which no wait would mend

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        keeps.log.clear()
        keeps.refusing, keeps.hold_at = True, 0
        _tick(view, "names", True)
        assert await until(pilot, keeps.held.is_set, seconds=10)
        _tick(view, "names", False)
        assert await until(pilot, lambda: not view.choices.names, seconds=10)
        keeps.go_on.set()
        assert await until(pilot, lambda: not view._keeping, seconds=10)
        assert (view._keep_timer is not None) is quits

    with caplog.at_level("WARNING", logger=page.__name__):
        _page(go)
    logged = [one.getMessage() for one in caplog.records if one.name == page.__name__]
    assert _ticks_kept()["names"] is False
    assert logged == ([page.NOT_KEPT_AT_QUIT] if quits and young else [])
    assert keeps.said() == ([page.NOT_KEPT] if young and not quits else [])


def test_a_press_made_during_a_write_lands_though_rlx_closes_before_it_ends(
    out: Out,
    making: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    real, writing, closed = maker.page_now, threading.Event(), threading.Event()
    unmount = YourWeekView.on_unmount

    def unmounted(view: YourWeekView) -> None:
        unmount(view)
        closed.set()

    monkeypatch.setattr(YourWeekView, "on_unmount", unmounted)

    def held(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        writing.set()
        assert closed.wait(timeout=30)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        monkeypatch.setattr(maker, "page_now", held)
        _tick(view, "mark", False)
        assert await until(pilot, writing.is_set, seconds=10)
        _tick(view, "hours", False)
        assert await until(pilot, lambda: not view.choices.hours, seconds=10)
        assert _ticks_kept()["hours"], "not written yet"

    with caplog.at_level("WARNING", logger=page.__name__):
        _page(go)
    assert _ticks_kept() == {"hours": False, "names": False, "mark": False}
    assert [one for one in caplog.records if one.name == page.__name__] == []


@pytest.mark.parametrize(
    ("owed", "lost"),
    [(True, False), (False, True), (False, False)],
    ids=["a tick taken off", "a tick turned on", "nothing"],
)
def test_a_failure_that_reaches_the_page_as_it_goes_is_said_if_anything_is_owed(
    out: Out, caplog: pytest.LogCaptureFixture, owed: bool, lost: bool
) -> None:
    """Queued for the page just before it went: no timer of a page that has gone would try it."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> YourWeekView:
        return view

    view = _page(go)
    assert not view.is_attached
    with caplog.at_level("WARNING", logger=page.__name__):
        wanted = page.Wanted(week(), {"names": 1.0})
        view._not_kept(wanted, wanted.presses, None, lost, True, owed)
        view._kept(wanted, wanted.presses, None, lost)
    said = [one.getMessage() for one in caplog.records if one.name == page.__name__]
    assert said == [page.NOT_KEPT_AT_QUIT] * (int(owed or lost) + int(lost))


def test_a_press_made_while_another_is_written_is_written_after_it(
    out: Out, making: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One keep at a time: the one under way takes the press that came meanwhile with it."""
    real, writing, go_on = maker.page_now, threading.Event(), threading.Event()
    asked: list[str | None] = []

    def slow(*args: Any, **kwargs: Any) -> CardChoices | None:
        asked.append(kwargs["pressed"])
        reads = real(*args, **kwargs)
        writing.set()
        assert go_on.wait(timeout=30)
        return reads

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        monkeypatch.setattr(maker, "page_now", slow)
        _tick(view, "hours", False)
        assert await until(pilot, writing.is_set, seconds=10)
        _tick(view, "mark", False)
        _tick(view, "names", True)
        assert await until(pilot, lambda: view.choices.names, seconds=10)
        go_on.set()
        shown = {"hours": False, "names": True, "mark": False}
        assert await until(pilot, lambda: _ticks_kept() == shown, seconds=10), _ticks_kept()
        await settle_page(app)

    _page(go)
    assert asked == ["hours", "mark", "names"], "each press once: a landed one is not written again"


@pytest.mark.parametrize("lands", [True, False], ids=["as one lands", "as one fails"])
def test_a_press_made_just_as_a_write_ends_is_kept_too(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch, lands: bool
) -> None:
    """The write has looked for a later change and found none; the press comes before the page
    hears of its end. Neither the press is left waiting, nor the one that ended written again."""
    ended = "_kept" if lands else "_not_kept"
    real = getattr(YourWeekView, ended)
    came: list[bool] = []

    def just_then(view: YourWeekView, *args: Any) -> None:
        if not came:
            came.append(True)
            keeps.refusing = False
            view.choices = replace(view.choices, mark=False)
            view._keep_for_the_agent(pressed="mark")
        real(view, *args)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        monkeypatch.setattr(YourWeekView, ended, just_then)
        monkeypatch.setattr(page, "KEEP_AGAIN", 60.0)  # no later try brings it
        keeps.pressed.clear()
        keeps.error, keeps.refusing = TypeError("a bug"), not lands
        _tick(view, "names", True)
        assert await _kept_off(app, pilot, "mark")
        await settle_page(app)
        assert view.choices.names is _ticks_kept()["names"] is lands

    _page(go)
    assert keeps.pressed == ["names", "mark"]
    assert keeps.said() == ([] if lands else [NAMES_OFF])


@pytest.mark.parametrize("lands", [True, False], ids=["as one lands", "as one fails"])
def test_a_tick_turned_on_just_as_a_write_ends_stays_on(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch, lands: bool
) -> None:
    """The write that ended says what their agent reads, names off, from before this press: the
    page does not take that for the press's own answer, which is still to come."""
    ended = "_kept" if lands else "_not_kept"
    real = getattr(YourWeekView, ended)
    came: list[bool] = []

    def just_then(view: YourWeekView, *args: Any) -> None:
        if not came:
            came.append(True)
            keeps.refusing = False
            view._set_ticks({"names": True})
            view._keep_for_the_agent(pressed="names")
        real(view, *args)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        assert _ticks_kept()["names"] is False
        monkeypatch.setattr(YourWeekView, ended, just_then)
        keeps.refusing = not lands
        _tick(view, "mark", False)
        shown = {"hours": True, "names": True, "mark": False}
        assert await until(pilot, lambda: _ticks_kept() == shown, seconds=10), _ticks_kept()
        await settle_page(app)
        assert view.query_one("#week-names", Checkbox).value

    _page(go)
    assert keeps.said() == []


def test_a_tick_turned_on_and_refused_is_not_carried_by_a_press_made_meanwhile(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mark pressed while names on is being refused: it is kept at once, alone."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        _tick(view, "hours", False)
        await settle_page(app)
        keeps.log.clear()
        keeps.pressed.clear()
        keeps.refusing, keeps.hold_at = True, 0
        _tick(view, "names", True)
        assert await until(pilot, keeps.held.is_set, seconds=10)
        _tick(view, "mark", False)
        assert await until(pilot, lambda: not view.choices.mark, seconds=10)
        keeps.left, keeps.refusing = 1, False
        keeps.go_on.set()
        assert await _kept_off(app, pilot, "mark")
        await settle_page(app)
        assert _ticks_kept() == {"hours": False, "names": False, "mark": False}
        assert not view.query_one("#week-names", Checkbox).value

    _page(go)
    assert keeps.pressed == ["names", "mark"]
    assert keeps.said() == [NAMES_OFF]


def test_a_tick_turned_on_again_while_it_is_refused_is_a_press_of_its_own(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On, refused; off and on again before the page hears of it, and that lands: the page does
    not turn off what their agent has on, and there is nothing to say."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        keeps.log.clear()
        keeps.pressed.clear()
        keeps.hold_at = 0
        _tick(view, "names", True)
        assert await until(pilot, keeps.held.is_set, seconds=10)
        first = view._wanted
        _tick(view, "names", False)
        _tick(view, "names", True)
        assert await until(pilot, lambda: view.choices.names and view._wanted is not first)
        await pilot.pause()
        keeps.left = 1
        keeps.go_on.set()
        assert await until(pilot, lambda: "kept" in keeps.log, seconds=10)
        await settle_page(app)
        assert _ticks_kept()["names"] and view.query_one("#week-names", Checkbox).value

    _page(go)
    assert keeps.pressed == ["names", "names"]
    assert keeps.said() == []


def test_a_press_that_had_to_wait_does_not_undo_another_windows_later_one(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Names turned on here, the write waiting for another window's; then taken off there, and
    that lands first. This one comes last, and names stay off: the latest press wins, not the
    last write. The page shows it, and says so."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        keeps.log.clear()
        keeps.hold_at = 0  # the next call waits
        _tick(view, "names", True)
        assert await until(pilot, keeps.held.is_set, seconds=10)
        keeps.real(week(), CardChoices(names=False), pressed="names")  # the other window
        keeps.go_on.set()
        assert await until(pilot, lambda: "kept" in keeps.log, seconds=10)
        await settle_page(app)
        assert not view.query_one("#week-names", Checkbox).value

    _page(go)
    assert keeps.said() == [NAMES_OFF]
    assert _ticks_kept()["names"] is False
    _go_ahead_names_nothing(out)


def test_a_press_written_too_late_to_turn_its_tick_on_is_off_on_the_page_too(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wait for another window's write may be longer than a press lasts: written then, with no
    failure, as off."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        monkeypatch.setattr(maker, "TURNS_ON_FOR", -1.0)  # no press is as young as that
        _tick(view, "names", True)
        await settle_page(app)
        assert not view.query_one("#week-names", Checkbox).value
        assert not view.query_one(CardPreview).choices.names

    _page(go)
    assert _ticks_kept()["names"] is False
    assert "refused" not in keeps.log and keeps.said() == [NAMES_OFF]


@pytest.mark.parametrize("seen", [True, False], ids=["in sight", "shown again later"])
def test_a_tick_another_window_turns_off_goes_off_here_and_is_said_once(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch, seen: bool
) -> None:
    """Names on here, which lands. An older press that took them off in another window, tried
    again, lands after it and wins: the agent reads them off, so the page shows them off."""
    theirs = maker.at_work()
    assert theirs is not None
    monkeypatch.setattr(page, "_agent_there", lambda: theirs)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        asked = ShareAsk(app)
        asked.share_frame(_listed(theirs))  # it learns of the agent
        await settle_page(app)
        older = time.time()
        _tick(view, "names", True)
        await settle_page(app)
        assert _ticks_kept()["names"] is True
        asked.share_frame(_listed(theirs))
        await settle_page(app)
        assert view.query_one("#week-names", Checkbox).value, "as the agent has it"
        view.display = seen
        await settle_page(app)
        keeps.real(week(), CardChoices(names=False), pressed="names", at=older)
        for _ in range(3):
            asked.share_frame(_listed(theirs))
            await settle_page(app)
            assert view.query_one("#week-names", Checkbox).value is not seen
        view.display = True
        await settle_page(app)
        assert not view.query_one("#week-names", Checkbox).value
        assert not view.query_one(CardPreview).choices.names
        view.load_the_period()
        await settle_page(app)

    _page(go)
    assert keeps.said() == [NAMES_OFF]


def test_ticks_taken_when_a_page_first_meets_the_agent_are_not_said(
    out: Out, making: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page opens as they left it, in whichever window: that is no news. The page reads its
    period again when it is told of the agent; should that fail, or be slow, it takes the ticks
    at the next frame, and follows the agent from then on."""
    said: list[str] = []
    at_work, theirs = maker.at_work, maker.at_work()
    assert theirs is not None
    maker.page_now(week(), CardChoices(hours=False), pressed="hours")  # in another window
    monkeypatch.setattr(maker, "at_work", lambda: None)
    monkeypatch.setattr(page, "_agent_there", lambda: None)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        monkeypatch.setattr(app, "notify", lambda message, **_kw: said.append(str(message)))
        hours = view.query_one("#week-hours", Checkbox)
        assert hours.value, "no agent when it opened"
        monkeypatch.setattr(maker, "at_work", at_work)
        monkeypatch.setattr(page, "_agent_there", lambda: theirs)
        asked, read = ShareAsk(app), view.load_the_period
        monkeypatch.setattr(view, "load_the_period", lambda: None)  # its read never comes
        asked.share_frame(_listed(theirs))
        await settle_page(app)
        assert view.agent == theirs and hours.value, "its ticks are not read yet"
        asked.share_frame(_listed(theirs))
        await settle_page(app)
        assert not hours.value and not view.query_one(CardPreview).choices.hours
        assert said == []
        maker.page_now(week(), CardChoices(hours=False, mark=False), pressed="mark")
        asked.share_frame(_listed(theirs))
        await settle_page(app)
        assert said == [page.off_for_the_agent(["mark"])], "gone off since they met"
        read()
        await settle_page(app)

    _page(go)
    assert said == [page.off_for_the_agent(["mark"])]


def test_a_page_that_could_not_tell_who_is_there_is_told_by_the_next_frame(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store is locked as the page reads its period again: it knows of no agent then, though
    the app's frames list the same one as before."""
    theirs = maker.at_work()
    assert theirs is not None
    there: list[FleetAgent | None] = [theirs]
    monkeypatch.setattr(page, "_agent_there", lambda: there[0])

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        asked = ShareAsk(app)
        asked.share_frame(_listed(theirs))
        _tick(view, "names", True)
        await settle_page(app)
        there[0] = None
        view.load_the_period()
        await settle_page(app)
        assert view.agent is None and view.query_one("#week-names", Checkbox).value
        keeps.real(week(), CardChoices(names=False), pressed="names")  # in another window
        asked.share_frame(_listed(theirs))
        assert view.agent == theirs and view.query_one("#week-agent").display
        assert not view.query_one("#week-make").display
        assert str(view.query_one("#week-maker-says", Static).render()) == page.AT_WORK
        await settle_page(app)
        assert not view.query_one("#week-names", Checkbox).value
        assert not view.query_one(CardPreview).choices.names

    _page(go)
    assert _ticks_kept()["names"] is False


def test_the_window_that_started_the_agent_follows_it_too(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It has read nothing since: *Start* is how it met the agent."""
    theirs = maker.at_work()
    assert theirs is not None
    monkeypatch.setattr(page, "_agent_there", lambda: None)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        _tick(view, "names", True)
        await settle_page(app)
        view._maker_started(theirs)
        await settle_page(app)
        keeps.real(week(), CardChoices(names=False), pressed="names")  # in another window
        view.look_again(theirs)
        await settle_page(app)
        assert not view.query_one("#week-names", Checkbox).value

    _page(go)
    assert keeps.said() == [NAMES_OFF]


@pytest.mark.parametrize("by", ["a frame", "the page shown again"])
@pytest.mark.parametrize(
    ("after", "on"), [(0.1, False), (0.4, False), (1.1, True)], ids=["0.1 s", "0.4 s", "1.1 s"]
)
def test_a_press_made_as_the_page_turned_its_tick_off_leaves_it_off(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch, after: float, on: bool, by: str
) -> None:
    """Names off in another window; the person comes here to turn them off too, and they go off
    just before the click, which would have turned them on for the agent."""
    theirs = maker.at_work()
    assert theirs is not None
    monkeypatch.setattr(page, "_agent_there", lambda: theirs)
    monkeypatch.setattr(page, "OFF_STAYS_FOR", OFF_STAYS_FOR)
    now = {"at": 100.0}

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        names = view.query_one("#week-names", Checkbox)
        _tick(view, "names", True)
        await settle_page(app)
        clock = SimpleNamespace(time=time.time, monotonic=lambda: now["at"])
        monkeypatch.setattr(page, "time", clock)
        keeps.real(week(), CardChoices(names=False), pressed="names")  # in the other window
        if by == "a frame":
            view.look_again(theirs)
        else:
            view.load_the_period()
        await settle_page(app)
        assert not names.value
        keeps.pressed.clear()
        now["at"] += after
        names.toggle()
        await settle_page(app)
        assert names.value is on and view.query_one(CardPreview).choices.names is on

    _page(go)
    assert _ticks_kept()["names"] is on
    assert keeps.pressed == (["names"] if on else [])
    assert keeps.said() == [NAMES_OFF]


def test_a_look_older_than_a_press_turns_nothing_off(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Names read off, then turned on here, which lands; only then does the page hear what was
    read: it is of before the press."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        for presses in ((True,), (False, True)):  # or off and on again: as it was, but since
            before = view.choices
            for on in presses:
                _tick(view, "names", on)
                await settle_page(app)
            view._looked(THEIRS.id, before, CardChoices(names=False))
            assert view.query_one("#week-names", Checkbox).value

    _page(go)
    assert keeps.said() == [] and _ticks_kept()["names"] is True


def test_a_look_at_another_agent_than_the_pages_turns_nothing_off(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The look's agent ended before its answer came, and another may have been started since:
    what was read is of a card the page shows no longer."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        for theirs, agent in (("agt_gone", THEIRS), (THEIRS.id, None)):
            view.agent = agent
            met = view._met
            view._looked(theirs, view.choices, CardChoices(hours=False))
            assert view.query_one("#week-hours", Checkbox).value and view.choices.hours
            assert view._met == met

    _page(go)
    assert keeps.said() == []


@pytest.mark.parametrize("by", ["a frame", "the page shown again"])
@pytest.mark.parametrize("on", [False, True], ids=["names off", "names on"])
def test_a_tick_turned_off_puts_back_no_box_whose_press_is_still_on_its_way(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch, on: bool, by: str
) -> None:
    """A click changes its box at once, and the page hears of it a few milliseconds later. The
    mark goes off in between, for another window: the box of names was written back from before
    the click, and showed the reverse of what the agent had from then on."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        _hear(app, keeps, monkeypatch)
        names = view.query_one("#week-names", Checkbox)
        _tick(view, "names", not on)
        await settle_page(app)
        reads = replace(view.choices, mark=False)
        _tick(view, "names", on)
        assert view.choices.names is not on, "the page has not heard of it"
        if by == "a frame":
            view._follow(reads)
        else:
            view._take_ticks(reads, say=True)
        await settle_page(app)
        assert names.value is view.choices.names is on
        assert not view.query_one("#week-mark", Checkbox).value
        assert view.query_one(CardPreview).choices.names is on

    _page(go)
    assert _ticks_kept() == {"hours": True, "names": on, "mark": False}
    assert keeps.said() == [page.off_for_the_agent(["mark"])]


def test_what_is_said_of_ticks_that_are_off_names_them() -> None:
    assert NAMES_OFF == (
        "Name my projects is off for your agent, so it is off here too. Turn it on again if you "
        "want it on your card."
    )
    assert page.off_for_the_agent(["hours", "names", "mark"]).startswith(
        "Show when I worked, Name my projects and rlx's mark are off for your agent, so they are"
    )


def test_a_tick_taken_off_is_tried_for_longer_than_an_older_press_may_turn_it_on() -> None:
    """What makes a press that was given up final, though it is on no record: an older one, still
    waiting somewhere, turns nothing on by then."""
    assert maker.TURNS_ON_FOR < (page.KEEP_TRIES - 1) * page.KEEP_AGAIN


def _two_pages(app: App[Any]) -> tuple[YourWeekView, YourWeekView]:
    return app.query_one("#first", YourWeekView), app.query_one("#second", YourWeekView)


def _idle(*views: YourWeekView) -> bool:
    """No keep under way and no try to come: each change landed or was given up."""
    return not any(view._keeping or view._keep_timer for view in views)


def test_a_press_given_up_is_carried_by_no_later_change(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every write is refused past the last try: names on in one window; on, then off, in another,
    the latest press of all, which reached no file. Then the first window's mark alone, once
    writes land again: it took its old press with it, and the agent named the projects."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        a, b = _two_pages(app)
        keeps.refusing = True
        _tick(b, "names", True)
        assert await until(pilot, lambda: keeps.refused() >= 1, seconds=10)
        _tick(a, "names", True)
        _tick(a, "names", False)
        await pilot.pause()
        assert await until(pilot, lambda: _idle(a, b), seconds=10)
        assert _ticks_kept()["names"] is False
        keeps.refusing = False
        _tick(b, "mark", False)
        assert await _kept_off(app, pilot, "mark")
        await settle_page(app)
        assert _ticks_kept() == {"hours": True, "names": False, "mark": False}

    _page(go, app=TwoWindows())
    _go_ahead_names_nothing(out)


def test_a_tick_given_up_is_passed_on_though_the_page_followed_the_agent_since(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Names on everywhere; taken off in one window, refused past the last try. Writes land again,
    the other window takes the mark off, and the first follows that: names off there is still to
    reach the agent, and does, whatever is pressed on that page next."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        a, b = _two_pages(app)
        _hear(app, keeps, monkeypatch)
        for one in (a, b):
            _tick(one, "names", True)
            await settle_page(app)
        assert _ticks_kept()["names"] is True
        keeps.refusing = True
        _tick(a, "names", False)
        assert await until(pilot, lambda: page.NOT_KEPT in keeps.log and _idle(a), seconds=10)
        keeps.refusing = False
        _tick(b, "mark", False)
        assert await _kept_off(app, pilot, "mark")
        a.look_again(THEIRS)
        await settle_page(app)
        assert not a.query_one("#week-mark", Checkbox).value
        a.query_one("#week-shape-square", Button).press()
        await settle_page(app)
        assert not a.query_one("#week-names", Checkbox).value
        assert _ticks_kept() == {"hours": True, "names": False, "mark": False}

    _page(go, app=TwoWindows())
    assert keeps.said() == [page.NOT_KEPT, page.off_for_the_agent(["mark"])]
    _go_ahead_names_nothing(out)


def test_a_press_refused_lands_after_no_later_one_that_was_refused_too(
    out: Out, keeps: Keeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Names on in one window, refused, its next try still to come; on, then off, in another,
    given up with nothing to say, as the agent reads them off. Writes land again: so did the
    first window's press, and nothing on record said that a later one took them off."""

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        a, b = _two_pages(app)
        keeps.refusing = True
        monkeypatch.setattr(page, "KEEP_AGAIN", 2.0)  # the first's next try: after the other's last
        _tick(a, "names", True)
        assert await until(pilot, lambda: keeps.refused() >= 1 and not a._keeping, seconds=10)
        monkeypatch.setattr(page, "KEEP_AGAIN", 0.02)
        _tick(b, "names", True)
        _tick(b, "names", False)
        await pilot.pause()
        assert await until(pilot, lambda: _idle(b), seconds=10)
        keeps.refusing = False
        assert await until(pilot, lambda: _idle(a), seconds=10)
        assert _ticks_kept()["names"] is False

    _page(go, app=TwoWindows())
    _go_ahead_names_nothing(out)


def test_a_frame_that_misses_their_agent_changes_nothing(
    out: Out, making: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A frame whose read failed, or that reads it lost, then the same agent again: no second
    done toast, and the page never stops knowing it. Frames after the toast bring none either."""
    from tests import test_share_maker as agent

    said: list[str] = []
    theirs = maker.at_work()
    assert theirs is not None
    monkeypatch.setattr(page, "_agent_there", lambda: theirs)  # one agent, read the same each way

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        monkeypatch.setattr(app, "notify", lambda message, **_kw: said.append(str(message)))
        asked = ShareAsk(app)
        asked.share_frame(_listed(theirs))
        await settle_page(app)
        maker.hand_in(agent._write_draft())
        asked._look_for_made()
        await settle_page(app)
        assert said.count(share_ask.MADE_SAID) == 1
        for frame in ({}, _listed(theirs), _listed(theirs, "lost"), _listed(theirs), {}):
            asked.share_frame(frame)
            await settle_page(app)
            assert view.agent == theirs, frame
            asked._look_for_made()
            await settle_page(app)
        assert said.count(share_ask.MADE_SAID) == 1
        asked.share_frame({})  # a second frame in a row without it: it is gone
        await settle_page(app)
        assert view.agent is None

    _page(go)


def test_a_window_that_meets_the_agent_after_its_hand_in_says_nothing_of_it(
    out: Out, making: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A window opened, or told of the agent again, after it handed in: that is no news to toast.
    Once the toast has come, frames that list the agent start no watch again."""
    from tests import test_share_maker as agent

    said: list[str] = []
    theirs = maker.at_work()
    assert theirs is not None
    monkeypatch.setattr(page, "_agent_there", lambda: theirs)
    maker.hand_in(agent._write_draft())  # before this window has seen the agent

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        monkeypatch.setattr(app, "notify", lambda message, **_kw: said.append(str(message)))
        asked = ShareAsk(app)
        for frame in (_listed(theirs), _listed(theirs), {}, {}, _listed(theirs)):
            asked.share_frame(frame)
            await settle_page(app)
            asked._look_for_made()
            await settle_page(app)
        assert said.count(share_ask.MADE_SAID) == 0, "the same draft, seen anew"
        maker.hand_in(agent._write_draft(line="Drier."))
        asked._look_for_made()
        await settle_page(app)
        assert said.count(share_ask.MADE_SAID) == 1, "a new one is news"
        assert asked._made_timer is None, "the watch stops at the toast"
        for _ in range(3):
            asked.share_frame(_listed(theirs))
            await settle_page(app)
        assert asked._made_timer is None, "and the same agent's frames do not start it again"

    _page(go)


def test_a_hand_in_while_the_watch_runs_is_toasted_though_the_agent_was_missed(
    out: Out, making: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two frames miss the agent while its watch runs; it hands in; the next frame lists it again.
    That frame starts no new watch, which would take the new draft for one already seen."""
    from tests import test_share_maker as agent

    said: list[str] = []
    theirs = maker.at_work()
    assert theirs is not None
    monkeypatch.setattr(page, "_agent_there", lambda: theirs)

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        monkeypatch.setattr(app, "notify", lambda message, **_kw: said.append(str(message)))
        asked = ShareAsk(app)
        asked.share_frame(_listed(theirs))
        await settle_page(app)
        asked._look_for_made()
        await settle_page(app)
        assert asked._made_timer is not None and said == []
        for _ in range(2):  # two frames that do not list it
            asked.share_frame({})
            await settle_page(app)
        maker.hand_in(agent._write_draft())
        asked.share_frame(_listed(theirs))
        await settle_page(app)
        asked._look_for_made()
        await settle_page(app)
        assert said.count(share_ask.MADE_SAID) == 1

    _page(go)


def test_a_paused_row_with_an_end_on_record_is_not_theirs(out: Out, making: None) -> None:
    """A row with an end on record is no agent at work, whatever its state says: not theirs when
    first seen, and gone at once when it was."""
    ended = THEIRS.model_copy(
        update={"label": maker.LABEL, "cwd": maker.project().root, "ended_at": START}
    )
    theirs = ended.model_copy(update={"ended_at": None})

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        asked = ShareAsk(app)
        asked.share_frame(_listed(ended, "paused"))
        await settle_page(app)
        assert asked._theirs is None
        asked.share_frame(_listed(theirs))
        await settle_page(app)
        assert asked._theirs == theirs.id
        asked.share_frame(_listed(ended, "paused"))  # one frame: its end is on record
        await settle_page(app)
        assert asked._theirs is None

    _page(go)


@pytest.mark.parametrize(
    ("label", "where", "state"),
    [
        ("your-week", "elsewhere", "working"),
        ("coder-1", "its folder", "working"),
        ("your-week", "its folder", "lost"),
        ("your-week", "its folder", "exited"),
    ],
    ids=["its label elsewhere", "another label in its folder", "lost", "exited"],
)
def test_only_their_agent_in_its_own_folder_is_theirs(
    out: Out, tmp_path: Path, label: str, where: str, state: FleetAgentState
) -> None:
    folder = maker.project().root if where == "its folder" else tmp_path
    other = THEIRS.model_copy(update={"label": label, "cwd": folder})

    async def go(app: Shelf, pilot: Pilot[None], view: YourWeekView) -> None:
        asked = ShareAsk(app)
        asked.share_frame(_listed(other, state))
        await settle_page(app)
        assert view.agent is None and asked._made_timer is None

    _page(go)


def test_the_app_says_once_and_quietly_that_it_is_done(
    offer: Seams, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One toast, no bell, no push: and the look ends with it."""
    made: list[float | None] = [None]
    monkeypatch.setattr(share_ask, "MADE_EVERY", 0.02)
    monkeypatch.setattr(maker, "made_at", lambda: made[0])

    async def go(app: Host, pilot: Pilot[None]) -> list[str]:
        asker = ShareAsk(app)
        asker.watch_for_made()
        await settle_page(app)
        assert said(app) == []
        made[0] = 1.0
        assert await until(pilot, lambda: said(app) == [share_ask.MADE_SAID])
        assert asker._made_timer is None
        made[0] = 2.0
        await settle_page(app)
        return said(app)

    assert drive(go) == [share_ask.MADE_SAID]
    assert offer.rang == offer.pushed == []


# --- in the app -------------------------------------------------------------------------------


def test_settings_opens_the_page_and_the_card_opens_it_on_its_period(
    tmp_path: Path,
    script: Script,  # noqa: F811
    out: Out,
) -> None:
    seed(tmp_path, ("prj_a", "a", "able-ant"))

    async def go(app: FleetApp, pilot: Pilot[None]) -> None:
        app.post_message(YourWeekSelected())
        assert await until(pilot, lambda: bool(app.query(YourWeekView)))
        await settle_page(app)
        view = app.query_one(YourWeekView)
        assert (app.content.current, view.when) == (page.VIEW_ID, "this-week")
        app.post_message(YourWeekSelected("last-month"))
        assert await until(pilot, lambda: view.when == "last-month")
        await settle_page(app)

    _fleet(go, (140, 44))


def test_an_app_a_test_builds_offers_nothing() -> None:
    assert FleetApp(refresh_seconds=3600, doctor=lambda: [])._share is None
