"""``core.drawing``: the share card's canvas, in pure Python (SHR1).

Each shape is held to its exact coverage, the text to the baked outlines, and the PNG to what any
reader makes of it, read back here with the standard library alone.
"""

from __future__ import annotations

import json
import struct
import zlib
from importlib import resources

import pytest

from aisquare.core import drawing
from aisquare.core.drawing import Canvas, mix, rgb, stops

WHITE = (255, 255, 255)


def read_png(png: bytes) -> tuple[int, int, list[bytes]]:
    """Width, height and the rows of an 8-bit RGB PNG whose rows carry no filter."""
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    at, body, size = 8, b"", (0, 0)
    while at < len(png):
        (length,) = struct.unpack(">I", png[at : at + 4])
        kind, data = png[at + 4 : at + 8], png[at + 8 : at + 8 + length]
        (crc,) = struct.unpack(">I", png[at + 8 + length : at + 12 + length])
        assert crc == zlib.crc32(kind + data), kind
        if kind == b"IHDR":
            width, height, depth, colour, *_ = struct.unpack(">IIBBBBB", data)
            assert (depth, colour) == (8, 2)
            size = (width, height)
        elif kind == b"IDAT":
            body += data
        at += 12 + length
    raw, stride = zlib.decompress(body), size[0] * 3 + 1
    rows = [raw[y * stride : (y + 1) * stride] for y in range(size[1])]
    assert all(row[0] == 0 for row in rows)
    return size[0], size[1], [row[1:] for row in rows]


def test_colours_are_mixed_and_placed() -> None:
    assert rgb("#2F74F0") == (47, 116, 240)
    assert mix((0, 0, 0), (200, 100, 50), 0.5) == (100, 50, 25)
    ramp = ((0.0, (0, 0, 0)), (0.5, (100, 100, 100)), (1.0, (200, 0, 0)))
    assert stops(ramp, -1) == (0, 0, 0)
    assert stops(ramp, 0.25) == (50, 50, 50)
    assert stops(ramp, 0.75) == (150, 50, 50)
    assert stops(ramp, 2) == (200, 0, 0)


def test_a_run_fills_blends_and_never_leaves_its_row() -> None:
    canvas = Canvas(6, 2, (10, 20, 30))
    canvas.run(0, -3, 2, WHITE)
    canvas.run(0, 4, 99, WHITE, 0.5)
    canvas.run(7, 0, 6, WHITE)  # below the canvas: nothing
    assert [canvas.pixel(x, 0) for x in range(6)] == [
        WHITE,
        WHITE,
        (10, 20, 30),
        (10, 20, 30),
        (133, 138, 143),
        (133, 138, 143),
    ]
    assert {canvas.pixel(x, 1) for x in range(6)} == {(10, 20, 30)}


def test_a_shape_covers_each_pixel_by_exactly_its_share() -> None:
    """A rectangle from 1.5 to 4.25 across and 1 to 2.5 down: whole pixels full, its edges by
    the part they cover, its corner by the product, nothing outside."""
    canvas = Canvas(8, 5)
    canvas.shape([[(1.5, 1), (4.25, 1), (4.25, 2.5), (1.5, 2.5)]], WHITE)
    row = [canvas.pixel(x, 1)[0] for x in range(8)]
    assert row[0] == 0 and row[5:] == [0, 0, 0]
    assert row[1] == pytest.approx(128, abs=1)
    assert row[2:4] == [255, 255]
    assert row[4] == pytest.approx(64, abs=1)
    half = [canvas.pixel(x, 2)[0] for x in range(8)]
    assert half[2] == pytest.approx(128, abs=1)
    assert half[4] == pytest.approx(32, abs=1)
    assert not any(canvas.pixel(x, y)[0] for y in (0, 3, 4) for x in range(8))


def test_a_hole_is_not_filled() -> None:
    canvas = Canvas(10, 10)
    outer = [(1.0, 1.0), (9.0, 1.0), (9.0, 9.0), (1.0, 9.0)]
    inner = [(3.0, 3.0), (3.0, 7.0), (7.0, 7.0), (7.0, 3.0)]
    canvas.shape([outer, inner], WHITE)
    assert canvas.pixel(2, 5) == WHITE
    assert canvas.pixel(5, 5) == (0, 0, 0)


def test_a_disc_has_its_area_and_stops_at_the_horizon() -> None:
    canvas = Canvas(60, 60)
    canvas.disc(30, 30, 20, WHITE)
    area = sum(canvas.pixel(x, y)[0] for x in range(60) for y in range(60)) / 255
    assert area == pytest.approx(3.14159 * 400, rel=0.005)
    cut = Canvas(60, 60)
    cut.disc(30, 30, 20, WHITE, below=30)
    assert cut.pixel(30, 29) == WHITE
    assert cut.pixel(30, 30) == (0, 0, 0)


def test_a_pill_has_round_ends() -> None:
    canvas = Canvas(40, 12)
    canvas.pill(2, 2, 36, 8, WHITE)
    assert canvas.pixel(20, 2) == WHITE
    assert canvas.pixel(2, 2)[0] < 80
    assert canvas.pixel(2, 6)[0] > 200


def test_light_adds_and_no_channel_spills_into_the_next() -> None:
    """A strong light on a bright ground stops at white in each channel on its own: the row is
    added as one long number, where an overflow would carry into its neighbour."""
    canvas = Canvas(50, 9, (250, 10, 250))
    canvas.glow(25, 4.5, 8, (200, 60, 200))
    middle = canvas.pixel(25, 4)
    assert middle[0] == middle[2] >= 250
    assert middle[1] == pytest.approx(70, abs=2)
    assert canvas.pixel(0, 4) == pytest.approx((250, 10, 250), abs=195)
    assert canvas.pixel(0, 4)[1] == 10, "the light has gone by the edge"


def test_grain_moves_a_pixel_by_no_more_than_asked_and_the_same_each_time() -> None:
    pictures = []
    for _ in range(2):
        canvas = Canvas(90, 40, (30, 40, 254))
        canvas.grain(2)
        pictures.append([bytes(row) for row in canvas.rows])
        for x in range(90):
            red, green, blue = canvas.pixel(x, 11)
            assert 30 <= red <= 32 and 40 <= green <= 42 and 253 <= blue <= 255
            assert red - 30 == green - 40, "one grey noise for the three channels"
    assert pictures[0] == pictures[1]


def test_text_is_the_fonts_outline_and_says_where_it_ended() -> None:
    canvas = Canvas(200, 60)
    end = canvas.text(10, 45, "Hl", 40, WHITE)
    assert end == pytest.approx(10 + 2 * 40 * drawing.advance())
    stem = [y for y in range(60) if canvas.pixel(16, y)[0] > 200]
    cap = drawing.cap_height() * 40
    assert len(stem) == pytest.approx(cap, abs=1.5)
    assert max(stem) == 44, "it stands on its baseline"
    right = Canvas(200, 60)
    right.text(190, 45, "Hl", 40, WHITE, anchor="end")
    assert not any(right.pixel(x, 30)[0] for x in range(140))


def test_what_cannot_be_drawn_is_said_and_left_out() -> None:
    assert drawing.undrawable("made ramen") == ""
    assert drawing.undrawable("I ate 拉麺 and 麺 🍜") == "拉麺🍜"
    assert drawing.drawable("I ate 拉麺 today") == "I ate today"
    assert drawing.undrawable("přečetl jsem книгу με ΕΛΛ") == ""


def test_the_png_reads_back_as_it_was_drawn() -> None:
    canvas = Canvas(33, 7, (1, 2, 3))
    canvas.run(3, 5, 9, (200, 100, 50))
    width, height, rows = read_png(canvas.png(note="rlx"))
    assert (width, height) == (33, 7)
    assert rows == [bytes(row) for row in canvas.rows]


def test_the_baked_outlines_have_their_licence_beside_them() -> None:
    folder = resources.files("aisquare.assets.share")
    baked = json.loads(folder.joinpath("glyphs.json").read_text(encoding="utf-8"))
    assert baked["font"].startswith("JetBrains Mono")
    assert set(map(chr, range(0x21, 0x7F))) <= set(baked["bold"]) & set(baked["medium"])
    licence = folder.joinpath("OFL.txt").read_text(encoding="utf-8")
    assert "SIL OPEN FONT LICENSE Version 1.1" in licence
    assert "The JetBrains Mono Project Authors" in licence
