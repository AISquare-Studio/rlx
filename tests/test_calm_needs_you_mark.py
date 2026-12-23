"""OA3: one calm dot where rlx showed a bell and its count.

The owner's ask: calmer, but still a signal. Wherever rlx said that something needs the person
with a bell emoji (and, on the card and a group's header, a count beside it), it shows one small
dot instead (``services.needs.MARK``): one cell, no count, read in words where a surface has
room for them or a tooltip where it has none (``services.needs.WORDS``). Its ink is the theme's
error at a muted level (``theme.needs_you_colour``): readable on every ground it is drawn on,
never more vivid than the theme's own error, never bold; under a theme of the terminal's own
colours, the terminal's red.

What rings, and the sound, are not this task's (the bell core and OA2 own them).
"""

from __future__ import annotations

import asyncio
import colorsys
import dataclasses
import math
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from rich.cells import cell_len
from rich.segment import Segment
from rich.text import Text
from textual.app import App
from textual.color import Color, rgb_to_lab
from textual.pilot import Pilot
from textual.theme import BUILTIN_THEMES
from textual.widget import Widget
from textual.widgets import Static, TabbedContent

from aisquare.cli import fleet as fleet_cli
from aisquare.cli import watch
from aisquare.cli.ui import board as board_mod
from aisquare.cli.ui import icons
from aisquare.cli.ui import sidebar as sidebar_mod
from aisquare.cli.ui.app import FleetApp, HelpScreen
from aisquare.cli.ui.board_parts import LaneRow
from aisquare.cli.ui.sidebar import (
    GROUP_NEEDS_YOU_TIP,
    NEEDS_YOU_TIP,
    STATE_CHIP,
    AgentRow,
    CardChips,
    GroupHeader,
    ProjectTitle,
    agent_row_text,
    bells_of,
    group_header_text,
    project_chips_text,
    state_styles,
)
from aisquare.cli.ui.theme import (
    CHIP_VARIABLE,
    FADE_OPACITY,
    GROUNDS,
    MARK_CONTRAST,
    NEEDS_YOU_FALLBACK,
    NEEDS_YOU_VARIABLE,
    RLX_THEME,
    TEXT_CONTRAST,
    chip_colours,
    contrast_ratio,
    faded,
    needs_you_colour,
    register_themes,
    theme_tones,
    theme_variable_defaults,
)
from aisquare.core.config import SILENCE_ALL, SILENCE_CRITICAL, SILENCE_OFF, Silence
from aisquare.core.store import store_session
from aisquare.models import FleetAgentStatus, ProjectInfo, TeamEvent
from aisquare.services import needs as needs_model
from aisquare.services import project_groups as groups_service
from aisquare.services import team as team_service
from aisquare.services.project_groups import GroupEntry
from tests.test_the_bell_says_what_needs_you import _alphas_board
from tests.test_the_bell_says_what_needs_you import alpha_needs_you as _alpha_needs_you
from tests.test_the_bell_says_what_needs_you import now as _now
from tests.test_ui_shell import (
    Script,
    card_for,
    composited_text,
    drive,
    fleet_app,
    row_for,
    seed,
    session_use,
    settle,
    shown,
    status,
)
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script

#: Re-exported so pytest collects them here (the guard is autouse there, and here), and
#: ``alpha_needs_you``'s own time (``now``: read as each test starts, #766's per-test clock).
no_real_tmux = _no_real_tmux
script = _script
alpha_needs_you = _alpha_needs_you
now = _now

MARK = needs_model.MARK
BELL = "\U0001f514"
"""The glyph OA3 retires, spelt so this file never trips its own scan."""
SRC = Path(__file__).resolve().parents[1] / "src" / "aisquare"

TERMINALS = frozenset({"ansi-dark", "ansi-light"})
THEMES = sorted((set(BUILTIN_THEMES) | {RLX_THEME.name}) - TERMINALS)
"""Every theme rlx offers but the two of the terminal's own colours: 20, dark and light."""


# --- the glyph, everywhere ----------------------------------------------------------------

BELL_ALLOWED: dict[str, str] = {}
"""Files under ``src/aisquare`` that may still hold the bell, each with the reason it must stay.
None does: no stored line, pane or protocol rlx reads spells it, so every one went (OA3)."""


def test_no_bell_is_left_in_the_source_but_what_the_allow_list_names() -> None:
    """Acceptance 1: no user-facing text says it with a bell, and no comment or docstring
    either, so a new one shows up here rather than on a card."""
    found = []
    for path in sorted(SRC.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # a binary asset: no text to say it in
        for number, line in enumerate(text.splitlines(), start=1):
            if BELL in line:
                found.append(f"{path.relative_to(SRC)}:{number}: {line.strip()}")
    unexplained = [hit for hit in found if hit.split(":", 1)[0] not in BELL_ALLOWED]
    assert not unexplained, "\n".join(unexplained)
    stale = [name for name in BELL_ALLOWED if not any(hit.startswith(name) for hit in found)]
    assert not stale, f"allowed but gone, drop them from the list: {stale}"
    assert found or not BELL_ALLOWED


def test_the_mark_is_one_cell_and_every_surface_draws_the_same_one() -> None:
    """Acceptance 2: one cell, where the bell was two, and one glyph for the sidebar's row, the
    board's lane, the feed and ``fleet ls``, read in the same words."""
    assert cell_len(MARK) == 1
    assert STATE_CHIP["attention"] == (MARK, NEEDS_YOU_FALLBACK)
    lane = {kind: glyph for kind, glyph, _one, _many in board_mod.NEEDS_YOU}
    assert lane[needs_model.WAITING] == MARK
    assert watch._KIND_VERB["attention"] == (MARK, needs_model.WORDS)
    assert fleet_cli._STATE_CHIP["attention"] == f"{MARK} NEEDS YOU"
    assert watch.state_chip("attention") == (f"{MARK} NEEDS YOU", NEEDS_YOU_FALLBACK)
    assert NEEDS_YOU_FALLBACK == "red", "the terminal's own red, never bold"


# --- the plain text each surface reads as -------------------------------------------------


def _agents(*states: str) -> list[FleetAgentStatus]:
    return [
        status("prj_alpha", f"coder-{place}", "coder", state, minute=place)
        for place, state in enumerate(states, start=1)
    ]


def test_the_card_shows_one_dot_and_no_count_however_many_need_you() -> None:
    """The card says that something needs the person, not how many: the lane says that."""
    project = ProjectInfo(id="prj_alpha", root=Path("/w/alpha"), onboarded_at=datetime.now(UTC))
    two = project_chips_text(project, _agents("working", "attention", "attention"))
    one = project_chips_text(project, _agents("working", "attention"))
    none = project_chips_text(project, _agents("working", "waiting"))
    assert (two.plain, one.plain) == (f"  3 · {MARK}", f"  2 · {MARK}")
    assert MARK not in none.plain
    (span,) = [s for s in two.spans if two.plain[s.start : s.end] == MARK]
    assert span.style == NEEDS_YOU_FALLBACK, "without a theme, the terminal's red, not bold"


def test_a_group_header_shows_one_dot_and_no_count() -> None:
    project = ProjectInfo(id="prj_alpha", root=Path("/w/alpha"))
    with store_session() as store:
        store.onboard_project(project)
        group, _undo = groups_service.create_group(store, "tools", [project.id])
    entry = GroupEntry(group=group, members=[project], pinned_members=[])
    agents = {project.id: _agents("working", "attention", "attention")}
    assert (
        group_header_text(entry, agents).plain
        == f"▾ {icons.with_icon(icons.GROUP_ICON, 'tools')}  3 · {MARK}"
    )


@pytest.mark.parametrize(
    ("silence", "drawn"),
    [(SILENCE_OFF, (True, True)), (SILENCE_CRITICAL, (False, True)), (SILENCE_ALL, (False, False))],
    ids=["silence off", "critical-only", "silence"],
)
def test_the_project_dot_counts_only_the_needs_its_silence_hears(
    silence: Silence, drawn: tuple[bool, bool]
) -> None:
    """SM1: the card's and the group header's dot count the needs silence still hears
    (``needs.heard_kinds``): with silence off, every one; in its critical-only choice an agent
    lost, never one waiting on the person; in silence, none. ``drawn``: whether a project whose
    one need is a wait draws it, then one with an agent lost as well."""
    heard = needs_model.heard_kinds(silence)
    project = ProjectInfo(id="prj_alpha", root=Path("/w/alpha"))
    with store_session() as store:
        store.onboard_project(project)
        group, _undo = groups_service.create_group(store, "tools", [project.id])
    entry = GroupEntry(group=group, members=[project], pinned_members=[])
    shown = []
    for rows in (_agents("working", "attention"), _agents("working", "attention", "lost")):
        card = MARK in project_chips_text(project, rows, heard=heard).plain
        header = MARK in group_header_text(entry, {project.id: rows}, heard=heard).plain
        assert card == header, (rows, card, header)
        shown.append(card)
    assert tuple(shown) == drawn
    counted = bells_of(_agents("working", "attention", "lost"), heard)
    assert counted == {SILENCE_OFF: 2, SILENCE_CRITICAL: 1, SILENCE_ALL: 0}[silence]


def test_the_words_go_where_the_mark_goes() -> None:
    """Where a surface has room the mark is read with its words: ``fleet ls``, the board's team
    block, the feed and its Stream chip, the lane's line, the help's legend."""
    row = status("prj_alpha", "coder-1", "coder", "attention")
    assert f"{MARK} NEEDS YOU" in fleet_cli._agent_line(row)
    event = TeamEvent(
        seq=1, id="evt_1", project_id="prj_alpha", session_id="ses_1", kind="attention",
        text="Claude needs your permission", created_at=datetime.now(UTC),
    )  # fmt: skip
    line = watch.feed_line(event, {"ses_1": "coder"})
    assert f"{MARK} needs you: Claude needs your permission" in line.plain, line.plain
    assert [line.plain[s.start : s.end] for s in line.spans if s.style == "red"] == [MARK]
    chip = board_mod.stream_line(event, {"ses_1": "coder"})
    assert f" {MARK} needs you " in chip.plain, chip.plain
    (mark,) = [s for s in chip.spans if chip.plain[s.start : s.end] == MARK]
    assert str(mark.style) == f"${NEEDS_YOU_VARIABLE} on ${CHIP_VARIABLE}", "own ink, not bold"
    lane = board_mod.NeedsYou({"waiting": ["coder-1"]})
    assert lane.line() == f"needs you: {MARK} 1 waiting — click one to go to it"
    legend = HelpScreen("f12").keys_text().plain.splitlines()
    assert any(row.strip().startswith(f"{MARK} ") and "needs you" in row for row in legend)
    assert any(
        MARK in row and "needs you" in row for row in board_mod.board_help().plain.split("\n")
    )


# --- the colour, theme by theme -----------------------------------------------------------


def _theme(name: str) -> Any:
    host = App[None]()
    register_themes(host)
    theme = host.get_theme(name)
    assert theme is not None
    return theme


def _grounds(theme: Any) -> dict[str, Color]:
    colours = theme.to_color_system().generate()
    background = Color.parse(colours["background"])
    return {
        "background": background,
        "surface": Color.parse(colours["surface"]),
        "panel": Color.parse(colours["panel"]),
        "group header": background + Color.parse(colours["boost"]),
        "stream chip": Color.parse(chip_colours(theme)[CHIP_VARIABLE]),
    }


def _hls(colour: Color) -> tuple[float, float, float]:
    return colorsys.rgb_to_hls(*(channel / 255 for channel in colour.rgb))


def _delta_e(one: Color, other: Color) -> float:
    a, b = rgb_to_lab(one), rgb_to_lab(other)
    return math.dist((a.L, a.a, a.b), (b.L, b.a, b.b))


def test_every_theme_but_the_terminals_is_measured() -> None:
    assert len(THEMES) == 20 and set(BUILTIN_THEMES) >= TERMINALS
    assert {"rlx", "textual-dark", "textual-light", "nord", "catppuccin-latte"} <= set(THEMES)


@pytest.mark.parametrize("name", THEMES)
def test_the_mark_is_visible_on_every_ground_it_is_drawn_on_and_calm(name: str) -> None:
    """Acceptance 3. Visible: 4.5:1 on the sidebar's grounds, as every state's mark is (M8),
    and 3:1 (WCAG 1.4.11) on the odd card's ``panel`` stripe, a group's header and the Stream's
    chip, each 3:1 with its side faded too. Calm: the theme's own error hue, never more vivid
    than that error, never bold, and well apart from waiting's muted grey."""
    theme = _theme(name)
    ink = needs_you_colour(theme)
    assert ink is not None
    drawn = Color.parse(ink)
    grounds = _grounds(theme)
    low = []
    for where, ground in grounds.items():
        floor = TEXT_CONTRAST if where in GROUNDS else MARK_CONTRAST
        ratio = contrast_ratio(drawn, ground)
        dimmed = contrast_ratio(faded(drawn, ground), ground)
        if ratio < floor or dimmed < MARK_CONTRAST:
            low.append(f"{where}: {ratio:.2f}:1, faded {dimmed:.2f}:1 (floor {floor})")
    assert not low, f"{name} {ink}: {low}"
    assert 0 < FADE_OPACITY < 1
    error = Color.parse(theme.to_color_system().generate()["error"])
    (hue, _l, saturation), (error_hue, _el, error_saturation) = _hls(drawn), _hls(error)
    turn = abs(hue - error_hue) * 360
    assert min(turn, 360 - turn) <= 5, f"{name}: {ink} is not its error's hue ({error.hex})"
    assert saturation <= error_saturation + 0.01, f"{name}: {ink} is louder than {error.hex}"
    floors = {where: TEXT_CONTRAST if where in GROUNDS else MARK_CONTRAST for where in grounds}
    if all(
        contrast_ratio(error, ground) >= floors[where]
        and contrast_ratio(faded(error, ground), ground) >= MARK_CONTRAST
        for where, ground in grounds.items()
    ):
        # The error reads everywhere as it is: the mark is a muted level of it, quieter.
        surface = grounds["surface"]
        quieter = contrast_ratio(drawn, surface) < contrast_ratio(error, surface) - 0.1
        assert quieter and saturation < error_saturation, f"{name}: {ink} is {error.hex}"
    muted = Color.parse(theme_tones(theme)["muted"])
    assert _delta_e(drawn, muted) >= 15, f"{name}: {ink} reads as waiting's {muted.hex}"
    terminal = App[None]().ansi_theme_dark
    assert state_styles(theme, terminal)["attention"] == ink, "the row's chip: no bold"


@pytest.mark.parametrize("name", sorted(TERMINALS))
def test_a_theme_of_the_terminals_own_colours_draws_the_terminals_red(name: str) -> None:
    theme = _theme(name)
    assert needs_you_colour(theme) is None
    terminal = App[None]().ansi_theme_dark
    assert state_styles(theme, terminal)["attention"] == NEEDS_YOU_FALLBACK

    variables = theme_variable_defaults(cast(Any, SimpleNamespace(current_theme=theme)))
    assert variables[NEEDS_YOU_VARIABLE] == "ansi_red", variables[NEEDS_YOU_VARIABLE]


# --- drawn: 60x24 and 100 columns, and a theme change -------------------------------------

LONG = "a-rather-long-project-name"


@pytest.fixture
def needing(tmp_path: Path, script: Script) -> None:
    """``alpha`` (a long name) with a manager, a coder that needs the person and one at work,
    all on account 1; ``beta`` in the group ``tools``, its coder needing the person."""
    seed(tmp_path, ("prj_alpha", LONG, None), ("prj_beta", "beta", None))
    with store_session() as store:
        groups_service.create_group(store, "tools", ["prj_beta"])

    def on_slot_1(row: FleetAgentStatus) -> FleetAgentStatus:
        return row.model_copy(update={"agent": row.agent.model_copy(update={"account_slot": 1})})

    script["prj_alpha"] = [
        on_slot_1(status("prj_alpha", "manager", "manager", "working")),
        on_slot_1(status("prj_alpha", "coder-1", "coder", "attention", minute=1)),
        on_slot_1(status("prj_alpha", "coder-2", "coder", "working", minute=2)),
    ]
    script["prj_beta"] = [status("prj_beta", "coder-1", "coder", "attention", minute=1)]


def _mark_cells(app: FleetApp, widget: Widget) -> list[Segment]:
    """Each cell of ``widget``'s first row drawn as the mark, with its style as composited."""
    region = widget.region
    (strip,) = app.screen._compositor.render_full_update(simplify=True).strips[region.y]
    cells, x = [], 0
    for segment in strip:
        for char in segment.text:
            if region.x <= x < region.right and char == MARK:
                cells.append(Segment(char, segment.style))
            x += cell_len(char)
    return cells


def _inks(app: FleetApp, *widgets: Widget) -> list[tuple[str, float, bool]]:
    """Each mark cell's ink, its ratio to the ground under it and whether it is bold."""
    seen = []
    for widget in widgets:
        for cell in _mark_cells(app, widget):
            style = cell.style
            assert style is not None and style.color is not None and style.bgcolor is not None
            ink, ground = style.color.get_truecolor(), style.bgcolor.get_truecolor()
            ratio = contrast_ratio(Color(*ink), Color(*ground))
            seen.append((Color(*ink).hex, ratio, bool(style.bold)))
    return seen


@pytest.mark.usefixtures("needing")
@pytest.mark.parametrize("size", [(60, 24), (100, 30)], ids=["60x24", "100x30"])
def test_drawn_the_mark_sits_where_the_bell_was_and_cuts_nothing_more(
    size: tuple[int, int],
) -> None:
    """Acceptances 2 and 4, as drawn. On the card the chips are whole, one dot after the alive
    count; the name gets the cells the count and the bell's second cell gave back (today's
    chips put back in its place cut it that much more). On the row, the dot is one cell: the
    figure after it lines up with the row at work's, where the bell pushed it one cell right.
    The group's header ends in one dot. Each says its words in its tooltip, and each dot is
    the theme's ink, not bold, at 3:1 or more on the ground under it."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        app.sidebar.focus()  # the keyboard's side: its ink is drawn unfaded
        await settle(app)
        card = card_for(app, "prj_alpha")
        chips, title = card.query_one(CardChips), card.query_one(ProjectTitle)
        rows = {label: row_for(app, f"agt_alpha_{label}") for label in ("coder-1", "coder-2")}
        header = next(h for h in app.sidebar.query(GroupHeader) if h.group.name == "tools")
        seen: dict[str, Any] = {
            "on screen": all(w.region.area for w in (chips, title, header, *rows.values())),
            "chips": shown(chips),
            "chips drawn": composited_text(app, chips),
            "title": title.region.width,
            "rows": {label: composited_text(app, row) for label, row in rows.items()},
            "header": composited_text(app, header),
            "tips": (chips.tooltip, header.tooltip, rows["coder-1"].tooltip),
            "inks": _inks(app, chips, header, rows["coder-1"]),
            "want": needs_you_colour(app.current_theme),
            "row width": rows["coder-1"].content_size.width,
        }
        chips.update(Text(f"  3 · {BELL}1", style="bold red"))  # today's chips, in its place
        await settle(app)
        seen["title then"] = title.region.width
        return seen

    seen = drive(go, size=size, headroom=session_use((1, 42.0)))
    assert seen["on screen"], "the sidebar is the side shown"
    assert seen["chips"] == f"  3 · {MARK}" and seen["chips drawn"].rstrip() == seen["chips"]
    assert seen["title"] >= seen["title then"] + 2, (seen["title"], seen["title then"])
    figure = {label: drawn.index("#1·") for label, drawn in seen["rows"].items()}
    assert figure["coder-1"] == figure["coder-2"], seen["rows"]
    assert seen["rows"]["coder-1"].count(MARK) == 1, seen["rows"]
    assert seen["header"].rstrip().endswith(f"1 · {MARK}"), seen["header"]
    chips_tip, header_tip, row_tip = seen["tips"]
    assert chips_tip == NEEDS_YOU_TIP and str(header_tip).startswith(GROUP_NEEDS_YOU_TIP)
    assert str(row_tip).startswith(f"{MARK} {needs_model.WORDS} · "), row_tip
    assert len(seen["inks"]) == 3, seen["inks"]
    for ink, ratio, bold in seen["inks"]:
        assert ink == seen["want"] and ratio >= MARK_CONTRAST and not bold, seen["inks"]
    # The row at its measured width: today's bell kept one cell less of the label.
    row = status("prj_alpha", "coder-1", "coder", "attention", minute=1)
    row = row.model_copy(update={"agent": row.agent.model_copy(update={"account_slot": 1})})
    now = agent_row_text(row, 42.0, width=seen["row width"]).plain
    with pytest.MonkeyPatch.context() as patch:
        # STATE_CHIP is read-only (it reads each mark from the set drawn, IC1): today's table
        # with the bell, as a copy, for this one row.
        patch.setattr(sidebar_mod, "STATE_CHIP", {**STATE_CHIP, "attention": (BELL, "bold red")})
        then = agent_row_text(row, 42.0, width=seen["row width"]).plain
    assert cell_len(now) <= cell_len(then) and now.endswith("#1·42%"), (now, then)
    assert len(now.split(MARK)[0]) >= len(then.split(BELL)[0]), (now, then)


@pytest.mark.usefixtures("alpha_needs_you")
def test_the_board_and_the_manager_tab_draw_the_mark_in_the_themes_ink_and_follow_a_change(
    script: Script,
) -> None:
    """The lane's row, the team block's ``● NEEDS YOU`` and the Manager tab's header: the
    dot in the theme's ink, not bold, and in the new theme's once the theme changes. The team
    block's mark is the needs model's (#752's fold): ``coder-1``'s fleet row is its session's."""
    waiting = script["prj_alpha"][1]
    script["prj_alpha"][1] = waiting.model_copy(
        update={"agent": waiting.agent.model_copy(update={"session_id": "ses_coder"})}
    )

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        lane = next(row for row in panel.query(LaneRow) if row.display)
        team = panel.query_one("#sessions", Static)
        seen: dict[str, Any] = {}
        for name in ("textual-dark", "catppuccin-latte"):
            app.theme = name
            await settle(app)
            seen[name] = {
                "lane": _inks(app, lane),
                "team": [ink for row in _rows_with(app, team, MARK) for ink in row],
            }
        app.query_one("#project-prj_alpha", TabbedContent).active = "tab-manager"
        await settle(app)
        manager = script["prj_alpha"][0]
        script["prj_alpha"][0] = manager.model_copy(update={"state": "attention"})
        app.refresh_data()
        await settle(app)
        header = app.query_one("#project-prj_alpha").query_one("#manager-header", Static)
        seen["header text"] = shown(header)
        seen["header"] = _inks(app, header)
        app.theme = "textual-dark"
        await settle(app)
        seen["header again"] = _inks(app, header)
        return seen

    seen = drive(go)
    for name in ("textual-dark", "catppuccin-latte"):
        want = needs_you_colour(_theme(name))
        for where in ("lane", "team"):
            inks = seen[name][where]
            assert inks and all(ink == want and not bold for ink, _r, bold in inks), (
                name,
                where,
                inks,
            )
    assert f"{MARK} attention" in seen["header text"], seen["header text"]
    assert {ink for ink, _r, _b in seen["header"]} == {needs_you_colour(_theme("catppuccin-latte"))}
    assert {ink for ink, _r, _b in seen["header again"]} == {
        needs_you_colour(_theme("textual-dark"))
    }


def _rows_with(app: FleetApp, widget: Widget, char: str) -> list[list[tuple[str, float, bool]]]:
    """Each row of ``widget`` as composited, the inks of its cells drawn as ``char``."""
    region = widget.region
    full = app.screen._compositor.render_full_update(simplify=True)
    rows = []
    for y in range(region.y, region.bottom):
        x, found = 0, []
        (strip,) = full.strips[y]
        for segment in strip:
            for each in segment.text:
                style = segment.style
                if region.x <= x < region.right and each == char and style is not None:
                    assert style.color is not None and style.bgcolor is not None
                    ink = Color(*style.color.get_truecolor())
                    ground = Color(*style.bgcolor.get_truecolor())
                    found.append((ink.hex, contrast_ratio(ink, ground), bool(style.bold)))
                x += cell_len(each)
        if found:
            rows.append(found)
    return rows


@pytest.mark.usefixtures("needing")
def test_a_theme_change_paints_every_mark_in_the_new_themes_ink() -> None:
    """The card's dot, the group header's and the row's are drawn again in the new theme's ink,
    each the colour a fresh start in that theme draws: never the last theme's."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        app.sidebar.focus()  # the keyboard's side: its ink is drawn unfaded
        card = card_for(app, "prj_alpha")
        widgets = (
            card.query_one(CardChips),
            next(h for h in app.sidebar.query(GroupHeader) if h.group.name == "tools"),
            row_for(app, "agt_alpha_coder-1"),
        )
        seen = {}
        for name in ("textual-dark", "catppuccin-latte", "rlx"):
            app.theme = name
            await settle(app)
            seen[name] = {ink for ink, _ratio, _bold in _inks(app, *widgets)}
        return seen

    seen = drive(go, headroom=session_use((1, 42.0)))
    for name, inks in seen.items():
        assert inks == {needs_you_colour(_theme(name))}, (name, inks)
    assert len({next(iter(inks)) for inks in seen.values()}) == 3, "three themes, three inks"


def test_the_rows_tooltip_says_it_only_while_the_agent_needs_you() -> None:
    """The row's tooltip is decided again when its state changes, not only its agent."""
    asked = status("prj_alpha", "coder-1", "coder", "attention")
    working = asked.model_copy(update={"state": "working"})

    class Host(App[None]):
        def compose(self) -> Any:
            yield AgentRow(asked)

    async def run() -> tuple[str, str]:
        app = Host()
        async with app.run_test(size=(60, 10)):
            row = app.query_one(AgentRow)
            first = str(row.tooltip)
            row.show(working)
            return first, str(row.tooltip)

    first, then = asyncio.run(run())
    assert first.startswith(f"{MARK} {needs_model.WORDS}") and MARK not in then, (first, then)


# --- the fold of #7518: select mode, and a change of the error colour alone ----------------


@pytest.mark.usefixtures("alpha_needs_you")
def test_select_mode_draws_the_feeds_mark_in_the_themes_ink_in_every_theme(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The board's select mode (``v``): its frozen copy of the feed draws an ``attention``
    line's dot in the theme's ink, as the Stream does, never Rich's named red (under 3:1 in
    nord and catppuccin-frappe); and in the new theme's once the theme changes while it is on.
    Under a theme of the terminal's own colours, the terminal's red."""
    read = team_service.board_read
    asked = TeamEvent(
        seq=2, id="evt_alpha2", project_id="prj_alpha", session_id="ses_coder", kind="attention",
        text="Claude needs your permission", created_at=datetime.now(UTC),
    )  # fmt: skip

    def with_a_need(**kwargs: Any) -> team_service.BoardRead:
        shown = read(**kwargs)
        return shown._replace(events=[*shown.events, asked])

    monkeypatch.setattr(team_service, "board_read", with_a_need)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        if not panel._wide():
            await pilot.press("b")  # the Stream in sight
        await pilot.press("v")
        await settle(app)
        frozen = panel.query_one("#feedtext")
        seen: dict[str, Any] = {"select mode": panel._select_mode, "region": frozen.region}
        for name in (*THEMES, *sorted(TERMINALS)):
            app.theme = name
            await settle(app)
            seen[name] = [
                (cell.style.color, cell.style.bold)
                for cell in _mark_cells_in(app, frozen)
                if cell.style is not None and cell.style.color is not None
            ]
            seen[f"{name} inks"] = [ink for row in _rows_with(app, frozen, MARK) for ink in row]
        return seen

    seen = drive(go, size=(120, 36))
    assert seen["select mode"] and seen["region"].area, "v froze the feed, and it is in sight"
    for name in THEMES:
        inks = seen[f"{name} inks"]
        want = needs_you_colour(_theme(name))
        assert len(inks) == 1, (name, inks)
        ((ink, ratio, bold),) = inks
        assert ink == want and ratio >= MARK_CONTRAST and not bold, (name, inks, want)
    for name in TERMINALS:
        ((colour, bold),) = seen[name]
        assert colour.number == 1 and not bold, (name, colour)  # the terminal's red


def _mark_cells_in(app: FleetApp, widget: Widget) -> list[Segment]:
    """Each cell drawn as the mark in ``widget``'s rows, its style as composited."""
    region = widget.region
    full = app.screen._compositor.render_full_update(simplify=True)
    cells = []
    for y in range(region.y, region.bottom):
        x = 0
        (strip,) = full.strips[y]
        for segment in strip:
            for char in segment.text:
                if region.x <= x < region.right and char == MARK:
                    cells.append(Segment(char, segment.style))
                x += cell_len(char)
    return cells


TWINS = ("twin-calm", "twin-loud")
"""Two copies of textual-dark that differ in their error colour alone: a change between them
restyles no widget, so a mark that waits for a restyle keeps the last one's ink."""


@pytest.mark.usefixtures("needing")
def test_a_change_of_the_error_colour_alone_paints_the_sidebars_marks_again() -> None:
    """The card's chips, the group header and the agent's row each draw the mark again on a
    theme change whose only difference is the error colour, keyboard on the sidebar or on no
    side: the colour a fresh start in that theme draws, never the last one's."""

    async def go(pilot: Pilot[None]) -> dict[Any, Any]:
        app = fleet_app(pilot)
        base = app.get_theme("textual-dark")
        assert base is not None
        for name, error in zip(TWINS, ("#b04040", "#ff2a6d"), strict=True):
            app.register_theme(dataclasses.replace(base, name=name, error=error))
        card = card_for(app, "prj_alpha")
        widgets = (
            card.query_one(CardChips),
            next(h for h in app.sidebar.query(GroupHeader) if h.group.name == "tools"),
            row_for(app, "agt_alpha_coder-1"),
        )
        seen: dict[Any, Any] = {"themes": {name: app.get_theme(name) for name in TWINS}}
        for side in ("sidebar", "nothing"):
            if side == "sidebar":
                app.sidebar.focus()
            else:
                app.screen.set_focus(None)  # drawn as the keyboard's side is
            for name in (*TWINS, TWINS[0]):
                app.theme = name
                await settle(app)
                seen[(side, name)] = [_drawn_against(app, widget) for widget in widgets]
        return seen

    seen = drive(go, headroom=session_use((1, 42.0)))
    calm, loud = (needs_you_colour(seen["themes"][name]) for name in TWINS)
    assert calm is not None and loud is not None and calm != loud, "the twins' marks differ"
    for side in ("sidebar", "nothing"):
        for name, want in zip(TWINS, (calm, loud), strict=True):
            assert seen[(side, name)] == [[want]] * 3, (side, name, seen[(side, name)], want)


def _drawn_against(app: FleetApp, widget: Widget) -> list[str]:
    """Each mark cell's ink in ``widget``'s first row, as composited."""
    return [ink for ink, _ratio, _bold in _inks(app, widget)]
