"""The colours of a captured pane, row by row.

``capture-pane -e`` writes a colour once and lets it run on into the next rows, up to the escape
that ends it: a program that paints a ground over its whole window has it named in the first row
alone. Who draws a row by itself needs what was in force where the row began.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

_SGR = re.compile(r"\x1b\[([0-9;:]*)m")
_CLEARS = {
    22: ("1", "2"),
    23: ("3",),
    24: ("4",),
    25: ("5",),
    27: ("7",),
    28: ("8",),
    29: ("9",),
    39: ("38",),
    49: ("48",),
    55: ("53",),
    59: ("58",),
}
"""What each code that ends something ends, by the code that begins it."""
_BEGINS = {6: "5", 21: "4"}  # a rapid blink, a double underline


def _codes(sequence: str) -> Iterable[tuple[int, str]]:
    """Each code of one escape's parameters, with the parameters that are its own."""
    parts = sequence.split(";")
    at = 0
    while at < len(parts):
        whole = parts[at]
        code = int(whole.partition(":")[0] or 0)
        at += 1
        if code in (38, 48, 58) and ":" not in whole:
            more = {"5": 2, "2": 4}.get(parts[at] if at < len(parts) else "", 0)
            whole = ";".join((whole, *parts[at : at + more]))
            at += more
        yield code, whole


@lru_cache(maxsize=4096)
def _done_by(line: str) -> tuple[bool, tuple[tuple[str, str], ...]]:
    """What ``line`` does to the colours in force: whether it ends all there were, and what it
    leaves of each kind after that (``""``: ended)."""
    fresh = False
    left: dict[str, str] = {}
    for sequence in _SGR.findall(line):
        for code, whole in _codes(sequence):
            if code == 0:
                fresh, left = True, {}
            elif code in _CLEARS:
                left.update(dict.fromkeys(_CLEARS[code], ""))
            elif 30 <= code <= 38 or 90 <= code <= 97:
                left["38"] = whole
            elif 40 <= code <= 48 or 100 <= code <= 107:
                left["48"] = whole
            else:
                left[_BEGINS.get(code, str(code))] = whole
    return fresh, tuple(left.items())


def runs(row: str) -> list[tuple[str, dict[str, str]]]:
    """``row``'s text in runs of one style each, with what is in force there by the code that
    begins it (``"1"`` bold, ``"7"`` reversed, ``"38"`` a colour of its own, ``"48"`` a ground):
    ``{}`` for plain text. The row begins plain: give it one of :func:`each_alone`'s."""
    out: list[tuple[str, dict[str, str]]] = []
    held: dict[str, str] = {}
    at = 0
    for match in _SGR.finditer(row):
        if match.start() > at:
            out.append((row[at : match.start()], held))
        fresh, left = _done_by(match.group(0))
        held = {k: how for k, how in {**({} if fresh else held), **dict(left)}.items() if how}
        at = match.start() + len(match.group(0))
    if at < len(row):
        out.append((row[at:], held))
    return out


def each_alone(rows: Iterable[str]) -> list[str]:
    """``rows`` of one capture, each beginning with the colours it takes over from those before
    it. A row that takes over none is as it was."""
    out: list[str] = []
    held: dict[str, str] = {}
    for row in rows:
        out.append(f"\x1b[{';'.join(held.values())}m{row}" if held else row)
        if "\x1b[" not in row:
            continue
        fresh, left = _done_by(row)
        if fresh:
            held = {}
        held = {kind: how for kind, how in {**held, **dict(left)}.items() if how}
    return out
