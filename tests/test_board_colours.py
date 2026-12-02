"""The Board's colours are muted and the active theme's own (#99, the owner's feedback 2A).

The owner, at f84f6043: "The board's colour-coding background is too bright and stands out too
much. Make it more muted and relative to the theme. Right now it is pricking my eyes." The
Stream's chips were reverse video: a role's or a status's terminal colour, or the text colour
itself, as a solid fill; and the narrow board's switch drew the half it shows the same way.
The chips are now the theme's chip variables (``theme.chip_colours``): a neutral chip with its
text in the role's tone, or a status's tone as a low tint with an ink that reads on it.

Measured three ways: the variables under every theme rlx offers (a ratio for every chip, from
this file's own WCAG sum), the board as ``board -w`` draws it under each of them (every
background in the Stream, the lane, the team block and the switch is a wash of the ground it
sits on, and every chip's text reads at 4.5:1 on it), and the Board's source (no reverse video,
and no background that names no theme variable, but the pinned ones).
"""

from __future__ import annotations

import ast
import asyncio
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from rich.errors import StyleSyntaxError
from rich.style import Style as RichStyle
from textual.color import Color
from textual.theme import BUILTIN_THEMES, Theme
from textual.widget import Widget
from textual.widgets import Button, OptionList, Static

from aisquare.cli import watch
from aisquare.cli.ui import board as board_mod
from aisquare.cli.ui import board_parts
from aisquare.cli.ui import theme as theme_mod
from aisquare.cli.ui.board import NAMED_TONES, STATUS_ICONS, WAITING, BoardPanel, chip_style
from aisquare.cli.ui.board_parts import BoardSwitch, LaneRow
from aisquare.cli.ui.theme import (
    CHIP_VARIABLE,
    FADE_OPACITY,
    RLX_THEME,
    TINT_PREFIX,
    TINT_STRENGTH,
    TINTS,
    chip_colours,
)
from aisquare.core import event_time
from aisquare.models import ProjectInfo, TaskStatus, TeamEvent, TeamSession, TeamTask
from aisquare.services import team as team_service
from tests.test_ui_agent_mark_contrast import contrast
from tests.ui_workers import settle_page

THEMES: dict[str, Theme] = {**BUILTIN_THEMES, RLX_THEME.name: RLX_THEME}
"""Every theme ``t`` offers: Textual's 21 built-ins and rlx."""
TERMINALS = frozenset(name for name, theme in THEMES.items() if theme.ansi)
"""The two themes of the terminal's own ANSI colours (ansi-dark, ansi-light): no ratio can be
known there, so they lay no chip ground at all (the test of terminal themes, below)."""
READABLE = sorted(set(THEMES) - TERMINALS)
"""The 20 themes whose colours are known, each measured below."""

TEXT = 4.5
"""WCAG AA for normal text (1.4.3): every chip's text on its ground."""
FADED_TEXT = 3.0
"""The floor on the side without the keyboard, drawn at FADE_OPACITY (the manager's call on #6)."""
CALM = 1.6
"""The most a Board background may stand off the ground it sits on, as a WCAG ratio. A 10-20%
tint of a theme's tone over its surface measures 1.03 to 1.49 here; the reverse-video chips it
replaces measured 3 to 17."""

STATUS_CHIPS = {
    status: chip_style(style, tinted=True) for status, (_g, style, _m) in STATUS_ICONS.items()
}
ROLE_CHIPS = {
    **{role: chip_style(style) for role, style in watch._ROLE_STYLE.items()},
    "another role": chip_style("white"),  # watch._who's style for a role it has no colour for
    team_service.PERSON: chip_style("dim"),  # watch._who's for a line no session wrote
}
KIND_CHIP = chip_style("bold")
ALL_CHIPS = {
    **{f"status {k}": v for k, v in STATUS_CHIPS.items()},
    **{f"author {k}": v for k, v in ROLE_CHIPS.items()},
    "kind": KIND_CHIP,
}


def _generated(theme: Theme) -> dict[str, str]:
    return theme.to_color_system().generate()


def _resolve(style: str, theme: Theme) -> tuple[Color, Color]:
    """(ink, ground) of a chip style under ``theme``: its ``$`` names looked up in the theme's
    chip variables, as Textual looks them up when it draws the line."""
    variables = chip_colours(theme)
    names = re.findall(r"\$([\w-]+)", style)
    words = [word for word in style.split() if word != "bold"]
    assert len(names) == 2 and words == [f"${names[0]}", "on", f"${names[1]}"], style
    return Color.parse(variables[names[0]]), Color.parse(variables[names[1]])


# --- the variables, under every theme -----------------------------------------------------------


def test_every_board_colour_name_has_a_tone_of_the_theme() -> None:
    """Each colour a role or a status is named by has a tone of the theme, so a new one is a
    decision here, not a silent fall back to the text colour."""
    styles = [style for _g, style, _m in STATUS_ICONS.values()] + list(watch._ROLE_STYLE.values())
    words = {word for style in styles for word in style.split()} - {"bold"}
    assert words <= set(NAMED_TONES), words - set(NAMED_TONES)
    assert set(NAMED_TONES.values()) <= set(theme_mod.CHIP_INKS)


@pytest.mark.parametrize("chip", sorted(ALL_CHIPS))
def test_every_chip_names_theme_variables_and_never_reverse_video(chip: str) -> None:
    style = ALL_CHIPS[chip]
    assert "reverse" not in style.split()
    assert all(word in ("bold", "on") or word.startswith("$") for word in style.split()), style


@pytest.mark.parametrize("theme", READABLE)
def test_every_chip_reads_at_aa_on_its_ground_in_every_theme(theme: str) -> None:
    """Acceptance 3: every chip's text on its ground, 4.5:1 or more; 3:1 once its side fades."""
    low: list[str] = []
    for chip, style in ALL_CHIPS.items():
        ink, ground = _resolve(style, THEMES[theme])
        rest = contrast(ink.rgb, ground.rgb)
        dimmed = contrast(ground.blend(ink, FADE_OPACITY).rgb, ground.rgb)
        if rest < TEXT or dimmed < FADED_TEXT:
            low.append(f"{chip}: {ink.hex} on {ground.hex} {rest:.2f}:1, faded {dimmed:.2f}:1")
    assert not low, low


@pytest.mark.parametrize("theme", READABLE)
def test_every_chip_ground_is_a_low_wash_of_the_surface(theme: str) -> None:
    """Acceptance 1: a status's ground is its tone at 10-20% over the theme's surface, and a
    neutral chip's the text colour at less; neither stands off the surface by more than CALM."""
    colours = _generated(THEMES[theme])
    surface = Color.parse(colours["surface"])
    variables = chip_colours(THEMES[theme])
    assert 0.10 <= TINT_STRENGTH <= 0.20
    for tone in TINTS:
        ground = Color.parse(variables[f"{TINT_PREFIX}{tone}"])
        assert ground == surface.blend(Color.parse(colours[tone]), TINT_STRENGTH), tone
    grounds = [Color.parse(variables[CHIP_VARIABLE])]
    grounds += [Color.parse(variables[f"{TINT_PREFIX}{tone}"]) for tone in TINTS]
    loud = [g.hex for g in grounds if contrast(g.rgb, surface.rgb) > CALM]
    assert not loud, loud


def test_a_terminal_theme_draws_its_chips_as_text_alone() -> None:
    """ansi-dark and ansi-light: the terminal paints them, so no tint (no ratio can be known).
    Every chip's ground is the terminal's own background, no fill on a row, which keeps the
    chip's text off the keyboard's bar (on a transparent one the kind's default ink vanished
    there); its colour is its text, in the terminal's own ANSI colour of the tone."""
    assert {"ansi-dark", "ansi-light"} == TERMINALS
    for name in TERMINALS:
        variables = chip_colours(THEMES[name])
        grounds = [CHIP_VARIABLE, *(f"{TINT_PREFIX}{tone}" for tone in TINTS)]
        assert {variables[ground] for ground in grounds} == {"ansi_default"}, name
        inks = {k: v for k, v in variables.items() if k not in grounds}
        assert all(value.startswith("ansi_") for value in inks.values()), inks


def test_statuses_stay_apart_at_a_glance_in_every_theme() -> None:
    """Acceptance 2: each status keeps its own glyph and word, and todo, waiting, doing, review,
    blocked and dropped each their own colours (done shares doing's green, as it always has: its
    ✓ and its word tell it apart)."""
    glyphs = [glyph for glyph, _s, _m in STATUS_ICONS.values()]
    assert len(set(glyphs)) == len(glyphs)
    apart = ["todo", WAITING, "doing", "review", "blocked", "dropped"]
    for theme in READABLE:
        pairs = [_resolve(STATUS_CHIPS[status], THEMES[theme]) for status in apart]
        assert len(set(pairs)) == len(apart), theme
    assert STATUS_CHIPS["done"] == STATUS_CHIPS["doing"]


# --- the board as drawn ---------------------------------------------------------------------------

NOW = datetime.now(UTC).replace(microsecond=0)
PROJECT = ProjectInfo(id="prj_colours", root=Path("/tmp/colours-project"))


def _session(sid: str, role: str, state: str = "working") -> TeamSession:
    return TeamSession(
        id=sid,
        project_id=PROJECT.id,
        role=role,
        label=sid.removeprefix("ses_"),
        started_at=NOW - timedelta(minutes=30),
        last_seen_at=NOW - timedelta(minutes=1),
        state=state,
    )


SESSIONS = [
    _session("ses_manager", "manager"),
    _session("ses_planner", "planner"),
    _session("ses_coder", "coder", state="attention"),
    _session("ses_tester", "tester"),
    _session("ses_reviewer", "reviewer"),
    _session("ses_debugger", "debugger"),
]
STATUSES: list[TaskStatus] = ["todo", "doing", "review", "blocked", "done", "dropped"]
TASKS = [
    TeamTask(
        id=f"tsk_{status}",
        project_id=PROJECT.id,
        number=number,
        key=status,
        title=f"a task that is {status}",
        status=status,
        claimed_by="ses_coder" if status in ("doing", "review", "blocked") else None,
        created_at=NOW - timedelta(hours=2),
        updated_at=NOW - timedelta(minutes=number),
    )
    for number, status in enumerate(STATUSES, start=1)
]
KINDS = ["task_added", "task_claimed", "task_review", "task_blocked", "task_done", "task_dropped"]
EVENTS = [
    TeamEvent(
        seq=seq,
        id=f"evt_{seq}",
        project_id=PROJECT.id,
        session_id=None if seq % 7 == 0 else SESSIONS[seq % len(SESSIONS)].id,
        kind=KINDS[seq % len(KINDS)] if seq % 3 else "question",
        text=f"line {seq}",
        task_id=TASKS[(seq // 3) % len(TASKS)].id if seq % 3 else None,
        to_role="coder" if seq % 5 == 0 else None,
        created_at=NOW - timedelta(minutes=40) + timedelta(minutes=seq),
    )
    for seq in range(1, 25)
]


@pytest.fixture
def scripted(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tick's read handed in, as tests/test_board_layout.py scripts it: no store, no tmux."""

    def board_read(**_kwargs: Any) -> team_service.BoardRead:
        statuses: dict[str, str] = {task.id: task.status for task in TASKS}
        return team_service.BoardRead(PROJECT, SESSIONS, TASKS, EVENTS, {}, {}, statuses, {})

    monkeypatch.setattr(team_service, "board_read", board_read)
    monkeypatch.setattr(board_mod, "_now", lambda: NOW)
    monkeypatch.setattr(event_time, "_now", lambda: NOW)
    monkeypatch.setattr(team_service, "task_history", lambda task, **_k: [])
    monkeypatch.setattr(team_service, "stopped_because", lambda task: None)


def _rgb(colour: Any) -> tuple[int, int, int] | None:
    """A drawn segment's colour as RGB, or ``None`` for none or a terminal's own (no RGB)."""
    triplet = colour.triplet if colour is not None else None
    return (triplet.red, triplet.green, triplet.blue) if triplet is not None else None


def _drawn(widget: Widget) -> list[tuple[str, tuple[int, int, int] | None, tuple[int, int, int]]]:
    """Every segment ``widget`` draws with a background: (its text, its ink, its ground), as the
    screen shows it: reverse video swaps the two there (Textual keeps them unswapped until then)."""
    out = []
    for y in range(widget.size.height):
        for segment in widget.render_line(y):
            if segment.style is None:
                continue
            ink, ground = _rgb(segment.style.color), _rgb(segment.style.bgcolor)
            if segment.style.reverse:
                ink, ground = ground, ink
            if ground is not None:
                out.append((segment.text, ink, ground))
    return out


async def _measure(app: Any, theme: str) -> dict[str, Any]:
    app.theme = theme
    await settle_page(app)
    panel = app.query_one(BoardPanel)
    feed = panel.query_one("#feed", OptionList)
    feed.highlighted = None  # the keyboard cursor is Textual's own cue, pinned below
    await settle_page(app)
    parts: list[Widget] = [feed, panel.query_one("#sessions", Static)]
    parts += [row for row in panel.query(LaneRow) if row.display]
    parts += list(panel.query_one(BoardSwitch).query(Button))
    loud: list[str] = []
    low: list[str] = []
    chips: dict[str, tuple[int, int, int]] = {}
    for part in parts:
        own = _rgb(part.background_colors[1].rich_color)
        assert own is not None, part
        for text, ink, ground in _drawn(part):
            if contrast(ground, own) > CALM:
                loud.append(f"{part!r} {text!r} on {ground} ({contrast(ground, own):.2f}:1)")
            if ground != own and text.strip() and ink is not None and contrast(ink, ground) < TEXT:
                low.append(f"{part!r} {text!r}: {ink} on {ground} ({contrast(ink, ground):.2f}:1)")
            if ground != own and text.strip():
                chips[text.strip()] = ground
    return {"loud": loud, "low": low, "chips": chips}


def test_the_drawn_board_has_no_loud_fill_and_every_chip_reads_in_every_theme(
    scripted: None,
) -> None:
    """The board as ``board -w`` draws it, below 120 columns with the Stream shown, under each of
    the 20 themes in turn (``t``'s live switch): every background in the Stream, the lane, the
    team block and the switch stands off its widget's own ground by CALM or less, every chip's
    text reads at 4.5:1 or more on it, and a status chip's ground is the active theme's tint."""

    async def run() -> dict[str, dict[str, Any]]:
        app = watch._build_app_class(3600.0, PROJECT)()
        seen = {}
        async with app.run_test(size=(110, 50)) as pilot:
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            if panel.pane != board_parts.STREAM:
                await pilot.press("b")
            for theme in READABLE:
                seen[theme] = await _measure(app, theme)
        return seen

    seen = asyncio.run(run())
    assert set(seen) == set(READABLE)
    for theme, measured in seen.items():
        assert not measured["loud"], (theme, measured["loud"])
        assert not measured["low"], (theme, measured["low"])
        variables = chip_colours(THEMES[theme])
        tints = {
            "▶ doing": variables[f"{TINT_PREFIX}success"],
            "⛔ blocked": variables[f"{TINT_PREFIX}error"],
            "👀 review": variables[f"{TINT_PREFIX}primary"],
            "○ todo": variables[CHIP_VARIABLE],
        }
        for chip, colour in tints.items():
            assert measured["chips"].get(chip) == Color.parse(colour).rgb, (theme, chip)


def test_the_switch_shows_its_half_on_a_wash_and_both_halves_read(scripted: None) -> None:
    """The narrow board's switch (``b``): the half it shows was reverse video, the text colour
    as a solid fill. Now a low wash of the theme's primary, its text in Textual's automatic
    black or white (solarized's own text was 3.4:1 on the wash), and the other half muted, as the
    hint beside them is. Both read at 4.5:1 or more in every theme."""

    async def run() -> dict[str, tuple[Any, ...]]:
        app = watch._build_app_class(3600.0, PROJECT)()
        out = {}
        async with app.run_test(size=(100, 30)):
            await settle_page(app)
            switch = app.query_one(BoardSwitch)
            for theme in READABLE:
                app.theme = theme
                await settle_page(app)
                own = _rgb(switch.background_colors[1].rich_color)
                halves = {
                    b.has_class("-shown"): [(t, i, g) for t, i, g in _drawn(b) if t.strip()]
                    for b in switch.query(Button)
                }
                out[theme] = (own, halves)
        return out

    for theme, (own, halves) in asyncio.run(run()).items():
        assert set(halves) == {True, False} and all(halves.values()), theme
        for label in halves.values():
            for text, ink, ground in label:
                assert contrast(ground, own) <= CALM, (theme, text, ground)
                assert ink is not None and contrast(ink, ground) >= TEXT, (theme, text, ink, ground)
        (_t, shown_ink, shown_ground), *_ = halves[True]
        (_t, other_ink, other_ground), *_ = halves[False]
        assert shown_ground != own, theme  # the wash
        assert contrast(shown_ink, shown_ground) > contrast(other_ink, other_ground), theme


# --- the source -----------------------------------------------------------------------------------

BOARD_MODULES = [board_mod, board_parts, watch]
"""The Board view's code: its panel, its parts, and ``board -w``'s app and renderers."""

PINNED_BACKGROUNDS: dict[str, str] = {
    "$surface": "a dialog's own ground (the board's help, board -w's theme picker): neutral",
    "$boost": "a hovered lane row: Textual's neutral lift",
    "$primary 15%": "the half the narrow board's switch shows: a low wash of the primary",
}
"""Every TCSS background the Board's modules declare, each a theme variable and none a status's
colour at strength. A new one fails :func:`test_no_board_background_is_raw_or_reverse_video`
until it is pinned here, with why it is calm."""


def _css_blocks(tree: ast.Module) -> list[str]:
    """The TCSS the module declares: every ``CSS``/``DEFAULT_CSS`` string, f-strings' text too."""
    blocks = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id in ("CSS", "DEFAULT_CSS") for t in node.targets
        ):
            blocks += [n.value for n in ast.walk(node.value) if isinstance(n, ast.Constant)]
    return [block for block in blocks if isinstance(block, str)]


def _docstrings(tree: ast.Module) -> set[int]:
    """The ids of every docstring node, and of every string standing alone as a statement."""
    return {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }


def _style_strings(tree: ast.Module) -> list[str]:
    """Every string in the module's code (not its docstrings or comments), f-strings' parts too."""
    skip = _docstrings(tree)
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip
    ]


def _raw_background(text: str) -> bool:
    """Whether ``text`` is a Rich style with a background of its own (``bold red on white``):
    prose is no Rich style and parses as none."""
    try:
        return RichStyle.parse(text).bgcolor is not None
    except (StyleSyntaxError, ValueError):
        return False


@pytest.mark.parametrize("module", BOARD_MODULES, ids=lambda m: m.__name__)
def test_no_board_background_is_raw_or_reverse_video(module: Any) -> None:
    """Acceptance 3's second half: every background the Board declares in TCSS is a pinned theme
    variable; nothing is reverse video (TCSS or a Rich style); no Rich style in its code fills a
    background of its own; and a Textual style's background names a theme variable."""
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    css = "\n".join(_css_blocks(tree))
    declared = [value.strip() for value in re.findall(r"background:\s*([^;}]+)", css)]
    assert all(value in PINNED_BACKGROUNDS for value in declared), declared
    assert not re.search(r"text-style:[^;}]*\breverse\b", css), module.__name__
    strings = _style_strings(tree)
    assert not [s for s in strings if "reverse" in s.split()], module.__name__
    assert not [s for s in strings if _raw_background(s)], module.__name__
    for text in (s for s in strings if "$" in s):
        assert all(g.startswith("$") for g in re.findall(r"\bon (\S+)", text)), text


def test_the_scan_sees_what_it_rules_out() -> None:
    """The source scan, on the lines it was written against: the Stream's chips of rc at
    f84f6043 (reverse video) and a raw fill are caught; a chip naming theme variables is not."""
    old = ast.parse('line.append(" x ", style=f"{style} reverse")\nText("a", style="red on white")')
    strings = _style_strings(old)
    assert [s for s in strings if "reverse" in s.split()] == [" reverse"]
    assert [s for s in strings if _raw_background(s)] == ["red on white"]
    assert not _raw_background("$rlx-chip-ink-success on $rlx-chip")
    assert not _raw_background("a number or a click acts on its row")
