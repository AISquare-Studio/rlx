"""The sidebar's highlighted row is one band, edge to edge; a group header is not (SB1).

With the pinned project rlx open, a member of the group app, the group's header drew a
full-width band (its ``background: $boost``, how every header was drawn), so app read as the
open row; rlx's real highlight was a translucent ``$primary`` over part of its line, inside
the card's padding and the group's guide line.

Now the highlighted row (a project's title, an agent, a group's header, an action row, ⚙
Settings) draws a band across the sidebar's whole width, in the lift's colour that header
band took, solid so it stands clear of both card stripes, its text bold, a one-cell accent at
its left edge in the theme's ``primary`` made to read there. A header that is not highlighted
draws the list's own ground, as the action rows and the list's empty space do. Read from the
screen as composited, cell by cell.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from textual.color import Color
from textual.pilot import Pilot
from textual.theme import BUILTIN_THEMES, Theme

from aisquare.cli.ui import theme as ui_theme
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.sidebar import (
    SETTINGS_KEY,
    AgentRow,
    GroupHeader,
    ProjectCard,
    ProjectTitle,
    SpawnButton,
    StartCaptain,
)
from aisquare.core import experimental
from aisquare.core.store import store_session
from aisquare.services import project_groups as groups_service
from aisquare.services import settings as settings_service
from tests.test_ui_agent_mark_contrast import contrast
from tests.test_ui_shell import Script, drive, fleet_app, seed, settle, status
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

Cell = tuple[str, str, str]
"""One cell of the sidebar as drawn: its character, its ground and its ink (:func:`_hex`)."""

APART = 1.1
"""How far the band stands from each ground beside it, as a contrast ratio: a card's two
stripes are about 1.07:1 apart, so a band nearer than this reads as one more stripe."""


@pytest.fixture
def owners_list(tmp_path: Path, script: Script) -> None:
    """The owner's list: rlx pinned, in the group app with site; the group tools holding
    scripts; docs and notes loose. An agent in rlx's card and one in docs'."""
    seed(
        tmp_path,
        ("prj_rlx", "rlx", None),
        ("prj_site", "site", None),
        ("prj_scripts", "scripts", None),
        ("prj_docs", "docs", None),
        ("prj_notes", "notes", None),
    )
    with store_session() as store:
        groups_service.create_group(store, "app", ["prj_rlx", "prj_site"])
        groups_service.create_group(store, "tools", ["prj_scripts"])
        groups_service.pin(store, "prj_rlx")
    script["prj_rlx"] = [status("prj_rlx", "manager", "manager", "working")]
    script["prj_docs"] = [status("prj_docs", "coder", "coder", "working")]


def _hex(colour: Color) -> str:
    """``#rrggbb``, lower case: Rich's and Textual's spellings of one colour compare equal."""
    return colour.hex.lower()


def _drawn(app: FleetApp, y: int) -> list[Cell]:
    """Screen row ``y`` across the sidebar's width, as the compositor draws it."""
    side = app.sidebar.region
    strips = app.screen._compositor.render_full_update(simplify=True).strips
    (strip,) = strips[y]
    cells: list[Cell] = []
    for segment in strip:
        style = segment.style
        ground = style.bgcolor if style is not None else None
        ink = style.color if style is not None else None
        for character in segment.text:
            cells.append(
                (
                    character,
                    ground.get_truecolor().hex.lower() if ground is not None else "",
                    ink.get_truecolor().hex.lower() if ink is not None else "",
                )
            )
    return cells[side.x : side.right]


def _grounds(cells: list[Cell]) -> set[str]:
    return {ground for _, ground, _ in cells}


def _rgb(hex_colour: str) -> tuple[int, int, int]:
    return Color.parse(hex_colour).rgb


async def _highlight(app: FleetApp, key: str) -> None:
    """``key``'s row highlighted while the keyboard is in neither pane: the band, not the
    keyboard's bar (R16, ``test_ui_focus_highlight``)."""
    app.sidebar.select(key)
    app.screen.set_focus(None)
    await settle(app)


def _row_key(app: FleetApp, row: str) -> tuple[str, int]:
    """The highlight's key for ``row`` and the screen row it is drawn on."""
    if row.startswith("agent:"):
        agent = next(a for a in app.sidebar.query(AgentRow) if a.selection_key == row)
        return row, agent.region.y
    card = app.sidebar.query_one(f"#card-{row}", ProjectCard)
    return f"project:{row}", card.region.y


@pytest.mark.usefixtures("owners_list")
@pytest.mark.parametrize(
    "row",
    ["prj_rlx", "prj_docs", "agent:agt_rlx_manager"],
    ids=["a title in a group", "a loose title", "an agent in a group's card"],
)
@pytest.mark.parametrize("theme", ["rlx", "textual-light"])
def test_the_band_covers_every_cell_of_the_sidebar_at_its_row(row: str, theme: str) -> None:
    """Every cell of the highlighted row, from the sidebar's first column to its last, draws
    the band's ground: no gap at the card's or the row's padding, none under the group's guide
    line. Its first cell is the accent, ``▎`` in its ink (``$rlx-band-accent``). The rows above
    and below it draw none of it."""

    async def go(pilot: Pilot[None]) -> tuple[list[list[Cell]], dict[str, str], Color]:
        app = fleet_app(pilot)
        app.theme = theme
        await settle(app)
        key, y = _row_key(app, row)
        await _highlight(app, key)
        rows = [_drawn(app, y - 1), _drawn(app, y), _drawn(app, y + 1)]
        return rows, app.get_css_variables(), app.sidebar.background_colors[1]

    (above, here, below), variables, ground = drive(go)
    assert len(here) == 30, here
    assert len(_grounds(here)) == 1, here  # one ground, edge to edge
    assert here[0][0] == "▎", here[0]
    assert here[0][2] == _hex(Color.parse(variables[ui_theme.BAND_ACCENT_VARIABLE])), here[0]
    band = _hex(ground + Color.parse(variables[ui_theme.BAND_VARIABLE]))
    assert _grounds(here) == {band}, (here, band)
    assert band not in _grounds(above) | _grounds(below), (above, below)


@pytest.mark.usefixtures("owners_list")
@pytest.mark.parametrize("theme", ["rlx", "textual-dark"])
def test_a_group_header_not_highlighted_draws_the_ground_of_the_rows_around_it(
    theme: str,
) -> None:
    """With rlx highlighted, app's header (rlx's own group) and tools' draw the list's own
    ground in every cell, as the action rows above them and the list's empty space below do:
    no band. (Cards are striped: a header is not a card, and was never drawn as one.) The
    captain's Start row is one of those rows only while the captain is on: it ships off, and
    then no Start row is mounted."""

    async def go(pilot: Pilot[None]) -> tuple[dict[str, set[str]], dict[str, str], Color]:
        app = fleet_app(pilot)
        app.theme = theme
        await settle(app)
        await _highlight(app, "project:prj_rlx")
        headers = {h.group.name: h.region.y for h in app.sidebar.query(GroupHeader)}
        last = max(card.region.bottom for card in app.sidebar.query(ProjectCard))
        rows = {
            "Spawn agent": app.sidebar.query_one(SpawnButton).region.y,
            "app": headers["app"],
            "tools": headers["tools"],
            "the empty list": last,
        }
        if experimental.captain_enabled():
            rows["Start captain"] = app.sidebar.query_one(StartCaptain).region.y
        else:  # it ships off (CI's captain-off leg): no captain section, so no Start row
            assert not app.sidebar.query(StartCaptain), "the captain is off: no Start row"
        grounds = {name: _grounds(_drawn(app, y)) for name, y in rows.items()}
        return grounds, app.get_css_variables(), app.sidebar.background_colors[1]

    grounds, variables, list_ground = drive(go)
    (ground,) = grounds["the empty list"]
    assert grounds == {name: {ground} for name in grounds}, grounds
    assert ground != _hex(list_ground + Color.parse(variables[ui_theme.BAND_VARIABLE]))


@pytest.mark.usefixtures("owners_list")
def test_the_band_is_the_themes_colour() -> None:
    """The band as drawn is the colour the theme gives it (:func:`theme.band_colour`), so it
    changes with the theme: textual-dark's, then textual-light's, drawn in one app."""

    async def go(pilot: Pilot[None]) -> dict[str, set[str]]:
        app = fleet_app(pilot)
        seen = {}
        for theme in ("textual-dark", "textual-light"):
            app.theme = theme
            await settle(app)
            key, y = _row_key(app, "prj_rlx")
            await _highlight(app, key)
            seen[theme] = _grounds(_drawn(app, y))
        return seen

    seen = drive(go)
    expected = {
        name: _hex(Color.parse(ui_theme.band_colour(BUILTIN_THEMES[name])))
        for name in ("textual-dark", "textual-light")
    }
    assert seen == {name: {colour} for name, colour in expected.items()}, (seen, expected)
    assert expected["textual-dark"] != expected["textual-light"]


THEMES: dict[str, Theme] = {
    **{name: theme for name, theme in BUILTIN_THEMES.items() if not theme.ansi},
    "rlx": ui_theme.RLX_THEME,
}


@pytest.mark.parametrize("name", sorted(THEMES))
def test_the_band_stands_clear_of_both_stripes_and_the_list(name: str) -> None:
    """Solid, the band is one colour on every ground its row is on, and stands apart from each:
    the list's ground (a header's, an action row's) and a card's two stripes. Laid over its row
    as the header's translucent boost was, it landed on the other stripe (rlx: ``#1B1C20`` over
    one stripe, ``#1A1B20`` the other), one more stripe and not the highlight."""
    theme = THEMES[name]
    colours = theme.to_color_system().generate()
    band = Color.parse(ui_theme.band_colour(theme))
    assert band.a == 1.0, band
    ground = Color.parse(colours["background"])
    for under in ("background", "surface", "panel"):
        drawn = ground + Color.parse(colours[under])
        assert contrast(band.rgb, drawn.rgb) >= APART, (name, under, band.hex, drawn.hex)


@pytest.mark.parametrize("name", sorted(THEMES))
def test_the_accent_reads_as_a_mark_on_the_band(name: str) -> None:
    """The accent is a mark: 3:1 or more on the band, on the faded side too (the manager's call
    on #6). The theme's ``primary`` itself measured 1.69:1 on flexoki's band and 2.23:1 on
    textual-dark's; it is kept where it reads (rlx's ``#2F74F0`` is moved least)."""
    theme = THEMES[name]
    band = Color.parse(ui_theme.band_colour(theme))
    accent = Color.parse(ui_theme.band_accent_colour(theme))
    faded = band.blend(accent, ui_theme.FADE_OPACITY)
    assert contrast(accent.rgb, band.rgb) >= 3.0, (name, accent.hex, band.hex)
    assert contrast(faded.rgb, band.rgb) >= 3.0, (name, faded.hex, band.hex)


READ_ON = ["rlx", "atom-one-dark", "catppuccin-macchiato", "gruvbox", "solarized-dark"]
"""The themes whose highlighted line drew a cell below its floor while the band was built: a
chip's tone (catppuccin-macchiato's ● 1.00:1 on the bar, gruvbox's ◔ 1.06:1), a muted ⋯ or ♪
(solarized-dark 2.26:1), and a stale ⋯ left in the bar's text colour on the band (rlx 1.54:1)."""


@pytest.mark.parametrize(
    ("silence", "power_saver"),
    [(False, False), (True, False), (False, True)],
    ids=["sound on", "silenced", "power saver on"],
)
def test_everything_on_a_highlighted_line_reads(
    silence: bool, power_saver: bool, tmp_path: Path, script: Script
) -> None:
    """A card's header and the Settings bar are lines: highlighted, every cell on them is on the
    band or the keyboard's bar, the chips, the ⋯, power saver's ↯ (muted, or lit in the accent:
    QT1) and silence's ♪ beside the row included. Each takes the line's own text colour there,
    as an agent's row does: 4.5:1 or more on the bar (text, where the keyboard is), 3:1 on the
    band (the faded side; the manager's call on #6). Read band, bar, band: the keyboard moving
    back leaves no cell in the bar's colours."""
    seed(tmp_path, ("prj_a", "proj", None), ("prj_b", "other", None))
    script["prj_a"] = [
        status("prj_a", "c1", "coder", "working"),
        status("prj_a", "c2", "coder", "attention", minute=1),
        status("prj_a", "c3", "coder", "limited", minute=2),
    ]
    if silence:
        settings_service.set_display_choice("bell", False)
    if power_saver:
        settings_service.set_power_saver(True)

    async def go(pilot: Pilot[None]) -> list[tuple[str, str, bool, str, float]]:
        app = fleet_app(pilot)
        await settle(app)
        low = []
        for theme in READ_ON:
            app.theme = theme
            for key, line in (("project:prj_a", "#card-prj_a"), (SETTINGS_KEY, "#settings-bar")):
                for keyboard in (False, True, False):
                    app.sidebar.select(key)
                    if keyboard:
                        app.sidebar.focus()
                    else:
                        app.screen.set_focus(None)
                    await settle(app)
                    floor = 4.5 if keyboard else 3.0
                    y = app.sidebar.query_one(line).region.y
                    for char, ground, ink in _drawn(app, y):
                        if not char.strip() or not ground or not ink:
                            continue
                        ratio = contrast(_rgb(ink), _rgb(ground))
                        if ratio < floor:
                            low.append((theme, key, keyboard, char, round(ratio, 2)))
        return low

    assert drive(go) == []


def _runs(cells: list[Cell]) -> list[tuple[str, str]]:
    """``cells`` as runs of one ground each: ``(ground, characters)``, left to right."""
    runs: list[tuple[str, str]] = []
    for character, ground, _ in cells:
        if runs and runs[-1][0] == ground:
            runs[-1] = (ground, runs[-1][1] + character)
        else:
            runs.append((ground, character))
    return runs


@pytest.mark.parametrize("theme", ["rlx", "nord", "textual-light"])
def test_m_on_the_highlighted_card_shows_both_the_mark_and_the_highlight(
    theme: str, tmp_path: Path, script: Script
) -> None:
    """``m`` marks the highlighted card (shift+click's twin): its header takes the marked tint,
    and the highlight stays in sight. The tint is the line's ground; the title draws the
    keyboard's bar on its own cells, its text 4.5:1 or more there. With the keyboard gone the
    title draws the band, and the line its accent, made to read on the tint (3:1): the band and
    the tint are all but one colour in some themes (nord). Drawn across the line, as SB1 first
    drew it, the band and the bar lost to the tint: the keyboard's bar went, its dark text left
    on the tint at 2.91:1, and the band's accent read 2.00:1 there. The highlight moved on, the
    card is the tint alone, edge to edge, with no accent."""
    seed(tmp_path, ("prj_a", "alpha", None), ("prj_b", "beta", None))
    script["prj_a"] = [status("prj_a", "c1", "coder", "working")]

    async def go(
        pilot: Pilot[None],
    ) -> tuple[list[Cell], list[Cell], list[Cell], tuple[int, int], dict[str, str], list[Color]]:
        app = fleet_app(pilot)
        app.theme = theme
        await settle(app)
        app.sidebar.select("project:prj_a")
        app.sidebar.focus()
        await settle(app)
        await pilot.press("m")
        await settle(app)
        assert app.sidebar.marked_ids() == ["prj_a"]
        card = app.sidebar.query_one("#card-prj_a", ProjectCard)
        y = card.region.y
        keyboard = _drawn(app, y)
        app.screen.set_focus(None)
        await settle(app)
        band = _drawn(app, y)
        await _highlight(app, "project:prj_b")
        left = _drawn(app, y)
        title = card.query_one(ProjectTitle).region
        side = app.sidebar.region.x
        return (
            keyboard,
            band,
            left,
            (title.x - side, title.right - side),
            app.get_css_variables(),
            ui_theme.marked_tints(app.current_theme),
        )

    keyboard, band, left, (start, end), variables, tints = drive(go)
    stripes = {_hex(tint) for tint in tints}
    assert len(_grounds(left)) == 1 and _grounds(left) <= stripes, _runs(left)  # marked alone
    assert left[0][0] != "▎", left[0]
    bar = _hex(Color.parse(variables[ui_theme.HIGHLIGHT_VARIABLE]))
    for cells, highlight in ((keyboard, bar), (band, None)):
        outside = cells[:start] + cells[end:]
        assert len(_grounds(outside)) == 1 and _grounds(outside) <= stripes, _runs(cells)
        inside = _grounds(cells[start:end])
        assert len(inside) == 1 and not inside & stripes, _runs(cells)
        if highlight is not None:
            assert inside == {highlight}, _runs(cells)
    title = [(char, ground, ink) for char, ground, ink in keyboard[start:end] if char.strip()]
    assert "".join(char for char, _, _ in title) == "▢alpha", title
    assert min(contrast(_rgb(ink), _rgb(ground)) for _, ground, ink in title) >= 4.5, title
    assert keyboard[0][0] != "▎", keyboard[0]  # the bar is the signal
    edge, tint, ink = band[0]
    assert edge == "▎", band[0]
    assert ink == _hex(Color.parse(variables[ui_theme.BAND_ACCENT_MARKED_VARIABLE])), band[0]
    assert contrast(_rgb(ink), _rgb(tint)) >= ui_theme.MARK_CONTRAST, band[0]


@pytest.mark.usefixtures("owners_list")
@pytest.mark.parametrize(
    "how", ["highlighted", "unmarked"], ids=["highlighted as it comes", "unmarked as it comes"]
)
def test_the_keyboard_coming_puts_every_cell_of_the_line_on_the_bar(how: str) -> None:
    """The card's line takes the highlight, or its card leaves the multi-selection, in the tick
    the keyboard comes to the sidebar: the bar is every cell of the line, its ▾ and chips too.
    The keyboard's restyle reached the row, its line and the ⋯ alone (``KEYBOARD_STYLED``); the
    line's own restyle, run first, had left the ▾ and chips a style on the band's ground, which
    a widget caches from its parents' until its own restyle: they stayed on the band."""

    async def go(pilot: Pilot[None]) -> tuple[list[Cell], dict[str, str]]:
        app = fleet_app(pilot)
        await settle(app)
        if how == "highlighted":
            await _highlight(app, "project:prj_notes")
            app.sidebar.select("project:prj_docs")
        else:
            await _highlight(app, "project:prj_docs")
            app.sidebar.toggle_mark("prj_docs")
            await settle(app)
            app.sidebar.toggle_mark("prj_docs")
        app.sidebar.focus()
        await settle(app)
        y = app.sidebar.query_one("#card-prj_docs").region.y
        return _drawn(app, y), app.get_css_variables()

    line, variables = drive(go)
    bar = _hex(Color.parse(variables[ui_theme.HIGHLIGHT_VARIABLE]))
    assert _grounds(line) == {bar}, _runs(line)


def test_the_marked_accent_reads_on_the_tint_in_every_theme() -> None:
    """The accent a marked, highlighted card's header draws reads as a mark on its tint, on
    either card stripe and on the faded side, in every theme offered (an ANSI theme takes its
    text colour, whose ratios no one can know)."""
    themes: dict[str, Theme] = {"rlx": ui_theme.RLX_THEME, **BUILTIN_THEMES}
    low = []
    for name, theme in themes.items():
        if theme.ansi:
            continue
        accent = Color.parse(ui_theme.band_accent_marked_colour(theme))
        for tint in ui_theme.marked_tints(theme):
            plain = ui_theme.contrast_ratio(accent, tint)
            faded = ui_theme.contrast_ratio(ui_theme.faded(accent, tint), tint)
            if min(plain, faded) < ui_theme.MARK_CONTRAST:
                low.append((name, tint.hex, round(plain, 2), round(faded, 2)))
    assert low == [], low
