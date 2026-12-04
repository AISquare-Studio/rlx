"""The parts of the board's layout (B2, the board revamp): what ``cli.ui.board`` composes.

``board.BoardPanel`` lays them out and owns their data; each part here only draws what it is
handed and says what was picked. Every part a person can click names the key that does the
same (``board_key``): the board has a key for every click (B2's spec, and its test).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import ClassVar

from rich.cells import cell_len
from rich.text import Text
from textual import on
from textual.app import ComposeResult, RenderResult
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


LABEL_MIN = 5
"""The fewest cells :func:`fit_label` cuts a name to (``co…-1``): any shorter names nobody."""


def fit_label(label: str, cells: int) -> str:
    """``label`` in at most ``cells`` cells: whole when it fits, else cut in its middle with an
    ellipsis, so its role (``coder-``) and what tells it from its siblings (``-2``, a spawn's
    dice words) both stay. Never under :data:`LABEL_MIN` cells (``cells`` asks for less): a
    name that short is never cut, so it never takes an ellipsis that cuts nothing (#7544)."""
    if cell_len(label) <= max(cells, LABEL_MIN):
        return label
    room = max(cells, LABEL_MIN) - 1  # the ellipsis takes one
    tail = room // 2
    head = room - tail
    return f"{label[:head]}…{label[len(label) - tail :]}"


@dataclass(frozen=True)
class NeedRow:
    """A lane row about one agent's need, kept in its parts so the row is drawn to its width
    (:func:`fit_need`): its glyph, the agent's name as the left pane gives it, the rest of its
    sentence (what happened and the one thing to do), and what the row's key does. And
    ``short``, the rest without what the action is for (``needs.short_said``), for a lane too
    narrow for the whole sentence; ``None`` when it has none. ``ink``: the glyph's style, the
    needs-you dot's theme ink (OA3), or none for a glyph with colours of its own."""

    glyph: str
    label: str
    rest: str
    key: str
    short: str | None = None
    ink: str = ""

    def whole(self) -> Text:
        """The row as it is said, whatever its width."""
        return Text.assemble(
            (self.glyph, self.ink), " ", (f"{self.label}{self.rest}", "bold"), (self.key, "dim")
        )


def fit_need(lead: Text, need: NeedRow, width: int) -> Text:
    """``lead`` (the row's key: ``1``) and ``need`` in ``width`` cells, the one thing to do
    never cut (#7491): the whole row when it fits; else the key's dim words cut at their end;
    else, those gone, the agent's name cut in its middle (:func:`fit_label`) so the rest of its
    sentence fits whole. Where even a name of :data:`LABEL_MIN` cells leaves no room for the
    whole sentence (asq at 70-80 columns, #7544), the row says its short form, ending at the
    action (``didn't restart: open it``), its name cut to fit that. Only a row too narrow for
    even that is cut at its end, by the row's own ellipsis."""
    head = Text.assemble(lead, (need.glyph, need.ink), " ")
    rest = need.rest
    fewest = cell_len(head.plain) + min(cell_len(need.label), LABEL_MIN)
    if need.short is not None and fewest + cell_len(rest) > width:
        rest = need.short
    sentence = cell_len(head.plain) + cell_len(need.label) + cell_len(rest)
    label, key = need.label, need.key
    spare = width - sentence
    if spare < cell_len(key):
        indent = len(key) - len(key.lstrip())
        key = f"{key[: spare - 1]}…" if spare > indent + 1 else ""
    if spare < 0:
        label = fit_label(label, cell_len(label) + spare)
    return Text.assemble(head, (f"{label}{rest}", "bold"), (key, "dim"))


class LaneRow(Static):
    """One thing that needs the person: its key, its glyph, its text and what the key does.
    An agent's row (:class:`NeedRow`) is drawn to the row's width at each render
    (:func:`fit_need`), so a long name is cut where the action never is."""

    DEFAULT_CSS = """
    LaneRow { height: 1; text-wrap: nowrap; text-overflow: ellipsis; }
    LaneRow:hover { background: $boost; }
    """

    def __init__(self, index: int) -> None:
        super().__init__("", id=f"lane-{index}")
        self.index = index
        self.board_key = str(index + 1)
        """The key that does what a click on this row does (``1`` for the first)."""
        self.need: tuple[Text, NeedRow] | None = None
        """The row's lead and the agent's need it draws, or ``None`` for any other text."""

    def say(self, lead: Text, item: Text | NeedRow) -> None:
        """Show ``lead`` and ``item``. Its content is the whole row, as said; an agent's need is
        fitted to the row's width as it is drawn."""
        if isinstance(item, NeedRow):
            self.need = (lead, item)
            self.update(Text.assemble(lead, item.whole()))
        else:
            self.need = None
            self.update(Text.assemble(lead, item))

    def render(self) -> RenderResult:
        if self.need is None or not self.size.width:
            return super().render()
        lead, need = self.need
        return fit_need(lead, need, self.size.width)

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

    def show(self, lead: Text, items: Sequence[Text | NeedRow]) -> None:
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
            row.say(Text(f"{row.board_key}  ", style="bold cyan"), item)
            row.display = True
        if len(items) > room:
            self.more_row = room - 1
            more = rows[self.more_row]
            count = Text(f"   + {len(items) - len(listed)} more", style="dim")
            if not self.expanded:
                count = Text.assemble(
                    (f"{more.board_key}  ", "bold cyan"), count, (" — shows them", "dim")
                )
            more.say(Text(""), count)
            more.display = True
            listed = [*listed, Text("")]
        for row in rows[len(listed) :]:
            row.display = False
