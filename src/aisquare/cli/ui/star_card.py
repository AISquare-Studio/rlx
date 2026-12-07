"""The star ask as its own card (SC1): a small box in the bottom-right corner, above the footer,
over the main pane, with a gold star, one gold Star button and a quiet Not now.

The owner, on ST1's toast: "too plain ... its own thing ... a box which has text as you have and
in that box 2 options at the bottom, give star and dismiss ... the golden star ... so the user
is incentivised to click on it if they want to without reading". Of three samples the owner
picked A, this one:

- **Its own widget**, not a toast: :class:`StarCorner` docked to the screen's bottom on its own
  layer (so the app's layout beneath never moves), itself invisible (so it catches no click
  beside the card), holding :class:`StarCard`, the one visible thing.
- **Never the keyboard by itself**: no modal, no dimming, and nothing in it takes the focus on
  its own. A click presses a button and leaves the keyboard where it was
  (``FOCUS_ON_CLICK``); the buttons are reached by Tab like any other control. Focus that lands
  in the card any other way (Textual's own fallbacks when the focused widget goes, or a
  screen's first focus) is handed on at once, and a key there meanwhile presses nothing: an
  Enter typed at an agent never stars.
- **The look** (``SC1-mock_star.py``'s ``sample_a``): a hairline square border in the theme's
  line ink, the card's ground the theme's surface, ``// enjoying rlx?`` (the website's
  eyebrow), a gold ``★`` and the moment's headline in bold, the ask in the muted ink, then a
  filled gold ``★  Star on GitHub`` and ``Not now``. Every colour is the theme's, but the one
  gold (:data:`GOLD`); the bare star is darkened where a light theme needs it to read at
  :data:`STAR_CONTRAST`, and the Star button's text is the theme's darkest ink, read at
  :data:`TEXT_CONTRAST` on the gold.
- **Narrower screens**: :data:`CARD_WIDTH` cells, less where the main pane is narrower, never
  under :data:`NARROWEST`; below that, or too short a screen, the ask is ST1's toast as it was
  (:func:`star_card_fits`, ``cli.ui.star_ask``). The same while it shows: a terminal resized or a
  sidebar dragged re-fits the card as a fresh one would, or hands the ask to ST1's toast.
- **Answers**: Star calls :attr:`StarCard.pressed` and the card waits, then says the outcome in
  place (:meth:`StarCard.show_card_outcome`) for as long as it is given, and goes. Not now, Escape
  with the focus in the card, or the time running out (stopped while the pointer is over the
  card or the focus in it) call :attr:`StarCard.closed`. What those do is ST1's engine's
  (``cli.ui.star_ask``, ``services.star``), unchanged.

No key or command in its words (R13).
"""

from __future__ import annotations

import textwrap
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from textual import events
from textual.binding import Binding, BindingType
from textual.color import Color
from textual.containers import Container, Horizontal, Vertical
from textual.content import Content
from textual.message import Message
from textual.theme import Theme
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Static

from aisquare.cli.ui import toasts
from aisquare.cli.ui.theme import (
    GUIDE_PREFIX,
    TEXT_CONTRAST,
    contrast_ratio,
    guide_colours,
    readable,
)
from aisquare.cli.ui.toasts import RESUME_AT_LEAST
from aisquare.services import star

if TYPE_CHECKING:
    from textual.app import App, ComposeResult
    from textual.screen import Screen

GOLD = "#FFC53D"
"""The one gold: the Star button's fill, and the bare star's colour where it reads."""

STAR_CONTRAST = 3.0
"""The least the bare ``★`` reads at on the card's ground, on every theme: a mark, not text.
The eyebrow's ``//`` too."""

CARD_WIDTH = 58
"""The card's width, borders in, where the main pane has the room."""

NARROWEST = 40
"""The narrowest card: below it, the ask is ST1's toast."""

RIGHT_GAP = 2
"""Cells between the card and the screen's right edge."""

BOTTOM_GAP = 2
"""Rows between the card and the screen's bottom: the footer and one blank row."""

LEFT_GAP = 1
"""Cells kept clear between the main pane's left edge and the card."""

TOP_ROOM = 2
"""Rows kept clear above the card: the tabs' row at least. A shorter screen gets the toast."""

INDENT = 3
"""The headline's and the words' indent under the star: ``★`` and two spaces."""

FIXED_ROWS = 8
"""The card's rows besides its headline and its words: the borders, the padding, the eyebrow,
the blank rows under it and over the buttons, and the buttons' row."""

OUTCOME_WAIT_AT_MOST = 60.0
"""How long after Star the card waits for the outcome before it goes anyway."""

EYEBROW = "enjoying rlx?"
"""After the primary ink's ``//``: the website's eyebrow."""

WORDS = (
    "If rlx saves you time, a star on GitHub helps other developers find it. It takes one click."
)
"""The ask, under the headline, in the muted ink."""

STAR_LABEL = "★  Star on GitHub"
"""The filled gold button."""

NOT_NOW_LABEL = "Not now"
"""The quiet button: rests the ask, as ST1's close did."""

HEADLINES: dict[star.Trigger, str] = {
    star.WIN: "Your fleet just finished another task.",
    star.UPDATED: "rlx just got an update.",
    star.CALM: "All quiet: your agents are done for now.",
    star.DAYS: "Your fifth day with rlx.",
}
"""Each good moment's headline, beside the gold star: ST1's own first words for the moment
(``star.WORDS``); the 5th day's, whose words were the ask alone, says the day."""


@dataclass(frozen=True)
class CardInks:
    """The card's colours under one theme (:func:`star_card_inks`)."""

    ground: str
    """The card's ground: the theme's surface."""
    line: str
    """The hairline border: the theme's line ink on the surface."""
    eyebrow: str
    """``//``: the theme's primary, a mark like the star (:data:`STAR_CONTRAST`)."""
    text: str
    """The eyebrow's words and the headline: the theme's text colour."""
    muted: str
    """The ask's words and Not now: the theme's muted ink."""
    star: str
    """The bare ``★``: the gold, darkened only where it would read under :data:`STAR_CONTRAST`."""
    fill: str
    """The Star button's fill: :data:`GOLD`."""
    fill_hover: str
    """The Star button's fill under the pointer: the gold, a little lighter."""
    on_fill: str
    """The Star button's text: the theme's darkest ink, at :data:`TEXT_CONTRAST` on the gold."""


def star_card_inks(theme: Theme) -> CardInks:
    """The card's colours under ``theme``. A theme of the terminal's own ANSI colours, whose ratios
    no one can know, takes the terminal's own: its default ground, its dim grey for the line and
    the muted words (as the guide line and the Board's muted ink are there), its yellow for the
    bare star; the gold button stays the gold, its text black."""
    colours = theme.to_color_system().generate()
    gold = Color.parse(GOLD)
    hover = gold.blend(Color(255, 255, 255), 0.25)
    if theme.ansi or Color.parse(colours["foreground"]).ansi is not None:
        dark = Color(0, 0, 0)
        return CardInks(
            ground=colours["background"],
            line="ansi_bright_black",
            eyebrow=colours["primary"],
            text=colours["foreground"],
            muted="ansi_bright_black",
            star="ansi_yellow",
            fill=GOLD,
            fill_hover=hover.hex,
            on_fill=dark.hex,
        )
    ground = Color.parse(colours["surface"])
    foreground = Color.parse(colours["foreground"])
    background = Color.parse(colours["background"])
    darkest = min((foreground, background), key=lambda ink: ink.brightness)
    return CardInks(
        ground=ground.hex,
        line=guide_colours(theme)[f"{GUIDE_PREFIX}surface"],
        eyebrow=_card_ink_reads(Color.parse(colours["primary"]), ground, STAR_CONTRAST).hex,
        text=_card_ink_reads(foreground, ground, TEXT_CONTRAST).hex,
        muted=_card_ink_reads(ground.blend(foreground, 0.6), ground, TEXT_CONTRAST).hex,
        star=_card_ink_reads(gold, ground, STAR_CONTRAST).hex,
        fill=gold.hex,
        fill_hover=hover.hex,
        on_fill=_card_ink_reads(darkest, hover, TEXT_CONTRAST, also=gold).hex,
    )


def _card_ink_reads(ink: Color, ground: Color, floor: float, *, also: Color | None = None) -> Color:
    """``ink`` made :func:`theme.readable` at ``floor`` on ``ground`` (and on ``also``): the card
    is never on the faded side, so no faded floor."""
    grounds = (ground,) if also is None else (ground, also)
    return readable(ink, *grounds, floor=floor, faded_floor=1.0)


def star_card_star_reads(theme: Theme) -> float:
    """The bare star's contrast on the card's ground under ``theme``; ``inf`` for a theme of the
    terminal's own colours, whose ratio no one can know."""
    inks = star_card_inks(theme)
    if inks.star.startswith("ansi"):
        return float("inf")
    return contrast_ratio(Color.parse(inks.star), Color.parse(inks.ground))


# --- where it fits --------------------------------------------------------------------------


def _card_text_rows(text: str, width: int) -> int:
    return max(1, len(textwrap.wrap(text, max(width, 1))))


def star_card_rows(width: int, headline: str) -> int:
    """How many rows the card takes at ``width`` cells, its headline ``headline``."""
    column = width - 2 - 4 - INDENT  # borders, padding, the star's indent
    return FIXED_ROWS + _card_text_rows(headline, column) + _card_text_rows(WORDS, column)


def star_card_main_pane(screen: Screen[Any]) -> Widget | None:
    """The main pane the card sits over: the app's ``#content``; ``None`` in an app without one
    (the screen is then the card's room)."""
    return next(iter(screen.query("#content")), None)


def star_card_width(screen: Screen[Any], main: Widget | None = None) -> int:
    """The card's width on ``screen`` now: :data:`CARD_WIDTH`, narrower where the main pane
    (``main``, else the screen) has less room; possibly under :data:`NARROWEST`."""
    left = 0
    if main is not None and main.display and main.region.width > 0:
        left = main.region.x
    return min(CARD_WIDTH, screen.size.width - left - LEFT_GAP - RIGHT_GAP)


def star_card_fits(screen: Screen[Any], headline: str, main: Widget | None = None) -> bool:
    """Whether the card fits on ``screen``: :data:`NARROWEST` cells at least, and its rows with
    :data:`TOP_ROOM` above and :data:`BOTTOM_GAP` below. Else the ask is ST1's toast."""
    width = star_card_width(screen, main)
    if width < NARROWEST:
        return False
    return star_card_rows(width, headline) + TOP_ROOM + BOTTOM_GAP <= screen.size.height


def show_card(
    app: App[Any],
    trigger: star.Trigger,
    *,
    pressed: Callable[[], object],
    closed: Callable[[], object],
    timeout: float,
) -> StarCard | None:
    """Show the ask for ``trigger`` as the card on ``app``'s screen; ``None``, and nothing shown,
    when it does not fit there (:func:`star_card_fits`). Star calls ``pressed``; Not now, Escape, or
    ``timeout`` seconds unanswered call ``closed``. Should the screen or the main pane narrow
    under it, the card narrows as a fresh one would, or gives way to ST1's toast
    (:meth:`StarCard._refit_star_card`). On the UI thread only."""
    headline = HEADLINES[trigger]
    screen = app.screen
    main = star_card_main_pane(screen)
    if not star_card_fits(screen, headline, main):
        return None
    card = StarCard(
        headline, words=star.WORDS[trigger], pressed=pressed, closed=closed, timeout=timeout
    )
    card.card_width = star_card_width(screen, main)
    card.styles.width = card.card_width
    card.main_pane = main
    screen.mount(StarCorner(card))
    return card


# --- the widgets ----------------------------------------------------------------------------


class CardButton(Static):
    """One of the card's two buttons: a click presses it and leaves the keyboard where it was;
    Tab reaches it like any other control, and Enter or Space there presses it, once the card
    knows the focus came by Tab (:attr:`StarCard.keys_ok`)."""

    FOCUS_ON_CLICK = False
    can_focus = True

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("enter,space", "press_card_button", "Press", show=False),
    ]

    DEFAULT_CSS = """
    CardButton { width: auto; height: 1; }
    CardButton.-star { padding: 0 2; text-style: bold; }
    CardButton.-not-now { margin-left: 4; }
    CardButton:focus { text-style: bold reverse; }
    """

    class Pressed(Message):
        """A press of a card button."""

        def __init__(self, button: CardButton) -> None:
            super().__init__()
            self.button = button

    def __init__(self, label: str, *, id: str, classes: str) -> None:
        super().__init__(label, id=id, classes=classes, markup=False)
        self.hover = False

    def on_click(self, event: events.Click) -> None:
        event.stop()
        if event.button == 1:
            self.post_message(self.Pressed(self))

    def action_press_card_button(self) -> None:
        card = next((node for node in self.ancestors if isinstance(node, StarCard)), None)
        if card is not None and card.keys_ok:
            self.post_message(self.Pressed(self))

    def on_enter(self, event: events.Enter) -> None:
        self.hover = True
        self._repaint_card_button()

    def on_leave(self, event: events.Leave) -> None:
        self.hover = False
        self._repaint_card_button()

    def _repaint_card_button(self) -> None:
        card = next((node for node in self.ancestors if isinstance(node, StarCard)), None)
        if card is not None and card.inks is not None:
            card.paint_card_button(self)


class StarCorner(Container):
    """The card's place: docked to the screen's bottom on its own layer, so the app's layout
    beneath never moves; the card to its right; itself invisible, so the rows it spans beside
    the card stay the app's to click."""

    DEFAULT_CSS = f"""
    StarCorner {{
        layer: star-card;
        dock: bottom;
        width: 1fr;
        height: auto;
        align-horizontal: right;
        margin-bottom: {BOTTOM_GAP};
        padding-right: {RIGHT_GAP};
        background: transparent;
        visibility: hidden;
    }}
    """

    def __init__(self, card: StarCard) -> None:
        super().__init__()
        self.card = card

    def compose(self) -> ComposeResult:
        yield self.card


class StarCard(Vertical):
    """The star ask's card (SC1). See the module's words."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "card_not_now", "Not now", show=False),
    ]

    DEFAULT_CSS = """
    StarCard {
        width: 58;
        height: auto;
        padding: 1 2;
        visibility: visible;
    }
    StarCard > #star-card-eyebrow { height: 1; margin-bottom: 1; }
    StarCard > #star-card-say { height: auto; }
    StarCard #star-card-mark { width: 3; height: 1; }
    StarCard #star-card-words { width: 1fr; height: auto; }
    StarCard #star-card-headline { height: auto; }
    StarCard #star-card-ask { height: auto; }
    StarCard > #star-card-buttons { height: 1; margin-top: 1; }
    """

    def __init__(
        self,
        headline: str,
        *,
        words: str,
        pressed: Callable[[], object],
        closed: Callable[[], object],
        timeout: float,
    ) -> None:
        super().__init__()
        self.headline = headline
        self.words = words
        """ST1's toast's words for the moment: what the ask says should it give way to the toast
        (:meth:`_refit_star_card`)."""
        self.card_width = CARD_WIDTH
        """The width it was given, as a fresh card's (:func:`star_card_width`)."""
        self.main_pane: Widget | None = None
        """The main pane it sits over (:func:`star_card_main_pane`), found once at the show."""
        self.pressed = pressed
        """Star: ST1's engine stars rlx (or opens its page), off the UI thread."""
        self.closed = closed
        """Not now, Escape, or the time running out: ST1's engine rests the ask."""
        self.timeout = timeout
        self.answer: str | None = None
        """``star`` or ``not now`` once answered; the time running out is ``time``."""
        self.outcome: str | None = None
        """What the card says once Star's outcome came."""
        self.keys_ok = False
        """The focus came into the card by Tab, from a control still there: Enter and Space
        press its buttons. Focus that lands any other way is handed on
        (:meth:`_card_focus_moved`)."""
        self.inks: CardInks | None = None
        self._eyebrow = Static(id="star-card-eyebrow")
        self._mark = Static(id="star-card-mark")
        self._headline = Static(id="star-card-headline")
        self._ask = Static(id="star-card-ask")
        self.star_button = CardButton(STAR_LABEL, id="star-card-star", classes="-star")
        self.not_now_button = CardButton(NOT_NOW_LABEL, id="star-card-not-now", classes="-not-now")
        self._buttons = Horizontal(self.star_button, self.not_now_button, id="star-card-buttons")
        """Its parts, kept here: painted before they are mounted, or after they have gone."""
        self._came_from: Widget | None = None
        """The control the focus came into the card from: where it goes back to."""
        self._timer: Timer | None = None
        self._deadline = 0.0
        """When its time runs out (``time.monotonic``): what a toast taking its place keeps."""
        self._refit_due = False
        self._gone = False

    def compose(self) -> ComposeResult:
        yield self._eyebrow
        with Horizontal(id="star-card-say"):
            yield self._mark
            with Vertical(id="star-card-words"):
                yield self._headline
                yield self._ask
        yield self._buttons

    def on_mount(self) -> None:
        self._paint_card()
        self.app.theme_changed_signal.subscribe(self, lambda _theme: self._paint_card())
        self.screen.screen_layout_refresh_signal.subscribe(self, self._card_layout_changed)
        self.watch(self.screen, "focused", self._card_focus_moved, init=False)
        self._restart_card_timer(self.timeout)

    # --- the room ---------------------------------------------------------------------

    def _card_layout_changed(self, _screen: object) -> None:
        """The screen laid out again: a terminal resized, or the main pane moved (a sidebar
        drag). Its place is invisible, and Textual sends a hidden widget no ``Resize``, so the
        card looks here, once the layout is over (:meth:`_refit_star_card`)."""
        if self._gone or self._refit_due:
            return
        self._refit_due = True
        self.call_later(self._refit_star_card)

    def _refit_star_card(self) -> None:
        """The width and the place a fresh card would have on the screen as it is now: narrower
        or wider; and where a fresh card would not fit, ST1's toast in its place
        (:meth:`_card_gives_way_to_the_toast`)."""
        self._refit_due = False
        if self._gone or not self.is_attached:
            return
        screen = self.screen
        if not star_card_fits(screen, self.headline, self.main_pane):
            self._card_gives_way_to_the_toast()
            return
        width = star_card_width(screen, self.main_pane)
        if width != self.card_width:
            self.card_width = width
            self.styles.width = width

    def _card_gives_way_to_the_toast(self) -> None:
        """No room for the card any more: it goes, and what it held carries over to a toast.
        Unanswered: ST1's ask toast, its words and button, its answers the card's, for the
        time the card had left. Its outcome shown: that outcome, for its time left. Star
        pressed and the outcome not yet come: ST1's engine says it as a toast once it comes
        (the card has gone). Nothing is rested or recorded here: the ask's rest is as it was."""
        app = self.app
        left = max(self._deadline - time.monotonic(), 1.0)
        answer, outcome = self.answer, self.outcome
        self.close_card()
        if answer is None:
            toasts.show_ask(
                app,
                self.words,
                button=star.BUTTON,
                pressed=self.pressed,
                closed=self.closed,
                timeout=left,
            )
        elif outcome is not None:
            app.notify(outcome, severity="information", timeout=left, markup=False)

    # --- the look ---------------------------------------------------------------------

    def _paint_card(self) -> None:
        """Every colour from the theme now (:func:`star_card_inks`), at the start and at each theme
        change."""
        inks = self.inks = star_card_inks(self.app.current_theme)
        self.styles.background = inks.ground
        self.styles.border = ("solid", inks.line)
        self._eyebrow.update(Content.assemble(("//", inks.eyebrow), (f" {EYEBROW}", inks.text)))
        self._mark.update(Content.styled("★", f"bold {inks.star}"))
        self._paint_card_words()
        for button in (self.star_button, self.not_now_button):
            self.paint_card_button(button)

    def _paint_card_words(self) -> None:
        inks = self.inks
        if inks is None:
            return
        headline = self.headline if self.outcome is None else self.outcome
        self._headline.update(Content.styled(headline, f"bold {inks.text}"))
        self._ask.update(Content.styled(WORDS, inks.muted))
        self._ask.display = self.outcome is None

    def paint_card_button(self, button: CardButton) -> None:
        """A button's colours: the Star button filled gold (lighter under the pointer), Not now
        in the muted ink (the text colour under the pointer)."""
        inks = self.inks
        if inks is None:
            return
        if button is self.star_button:
            button.styles.background = inks.fill_hover if button.hover else inks.fill
            button.styles.color = inks.on_fill
        else:
            button.styles.background = inks.ground
            button.styles.color = inks.text if button.hover else inks.muted

    # --- the keyboard -----------------------------------------------------------------

    def _card_focus_moved(self, old: Widget | None, new: Widget | None) -> None:
        """The screen's focus moved. Into the card: by Tab only once the card can tell the
        control it came from is still there (:meth:`_check_card_entry`); until then, a key presses
        nothing. Out of it: keys press nothing again."""
        inside = new is not None and self in new.ancestors
        was_inside = old is not None and self in old.ancestors
        if not inside:
            self.keys_ok = False
            return
        if was_inside:
            return  # Tab between the two buttons
        self.keys_ok = False
        self._came_from = old
        if old is None:  # a screen's first focus, or one handed on from nothing
            self._hand_the_keyboard_on(old)
            return
        self.call_later(self._check_card_entry, old)

    def _check_card_entry(self, old: Widget) -> None:
        """The focus came into the card from ``old``. Tab or Shift+Tab leave ``old`` where it was;
        Textual's own fallback when the focused widget goes (removed, or no longer focusable)
        does not: the focus is handed on, as it would have been with no card."""
        focused = self.screen.focused
        if focused is None or self not in focused.ancestors:
            return
        live = old.is_attached and not getattr(old, "_pruning", False) and old.focusable
        if live:
            self.keys_ok = True
        else:
            self._hand_the_keyboard_on(old)

    def _hand_the_keyboard_on(self, old: Widget | None) -> None:
        """Focus where it would be with no card: the first control outside it for a screen's
        first focus, else the last (Textual's fallback, which passed over the end of the chain
        onto the card); none if there is none."""
        chain = [
            widget
            for widget in self.screen.focus_chain
            if self not in widget.ancestors
            and widget is not old
            and not getattr(widget, "_pruning", False)
        ]
        target = (chain[0] if old is None else chain[-1]) if chain else None
        self.screen.set_focus(target, scroll_visible=False)

    def on_card_button_pressed(self, event: CardButton.Pressed) -> None:
        event.stop()
        if event.button is self.star_button:
            self.press_card_star()
        else:
            self.card_not_now()

    def action_card_not_now(self) -> None:
        self.card_not_now()

    # --- the answers ------------------------------------------------------------------

    def press_card_star(self) -> None:
        """Star: the buttons go, :attr:`pressed` is called, and the card waits for the outcome
        (:meth:`show_card_outcome`), at most :data:`OUTCOME_WAIT_AT_MOST`."""
        if self.answer is not None or self._gone:
            return
        self.answer = "star"
        self._card_leaves_the_keyboard()
        self._buttons.display = False
        self._restart_card_timer(OUTCOME_WAIT_AT_MOST)
        self.pressed()

    def card_not_now(self) -> None:
        """Not now, or Escape with the focus in the card: gone, and :attr:`closed` called."""
        if self.answer is not None or self._gone:
            return
        self.answer = "not now"
        self.close_card()
        self.closed()

    def show_card_outcome(self, said: str, seconds: float) -> None:
        """Star's outcome, in place of the headline and the ask, for ``seconds`` (stopped while
        the pointer is over the card), then gone."""
        if self._gone:
            return
        self.outcome = said
        self._paint_card_words()
        self._restart_card_timer(seconds)

    def _card_time_up(self) -> None:
        """The time ran out: not while the pointer is over the card or the focus in it (it
        runs again, :data:`toasts.RESUME_AT_LEAST`). Unanswered, :attr:`closed` is called."""
        if self._gone:
            return
        if self.is_mouse_over or self.has_focus_within:
            self._restart_card_timer(RESUME_AT_LEAST)
            return
        unanswered = self.answer is None
        if unanswered:
            self.answer = "time"
        self.close_card()
        if unanswered:
            self.closed()

    def _restart_card_timer(self, seconds: float) -> None:
        if self._timer is not None:
            self._timer.stop()
        self._deadline = time.monotonic() + seconds
        self._timer = self.set_timer(seconds, self._card_time_up)

    def _card_leaves_the_keyboard(self) -> None:
        """The focus out of the card before it goes or its buttons do: back to the control it
        came from, else where it would be with no card."""
        focused = self.screen.focused
        if focused is None or self not in focused.ancestors:
            return
        self.keys_ok = False
        back = self._came_from
        if back is not None and back.is_attached and back.focusable:
            self.screen.set_focus(back, scroll_visible=False)
        else:
            self._hand_the_keyboard_on(focused)

    def close_card(self) -> None:
        """The card gone, its place with it."""
        if self._gone:
            return
        self._gone = True
        if self._timer is not None:
            self._timer.stop()
        self._card_leaves_the_keyboard()
        holder = self.parent
        (holder if isinstance(holder, StarCorner) else self).remove()

    @property
    def gone(self) -> bool:
        """Whether the card has closed."""
        return self._gone
