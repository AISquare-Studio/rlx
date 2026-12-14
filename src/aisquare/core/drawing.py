"""A small picture drawn in pure Python: the share card's canvas (``services.share.card``).

``core.glyph`` draws the tray's icon this way, so that rlx needs no imaging library. This is the
same idea at a post's size (two million pixels), so the work is done a row at a time with
``bytes``' own C loops, never a pixel at a time but at an edge:

- a :class:`Canvas` is rows of RGB bytes;
- a **fill** of one colour over a run of pixels is a slice assignment, or, when it is
  see-through, one ``bytes.translate`` a channel (:func:`_blend_table`: what each of the 256
  values under it becomes);
- a **shape** (:meth:`Canvas.shape`) is its outline's exact coverage of each pixel: the signed
  area each edge cuts from the pixels it crosses, summed along the row (the way FreeType's
  smooth rasteriser counts it), so text and curves are as crisp as a browser draws them;
- **grain** (:meth:`Canvas.grain`), a level or two of noise, keeps a dark gradient from banding.

Text is JetBrains Mono's outlines, baked as data (``assets/share/glyphs.json``): nothing is
asked of the fonts installed. A character that is not in it is not drawn
(:func:`undrawable` says which).
"""

from __future__ import annotations

import itertools
import json
import math
import random
import struct
import zlib
from collections.abc import Callable, Iterable, Sequence
from functools import lru_cache
from importlib import resources
from typing import Literal

from aisquare.core.glyph import outlines

RGB = tuple[int, int, int]
Point = tuple[float, float]
Weight = Literal["bold", "medium"]

ARC_STEPS = 24
"""Segments a quarter circle is flattened into: under a tenth of a pixel off at 500 px."""

_SOLID = 254.5 / 255
"""Coverage this full is drawn as a plain fill."""


def rgb(colour: str) -> RGB:
    """``#RRGGBB`` as its three bytes."""
    text = colour.removeprefix("#")
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


def hexed(colour: RGB) -> str:
    """``colour`` as ``#rrggbb``."""
    return "#{:02x}{:02x}{:02x}".format(*colour)


def mix(a: RGB, b: RGB, t: float) -> RGB:
    """``a`` at 0, ``b`` at 1, the straight line between."""
    return (
        round(a[0] + (b[0] - a[0]) * t),
        round(a[1] + (b[1] - a[1]) * t),
        round(a[2] + (b[2] - a[2]) * t),
    )


def stops(colours: Sequence[tuple[float, RGB]], t: float) -> RGB:
    """The colour at ``t`` along ``colours``, each at its place from 0 to 1."""
    if t <= colours[0][0]:
        return colours[0][1]
    for (at, colour), (then, following) in itertools.pairwise(colours):
        if t <= then:
            return mix(colour, following, (t - at) / (then - at) if then > at else 1.0)
    return colours[-1][1]


@lru_cache(maxsize=8192)
def _blend_table(value: int, alpha: int) -> bytes:
    """What each channel value becomes under ``value`` at ``alpha`` of 255."""
    rest = 255 - alpha
    return bytes((value * alpha + under * rest + 127) // 255 for under in range(256))


@lru_cache(maxsize=256)
def _held(most: int) -> bytes:
    """Each channel value, no more than ``most``."""
    return bytes(min(value, most) for value in range(256))


class Canvas:
    """Rows of RGB bytes, drawn on from the back to the front."""

    def __init__(self, width: int, height: int, ground: RGB = (0, 0, 0)) -> None:
        self.width, self.height = width, height
        self.rows = [bytearray(bytes(ground) * width) for _ in range(height)]

    # --- fills ----------------------------------------------------------------------------

    def run(self, y: int, start: int, end: int, colour: RGB, alpha: float = 1.0) -> None:
        """Pixels ``start`` to ``end`` of row ``y``."""
        start, end = max(start, 0), min(end, self.width)
        if start >= end or not 0 <= y < self.height or alpha <= 0:
            return
        row = self.rows[y]
        if alpha >= _SOLID:
            row[start * 3 : end * 3] = bytes(colour) * (end - start)
            return
        level = round(alpha * 255)
        if level <= 0:
            return
        for channel in range(3):
            at = slice(start * 3 + channel, end * 3, 3)
            row[at] = row[at].translate(_blend_table(colour[channel], level))

    def down(
        self, colour_at: Callable[[float], RGB], top: int = 0, bottom: int | None = None
    ) -> None:
        """A gradient down the canvas: each row between ``top`` and ``bottom`` the colour at its
        place from 0 to 1."""
        last = self.height if bottom is None else bottom
        span = max(last - top - 1, 1)
        for y in range(max(top, 0), min(last, self.height)):
            self.run(y, 0, self.width, colour_at((y - top) / span))

    def spans(
        self,
        edges: Callable[[float], tuple[float, float] | None],
        top: float,
        bottom: float,
        colour: RGB | Callable[[float], RGB],
        alpha: float = 1.0,
    ) -> None:
        """A shape one run wide at every height (a disc, a pill): ``edges(y)`` says where it
        starts and ends, sampled 4 times a row; ``colour`` may change down it (0 to 1)."""
        samples = 4
        tall = max(bottom - top, 1e-9)
        for y in range(max(int(top), 0), min(int(bottom) + 1, self.height)):
            found = []
            for sample in range(samples):
                at = y + (sample + 0.5) / samples
                if top <= at < bottom and (pair := edges(at)) is not None and pair[1] > pair[0]:
                    found.append(pair)
            if not found:
                continue
            ink = colour if isinstance(colour, tuple) else colour((y + 0.5 - top) / tall)
            self._spans_row(y, found, samples, ink, alpha)

    def _spans_row(
        self, y: int, found: list[tuple[float, float]], samples: int, ink: RGB, alpha: float
    ) -> None:
        first = int(min(a for a, _ in found))
        last = int(max(b for _, b in found)) + 1
        inner_a = int(max(a for a, _ in found)) + 1
        inner_b = int(min(b for _, b in found))
        share = len(found) / samples
        if inner_b > inner_a:
            self.run(y, inner_a, inner_b, ink, alpha * share)
            edge_pixels: Iterable[int] = itertools.chain(
                range(first, inner_a), range(inner_b, last)
            )
        else:
            edge_pixels = range(first, last)
        for x in edge_pixels:
            cover = sum(max(0.0, min(b, x + 1) - max(a, x)) for a, b in found) / samples
            if cover > 0:
                self.run(y, x, x + 1, ink, alpha * min(cover, 1.0))

    def disc(
        self,
        x: float,
        y: float,
        radius: float,
        colour: RGB | Callable[[float], RGB],
        alpha: float = 1.0,
        *,
        below: float | None = None,
    ) -> None:
        """A filled circle; cut at the height ``below`` when given (a sun on its horizon)."""

        def edges(at: float) -> tuple[float, float] | None:
            half = radius * radius - (at - y) ** 2
            return None if half <= 0 else (x - half**0.5, x + half**0.5)

        bottom = y + radius if below is None else min(y + radius, below)
        self.spans(edges, y - radius, bottom, colour, alpha)

    def glow(
        self,
        x: float,
        y: float,
        reach: float,
        colour: RGB,
        strength: float = 1.0,
        *,
        top: int = 0,
        bottom: int | None = None,
        flat: float = 1.0,
    ) -> None:
        """Light added around a point, falling off as a bell curve ``reach`` wide (``flat``
        times as tall), on rows ``top`` to ``bottom``. A bell curve across times one down is
        the same curve, so a row is one table lookup a channel and one long addition."""
        across = bytes(
            round(255 * math.exp(-(((at + 0.5 - x) / reach) ** 2))) for at in range(self.width)
        )
        last = self.height if bottom is None else min(bottom, self.height)
        for row_at in range(max(top, 0), last):
            much = strength * math.exp(-(((row_at + 0.5 - y) / (reach * flat)) ** 2))
            if max(colour) * much < 0.5:
                continue
            light = bytearray(self.width * 3)
            row = self.rows[row_at]
            for channel in range(3):
                share = colour[channel] * much / 255
                added = bytes(min(255, round(share * level)) for level in range(256))
                light[channel::3] = across.translate(added)
                # held to what leaves room for the light, so no channel spills into the next
                row[channel::3] = row[channel::3].translate(_held(255 - added[255]))
            total = int.from_bytes(row, "little") + int.from_bytes(light, "little")
            self.rows[row_at] = bytearray(total.to_bytes(self.width * 3, "little"))

    def pill(
        self,
        x: float,
        y: float,
        wide: float,
        tall: float,
        colour: RGB,
        alpha: float = 1.0,
        *,
        radius: float | None = None,
    ) -> None:
        """A rounded rectangle, its ends half circles unless ``radius`` says less."""
        r = min(wide, tall) / 2 if radius is None else min(radius, wide / 2, tall / 2)

        def edges(at: float) -> tuple[float, float] | None:
            into = min(at - y, y + tall - at)
            inset = r - max(0.0, r * r - (r - into) ** 2) ** 0.5 if into < r else 0.0
            return x + inset, x + wide - inset

        self.spans(edges, y, y + tall, colour, alpha)

    # --- outlines -------------------------------------------------------------------------

    def shape(self, outline: Iterable[Sequence[Point]], colour: RGB, alpha: float = 1.0) -> None:
        """Closed outlines filled by the non-zero rule, each pixel by how much they cover it."""
        edges = [
            (ax, ay, bx, by)
            for ring in outline
            for (ax, ay), (bx, by) in zip(ring, [*ring[1:], ring[0]], strict=True)
            if ay != by
        ]
        if not edges:
            return
        left = int(min(min(e[0], e[2]) for e in edges)) - 1
        right = int(max(max(e[0], e[2]) for e in edges)) + 2
        top = int(min(min(e[1], e[3]) for e in edges))
        bottom = int(max(max(e[1], e[3]) for e in edges)) + 1
        wide = right - left + 2
        areas: dict[int, list[float]] = {}
        for edge in edges:
            _edge_areas(edge, left, wide, max(top, 0), min(bottom, self.height), areas)
        for y, cells in areas.items():
            self._covered(y, left, cells, colour, alpha)

    def _covered(self, y: int, left: int, cells: list[float], colour: RGB, alpha: float) -> None:
        """Row ``y`` drawn from its cells' areas, summed from the left: runs alike together."""
        levels = [min(255, int(abs(v) * 255 + 0.5)) for v in itertools.accumulate(cells)]
        x = left
        for level, group in itertools.groupby(levels):
            long = sum(1 for _ in group)
            if level:
                self.run(y, x, x + long, colour, alpha * level / 255)
            x += long

    def text(
        self,
        x: float,
        y: float,
        words: str,
        size: float,
        colour: RGB,
        *,
        weight: Weight = "bold",
        anchor: Literal["start", "middle", "end"] = "start",
        tracking: float = 0.0,
        alpha: float = 1.0,
    ) -> float:
        """``words`` in JetBrains Mono, ``size`` px to the em, on the baseline ``y``; returns
        where they end. ``tracking``: extra space a character, in ems."""
        step = size * (advance() + tracking)
        wide = step * len(words)
        at = x - (wide if anchor == "end" else wide / 2 if anchor == "middle" else 0.0)
        scale = size / units()
        for letter in words:
            rings = letter_outline(letter, weight)
            if rings:
                self.shape(
                    [[(at + px * scale, y + py * scale) for px, py in ring] for ring in rings],
                    colour,
                    alpha,
                )
            at += step
        return at

    def path(
        self, d: str, x: float, y: float, scale: float, colour: RGB, alpha: float = 1.0
    ) -> None:
        """An SVG path in ``core.glyph``'s grammar, its origin at ``x``, ``y``."""
        rings = [[(x + px * scale, y + py * scale) for px, py in ring] for ring in outlines(d)]
        self.shape(rings, colour, alpha)

    # --- the finish -----------------------------------------------------------------------

    def grain(self, amount: int = 2, seed: int = 7) -> None:
        """Up to ``amount`` levels of noise on every pixel, the same noise for the same size: a
        dark gradient's bands are broken up, and the picture looks printed, not computed. Added
        a row at a time as one long number, so no channel may be within ``amount`` of 255."""
        noise = random.Random(seed)
        keep = bytes(value % (amount + 1) for value in range(256))
        strips = []
        for _ in range(61):
            one = noise.randbytes(self.width).translate(keep)
            strip = bytearray(self.width * 3)
            for channel in range(3):
                strip[channel::3] = one
            strips.append(int.from_bytes(strip, "little"))
        for y, row in enumerate(self.rows):
            under = int.from_bytes(row.translate(_held(255 - amount)), "little")
            total = under + strips[noise.randrange(len(strips))]
            self.rows[y] = bytearray(total.to_bytes(self.width * 3, "little"))

    def png(self, *, note: str | None = None) -> bytes:
        """The picture as a PNG: 8-bit RGB, each row filtered against the one above."""
        header = struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)
        packer = zlib.compressobj(6)
        body = [packer.compress(b"\x00" + bytes(row)) for row in self.rows]
        body.append(packer.flush())
        parts = [b"\x89PNG\r\n\x1a\n", _chunk(b"IHDR", header)]
        if note:
            parts.append(_chunk(b"tEXt", b"Software\x00" + note.encode("latin-1", "replace")))
        parts += [_chunk(b"IDAT", b"".join(body)), _chunk(b"IEND", b"")]
        return b"".join(parts)

    def pixel(self, x: int, y: int) -> RGB:
        """One pixel's colour."""
        at = x * 3
        row = self.rows[y]
        return row[at], row[at + 1], row[at + 2]


def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def _edge_areas(
    edge: tuple[float, float, float, float],
    left: int,
    wide: int,
    top: int,
    bottom: int,
    areas: dict[int, list[float]],
) -> None:
    """One edge's signed area in each pixel it crosses, into ``areas`` by row: the running sum
    along a row is then each pixel's coverage."""
    ax, ay, bx, by = edge
    turn = 1.0
    if ay > by:
        ax, ay, bx, by, turn = bx, by, ax, ay, -1.0
    slope = (bx - ax) / (by - ay)
    for y in range(max(int(ay), top), min(int(by) + 1, bottom)):
        y0, y1 = max(ay, y), min(by, y + 1)
        if y1 <= y0:
            continue
        tall = (y1 - y0) * turn
        x0 = ax + (y0 - ay) * slope - left
        x1 = ax + (y1 - ay) * slope - left
        if x0 > x1:
            x0, x1 = x1, x0
        cells = areas.get(y)
        if cells is None:
            cells = areas[y] = [0.0] * wide
        first, last = int(x0), int(x1)
        if first == last:
            mean = (x0 + x1) / 2 - first
            cells[first] += tall * (1 - mean)
            cells[first + 1] += tall * mean
            continue
        rate = 1 / (x1 - x0)
        before = 0.0
        for x in range(first, last + 1):
            # the edge's height left of this pixel's right side, then the part within it
            reach = min(x1, x + 1)
            enter = max(x0, x)
            part = (reach - enter) * rate * tall
            mean = (enter + reach) / 2 - x
            cells[x] += part * (1 - mean) + before
            before = part * mean
        cells[last + 1] += before


# --- the type ------------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _baked() -> dict[str, object]:
    source = resources.files("aisquare.assets.share").joinpath("glyphs.json")
    found = json.loads(source.read_text(encoding="utf-8"))
    assert isinstance(found, dict)
    return found


def _measure(name: str) -> float:
    value = _baked()[name]
    assert isinstance(value, int | float)
    return float(value)


def units() -> float:
    """The font's units to the em."""
    return _measure("units")


def advance() -> float:
    """One character's width, in ems: it is a monospaced face."""
    return _measure("advance") / units()


def cap_height() -> float:
    """A capital's height, in ems."""
    return _measure("cap") / units()


def _paths(weight: Weight) -> dict[str, str]:
    found = _baked()[weight]
    assert isinstance(found, dict)
    return found


@lru_cache(maxsize=512)
def letter_outline(letter: str, weight: Weight) -> tuple[tuple[Point, ...], ...]:
    """``letter``'s outline in the font's units, y down from the baseline; none for a space or
    a character the font's data does not have (:func:`undrawable`)."""
    path = _paths(weight).get(letter) or _paths("bold").get(letter)
    return tuple(tuple(ring) for ring in outlines(path)) if path else ()


def undrawable(words: str) -> str:
    """The characters of ``words`` the picture cannot draw, each once, in their order."""
    known = _paths("bold")
    return "".join(dict.fromkeys(c for c in words if c not in known and not c.isspace()))


def drawable(words: str) -> str:
    """``words`` as the picture can draw them: what it cannot left out, the spaces closed up."""
    missing = set(undrawable(words))
    return " ".join("".join(c for c in words if c not in missing).split())
