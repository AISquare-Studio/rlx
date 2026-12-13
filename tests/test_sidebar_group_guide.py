"""OA8: a faint guide line shows which projects belong to each sidebar group.

The owner (2026-12-03): "The group indentation is visible but not visible enough. Draw a faint
vertical guide line in the left-most indent column of a sidebar group, from the group's header
down to its last project, stopping before the next group or ungrouped project."

The line is the left border of each member's card (and of an empty group's line), in the
first of the two indent cells, so the indent keeps its width. Its colour is the theme's text at
``GUIDE_STRENGTH`` over the cell's own ground (``theme.guide_colours``), and the terminal's own
dim grey under its ANSI themes. Every check here reads the cells as drawn (per-cell colour, as
tests/test_board_colours does for the Board, #737).
"""

from __future__ import annotations

import itertools
from pathlib import Path
from typing import Any

import pytest
from rich.segment import Segment
from textual import events
from textual.color import Color
from textual.containers import VerticalScroll
from textual.pilot import Pilot
from textual.strip import Strip
from textual.theme import BUILTIN_THEMES, Theme
from textual.widget import Widget

from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.sidebar import GroupEmptyLine, GroupHeader, ProjectCard, ProjectTitle
from aisquare.cli.ui.theme import BAND_ACCENT_VARIABLE, GUIDE_STRENGTH, RLX_THEME, guide_colours
from aisquare.core.store import store_session
from aisquare.services import project_groups as groups_service
from tests.test_ui_agent_mark_contrast import contrast
from tests.test_ui_shell import (
    Script,
    _as_the_terminal_sends,
    card_for,
    drive,
    fleet_app,
    seed,
    settle,
    status,
    to_the_sidebar,
)
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script

no_real_tmux = _no_real_tmux
script = _script

THEMES: dict[str, Theme] = {**BUILTIN_THEMES, RLX_THEME.name: RLX_THEME}
TERMINALS = sorted(name for name, theme in THEMES.items() if theme.ansi)
READABLE = sorted(set(THEMES) - set(TERMINALS))
"""The 20 themes of known colours."""

VISIBLE = 1.3
"""The least the line may stand off its ground, as a WCAG ratio: a line, not nothing."""
FAINT = 2.5
"""The most: faint, well under text's 4.5:1 (a 25% tint measures 1.37:1 to 2.23:1)."""
GUIDE = "│"
BAR = 8
"""``ansi_bright_black``, the terminal's own dim grey: colour 8 of its 16."""

Cell = tuple[str, str, tuple[int, int, int] | None, tuple[int, int, int] | None, int | None]
"""One row's first cell as drawn: (row, its character, its ink, its ground, its ANSI number)."""


def _rgb(colour: Any) -> tuple[int, int, int] | None:
    triplet = colour.triplet if colour is not None else None
    return (triplet.red, triplet.green, triplet.blue) if triplet is not None else None


def _name(widget: Widget) -> str:
    if isinstance(widget, GroupHeader):
        return f"group:{widget.group.name}"
    if isinstance(widget, GroupEmptyLine):
        return "empty"
    if isinstance(widget, ProjectCard):
        return widget.project.id
    return type(widget).__name__


def _column(app: FleetApp) -> list[Cell]:
    """The list's first column, top to bottom, as drawn: one cell per row of every row shown.
    The rows are checked to touch, so the cells are the screen's column, with no gap. Read off
    the screen, not each row's own render: a member card's line is drawn by its lines (its
    header, its agents), each a widget of its own (SB1)."""
    holder = app.sidebar.query_one("#projects", VerticalScroll)
    shown = [w for w in holder.children if w.display and w.outer_size.height]
    cells: list[Cell] = []
    for above, below in itertools.pairwise(shown):
        assert below.region.y == above.region.bottom, (_name(above), _name(below))
    screen = [strip for (strip,) in app.screen._compositor.render_full_update(simplify=True).strips]
    for widget in shown:
        for y in range(widget.region.y, widget.region.bottom):
            first = _cell_at(screen[y], holder.region.x)
            style = first.style
            ink = style.color if style is not None else None
            ground = style.bgcolor if style is not None else None
            number = ink.number if ink is not None else None
            cells.append((_name(widget), first.text[:1], _rgb(ink), _rgb(ground), number))
    return cells


def _cell_at(strip: Strip, x: int) -> Segment:
    """The one-cell segment drawn at column ``x`` of a screen line."""
    start = 0
    for segment in strip:
        if start + segment.cell_length > x:
            return Segment(segment.text[x - start], segment.style)
        start += segment.cell_length
    raise AssertionError(f"no cell at {x}")


def _runs(rows: list[str]) -> list[str]:
    """``rows`` with each run of one row's lines said once: a row is one or more lines."""
    return [row for i, row in enumerate(rows) if i == 0 or rows[i - 1] != row]


def _lined_exactly(cells: list[Cell], rows: set[str]) -> list[Cell]:
    """The cells that break the rule: the line in every line of ``rows``, and nowhere else."""
    return [cell for cell in cells if (cell[1] == GUIDE) != (cell[0] in rows)]


@pytest.fixture
def seeded(tmp_path: Path, script: Script, isolated_home: Path) -> None:
    """tools: api, cli (no live agent) and site; spare: empty; docs: loose. api and site run an
    agent, so the active-only filter hides cli between them."""
    seed(
        tmp_path,
        ("prj_a", "api", None),
        ("prj_b", "cli", None),
        ("prj_c", "docs", None),
        ("prj_d", "site", None),
    )
    script["prj_a"] = [status("prj_a", "coder-1", "coder", "working")]
    script["prj_d"] = [status("prj_d", "coder-2", "coder", "working")]
    with store_session() as store:
        groups_service.create_group(store, "tools", ["prj_a", "prj_b", "prj_d"])
        groups_service.create_group(store, "spare", [])


LISTED = ["group:tools", "prj_a", "prj_b", "prj_d", "group:spare", "empty", "prj_c"]
MEMBERS = {"prj_a", "prj_b", "prj_d", "empty"}
"""The rows the line runs down: the members' cards and the empty group's line."""


async def _theme(pilot: Pilot[None], name: str) -> FleetApp:
    """The list under ``name``, no row highlighted: a highlighted member's line draws its accent
    in the line's cell (SB1, :func:`test_a_highlighted_members_accent_takes_the_lines_cell`)."""
    app = fleet_app(pilot)
    app.theme = name
    await settle(app)
    app.sidebar.select(None)
    await settle(app)
    return app


@pytest.mark.parametrize("theme", ["textual-dark", "textual-light", "ansi-dark"])
def test_the_line_runs_from_under_the_header_to_the_last_member_and_stops_there(
    theme: str, seeded: None
) -> None:
    """Under each header, in every row of every member and of an empty group's line, and in
    no other row: not on a header, not on the loose card after the groups. Its colour is the
    theme's text at the strength over the cell's own stripe; under an ANSI theme, colour 8."""

    async def go(pilot: Pilot[None]) -> list[Cell]:
        return _column(await _theme(pilot, theme))

    cells = drive(go, size=(100, 30))
    assert _runs([row for row, *_ in cells]) == LISTED, cells
    assert _lined_exactly(cells, MEMBERS) == [], cells
    for row, char, ink, ground, number in cells:
        if char != GUIDE:
            continue
        assert ground is not None or THEMES[theme].ansi, (row, ground)
        if THEMES[theme].ansi:
            assert number == BAR and ground is None, (row, ink, number)
            continue
        assert ink is not None and ground is not None
        expected = Color(*ground).blend(_foreground(theme), GUIDE_STRENGTH)
        assert ink == expected.rgb, (row, ink, ground, expected.hex)


def _foreground(theme: str) -> Color:
    return Color.parse(THEMES[theme].to_color_system().generate()["foreground"])


def test_the_line_is_faint_and_visible_on_every_ground_in_every_theme(seeded: None) -> None:
    """Measured as drawn, every theme of known colours: each cell of the line stands off its
    ground by VISIBLE to FAINT. With one ``$foreground 25%`` for both stripes, Textual laid it
    over the list's ground, not the card's, and it measured 1.00:1 on a stripe in
    catppuccin-mocha and atom-one-light: no line."""

    async def go(pilot: Pilot[None]) -> dict[str, list[float]]:
        out: dict[str, list[float]] = {}
        for theme in READABLE:
            cells = _column(await _theme(pilot, theme))
            assert _lined_exactly(cells, MEMBERS) == [], (theme, cells)
            out[theme] = [
                contrast(ink, ground)
                for _, char, ink, ground, _ in cells
                if char == GUIDE and ink is not None and ground is not None
            ]
            assert len(out[theme]) == sum(cell[0] in MEMBERS for cell in cells), theme
        return out

    measured = drive(go, size=(100, 30))
    assert sorted(measured) == READABLE
    off = {
        theme: f"{min(ratios):.2f}-{max(ratios):.2f}"
        for theme, ratios in measured.items()
        if min(ratios) < VISIBLE or max(ratios) > FAINT
    }
    assert off == {}, off


def test_every_theme_has_the_lines_colour_for_each_ground() -> None:
    """``$rlx-guide-<ground>`` for the list's own ground and both stripes, in every theme t
    offers: the CSS names them, and a missing one would leave Textual nothing to draw."""
    for name, theme in THEMES.items():
        colours = guide_colours(theme)
        assert set(colours) == {f"rlx-guide-{g}" for g in ("background", "surface", "panel")}
        if theme.ansi:
            assert set(colours.values()) == {"ansi_bright_black"}, name


def test_a_folded_group_draws_no_line(seeded: None) -> None:
    with store_session() as store:
        tools = groups_service.resolve_group(store, "tools")
        groups_service.set_collapsed(store, tools.id, True)

    async def go(pilot: Pilot[None]) -> list[Cell]:
        return _column(await _theme(pilot, "textual-dark"))

    cells = drive(go, size=(100, 30))
    assert _runs([row for row, *_ in cells]) == ["group:tools", "group:spare", "empty", "prj_c"]
    assert _lined_exactly(cells, {"empty"}) == [], "only the open, empty group's line"


def test_the_active_only_filter_joins_the_line_over_the_members_it_shows(seeded: None) -> None:
    """cli has no live agent: hidden, it takes no row, and api's line meets site's."""

    async def go(pilot: Pilot[None]) -> list[Cell]:
        app = await _theme(pilot, "textual-dark")
        app.sidebar.set_active_only(True)
        await settle(app)
        return _column(app)

    cells = drive(go, size=(100, 30))
    assert _runs([row for row, *_ in cells]) == ["group:tools", "prj_a", "prj_d"], cells
    assert _lined_exactly(cells, {"prj_a", "prj_d"}) == [], cells


@pytest.mark.parametrize("size", [(100, 30), (60, 24)], ids=["wide", "narrow"])
def test_the_line_costs_no_column(size: tuple[int, int], seeded: None) -> None:
    """It takes the first of the two indent cells: a member's rows start two columns in, as
    before the line, and a loose card's one, in the wide layout and the narrow one alike."""

    async def go(pilot: Pilot[None]) -> dict[str, int]:
        app = await _theme(pilot, "textual-dark")
        await to_the_sidebar(app)
        out = {}
        for project_id in ("prj_a", "prj_c"):
            card = card_for(app, project_id)
            header = card.query_one("#card-header")
            out[project_id] = header.content_region.x - card.region.x
        out["lined"] = len(_lined_exactly(_column(app), MEMBERS))
        return out

    indents = drive(go, size=size)
    assert (indents["prj_a"], indents["prj_c"]) == (2, 1), indents
    assert indents["lined"] == 0, "the line, as in the wide layout"


def test_mid_drag_the_line_dims_with_its_card_and_meets_the_drop_mark_in_a_corner(
    seeded: None,
) -> None:
    """api's card, held over site's: api's line dims with it, as the whole card does; site's
    top row is the drop mark, a line in the theme's accent, whose first cell is the corner
    where the mark meets site's line; under it, the line goes on."""

    async def go(pilot: Pilot[None]) -> tuple[list[Cell], str]:
        app = await _theme(pilot, "textual-dark")
        api, site = card_for(app, "prj_a"), card_for(app, "prj_d")
        await _as_the_terminal_sends(pilot, events.MouseDown, api.query_one(ProjectTitle))
        await _as_the_terminal_sends(pilot, events.MouseMove, site, (3, 0))
        await settle(app)
        assert api.has_class("-dragging") and site.has_class("-drop-before")
        cells = _column(app)
        await _as_the_terminal_sends(pilot, events.MouseUp, site, (3, 0))
        await settle(app)
        return cells, app.theme_variables["accent"]

    cells, accent = drive(go, size=(100, 30))
    by_row: dict[str, list[Cell]] = {}
    for cell in cells:
        by_row.setdefault(cell[0], []).append(cell)
    (_, _, cli_ink, cli_ground, _) = by_row["prj_b"][0]
    assert cli_ink is not None and cli_ground is not None
    for _, char, ink, ground, _ in by_row["prj_a"]:
        assert char == GUIDE and ink is not None and ground is not None
        assert contrast(ink, ground) < contrast(cli_ink, cli_ground), "dimmed with its card"
    corner, *under = by_row["prj_d"]
    assert corner[1] == "┌" and corner[2] == Color.parse(accent).rgb, corner
    assert under and all(cell[1] == GUIDE for cell in under), under


def test_a_pinned_groups_members_draw_the_line_too(seeded: None) -> None:
    with store_session() as store:
        groups_service.pin_group(store, groups_service.resolve_group(store, "tools").id)

    async def go(pilot: Pilot[None]) -> list[Cell]:
        return _column(await _theme(pilot, "textual-dark"))

    cells = drive(go, size=(100, 30))
    assert _runs([row for row, *_ in cells])[:4] == [
        "group:tools",
        "prj_a",
        "prj_b",
        "prj_d",
    ], cells
    assert _lined_exactly(cells, MEMBERS) == [], cells


def test_a_highlighted_members_accent_takes_the_lines_cell(seeded: None) -> None:
    """cli highlighted, the keyboard elsewhere: its header's first cell is the highlight's
    accent, ``▎`` in its own ink on the band, where the line was (SB1); its other lines and
    every other member's draw the line, which runs on through it."""

    async def go(pilot: Pilot[None]) -> tuple[list[Cell], str]:
        app = await _theme(pilot, "textual-dark")
        app.sidebar.select("project:prj_b")
        app.screen.set_focus(None)
        await settle(app)
        return _column(app), app.get_css_variables()[BAND_ACCENT_VARIABLE]

    cells, ink = drive(go, size=(100, 30))
    header = cells.index(next(cell for cell in cells if cell[0] == "prj_b"))
    accent = cells[header]
    assert accent[1] == "\u258e" and accent[2] == Color.parse(ink).rgb, accent
    rest = cells[:header] + cells[header + 1 :]
    assert _lined_exactly(rest, MEMBERS) == [], rest
