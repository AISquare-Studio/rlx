"""The highlight: your week, or month, as a card to share, seen and changed before anything leaves.

Opened from *⚙ Settings ▸ Your week* at any time, or from the offer (``cli.ui.share_ask``). In the
order a person needs it: the card as it will look (:class:`CardPreview`: the same drawing, in the
terminal's own cells), their line, the post, and one button that opens it. That button and *Copy
picture* stay at the bottom whatever is scrolled. Nothing is sent by opening the page, and nothing
is posted by any button: the person presses Post in the network's own composer.

- **Their line** (``#highlight-answer``): the headline's second line, theirs alone and empty until
  they write it, with a few to start from; the last one they used is the first of those. Empty,
  the card says how often they typed, which is measured.
- **Show when I worked** (``#highlight-hours``): the one private thing shown by default, as it is
  the picture, so it is beside the line and not in the fold, and said under the preview.
- **The words**: a network, a voice, and the text, which a change above writes again until they
  have edited it. What they edited is kept for that network and voice. LinkedIn's *Numbers* has
  one more box: what helped most.
- **Change the picture**, folded: its first line, sky and shape (which follows the network),
  whether it names their projects (off), and whether it has rlx's mark.
- **Open LinkedIn** copies the words and opens the composer, and *Copy picture* is next; **Open X**,
  whose link is sure to bring the words, copies the picture. For Instagram and TikTok, which no
  link opens, *Copy words, save picture*.
- **Write mine…**: an agent of theirs writes three drafts (:class:`WriteMineScreen`), which join
  the voices, each under a line that says an agent wrote it.

Read, drawn and copied off the UI thread, each in a named worker: figures (:data:`LOAD_WORKER`),
the picture (:data:`PICTURE_WORKER`), the writer (:data:`WRITE_WORKER`).
"""

from __future__ import annotations

import contextlib
import textwrap
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import ClassVar

from rich.style import Style
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.reactive import reactive
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Checkbox, Collapsible, Input, Select, Static, TextArea

from aisquare.cli.ui.clipboard import copy_and_tell
from aisquare.core import drawing
from aisquare.core.drawing import RGB
from aisquare.services.share import card, places, state, words, writer
from aisquare.services.share.card import CardChoices, Shape, Sky
from aisquare.services.share.highlight import Highlight, Period, measure
from aisquare.services.share.words import Network, Voice

LOAD_WORKER = "highlight-load"
PICTURE_WORKER = "highlight-picture"
WRITE_WORKER = "highlight-write"
REMEMBER_WORKER = "highlight-remember"
ACCOUNT_WORKER = "highlight-account"

VIEW_ID = "highlight"

Loader = Callable[[Period, int, bool], Highlight]
"""How the page asks for a period: ``(period, back, pull requests too) -> Highlight``."""


def default_loader(period: Period, back: int, use_gh: bool) -> Highlight:
    return measure(period, back=back, use_gh=use_gh)


WHEN: tuple[tuple[str, str, Period, int], ...] = (
    ("this-week", "This week", "week", 0),
    ("last-week", "Last week", "week", 1),
    ("this-month", "This month", "month", 0),
    ("last-month", "Last month", "month", 1),
)
"""The periods, left to right: id, label, and which."""

SHORT_WHEN = {"this-week": "Week", "this-month": "Month"}
"""The labels where the page is narrow (:data:`NARROW_UNDER`)."""

CHIPS = 4
"""How many lines are offered under the box, to start from."""

NETWORK_IDS: tuple[Network, ...] = ("linkedin", "x", "instagram", "tiktok")

WIDE_AT = 104
"""The page's width from which everything stands beside the card."""

NARROW_UNDER = 60
"""The page's width under which everything stands under the card, the periods by their short
names; between the two, the person's line is beside it and the post under them both."""

TITLE = "Your week"
PRIVATE = "Nothing is posted until you post it."
WHITE_IS = "White is the hours you typed."
"""Under the preview, while the picture shows them."""
BY_AGENT = "An agent wrote this. Check it's true before you post it."
"""Over every draft of the writer's: only its numbers can be checked by rlx."""
EMPTY = "No agent worked in this period. Pick another, or come back when one has."

DRAFT = "draft-"
"""What a writer's draft is called among the voices: ``draft-joke``."""


def chips(before: str) -> tuple[str, ...]:
    """The lines to start from: the one used last time first, when there is one."""
    last = before.strip()[: words.LINE_LIMIT]
    rest = [line for line in words.MEANWHILE if line != last]
    return tuple([last, *rest] if last else rest)[:CHIPS]


def hexed(colour: RGB) -> str:
    return "#{:02x}{:02x}{:02x}".format(*colour)


class CardPreview(Widget):
    """The card in the terminal's own cells: each cell two pixels of the same drawing, the words
    set over it as text."""

    DEFAULT_CSS = """
    CardPreview { width: 100%; height: auto; }
    """

    week: reactive[Highlight | None] = reactive(None, layout=True)
    shape: reactive[Shape] = reactive[Shape]("portrait", layout=True)
    choices: reactive[CardChoices] = reactive(CardChoices(), layout=True)
    most_rows: reactive[int] = reactive(22, layout=True)
    """The most rows it takes: what the page has room for."""

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._drawn: tuple[object, Text] | None = None

    def cells(self, width: int) -> tuple[int, int]:
        """The columns and rows the card takes in ``width`` columns, its proportions kept."""
        wide, tall = card.SIZES[self.shape]
        columns = max(min(width, 64), 24)
        rows = round(columns * tall / wide / 2)
        if rows > self.most_rows:
            rows = self.most_rows
            columns = min(columns, max(24, round(rows * 2 * wide / tall)))
        return columns, rows

    def get_content_height(self, container: object, viewport: object, width: int) -> int:
        return self.cells(width)[1]

    def render(self) -> Text:
        if self.week is None:
            return Text("")
        columns, rows = self.cells(self.size.width or 48)
        key = (self.week, self.shape, self.choices, columns, rows)
        if self._drawn is not None and self._drawn[0] == key:
            return self._drawn[1]
        text = preview_text(self.week, self.shape, self.choices, columns, rows)
        self._drawn = (key, text)
        return text


def preview_words(
    week: Highlight, shape: Shape, choices: CardChoices, columns: int, rows: int
) -> dict[int, list[tuple[int, str, RGB, bool]]]:
    """The card's words at a preview's size: by row, each a column, a text, its colour, and
    whether it is bold."""
    place = card.place_of(shape)
    inks = card.SKIES[choices.sky or card.sky_of(week)]
    margin = max(1, round(place.margin / place.width * columns))
    dim = drawing.mix(card.INK, inks.above[0][1], 0.35)
    wide = columns - 2 * margin
    offered = words.angles(week)
    angle = next((a for a in offered if a.key == choices.angle), offered[0])
    yours = words.your_line(choices.answer, week, angle.key)
    out: dict[int, list[tuple[int, str, RGB, bool]]] = {}

    def put(row: int, column: int, said: str, colour: RGB, bold: bool = False) -> None:
        if 0 <= row < rows and said:
            out.setdefault(row, []).append((max(column, 0), said[: columns - column], colour, bold))

    top = round(place.top / place.height * rows)
    if choices.mark:
        put(top, margin, "r\\x", card.INK, True)
    label = card.period_line(week)
    put(top, columns - margin - len(label), label, dim)
    lines = [(line, card.INK) for line in angle.lines]
    lines += [(line, inks.warm) for line in textwrap.wrap(yours, max(wide, 8))]
    if choices.names and week.projects:
        named = ", ".join(week.projects[:3])
        put(top + 1, columns - margin - len(named), named, dim)
    first = max(top + 1, round(place.headline[0] / place.height * rows) - 1)
    for index, (line, colour) in enumerate(lines):
        put(first + index, margin, line, colour, True)
    foot = min(rows - 1, round(place.foot / place.height * rows) - 1)
    put(foot, margin, "Relax", card.INK, True)
    put(foot, margin + 5, "●", card.DOT)
    question = words.QUESTION if wide >= 34 else ""
    put(foot, columns - margin - len(question), question, card.INK)
    return out


@lru_cache(maxsize=8)
def _picture_of(
    week: Highlight, shape: Shape, sky: Sky | None, hours: bool, columns: int, rows: int
) -> list[list[RGB]]:
    """The preview's picture without its words, kept: your line is typed a letter at a time, and
    the picture does not change with it."""
    return card.preview(week, shape, CardChoices(sky=sky, hours=hours), columns, rows)


def preview_text(
    week: Highlight, shape: Shape, choices: CardChoices, columns: int, rows: int
) -> Text:
    """The whole preview as one text, a row a line."""
    picture = _picture_of(week, shape, choices.sky, choices.hours, columns, rows * 2)
    over = preview_words(week, shape, choices, columns, rows)
    text = Text(no_wrap=True, end="")
    for row in range(rows):
        upper, lower = picture[row * 2], picture[row * 2 + 1]
        letters: dict[int, tuple[str, RGB, bool]] = {}
        for at, said, colour, bold in over.get(row, ()):
            for index, letter in enumerate(said):
                if letter != " ":
                    letters[at + index] = (letter, colour, bold)
        for column in range(columns):
            one, two = upper[column], lower[column]
            if column in letters:
                letter, colour, bold = letters[column]
                ground = hexed(drawing.mix(one, two, 0.5))
                text.append(letter, Style(color=hexed(colour), bgcolor=ground, bold=bold))
            else:
                text.append("▀", Style(color=hexed(one), bgcolor=hexed(two)))
        if row < rows - 1:
            text.append("\n")
    return text


@dataclass(frozen=True)
class Written:
    """What *Write mine* came back with: the drafts, and your line as you gave it."""

    drafts: tuple[writer.Draft, ...]
    meanwhile: str


class HighlightView(Vertical):
    """The page. See the module's words."""

    DEFAULT_CSS = """
    HighlightView #highlight-scroll { height: 1fr; padding: 1 2 0 2; }
    HighlightView #highlight-bar {
        dock: bottom; height: auto; padding: 0 2; border-top: solid $panel-lighten-1;
    }
    HighlightView #highlight-title { height: 1; text-style: bold; }
    HighlightView #highlight-private { height: auto; color: $text-muted; margin-bottom: 1; }
    HighlightView .highlight-row { height: auto; margin-bottom: 1; }
    HighlightView .highlight-row Button { margin-right: 1; min-width: 0; width: auto; }
    HighlightView .-empty-row { display: none; }
    HighlightView #highlight-status { height: auto; color: $text-muted; }
    HighlightView #highlight-body { height: auto; layout: grid; grid-size: 2; grid-rows: auto;
                                    grid-columns: 38 1fr; }
    HighlightView #highlight-body > * { height: auto; }
    HighlightView #highlight-words, HighlightView #highlight-change,
    HighlightView #highlight-more { column-span: 2; }
    HighlightView #highlight-left { padding-bottom: 1; }
    HighlightView #highlight-chips { layout: vertical; }
    HighlightView.-narrow #highlight-body { layout: vertical; }
    HighlightView.-narrow #highlight-chips { layout: horizontal; }
    HighlightView.-narrow #highlight-chip-3 { display: none; }
    HighlightView.-narrow #highlight-ticks { layout: vertical; }
    HighlightView.-narrow Select { width: 20; }
    HighlightView.-wide #highlight-body { layout: vertical; }
    HighlightView.-wide #highlight-left { dock: left; width: 46; margin-right: 3; }
    HighlightView.-wide #highlight-chips { layout: horizontal; }
    HighlightView #highlight-white { height: 1; color: $text-muted; }
    HighlightView .highlight-label { height: 1; text-style: bold; }
    HighlightView .highlight-line { height: 1; }
    HighlightView #highlight-answer { width: 1fr; max-width: 48; }
    HighlightView #highlight-i { width: 2; height: 1; }
    HighlightView #highlight-helped-line { margin-bottom: 1; }
    HighlightView #highlight-helped-label { width: 18; height: 1; }
    HighlightView #highlight-helped { width: 1fr; max-width: 58; }
    HighlightView .highlight-chip { color: $text-muted; }
    HighlightView Select { width: 22; margin-right: 1; }
    HighlightView Checkbox { margin-right: 2; }
    HighlightView #highlight-hours { margin-bottom: 1; }
    HighlightView #highlight-change { border-top: none; padding: 0; margin-bottom: 1; }
    HighlightView .-chosen {
        text-style: bold; background: $primary; color: $button-color-foreground;
    }
    HighlightView #highlight-by { height: auto; color: $text-warning; }
    HighlightView #highlight-post { height: 10; max-width: 76; border: round $panel-lighten-2; }
    HighlightView #highlight-post:focus { border: round $primary; }
    HighlightView #highlight-count { height: auto; color: $text-muted; margin-bottom: 1; }
    HighlightView #highlight-bar .highlight-row { margin-bottom: 0; }
    HighlightView #highlight-next { height: auto; }
    """

    BINDINGS: ClassVar = [Binding("escape", "leave_box", "leave the box", show=False)]

    when: reactive[str] = reactive("this-week", init=False)

    def __init__(
        self, *, loader: Loader = default_loader, when: str = "this-week", id: str | None = None
    ) -> None:
        super().__init__(id=id)
        self._loader = loader
        self.week: Highlight | None = None
        """The period shown; ``None`` until it is read."""
        self.choices = CardChoices()
        self.shape: Shape = "portrait"
        self.network: Network = "linkedin"
        self.voice: str = "playful"
        self.drafts: tuple[writer.Draft, ...] = ()
        self.helped = ""
        """What helped most: LinkedIn's *Numbers* says it, when there is something."""
        self._edited: dict[tuple[str, str], str] = {}
        """What you edited, by network and voice."""
        self._written = ""
        """The words the page last wrote into the box: any other text there is yours."""
        self._asked = 0
        self.set_reactive(HighlightView.when, when)

    # --- the page ---------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="highlight-scroll", can_focus=False):
            yield Static(Text(TITLE), id="highlight-title")
            yield Static(Text(PRIVATE), id="highlight-private")
            with Horizontal(id="highlight-when", classes="highlight-row"):
                for stem, label, _, _ in WHEN:
                    yield Button(
                        label, id=f"highlight-{stem}", classes="highlight-when", compact=True
                    )
            yield Static("", id="highlight-status")
            with Container(id="highlight-body"):
                with Vertical(id="highlight-left"):
                    yield CardPreview(id="highlight-card")
                    yield Static(Text(WHITE_IS), id="highlight-white")
                with Vertical(id="highlight-yours"):
                    yield from self._compose_yours()
                with Vertical(id="highlight-words"):
                    yield from self._compose_words()
                with Collapsible(title="Change the picture", id="highlight-change"):
                    yield from self._compose_picture()
                with Horizontal(id="highlight-more", classes="highlight-row"):
                    yield Button("Save picture", id="highlight-save", compact=True)
                    yield Button("Copy words", id="highlight-copy-words", compact=True)
                    yield Button("Copy alt text", id="highlight-copy-alt", compact=True)
        with Vertical(id="highlight-bar"):
            with Horizontal(classes="highlight-row"):
                yield Button("Open LinkedIn", id="highlight-open", variant="primary", compact=True)
                yield Button("Copy picture", id="highlight-copy-picture", compact=True)
            yield Static("", id="highlight-next")

    def _compose_yours(self) -> ComposeResult:
        yield Static(Text("While they worked"), classes="highlight-label")
        with Horizontal(classes="highlight-line"):
            yield Static(Text("I "), id="highlight-i")
            yield Input(
                placeholder="(yours to say)", id="highlight-answer",
                max_length=words.LINE_LIMIT, compact=True,
            )  # fmt: skip
        with Horizontal(id="highlight-chips", classes="highlight-row"):
            for index, chip in enumerate(chips("")):
                yield Button(
                    chip, id=f"highlight-chip-{index}", classes="highlight-chip", compact=True
                )
        yield Checkbox("Show when I worked", True, id="highlight-hours", compact=True)

    def _compose_words(self) -> ComposeResult:
        yield Static(Text("The post"), classes="highlight-label")
        with Horizontal(classes="highlight-row"):
            for network in NETWORK_IDS:
                yield Button(
                    places.NETWORKS[network].name, id=f"highlight-to-{network}",
                    classes="highlight-network", compact=True,
                )  # fmt: skip
        with Horizontal(id="highlight-voices", classes="highlight-row"):
            for voice in words.VOICES:
                yield Button(
                    words.VOICE_LABELS[voice], id=f"highlight-voice-{voice}",
                    classes="highlight-voice", compact=True,
                )  # fmt: skip
            yield Button("Write mine…", id="highlight-write", compact=True)
        yield Horizontal(id="highlight-drafts", classes="highlight-row -empty-row")
        with Horizontal(id="highlight-helped-line", classes="highlight-line"):
            yield Static(Text("What helped most:"), id="highlight-helped-label")
            yield Input(
                placeholder="smaller tasks", id="highlight-helped", max_length=200, compact=True
            )
        yield Static(Text(BY_AGENT), id="highlight-by")
        yield TextArea("", id="highlight-post", soft_wrap=True, show_line_numbers=False)
        yield Static("", id="highlight-count")

    def _compose_picture(self) -> ComposeResult:
        with Horizontal(classes="highlight-row"):
            yield Select[str]([], prompt="First line", id="highlight-angle", compact=True)
            yield Select[str](
                [(inks.name, key) for key, inks in card.SKIES.items()],
                prompt="Sky: its own", id="highlight-sky", compact=True,
            )  # fmt: skip
        with Horizontal(classes="highlight-row"):
            for shape, label in card.SHAPE_LABELS.items():
                yield Button(
                    label, id=f"highlight-shape-{shape}", classes="highlight-shape", compact=True
                )
        with Horizontal(id="highlight-ticks"):
            yield Checkbox("Name my projects", False, id="highlight-names", compact=True)
            yield Checkbox("rlx's mark", True, id="highlight-mark", compact=True)

    def on_mount(self) -> None:
        for selector, tip in (
            ("copy-alt", "The card in words, for people who hear it: the picture's alt text."),
            ("hours", "The lights are your own week. Off, the water is only water."),
            ("names", "Only if you may share them."),
        ):
            self.query_one(f"#highlight-{selector}").tooltip = tip
        self._paint_buttons()
        self._body_shown(False)

    def on_show(self) -> None:
        self.load_the_period()

    def on_resize(self, event: events.Resize) -> None:
        self.set_class(event.size.width >= WIDE_AT, "-wide")
        narrow = event.size.width < NARROW_UNDER
        if narrow != self.has_class("-narrow"):
            self.set_class(narrow, "-narrow")
            for stem, label, _, _ in WHEN:
                said = SHORT_WHEN.get(stem, label) if narrow else label
                self.query_one(f"#highlight-{stem}", Button).label = said
        preview = self.query_one(CardPreview)
        preview.most_rows = max(11, min(26, event.size.height - 11))
        # docked beside the rest, the card is in nobody's height: the page keeps room for it
        body = self.query_one("#highlight-body")
        body.styles.min_height = preview.most_rows + 2 if self.has_class("-wide") else None

    def _body_shown(self, shown: bool) -> None:
        self.query_one("#highlight-body").display = shown
        self.query_one("#highlight-bar").display = shown

    def action_leave_box(self) -> None:
        """Escape in the words' box: the keyboard to the button that opens the composer."""
        self.query_one("#highlight-open", Button).focus()

    # --- the figures ------------------------------------------------------------------

    def watch_when(self) -> None:
        if self.is_mounted:
            self._paint_buttons()
            self.load_the_period()

    def load_the_period(self) -> None:
        """Read the period's figures: first without the pull requests, so the card is there at
        once; then with them, which asks GitHub and may take a while."""
        _, _, period, back = next(one for one in WHEN if one[0] == self.when)
        self._asked += 1
        asked = self._asked
        self._say_status("Reading your " + period + "…")
        loader = self._loader

        def read_the_period() -> None:
            for use_gh in (False, True):
                try:
                    week = loader(period, back, use_gh)
                except Exception as exc:
                    if not use_gh:
                        self._on_ui(
                            self._highlight_not_loaded, asked, f"{type(exc).__name__}: {exc}"
                        )
                    return
                kept = tuple(writer.kept_drafts(week))
                self._on_ui(self._highlight_loaded, asked, week, state.load_state().answer, kept)
                if week.empty:
                    return

        self.run_worker(
            read_the_period, name=LOAD_WORKER, group=LOAD_WORKER, thread=True, exit_on_error=False
        )

    def _on_ui(self, then: Callable[..., object], *args: object) -> None:
        """``then`` on the UI thread; nothing once the app has gone."""
        with contextlib.suppress(RuntimeError):
            self.app.call_from_thread(then, *args)

    def _highlight_not_loaded(self, asked: int, why: str) -> None:
        if asked == self._asked and self.is_attached:
            self._say_status(f"Your figures could not be read ({why}).")

    def _highlight_loaded(
        self, asked: int, week: Highlight, before: str = "", drafts: tuple[writer.Draft, ...] = ()
    ) -> None:
        """The figures came; ``before``, your line the last time, is the first to start from: the
        box stays empty, as this week was not that one."""
        if asked != self._asked or not self.is_attached:
            return
        if week.empty:
            self.week = None
            self._body_shown(False)
            self._say_status(EMPTY)
            return
        again = self.week is not None and self.week.key == week.key
        for index, chip in enumerate(chips(before)):
            self.query_one(f"#highlight-chip-{index}", Button).label = chip
        self.week = week
        if not again:
            self._edited.clear()
            self.drafts = drafts
            self._paint_drafts()
            if self.voice.startswith(DRAFT):
                self.voice = "playful"
        self._say_status("")
        self._body_shown(True)
        angles = self.query_one("#highlight-angle", Select)
        offered = words.angles(week)
        keep = self.choices.angle if any(a.key == self.choices.angle for a in offered) else None
        with self.prevent(Select.Changed):
            angles.set_options([(angle.name, angle.key) for angle in offered])
            angles.value = keep or offered[0].key
        self.choices = replace(self.choices, angle=keep)
        self._paint_highlight()

    def _say_status(self, said: str) -> None:
        line = self.query_one("#highlight-status", Static)
        line.update(Text(said))
        line.display = bool(said)

    # --- painting ---------------------------------------------------------------------

    def _angle(self, week: Highlight) -> words.Angle:
        offered = words.angles(week)
        return next((a for a in offered if a.key == self.choices.angle), offered[0])

    def draft(self) -> writer.Draft | None:
        """The writer's draft chosen among the voices, if one is."""
        return next((d for d in self.drafts if DRAFT + d.idea == self.voice), None)

    def words_for(self) -> str:
        """The box's text for the network and voice chosen: yours if you edited it."""
        edited = self._edited.get((self.network, self.voice))
        if edited is not None or self.week is None:
            return edited or ""
        draft = self.draft()
        if draft is not None:
            return draft.text(self.network)
        voice: Voice = next((v for v in words.VOICES if v == self.voice), "playful")
        return words.post(
            self.week, self.network, voice, answer=self.choices.answer, helped=self.helped,
            names=self.choices.names, hours=self.choices.hours,
        )  # fmt: skip

    def _paint_highlight(self) -> None:
        """The card, the words and the buttons, as the choices are now."""
        if self.week is None:
            return
        preview = self.query_one(CardPreview)
        preview.week, preview.shape, preview.choices = self.week, self.shape, self.choices
        self._written = self.words_for()
        box = self.query_one("#highlight-post", TextArea)
        if box.text != self._written:
            with self.prevent(TextArea.Changed):
                box.load_text(self._written)
        self._paint_buttons()
        self._paint_count()

    def _paint_buttons(self) -> None:
        for button in self.query(Button):
            stem = (button.id or "").removeprefix("highlight-")
            button.set_class(
                stem in (self.when, f"shape-{self.shape}", f"to-{self.network}")
                or self.voice in (button.name, stem.removeprefix("voice-")),
                "-chosen",
            )
        place = places.NETWORKS[self.network]
        label = f"Open {place.name}" if place.composer else "Copy words, save picture"
        self.query_one("#highlight-open", Button).label = label
        offered = words.voices_for(self.network)
        self.query_one("#highlight-voice-numbers").display = "numbers" in offered
        numbers = self.network == "linkedin" and self.voice == "numbers"
        self.query_one("#highlight-helped-line").display = numbers
        self.query_one("#highlight-by").display = self.draft() is not None
        self.query_one("#highlight-white").display = self.choices.hours

    def _paint_count(self) -> None:
        """What is left to write, once it is close; what is over, always; and a draft's numbers
        to check."""
        place = places.NETWORKS[self.network]
        room = places.left(self.network, self.query_one("#highlight-post", TextArea).text)
        said = ""
        if room < 0:
            said = f"{-room} too many for {place.name}"
        elif room < max(40, place.limit // 10):
            said = f"{room} left"
        draft = self.draft()
        if draft is not None and draft.unsure:
            check = f"Check: {', '.join(draft.unsure)} is not in your figures"
            said = f"{said}. {check}" if said else check
        self.query_one("#highlight-count", Static).update(Text(said))
        self.query_one("#highlight-open", Button).disabled = room < 0

    def _paint_drafts(self) -> None:
        """One voice a draft, on a row of their own under the instant ones."""
        row = self.query_one("#highlight-drafts")
        row.remove_children()
        row.mount_all(
            Button(
                writer.IDEAS[draft.idea], name=DRAFT + draft.idea,
                classes="highlight-voice highlight-draft", compact=True,
            )
            for draft in self.drafts
        )  # fmt: skip
        row.set_class(not self.drafts, "-empty-row")

    # --- the choices ------------------------------------------------------------------

    @on(Button.Pressed, ".highlight-when")
    def _when_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.when = (event.button.id or "").removeprefix("highlight-")

    @on(Input.Changed, "#highlight-answer")
    def _answered(self, event: Input.Changed) -> None:
        event.stop()
        self._choose(answer=event.value)

    @on(Input.Changed, "#highlight-helped")
    def _helped(self, event: Input.Changed) -> None:
        event.stop()
        self.helped = event.value
        self._paint_highlight()

    @on(Button.Pressed, ".highlight-chip")
    def _chip_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.query_one("#highlight-answer", Input).value = str(event.button.label)

    def _choose(self, **changed: object) -> None:
        self.choices = replace(self.choices, **changed)  # type: ignore[arg-type]
        self._paint_highlight()

    @on(Select.Changed, "#highlight-angle")
    def _angle_chosen(self, event: Select.Changed) -> None:
        event.stop()
        self._choose(angle=event.value if isinstance(event.value, str) else None)

    @on(Select.Changed, "#highlight-sky")
    def _sky_chosen(self, event: Select.Changed) -> None:
        event.stop()
        sky: Sky | None = next((key for key in card.SKIES if key == event.value), None)
        self._choose(sky=sky)

    @on(Button.Pressed, ".highlight-shape")
    def _shape_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        wanted = (event.button.id or "").removeprefix("highlight-shape-")
        self.shape = next((shape for shape in card.SIZES if shape == wanted), self.shape)
        self._paint_highlight()

    @on(Checkbox.Changed)
    def _ticked(self, event: Checkbox.Changed) -> None:
        event.stop()
        field = (event.checkbox.id or "").removeprefix("highlight-")
        if field in ("hours", "names", "mark"):
            self._choose(**{field: event.value})

    @on(Button.Pressed, ".highlight-network")
    def _network_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        wanted = (event.button.id or "").removeprefix("highlight-to-")
        self.network = next((one for one in NETWORK_IDS if one == wanted), self.network)
        self.shape = places.NETWORKS[self.network].shape
        if self.voice in words.VOICES and self.voice not in words.voices_for(self.network):
            self.voice = "playful"
        self._say_next("")
        self._paint_highlight()

    @on(Button.Pressed, ".highlight-voice")
    def _voice_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.voice = event.button.name or (event.button.id or "").removeprefix("highlight-voice-")
        draft = self.draft()
        if draft is not None and draft.line:
            self.query_one("#highlight-answer", Input).value = draft.line
        self._paint_highlight()

    @on(TextArea.Changed, "#highlight-post")
    def _typed(self, event: TextArea.Changed) -> None:
        event.stop()
        if event.text_area.text != self._written:
            self._edited[(self.network, self.voice)] = event.text_area.text
        self._paint_count()

    # --- what leaves, each on its own click -------------------------------------------

    def _post_text(self) -> str:
        return self.query_one("#highlight-post", TextArea).text

    @on(Button.Pressed, "#highlight-open")
    def _open_pressed(self, event: Button.Pressed) -> None:
        """The network's composer opened with the words in it, and the clipboard given what it
        still needs: the picture where its link is sure to bring the words, else the words. Where
        none can be opened, the words copied and the picture saved."""
        event.stop()
        if self.week is None:
            return
        place = places.NETWORKS[self.network]
        if place.carries_words:
            self._picture(self._picture_then_open, places.copy_picture)
            return
        self._copy_the_words()
        if place.composer is None:
            self._picture(self._saved, places.save_picture, place.next_step)
            self._remember()
        elif self._open_composer(place.next_step):
            self.query_one("#highlight-copy-picture", Button).focus()

    def _copy_the_words(self) -> None:
        copy_and_tell(self.app, self._post_text(), "Words copied.", sent="the words")

    def _open_composer(self, next_step: str) -> bool:
        """Open the composer and say what is left to do; or say that it cannot be opened here."""
        if places.open_composer(self.network, self._post_text()):
            self._say_next(next_step)
            self._remember()
            return True
        self._say_next(
            "No browser can be opened from here. The words are copied: paste them into "
            f"{places.NETWORKS[self.network].name}."
        )
        return False

    def _picture_then_open(self, result: object, after: str) -> None:
        """The picture is on the clipboard, or it could not be (over SSH): then the words are."""
        if result is not True:
            self._copy_the_words()
            self._open_composer(places.words_first(self.network))
        elif not self._open_composer(places.NETWORKS[self.network].next_step):
            self._copy_the_words()

    def _remember(self) -> None:
        """Your line kept for the next card, and the offer's count started over; on this machine
        alone, off the UI thread."""
        answer = self.choices.answer
        self.run_worker(
            lambda: state.shared(answer),
            name=REMEMBER_WORKER, group=REMEMBER_WORKER, thread=True, exit_on_error=False,
        )  # fmt: skip

    @on(Button.Pressed, "#highlight-copy-picture")
    def _copy_picture_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self._picture(self._copied, places.copy_picture)

    @on(Button.Pressed, "#highlight-save")
    def _save_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self._picture(self._saved, places.save_picture)

    @on(Button.Pressed, "#highlight-copy-words")
    def _copy_words_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self._copy_the_words()

    @on(Button.Pressed, "#highlight-copy-alt")
    def _copy_alt_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if self.week is not None:
            said = words.alt_text(
                self.week, answer=self.choices.answer, angle=self._angle(self.week),
                hours=self.choices.hours,
            )  # fmt: skip
            copy_and_tell(self.app, said, "Alt text copied.", sent="the alt text")

    def _picture(
        self,
        then: Callable[[object, str], None],
        use: Callable[[bytes, str], object],
        after: str = "",
    ) -> None:
        """Draw the card at its full size and hand it to ``use``, off the UI thread; ``then``
        says what became of it."""
        week, shape, choices = self.week, self.shape, self.choices
        if week is None:
            return
        self._say_next("Drawing the picture…")

        def draw_the_card() -> None:
            try:
                png = card.draw_card(week, shape, choices)
                result: object = use(png, places.picture_name(week, shape))
            except Exception as exc:  # a full disk, a folder that cannot be written
                result = exc
            self._on_ui(then, result, after)

        self.run_worker(
            draw_the_card,
            name=PICTURE_WORKER,
            group=PICTURE_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _copied(self, result: object, after: str) -> None:
        if result is True:
            self._say_next("Picture copied. Paste it into your post.")
            return
        self._say_next(
            "The picture could not be copied from here. Save picture keeps it as a file."
        )

    def _saved(self, result: object, after: str) -> None:
        if isinstance(result, Exception):
            self._say_next(f"The picture could not be saved ({result}).")
            return
        self._say_next(f"{after} It is at {result}" if after else f"Picture saved at {result}")

    def _say_next(self, said: str) -> None:
        if self.is_attached:
            self.query_one("#highlight-next", Static).update(Text(said))

    # --- Write mine -------------------------------------------------------------------

    @on(Button.Pressed, "#highlight-write")
    def _write_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if self.week is not None:
            self.app.push_screen(
                WriteMineScreen(self.week, self.choices.answer, names=self.choices.names),
                self._drafts_came,
            )

    def _drafts_came(self, written: Written | None) -> None:
        if written is None or not written.drafts:
            return
        self.drafts = written.drafts
        for key in [key for key in self._edited if key[1].startswith(DRAFT)]:
            del self._edited[key]
        self.voice = DRAFT + written.drafts[0].idea
        self._paint_drafts()
        line = written.drafts[0].line or written.meanwhile
        if line:
            self.query_one("#highlight-answer", Input).value = line[: words.LINE_LIMIT]
        self._paint_highlight()


class WriteMineScreen(ModalScreen[Written | None]):
    """*Write mine*: your two lines, exactly what the agent is given, and which agent. Then it
    writes, and its drafts go back to the page; *Stop* ends it."""

    DEFAULT_CSS = """
    WriteMineScreen { align: center middle; }
    WriteMineScreen > VerticalScroll { width: 74; max-width: 96%; height: auto; max-height: 96%;
                                       border: round $primary; background: $surface;
                                       padding: 1 2; }
    WriteMineScreen .write-label { height: auto; }
    WriteMineScreen #write-title { text-style: bold; margin-bottom: 1; height: auto; }
    WriteMineScreen Input { margin-bottom: 1; }
    WriteMineScreen #write-facts { height: auto; color: $text-muted; margin-bottom: 1; }
    WriteMineScreen #write-note { height: auto; margin-bottom: 1; }
    WriteMineScreen #write-buttons { height: auto; }
    WriteMineScreen #write-buttons Button { margin-right: 2; }
    """
    BINDINGS: ClassVar = [Binding("escape", "cancel", "cancel")]
    AUTO_FOCUS = "#write-proud"

    def __init__(self, week: Highlight, meanwhile: str = "", *, names: bool = False) -> None:
        super().__init__()
        self.week = week
        self.names = names
        self._meanwhile = meanwhile
        self._cancel: threading.Event | None = None

    def compose(self) -> ComposeResult:
        with VerticalScroll():
            title = f"Let an agent write it: {self.week.label}"
            yield Static(Text(title), id="write-title")
            yield Static(
                Text("What are you proud of from it? (skip it if you like)"),
                classes="write-label",
            )
            yield Input(
                placeholder="the billing migration went out with no downtime", id="write-proud",
                max_length=writer.LINE_MOST, compact=True,
            )  # fmt: skip
            yield Static(Text("What did you do while they worked?"), classes="write-label")
            yield Input(
                self._meanwhile, placeholder="made ramen", id="write-meanwhile",
                max_length=writer.LINE_MOST, compact=True,
            )  # fmt: skip
            yield Static(self.facts_text(), id="write-facts")
            yield Static(Text(self.note("Your manager's agent")), id="write-note")
            with Horizontal(id="write-buttons"):
                yield Button("Write it", id="write-go", variant="primary", compact=True)
                yield Button("Cancel", id="write-cancel", compact=True)

    def facts_text(self) -> Text:
        """Everything the agent is given, as a list."""
        text = Text("It is given your two lines, and this, and nothing else:\n")
        facts = writer.facts_for(self.week, names=self.names)
        for index, (key, value) in enumerate(facts.items()):
            said = ", ".join(value) if isinstance(value, list) else str(value)
            text.append("\n" if index else "")
            text.append(f"  {writer.FACT_LABELS[key]}: ")
            text.append(said, style="bold")
        return text

    def note(self, who: str) -> str:
        return (
            f"{who} writes it, with no tools and no access to your files. Your lines and these "
            "figures go to its provider, as any prompt does. It takes about a minute and a little "
            "of that account's allowance."
        )

    def on_mount(self) -> None:
        """Which agent, on which account: looked up off the UI thread."""

        def look_up() -> None:
            self._on_ui(self._runs_on, writer.runs_on())

        self.run_worker(
            look_up, name=ACCOUNT_WORKER, group=ACCOUNT_WORKER, thread=True, exit_on_error=False
        )

    def _runs_on(self, who: str) -> None:
        if self.is_attached and self._cancel is None:
            self._say_note(self.note(who))

    def action_cancel(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
        self.dismiss(None)

    @on(Button.Pressed, "#write-cancel")
    def _cancel_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_cancel()

    @on(Button.Pressed, "#write-go")
    def _go_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        answers = writer.Answers(
            self.query_one("#write-proud", Input).value,
            self.query_one("#write-meanwhile", Input).value,
        )
        self._cancel = cancel = threading.Event()
        self.query_one("#write-go", Button).disabled = True
        self.query_one("#write-cancel", Button).label = "Stop"
        self._say_note("Writing… you can stop it at any time.")

        def write_mine() -> None:
            try:
                drafts = writer.write(self.week, answers, names=self.names, cancel=cancel)
            except writer.WriterStopped:
                return
            except writer.WriterFailed as exc:
                self._on_ui(self._failed, str(exc))
                return
            self._on_ui(self._wrote, Written(tuple(drafts), answers.meanwhile.strip()))

        self.run_worker(
            write_mine, name=WRITE_WORKER, group=WRITE_WORKER, thread=True, exit_on_error=False
        )

    def _on_ui(self, then: Callable[..., object], *args: object) -> None:
        with contextlib.suppress(RuntimeError):
            self.app.call_from_thread(then, *args)

    def _say_note(self, said: str) -> None:
        self.query_one("#write-note", Static).update(Text(said))

    def _wrote(self, written: Written) -> None:
        if self.is_attached and self.is_current:
            self.dismiss(written)

    def _failed(self, why: str) -> None:
        if not self.is_attached:
            return
        self._cancel = None
        self.query_one("#write-go", Button).disabled = False
        self.query_one("#write-cancel", Button).label = "Cancel"
        self._say_note(f"No draft came: {why}. Your lines are still here.")
