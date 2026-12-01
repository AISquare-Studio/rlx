"""The tray's glyph (#34): rlx's backslash from the logo's own path, drawn at a menu bar's sizes
in its blue, white, black and as a template, and the whole r\\x mark, drawn smaller and
letterboxed in a square for a Linux tray, its proportions exact (#93) (``core.glyph``).

Rendered in memory, in the sandbox home: no tray, no menu bar."""

from __future__ import annotations

import re
import struct
import zlib
from pathlib import Path

import pytest

from aisquare.core import glyph

LOGO = Path(__file__).resolve().parents[1] / "docs" / "assets" / "rlx-logo.svg"


def _logo_path() -> str:
    found = re.search(r'<path fill="#2F74F0" d="([^"]+)"', LOGO.read_text(encoding="utf-8"))
    assert found, "the logo holds one blue <path>"
    return found.group(1)


def test_the_paths_are_the_logos_own() -> None:
    """Pinned byte for byte: a redrawn logo moves the tray's icon with it, or fails here."""
    assert _logo_path() == glyph.MARK_PATH
    assert f" {glyph.BACKSLASH_PATH} " in f" {_logo_path()} "
    view_box = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', LOGO.read_text(encoding="utf-8"))
    assert view_box and tuple(map(float, view_box.groups())) == glyph.VIEW_BOX


def test_the_blue_is_the_logos() -> None:
    assert "#{:02X}{:02X}{:02X}".format(*glyph.BLUE) == "#2F74F0"
    assert 'fill="#2F74F0"' in LOGO.read_text(encoding="utf-8")


def _ink(image: glyph.Image) -> list[tuple[int, int]]:
    return [(x, y) for y, row in enumerate(image.alpha) for x, a in enumerate(row) if a > 127]


@pytest.mark.parametrize("height", [16, 18, 22, 24, 32, 36, 48])
def test_the_backslash_is_drawn_at_each_size_falling_left_to_right(height: int) -> None:
    image = glyph.icon("backslash", height)
    assert (image.width, image.height) == (height, height)
    ink = _ink(image)
    assert ink, "something is drawn"
    top = [x for x, y in ink if y < height / 3]
    bottom = [x for x, y in ink if y > 2 * height / 3]
    assert top and bottom
    assert sum(top) / len(top) < sum(bottom) / len(bottom), "a backslash: \\ not /"
    # Within the margin: nothing on the canvas's edge rows.
    assert all(a == 0 for a in image.alpha[0]) and all(a == 0 for a in image.alpha[-1])
    # A solid stroke somewhere, and soft edges: coverage, not a two-tone bitmap.
    values = {a for row in image.alpha for a in row}
    assert 255 in values and any(0 < a < 255 for a in values)


@pytest.mark.parametrize("choice", glyph.ICONS)
def test_each_colour_is_the_same_glyph_in_its_colour(choice: glyph.Icon) -> None:
    """Default is today's blue; white and black; auto, a template, black for macOS to paint."""
    drawn = {colour: glyph.icon(choice, 18, colour) for colour in glyph.COLOURS}
    assert {colour: image.colour for colour, image in drawn.items()} == {
        "default": glyph.BLUE,
        "white": (255, 255, 255),
        "black": (0, 0, 0),
        "auto": (0, 0, 0),
    }
    assert glyph.icon(choice, 18).colour == glyph.BLUE, "the default is today's look"
    shapes = {image.alpha for image in drawn.values()}
    assert len(shapes) == 1, "one glyph: only its colour changes"


def test_the_rgba_rows_are_the_colour_where_there_is_ink() -> None:
    blue = glyph.icon("backslash", 18)
    rgba = blue.rgba()
    assert len(rgba) == 18 * 18 * 4
    x, y = _ink(blue)[0]
    offset = (y * 18 + x) * 4
    assert tuple(rgba[offset : offset + 3]) == glyph.BLUE


def test_the_argb_rows_are_what_a_status_notifier_item_reads() -> None:
    image = glyph.icon("backslash", 22)
    argb = image.argb()
    assert len(argb) == 22 * 22 * 4
    x, y = _ink(image)[0]
    offset = (y * 22 + x) * 4
    assert argb[offset] == image.alpha[y][x], "alpha first, in network order"
    assert tuple(argb[offset + 1 : offset + 4]) == glyph.BLUE


def test_the_png_decodes_to_the_same_pixels() -> None:
    image = glyph.icon("backslash", 18)
    data = image.png()
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    width, height, depth, colour_type = struct.unpack(">IIBB", data[16:26])
    assert (width, height, depth, colour_type) == (18, 18, 8, 6)
    idat_at = data.index(b"IDAT")
    (length,) = struct.unpack(">I", data[idat_at - 4 : idat_at])
    raw = zlib.decompress(data[idat_at + 4 : idat_at + 4 + length])
    rows = [raw[y * (18 * 4 + 1) : (y + 1) * (18 * 4 + 1)] for y in range(18)]
    assert all(row[0] == 0 for row in rows), "no filter"
    assert b"".join(row[1:] for row in rows) == image.rgba()


LOGO_ASPECT = 1606 / 940
"""The logo's width over its height (its viewBox), which every drawing of the mark keeps."""


def _box(image: glyph.Image) -> tuple[int, int]:
    """The width and height of what is drawn at all (any coverage)."""
    xs = [x for row in image.alpha for x, a in enumerate(row) if a]
    ys = [y for y, row in enumerate(image.alpha) if any(row)]
    return max(xs) + 1 - min(xs), max(ys) + 1 - min(ys)


@pytest.mark.parametrize(("height", "canvas", "was"), [(18, 23, 31), (36, 46, 62)])
def test_the_mark_is_narrower_and_keeps_the_logos_proportions(
    height: int, canvas: int, was: int
) -> None:
    """C (#93): the menu bar's @1x and @2x. The mark two thirds of the canvas high (12 pt of 18,
    as other menu bar icons sit), on a canvas just wider than it: 23 pt, where it was 31."""
    image = glyph.icon("mark", height)
    assert (image.width, image.height) == (canvas, height)
    assert canvas < was, "narrower than before"
    tall = height * 2 / 3
    wide, high = _box(image)
    assert -1 < high - tall < 2, (high, tall)
    assert -1 < wide - tall * LOGO_ASPECT < 2, (wide, tall * LOGO_ASPECT)
    columns = {x for x, _ in _ink(image)}
    # r, \ and x: three runs of inked columns with gaps between them.
    runs = sum(1 for x in sorted(columns) if x - 1 not in columns)
    assert runs >= 3, sorted(columns)


@pytest.mark.parametrize("size", [16, 22, 24, 32, 48])
def test_on_a_linux_tray_the_mark_is_letterboxed_in_a_square_never_squashed(size: int) -> None:
    """A tray's slot is square: the mark fits its width, 1 px a side at 18, its height what the
    logo's proportions make of that, centred; nothing on the canvas's edges."""
    image = glyph.icon("mark", size, square=True)
    assert (image.width, image.height) == (size, size)
    wide_exact = size * (1 - 2 / 18)
    high_exact = wide_exact / LOGO_ASPECT
    wide, high = _box(image)
    assert -1 < wide - wide_exact < 2, (wide, wide_exact)
    assert -1 < high - high_exact < 2, (high, high_exact)
    ink_rows = [y for y, row in enumerate(image.alpha) if any(row)]
    above, below = ink_rows[0], size - 1 - ink_rows[-1]
    assert abs(above - below) <= 1, "centred"
    assert not any(image.alpha[0]) and not any(image.alpha[-1])


@pytest.mark.parametrize("height", [180, 360])
def test_the_marks_scale_is_one_number_for_both_axes(height: int) -> None:
    """At a size where a pixel is a small error, the drawn mark's width over its height is the
    logo's, to within two pixels each way: one scale for both axes, never squashed."""
    for square in (False, True):
        wide, high = _box(glyph.icon("mark", height, square=square))
        assert abs(wide / high - LOGO_ASPECT) < 2 / high * (1 + LOGO_ASPECT), (wide, high)


@pytest.mark.parametrize("height", [16, 18, 22, 36])
def test_the_backslash_is_the_same_square_or_not(height: int) -> None:
    """Kept as it was (#93 narrows the mark only): square either way."""
    assert glyph.icon("backslash", height, square=True) == glyph.icon("backslash", height)


def test_a_path_with_a_command_it_does_not_draw_is_refused() -> None:
    with pytest.raises(glyph.PathError):
        glyph.outlines("M0 0 C1 1 2 2 3 3Z")
    with pytest.raises(ValueError):
        glyph.draw(glyph.BACKSLASH_PATH, 0)


def test_an_icon_name_it_does_not_know_is_the_backslash() -> None:
    assert glyph.icon_named("mark") == "mark"
    assert glyph.icon_named("sparkles") == "backslash"
    assert glyph.icon_named("template") == "backslash", "a release candidate's template"


def test_a_colour_name_it_does_not_know_is_the_default() -> None:
    assert [glyph.colour_named(name) for name in glyph.COLOURS] == list(glyph.COLOURS)
    assert glyph.colour_named("mauve") == "default"
