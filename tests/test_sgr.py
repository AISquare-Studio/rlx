"""``core.sgr.each_alone``: a captured row by itself looks as it does under the rows before it.
What a row looks like is Rich's reading of it, which the fleet UI's pane draws; over a whole
capture its decoder carries the colours from row to row, as a terminal does."""

from __future__ import annotations

import random

from rich.ansi import AnsiDecoder
from rich.color import Color
from rich.console import Console
from rich.style import Style
from rich.text import Text

from aisquare.core.sgr import each_alone

GROUND = "\x1b[48;2;8;8;8m"
CODES = [
    *("0", "", "1", "2", "3", "4", "7", "9", "22", "23", "24", "27", "29", "31", "97", "39"),
    *("42", "103", "49", "38;5;208", "48;5;17", "38;2;1;2;3", "48;2;9;8;7", "0;1;38;5;4"),
    *("1;48;2;0;0;0;4", "38;2;1;22;39", "48;5;0"),
]


Cell = tuple[str, str, str, tuple[bool, ...]]


def _cells(text: Text) -> list[Cell]:
    """Each character with its colours and what else is on, however either was said."""

    def colour(of: Color | None) -> str:
        return "" if of is None or of.is_default else of.name

    found: list[Cell] = []
    for segment in text.render(Console(width=200)):
        style = segment.style or Style()
        on = (style.bold, style.dim, style.italic, style.underline, style.reverse, style.strike)
        look = (colour(style.color), colour(style.bgcolor), tuple(map(bool, on)))
        found += [(char, *look) for char in segment.text if char != "\n"]
    return found


def _looks(rows: list[str]) -> list[list[Cell]]:
    return [_cells(Text.from_ansi(row, end="")) for row in rows]


def test_each_row_by_itself_looks_as_it_does_in_the_capture() -> None:
    draw = random.Random(217)
    for _ in range(300):
        rows = [
            "".join(
                f"\x1b[{draw.choice(CODES)}m" if draw.random() < 0.4 else draw.choice("ab ")
                for _ in range(draw.randrange(9))
            )
            + "."
            for _ in range(6)
        ]
        whole = [_cells(line) for line in AnsiDecoder().decode("\n".join(rows))]
        assert _looks(each_alone(rows)) == whole, rows


def test_a_row_that_takes_over_nothing_is_as_it_was() -> None:
    rows = ["plain", "\x1b[31mred\x1b[39m", "", "\x1b[1;4mhead\x1b[0m", "last"]
    assert each_alone(rows) == rows


def test_a_ground_named_once_is_every_rows() -> None:
    rows = each_alone([f"{GROUND}one", "", "\x1b[38;2;1;1;1mtwo\x1b[39m", "\x1b[49mthree", "four"])
    assert [row.startswith(GROUND) for row in rows] == [True, True, True, True, False]
    assert rows[4] == "four"
