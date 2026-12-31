"""*Your week*: what you got done with rlx this week, or this month, and a card of it to keep.

Opened from *⚙ Settings ▸ Your week* at any time, or when rlx points one out (``cli.ui.share_ask``).
In the order it is of use:

- **What it came to**: pull requests merged, tasks done, the hours it took and how many of them you
  typed nothing in, each against the period before; the records and firsts in it; then what got
  done, project by project, the tasks by name. *Copy summary* gives it as plain text, for a stand-up
  or a weekly note. All of it stays on this machine.
- **The card**: the keepsake of it, as it will look (:class:`CardPreview`: the same drawing in the
  terminal's own cells). Its second line starts as one of a few built from these figures
  (``words.suggestions``) and is marked as theirs to change: type over it, pick another, or
  leave it out. *Save picture* puts it in their Downloads and can show it there.
- **Share it, if you like**: folded, and never opened for them. Words to start from for LinkedIn, X
  or an Instagram story, theirs to edit; one button that opens the place
  (``services.share.places``), where they paste the picture and they post; the picture's own
  choices; and *Make it your own…* (:class:`MakeItYourOwnScreen`), an agent of theirs that writes
  three versions and waits.

Read, drawn, copied and started off the UI thread, each in a named worker: the figures
(:data:`LOAD_WORKER`), the picture (:data:`PICTURE_WORKER`), the agent (:data:`MAKER_WORKER`).
"""

from __future__ import annotations

import contextlib
import logging
import textwrap
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Any, ClassVar

from rich.style import Style
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.reactive import reactive
from textual.screen import ModalScreen
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Button, Checkbox, Collapsible, Input, Select, Static, TextArea

from aisquare.cli.ui.clipboard import copy_and_tell
from aisquare.cli.ui.share_ask import MakerStarted
from aisquare.cli.ui.sidebar import AgentSelected
from aisquare.core import drawing, folders
from aisquare.core.drawing import RGB, hexed
from aisquare.models import FleetAgent
from aisquare.services import fleet as fleet_service
from aisquare.services.share import card, maker, places, state, words
from aisquare.services.share.card import CardChoices, Shape, Sky
from aisquare.services.share.highlight import Highlight, Period, measure
from aisquare.services.share.words import Network, Voice

_log = logging.getLogger(__name__)

LOAD_WORKER = "your-week-load"
PICTURE_WORKER = "your-week-picture"
REMEMBER_WORKER = "your-week-remember"
SHOW_WORKER = "your-week-show"
ACCOUNT_WORKER = "your-week-account"
MAKER_WORKER = "your-week-maker"
KEEP_WORKER = "your-week-keep"
KEEP_TRIES = 5
"""How many times a change is tried before the page says it could not be kept."""
KEEP_AGAIN = 1.0
"""Seconds before a keep that could not be written is tried again."""
OFF_STAYS_FOR = 1.0
"""Seconds that a tick the page turned off by itself stays off: a press of it made as it went was
meant to turn it off."""
NOT_KEPT = (
    "Your card's choices could not be passed to your agent. Change one again in Your week before "
    "you ask it to post."
)
NOT_KEPT_AT_QUIT = (
    "rlx closed before your card's last choices could be passed to your agent. Open Your week and "
    "change one again before you ask it to post."
)
"""For the log, which at quit is the person's terminal: the page is gone by then."""
PLACE_WORKER = "your-week-place"
LOOK_WORKER = "your-week-look"

VIEW_ID = "your-week"


TICK_NAMES = {
    "hours": "Show when I worked",
    "names": "Name my projects",
    "mark": "rlx's mark",
}
"""The ticks of ``maker.TICKS``, as the page names them."""


def off_for_the_agent(ticks: Iterable[str]) -> str:
    """What the page says of ``ticks`` it showed on and their agent reads off: their press did not
    reach it, or another window turned them off."""
    named = [TICK_NAMES[tick] for tick in ticks]
    if len(named) == 1:
        return (
            f"{named[0]} is off for your agent, so it is off here too. Turn it on again if you "
            "want it on your card."
        )
    return (
        f"{', '.join(named[:-1])} and {named[-1]} are off for your agent, so they are off here "
        "too. Turn them on again if you want them on your card."
    )


@dataclass(frozen=True, eq=False)
class Wanted:
    """A change of theirs on its way to their agent (:meth:`YourWeekView._keep_for_the_agent`)."""

    card: Highlight
    """The card it was made on: a keep tried again has it, whatever the page shows by then."""
    presses: Mapping[str, float]
    """The ticks pressed and still to be kept (``maker.TICKS``), each with when."""

    def ticks(self) -> list[tuple[str | None, float | None]]:
        """Each press to keep; one keep with none pressed, when there is none."""
        return [*self.presses.items()] or [(None, None)]

    def without(self, spent: Mapping[str, float]) -> Wanted:
        """The same change, less the presses in ``spent``; one of the same tick made since stays."""
        left = {tick: at for tick, at in self.presses.items() if spent.get(tick) != at}
        return Wanted(self.card, left)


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

NETWORK_IDS: tuple[Network, ...] = ("linkedin", "x", "instagram")

WIDE_AT = 104
"""The page's width from which the card stands beside the outcomes."""

NARROW_UNDER = 60
"""The page's width under which everything stands in one column."""

TITLE = "Your week"
EMPTY = "No agent worked in this period. Pick another, or come back when one has."
KEY = {
    "week": (
        "Each dash is an hour. Lit: agents worked, brighter for more. White: you typed. "
        "Dark: quiet. Rows are days, Monday at the horizon."
    ),
    "month": (
        "Each dash is an hour. Lit: agents worked, brighter for more. White: you usually typed. "
        "Dark: quiet. Rows are weekdays, averaged over the month, Monday at the horizon."
    ),
}
"""What the lights are, by period, under the preview while the picture shows them. It is the page's
alone: the picture that is saved, copied or shared never carries it."""
HOURS_LABEL = "Show when I worked"
HOURS_SAYS = "Off: plain water, your hours are not shown."
"""Beside each of the switch's two places, so nobody shares their hours without seeing it."""
HOURS_TICKS = ("hours", "hours-too")
"""The switch by *Save picture*, and the same one by the share buttons, which on a small terminal
are a screen further down."""
EDIT = "✎"
"""The mark of what is theirs to change."""
EDIT_LINE = f"{EDIT} Yours: type over it, or pick another."
EDIT_WORDS = f"{EDIT} A suggestion, yours to change: the words, and the tag if it has one."
PICK = "Pick another from your week"
NO_LINE = "none"
"""The dropdown's empty choice."""
NO_LINE_LABEL = "No second line"
SHARE_TITLE = "Share it, if you like"
TASKS_SHOWN = 6
"""The most tasks listed a project; *Copy summary* has them all."""

BY_AGENT = "An agent wrote this. Check it's true before you post it."
"""Over every version an agent wrote: only its numbers can be checked by rlx."""
MAKER_SAYS = "An agent of yours writes three versions, from how you use rlx."
AT_WORK = "Your agent is at work. What it makes shows here."
ASK_IT = "Want it different? Ask your agent, in its own pane."

MADE = "made-"
"""What the agent's versions are called among the voices: ``made-1``."""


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
    yours = words.second_line(choices.line)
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
    if choices.mark:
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


def figures_text(week: Highlight, roomy: bool) -> Text:
    """What the period came to: each figure, what it counts, and how it stands against the one
    before, on its own line where there is little room."""
    found = words.outcomes_of(week)
    wide = max((len(one.figure) for one in found), default=1)
    text = Text()
    for index, one in enumerate(found):
        text.append("\n" if index else "")
        text.append(f"{one.figure:>{wide}}", style="bold")
        text.append(f"  {one.what}")
        if one.change:
            text.append(
                f"   {one.change}" if roomy else f"\n{'':{wide}}  {one.change}", style="dim"
            )
    return text


def done_text(week: Highlight, roomy: bool) -> Text:
    """What got done, project by project, the tasks by name."""
    text = Text()
    for index, project in enumerate(week.done):
        text.append("\n" if index else "")
        text.append(project.name, style="bold")
        counted = []
        if project.prs_merged:
            counted.append(f"{words.count(project.prs_merged, 'pull request')} merged")
        if project.tasks:
            counted.append(f"{words.count(len(project.tasks), 'task')} done")
        text.append(f"{'   ' if roomy else chr(10) + '  '}{', '.join(counted)}", style="dim")
        for task in project.tasks[:TASKS_SHOWN]:
            text.append(f"\n  {task}")
        more = len(project.tasks) - TASKS_SHOWN
        if more > 0:
            text.append(f"\n  and {more:,} more", style="dim")
    return text


class Keepsake(Container):
    """The card and what is theirs of it. Docked beside the outcomes it is in nobody's height, so
    it says its own, and the page keeps room for all of it."""

    class Sized(Message):
        def __init__(self, rows: int) -> None:
            super().__init__()
            self.rows = rows

    def on_resize(self, event: events.Resize) -> None:
        self.post_message(self.Sized(event.size.height))


class YourWeekView(VerticalScroll, can_focus=False):
    """The page. See the module's words."""

    DEFAULT_CSS = """
    YourWeekView { padding: 1 2; }
    YourWeekView #week-title { height: 1; text-style: bold; }
    YourWeekView .week-row { height: auto; margin-bottom: 1; }
    YourWeekView .week-row Button { margin-right: 1; min-width: 0; width: auto; }
    YourWeekView #week-when { margin: 1 0; }
    YourWeekView .-empty-row { display: none; }
    YourWeekView #week-status { height: auto; color: $text-muted; }
    YourWeekView #week-body { height: auto; layout: vertical; }
    YourWeekView #week-body > * { height: auto; }
    YourWeekView .week-label { height: 1; text-style: bold; }
    YourWeekView .week-edit { height: auto; color: $text-accent; }
    YourWeekView #week-figures { height: auto; margin-bottom: 1; }
    YourWeekView #week-notes { height: auto; margin-bottom: 1; color: $text-muted; }
    YourWeekView #week-done { height: auto; margin-bottom: 1;
                              text-wrap: nowrap; text-overflow: ellipsis; }
    YourWeekView #week-keepsake { layout: grid; grid-size: 2; grid-columns: 38 1fr;
                                  grid-rows: auto; margin-bottom: 1; }
    YourWeekView #week-keepsake > * { height: auto; }
    YourWeekView #week-keep { height: auto; layout: vertical; }
    YourWeekView #week-save { margin: 0 1 1 0; }
    YourWeekView.-narrow #week-keep, YourWeekView.-wide #week-keep { layout: horizontal; }
    YourWeekView.-narrow #week-save, YourWeekView.-wide #week-save { margin-bottom: 0; }
    YourWeekView .week-hours-says { height: auto; color: $text-muted; margin-bottom: 1; }
    YourWeekView #week-hours-line { height: auto; }
    YourWeekView #week-hours-line .week-hours-says { width: 1fr; }
    YourWeekView.-narrow #week-hours-line { layout: vertical; }
    YourWeekView.-narrow #week-hours-line .week-hours-says { width: 100%; }
    YourWeekView.-narrow #week-keepsake { layout: vertical; }
    YourWeekView.-wide #week-keepsake { layout: vertical; dock: right; width: 46; margin-left: 3; }
    YourWeekView #week-picture { padding-bottom: 1; }
    YourWeekView #week-key { height: auto; color: $text-muted; }
    YourWeekView #week-line { margin-bottom: 1; }
    YourWeekView #week-suggest { width: 100%; margin-bottom: 1; }
    YourWeekView #week-saved { height: auto; color: $text-muted; }
    YourWeekView #week-share { border-top: none; padding: 0; margin-bottom: 1; }
    YourWeekView #week-share > Contents { padding: 1 0 0 2; }
    YourWeekView #week-change { border-top: none; padding: 0; margin-bottom: 1; }
    YourWeekView #week-change Select { width: 22; margin-right: 1; }
    YourWeekView.-narrow #week-change Select { width: 18; }
    YourWeekView Checkbox { margin-right: 2; }
    YourWeekView #week-ticks { height: auto; }
    YourWeekView.-narrow #week-ticks { layout: vertical; }
    YourWeekView #week-helped-line { height: 1; margin-bottom: 1; }
    YourWeekView #week-helped-label { width: 18; height: 1; }
    YourWeekView #week-helped { width: 1fr; max-width: 58; }
    YourWeekView .-chosen {
        text-style: bold; background: $primary; color: $button-color-foreground;
    }
    YourWeekView #week-by { height: auto; color: $text-warning; }
    YourWeekView #week-post { height: 9; max-width: 76; border: round $panel-lighten-2; }
    YourWeekView #week-post:focus { border: round $primary; }
    YourWeekView #week-count { height: auto; color: $text-muted; }
    YourWeekView #week-how { height: auto; color: $text-muted; margin-bottom: 1; }
    YourWeekView #week-next { height: auto; margin-bottom: 1; }
    YourWeekView #week-open { min-width: 16; }
    YourWeekView #week-maker-says { height: auto; color: $text-muted; margin-bottom: 1; }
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
        self.helped = ""
        """What helped most: LinkedIn's *Numbers* says it, when there is something."""
        self.made: maker.Made | None = None
        """What their agent made for this period."""
        self.agent: FleetAgent | None = None
        """Their agent, while it is there."""
        self._met: str | None = None
        """The agent, by its row's id, whose ticks this page has taken or started it with: one that
        goes off since was turned off after that, and is said."""
        self.saved: Path | None = None
        self._own_line = False
        """The line was typed, or left out: no suggestion takes its place."""
        self._edited: dict[tuple[str, str], str] = {}
        """What they edited, by network and voice."""
        self._written = ""
        """The words the page last wrote into the box: any other text there is theirs."""
        self._seen = ""
        """The draft of their agent's that the card here was taken from (``maker.Made.at``)."""
        self._told: object = None
        """The choices last kept for their agent (:meth:`_keep_for_the_agent`)."""
        self._wanted: Wanted | None = None
        """Their last change, until it is kept (a new one each time: the keep compares them)."""
        self._keeping = False
        """A keep is under way: one at a time, so a change has one count and one word said."""
        self._keep_tries = 0
        """Tries of the last change that could not be written (:meth:`_not_kept`)."""
        self._keep_timer: Timer | None = None
        """The next try, when one is due."""
        self._owed = False
        """The last failed keep left something to be said, should no other follow it."""
        self._went_off: dict[str, float] = {}
        """When the page last turned each tick off by itself (``time.monotonic``)."""
        self._asked = 0
        self.set_reactive(YourWeekView.when, when)

    # --- the page ---------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Static(Text(TITLE), id="week-title")
        with Horizontal(id="week-when", classes="week-row"):
            for stem, label, _, _ in WHEN:
                yield Button(label, id=f"week-{stem}", classes="week-when", compact=True)
        yield Static("", id="week-status")
        with Container(id="week-body"):
            with Vertical(id="week-outcomes"):
                yield Static("", id="week-figures")
                yield Static("", id="week-notes")
                yield Static(Text("What got done"), id="week-done-label", classes="week-label")
                yield Static("", id="week-done")
                with Horizontal(classes="week-row"):
                    yield Button("Copy summary", id="week-summary", compact=True)
            with Keepsake(id="week-keepsake"):
                with Vertical(id="week-picture"):
                    yield CardPreview(id="week-card")
                    yield Static(Text(KEY["week"]), id="week-key")
                with Vertical(id="week-yours"):
                    yield from self._compose_yours()
            with Collapsible(title=SHARE_TITLE, id="week-share"):
                yield from self._compose_share()

    def _compose_yours(self) -> ComposeResult:
        yield Static(Text(EDIT_LINE), classes="week-edit")
        yield Input(
            placeholder="(no second line)",
            id="week-line",
            max_length=words.LINE_LIMIT,
            compact=True,
        )
        yield Select[str]([], prompt=PICK, id="week-suggest", compact=True)
        with Horizontal(id="week-keep"):
            yield Button("Save picture", id="week-save", compact=True)
            yield Checkbox(HOURS_LABEL, True, id="week-hours", compact=True)
        yield Static(Text(HOURS_SAYS), classes="week-hours-says")
        yield Static("", id="week-saved")
        yield Button("Show in folder", id="week-show", compact=True)

    def _compose_share(self) -> ComposeResult:
        with Horizontal(classes="week-row"):
            for network in NETWORK_IDS:
                yield Button(
                    places.NETWORKS[network].name,
                    id=f"week-to-{network}",
                    classes="week-network",
                    compact=True,
                )
        with Horizontal(id="week-voices", classes="week-row"):
            for voice in words.VOICES:
                yield Button(
                    words.VOICE_LABELS[voice],
                    id=f"week-voice-{voice}",
                    classes="week-voice",
                    compact=True,
                )
        yield Horizontal(id="week-versions", classes="week-row -empty-row")
        with Horizontal(id="week-helped-line"):
            yield Static(Text("What helped most:"), id="week-helped-label")
            yield Input(placeholder="smaller tasks", id="week-helped", max_length=200, compact=True)
        yield Static(Text(EDIT_WORDS), classes="week-edit")
        yield Static(Text(BY_AGENT), id="week-by")
        yield TextArea("", id="week-post", soft_wrap=True, show_line_numbers=False)
        yield Static("", id="week-count")
        yield Static("", id="week-how")
        with Horizontal(id="week-hours-line"):
            yield Checkbox(HOURS_LABEL, True, id="week-hours-too", compact=True)
            yield Static(Text(HOURS_SAYS), classes="week-hours-says")
        with Horizontal(classes="week-row"):
            yield Button("Open LinkedIn", id="week-open", compact=True)
            yield Button("Copy picture", id="week-copy-picture", compact=True)
        with Horizontal(classes="week-row"):
            yield Button("Copy words", id="week-copy-words", compact=True)
            yield Button("Copy alt text", id="week-copy-alt", compact=True)
        yield Static("", id="week-next")
        with Collapsible(title="Change the picture", id="week-change"):
            yield from self._compose_picture()
        with Horizontal(classes="week-row"):
            yield Button("Make it your own…", id="week-make", compact=True)
            yield Button("See your agent", id="week-agent", compact=True)
        yield Static(Text(MAKER_SAYS), id="week-maker-says")

    def _compose_picture(self) -> ComposeResult:
        with Horizontal(classes="week-row"):
            yield Select[str]([], prompt="First line", id="week-angle", compact=True)
            yield Select[str](
                [(inks.name, key) for key, inks in card.SKIES.items()],
                prompt="Sky: its own",
                id="week-sky",
                compact=True,
            )
        with Horizontal(classes="week-row"):
            for shape, label in card.SHAPE_LABELS.items():
                yield Button(label, id=f"week-shape-{shape}", classes="week-shape", compact=True)
        with Horizontal(id="week-ticks"):
            yield Checkbox("Name my projects", False, id="week-names", compact=True)
            yield Checkbox("rlx's mark", True, id="week-mark", compact=True)

    def on_mount(self) -> None:
        for selector, tip in (
            ("copy-alt", "The card in words, for people who hear it: the picture's alt text."),
            ("names", "Only if you may share them."),
            ("summary", "This page as plain text, with your projects and tasks by name."),
        ):
            self.query_one(f"#week-{selector}").tooltip = tip
        self.query_one("#week-show").display = False
        self._paint_buttons()
        self.query_one("#week-body").display = False

    def on_show(self) -> None:
        self.load_the_period()

    def on_unmount(self) -> None:
        """rlx is closing, with a keep still to be tried again: their agent runs on and reads the
        choices before it, so it is said, not dropped."""
        if self._keep_timer is not None and self._owed:
            _log.warning(NOT_KEPT_AT_QUIT)

    def on_resize(self, event: events.Resize) -> None:
        self.set_class(event.size.width >= WIDE_AT, "-wide")
        narrow = event.size.width < NARROW_UNDER
        if narrow != self.has_class("-narrow"):
            self.set_class(narrow, "-narrow")
            for stem, label, _, _ in WHEN:
                said = SHORT_WHEN.get(stem, label) if narrow else label
                self.query_one(f"#week-{stem}", Button).label = said
        preview = self.query_one(CardPreview)
        preview.most_rows = max(12, min(26, event.size.height - 8))
        self._keep_room(self.query_one(Keepsake).size.height)
        self._paint_outcomes()

    @on(Keepsake.Sized)
    def _keepsake_sized(self, event: Keepsake.Sized) -> None:
        event.stop()
        self._keep_room(event.rows)

    def _keep_room(self, rows: int) -> None:
        """The page is as long as what stands beside the outcomes, its margins too, whatever it
        has grown to; looked at again once the layout has settled, as a resize alone left the page
        a row short on Windows."""
        keepsake = self.query_one(Keepsake)
        margins = keepsake.styles.margin.top + keepsake.styles.margin.bottom
        body = self.query_one("#week-body")
        wanted = max(rows, keepsake.outer_size.height) + margins
        if not self.has_class("-wide"):
            body.styles.min_height = None
        elif body.styles.min_height is None or body.styles.min_height.value != wanted:
            body.styles.min_height = wanted
            self.call_after_refresh(lambda: self._keep_room(keepsake.outer_size.height))

    def action_leave_box(self) -> None:
        """Escape in a box: the keyboard to the next button."""
        self.query_one("#week-save", Button).focus()

    # --- the figures ------------------------------------------------------------------

    def watch_when(self) -> None:
        if self.is_mounted:
            self._paint_buttons()
            self.load_the_period()

    def load_the_period(self) -> None:
        """Read the period's figures: first without the pull requests, so the page is there at
        once; then with them, which asks GitHub and may take a while."""
        _, _, period, back = next(one for one in WHEN if one[0] == self.when)
        self._asked += 1
        asked = self._asked
        if self.week is None:
            self._say_status(f"Reading your {period}…")
        loader = self._loader

        def read_the_period() -> None:
            for use_gh in (False, True):
                try:
                    week = loader(period, back, use_gh)
                except Exception as exc:
                    if not use_gh:
                        why = f"{type(exc).__name__}: {exc}"
                        self._on_ui(self._week_not_loaded, asked, why)
                    return
                there = _agent_there()
                last = _ticks_kept() if there is not None else None
                self._on_ui(self._week_loaded, asked, week, _made_for(week.key), there, last)
                if week.empty:
                    return

        self.run_worker(
            read_the_period, name=LOAD_WORKER, group=LOAD_WORKER, thread=True, exit_on_error=False
        )

    def _on_ui(self, then: Callable[..., object], *args: object) -> bool:
        """``then`` on the UI thread; nothing, and ``False``, once the app has gone."""
        with contextlib.suppress(RuntimeError):
            self.app.call_from_thread(then, *args)
            return True
        return False

    def _week_not_loaded(self, asked: int, why: str) -> None:
        if asked == self._asked and self.is_attached:
            self._say_status(f"Your figures could not be read ({why}).")

    def _week_loaded(
        self,
        asked: int,
        week: Highlight,
        made: maker.Made | None,
        agent: FleetAgent | None,
        last: CardChoices | None = None,
    ) -> None:
        if asked != self._asked or not self.is_attached:
            return
        self.agent = agent
        met = self._met
        if agent is None or last is not None or agent.id != met:
            # Met once its ticks are read: until then the next frame has the page look for them.
            self._met = None if agent is None or last is None else agent.id
        if week.empty:
            self.week = None
            self.query_one("#week-body").display = False
            self._say_status(EMPTY)
            return
        again = self.week is not None and self.week.key == week.key
        self.week = week
        if not again:
            self._edited.clear()
            self._own_line = False
            self.voice = "playful"
            self.saved = None
            self._seen = ""
            self._say_saved("")
            self._say_next("")
        if last is not None:
            self._take_ticks(last, say=met is not None and met == self._met)
        self.made = made
        self._say_status("")
        self.query_one("#week-body").display = True
        offered = words.angles(week)
        keep = self.choices.angle if any(a.key == self.choices.angle for a in offered) else None
        self._set_select("#week-angle", [(a.name, a.key) for a in offered], keep or offered[0].key)
        self.choices = replace(self.choices, angle=keep)
        self._suggest()
        self._paint_outcomes()
        self._paint_versions()
        self._paint_week()

    def _take_ticks(self, last: CardChoices, *, say: bool) -> None:
        """What the picture may show, while their agent makes a card, whatever period the page
        shows: the more private of the page and what was kept for the agent. A tick is turned off
        here, never on: only their own press turns one on. ``say``: the page showed what this
        agent had before, so one that goes off now went off since, out of its sight."""
        ticks = {tick: getattr(self.choices, tick) and getattr(last, tick) for tick in maker.TICKS}
        off = [tick for tick in maker.TICKS if ticks[tick] != getattr(self.choices, tick)]
        if any(ticks[tick] != getattr(last, tick) for tick in maker.TICKS):
            # This page is the more private: what was kept follows it, whatever this page last
            # kept (before a card was made, its keep kept nothing) and wherever its ticks came
            # from, a press or a page's defaults. A page and the agent's way out never differ.
            self._told = None
        self._set_ticks(dict.fromkeys(off, False))
        self._went_off |= dict.fromkeys(off, time.monotonic())
        if say and off:
            self._say_off(off)

    def _set_ticks(self, ticks: Mapping[str, Any]) -> None:
        """``ticks`` (``maker.TICKS``) as the page's own, with no press made of it. No other box is
        written: a press of one may have changed it, and be still on its way to the page."""
        self.choices = replace(self.choices, **ticks)
        with self.prevent(Checkbox.Changed):
            for tick, ticked in ticks.items():
                for box in HOURS_TICKS if tick == "hours" else (tick,):
                    self.query_one(f"#week-{box}", Checkbox).value = ticked

    def _shown(self) -> object:
        """What the page shows of what is kept for their agent, to tell a change by."""
        return (None if self.week is None else self.week.key, self.choices, self._seen)

    def _keep_for_the_agent(self, *, pressed: str | None = None) -> None:
        """The page as it is now, kept where the agent's way out reads it (``maker.page_now``);
        ``pressed``: the tick their press changed (``maker.TICKS``). Whether a card is being made
        is ``page_now``'s to say, never this page's memory of an agent: another window may have
        started one since this page last looked."""
        week, now = self.week, self._shown()
        if week is None or (now == self._told and not pressed):
            return
        self._told = now
        presses = {} if self._wanted is None else dict(self._wanted.presses)
        if pressed is not None:
            presses[pressed] = time.time()
        self._wanted = Wanted(week, presses)
        self._keep_tries = 0  # a change has tries of its own
        self._keep_what_is_wanted()

    def _keep_what_is_wanted(self) -> None:
        """Keep it now, unless a keep is under way, which takes the last change with it."""
        if self._keep_timer is not None:
            self._keep_timer.stop()
            self._keep_timer = None
        if self._keeping or self._wanted is None:
            return
        self._keeping = True
        self.run_worker(
            self._write_what_is_wanted,
            name=KEEP_WORKER,
            group=KEEP_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _write_what_is_wanted(self) -> None:
        """Off the UI thread: the page as it is when this runs, and again for as long as it was
        changed meanwhile, so that what is kept last is the latest.

        A press that turns a tick on goes with one write, and is not tried again: it could land
        after a later one that took the tick off in another window and could not be written
        either, and no file would say so. A write refused at one press is refused for every tick
        turned on in it: they are all for the one file. A press that turns a tick off is tried
        again, as it can show nobody anything."""
        spent: dict[str, float] = {}  # presses that are not tried again: kept, or turned on
        asked: set[str] = set()  # the ticks turned on by any of the writes made here
        while (wanted := self._wanted) is not None:
            card, choices, seen = self.week or wanted.card, self.choices, self._seen
            change = wanted.without(spent)
            turned_on = {tick: at for tick, at in change.presses.items() if getattr(choices, tick)}
            reads: CardChoices | None = None
            failed: Exception | None = None
            try:
                for tick, at in change.ticks():
                    reads = maker.page_now(card, choices, seen=seen, pressed=tick, at=at)
            except Exception as exc:
                failed = exc
                with contextlib.suppress(Exception):
                    reads = maker.ticks_kept()
            spent |= turned_on if failed is not None else change.presses
            asked |= turned_on.keys()
            if wanted is not self._wanted:
                continue
            lost = reads is not None and any(
                getattr(choices, tick) and not getattr(reads, tick) for tick in asked
            )
            if failed is None:
                if not self._on_ui(self._kept, wanted, spent, reads, lost) and lost:
                    _log.warning(NOT_KEPT_AT_QUIT)
                return
            left = wanted.without(spent)
            try:
                # A tick taken off is owed while an older press of it, in another window, may
                # still land, though the agent reads it off now: no file says it was taken off.
                owed = any(
                    time.time() - at < maker.TURNS_ON_FOR + maker.KEEP_WAIT
                    for at in left.presses.values()
                ) or not all(
                    maker.page_kept(card, choices, seen=seen, pressed=tick, at=at)
                    for tick, at in left.ticks()
                )
            except Exception:  # it cannot be told: taken for a choice that did not get there
                owed = True
            # Another window's write past the wait, and a disk that refused, may pass: no other
            # failure is mended by waiting.
            again = isinstance(failed, OSError)
            told = self._on_ui(self._not_kept, wanted, spent, reads, lost, again, owed)
            if not told and (owed or lost):
                _log.warning(NOT_KEPT_AT_QUIT)
            return

    def _kept(
        self, wanted: Wanted, spent: Mapping[str, float], reads: CardChoices | None, lost: bool
    ) -> None:
        """A keep that was written; ``reads``, and ``lost``, as :meth:`_not_kept`."""
        self._keeping = False
        if not self.is_attached:  # on its way here as the page went
            if lost:
                _log.warning(NOT_KEPT_AT_QUIT)
            return
        changed = wanted is not self._wanted  # as it landed
        self._let_go(spent, reads)
        if changed:
            self._keep_what_is_wanted()
        else:
            self._wanted = None

    def _not_kept(
        self,
        wanted: Wanted,
        spent: Mapping[str, float],
        reads: CardChoices | None,
        lost: bool,
        again: bool,
        owed: bool,
    ) -> None:
        """A keep that could not be written. ``reads``: what their agent reads, and ``lost``: a
        tick turned on is not on in it. ``again``: the keep is tried again shortly, a few times,
        so that a tick taken off never quietly differs from what reaches the agent. Past the last,
        or when no try would help, the page says so, once, if anything is ``owed``: the agent
        reads other than the page shows, or a tick was taken off so lately that an older press,
        of another window's, could turn it on again. Then it is given up, its presses too. Their
        next change keeps the page as it is by then, which still turns off whatever the page shows
        off."""
        self._keeping = False
        if not self.is_attached:  # on its way here as the page went
            if owed or lost:
                _log.warning(NOT_KEPT_AT_QUIT)
            return
        changed = wanted is not self._wanted  # as it failed
        self._let_go(spent, reads)
        if changed:
            self._keep_what_is_wanted()
            return
        self._keep_tries += 1
        if again and self._keep_tries < KEEP_TRIES:
            self._owed = owed
            self._keep_timer = self.set_timer(KEEP_AGAIN, self._keep_what_is_wanted)
            return
        self._wanted = self._told = None
        if owed:
            self.app.notify(NOT_KEPT, severity="warning", timeout=12, markup=False)

    def _let_go(self, spent: Mapping[str, float], reads: CardChoices | None) -> None:
        """The presses in ``spent`` are not tried again, by this change or a later one; then the
        page follows what their agent ``reads``."""
        if self._wanted is not None:
            self._wanted = self._wanted.without(spent)
        if reads is not None:
            self._follow(reads)

    def _follow(self, reads: CardChoices) -> None:
        """A tick the page shows on and their agent ``reads`` off is off here too, and said, once:
        the page never shows more than the agent has. Not one they pressed since, whose keep is
        still to come."""
        waiting = {} if self._wanted is None else self._wanted.presses
        off = [
            tick
            for tick in maker.TICKS
            if getattr(self.choices, tick) and not getattr(reads, tick) and tick not in waiting
        ]
        if not off:
            return
        self._set_ticks(dict.fromkeys(off, False))
        self._went_off |= dict.fromkeys(off, time.monotonic())
        if self._told is not None:
            self._told = self._shown()  # nothing new for the agent in that
        # Else a change was given up, and the page is still to be kept whole: it is, as it paints.
        self._paint_week()
        self._say_off(off)

    def _say_off(self, ticks: Iterable[str]) -> None:
        self.app.notify(off_for_the_agent(ticks), severity="warning", timeout=12, markup=False)

    def look_again(self, agent: FleetAgent) -> None:
        """One frame of the app's with their ``agent`` in it, again: what it reads may have been
        turned off since in another window, whose press can land long after one made here. Off the
        UI thread; not while this page is out of sight, as it reads its period again when shown."""
        if self.week is None or self._keeping or not self.is_on_screen:
            return
        if self.agent is None or self.agent.id != agent.id:  # the page's own read of it failed
            self.agent = agent
            self._paint_versions()
            self._paint_buttons()
        shown = self.choices

        def look() -> None:
            reads = _ticks_kept()
            if reads is not None:
                self._on_ui(self._looked, agent.id, shown, reads)

        self.run_worker(look, name=LOOK_WORKER, group=LOOK_WORKER, thread=True, exit_on_error=False)

    def _looked(self, theirs: str, shown: CardChoices, reads: CardChoices) -> None:
        """``reads`` is older than any change made since the look, even one made and unmade, which
        ``shown`` is then no longer the page's own of: the next look sees to those."""
        if not self.is_attached or self._keeping or shown is not self.choices:
            return
        if self.agent is None or self.agent.id != theirs:
            return
        if self._met == theirs:
            self._follow(reads)
            return
        # The read of the period that was to meet this agent failed, or is still to come.
        self._met = theirs
        self._take_ticks(reads, say=False)
        self._paint_week()

    def _set_select(
        self, selector: str, options: list[tuple[str, str]], value: str | None = None
    ) -> None:
        select = self.query_one(selector, Select)
        with self.prevent(Select.Changed):
            select.set_options(options)
            if value is None:
                select.clear()
            else:
                select.value = value

    def _say_status(self, said: str) -> None:
        line = self.query_one("#week-status", Static)
        line.update(Text(said))
        line.display = bool(said)

    # --- painting ---------------------------------------------------------------------

    def _paint_outcomes(self) -> None:
        week = self.week
        if week is None:
            return
        roomy = not self.has_class("-narrow")
        self.query_one("#week-figures", Static).update(figures_text(week, roomy))
        notes = words.notes_for(week)
        line = self.query_one("#week-notes", Static)
        line.update(Text("\n".join(notes)))
        line.display = bool(notes)
        self.query_one("#week-done", Static).update(done_text(week, roomy))
        for selector in ("#week-done-label", "#week-done"):
            self.query_one(selector).display = bool(week.done)

    def _angle(self, week: Highlight) -> words.Angle:
        offered = words.angles(week)
        return next((a for a in offered if a.key == self.choices.angle), offered[0])

    def _suggest(self) -> None:
        """The dropdown's lines, from this period's figures; the first of them is the line, unless
        the person has said their own."""
        if self.week is None:
            return
        offered = words.suggestions(self.week, self._angle(self.week).key)
        if not self._own_line and all(one.line != self.choices.line for one in offered):
            self._write_line(offered[0].line if offered else "")
        line = self.choices.line
        options = [(one.line, one.key) for one in offered if one.line != line]
        if line.strip():
            options.append((NO_LINE_LABEL, NO_LINE))
        self._set_select("#week-suggest", options)

    def _write_line(self, line: str) -> None:
        """``line`` into the box and onto the card, as no typing of theirs."""
        with self.prevent(Input.Changed):
            self.query_one("#week-line", Input).value = line
        self.choices = replace(self.choices, line=line)

    def version(self) -> maker.Version | None:
        """The agent's version chosen among the voices, if one is."""
        if self.made is None or not self.voice.startswith(MADE):
            return None
        at = int(self.voice.removeprefix(MADE)) - 1
        return self.made.versions[at] if at < len(self.made.versions) else None

    def words_for(self) -> str:
        """The box's text for the network and voice chosen: theirs if they edited it."""
        edited = self._edited.get((self.network, self.voice))
        if edited is not None or self.week is None:
            return edited or ""
        version = self.version()
        if version is not None:
            return version.text(self.network)
        voice: Voice = next((v for v in words.VOICES if v == self.voice), "playful")
        return words.post(
            self.week,
            self.network,
            voice,
            line=self.choices.line,
            helped=self.helped,
            names=self.choices.names,
            hours=self.choices.hours,
            mark=self.choices.mark,
        )

    def _paint_week(self) -> None:
        """The card, the words and the buttons, as the choices are now."""
        if self.week is None:
            return
        preview = self.query_one(CardPreview)
        preview.week, preview.shape, preview.choices = self.week, self.shape, self.choices
        self._written = self.words_for()
        box = self.query_one("#week-post", TextArea)
        if box.text != self._written:
            with self.prevent(TextArea.Changed):
                box.load_text(self._written)
        self._paint_buttons()
        self._paint_count()
        self._keep_for_the_agent()

    def _paint_buttons(self) -> None:
        for button in self.query(Button):
            stem = (button.id or "").removeprefix("week-")
            button.set_class(
                stem in (self.when, f"shape-{self.shape}", f"to-{self.network}")
                or self.voice in (button.name, stem.removeprefix("voice-")),
                "-chosen",
            )
        place = places.NETWORKS[self.network]
        self.query_one("#week-open", Button).label = f"Open {place.name.split()[0]}"
        self.query_one("#week-how", Static).update(Text(place.how))
        offered = words.voices_for(self.network)
        self.query_one("#week-voice-numbers").display = "numbers" in offered
        numbers = self.network == "linkedin" and self.voice == "numbers"
        self.query_one("#week-helped-line").display = numbers
        self.query_one("#week-by").display = self.version() is not None
        key = self.query_one("#week-key", Static)
        key.display = self.choices.hours and self.week is not None and self.week.agent_hours > 0
        key.update(Text(KEY["week" if self.week is None else self.week.period]))
        self.query_one("#week-make").display = self.agent is None
        self.query_one("#week-agent").display = self.agent is not None

    def _paint_count(self) -> None:
        """What is left to write, once it is close; what is over, always; and what to check in an
        agent's version."""
        place = places.NETWORKS[self.network]
        room = places.left(self.network, self.query_one("#week-post", TextArea).text)
        said = []
        if room < 0:
            said.append(f"{-room} too many for {place.name}")
        elif room < max(40, place.limit // 10):
            said.append(f"{room} left")
        if self.version() is not None and self.made is not None and self.made.check:
            said.append(f"Check: {'; '.join(self.made.check)}")
        line = self.query_one("#week-count", Static)
        line.update(Text(". ".join(said)))
        line.display = bool(said)
        self.query_one("#week-open", Button).disabled = room < 0

    def _paint_versions(self) -> None:
        """One voice a version of their agent's, on a row of their own."""
        row = self.query_one("#week-versions")
        row.remove_children()
        versions = () if self.made is None else self.made.versions
        row.mount_all(
            Button(
                version.name,
                name=f"{MADE}{at}",
                classes="week-voice week-version",
                compact=True,
            )
            for at, version in enumerate(versions, start=1)
        )
        row.set_class(not versions, "-empty-row")
        says = self.query_one("#week-maker-says", Static)
        there = AT_WORK if self.made is None else ASK_IT
        said = MAKER_SAYS if self.agent is None else there
        says.update(Text(said))

    # --- the choices ------------------------------------------------------------------

    @on(Button.Pressed, ".week-when")
    def _when_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.when = (event.button.id or "").removeprefix("week-")

    @on(Input.Changed, "#week-line")
    def _line_typed(self, event: Input.Changed) -> None:
        event.stop()
        self._own_line = True
        self.choices = replace(self.choices, line=event.value)
        self._suggest()
        self._paint_week()

    @on(Select.Changed, "#week-suggest")
    def _line_picked(self, event: Select.Changed) -> None:
        event.stop()
        if self.week is None or not isinstance(event.value, str):
            return
        offered = words.suggestions(self.week, self._angle(self.week).key)
        line = next((one.line for one in offered if one.key == event.value), "")
        self._own_line = event.value == NO_LINE
        self._write_line(line)
        self._suggest()
        self._paint_week()

    @on(Input.Changed, "#week-helped")
    def _helped(self, event: Input.Changed) -> None:
        event.stop()
        self.helped = event.value
        self._paint_week()

    @on(Select.Changed, "#week-angle")
    def _angle_chosen(self, event: Select.Changed) -> None:
        event.stop()
        angle = event.value if isinstance(event.value, str) else None
        self.choices = replace(self.choices, angle=angle)
        self._suggest()  # a line the first one says now is no second
        self._paint_week()

    @on(Select.Changed, "#week-sky")
    def _sky_chosen(self, event: Select.Changed) -> None:
        event.stop()
        sky: Sky | None = next((key for key in card.SKIES if key == event.value), None)
        self.choices = replace(self.choices, sky=sky)
        self._paint_week()

    @on(Button.Pressed, ".week-shape")
    def _shape_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        wanted = (event.button.id or "").removeprefix("week-shape-")
        self.shape = next((shape for shape in card.SIZES if shape == wanted), self.shape)
        self._paint_week()

    @on(Checkbox.Changed)
    def _ticked(self, event: Checkbox.Changed) -> None:
        event.stop()
        field = (event.checkbox.id or "").removeprefix("week-")
        if field in HOURS_TICKS:
            field = "hours"
        went_off = self._went_off.get(field)
        if event.value and went_off is not None and time.monotonic() - went_off < OFF_STAYS_FOR:
            self._set_ticks({field: False})  # it went as they pressed it, to turn it off
            return
        if field == "hours":
            with self.prevent(Checkbox.Changed):
                for tick in HOURS_TICKS:
                    self.query_one(f"#week-{tick}", Checkbox).value = event.value
            self.choices = replace(self.choices, hours=event.value)
        elif field == "names":
            self.choices = replace(self.choices, names=event.value)
        elif field == "mark":
            self.choices = replace(self.choices, mark=event.value)
        if field in maker.TICKS:
            self._keep_for_the_agent(pressed=field)
        self._paint_week()

    @on(Button.Pressed, ".week-network")
    def _network_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        wanted = (event.button.id or "").removeprefix("week-to-")
        self.network = next((one for one in NETWORK_IDS if one == wanted), self.network)
        network = self.network

        def choose() -> None:
            if _agent_there() is not None:  # the store says, as another window may have started it
                maker.chose(network)

        self.run_worker(
            choose, name=PLACE_WORKER, group=PLACE_WORKER, thread=True, exit_on_error=False
        )
        self.shape = places.NETWORKS[self.network].shape
        if self.voice in words.VOICES and self.voice not in words.voices_for(self.network):
            self.voice = "playful"
        self._say_next("")
        self._paint_week()

    @on(Button.Pressed, ".week-voice")
    def _voice_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.voice = event.button.name or (event.button.id or "").removeprefix("week-voice-")
        if self.version() is not None:
            self._take_the_agents_card()
        self._paint_week()

    def _take_the_agents_card(self) -> None:
        """The card as their agent made it, with a version of its."""
        made = self.made
        if made is None or self.week is None:
            return
        self.choices = maker.card_choices(made, self.choices)
        self._seen = made.at
        self._own_line = True
        self._write_line(made.line)
        if self.network != "instagram":
            self.shape = made.shape
        for selector, value in (("#week-angle", made.first_line), ("#week-sky", made.sky)):
            with self.prevent(Select.Changed):
                self.query_one(selector, Select).value = value
        self._suggest()

    @on(TextArea.Changed, "#week-post")
    def _typed(self, event: TextArea.Changed) -> None:
        event.stop()
        if event.text_area.text != self._written:
            self._edited[(self.network, self.voice)] = event.text_area.text
        self._paint_count()

    # --- what it gives, each on its own click -----------------------------------------

    @on(Button.Pressed, "#week-summary")
    def _summary_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if self.week is not None:
            said = words.summary(self.week)
            copy_and_tell(self.app, said, "Summary copied.", sent="the summary")

    @on(Button.Pressed, "#week-save")
    def _save_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self._draw(self._saved, places.save_picture)

    @on(Button.Pressed, "#week-show")
    def _show_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        file = self.saved
        if file is None:
            return

        def show_the_file() -> None:
            if not folders.show_in_folder(file):
                self._on_ui(
                    self._say_saved,
                    f"No folder can be opened from here. It is at {folders.as_read(file)}",
                )

        self.run_worker(
            show_the_file, name=SHOW_WORKER, group=SHOW_WORKER, thread=True, exit_on_error=False
        )

    def _draw(self, then: Callable[[object], None], use: Callable[[bytes, str], object]) -> None:
        """Draw the card at its full size and hand it to ``use``, off the UI thread; ``then`` is
        told what came of it, an error included."""
        week, shape, choices = self.week, self.shape, self.choices
        if week is None:
            return

        def draw_the_card() -> None:
            try:
                png = card.draw_card(week, shape, choices)
                result: object = use(png, places.picture_name(week, shape))
            except Exception as exc:  # a full disk, a folder that cannot be written
                result = exc
            self._on_ui(then, result)

        self.run_worker(
            draw_the_card,
            name=PICTURE_WORKER,
            group=PICTURE_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _saved(self, result: object) -> None:
        if isinstance(result, Path):
            self.saved = result
            self._say_saved(f"Saved to {folders.as_read(result)}")
            self.query_one("#week-show").display = folders.can_show()
        else:
            self._say_saved(f"The picture could not be saved ({result}).")

    def _say_saved(self, said: str) -> None:
        if self.is_attached:
            self.query_one("#week-saved", Static).update(Text(said))
            if not said:
                self.query_one("#week-show").display = False

    @on(Button.Pressed, "#week-copy-picture")
    def _copy_picture_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self._draw(self._copied, places.copy_picture)

    def _copied(self, result: object) -> None:
        self._say_next(
            "Picture copied. Paste it anywhere: a post, a group chat."
            if result is True
            else "The picture could not be copied from here. Save picture keeps it as a file."
        )

    def _post_text(self) -> str:
        return self.query_one("#week-post", TextArea).text

    def _copy_the_words(self) -> None:
        copy_and_tell(self.app, self._post_text(), "Words copied.", sent="the words")

    @on(Button.Pressed, "#week-copy-words")
    def _copy_words_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self._copy_the_words()

    @on(Button.Pressed, "#week-copy-alt")
    def _copy_alt_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if self.week is not None:
            said = words.alt_text(
                self.week,
                line=self.choices.line,
                angle=self._angle(self.week),
                hours=self.choices.hours,
            )
            copy_and_tell(self.app, said, "Alt text copied.", sent="the alt text")

    @on(Button.Pressed, "#week-open")
    def _open_pressed(self, event: Button.Pressed) -> None:
        """The place opened (``places.take_to``), on this click: the picture on the clipboard, the
        words in the page. They paste it and they post."""
        event.stop()
        network, text = self.network, self._post_text()
        self._draw(self._taken, lambda png, name: places.take_to(network, text, png, name))

    def _taken(self, result: object) -> None:
        if not isinstance(result, places.Opened):
            self._say_next(f"That did not work ({result}).")
            return
        if result.words_wanted:
            self._copy_the_words()
        self._say_next(result.said(self.network))
        self._remember()

    def _remember(self) -> None:
        """The count of *Not now* starts over; kept on this machine alone."""
        self.run_worker(
            state.shared,
            name=REMEMBER_WORKER,
            group=REMEMBER_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _say_next(self, said: str) -> None:
        if self.is_attached:
            line = self.query_one("#week-next", Static)
            line.update(Text(said))
            line.display = bool(said)

    # --- Make it your own -------------------------------------------------------------

    @on(Button.Pressed, "#week-make")
    def _make_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if self.week is not None:
            self.app.push_screen(MakeItYourOwnScreen(self.week, self.choices), self._maker_started)

    def _maker_started(self, agent: FleetAgent | None) -> None:
        if agent is None:
            return
        self.agent, self.made, self._met = agent, None, agent.id
        if self.voice.startswith(MADE):
            self.voice = "playful"
        self._paint_versions()
        self._paint_week()
        self.post_message(MakerStarted())

    @on(Button.Pressed, "#week-agent")
    def _agent_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if self.agent is not None:
            self.post_message(AgentSelected(self.agent.project_id, self.agent.id))

    def agent_seen(self, agent: FleetAgent | None) -> None:
        """Their agent of Your week as the app's last frame lists it, whichever window started it:
        a page that did not start it learns of it here, and reads its period again, so that its
        ticks are what was kept for the agent and its versions are there."""
        if (None if agent is None else agent.id) == (None if self.agent is None else self.agent.id):
            return
        self.agent = agent
        if agent is not None and self.week is not None:
            self.load_the_period()
            return
        self._paint_versions()
        self._paint_buttons()

    def made_came(self) -> None:
        """Their agent handed something in: shown now, the first of its versions chosen, unless the
        period on the page is another."""
        week = self.week
        if week is None:
            return
        made = _made_for(week.key)
        if made is None or made == self.made:
            return
        self.made = made
        for key in [key for key in self._edited if key[1].startswith(MADE)]:
            del self._edited[key]
        self.voice = f"{MADE}1"
        self._take_the_agents_card()
        self._paint_versions()
        self._paint_week()
        self.query_one("#week-share", Collapsible).collapsed = False


def _ticks_kept() -> CardChoices | None:
    try:
        return maker.ticks_kept()
    except OSError:  # not now: the app's next frame has the page look again
        return None


def _made_for(key: str) -> maker.Made | None:
    try:
        return maker.made_for(key)
    except OSError:  # nothing to show yet: read again with the period
        return None


def _agent_there() -> FleetAgent | None:
    try:
        return maker.at_work()
    except Exception:  # the store is locked: the app's next frame tells the page (look_again)
        return None


class MakeItYourOwnScreen(ModalScreen[FleetAgent | None]):
    """*Make it your own*: what will happen, everything the agent is given, and which account it
    runs on. *Start* starts it, and the dialog closes with it; nothing has to be typed."""

    DEFAULT_CSS = """
    MakeItYourOwnScreen { align: center middle; }
    MakeItYourOwnScreen > VerticalScroll { width: 78; max-width: 96%; height: auto;
                                           max-height: 96%; border: round $primary;
                                           background: $surface; padding: 1 2; }
    MakeItYourOwnScreen Static { height: auto; margin-bottom: 1; }
    MakeItYourOwnScreen #make-title { text-style: bold; }
    MakeItYourOwnScreen #make-given { color: $text-muted; }
    MakeItYourOwnScreen #make-buttons { height: auto; }
    MakeItYourOwnScreen #make-buttons Button { margin-right: 2; }
    """
    BINDINGS: ClassVar = [Binding("escape", "cancel", "cancel")]
    AUTO_FOCUS = "#make-start"

    WHAT = (
        "rlx starts an agent of yours. From how you use rlx, it picks the card's look and writes "
        "three versions of the words, then waits in the sidebar for changes you ask for. It opens "
        "nothing by itself and never posts: to have it open a page for you, type to it, on its "
        "own, \u201cpost it on LinkedIn\u201d."
    )

    def __init__(self, week: Highlight, choices: CardChoices) -> None:
        super().__init__()
        self.week = week
        self.choices = choices

    def compose(self) -> ComposeResult:
        with VerticalScroll():
            yield Static(Text(f"Make it your own: {self.week.label}"), id="make-title")
            yield Static(Text(self.WHAT), id="make-what")
            yield Static(self.given_text(), id="make-given")
            yield Static(Text(self.where("An agent of yours")), id="make-where")
            with Horizontal(id="make-buttons"):
                yield Button("Start", id="make-start", variant="primary", compact=True)
                yield Button("Cancel", id="make-cancel", compact=True)

    def given_text(self) -> Text:
        """Everything it is given, as a list."""
        text = Text("It is given this about your use of rlx, and nothing more of it:")
        for label, value in maker.given(self.week, names=self.choices.names):
            text.append(f"\n  {label}: ")
            text.append(value, style="bold")
        if not self.choices.names and self.week.projects:
            text.append("\nNo project is named: Name my projects is off.")
        return text

    def where(self, who: str) -> str:
        return (
            f"It runs as {who}, with your own instructions file if you have one and what that "
            "agent is told in every session (your system, its folder, the account's email), in a "
            "folder rlx keeps for it: Start marks that folder as trusted on that account. All of "
            "it goes to its provider, as any prompt does. It takes a few minutes and a little of "
            "that account's allowance."
        )

    def on_mount(self) -> None:
        """Which agent, on which account: looked up off the UI thread."""

        def look_up() -> None:
            self._on_ui(self._found, maker.runs_on())

        self.run_worker(
            look_up, name=ACCOUNT_WORKER, group=ACCOUNT_WORKER, thread=True, exit_on_error=False
        )

    def _found(self, who: str) -> None:
        if self.is_attached:
            self.query_one("#make-where", Static).update(Text(self.where(who)))

    def _on_ui(self, then: Callable[..., object], *args: object) -> None:
        with contextlib.suppress(RuntimeError):
            self.app.call_from_thread(then, *args)

    def action_cancel(self) -> None:
        if not self.query_one("#make-start", Button).disabled:
            self.dismiss(None)

    @on(Button.Pressed, "#make-cancel")
    def _cancel_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_cancel()

    @on(Button.Pressed, "#make-start")
    def _start_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        for selector in ("#make-start", "#make-cancel"):
            self.query_one(selector, Button).disabled = True
        self.query_one("#make-where", Static).update(Text("Starting your agent…"))
        week, choices = self.week, self.choices

        def start_the_agent() -> None:
            try:
                receipt = maker.start(week, choices)
            except (maker.MakerError, fleet_service.FleetError, OSError) as exc:
                self._on_ui(self._not_started, str(exc))
                return
            self._on_ui(self._started, receipt.agent)

        self.run_worker(
            start_the_agent,
            name=MAKER_WORKER,
            group=MAKER_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _started(self, agent: FleetAgent) -> None:
        if self.is_attached and self.is_current:
            self.dismiss(agent)

    def _not_started(self, why: str) -> None:
        if not self.is_attached:
            return
        for selector in ("#make-start", "#make-cancel"):
            self.query_one(selector, Button).disabled = False
        self.query_one("#make-where", Static).update(Text(f"It could not be started: {why}"))
