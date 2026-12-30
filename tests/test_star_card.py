"""SC1: the star ask as its own card in the corner (``cli.ui.star_card``), the owner's sample A.

The card is a widget of its own, bottom right above the footer, over the main pane: never a
modal, never the keyboard by itself. Its colours are the theme's but the one gold, the bare star
at 3:1 or more on every theme rlx offers. Narrower screens get a narrower card, then ST1's toast.
Star's outcome is said in the card; Not now, Escape and the time running out rest the ask as
ST1's close did. The engine's own rules are ST1's tests (``tests/test_star_ask_ui.py``, which
drives them through this card).

Every ``gh`` call and page open goes to the stand-ins of ``tests/test_star_ask_ui.py``'s
``seams``; nothing asks GitHub or opens a browser.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any, TypeVar

import pytest
from rich.cells import cell_len
from rich.segment import Segment
from textual import events
from textual.app import App, ComposeResult
from textual.color import Color
from textual.geometry import Region
from textual.pilot import Pilot
from textual.screen import ModalScreen
from textual.theme import BUILTIN_THEMES
from textual.widgets import Input, Static

from aisquare.cli.ui import star_ask, star_card
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.star_card import (
    CARD_WIDTH,
    GOLD,
    NARROWEST,
    STAR_CONTRAST,
    StarCard,
    StarCorner,
    star_card_inks,
)
from aisquare.cli.ui.theme import RLX_THEME, TEXT_CONTRAST, contrast_ratio, register_themes
from aisquare.cli.ui.toasts import AskToast, CalmToast
from aisquare.services import star
from tests.test_star_ask_ui import (
    Host,
    Seams,
    _at,
    _row,
    _state,
    asks,
    ready,
    said,
    seams,  # noqa: F401
    shown_card,
    until,
)
from tests.test_ui_shell import Script, no_real_tmux, script, seed  # noqa: F401
from tests.ui_workers import laid_out, settle_page, settle_workers

T = TypeVar("T")


class Typist(Host):
    """ST1's host, its main pane a field the person types into, as into an agent's pane."""

    def __init__(self, *, focus_pane: bool = True, field: bool = True) -> None:
        super().__init__()
        register_themes(self)
        self.focus_pane = focus_pane
        self.field = field

    def compose(self) -> ComposeResult:
        yield Input(id="pane") if self.field else Static("a pane", id="pane")
        yield Static("the rest of the screen " * 80, id="rest")

    def on_mount(self) -> None:
        if self.focus_pane and self.field:
            self.query_one("#pane", Input).focus()
        else:
            self.screen.set_focus(None)


class Dialog(ModalScreen[None]):
    def compose(self) -> ComposeResult:
        yield Static("a dialog")


def drive(
    fn: Callable[[Typist, Pilot[None]], Awaitable[T]],
    *,
    size: tuple[int, int] = (120, 30),
    focus_pane: bool = True,
    field: bool = True,
) -> T:
    async def run() -> T:
        app = Typist(focus_pane=focus_pane, field=field)
        async with app.run_test(size=size, notifications=True) as pilot:
            await pilot.pause()
            return await fn(app, pilot)

    return asyncio.run(run())


def show(
    app: App[Any], trigger: star.Trigger = star.WIN, *, timeout: float = 30
) -> tuple[StarCard | None, list[str]]:
    """The card shown directly, its answers recorded."""
    got: list[str] = []
    card = star_card.show_card(
        app,
        trigger,
        pressed=lambda: got.append("pressed"),
        closed=lambda: got.append("closed"),
        timeout=timeout,
    )
    return card, got


SHORT_S = 0.3
"""The card's time in the tests of its running out, started once the card is on the screen."""


def time_runs_from_now(card: StarCard, seconds: float = SHORT_S) -> None:
    """``card``'s time started again, ``seconds`` from now.

    A card's time runs from its show, laid out or not. Shown with a time this short, it could
    run out before a loaded runner laid the card out: the card closed, and the test's wait for
    it to be placed failed ("the card was never laid out": CI runs 48278628223, 48549260824
    and 48889576402). So the card is shown with its full time, the test sees it placed, and
    its time is started again, short, from there: ``StarCard._restart_card_timer``, which its
    show and its outcome call too."""
    card._restart_card_timer(seconds)


async def placed(app: App[Any], pilot: Pilot[Any], card: StarCard) -> StarCard:
    def done() -> bool:
        return card.star_button.region.area > 0 and laid_out(app)

    assert await until(pilot, done), "the card was never laid out"
    return card


def cells(widget: Any) -> list[list[Segment]]:
    """Each row of ``widget`` as the screen composites it: one segment a cell."""
    region = widget.region
    full = widget.screen._compositor.render_full_update(simplify=True)
    rows = []
    for y in range(region.y, region.bottom):
        (strip,) = full.strips[y]
        row, x = [], 0
        for segment in strip:
            for each in segment.text:
                if region.x <= x < region.right:
                    row.append(Segment(each, segment.style))
                x += cell_len(each)
        rows.append(row)
    return rows


def plain(card: StarCard) -> str:
    return "\n".join("".join(s.text for s in line) for line in cells(card))


# --- the look -----------------------------------------------------------------------------------


def test_the_card_is_sample_a_row_by_row() -> None:
    """A hairline square border, ``// enjoying rlx?``, the gold star and the headline in bold,
    the ask in the muted ink under it, then the gold Star button and Not now; 58 wide."""

    async def go(app: Typist, pilot: Pilot[None]) -> tuple[str, int]:
        card, _ = show(app)
        assert card is not None
        await placed(app, pilot, card)
        return plain(card), card.region.width

    text, width = drive(go)
    rows = text.split("\n")
    assert width == CARD_WIDTH
    assert rows[0].startswith("┌") and rows[0].endswith("┐") and rows[-1].startswith("└")
    inner = [row[1:-1].strip() for row in rows[1:-1]]
    assert inner[1] == "// enjoying rlx?"
    assert inner[3] == "★  Your fleet just finished another task."
    assert " ".join(inner[4:6]) == star_card.WORDS
    assert re.fullmatch(r"★  Star on GitHub\s+Not now", inner[7])
    assert inner[0] == inner[2] == inner[6] == inner[8] == "", "padding and the blank rows"
    assert "✕" not in text, "Not now is the dismiss"


def test_the_inks_are_the_theme_s_and_the_one_gold() -> None:
    """Under rlx: the surface for the ground, the primary for ``//``, the gold fill with the
    theme's darkest ink on it, the star in the gold where it reads."""
    inks = star_card_inks(RLX_THEME)
    assert inks.ground == RLX_THEME.surface
    assert inks.eyebrow == RLX_THEME.primary
    assert inks.fill == GOLD == inks.star
    assert inks.on_fill == RLX_THEME.background
    assert inks.text == RLX_THEME.foreground


THEMES = sorted({*BUILTIN_THEMES, RLX_THEME.name})


@pytest.mark.parametrize("name", THEMES)
def test_the_bare_star_reads_at_three_to_one_on_every_theme_as_drawn(name: str) -> None:
    """The ★ as the card draws it, on the card's own ground, under every theme rlx offers; the
    Star button's text at 4.5:1 on the gold; the words at 4.5:1. A theme of the terminal's own
    ANSI colours draws the terminal's yellow, whose ratio no one can know."""

    async def go(app: Typist, pilot: Pilot[None]) -> tuple[Segment, Segment, Segment]:
        app.theme = name
        await pilot.pause()
        card, _ = show(app)
        assert card is not None
        await placed(app, pilot, card)
        mark = next(s for line in cells(card._mark) for s in line if s.text.strip())
        button = next(s for line in cells(card.star_button) for s in line if s.text == "S")
        words = next(s for line in cells(card._ask) for s in line if s.text.strip())
        return mark, button, words

    mark, button, words = drive(go)
    assert mark.text == "★" and mark.style is not None and button.style is not None
    theme = BUILTIN_THEMES.get(name, RLX_THEME)
    if theme.ansi:
        assert mark.style.color is not None and mark.style.color.number == 3, "the yellow"
        return
    assert words.style is not None
    ground = mark.style.bgcolor
    assert ground is not None and ground.triplet is not None
    assert ground.triplet.hex.upper() == star_card_inks(theme).ground.upper(), "the card's ground"

    def ratio(style: Any) -> float:
        return contrast_ratio(
            Color.from_rich_color(style.color), Color.from_rich_color(style.bgcolor)
        )

    assert ratio(mark.style) >= STAR_CONTRAST, f"★ at {ratio(mark.style):.2f}:1"
    assert Color.from_rich_color(button.style.bgcolor).hex == GOLD
    assert ratio(button.style) >= TEXT_CONTRAST
    assert ratio(words.style) >= TEXT_CONTRAST


def test_a_theme_switch_repaints_the_card_live() -> None:
    async def go(app: Typist, pilot: Pilot[None]) -> tuple[str, str]:
        app.theme = "textual-dark"
        await pilot.pause()
        card, _ = show(app)
        assert card is not None
        await placed(app, pilot, card)
        before = card.styles.background.hex
        app.theme = "textual-light"
        assert await until(pilot, lambda: card.styles.background.hex != before)
        return before, card.styles.background.hex

    dark, light = drive(go)
    assert dark == star_card_inks(BUILTIN_THEMES["textual-dark"]).ground
    assert light == star_card_inks(BUILTIN_THEMES["textual-light"]).ground


def test_no_key_and_no_command_in_its_words() -> None:
    """R13: the card names no key and no command."""
    shown = " ".join(
        [
            star_card.EYEBROW,
            star_card.WORDS,
            star_card.STAR_LABEL,
            star_card.NOT_NOW_LABEL,
            *star_card.HEADLINES.values(),
        ]
    )
    for word in ("press", "esc", "enter", "tab", "type", "rlx star", "`", "ctrl", "click here"):
        assert word not in shown.lower(), word
    for trigger, headline in star_card.HEADLINES.items():
        if trigger != star.DAYS:
            assert star.WORDS[trigger].startswith(headline), "ST1's own words for the moment"


# --- where it shows -----------------------------------------------------------------------------


def _fleet(
    fn: Callable[[FleetApp, Pilot[None]], Awaitable[T]], size: tuple[int, int], **kwargs: Any
) -> T:
    async def run() -> T:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [], **kwargs)
        async with app.run_test(size=size, notifications=True) as pilot:
            await settle_page(app)
            return await fn(app, pilot)

    return asyncio.run(run())


@pytest.mark.parametrize("size", [(140, 44), (80, 24)])
def test_in_fleetapp_bottom_right_above_the_footer_over_the_main_pane(
    tmp_path: Path,
    script: Script,  # noqa: F811
    size: tuple[int, int],
) -> None:
    """140x44 and 80x24: the card's right edge 2 cells in, its bottom 2 rows up (the footer and
    a blank row), inside the main pane; every row of it on screen, nothing of the app moved."""
    seed(tmp_path, ("prj_a", "a", "able-ant"))
    script["prj_a"] = [_row("waiting")]

    async def go(app: FleetApp, pilot: Pilot[None]) -> dict[str, Any]:
        content = app.query_one("#content")
        main_before = app.query_one("#main").region
        card, _ = show(app)
        assert card is not None
        await placed(app, pilot, card)
        footer = app.screen.query("ShellFooter").first()
        return {
            "card": card.region,
            "content": content.region,
            "footer": footer.region,
            "screen": app.screen.size,
            "main": (main_before, app.query_one("#main").region),
            "text": plain(card),
        }

    seen = _fleet(go, size)
    card, content, footer, screen = seen["card"], seen["content"], seen["footer"], seen["screen"]
    assert card.right == screen.width - star_card.RIGHT_GAP
    assert card.bottom == screen.height - star_card.BOTTOM_GAP
    assert card.bottom < footer.y, "above the footer"
    assert card.x > content.x, "over the main pane"
    expected = min(CARD_WIDTH, screen.width - content.x - star_card.LEFT_GAP - star_card.RIGHT_GAP)
    assert card.width == expected >= NARROWEST
    assert card.y >= star_card.TOP_ROOM
    assert seen["main"][0] == seen["main"][1], "the app's layout beneath never moves"
    words = " ".join(row[1:-1].strip() for row in seen["text"].split("\n"))
    assert star_card.WORDS in re.sub(r"\s+", " ", words), "the ask wraps inside the card, whole"
    assert "Star on GitHub" in seen["text"] and "Not now" in seen["text"]


@pytest.mark.parametrize(
    ("width", "card_width"), [(120, CARD_WIDTH), (52, 49), (43, NARROWEST), (42, None)]
)
def test_a_narrower_screen_narrows_the_card_then_gives_st1_s_toast(
    seams: Seams,  # noqa: F811
    width: int,
    card_width: int | None,
) -> None:
    """Narrower than 58 cells of room the card narrows and its words wrap; under
    :data:`NARROWEST` the engine shows ST1's toast as it was, and the outcome is a toast."""
    _state()

    async def go(app: Typist, pilot: Pilot[None]) -> tuple[int | None, bool, list[str]]:
        asker = await ready(app, pilot, seams)
        asker.consider(star.DAYS)
        assert await until(pilot, lambda: bool(asks(app)))
        shown = asks(app)[0]
        if isinstance(shown, StarCard):
            await placed(app, pilot, shown)
            text = plain(shown)
            flat = re.sub(r"\s+", " ", " ".join(r[1:-1] for r in text.split("\n")))
            assert star_card.WORDS in flat, "wrapped whole inside the card"
            return shown.region.width, False, []
        assert isinstance(shown, AskToast)
        shown.press_button()
        assert await until(pilot, lambda: star.STARRED_SAID in said(app))
        return None, True, said(app)

    got_width, toast, words = drive(go, size=(width, 30))
    assert got_width == card_width
    assert toast is (card_width is None)
    if toast:
        assert words == [star.STARRED_SAID]


def test_too_short_a_screen_gives_the_toast() -> None:
    async def go(app: Typist, pilot: Pilot[None]) -> StarCard | None:
        card, _ = show(app)
        return card

    assert drive(go, size=(120, 14)) is None
    assert drive(go, size=(120, 15)) is not None


def test_the_rows_beside_the_card_stay_the_app_s_to_click() -> None:
    """The card's place spans the screen's width, invisible: a click beside the card, in its
    rows, reaches the widget beneath."""

    async def go(app: Typist, pilot: Pilot[None]) -> tuple[Any, Any]:
        card, _ = show(app)
        assert card is not None
        await placed(app, pilot, card)
        beside = app.screen.get_widget_at(2, card.region.y + 1)[0]
        on = app.screen.get_widget_at(card.region.x + 4, card.region.y + 1)[0]
        return beside, on

    beside, on = drive(go)
    assert getattr(beside, "id", None) == "rest"
    assert card_of(on) is not None


def card_of(widget: Any) -> StarCard | None:
    return next((n for n in widget.ancestors_with_self if isinstance(n, StarCard)), None)


# --- the room changing while it shows (tester-star's F1, #9011) ---------------------------------


def fresh_width(app: App[Any]) -> int:
    """The width a card shown now would have, read as a fresh show reads it."""
    screen = app.screen
    return star_card.star_card_width(screen, star_card.star_card_main_pane(screen))


async def settled_width(app: App[Any], pilot: Pilot[Any], card: StarCard, width: int) -> bool:
    """Wait for the card to be laid out at ``width``: bounded, never a window."""

    def done() -> bool:
        return laid_out(app) and card.region.width == width

    return await until(pilot, done)


@pytest.mark.parametrize(
    ("size", "expected"), [((80, 24), 46), ((90, 30), None), ((74, 30), NARROWEST)]
)
def test_in_fleetapp_a_resize_while_it_shows_refits_it_as_a_fresh_show_would(
    tmp_path: Path,
    script: Script,  # noqa: F811
    size: tuple[int, int],
    expected: int | None,
) -> None:
    """F1: 140x44 with the card up, then the terminal resized: the card takes the width and the
    place a fresh show would (80x24: 46 wide, inside the main pane, not over the sidebar), and
    widened back it is 58 again. Its place is invisible and gets no ``Resize``: the screen's own
    layout is what it follows."""
    seed(tmp_path, ("prj_a", "a", "able-ant"))
    script["prj_a"] = [_row("waiting")]

    async def go(app: FleetApp, pilot: Pilot[None]) -> dict[str, Any]:
        card, got = show(app)
        assert card is not None
        await placed(app, pilot, card)
        assert card.region.width == CARD_WIDTH
        await pilot.resize_terminal(*size)
        want = fresh_width(app)
        assert await settled_width(app, pilot, card, want), (card.region, want)
        narrowed = {
            "card": card.region,
            "content": app.query_one("#content").region,
            "screen": app.screen.size,
            "want": want,
        }
        await pilot.resize_terminal(140, 44)
        assert await settled_width(app, pilot, card, CARD_WIDTH)
        return {**narrowed, "back": card.region, "got": got, "gone": card.gone}

    seen = _fleet(go, (140, 44))
    card, content, screen = seen["card"], seen["content"], seen["screen"]
    assert expected is None or seen["want"] == expected
    assert card.width == seen["want"] >= NARROWEST
    assert card.x > content.x, "over the main pane, never the sidebar"
    assert card.right == screen.width - star_card.RIGHT_GAP
    assert card.bottom == screen.height - star_card.BOTTOM_GAP
    back = seen["back"]
    assert back.width == CARD_WIDTH and back.right == 140 - star_card.RIGHT_GAP, "widened back"
    assert seen["got"] == [] and seen["gone"] is False, "a resize answers nothing"


@pytest.mark.parametrize("answered", ["unanswered", "outcome-shown"])
def test_in_fleetapp_a_resize_past_its_fit_hands_the_ask_to_st1_s_toast(
    tmp_path: Path,
    script: Script,  # noqa: F811
    answered: str,
) -> None:
    """F1: 140x44 with the card up, then 73x30, where a fresh show is ST1's toast: the card goes,
    and what it held carries over. Unanswered, ST1's ask toast (its words, its button, the
    card's answers); pressed there, the card's Star is called. Its outcome shown, that outcome
    as a toast. Nothing is answered by the resize itself.

    The notification is on the app's list at once, its toast mounted a moment later: late on
    a slow runner (CI run 47915417587, Windows), where a press aimed then found no toast and
    pressed nothing. So this waits for the toast itself, finds exactly one, and presses that."""
    seed(tmp_path, ("prj_a", "a", "able-ant"))
    script["prj_a"] = []  # at work, its pane would be on the Manager tab, and toast that it is gone
    toast_kind: type[CalmToast] = AskToast if answered == "unanswered" else CalmToast

    async def go(
        app: FleetApp, pilot: Pilot[None]
    ) -> tuple[list[str], list[str], list[type[CalmToast]], list[str]]:
        card, got = show(app)
        assert card is not None
        await placed(app, pilot, card)
        if answered == "outcome-shown":
            card.press_card_star()
            card.show_card_outcome(star.STARRED_SAID, 30.0)
        pressed_before = list(got)
        await pilot.resize_terminal(73, 30)
        assert not star_card.star_card_fits(
            app.screen, card.headline, star_card.star_card_main_pane(app.screen)
        )
        assert await until(pilot, lambda: card.gone and bool(app._notifications))
        before = got[len(pressed_before) :]
        toasts_now = [n.message for n in app._notifications]
        assert await until(pilot, lambda: bool(app.screen.query(toast_kind))), "no toast mounted"
        mounted = [type(toast) for toast in app.screen.query(CalmToast)]
        if answered == "unanswered":
            asking = list(app.screen.query(AskToast))
            assert len(asking) == 1, "exactly one ask toast to press"
            at = len(got)
            asking[0].press_button()
            assert await until(pilot, lambda: len(got) > at), "its button called nothing"
        return before, toasts_now, mounted, got

    before, shown, mounted, got = _fleet(go, (140, 44))
    assert before == [], "the resize answers nothing"
    assert not [w for w in shown if "Star on GitHub" in w]
    if answered == "unanswered":
        assert shown == [star.WORDS["win"]], "ST1's toast, its words"
        assert mounted == [AskToast], "ST1's ask toast, with its button"
        assert got == ["pressed"], "its button is the card's Star"
    else:
        assert shown == [star.STARRED_SAID], "the outcome carried over"
        assert mounted == [CalmToast], "a plain toast: an outcome asks nothing"
        assert got == ["pressed"], "pressed once, before the resize"


def test_in_fleetapp_a_sidebar_drag_while_it_shows_refits_it(
    tmp_path: Path,
    script: Script,  # noqa: F811
) -> None:
    """reviewer-star's minor: the sidebar dragged wider while the card shows: the main pane
    narrows and moves right, and the card follows it as a fresh show would; dragged back, the
    card is 58 again."""
    from tests.pane_harness import move, press, release

    seed(tmp_path, ("prj_a", "a", "able-ant"))
    script["prj_a"] = [_row("waiting")]

    async def go(app: FleetApp, pilot: Pilot[None]) -> tuple[Region, Region, int, Region]:
        card, _ = show(app)
        assert card is not None
        await placed(app, pilot, card)
        divider = app.query_one("#divider")
        start = divider.region.x

        async def drag_to(x: int) -> None:
            await press(pilot, divider, (0, 5))
            await move(pilot, app.screen, (x, divider.region.y + 5), button=1)
            await release(pilot, app.screen, (x, divider.region.y + 5))

        await drag_to(88)
        assert await until(pilot, lambda: laid_out(app) and divider.region.x > start + 20)
        want = fresh_width(app)
        assert want < CARD_WIDTH, "the drag left the card less room"
        assert await settled_width(app, pilot, card, want), (card.region, want)
        dragged = card.region
        content = app.query_one("#content").region
        await drag_to(start)
        assert await settled_width(app, pilot, card, CARD_WIDTH)
        return dragged, content, want, card.region

    dragged, content, want, back = _fleet(go, (140, 44))
    assert NARROWEST <= want < CARD_WIDTH
    assert dragged.width == want and dragged.x > content.x
    assert dragged.right == 140 - star_card.RIGHT_GAP
    assert back.width == CARD_WIDTH


def test_after_a_resize_the_rows_beside_the_card_still_reach_the_app(
    tmp_path: Path,
    script: Script,  # noqa: F811
) -> None:
    """tester-star's mutant MA (the card's place made visible) gave the card its Resize but took
    the clicks beside it. After 140x44 -> 80x24 the card narrowed, and the cells beside it on
    its rows, the main pane's and the sidebar's, are still theirs."""
    seed(tmp_path, ("prj_a", "a", "able-ant"))
    script["prj_a"] = [_row("waiting")]

    async def go(app: FleetApp, pilot: Pilot[None]) -> tuple[list[Any], Any]:
        card, _ = show(app)
        assert card is not None
        await placed(app, pilot, card)
        await pilot.resize_terminal(80, 24)
        assert await settled_width(app, pilot, card, fresh_width(app))
        content = app.query_one("#content")
        y = card.region.y + 1
        beside = [app.screen.get_widget_at(x, y)[0] for x in (2, content.region.x)]
        on = app.screen.get_widget_at(card.region.x + 4, y)[0]
        return beside, on

    beside, on = _fleet(go, (140, 44))
    for widget in beside:
        assert not isinstance(widget, StarCorner) and card_of(widget) is None, widget
    assert card_of(on) is not None


# --- the keyboard -------------------------------------------------------------------------------


def test_it_never_takes_the_keyboard_typing_goes_to_the_pane() -> None:
    """The person types into the pane as the card shows: every key, Enter too, reaches the pane;
    nothing is pressed."""

    async def go(app: Typist, pilot: Pilot[None]) -> tuple[str, Any, list[str], bool]:
        field = app.query_one("#pane", Input)
        card, got = show(app)
        assert card is not None
        await placed(app, pilot, card)
        await pilot.press(*"hi there", "enter", "space", "escape")
        await pilot.pause(0.1)
        return field.value, app.screen.focused, got, card.gone

    value, focused, got, gone = drive(go)
    assert value == "hi there "
    assert getattr(focused, "id", None) == "pane"
    assert got == [] and gone is False


def test_a_click_presses_and_leaves_the_keyboard_where_it_was() -> None:
    async def go(app: Typist, pilot: Pilot[None]) -> tuple[list[str], Any, str]:
        field = app.query_one("#pane", Input)
        card, got = show(app)
        assert card is not None
        await placed(app, pilot, card)
        assert await pilot.click(card.star_button)
        await pilot.press(*"ok")
        await pilot.pause(0.05)
        return got, app.screen.focused, field.value

    got, focused, value = drive(go)
    assert got == ["pressed"]
    assert getattr(focused, "id", None) == "pane" and value == "ok"


def test_a_press_dragged_off_a_button_presses_nothing_and_leaves_the_keyboard() -> None:
    """Down on the Star button, up on the screen beside the card: no press, and the focus never
    left the pane (a press alone takes no focus, ``FOCUS_ON_CLICK``)."""

    async def go(app: Typist, pilot: Pilot[None]) -> tuple[list[str], Any, Any]:
        card, got = show(app)
        assert card is not None
        await placed(app, pilot, card)
        region = card.star_button.region
        down = (region.x + 2, region.y)
        app.post_message(events.MouseDown(app.screen, **_at(*down)))
        await pilot.pause(0.05)
        during = app.screen.focused
        app.post_message(events.MouseMove(app.screen, **_at(2, down[1])))
        app.post_message(events.MouseUp(app.screen, **_at(2, down[1])))
        await pilot.pause(0.1)
        return got, during, app.screen.focused

    got, during, after = drive(go)
    assert got == []
    assert getattr(during, "id", None) == getattr(after, "id", None) == "pane"


@pytest.mark.parametrize("key", ["enter", "space"])
def test_tab_reaches_the_buttons_and_enter_or_space_presses(key: str) -> None:
    async def go(app: Typist, pilot: Pilot[None]) -> tuple[list[str], list[Any]]:
        card, got = show(app)
        assert card is not None
        await placed(app, pilot, card)
        stops = []
        await pilot.press("tab")
        await pilot.pause(0.05)
        stops.append(getattr(app.screen.focused, "id", None))
        await pilot.press(key)
        await pilot.pause(0.05)
        return got, stops

    got, stops = drive(go)
    assert stops == ["star-card-star"]
    assert got == ["pressed"]


def test_escape_with_the_focus_in_the_card_is_not_now_and_the_focus_goes_back() -> None:
    async def go(app: Typist, pilot: Pilot[None]) -> tuple[list[str], bool, Any]:
        card, got = show(app)
        assert card is not None
        await placed(app, pilot, card)
        await pilot.press("tab", "tab")
        await pilot.pause(0.05)
        assert getattr(app.screen.focused, "id", None) == "star-card-not-now"
        await pilot.press("escape")
        await pilot.pause(0.05)
        return got, card.gone, app.screen.focused

    got, gone, focused = drive(go)
    assert got == ["closed"] and gone
    assert getattr(focused, "id", None) == "pane", "back to the control it came from"


def test_a_screen_s_first_focus_never_lands_in_the_card() -> None:
    """No control on the screen but the card's, nothing focused, and a dialog opened and closed
    over it: the screen's own first focus (``AUTO_FOCUS``) found the Star button; it is handed
    on (to nothing), and Enter meanwhile presses nothing."""

    async def go(app: Typist, pilot: Pilot[None]) -> tuple[Any, list[str], bool]:
        assert app.screen.focused is None
        card, got = show(app)
        assert card is not None
        await placed(app, pilot, card)
        await app.push_screen(Dialog())
        await pilot.pause(0.05)
        app.pop_screen()
        await pilot.press("enter")
        await pilot.pause(0.1)
        return app.screen.focused, got, card.keys_ok

    focused, got, keys_ok = drive(go, field=False)
    assert focused is None
    assert got == [] and keys_ok is False


def test_the_focused_widget_going_never_hands_the_card_the_keyboard() -> None:
    """The focused pane is the first control and goes (an agent's pane closed): Textual's own
    fallback would wrap round onto the card's last button; it is handed on, and an Enter
    presses nothing."""

    async def go(app: Typist, pilot: Pilot[None]) -> tuple[Any, list[str]]:
        card, got = show(app)
        assert card is not None
        await placed(app, pilot, card)
        await app.query_one("#pane").remove()
        await pilot.press("enter")
        await pilot.pause(0.1)
        return app.screen.focused, got

    focused, got = drive(go)
    assert focused is None or card_of(focused) is None
    assert got == []


# --- the answers --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("outcome", "seconds"),
    [(star.STARRED_SAID, star_ask.OUTCOME_SECONDS), (star.ADDRESS_SAID, 20.0)],
    ids=["thanks", "address"],
)
def test_star_shows_the_outcome_in_place_for_its_time_then_goes(
    seams: Seams,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
    seconds: float,
) -> None:
    """Star: the buttons go at once; the engine's outcome (ST1's words) takes the headline's
    place, the ask's words gone; it stays its time (8 s, the address 20 s: scaled down here, as
    the engine passes them) and the card goes."""
    _state()
    if outcome == star.ADDRESS_SAID:
        seams.gh.put = (4, "To get started with GitHub CLI, please run:  gh auth login")
        monkeypatch.setattr(star, "_open_url", lambda _url: False)
    times: list[float] = []

    async def go(app: Typist, pilot: Pilot[None]) -> tuple[bool, str, bool]:
        asker = await ready(app, pilot, seams)
        real = asker.outcome_said

        def scaled(said_now: str, wait: float) -> object:
            times.append(wait)
            return real(said_now, 0.3)

        asker.outcome_said = scaled
        asker.consider(star.DAYS)
        card = await shown_card(app, pilot)
        assert await pilot.click(card.star_button)
        buttons_gone = not card._buttons.display
        assert await until(pilot, lambda: card.outcome is not None)
        await pilot.pause()
        text = plain(card)
        ask_hidden = not card._ask.display
        await pilot.hover("#rest", offset=(0, 0))  # the time stops under the pointer
        assert await until(pilot, lambda: card.gone and not asks(app))
        await settle_workers(app, group=star_ask.STAR_WORKER)
        return buttons_gone, text, ask_hidden

    buttons_gone, text, ask_hidden = drive(go)
    starred = star.load_state().starred
    assert buttons_gone and ask_hidden
    flat = re.sub(r"\s+", " ", " ".join(row[1:-1] for row in text.split("\n")))
    assert outcome in flat
    assert "Star on GitHub" not in text
    assert times == [seconds]
    assert starred is (outcome == star.STARRED_SAID)


@pytest.mark.parametrize("way", ["not-now", "escape", "time"])
def test_not_now_escape_and_the_time_rest_the_ask_eight_days(
    seams: Seams,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    way: str,
) -> None:
    monkeypatch.setattr(star, "ASK_SECONDS", 30.0)
    _state()

    async def go(app: Typist, pilot: Pilot[None]) -> list[str]:
        asker = await ready(app, pilot, seams)
        asker.consider(star.CALM)
        card = await shown_card(app, pilot)
        if way == "not-now":
            assert await pilot.click(card.not_now_button)
        elif way == "escape":
            await pilot.press("tab")
            await pilot.pause(0.05)
            await pilot.press("escape")
        else:
            assert card.timeout == star.ASK_SECONDS, "the engine gives the card the ask's time"
            await pilot.hover("#rest", offset=(0, 0))
            time_runs_from_now(card)  # once placed: then it runs out
        assert await until(pilot, lambda: card.gone and not asks(app))
        await settle_workers(app, group=star_ask.STAR_WORKER)
        return said(app)

    assert drive(go) == []
    state = star.load_state()
    assert state.snoozed_until == seams.clock.at + timedelta(days=8)
    assert state.starred is False and state.opened_page_at is None


def test_the_time_stops_while_the_pointer_is_over_the_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its time running out while the pointer is over it leaves it shown (and runs again,
    ``toasts.RESUME_AT_LEAST``); with the pointer off it, the time runs out and it goes. The
    test waits for the time to have run out under the pointer, not for a pause it guessed."""
    ran_out: list[bool] = []
    time_up = StarCard._card_time_up

    def timed_out(card: StarCard) -> None:
        ran_out.append(card.is_mouse_over)
        time_up(card)

    monkeypatch.setattr(StarCard, "_card_time_up", timed_out)

    async def go(app: Typist, pilot: Pilot[None]) -> tuple[bool, list[str]]:
        card, got = show(app)
        assert card is not None
        await placed(app, pilot, card)
        assert await pilot.hover(card, offset=(4, 1))
        time_runs_from_now(card)
        assert await until(pilot, lambda: bool(ran_out)), "its time never ran out"
        held = not card.gone
        await pilot.hover("#rest", offset=(0, 0))
        assert await until(pilot, lambda: card.gone, seconds=8.0)
        return held, got

    held, got = drive(go)
    assert ran_out[0] is True, "its time ran out with the pointer over it"
    assert held, "still shown under the pointer, past its time"
    assert got == ["closed"]


def test_still_never_shown_while_a_need_waits(seams: Seams) -> None:  # noqa: F811
    from types import SimpleNamespace

    _state()

    async def go(app: Typist, pilot: Pilot[None]) -> tuple[int, int]:
        asker = await ready(app, pilot, seams)
        app.snapshot = SimpleNamespace(agents={"prj_a": [_row("attention")]})
        asker.consider(star.CALM)
        await pilot.pause(0.3)
        waiting = len(app.screen.query(StarCorner))
        assert await until(pilot, lambda: not asker.looking)
        app.snapshot = SimpleNamespace(agents={"prj_a": [_row("waiting")]})
        asker.consider(star.CALM)
        assert await until(pilot, lambda: bool(asks(app)))
        return waiting, len(app.screen.query(StarCorner))

    assert drive(go) == (0, 1)
