"""The share card's offer and the highlight page in asq (SHR1): ``cli.ui.share_ask`` and
``cli.ui.views.highlight``.

The offer has the star card's manners (``tests/test_star_card.py`` holds those); what is its own is
here: when it shows, its three answers, and that it fits at 80x24. The page: what each choice does
to the card and the words, that an edit of yours is never written over, and what each button lets
out, each on its click alone. Every way out (a browser, the clipboard, GitHub, an agent) is a
stand-in, and every figure is made up (``tests/share_weeks.py``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any, TypeVar

import pytest
from textual.app import App
from textual.pilot import Pilot
from textual.widgets import Button, Checkbox, Collapsible, Input, Select, Static, TextArea

from aisquare.cli.ui import share_ask
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.share_ask import ShareAsk, ShareCard
from aisquare.cli.ui.sidebar import HighlightSelected
from aisquare.cli.ui.star_card import CardButton
from aisquare.cli.ui.views import highlight as page
from aisquare.cli.ui.views.highlight import CardPreview, HighlightView, WriteMineScreen
from aisquare.core.config import PowerSaverSettings, load_config
from aisquare.services import star
from aisquare.services.share import card, places, state, words, writer
from aisquare.services.share.card import CardChoices
from aisquare.services.share.highlight import Highlight, Period
from tests.share_weeks import week
from tests.test_star_ask_ui import (
    START,
    Host,
    Seams,
    _row,
    _state,
    drive,
    seams,  # noqa: F401
    until,
)
from tests.test_ui_shell import Script, no_real_tmux, script, seed  # noqa: F401
from tests.ui_workers import laid_out, settle_page

T = TypeVar("T")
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
        said = str(shown._headline.render())
        shown.card_not_now()
        assert await until(pilot, lambda: state.load_state().not_nows == 1)
        offer.clock.move(days=400)
        asker.share_frame({"prj_a": [_row("working")]})
        asker.share_frame({"prj_a": [_row("waiting")]})
        await settle_page(app)
        asker.person_is_here()
        return {"said": said, "again": _offers(app), "asked": state.load_state().asked}

    got = drive(go)
    assert got["said"] == FOUND.headline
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
            app.ui_shown = app.ui_shown.model_copy(update={"ask_to_share": False})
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


def test_see_my_card_opens_the_page_on_the_milestones_period(offer: Seams) -> None:
    opened: list[str | None] = []

    class Shell(Host):
        def on_highlight_selected(self, event: HighlightSelected) -> None:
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
        assert await until(pilot, lambda: app.ui_shown.ask_to_share is False)
        return str(shown._headline.render())

    assert _fleet(go, (140, 44)) == share_ask.NEVER_SAID
    assert load_config().ui.ask_to_share is False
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
        self.pictures: list[tuple[str, bytes]] = []
        self.saved: list[str] = []
        self.browser = True
        self.clipboard = True


@pytest.fixture
def out(monkeypatch: pytest.MonkeyPatch) -> Out:
    got = Out()

    def opener(url: str) -> bool:
        got.opened.append(url)
        return got.browser

    def copy(png: bytes, name: str) -> bool:
        got.pictures.append((name, png))
        return got.clipboard

    def save(png: bytes, name: str) -> Path:
        got.saved.append(name)
        return Path("Downloads") / name

    monkeypatch.setattr(places, "_open_url", opener)
    monkeypatch.setattr(places, "copy_picture", copy)
    monkeypatch.setattr(places, "save_picture", save)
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

    def load(self, period: Period, back: int, use_gh: bool) -> Highlight:
        self.asked.append((period, back, use_gh))
        found = self.weeks.get((period, back), week(agent_hours=0.0, tasks_done=0))
        return found if use_gh else replace(found, prs_merged=None)

    def compose(self) -> Any:
        yield HighlightView(loader=self.load, id="highlight")


def _page(
    fn: Callable[[Shelf, Pilot[None], HighlightView], Awaitable[T]],
    *,
    size: tuple[int, int] = (160, 60),
    app: Shelf | None = None,
) -> T:
    async def run() -> T:
        shelf = app if app is not None else Shelf()
        async with shelf.run_test(size=size, notifications=True) as pilot:
            await settle_page(shelf)
            return await fn(shelf, pilot, shelf.query_one(HighlightView))

    return asyncio.run(run())


async def _press(app: App[Any], selector: str) -> None:
    app.query_one(selector, Button).press()
    await settle_page(app)


def _text(view: HighlightView) -> str:
    return view.query_one("#highlight-post", TextArea).text


def _next(view: HighlightView) -> str:
    return str(view.query_one("#highlight-next", Static).render())


def test_opening_the_page_lets_nothing_out(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        assert app.asked == [("week", 0, False), ("week", 0, True)]
        assert view.week == week(), "the pull requests came with the second read"
        assert _text(view) == words.post(week())
        assert view.query_one("#highlight-names", Checkbox).value is False
        assert view.query_one("#highlight-answer", Input).value == ""

    _page(go)
    assert (out.opened, out.copied, out.pictures, out.saved) == ([], [], [], [])


def test_your_line_is_on_the_card_and_in_the_words_as_you_type(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        view.query_one("#highlight-answer", Input).value = "planted tomatoes"
        await settle_page(app)
        assert "I planted tomatoes." in _text(view)
        assert view.query_one(CardPreview).choices.answer == "planted tomatoes"
        await _press(app, "#highlight-chip-2")
        assert "I took a nap." in _text(view)

    _page(go)


def test_last_times_line_is_the_first_chip_and_never_filled_in(out: Out) -> None:
    """Week two opened on the line of week one, as if it were this week's."""
    state.shared("planted tomatoes")

    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        assert view.query_one("#highlight-answer", Input).value == ""
        assert "tomatoes" not in _text(view)
        chips = [str(button.label) for button in view.query(".highlight-chip").results(Button)]
        assert chips == ["planted tomatoes", *words.MEANWHILE[:3]]

    _page(go)


@pytest.mark.parametrize("size", [(49, 20), (69, 26), (129, 44)])
def test_the_hours_are_said_under_the_picture_while_they_show(
    out: Out, size: tuple[int, int]
) -> None:
    """It says the one private thing the picture shows: never cut, at any width."""

    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        line = view.query_one("#highlight-white", Static)
        assert await until(pilot, lambda: laid_out(app))
        assert str(line.render()) == page.WHITE_IS and line.display
        assert view.query_one("#highlight-left").content_region.contains_region(line.region)
        assert line.region.height == 1
        view.query_one("#highlight-hours", Checkbox).value = False
        await settle_page(app)
        assert not line.display

    _page(go, size=size)


def test_numbers_asks_what_helped_and_only_linkedins(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        line = view.query_one("#highlight-helped-line")
        assert not line.display
        await _press(app, "#highlight-voice-numbers")
        assert line.display
        view.query_one("#highlight-helped", Input).value = "smaller tasks"
        await settle_page(app)
        assert "What helped most: smaller tasks." in _text(view)
        await _press(app, "#highlight-to-instagram")
        assert not line.display
        assert view.voice == "playful", "a caption has no Numbers"
        assert not view.query_one("#highlight-voice-numbers").display

    _page(go)


@pytest.mark.parametrize("size", [(49, 20), (69, 26), (129, 44)])
def test_open_is_in_view_whatever_is_scrolled(out: Out, size: tuple[int, int]) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        scroll = view.query_one("#highlight-scroll")
        for at in (0, scroll.max_scroll_y):
            scroll.scroll_to(y=at, animate=False)
            assert await until(pilot, lambda: laid_out(app))
            for selector in ("#highlight-open", "#highlight-copy-picture"):
                region = view.query_one(selector).region
                assert region.area and app.screen.region.contains_region(region)

    _page(go, size=size)


def test_what_you_edited_is_never_written_over(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        view.query_one("#highlight-post", TextArea).load_text("my own words")
        await settle_page(app)
        view.query_one("#highlight-answer", Input).value = "made ramen"
        await settle_page(app)
        assert _text(view) == "my own words"
        await _press(app, "#highlight-voice-calm")
        assert _text(view) == words.post(week(), "linkedin", "calm", answer="made ramen")
        await _press(app, "#highlight-voice-playful")
        assert _text(view) == "my own words", "kept for the voice it was written in"

    _page(go)


def test_the_choices_reach_the_card(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        view.query_one("#highlight-names", Checkbox).value = True
        view.query_one("#highlight-hours", Checkbox).value = False
        view.query_one("#highlight-sky", Select).value = "dawn"
        view.query_one("#highlight-angle", Select).value = "tasks"
        await settle_page(app)
        await _press(app, "#highlight-shape-wide")
        preview = view.query_one(CardPreview)
        assert preview.shape == "wide"
        assert preview.choices == CardChoices(angle="tasks", sky="dawn", hours=False, names=True)
        assert "atlas-api" in _text(view)
        assert "light" not in _text(view)

    _page(go)


def test_open_linkedin_copies_the_words_and_opens_the_composer_with_them(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        view.query_one("#highlight-answer", Input).value = "made ramen"
        await settle_page(app)
        text = _text(view)
        await _press(app, "#highlight-open")
        assert out.copied == [text]
        assert out.opened == [places.composer_link("linkedin", text)]
        assert out.pictures == [], "the clipboard holds one thing: the words first"
        assert _next(view) == places.NETWORKS["linkedin"].next_step
        assert app.focused is view.query_one("#highlight-copy-picture")
        await _press(app, "#highlight-copy-picture")
        assert [name for name, _ in out.pictures] == ["rlx-2026-W50-portrait.png"]
        assert _next(view) == "Picture copied. Paste it into your post."

    _page(go)
    assert state.load_state().answer == "made ramen"


def test_open_x_puts_the_picture_on_the_clipboard_as_its_link_brings_the_words(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        await _press(app, "#highlight-to-x")
        await _press(app, "#highlight-open")
        assert [name for name, _ in out.pictures] == ["rlx-2026-W50-portrait.png"]
        assert out.copied == [], "the words would take the picture's place"
        assert out.opened == [places.composer_link("x", _text(view))]
        assert _next(view) == "Your words are in. Paste the picture, then post."

    _page(go)


def test_open_x_where_no_picture_can_be_copied_copies_the_words(out: Out) -> None:
    out.clipboard = False

    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        await _press(app, "#highlight-to-x")
        await _press(app, "#highlight-open")
        assert out.copied == [_text(view)]
        assert len(out.opened) == 1
        assert _next(view) == places.words_first("x")

    _page(go)


def test_where_nothing_can_be_opened_or_copied_the_page_says_what_is_left(out: Out) -> None:
    out.browser = out.clipboard = False

    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        await _press(app, "#highlight-to-x")
        await _press(app, "#highlight-open")
        assert _next(view).startswith("No browser can be opened from here. The words are copied")
        await _press(app, "#highlight-copy-picture")
        assert "Save picture keeps it as a file" in _next(view)

    _page(go)


def test_instagram_gets_the_words_copied_and_the_picture_saved(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        await _press(app, "#highlight-to-tiktok")
        assert view.shape == "story"
        open_button = view.query_one("#highlight-open", Button)
        assert str(open_button.label) == "Copy words, save picture"
        await _press(app, "#highlight-open")
        assert out.copied == [_text(view)]
        assert out.saved == ["rlx-2026-W50-story.png"]
        assert out.opened == []
        assert "from your phone" in _next(view)

    _page(go)


def test_too_long_for_x_cannot_be_opened_and_says_by_how_much(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        await _press(app, "#highlight-to-x")
        view.query_one("#highlight-post", TextArea).load_text("y" * 287)
        await settle_page(app)
        assert view.query_one("#highlight-open", Button).disabled
        assert str(view.query_one("#highlight-count", Static).render()) == "7 too many for X"

    _page(go)


def test_a_period_with_nothing_in_it_says_so_and_another_is_one_press_away(out: Out) -> None:
    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        await _press(app, "#highlight-last-week")
        assert str(view.query_one("#highlight-status", Static).render()) == page.EMPTY
        assert not view.query_one("#highlight-body").display
        await _press(app, "#highlight-this-week")
        assert view.query_one("#highlight-body").display

    _page(go)


def test_figures_that_cannot_be_read_say_why(out: Out) -> None:
    class Broken(Shelf):
        def load(self, period: Period, back: int, use_gh: bool) -> Highlight:
            raise OSError("the store is locked")

    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> str:
        return str(view.query_one("#highlight-status", Static).render())

    assert "the store is locked" in _page(go, app=Broken())


@pytest.mark.parametrize("size", [(49, 24), (69, 30), (129, 48)])
def test_every_button_is_whole_at_every_width(out: Out, size: tuple[int, int]) -> None:
    """The main pane of a terminal 80, 100 and 160 columns wide; the fold open."""

    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        view.query_one("#highlight-change", Collapsible).collapsed = False
        await settle_page(app)
        assert await until(pilot, lambda: laid_out(app))
        room = view.query_one("#highlight-scroll").scrollable_content_region
        for button in view.query(Button):
            if not button.region.area:
                continue
            label = str(button.label)
            assert button.region.x >= room.x and button.region.right <= room.right, label
            assert button.content_region.width >= len(label), label

    _page(go, size=size)


# --- Write mine -------------------------------------------------------------------------------

DRAFTS = [
    writer.Draft("moment", "The migration went out.", "Out.", "Out!", "made ramen"),
    writer.Draft("joke", "It was me.", "Me.", "Me!", "", ("12",)),
]


def test_write_mine_shows_what_is_given_then_its_drafts_join_the_voices(
    out: Out, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[writer.Answers] = []

    def write(_week: Highlight, answers: writer.Answers, **_kwargs: object) -> list[writer.Draft]:
        given.append(answers)
        return DRAFTS

    monkeypatch.setattr(writer, "write", write)
    monkeypatch.setattr(writer, "runs_on", lambda: "Claude Code on work")

    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        await _press(app, "#highlight-write")
        dialog = app.screen
        assert isinstance(dialog, WriteMineScreen)
        facts = dialog.facts_text().plain
        assert "Agent hours: 96" in facts and "atlas-api" not in facts
        assert "Claude Code on work writes it" in str(
            dialog.query_one("#write-note", Static).render()
        )
        assert given == [], "nothing runs before Write it"
        dialog.query_one("#write-proud", Input).value = "the migration"
        dialog.query_one("#write-go", Button).press()
        assert await until(pilot, lambda: app.screen is not dialog)
        await settle_page(app)
        assert view.voice == "draft-moment"
        assert _text(view) == "The migration went out."
        by = view.query_one("#highlight-by", Static)
        assert by.display and str(by.render()) == page.BY_AGENT
        assert view.query_one("#highlight-answer", Input).value == "made ramen"
        drafts = list(view.query(".highlight-draft").results(Button))
        assert [str(button.label) for button in drafts] == ["The moment", "The joke"]
        drafts[1].press()
        await settle_page(app)
        assert "Check: 12 is not in your figures" in str(
            view.query_one("#highlight-count", Static).render()
        )

    _page(go)
    assert given == [writer.Answers("the migration", "")]


def test_a_writer_that_fails_keeps_your_lines_and_says_why(
    out: Out, monkeypatch: pytest.MonkeyPatch
) -> None:
    def write(*_args: object, **_kwargs: object) -> list[writer.Draft]:
        raise writer.WriterFailed("'claude' is not on PATH")

    monkeypatch.setattr(writer, "write", write)
    monkeypatch.setattr(writer, "runs_on", lambda: "Claude Code")

    async def go(app: Shelf, pilot: Pilot[None], view: HighlightView) -> None:
        await _press(app, "#highlight-write")
        dialog = app.screen
        dialog.query_one("#write-proud", Input).value = "the migration"
        dialog.query_one("#write-go", Button).press()
        await settle_page(app)
        assert app.screen is dialog
        assert "not on PATH" in str(dialog.query_one("#write-note", Static).render())
        assert dialog.query_one("#write-proud", Input).value == "the migration"
        assert not dialog.query_one("#write-go", Button).disabled

    _page(go)


# --- in the app -------------------------------------------------------------------------------


def test_settings_opens_the_page_and_the_offer_opens_it_on_its_period(
    tmp_path: Path,
    script: Script,  # noqa: F811
    out: Out,
) -> None:
    seed(tmp_path, ("prj_a", "a", "able-ant"))

    async def go(app: FleetApp, pilot: Pilot[None]) -> None:
        app.post_message(HighlightSelected())
        assert await until(pilot, lambda: bool(app.query(HighlightView)))
        await settle_page(app)
        view = app.query_one(HighlightView)
        assert (app.content.current, view.when) == (page.VIEW_ID, "this-week")
        app.post_message(HighlightSelected("last-month"))
        assert await until(pilot, lambda: view.when == "last-month")
        await settle_page(app)

    _fleet(go, (140, 44))


def test_an_app_a_test_builds_offers_nothing() -> None:
    assert FleetApp(refresh_seconds=3600, doctor=lambda: [])._share is None
    assert star.StarState().starred is False
