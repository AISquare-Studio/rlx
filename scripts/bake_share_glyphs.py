"""Bake JetBrains Mono's outlines into ``src/aisquare/assets/share/glyphs.json``, which the share
card's text is drawn from (``core.drawing``).

    uv run --with fonttools python scripts/bake_share_glyphs.py <folder with the .ttf files>

The card is drawn in pure Python, so it needs no imaging library and no installed font, and is the
same pixels on every OS; what it needs is each character's outline. The folder is ``fonts/ttf`` of
a JetBrains Mono release (https://github.com/JetBrains/JetBrainsMono, v2.304 is baked). The font is
under the SIL Open Font License 1.1, whose text is kept beside the file (``OFL.txt``).

Each outline is an SVG path in ``core.glyph``'s own grammar (absolute ``M L H V Q Z``), y down from
the baseline, in the font's units.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from fontTools.pens.svgPathPen import SVGPathPen  # type: ignore[import-not-found,unused-ignore]
from fontTools.pens.transformPen import TransformPen  # type: ignore[import-not-found,unused-ignore]
from fontTools.ttLib import TTFont  # type: ignore[import-not-found,unused-ignore]

OUT = Path(__file__).resolve().parent.parent / "src" / "aisquare" / "assets" / "share"
WEIGHTS = {"bold": "JetBrainsMono-Bold.ttf", "medium": "JetBrainsMono-Medium.ttf"}
LATIN = ((0x20, 0x7E), (0xA1, 0xFF))
"""ASCII and Latin-1: both weights."""
MORE = ((0x100, 0x17F), (0x391, 0x3CE), (0x400, 0x45F))
"""Latin Extended-A, Greek and Cyrillic: the headline's weight alone, which is where a person's
own words go; the small type is drawn in it where it must be (``core.drawing``)."""
MARKS = "\u2013\u2014\u2018\u2019\u201c\u201d\u2026\u2022\u2192\u00d7\u2713"
"""Dashes, curly quotes, the ellipsis, a bullet, an arrow, the times sign and a tick."""


def main(folder: Path) -> None:
    baked: dict[str, object] = {"font": "JetBrains Mono 2.304", "license": "SIL OFL 1.1"}
    for weight, name in WEIGHTS.items():
        ranges = (*LATIN, *MORE) if weight == "bold" else LATIN
        wanted = sorted({c for a, b in ranges for c in range(a, b + 1)} | {ord(c) for c in MARKS})
        font = TTFont(folder / name)
        names, glyphs = font.getBestCmap(), font.getGlyphSet()
        paths: dict[str, str] = {}
        for code in wanted:
            if code not in names or code == 0xAD:
                continue
            pen = SVGPathPen(glyphs, ntos=lambda n: f"{n:g}")
            glyphs[names[code]].draw(TransformPen(pen, (1, 0, 0, -1, 0, 0)))
            paths[chr(code)] = pen.getCommands()
        baked["units"] = font["head"].unitsPerEm
        baked["advance"] = glyphs["a"].width
        baked["cap"] = font["OS/2"].sCapHeight
        baked[weight] = paths
    target = OUT / "glyphs.json"
    body = json.dumps(baked, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    target.write_text(body + "\n", encoding="utf-8", newline="\n")
    print(target, target.stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
