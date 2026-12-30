"""The share card: the week as a low sun on water, drawn here at each network's size.

**The picture is the data.** Under the horizon, seven rows of light, Monday nearest the horizon to
Sunday nearest you, 24 hours across: a lit one is an hour agents were at work, brighter the more
of them, warm by the sun and blue away from it, as light lies on water; a white one is an hour
you typed in, and nothing else is as bright; a dark one was quiet. So no two people's are alike,
and it says nothing of what was worked on. Turned off (it shows the hours you keep), the water is
only water (:func:`_ripples`).

**The sky** (:data:`SKIES`) is the period's own by default (:func:`sky_of`): *Dusk*; *Night shift*,
a moon, when much of the work was overnight; or *Dawn*, *Deep blue* if you choose.

**The words** are ``words``' two lines, the size they fit at (:func:`_headline`), and one small
figure. *Relax* with its full stop the calm dot, the question, and rlx's sign and address are one
choice (:attr:`CardChoices.mark`): without them the card is the person's alone. No figure that was
not measured, and no name unless ``names`` is on.

:func:`draw_card` gives a PNG: no network, and no font or imaging library asked of the system.
:func:`scene` alone, at a few dozen pixels across, is what the app previews in the terminal.
"""

from __future__ import annotations

import random
import textwrap
from dataclasses import dataclass
from typing import Literal

from aisquare.core import drawing
from aisquare.core.drawing import RGB, Canvas, mix, rgb, stops
from aisquare.core.glyph import MARK_PATH, VIEW_BOX
from aisquare.services.share import words
from aisquare.services.share.highlight import Highlight, Hours

Shape = Literal["wide", "square", "portrait", "story"]
SIZES: dict[Shape, tuple[int, int]] = {
    "wide": (1200, 627),
    "square": (1080, 1080),
    "portrait": (1080, 1350),
    "story": (1080, 1920),
}
"""Each shape's pixels: LinkedIn's and X's wide one, a square, the feed's tallest, a story."""
SHAPE_LABELS: dict[Shape, str] = {
    "wide": "Wide", "square": "Square", "portrait": "Portrait", "story": "Story",
}  # fmt: skip

INK = rgb("#F4F3F0")
"""The words: a warm white."""
DOT = rgb("#14B8A6")
"""The signature's full stop: rlx's calm dot."""
BLUE = rgb("#2F74F0")
"""rlx's blue, the light far from the sun."""
WHITE = (255, 255, 255)

STORY_TOP, STORY_BOTTOM = 250, 340
"""A story's rows its app draws over, at the top and the bottom: no words there."""

ROW_GROWTH = 1.16
"""How much deeper each day's row of water is than the one before: nearer you."""

THINNEST = {"wide": 8.0, "square": 10.0, "portrait": 10.0, "story": 10.0}
"""The least a light's height, in pixels: a phone shows a card at about a third of its size."""

FAINTEST, BRIGHTEST = 0.5, 0.92
"""What an agent's light is laid on at, from the fewest at work in an hour to the most: always
under yours, which is all but white."""

Sky = Literal["dusk", "night", "dawn", "deep"]


@dataclass(frozen=True)
class SkyInks:
    """One sky's colours."""

    name: str
    above: tuple[tuple[float, RGB], ...]
    """Down the sky, 0 at the top to 1 at the horizon."""
    water: tuple[tuple[float, RGB], ...]
    far: RGB
    """The wide light around the sun."""
    near: RGB
    """The close light, and the sun's light on the water."""
    body: tuple[tuple[float, RGB], ...]
    """Down the sun, or the moon."""
    warm: RGB
    """Your line of the headline."""
    light: RGB
    """The agents' lights nearest the sun: never near white, which is yours."""
    cool: RGB
    """The lights farthest from it."""
    up: float = 0.28
    """How far the sun's middle is above the horizon, in its radii."""
    size: float = 1.0
    """Its radius, of the shape's own."""
    across: float | None = None
    """Where it stands, of the width; the shape's own place with none."""
    stars: int = 0


def _c(*pairs: tuple[float, str]) -> tuple[tuple[float, RGB], ...]:
    return tuple((at, rgb(colour)) for at, colour in pairs)


SKIES: dict[Sky, SkyInks] = {
    "dusk": SkyInks(
        "Dusk",
        above=_c((0, "#08090B"), (0.35, "#0A1328"), (0.72, "#143064"), (1, "#35589C")),
        water=_c((0, "#16264E"), (0.3, "#0C1530"), (1, "#08090B")),
        far=rgb("#3A1A14"),
        near=rgb("#8A4424"),
        body=_c((0, "#FFE9B8"), (1, "#FF9466")),
        warm=rgb("#FFC48A"),
        light=rgb("#FFAE66"),
        cool=BLUE,
    ),
    "night": SkyInks(
        "Night shift",
        above=_c((0, "#05060A"), (0.5, "#090F20"), (1, "#12244C")),
        water=_c((0, "#0E1C3C"), (0.3, "#0A1226"), (1, "#06070A")),
        far=rgb("#0E2040"),
        near=rgb("#243A62"),
        body=_c((0, "#F6F4EA"), (1, "#C8D6F0")),
        warm=rgb("#DCE6FA"),
        light=rgb("#9DB9F2"),
        cool=BLUE,
        up=1.75,
        size=0.5,
        across=0.8,
        stars=110,
    ),
    "dawn": SkyInks(
        "Dawn",
        above=_c((0, "#08090B"), (0.4, "#0C2530"), (0.8, "#1F535E"), (1, "#4F8482")),
        water=_c((0, "#173E48"), (0.35, "#0B2029"), (1, "#07090C")),
        far=rgb("#2C2214"),
        near=rgb("#6A4828"),
        body=_c((0, "#FFF6DA"), (1, "#FFC07C")),
        warm=rgb("#FFDCA4"),
        light=rgb("#F2BE72"),
        cool=rgb("#2FB8AC"),
        up=0.05,
    ),
    "deep": SkyInks(
        "Deep blue",
        above=_c((0, "#08090B"), (0.5, "#0A1226"), (1, "#16357A")),
        water=_c((0, "#12265A"), (0.35, "#0A1126"), (1, "#08090B")),
        far=rgb("#0C2048"),
        near=rgb("#1E4488"),
        body=_c((0, "#DCE9FF"), (1, "#5E97FF")),
        warm=rgb("#A9C8FF"),
        light=rgb("#78A5FF"),
        cool=BLUE,
    ),
}

NIGHT_SHARE = 0.38
"""The share of the work overnight from which the card is the night shift's."""


def sky_of(week: Highlight) -> Sky:
    """The period's own sky: the night's when much of the work was done overnight."""
    return "night" if week.night_share >= NIGHT_SHARE else "dusk"


@dataclass(frozen=True)
class CardChoices:
    """What you chose for the card; each has a default that needs no choosing."""

    line: str = ""
    """The second line; none when it is empty."""
    angle: str | None = None
    """The first line's (``words.angles``' key); the strongest with none."""
    sky: Sky | None = None
    hours: bool = True
    """The lights are your week's own hours."""
    names: bool = False
    """The projects' names, under the week's."""
    mark: bool = True
    """rlx's mark: its sign and address at the top, *Relax.* and the question at the foot."""


@dataclass(frozen=True)
class Place:
    """Where a shape's parts go, in pixels."""

    width: int
    height: int
    margin: int
    top: int
    """The first row words may take."""
    foot: int
    """The signature's baseline."""
    horizon: int
    water_end: int
    """Where the last row of light ends."""
    sun: tuple[float, float]
    """The sun's middle across, and its radius."""
    headline: tuple[int, int, int]
    """Its first baseline, the most its size may be, and the width it has."""
    small: int
    """The small type's size."""


def place_of(shape: Shape) -> Place:
    width, height = SIZES[shape]
    if shape == "wide":
        return Place(
            width, height, 56, 46, height - 34, 378, height - 84, (width * 0.765, 100),
            (172, 62, 680), 22,
        )  # fmt: skip
    if shape == "square":
        return Place(
            width, height, 76, 72, height - 66, 636, height - 180, (width / 2, 108),
            (242, 78, width - 152), 27,
        )  # fmt: skip
    if shape == "portrait":
        return Place(
            width, height, 80, 80, height - 76, 790, height - 196, (width / 2, 168),
            (282, 88, width - 160), 29,
        )  # fmt: skip
    return Place(
        width, height, 80, STORY_TOP, height - STORY_BOTTOM, 1010, height - STORY_BOTTOM - 130,
        (width / 2, 204), (STORY_TOP + 236, 88, width - 160), 30,
    )  # fmt: skip


def scene(
    width: int,
    height: int,
    horizon: int,
    water_end: int,
    sun: tuple[float, float],
    margin: int,
    hours: Hours | None,
    inks: SkyInks,
    *,
    fine: bool = True,
    thinnest: float = 1.0,
) -> Canvas:
    """The picture without its words: sky, sun, water and the week's lights on it, or with no
    ``hours`` only the sun's own light (:func:`_ripples`). ``fine``: the
    stars and the line of the horizon too, which a preview is too small for. ``thinnest``: the
    least a light's height."""
    canvas = Canvas(width, height)
    across, radius = _sun_at(width, sun, inks)
    reach = sun[1]
    middle = horizon - radius * inks.up
    canvas.down(lambda t: stops(inks.above, t), 0, horizon)
    canvas.down(lambda t: stops(inks.water, t), horizon, height)
    if inks.stars and fine:
        _stars(canvas, inks.stars, horizon)
    canvas.glow(across, horizon, reach * 4.2, inks.far, bottom=horizon, flat=0.7)
    canvas.glow(across, middle, reach * 1.75, inks.near, bottom=horizon, flat=0.8)
    canvas.disc(across, middle, radius, lambda t: stops(inks.body, t), below=horizon)
    canvas.glow(across, horizon, reach * 1.9, inks.near, 0.6, top=horizon, flat=1.1)
    if fine:
        canvas.run(horizon, 0, width, mix(inks.water[0][1], inks.near, 0.5))
    if hours is None:
        _ripples(canvas, horizon, water_end, across, inks, thinnest)
    else:
        _lights(canvas, horizon, water_end, across, margin, hours, inks, thinnest)
    return canvas


def _stars(canvas: Canvas, many: int, horizon: int) -> None:
    sky = random.Random(3)
    for _ in range(many):
        x, y = sky.uniform(0, canvas.width), sky.uniform(0, horizon * 0.86)
        canvas.disc(x, y, sky.uniform(0.7, 1.7), INK, sky.uniform(0.15, 0.7))


RIPPLES = (0.30, 0.46, 0.38, 0.56, 0.44, 0.62, 0.40)
"""How wide each unbroken line of light is, of the card, from the horizon down."""
RIPPLE_STEPS = 16
"""How many times each is laid on, narrower each time."""


def _ripples(
    canvas: Canvas, horizon: int, water_end: int, across: float, inks: SkyInks, thinnest: float
) -> None:
    """The sun's own light on the water, for a person who shows no hours: long unbroken lines,
    the same on everyone's card, with nothing in them to count."""
    depths = [ROW_GROWTH**row for row in range(len(RIPPLES))]
    unit = (water_end - horizon) / sum(depths)
    top = float(horizon)
    for row, (depth, share) in enumerate(zip(depths, RIPPLES, strict=True)):
        tall = max(unit * depth * 0.2, min(thinnest * 0.6, unit * depth * 0.5))
        middle = top + unit * depth * 0.6
        wide = canvas.width * share
        left = across - wide / 2 + canvas.width * (0.03 if row % 2 else -0.02)
        for step in range(RIPPLE_STEPS):  # shorter, so brighter, toward its middle: no hard end
            part = 1 - 0.8 * step / RIPPLE_STEPS
            canvas.pill(
                left + wide * (1 - part) / 2,
                middle - tall / 2,
                wide * part,
                tall,
                inks.light,
                0.62 / RIPPLE_STEPS,
            )
        top += unit * depth


def _lights(
    canvas: Canvas,
    horizon: int,
    water_end: int,
    across: float,
    margin: int,
    hours: Hours,
    inks: SkyInks,
    thinnest: float,
) -> None:
    """Seven rows of 24, each row deeper than the one before it."""
    most = max((one.agents for day in hours for one in day), default=0.0) or 1.0
    depths = [ROW_GROWTH**day for day in range(7)]
    unit = (water_end - horizon) / sum(depths)
    cell = (canvas.width - 2 * margin) / 24
    top = float(horizon)
    for day, depth in enumerate(depths):
        row = unit * depth
        tall = max(min(row * 0.42, cell * 0.6), min(thinnest, row * 0.7))
        middle = top + row * 0.6
        for hour, one in enumerate(hours[day]):
            left = margin + cell * hour
            away = min(1.0, abs(left + cell / 2 - across) / (canvas.width * 0.46))
            if one.typed:
                colour, alpha = WHITE, 0.97
            elif one.agents > 0.02:
                colour = mix(inks.light, inks.cool, away**0.85)
                alpha = FAINTEST + (BRIGHTEST - FAINTEST) * (one.agents / most) ** 0.6
            else:
                colour, alpha = inks.cool, 0.12
            canvas.pill(left + cell * 0.1, middle - tall / 2, cell * 0.8, tall, colour, alpha)
        top += row


# --- the words ------------------------------------------------------------------------------

ORPHAN = 8
"""A last row shorter than this is a word left alone: a smaller size comes before it."""

TRACKING = -0.02
"""The headline's letters, a touch closer than typed."""


ROWS = 4
"""The most rows the headline is set in, until it would be too small to read."""

LEADING = 1.2
"""From one row of the headline to the next, in its size."""

BELOW = 0.24
"""How far a letter's tail goes under its row, in its size."""


def _sun_at(width: int, sun: tuple[float, float], inks: SkyInks) -> tuple[float, float]:
    """The sun's middle across, or the moon's, and its radius: a sky may move it and size it."""
    return sun[0] if inks.across is None else width * inks.across, sun[1] * inks.size


def _room(place: Place, inks: SkyInks) -> float:
    """How far the headline may go down from its first row: to just above the sun where that
    stands in its columns, so no word is ever set on it, else to the horizon."""
    at, _most, wide = place.headline
    across, radius = _sun_at(place.width, place.sun, inks)
    beside = across - radius >= place.margin + wide
    ends = place.horizon if beside else place.horizon - radius * (inks.up + 1)
    return ends - place.small - at


def _headline(
    first: tuple[str, ...], yours: str, *, most: int, wide: int, tall: float
) -> tuple[int, list[str], list[str]]:
    """The size and the rows the two lines are set in: the first as it breaks, yours wrapped when
    it must be, as large as fits ``wide`` pixels across and ``tall`` down, in :data:`ROWS` rows."""
    for size in range(most, 23, -2):
        fits = int(wide / (size * (drawing.advance() + TRACKING)))
        mine = textwrap.wrap(yours, fits) if fits > 0 else [yours]
        longest = max(len(line) for line in [*first, *mine])
        alone = len(mine) > 1 and len(mine[-1]) < ORPHAN and size > most * 0.6
        many = len(first) + len(mine)
        if size * ((many - 1) * LEADING + BELOW) > tall:
            continue
        if longest <= fits and not alone and (many <= ROWS or size <= 30):
            return size, list(first), mine
    return 24, list(first), [yours]


def draw_card(
    week: Highlight, shape: Shape = "portrait", choices: CardChoices | None = None
) -> bytes:
    """The card as a PNG at ``shape``'s size."""
    picked = choices if choices is not None else CardChoices()
    place = place_of(shape)
    inks = SKIES[picked.sky or sky_of(week)]
    hours = week.hours if picked.hours else None
    canvas = scene(
        place.width, place.height, place.horizon, place.water_end, place.sun, place.margin,
        hours, inks, thinnest=THINNEST[shape],
    )  # fmt: skip
    offered = words.angles(week)
    angle = next((a for a in offered if a.key == picked.angle), offered[0])
    _draw_top(canvas, place, week, angle, picked, shape)
    _draw_headline(canvas, place, week, angle, picked, inks)
    _draw_foot(canvas, place, week, picked, shape)
    canvas.grain(2)
    return canvas.png(note="rlx")


def _draw_top(
    canvas: Canvas,
    place: Place,
    week: Highlight,
    angle: words.Angle,
    picked: CardChoices,
    shape: Shape,
) -> None:
    """rlx's mark with its address beside it; which week or month this is, and under it the one
    small figure and the projects' names. The square has room for one of those two."""
    tall = place.small * 1.9
    base = place.top + tall * 0.88
    if picked.mark:
        scale = tall / VIEW_BOX[1]
        canvas.path(MARK_PATH, place.margin, place.top, scale, INK)
        after = place.margin + VIEW_BOX[0] * scale + place.small * 0.8
        canvas.text(after, base, words.LINK, place.small * 0.82, INK, weight="medium", alpha=0.66)
    named = ", ".join(week.projects[:3]) if picked.names else ""
    under = [line for line in (words.small_line(week, angle.key), named) if line]
    if shape == "square":
        under = under[-1:]
    right = place.width - place.margin
    canvas.text(
        right, base, period_line(week), place.small, INK, weight="medium", anchor="end", alpha=0.8
    )
    for row, line in enumerate(under, start=1):
        canvas.text(
            right, base + place.small * 1.42 * row, drawing.drawable(line), place.small * 0.86,
            INK, weight="medium", anchor="end", alpha=0.72,
        )  # fmt: skip


def period_line(week: Highlight) -> str:
    """``week 50``; a month with its style: ``November: Night shift``."""
    return week.label if week.period == "week" else f"{week.label}: {words.style_of(week)}"


def _draw_headline(
    canvas: Canvas,
    place: Place,
    week: Highlight,
    angle: words.Angle,
    picked: CardChoices,
    inks: SkyInks,
) -> None:
    at, most, wide = place.headline
    yours = drawing.drawable(words.second_line(picked.line))
    size, first, mine = _headline(angle.lines, yours, most=most, wide=wide, tall=_room(place, inks))
    y = float(at)
    for line, colour in [*((line, INK) for line in first), *((line, inks.warm) for line in mine)]:
        canvas.text(place.margin, y, line, size, colour, tracking=TRACKING)
        y += size * LEADING


def _draw_foot(
    canvas: Canvas, place: Place, week: Highlight, picked: CardChoices, shape: Shape
) -> None:
    """What the lights are, and the signature."""
    right = place.width - place.margin
    size = 40 if shape == "wide" else 60
    if picked.hours:
        key = lights_key(week)
        if shape == "wide":  # between the signature and the question, on their line
            canvas.text(place.width * 0.425, place.foot, key, 17, INK, weight="medium",
                        anchor="middle", alpha=0.66)  # fmt: skip
        else:
            canvas.text(place.margin, place.foot - size * 1.5, key, place.small * 0.88, INK,
                        weight="medium", alpha=0.72)  # fmt: skip
    if not picked.mark:
        return
    canvas.text(place.margin, place.foot, "Relax", size, INK, tracking=TRACKING)
    dot = size * 0.125
    after = place.margin + size * (drawing.advance() + TRACKING) * 5 + dot + size * 0.06
    canvas.disc(after, place.foot - dot, dot * 2.4, DOT, 0.22)
    canvas.disc(after, place.foot - dot, dot, DOT)
    canvas.text(
        right, place.foot, words.QUESTION, place.small, INK, weight="medium", anchor="end",
        alpha=0.88,
    )  # fmt: skip


def lights_key(week: Highlight) -> str:
    """What the lights are, for someone who has never seen one of these."""
    days = "Mon to Sun" if week.period == "week" else "a typical week"
    return f"{days}, hour by hour. lit: agents, white: me"


# --- the preview ------------------------------------------------------------------------------

PREVIEW_SAMPLES = 4
"""How many times finer than the terminal's half cells the preview is drawn, then averaged."""


def preview(
    week: Highlight, shape: Shape, choices: CardChoices, columns: int, rows: int
) -> list[list[RGB]]:
    """The card's picture as ``columns`` by ``rows`` colours, for a terminal's half cells."""
    place = place_of(shape)
    fine = PREVIEW_SAMPLES
    across, down = columns * fine / place.width, rows * fine / place.height
    canvas = scene(
        columns * fine, rows * fine, round(place.horizon * down), round(place.water_end * down),
        (place.sun[0] * across, place.sun[1] * down), round(place.margin * across),
        week.hours if choices.hours else None, SKIES[choices.sky or sky_of(week)],
        fine=False,
    )  # fmt: skip
    many = fine * fine
    picture = []
    for row in range(rows):
        lines = canvas.rows[row * fine : (row + 1) * fine]
        colours = []
        for column in range(columns):
            at, end = column * fine * 3, (column + 1) * fine * 3
            red, green, blue = (
                sum(sum(line[at + channel : end : 3]) for line in lines) // many
                for channel in range(3)
            )
            colours.append((red, green, blue))
        picture.append(colours)
    return picture
