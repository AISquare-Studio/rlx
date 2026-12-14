"""Render rlx's app-entry icons (AE1) into ``src/aisquare/assets/app_entry/`` from core.glyph's
own paths, as the tray draws them: the whole ``r\\x`` mark in rlx's blue on a square canvas.

    python scripts/render_app_icons.py           # write them
    python scripts/render_app_icons.py --check   # exit 1 when a file differs from a fresh render

- ``rlx.svg``: the scalable icon (hicolor ``scalable/apps``), the logo's path on a square canvas.
- ``rlx-<size>.png`` for each of ``services.app_entry.SIZES`` (hicolor ``<size>x<size>/apps``),
  each with a ``tEXt`` chunk (``services.app_entry.PNG_MARKER``) that marks it rlx's own.
- ``rlx.icns``: the macOS bundle's icon, PNG entries from 16 to 512 px (and their @2x).

``tests/test_app_entry.py`` holds the files to this render, so they cannot drift from the glyph.
"""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from aisquare.core import glyph  # noqa: E402
from aisquare.services.app_entry import PNG_MARKER, SIZES, SVG_MARKER  # noqa: E402

OUT = ROOT / "src" / "aisquare" / "assets" / "app_entry"
ICNS_ENTRIES = (
    (b"icp4", 16),
    (b"icp5", 32),
    (b"icp6", 64),
    (b"ic07", 128),
    (b"ic08", 256),
    (b"ic09", 512),
    (b"ic11", 32),
    (b"ic12", 64),
    (b"ic13", 256),
    (b"ic14", 512),
)
"""macOS's PNG icon types: 16, 32, 64, 128, 256 and 512 px, then 16@2x to 256@2x."""


def png(size: int) -> bytes:
    """The mark ``size`` px square, as the tray draws it on a square canvas."""
    return glyph.icon("mark", size, "default", square=True).png()


def marked(data: bytes) -> bytes:
    """``data`` (a PNG) with rlx's ``tEXt`` marker right after its ``IHDR`` chunk."""
    head = 8 + 4 + 4 + 13 + 4  # the signature, then IHDR's length, kind, body and CRC
    chunk = struct.pack(">I", len(PNG_MARKER)) + b"tEXt" + PNG_MARKER
    chunk += struct.pack(">I", zlib.crc32(b"tEXt" + PNG_MARKER))
    return data[:head] + chunk + data[head:]


def svg() -> str:
    """The logo's path, centred on a square canvas with the tray's side margin
    (``glyph.MARK_SIDE``), in rlx's blue."""
    width, height = glyph.VIEW_BOX
    side = width / (1 - 2 * glyph.MARK_SIDE)
    dx, dy = (side - width) / 2, (side - height) / 2
    red, green, blue = glyph.BLUE
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {side:.1f} {side:.1f}">\n'
        f"{SVG_MARKER}\n"
        f'<path transform="translate({dx:.1f} {dy:.1f})" '
        f'fill="#{red:02X}{green:02X}{blue:02X}" d="{glyph.MARK_PATH}"/>\n'
        "</svg>\n"
    )


def icns(rendered: dict[int, bytes]) -> bytes:
    body = b"".join(
        kind + struct.pack(">I", 8 + len(rendered[size])) + rendered[size]
        for kind, size in ICNS_ENTRIES
    )
    return b"icns" + struct.pack(">I", 8 + len(body)) + body


def files() -> dict[str, bytes]:
    rendered = {size: png(size) for size in sorted({*SIZES, *(s for _, s in ICNS_ENTRIES)})}
    found = {"rlx.svg": svg().encode(), "rlx.icns": icns(rendered)}
    for size in SIZES:
        found[f"rlx-{size}.png"] = marked(rendered[size])
    return found


def main(argv: list[str]) -> int:
    wanted = files()
    if "--check" in argv:
        differ = [
            n
            for n, data in wanted.items()
            if not (OUT / n).is_file() or (OUT / n).read_bytes() != data
        ]
        for name in differ:
            print(f"{name} differs from a fresh render")
        return 1 if differ else 0
    OUT.mkdir(parents=True, exist_ok=True)
    for name, data in wanted.items():
        (OUT / name).write_bytes(data)
    print(f"wrote {len(wanted)} files into {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
