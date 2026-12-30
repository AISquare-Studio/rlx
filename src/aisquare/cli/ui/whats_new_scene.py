"""A scene of *What's new* (WN1): a tiny rlx in a frame that acts a highlight out.

A scene is a few **frames** (``services.whats_new.Frame``), each up to :data:`ROWS` rows of
:data:`WIDTH` cells and the seconds it stays. They are text, as a person types it:

- rlx's own marks take their own colour: a role's mark (``✦ λ ✓``) its role's ink, and the icon
  the person chose (``[ui] icons``); a state's (``▶ ◦ ✗``) its state's; lines the hairline ink,
  blocks the accent;
- other words are in the text colour, or in the one named around them, ``[good]it is back[/]``:
  one of :func:`names`.

So a scene is right in every theme, and only cells: nothing here draws a picture a terminal, tmux
or an SSH session might not show. The shapes tell the story without the colours too.

**It is calm** (docs/relax-principle.md). :class:`Scene` plays the frames once and rests on the
last, which says it all by itself; :func:`problems` refuses one that is long, hasty or blinks.
Nothing moves while power saver is on or where animation is off (:func:`at_rest`): the last frame
shows at once. It holds one timer while it plays, and none at rest or once its dialog has closed.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from rich.cells import cell_len
from textual.app import App
from textual.color import Color
from textual.content import Content
from textual.timer import Timer
from textual.widgets import Static

from aisquare.cli.ui import icons, star_card
from aisquare.cli.ui.theme import ROLE_TONES, drawn_ink, role_inks
from aisquare.core.version import PRODUCT_LOGO
from aisquare.services.whats_new import Frame

WIDTH, ROWS = 32, 7
"""A frame's cells: what stands beside the highlights' names at 80x24."""
BOX_WIDTH, BOX_ROWS = WIDTH + 2, ROWS + 2
"""The same with its border."""

MOST_FRAMES = 24
SHORTEST = 0.15
"""The fewest seconds a frame stays."""
LONGEST = 10.0
"""The most seconds a scene takes to come to rest."""
BLINK = 0.5
"""Seconds under which what comes and goes, or goes and comes back, is a blink."""

MARKUP = re.compile(r"\[([a-z-]+)\](.*?)\[/\]")
"""Words in a colour: ``[good]it is back[/]``."""

Cell = tuple[str, str]
"""A character and the name of its ink."""


def _role_marks() -> dict[str, str]:
    """Each role by the mark a frame is written with: the default set's (*Symbols*)."""
    marks: dict[str, str] = {}
    for role, mark in icons.SETS[icons.STYLES["symbols"]].roles.items():
        marks.setdefault(mark, role)
    return marks


ROLE_OF = _role_marks()

INK_OF = {
    **{mark: role if role in ROLE_TONES else "text" for mark, role in ROLE_OF.items()},
    **dict.fromkeys("▶●", "good"),
    **dict.fromkeys("✗", "bad"),
    **dict.fromkeys("◦◌○·\u276f\u203a", "muted"),
}
"""The ink a mark takes by itself."""


def names() -> tuple[str, ...]:
    """The colours a frame can name."""
    return ("text", "muted", "line", "accent", "good", "bad", *ROLE_TONES)


def inks(app: App[Any]) -> dict[str, str]:
    """Each of :func:`names` under the app's theme: the dialog's own (``star_card_inks``), the
    sidebar's for a state and a role."""
    from aisquare.cli.ui.sidebar import state_styles

    theme = app.current_theme
    card = star_card.star_card_inks(theme)
    colours = theme.to_color_system().generate()
    if theme.ansi or Color.parse(colours["foreground"]).ansi is not None:
        good, bad = colours["success"], colours["error"]
    else:
        states = state_styles(theme, app.ansi_theme)
        text, ground = Color.parse(card.text), Color.parse(card.ground)
        good, bad = (
            drawn_ink(states[state], app.ansi_theme, text, ground).hex
            for state in ("working", "lost")
        )
    return {
        "text": card.text,
        "muted": card.muted,
        "line": card.line,
        "accent": card.eyebrow,
        "good": good,
        "bad": bad,
        **{role: ink for role, ink in role_inks(theme).items() if role in ROLE_TONES},
    }


def _ink_of(char: str) -> str:
    if "\u2500" <= char <= "\u257f":  # box drawing
        return "line"
    if "\u2580" <= char <= "\u259f":  # blocks
        return "accent"
    return INK_OF.get(char, "text")


def scene_cells(row: str) -> Iterator[Cell]:
    """``row``'s characters, each with the name of its ink."""
    at = 0
    for named in MARKUP.finditer(row):
        yield from ((char, _ink_of(char)) for char in row[at : named.start()])
        yield from ((char, named[1]) for char in named[2])
        at = named.end()
    yield from ((char, _ink_of(char)) for char in row[at:])


def frame_content(frame: Frame, colours: Mapping[str, str]) -> Content:
    """``frame`` in ``colours`` (:func:`inks`), :data:`WIDTH` by :data:`ROWS`."""
    rows = []
    for row in [*frame.rows, *[""] * (ROWS - len(frame.rows))]:
        parts: list[tuple[str, str]] = []
        for char, name in scene_cells(row):
            ink = colours[name]
            role = ROLE_OF.get(char)
            if role is not None and name == _ink_of(char):
                char = icons.role_icon(role)  # as the person's own sidebar draws it
            elif char == "█":
                ink = f"{ink} on {ink}"  # solid where a terminal sets its rows apart
            parts.append((char, ink))
        parts.append((" " * (WIDTH - sum(cell_len(char) for char, _ in parts)), ""))
        rows.append(Content.assemble(*parts))
    return Content("\n").join(rows)


def problems(frames: Sequence[Frame]) -> list[str]:
    """What is wrong with a scene, each in words the person drawing it can act on."""
    if not frames:
        return []
    found = []
    if len(frames) > MOST_FRAMES:
        found.append(f"{len(frames)} frames: {MOST_FRAMES} at most")
    # Rounded: added up on Python 3.11, frames of 10/23 come to a hair over 10.
    moving = round(sum(frame.seconds for frame in frames[:-1]), 3)
    if moving > LONGEST:
        found.append(f"it takes {moving:.1f} seconds: {LONGEST:g} at most")
    for at, frame in enumerate(frames, 1):
        if frame.seconds < SHORTEST:
            found.append(f"frame {at} stays {frame.seconds:g} seconds: {SHORTEST:g} at least")
        if len(frame.rows) > ROWS:
            found.append(f"frame {at} has {len(frame.rows)} rows: {ROWS} at most")
        for number, row in enumerate(frame.rows, 1):
            where = f"frame {at}, row {number}"
            line = list(scene_cells(row))
            unknown = sorted({name for _, name in line} - set(names()))
            if unknown:
                found.append(f"{where}: no colour {', '.join(unknown)} ({', '.join(names())})")
            if any(char in "[]" for char, _ in line):
                found.append(f"{where}: a colour is written [good]words[/]")
            odd = sorted(
                {char for char, _ in line if not char.isprintable() or cell_len(char) != 1}
            )
            if odd:
                found.append(f"{where}: not one cell wide: {' '.join(map(ascii, odd))}")
            if len(line) > WIDTH:
                found.append(f"{where} is {len(line)} long: {WIDTH} at most")
    return found or _blinks(frames)


def _blinks(frames: Sequence[Frame]) -> list[str]:
    """Where a cell is filled or cleared, and as it was again in under :data:`BLINK` seconds. One
    character in another's place, as a figure counts, is none."""

    def whole(frame: Frame) -> list[Cell]:
        found: list[Cell] = []
        for row in [*frame.rows, *[""] * (ROWS - len(frame.rows))]:
            line = [(char, "" if char == " " else name) for char, name in scene_cells(row)]
            found += line + [(" ", "")] * (WIDTH - len(line))
        return found

    grids = [whole(frame) for frame in frames]
    for cell in range(WIDTH * ROWS):
        held: list[tuple[Cell, float]] = []
        for at, frame in enumerate(frames):
            now = grids[at][cell]
            if held and held[-1][0] == now:
                held[-1] = (now, held[-1][1] + frame.seconds)
                continue
            back = len(held) > 1 and held[-2][0] == now and " " in (now[0], held[-1][0][0])
            if back and held[-1][1] < BLINK - 0.001:
                row, column = divmod(cell, WIDTH)
                return [
                    f"it blinks: row {row + 1}, column {column + 1} changes and is back in under "
                    f"{BLINK:g} seconds (frame {at + 1})"
                ]
            held.append((now, frame.seconds))
    return []


def at_rest(app: App[Any]) -> bool:
    """Whether nothing may move: power saver is on, or this app runs without animation
    (``TEXTUAL_ANIMATIONS=none``)."""
    from aisquare.cli.ui.sidebar import PowerSaverToggle

    under = app.screen_stack[0] if app.screen_stack else None
    saving = under is not None and any(toggle.on for toggle in under.query(PowerSaverToggle))
    return saving or app.animation_level == "none"


class Scene(Static):
    """The frame a scene plays in, once each time it is asked (:meth:`play`)."""

    DEFAULT_CSS = f"""
    Scene {{ width: {BOX_WIDTH}; height: {BOX_ROWS}; }}
    """
    ALLOW_SELECT = False

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self.border_title = PRODUCT_LOGO
        self.frames: tuple[Frame, ...] = ()
        self.at = 0
        """The frame that shows."""
        self._inks: dict[str, str] = {}
        self._next: Timer | None = None

    @property
    def moving(self) -> bool:
        """Whether a frame is still to come."""
        return self._next is not None

    def play(self, frames: tuple[Frame, ...]) -> None:
        """Play ``frames`` from the first and rest on the last; with none, an empty place."""
        self.stop()
        self.frames = frames
        self.visible = bool(frames)
        if frames:
            self.at = len(frames) - 1 if at_rest(self.app) else 0
            self.paint_scene()
            self._wait()

    def stop(self) -> None:
        """Hold still, where it is."""
        if self._next is not None:
            self._next.stop()
            self._next = None

    def _wait(self) -> None:
        """Until the next frame, where there is one."""
        rests = self.at >= len(self.frames) - 1
        self._next = None if rests else self.set_timer(self.frames[self.at].seconds, self._step)

    def _step(self) -> None:
        self.at += 1
        self.update(frame_content(self.frames[self.at], self._inks))
        self._wait()

    def paint_scene(self) -> None:
        """The frame that shows, in the theme's colours now."""
        if not self.frames:
            return
        self._inks = inks(self.app)
        self.styles.border = ("round", self._inks["line"])
        self.styles.border_title_color = Color.parse(self._inks["accent"])
        self.styles.border_title_background = "transparent"
        self.update(frame_content(self.frames[self.at], self._inks))
