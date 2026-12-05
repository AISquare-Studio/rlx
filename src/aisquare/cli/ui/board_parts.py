"""The parts of the board's layout (B2, the board revamp): what ``cli.ui.board`` composes.

``board.BoardPanel`` lays them out and owns their data; each part here only draws what it is
handed and says what was picked. Every part a person can click names the key that does the
same (``board_key``): the board has a key for every click (B2's spec, and its test).
"""

from __future__ import annotations

from typing import ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Button, Static

WORK = "work"
STREAM = "stream"
PANES: tuple[str, str] = (WORK, STREAM)
"""The two halves of the board that share one column below ``board.WIDE_FROM``."""


class SwitchButton(Button, can_focus=False):
    """A half of :class:`BoardSwitch`: clicked, not tabbed to — ``b`` is its key."""

    board_key: ClassVar[str] = "b"


class BoardSwitch(Horizontal):
    """Below ``board.WIDE_FROM`` columns Work and the Stream share one column: this line says
    which shows, and switches to the other (``b``, or a click on its name)."""

    # The half that shows: bold, on a low wash of the theme's primary (#99); the other half,
    # the name to press, not bold. Both in Textual's automatic black or white, which reads on
    # either ground, faded or not (solarized's own text was 3.4:1 on the wash, and $text-muted
    # 3.6:1 to 4.4:1 on asq's faded side: #99's tester). It was reverse video, the text colour
    # as a solid fill, which the owner found too loud on the board. A terminal theme (:ansi)
    # draws no wash, so there the shown half is underlined too: a thin marker (#99's review).
    DEFAULT_CSS = """
    BoardSwitch { height: 1; }
    BoardSwitch Static { width: auto; height: 1; color: $text-muted; }
    BoardSwitch SwitchButton { min-width: 0; margin: 0 1 0 0; }
    BoardSwitch SwitchButton.-style-default { color: $text; text-style: none; }
    BoardSwitch SwitchButton.-shown { text-style: bold; background: $primary 15%; }
    BoardSwitch SwitchButton.-shown:ansi { text-style: bold underline; }
    """
    board_key: ClassVar[str] = "b"

    class Picked(Message):
        """A half's name was clicked: show it."""

        def __init__(self, pane: str) -> None:
            self.pane = pane
            super().__init__()

    def compose(self) -> ComposeResult:
        yield SwitchButton("Work", id="switch-work", compact=True)
        yield SwitchButton("Stream", id="switch-stream", compact=True)
        yield Static(Text("b switches", style="dim"), id="switch-tail")

    def show(self, pane: str) -> None:
        for name in PANES:
            self.query_one(f"#switch-{name}", SwitchButton).set_class(name == pane, "-shown")

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.post_message(self.Picked((event.button.id or "").removeprefix("switch-")))


LANE_ROWS = 5
"""The rows the needs-you lane shows at first; more items are counted on its last row, which
expands it (its key or a click)."""
LANE_MAX = 9
"""The rows an expanded lane shows, one per key ``1`` to ``9``; past them, a count alone."""


class LaneRow(Static):
    """One thing that needs the person: its key, its glyph, its text and what the key does."""

    DEFAULT_CSS = """
    LaneRow { height: 1; text-wrap: nowrap; text-overflow: ellipsis; }
    LaneRow:hover { background: $boost; }
    """

    def __init__(self, index: int) -> None:
        super().__init__("", id=f"lane-{index}")
        self.index = index
        self.board_key = str(index + 1)
        """The key that does what a click on this row does (``1`` for the first)."""

    def on_click(self) -> None:
        self.post_message(NeedsYouLane.Picked(self.index))


class NeedsYouLane(Vertical):
    """What needs the person, one row each (B2): its text and its action, by key or click."""

    DEFAULT_CSS = """
    NeedsYouLane { height: auto; max-height: 11; padding: 0 1; }
    NeedsYouLane #lane-lead { height: 1; }
    """

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self.expanded = False
        """``+ N more`` was picked: up to :data:`LANE_MAX` rows, until the items fit again."""
        self.drawn = 0
        """How many items the rows show: only those act, by key or click (review of #573)."""
        self.more_row: int | None = None
        """The row that counts the items not drawn, or ``None``."""

    class Picked(Message):
        """A row was clicked, or its key pressed: act on item ``index``."""

        def __init__(self, index: int) -> None:
            self.index = index
            super().__init__()

    def compose(self) -> ComposeResult:
        yield Static("", id="lane-lead")
        for index in range(LANE_MAX):
            yield LaneRow(index)

    def show(self, lead: Text, items: list[Text]) -> None:
        """``lead`` on the first row, then one row per item drawn; past the rows there is room
        for, the last counts the rest (and expands the lane, until it is expanded)."""
        self.query_one("#lane-lead", Static).update(lead)
        if len(items) <= LANE_ROWS:
            self.expanded = False  # they fit again: the lane folds back
        rows = list(self.query(LaneRow))
        room = LANE_MAX if self.expanded else LANE_ROWS
        listed = items if len(items) <= room else items[: room - 1]
        self.drawn = len(listed)
        self.more_row = None
        for row, item in zip(rows, listed, strict=False):
            row.update(Text.assemble((f"{row.board_key}  ", "bold cyan"), item))
            row.display = True
        if len(items) > room:
            self.more_row = room - 1
            more = rows[self.more_row]
            count = Text(f"   + {len(items) - len(listed)} more", style="dim")
            if not self.expanded:
                count = Text.assemble(
                    (f"{more.board_key}  ", "bold cyan"), count, (" — shows them", "dim")
                )
            more.update(count)
            more.display = True
            listed = [*listed, Text("")]
        for row in rows[len(listed) :]:
            row.display = False
