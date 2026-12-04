"""The Board's colours are muted and the active theme's own (#99, the owner's feedback 2A).

The owner, at f84f6043: "The board's colour-coding background is too bright and stands out too
much. Make it more muted and relative to the theme. Right now it is pricking my eyes." The
Stream's chips were reverse video: a role's or a status's terminal colour, or the text colour
itself, as a solid fill; and the narrow board's switch drew the half it shows the same way.
The chips are now the theme's chip variables (``theme.chip_colours``): a neutral chip with its
text in the role's tone; a status chip, on a task's latest line alone, the neutral chip with
the muted ink (BF3: it was the status's tone as a low tint).

Measured three ways: the variables under every theme rlx offers (a ratio for every chip, by
WCAG's sum as tests/test_ui_agent_mark_contrast does it), the board as ``board -w`` draws it
under each of them (every background in the Stream, the lane, the team block and the switch is a
wash of the ground it sits on, every chip's text and every pane's title reads at 4.5:1 on its
ground, the keyboard's row is one bar, and a live theme switch leaves nothing of the theme
before), and the Board's source (no reverse video, and no background that names no theme
variable but the pinned ones and the chips' own).
"""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import inspect
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from rich.errors import StyleSyntaxError
from rich.style import Style as RichStyle
from textual.color import Color
from textual.geometry import Region
from textual.theme import BUILTIN_THEMES, Theme
from textual.widget import Widget
from textual.widgets import Button, DataTable, OptionList, Static

from aisquare.cli import watch
from aisquare.cli.ui import board as board_mod
from aisquare.cli.ui import board_parts
from aisquare.cli.ui import theme as theme_mod
from aisquare.cli.ui.board import NAMED_TONES, STATUS_ICONS, WAITING, BoardPanel, chip_style
from aisquare.cli.ui.board_parts import BoardSwitch, LaneRow
from aisquare.cli.ui.theme import (
    CHIP_INK_PREFIX,
    CHIP_VARIABLE,
    FADE_OPACITY,
    NEUTRAL_STRENGTH,
    RLX_THEME,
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
LIGHT = [name for name in READABLE if not THEMES[name].dark]
"""The five light themes among them, where Rich's ``white`` text did not read."""

TEXT = 4.5
"""WCAG AA for normal text (1.4.3): every chip's text on its ground."""
FADED_TEXT = 3.0
"""The floor on the side without the keyboard, drawn at FADE_OPACITY (the manager's call on #6)."""
CALM = 1.6
"""The most a Board background may stand off the ground it sits on, as a WCAG ratio. A 10-20%
tint of a theme's tone over its surface measures 1.03 to 1.49 here; the reverse-video chips it
replaces measured 3 to 17."""


def _drawn_status_chip(status: str) -> str:
    """``status``'s chip as ``board.stream_line`` draws it, on a line about a task that is
    ``status`` now: the style of the span its glyph and its word are drawn in."""
    glyph = STATUS_ICONS[status][0]
    line = board_mod.stream_line(
        TeamEvent(
            seq=1,
            id="evt_status_chip",
            project_id="prj_colours",
            session_id=None,
            kind="task_claimed",
            text="a line about a task",
            task_id="tsk_status_chip",
            created_at=datetime(2026, 12, 3, 12, tzinfo=UTC),
        ),
        {},
        statuses={"tsk_status_chip": status},
    )
    at = line.plain.index(f" {glyph} {status} ")
    [style] = [span.style for span in line.spans if span.start == at]
    assert isinstance(style, str), style
    return style


STATUS_CHIPS = {status: _drawn_status_chip(status) for status in STATUS_ICONS}
"""Each status's chip as ``board.stream_line`` draws it: the muted ink on the neutral chip,
whatever the status (BF3). Read off a drawn line, so the one-style check below reads what the
board draws, not a style this file builds (BF2b, #7861)."""
ROLE_CHIPS = {
    **{role: chip_style(style) for role, style in watch._ROLE_STYLE.items()},
    "another role": chip_style(watch.ROLE_STYLE_NONE),  # watch._who's, a role with no colour
    team_service.PERSON: chip_style("dim"),  # watch._who's for a line no session wrote
}
KIND_CHIP = chip_style("bold")
ALL_CHIPS = {
    **{f"status {k}": v for k, v in STATUS_CHIPS.items()},
    **{f"author {k}": v for k, v in ROLE_CHIPS.items()},
    "kind": KIND_CHIP,
}
CHIP_GROUNDS = {f"${CHIP_VARIABLE}"}
"""What a Textual style in the Board's code may lay its text on (``on $…``): the neutral chip."""


def _generated(theme: Theme) -> dict[str, str]:
    return theme.to_color_system().generate()


def _resolve(style: str, theme: Theme) -> tuple[Color, Color]:
    """(ink, ground) of a chip style under ``theme``: its ``$`` names looked up in the theme's
    chip variables, as Textual looks them up when it draws the line."""
    variables = chip_colours(theme)
    names = re.findall(r"\$([\w-]+)", style)
    words = [word for word in style.split() if word != "bold"]
    assert len(names) == 2 and words == [f"${names[0]}", "on", f"${names[1]}"], style
    assert f"${names[1]}" in CHIP_GROUNDS, style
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
    """Acceptance 1: every chip's ground, the neutral chip, is the theme's text colour at
    NEUTRAL_STRENGTH (under 10%) over its surface, and stands off it by no more than CALM."""
    colours = _generated(THEMES[theme])
    surface = Color.parse(colours["surface"])
    ground = Color.parse(chip_colours(THEMES[theme])[CHIP_VARIABLE])
    assert 0 < NEUTRAL_STRENGTH < 0.10
    assert ground == surface.blend(Color.parse(colours["foreground"]), NEUTRAL_STRENGTH)
    assert contrast(ground.rgb, surface.rgb) <= CALM, ground.hex


def test_a_terminal_theme_draws_its_chips_as_text_alone() -> None:
    """ansi-dark and ansi-light: the terminal paints them, so no wash (no ratio can be known).
    Every chip's ground is the terminal's own background, no fill on a row, which keeps the
    chip's text off the keyboard's bar (on a transparent one the kind's default ink vanished
    there); its colour is its text, in the terminal's own ANSI colour of the tone."""
    assert {"ansi-dark", "ansi-light"} == TERMINALS
    for name in TERMINALS:
        variables = chip_colours(THEMES[name])
        assert variables[CHIP_VARIABLE] == "ansi_default", name
        inks = {k: v for k, v in variables.items() if k != CHIP_VARIABLE}
        assert all(value.startswith("ansi_") for value in inks.values()), inks


def test_statuses_stay_apart_at_a_glance() -> None:
    """Acceptance 2: each status keeps its own glyph and word. The Stream's status chip is one
    style whatever the status (BF3: the muted ink on the neutral chip; it says the task's status
    now), so there its glyph and its word tell it apart; the Work table's icon keeps each its own
    colour: todo, waiting, doing, review, blocked and dropped. Done is no longer doing's green:
    doing's, dimmer (BF11, the hub's small call e; ``tests/test_the_board_s_next_folds.py``
    measures it as drawn). Before BF3 each status's chip was its tone as a low tint, measured
    apart in every theme here."""
    glyphs = [glyph for glyph, _s, _m in STATUS_ICONS.values()]
    assert len(set(glyphs)) == len(glyphs)
    assert len(set(STATUS_CHIPS.values())) == 1, STATUS_CHIPS
    icons = {status: board_mod.status_icon(status).style for status in STATUS_ICONS}
    icons[WAITING] = board_mod.status_icon("todo", waiting=True).style
    apart = ["todo", WAITING, "doing", "review", "blocked", "dropped"]
    assert len({icons[status] for status in apart}) == len(apart), icons
    assert icons["done"] != icons["doing"]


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
    _session("ses_scribe", "scribe"),  # a role watch._ROLE_STYLE has no colour for
]
NO_COLOUR = [s for s in SESSIONS if s.role not in watch._ROLE_STYLE]
"""The sessions whose role has no colour of its own: the manager, the reviewer and the scribe,
whose names were Rich's ``white`` (1.03:1 to 1.33:1 on the light themes, #99's review)."""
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
    inks: dict[str, tuple[int, int, int] | None] = {}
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
                inks[text.strip()] = ink
    return {"loud": loud, "low": low, "chips": chips, "inks": inks}


def test_the_drawn_board_has_no_loud_fill_and_every_chip_reads_in_every_theme(
    scripted: None,
) -> None:
    """The board as ``board -w`` draws it, below 120 columns with the Stream shown, under each of
    the 20 themes in turn (``t``'s live switch): every background in the Stream, the lane, the
    team block and the switch stands off its widget's own ground by CALM or less, every chip's
    text reads at 4.5:1 or more on it, and a status chip is the theme's muted ink on its neutral
    chip, whatever the status (BF3: it says the task's status now, as the Work table does)."""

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
        neutral = Color.parse(variables[CHIP_VARIABLE]).rgb
        muted = Color.parse(variables[f"{CHIP_INK_PREFIX}muted"]).rgb
        for status in STATUSES:
            glyph = STATUS_ICONS[status][0]
            chip = f"{glyph} {status}"
            assert measured["chips"].get(chip) == neutral, (theme, chip)
            assert measured["inks"].get(chip) == muted, (theme, chip)


def _faded(ink: tuple[int, int, int], ground: tuple[int, int, int]) -> tuple[int, int, int]:
    """``ink`` as asq's faded side draws it, at FADE_OPACITY over ``ground``."""
    return Color(*ground).blend(Color(*ink), FADE_OPACITY).rgb


def _line(
    widget: Widget, y: int, *, border: bool = False
) -> list[tuple[str, tuple[int, int, int], tuple[int, int, int]]]:
    """Row ``y`` of ``widget``'s content as drawn, or of the widget with its border (``border``):
    (text, ink, ground) of each segment with words in it and both colours known (reverse video
    swapped, as the screen shows it)."""
    if border:
        strip = widget.render_lines(Region(0, y, widget.outer_size.width, 1))[0]
    else:
        strip = widget.render_line(y)
    out = []
    for segment in strip:
        if segment.style is None or not segment.text.strip():
            continue
        ink, ground = _rgb(segment.style.color), _rgb(segment.style.bgcolor)
        if segment.style.reverse:
            ink, ground = ground, ink
        if ink is not None and ground is not None:
            out.append((segment.text, ink, ground))
    return out


async def _keyboard_row(app: Any, feed: OptionList) -> list[tuple[Any, ...]]:
    """The Stream's highlighted row as drawn, once the page settles."""
    await settle_page(app)
    assert feed.highlighted is not None
    return _line(feed, feed._index_to_line[feed.highlighted] - round(feed.scroll_offset.y))


async def _wide(app: Any, theme: str) -> list[str]:
    """What reads below its floor on the wide board under ``theme``: each pane's title (4.5:1, 3:1
    faded), a no-colour role's name in the team block (the block's own text colour, and 4.5:1 on
    a light theme), a line's ``→ target`` (4.5:1), and the keyboard's row on the Stream (one bar,
    its text at 4.5:1), the Stream holding the keyboard and not."""
    app.theme = theme
    panel = app.query_one(BoardPanel)
    feed = panel.query_one("#feed", OptionList)
    feed.highlighted = None
    await settle_page(app)
    low: list[str] = []
    for pane in ("#sessions", "#tasks", "#feed", "#detailwrap"):
        title = [
            cell
            for cell in _line(panel.query_one(pane), 0, border=True)
            if any(ch.isalpha() for ch in cell[0])
        ]
        assert title, (theme, pane)
        for text, ink, ground in title:
            rest, dimmed = contrast(ink, ground), contrast(_faded(ink, ground), ground)
            if rest < TEXT or dimmed < FADED_TEXT:
                low.append(f"{pane} title {text!r} {rest:.2f}:1, faded {dimmed:.2f}:1")
    block = panel.query_one("#sessions", Static)
    own = _rgb(block.rich_style.color)
    names = {team_service.board_name(session) for session in NO_COLOUR}
    seen = set()
    for y in range(block.size.height):
        for text, ink, ground in _line(block, y):
            for name in (name for name in names if name in text):
                seen.add(name)
                if ink != own or (theme in LIGHT and contrast(ink, ground) < TEXT):
                    low.append(f"team {text!r}: {ink} on {ground} ({contrast(ink, ground):.2f}:1)")
    assert seen == names, (theme, seen)
    targets = [cell for y in range(feed.size.height) for cell in _line(feed, y) if "→" in cell[0]]
    assert targets, theme
    for text, ink, ground in targets:
        if contrast(ink, ground) < TEXT:
            low.append(f"stream {text!r}: {ink} on {ground} ({contrast(ink, ground):.2f}:1)")
    feed.focus()
    feed.highlighted = 2
    for holder in (feed, panel.query_one("#tasks", DataTable)):
        holder.focus()
        row = await _keyboard_row(app, feed)
        grounds = {ground for _t, _i, ground in row}
        if len(grounds) != 1:
            low.append(f"keyboard row, {holder.id} holding the keyboard: grounds {grounds}")
        for text, ink, ground in row:
            if (ratio := contrast(ink, ground)) < TEXT:
                low.append(f"keyboard row {text!r}: {ink} on {ground} ({ratio:.2f}:1)")
    return low


def test_the_wide_board_reads_its_titles_names_targets_and_keyboard_row(scripted: None) -> None:
    """#99's review and tester, in every theme, on the wide board (every pane shown):

    - a pane's title took its border's colour, ``$primary``, 2.61:1 in rlx and 1.91:1 in flexoki
      for the detail's: each title is now its tone as text (``$text-primary``);
    - a manager's, a reviewer's or another colourless role's name was Rich's ``white``: it is the
      block's own text colour (``watch.ROLE_STYLE_NONE``);
    - a line's ``→ target`` was the terminal's yellow, 1.96:1 to 2.69:1 on the light themes: it
      is the theme's warning, made readable (``$rlx-chip-ink-warning``);
    - the chips broke the keyboard's bar into pieces: the row is now one bar, its text black or
      white, whichever reads (Textual's own ink was 2.36:1 on gruvbox's bar)."""

    async def run() -> dict[str, list[str]]:
        app = watch._build_app_class(3600.0, PROJECT)()
        seen = {}
        async with app.run_test(size=(170, 50)):
            await settle_page(app)
            for theme in READABLE:
                seen[theme] = await _wide(app, theme)
        return seen

    assert len(LIGHT) == 5
    low = {theme: found for theme, found in asyncio.run(run()).items() if found}
    assert not low, low


def test_the_switch_shows_its_half_and_both_halves_read(scripted: None) -> None:
    """The narrow board's switch (``b``): the half it shows was reverse video, the text colour as
    a solid fill. Now it is bold, on a low wash of the theme's primary; the other half, the name
    to press, is not bold. Both are Textual's automatic black or white: 4.5:1 or more in every
    theme, on asq's faded side too, where ``$text-muted`` read 3.62:1 to 4.37:1 (#99's tester).
    A terminal theme lays no wash, so there the shown half is underlined as well (#99's review:
    the two halves looked alike)."""

    async def run() -> dict[str, tuple[Any, ...]]:
        app = watch._build_app_class(3600.0, PROJECT)()
        out = {}
        async with app.run_test(size=(100, 30)):
            await settle_page(app)
            switch = app.query_one(BoardSwitch)
            for theme in [*READABLE, *sorted(TERMINALS)]:
                app.theme = theme
                await settle_page(app)
                own = _rgb(switch.background_colors[1].rich_color)
                halves = {
                    b.has_class("-shown"): [s for s in b.render_line(0) if s.text.strip()]
                    for b in switch.query(Button)
                }
                out[theme] = (own, halves)
        return out

    for theme, (own, halves) in asyncio.run(run()).items():
        assert set(halves) == {True, False} and all(halves.values()), theme
        shown, other = halves[True], halves[False]
        assert all(s.style.bold for s in shown) and not any(s.style.bold for s in other), theme
        underlined = theme in TERMINALS
        assert all(bool(s.style.underline) == underlined for s in shown), theme
        assert not any(s.style.underline for s in other), theme
        if theme in TERMINALS:
            continue
        for segment in (*shown, *other):
            ink, ground = _rgb(segment.style.color), _rgb(segment.style.bgcolor)
            assert ink is not None and ground is not None, (theme, segment)
            assert contrast(ground, own) <= CALM, (theme, segment.text, ground)
            rest, dimmed = contrast(ink, ground), contrast(_faded(ink, ground), ground)
            assert rest >= TEXT and dimmed >= TEXT, (theme, segment.text, rest, dimmed)
        assert _rgb(shown[0].style.bgcolor) != own, theme  # the wash


def _stream_cells(feed: OptionList) -> list[tuple[Any, ...]]:
    """The Stream as drawn: each segment's text, ink, ground and weight, row by row."""
    cells: list[tuple[Any, ...]] = []
    for y in range(feed.size.height):
        for segment in feed.render_line(y):
            style = segment.style
            if style is None:
                cells.append((y, segment.text))
                continue
            colours = (_rgb(style.color), _rgb(style.bgcolor))
            cells.append((y, segment.text, *colours, style.bold, style.italic, style.underline))
    return cells


async def _open_stream(app: Any, pilot: Any) -> OptionList:
    """The Stream shown, holding the keyboard, a line highlighted."""
    await settle_page(app)
    panel = app.query_one(BoardPanel)
    if panel.pane != board_parts.STREAM:
        await pilot.press("b")
    feed: OptionList = panel.query_one("#feed", OptionList)
    feed.focus()
    feed.highlighted = 2
    await settle_page(app)
    return feed


async def _fresh(app: Any, feed: OptionList) -> list[tuple[Any, ...]]:
    """The Stream as a fresh app draws it: every line OptionList kept let go first."""
    feed._clear_caches()
    await settle_page(app)
    return _stream_cells(feed)


def test_a_theme_switch_leaves_nothing_of_the_theme_before(scripted: None) -> None:
    """#99's tester, MAJOR-1: OptionList keeps each line it drew by the line's own style, and a
    chip resolves the theme's variables as the line is drawn, so a line whose style two themes
    share kept the first one's chips (the keyboard's row, solarized-dark to -light: navy chips
    on the light theme). After a live ``t`` the Stream is drawn as a fresh app draws it in the
    new theme: solarized-dark to -light and back, the keyboard on a line; two themes alike but
    for their success colour (every line's own style the same in both, the tester's name not);
    and every theme in the picker's order, then back again."""
    twins = [
        dataclasses.replace(THEMES["nord"], name="colours-twin-a"),
        dataclasses.replace(THEMES["nord"], name="colours-twin-b", success="#D08770"),
    ]
    solarized = ["solarized-light", "solarized-dark"]

    async def run() -> tuple[dict[str, Any], list[str]]:
        fresh: dict[str, Any] = {}
        for theme in solarized:
            app = watch._build_app_class(3600.0, PROJECT)()
            async with app.run_test(size=(100, 30)) as pilot:
                feed = await _open_stream(app, pilot)
                app.theme = theme
                fresh[theme] = await _fresh(app, feed)
        stale: list[str] = []
        app = watch._build_app_class(3600.0, PROJECT)()
        async with app.run_test(size=(100, 30)) as pilot:
            for twin in twins:
                app.register_theme(twin)
            feed = await _open_stream(app, pilot)
            for theme in ["solarized-dark", "solarized-light", "solarized-dark"]:
                app.theme = theme
                await settle_page(app)
                if _stream_cells(feed) != fresh[theme]:
                    stale.append(f"to {theme}")
            for theme in ["colours-twin-a", "colours-twin-b", *READABLE, *READABLE[::-1]]:
                app.theme = theme
                await settle_page(app)
                drawn = _stream_cells(feed)
                if drawn != await _fresh(app, feed):
                    stale.append(f"to {theme}")
            app.theme = "colours-twin-b"
            inks = {cell[1].strip(): cell[2] for cell in await _fresh(app, feed) if len(cell) > 2}
        return inks, stale

    inks, stale = asyncio.run(run())
    assert not stale, stale
    # A tester's name is in the success tone (``watch._ROLE_STYLE``: green), which the twins
    # alone differ in. A status chip is muted in both (BF3).
    tester = next(text for text in inks if text.endswith(" tester"))
    success = [Color.parse(chip_colours(twin)[f"{CHIP_INK_PREFIX}success"]).rgb for twin in twins]
    assert success[0] != success[1] and inks[tester] == success[1]  # the twins' testers differ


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


def _whole_strings(tree: ast.Module, module: object = None) -> list[str]:
    """Every string in the module's code read whole: an f-string with the module's own string
    constants filled in (``{CHIP_VARIABLE}`` is ``rlx-chip``) and any other value as ``*``; every
    other string as it stands (not its docstrings, nor an f-string's parts)."""
    skip = _docstrings(tree)
    whole: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.JoinedStr):
            continue
        text = ""
        for value in node.values:
            skip.add(id(value))
            if isinstance(value, ast.Constant):
                text += str(value.value)
            elif (
                isinstance(value, ast.FormattedValue)
                and isinstance(value.value, ast.Name)
                and isinstance(named := getattr(module, value.value.id, None), str)
            ):
                text += named
            else:
                text += "*"
        whole.append(text)
    return whole + [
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


def _off_chip_grounds(text: str) -> list[str]:
    """The grounds a Textual style in ``text`` lays (``on $…``) that are not a chip's own
    (CHIP_GROUNDS): a theme colour at full strength (``on $error``) is a loud fill too."""
    if "$" not in text:
        return []
    return [ground for ground in re.findall(r"\bon (\S+)", text) if ground not in CHIP_GROUNDS]


@pytest.mark.parametrize("module", BOARD_MODULES, ids=lambda m: m.__name__)
def test_no_board_background_is_raw_or_reverse_video(module: Any) -> None:
    """Acceptance 3's second half: every background the Board declares in TCSS is a pinned theme
    variable; nothing is reverse video (TCSS or a Rich style); no Rich style in its code fills a
    background of its own; and a Textual style lays its text on a chip's own ground."""
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    css = "\n".join(_css_blocks(tree))
    declared = [value.strip() for value in re.findall(r"background:\s*([^;}]+)", css)]
    assert all(value in PINNED_BACKGROUNDS for value in declared), declared
    assert not re.search(r"text-style:[^;}]*\breverse\b", css), module.__name__
    strings = [*_style_strings(tree), *_whole_strings(tree, module)]
    assert not [s for s in strings if "reverse" in s.split()], module.__name__
    assert not [s for s in strings if _raw_background(s)], module.__name__
    assert not [s for s in _whole_strings(tree, module) if _off_chip_grounds(s)], module.__name__


def test_the_scan_sees_what_it_rules_out() -> None:
    """The source scan, on the lines it was written against: the Stream's chips of rc at
    f84f6043 (reverse video), a raw fill and a theme colour as a full fill are caught; the chips
    as board.chip_style writes them are not."""
    old = ast.parse('line.append(" x ", style=f"{style} reverse")\nText("a", style="red on white")')
    assert [s for s in _style_strings(old) if "reverse" in s.split()] == [" reverse"]
    assert [s for s in _whole_strings(old) if "reverse" in s.split()] == ["* reverse"]
    assert [s for s in _style_strings(old) if _raw_background(s)] == ["red on white"]
    assert not _raw_background("$rlx-chip-ink-success on $rlx-chip")
    assert not _raw_background("a number or a click acts on its row")
    loud = ast.parse('Content.styled(" x ", f"${CHIP_INK_PREFIX}{tone} on $error")')
    assert [found for s in _whole_strings(loud, board_mod) if (found := _off_chip_grounds(s))] == [
        ["$error"]
    ]
    chips = [s for s in _whole_strings(ast.parse(inspect.getsource(chip_style)), board_mod)]
    assert "$rlx-chip-ink-* on $rlx-chip" in chips
    assert not [s for s in chips if _off_chip_grounds(s)]
