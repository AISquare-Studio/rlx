"""BF13: a role's name reads in every theme, in one colour on the Board's team block and its
Stream, and no two roles share one.

The team block drew a role in Rich's terminal colour (``cli.watch._ROLE_STYLE``: magenta a coder,
green a tester), which inside the app is Textual's ANSI palette: 2.94:1 for a coder on
catppuccin-frappe, 3.16:1 for a tester on textual-light. The Stream drew a coder and a tester in
the theme's tone on its chip, another colour. A manager, a reviewer and an agent of no role
were one colour in both places, the text's; and ansi-dark's ``accent`` is its ``success``, so
there a coder and a tester were one colour on the Stream. Now one source, ``theme.role_inks``:
each role's tone of the theme, made readable on every ground it is drawn on, and kept apart
from the others.

Measured on the screen a headless ``FleetApp`` draws (asq's Board), cell by cell, under every
theme it offers, with the Board holding the keyboard and with it faded; and through a live
switch between two themes that differ in one role's tone alone.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from rich.color import Color as RichColor
from rich.style import Style as RichStyle
from textual.color import Color, rgb_to_lab
from textual.containers import VerticalScroll
from textual.theme import BUILTIN_THEMES, Theme
from textual.widget import Widget
from textual.widgets import DataTable, OptionList, Static, TabbedContent

from aisquare.cli import watch
from aisquare.cli.ui import board as board_mod
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.board import BoardPanel
from aisquare.cli.ui.sidebar import ProjectSelected
from aisquare.cli.ui.theme import (
    ANSI_ROLE_TONES,
    CHIP_INK_PREFIX,
    CHIP_VARIABLE,
    GROUNDS,
    OTHER_ROLE,
    RLX_THEME,
    ROLE_ORDER,
    ROLE_TONES,
    chip_colours,
    contrast_ratio,
    faded,
    role_ink,
    role_inks,
    role_key,
)
from aisquare.core import event_time
from aisquare.core.store import store_session
from aisquare.models import (
    FleetAgent,
    FleetAgentStatus,
    ProjectInfo,
    TeamEvent,
    TeamSession,
    TeamTask,
)
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests.test_ui_shell import Script, seed, settle
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script
from tests.ui_workers import settle_page

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

THEMES: dict[str, Theme] = {**BUILTIN_THEMES, RLX_THEME.name: RLX_THEME}
"""Every theme ``t`` offers: Textual's built-ins and rlx."""

AA = 4.5
"""WCAG AA for text (M8), written here: never the code's own constant, which a change to it would
carry along unseen (#815's tester: ``ROLE_APART = 0`` passed every test that read it)."""
FADED = 3.0
"""The faded side's floor (M8), written here too."""
APART = 8.0
"""The least CIE76 ΔE between two roles' inks, and between a role's and the person's: at 2.2 two
chips read as one (#99), written here too."""
OVER_MUTED = 1.4
"""How much more an agent of no role's name reads on its chip than the person's (muted) one, as a
text chip does over a muted one (#99), written here too."""


def _de(one: Color, other: Color) -> float:
    """CIE76 ΔE by Textual's sRGB to Lab (D65), not the code's own helper."""
    a, b = rgb_to_lab(one), rgb_to_lab(other)
    return float(((a.L - b.L) ** 2 + (a.a - b.a) ** 2 + (a.b - b.b) ** 2) ** 0.5)


TERMINALS = sorted(name for name, theme in THEMES.items() if theme.ansi)
READABLE = sorted(set(THEMES) - set(TERMINALS))
"""The themes whose colours are known, each measured; the two ANSI ones are the terminal's."""

ROLES = {
    "manager": "ink-manager",
    "coder": "ink-coder",
    "tester": "ink-tester",
    "reviewer": "ink-reviewer",
    "general-purpose": "ink-general",
}
"""The roles told apart (BF13's five: a manager, a coder, a tester, a reviewer, and a row of no
role of its own), each by the label its agent is named by on the Board."""

PERSON = team_service.PERSON
"""The person's own lines are signed so on the Stream, on the muted chip (``chip_style("dim")``)."""

PROJECT_ID = "prj_role_inks"
TASK_ID = "tsk_role_inks"
"""The task every line names, so the reader's history holds all five agents."""
STRANGER = "ses_qz7stranger"
"""A session the board does not know (none is stored): its line is named by its short id, and
its role is ``watch._who``'s ``unassigned``."""
STRANGER_NAME = team_service.short_id(STRANGER)
NOW = datetime.now().astimezone().replace(second=0, microsecond=0)
SIZE = (170, 40)


def _session(role: str, label: str) -> TeamSession:
    return TeamSession(
        id=f"ses_{label}",
        project_id=PROJECT_ID,
        role=role,
        label=label,
        started_at=NOW - timedelta(hours=1),
        last_seen_at=NOW - timedelta(minutes=1),
        state="working",
    )


@pytest.fixture
def board(tmp_path: Path, script: Script, monkeypatch: pytest.MonkeyPatch) -> Iterator[ProjectInfo]:
    """A project whose five agents each wrote one Stream line: each name is drawn once in the
    team block and once on its Stream line's author chip; and the person wrote the first, a
    session the board does not know the last. Every line names one task, whose history the
    reader shows."""
    (project,) = seed(tmp_path, (PROJECT_ID, "role-inks", None))
    with store_session() as store:
        store.upsert_task(
            TeamTask(
                id=TASK_ID,
                project_id=PROJECT_ID,
                number=1,
                key="paint-the-roles",
                title="paint the roles",
                status="todo",
                created_at=NOW - timedelta(hours=1),
                updated_at=NOW - timedelta(hours=1),
            )
        )
        store.add_team_event(
            TeamEvent(
                id="evt_000",
                project_id=PROJECT_ID,
                session_id=None,
                kind="note",
                text="a line the person typed",
                task_id=TASK_ID,
                created_at=NOW - timedelta(minutes=10),
            )
        )
        for n, (role, label) in enumerate(ROLES.items(), start=1):
            store.upsert_session(_session(role, label))
            store.add_team_event(
                TeamEvent(
                    id=f"evt_{n:03d}",
                    project_id=PROJECT_ID,
                    session_id=f"ses_{label}",
                    kind="note",
                    text=f"a line by the {role}",
                    task_id=TASK_ID,
                    created_at=NOW - timedelta(minutes=10 - n),
                )
            )
        store.add_team_event(
            TeamEvent(
                id="evt_006",
                project_id=PROJECT_ID,
                session_id=STRANGER,
                kind="note",
                text="a line by a session the board does not know",
                task_id=TASK_ID,
                created_at=NOW - timedelta(minutes=3),
            )
        )
    monkeypatch.setattr(board_mod, "_now", lambda: NOW)
    monkeypatch.setattr(event_time, "_now", lambda: NOW)
    yield project


Ink = tuple[object, ...]
"""A drawn colour, comparable: its RGB, or an ANSI one's number (the terminal paints it)."""


def _ink(colour: RichColor | None) -> Ink:
    assert colour is not None
    if colour.triplet is not None and colour.number is None:
        return tuple(colour.triplet)
    return ("ansi", colour.number)


def _drawn(app: Any, widget: Widget, names: Iterable[str]) -> dict[str, tuple[Ink, Ink, RichStyle]]:
    """Each of ``names`` as the screen shows it inside ``widget``: (its ink, its ground, the
    style), read off the compositor's full frame, cell colours as the terminal gets them (an
    ``opacity`` fade blended in)."""
    update = app.screen._compositor.render_full_update(simplify=True)
    region = widget.content_region
    found: dict[str, tuple[Ink, Ink, RichStyle]] = {}
    for y in range(region.y, region.bottom):
        strip = next(iter(update.strips[y])).crop(region.x, region.right)
        for segment in strip:
            style = segment.style
            for name in names:
                if name in segment.text and style is not None:
                    assert not style.reverse, (name, segment)
                    found[name] = (_ink(style.color), _ink(style.bgcolor), style)
    return found


async def _open(app: FleetApp) -> BoardPanel:
    app.post_message(ProjectSelected(PROJECT_ID))
    await settle(app)
    app.query_one(f"#project-{PROJECT_ID}", TabbedContent).active = "tab-board"
    await settle(app)
    panel = app.query_one(BoardPanel)
    feed = panel.query_one("#feed", OptionList)
    feed.highlighted = None  # the keyboard's row is drawn plain, on its bar: no chip to read
    return panel


async def _both(app: FleetApp, panel: BoardPanel) -> dict[str, Any]:
    """The five names in the team block and on the Stream (and the person's, there), as drawn
    now."""
    await settle_page(app)
    team = _drawn(app, panel.query_one("#sessions", Static), ROLES.values())
    stream = _drawn(app, panel.query_one("#feed", OptionList), [*ROLES.values(), PERSON])
    assert set(team) == set(ROLES.values()), (app.theme, team)
    assert set(stream) == {*ROLES.values(), PERSON}, (app.theme, stream)
    return {"team": team, "stream": stream}


def _measure(themes: list[str]) -> dict[str, dict[str, Any]]:
    """Under each of ``themes`` in turn (``t``'s live switch): the Board holding the keyboard,
    then the sidebar holding it, the Board faded."""

    async def run() -> dict[str, dict[str, Any]]:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [], accounts=None)
        seen: dict[str, dict[str, Any]] = {}
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await settle(app)
            panel = await _open(app)
            feed = panel.query_one("#feed", OptionList)
            for theme in themes:
                app.theme = theme
                feed.focus()
                feed.highlighted = None
                held = await _both(app, panel)
                assert not app.content.has_class("-unfocused"), theme
                app.sidebar.focus()
                faded_now = await _both(app, panel)
                assert app.content.has_class("-unfocused"), theme
                seen[theme] = {"held": held, "faded": faded_now}
        return seen

    return asyncio.run(run())


def _rgb(ink: Ink) -> tuple[int, int, int]:
    assert len(ink) == 3, ink
    return (int(ink[0]), int(ink[1]), int(ink[2]))  # type: ignore[call-overload]


def _ratio(ink: Ink, ground: Ink) -> float:
    return contrast_ratio(Color(*_rgb(ink)), Color(*_rgb(ground)))


# --- on the screen ----------------------------------------------------------------------------


def test_every_role_s_name_reads_at_aa_on_the_team_block_and_its_stream_in_every_theme(
    board: ProjectInfo,
) -> None:
    """Acceptance 1, the screen: under each of the 20 themes whose colours are known, each
    role's name reads at 4.5:1 or more in the team block and on its Stream chip while the Board
    holds the keyboard, and at 3:1 with the Board faded; it is the role's ink
    (``theme.role_ink``) in both places, and the Stream's chip is the team block's colour."""
    seen = _measure(READABLE)
    low: list[str] = []
    for theme, sides in seen.items():
        for side, floor in (("held", AA), ("faded", FADED)):
            for where in ("team", "stream"):
                for name, (ink, ground, _style) in sides[side][where].items():
                    if (ratio := _ratio(ink, ground)) < floor:
                        low.append(f"{theme} {side} {where} {name}: {ink} on {ground} {ratio:.2f}")
        for role, name in ROLES.items():
            own = Color.parse(role_ink(THEMES[theme], role)).rgb
            team, stream = (
                seen[theme]["held"]["team"][name][0],
                seen[theme]["held"]["stream"][name][0],
            )
            assert (_rgb(team), _rgb(stream)) == (own, own), (theme, role, team, stream, own)
    assert not low, low


def test_a_terminal_theme_draws_each_role_in_its_own_ansi_colour_in_both_places(
    board: ProjectInfo,
) -> None:
    """ansi-dark and ansi-light, whose colours the terminal paints: each role is one ANSI colour
    of :data:`ANSI_ROLE_TONES`, the same in the team block and on the Stream, and no two roles
    share one. In ansi-dark the theme's own ``accent`` is its ``success``: a coder and a tester
    were one colour on the Stream."""
    seen = _measure(TERMINALS)
    for theme in TERMINALS:
        drawn = seen[theme]["held"]
        inks = {}
        for role, name in ROLES.items():
            team, stream = drawn["team"][name][0], drawn["stream"][name][0]
            assert team == stream, (theme, role, team, stream)
            wanted = role_ink(THEMES[theme], role)
            if wanted == "ansi_default":
                assert team == ("ansi", None), (theme, role, team)
            else:
                assert team[0] == "ansi" and team != ("ansi", None), (theme, role, team)
            inks[role] = team
        assert len(set(inks.values())) == len(inks), (theme, inks)


def test_no_two_roles_share_a_colour_on_the_screen_in_any_theme(board: ProjectInfo) -> None:
    """Acceptance 1: the five drawn inks, pairwise different in every theme (the ANSI two in
    the test above); and at least :data:`APART` apart, so none passes for another."""
    seen = _measure(READABLE)
    close: list[str] = []
    for theme in READABLE:
        team = {role: seen[theme]["held"]["team"][name][0] for role, name in ROLES.items()}
        for one, other in itertools.combinations(team, 2):
            apart = _de(Color(*_rgb(team[one])), Color(*_rgb(team[other])))
            if apart < APART:
                close.append(f"{theme} {one}/{other}: ΔE {apart:.1f}")
    assert not close, close


def test_no_agent_s_author_chip_passes_for_the_person_s_in_any_theme(board: ProjectInfo) -> None:
    """The person signs their own Stream lines on the muted chip; every role's author chip stands
    :data:`APART` or more from it in every theme, as drawn (the ANSI two: another ANSI colour),
    and an agent of no role's reads :data:`OVER_MUTED` times the person's on the same chip. The
    text colour, an agent of no role's, was the muted ink's twin where a theme's text is faint:
    solarized-dark's at ΔE 2.2, the agent's the fainter of the two (#815's MAJOR 1; #99's rule
    undone), and gruvbox's reviewer at 4.1."""
    seen = _measure(sorted(THEMES))
    close: list[str] = []
    for theme, sides in seen.items():
        stream = sides["held"]["stream"]
        person, chip, _style = stream[PERSON]
        for role, name in ROLES.items():
            ink, ground, _style = stream[name]
            if theme in TERMINALS:
                if ink == person:
                    close.append(f"{theme} {role}: {ink}, the person's")
                continue
            if (apart := _de(Color(*_rgb(ink)), Color(*_rgb(person)))) < APART:
                close.append(f"{theme} {role}: ΔE {apart:.1f} from the person's chip")
            if role == "general-purpose":
                assert ground == chip, (theme, ground, chip)
                over = _ratio(ink, ground) / _ratio(person, chip)
                if over < OVER_MUTED:
                    close.append(f"{theme} {role}: {over:.2f} times the person's ratio")
    assert not close, close


NAMES = (*ROLES.values(), STRANGER_NAME)
"""The authors read in select mode, the reader and a line's detail, in the Stream's order."""
DETAIL_THEMES = ("textual-dark", "catppuccin-frappe", "textual-light", "ansi-dark")
"""The themes a Stream line's detail is read in, one switched to live after another: the two
the tester measured, a light one and a terminal one."""


def test_select_mode_the_reader_and_a_line_s_detail_name_each_role_in_its_stream_ink(
    board: ProjectInfo,
) -> None:
    """The Stream's select mode (v: its lines frozen as text, ``watch.feed_line``), the task
    reader's history (``_render_reader``) and a Stream line's detail (``watch._event_detail``)
    name each agent in the ink of its Stream chip, the team block's, and a session the board
    does not know in the no-role ink, each view open across live theme switches (every theme
    for the first two); the ANSI two by ANSI number. All three took
    the terminal's palette: a coder at 2.94:1 on catppuccin-frappe, a debugger at 2.11:1 on
    textual-light (#815's MINOR 2)."""

    async def run() -> dict[str, dict[str, Any]]:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [], accounts=None)
        seen: dict[str, dict[str, Any]] = {theme: {"detail": {}} for theme in THEMES}
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await settle(app)
            panel = await _open(app)
            feed = panel.query_one("#feed", OptionList)
            feed.focus()
            for theme in sorted(THEMES):
                app.theme = theme
                feed.highlighted = None
                seen[theme]["stream"] = (await _both(app, panel))["stream"]
                seen[theme]["stream"].update(_drawn(app, feed, [STRANGER_NAME]))
                assert not app.content.has_class("-unfocused"), theme  # read held, not faded
            for n, name in enumerate(NAMES, start=1):
                feed.highlighted = feed.get_option_index(f"evt_{n:03d}")
                feed.action_select()
                await settle_page(app)
                assert name in panel.detail_text, (name, panel.detail_text)
                for theme in DETAIL_THEMES:
                    app.theme = theme
                    await settle_page(app)
                    assert not app.content.has_class("-unfocused"), (theme, name)
                    found = _drawn(app, panel.query_one("#detail", Static), [name])
                    seen[theme]["detail"][name] = found[name]
            feed.highlighted = None
            panel.action_toggle_select()
            panel.query_one("#feedtext", VerticalScroll).focus()
            for theme in sorted(THEMES):
                app.theme = theme
                await settle_page(app)
                assert not app.content.has_class("-unfocused"), theme
                frozen = panel.query_one("#feedstatic", Static)
                seen[theme]["select"] = _drawn(app, frozen, NAMES)
            panel.action_toggle_select()
            await settle_page(app)
            panel.open_reader(TASK_ID)
            for _ in range(50):
                await settle_page(app)
                if all(name in panel.reader_text for name in NAMES):
                    break
            for theme in sorted(THEMES):
                app.theme = theme
                await settle_page(app)
                assert not app.content.has_class("-unfocused"), theme
                reader = panel.query_one("#reader-text", Static)
                seen[theme]["reader"] = _drawn(app, reader, NAMES)
        return seen

    seen = asyncio.run(run())
    off: list[str] = []
    for theme, views in sorted(seen.items()):
        for where in ("select", "reader", "detail"):
            if where == "detail" and theme not in DETAIL_THEMES:
                continue
            assert set(views[where]) == set(NAMES), (theme, where, views[where])
            for name in NAMES:
                ink, stream = views[where][name][0], views["stream"][name][0]
                if ink != stream:
                    off.append(f"{theme} {where} {name}: {ink}, its Stream chip's {stream}")
    assert not off, off


def _shown(app: Any, panel: BoardPanel) -> str:
    """The detail pane's text as the screen shows it (the compositor's full frame), not what the
    panel last put there: a theme switch draws it again (``BoardPanel._recolour``)."""
    update = app.screen._compositor.render_full_update(simplify=True)
    wrap = panel.query_one("#detailwrap", VerticalScroll).content_region
    region = panel.query_one("#detail", Static).content_region.intersection(wrap)
    rows = []
    for y in range(region.y, region.bottom):
        strip = next(iter(update.strips[y])).crop(region.x, region.right)
        rows.append("".join(segment.text for segment in strip).rstrip())
    return "\n".join(rows)


LINE = "a line by the coder"
"""The Stream line whose detail is shown first (``evt_002``, the coder's)."""
TASK = "paint the roles"
"""The task's title, the first line of its detail."""


async def _a_line_then_a_task(app: Any, pilot: Any, panel: BoardPanel) -> str:
    """A Stream line's detail, then the task's (Enter on its Work row, which opens the reader
    over it; Esc closes the reader), then a live theme switch: what the detail pane shows."""
    feed = panel.query_one("#feed", OptionList)
    feed.focus()
    feed.highlighted = feed.get_option_index("evt_002")
    feed.action_select()
    await settle_page(app)
    assert LINE in _shown(app, panel), "the premise: the line's detail is on the screen"
    table = panel.query_one("#tasks", DataTable)
    table.focus()
    table.move_cursor(row=table.get_row_index(TASK_ID))
    await pilot.press("enter")
    await settle_page(app)
    assert TASK in panel.reader_text, "the premise: Enter on the task opened it in the reader"
    await pilot.press("escape")
    await settle_page(app)
    assert not panel.reader_text, "the premise: Esc closed the reader"
    before = _shown(app, panel)
    assert TASK in before and LINE not in before, ("the premise: the task's detail", before)
    app.theme = "nord" if app.theme != "nord" else "textual-light"
    await settle_page(app)
    return _shown(app, panel)


def test_a_detail_shown_over_a_line_s_stays_through_a_theme_switch(
    board: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A theme switch draws a Stream line's detail again in the new theme's inks
    (``BoardPanel._recolour``) only while it is the detail shown. Once a task's detail has taken
    its place (Enter on its Work row, then Esc out of the reader), or in ``board -w`` a needs-you
    lane item's, the switch leaves that one on the screen, in asq and in ``board -w``. Kept, the
    line came back over the task's, ``detail_text`` still the task's (#815's delta, MINOR 1). An
    asq lane row selects its agent in the left pane and shows no detail, so the lane is
    ``board -w``'s only."""
    coder = _session("coder", "ink-coder")
    agent = FleetAgent(
        id="agt_ink-coder",
        project_id=PROJECT_ID,
        label="ink-coder",
        role="coder",
        pane_id="%ink-coder",
        session_id=coder.id,
        cwd=board.root,
        created_at=coder.started_at,
    )
    waiting = [FleetAgentStatus(agent=agent, state="attention", session=coder)]

    async def in_asq() -> str:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [], accounts=None)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await settle(app)
            panel = await _open(app)
            return await _a_line_then_a_task(app, pilot, panel)

    async def in_board_w() -> tuple[str, str]:
        monkeypatch.setattr(
            fleet_service, "list_agents", lambda project, *, live_only=True: list(waiting)
        )
        app = watch._build_app_class(3600.0, board)()
        async with app.run_test(size=(170, 50)) as pilot:
            await pilot.pause()
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            task = await _a_line_then_a_task(app, pilot, panel)
            feed = panel.query_one("#feed", OptionList)
            feed.focus()
            feed.highlighted = feed.get_option_index("evt_002")
            feed.action_select()
            await settle_page(app)
            assert LINE in _shown(app, panel), "the premise: the line's detail again"
            assert ("waiting", "ink-coder") in panel.lane, ("the premise: the lane", panel.lane)
            panel.action_lane_item(panel.lane.index(("waiting", "ink-coder")))
            await settle_page(app)
            assert LINE not in _shown(app, panel), "the premise: the lane item's detail"
            app.theme = "rose-pine-dawn"
            await settle_page(app)
            return task, _shown(app, panel)

    asq = asyncio.run(in_asq())
    task_w, lane_w = asyncio.run(in_board_w())
    after = (
        ("asq, a task's detail", asq, TASK),
        ("board -w, a task's detail", task_w, TASK),
        ("board -w, a lane item's detail", lane_w, "waits for you"),
    )
    off = [f"{where}: {shown!r}" for where, shown, wanted in after if wanted not in shown]
    back = [f"{where}: {shown!r}" for where, shown, _wanted in after if LINE in shown]
    assert not off and not back, (off, back)


@pytest.mark.parametrize(
    ("role", "tone", "other"),
    [
        ("manager", "primary", "#2F9E44"),
        ("coder", "accent", "#E05CFF"),
        ("tester", "success", "#C92A2A"),
        ("reviewer", "secondary", "#E8590C"),
        ("general-purpose", "foreground", "#FFD8A8"),
    ],
)
def test_a_live_switch_between_twins_recolours_both_the_team_block_and_the_stream(
    board: ProjectInfo, role: str, tone: str, other: str
) -> None:
    """Two themes that differ in one role's tone alone, switched live: the role's name takes
    the new theme's ink in the team block, whose Rich text holds its inks resolved, so it is
    painted again when the Board is told of the switch (``theme_changed_signal``,
    ``BoardPanel._recolour``, OA3's); and on the Stream, whose cached lines a switch lets go."""
    base = THEMES["textual-dark"]
    changes: dict[str, Any] = {"name": f"bf13-twin-{tone}", tone: other}
    twin = dataclasses.replace(base, **changes)
    before, after = role_ink(base, role), role_ink(twin, role)
    assert before != after

    async def run() -> tuple[dict[str, Any], dict[str, Any]]:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [], accounts=None)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await settle(app)
            app.register_theme(twin)
            panel = await _open(app)
            panel.query_one("#feed", OptionList).focus()
            app.theme = base.name
            first = await _both(app, panel)
            app.theme = twin.name
            second = await _both(app, panel)
            return first, second

    first, second = asyncio.run(run())
    name = ROLES[role]
    for where in ("team", "stream"):
        assert _rgb(first[where][name][0]) == Color.parse(before).rgb, where
        assert _rgb(second[where][name][0]) == Color.parse(after).rgb, where


# --- the inks themselves ----------------------------------------------------------------------


@pytest.mark.parametrize("theme", READABLE)
def test_each_role_s_ink_reads_on_every_ground_it_is_drawn_on(theme: str) -> None:
    """``role_inks``: 4.5:1 or more on the screen's ground, a card's and the Stream's chip, and
    3:1 or more faded, for every role, the roles with no tone of their own included."""
    colours = THEMES[theme].to_color_system().generate()
    grounds = [Color.parse(colours[ground]) for ground in GROUNDS]
    grounds.append(Color.parse(chip_colours(THEMES[theme])[CHIP_VARIABLE]))
    inks = role_inks(THEMES[theme])
    assert set(inks) == {*ROLE_TONES, OTHER_ROLE}
    for role, ink in inks.items():
        for ground in grounds:
            colour = Color.parse(ink)
            assert contrast_ratio(colour, ground) >= AA, (role, ink, ground.hex)
            dimmed = faded(colour, ground)
            assert contrast_ratio(dimmed, ground) >= FADED, (role, ink, ground.hex)


@pytest.mark.parametrize("theme", sorted(THEMES))
def test_no_two_tones_share_a_role_s_ink_in_any_theme(theme: str) -> None:
    """Every tone a role is drawn in, :data:`APART` from every other and from the person's chip
    (the muted ink), the roles no screen test draws (a debugger, a remote) among them (the ANSI
    themes: one ANSI colour each): textual-dark's and textual-light's ``warning`` IS their
    ``accent``, so a debugger's ink steps away from a coder's there."""
    inks = role_inks(THEMES[theme])
    by_tone = {
        tone: inks[next(r for r, t in ROLE_TONES.items() if t == tone)]
        for tone in ROLE_ORDER
        if tone != "foreground"
    }
    by_tone["foreground"] = inks[OTHER_ROLE]
    if THEMES[theme].ansi:
        assert by_tone == ANSI_ROLE_TONES
        return
    for one, other in itertools.combinations(ROLE_ORDER, 2):
        apart = _de(Color.parse(by_tone[one]), Color.parse(by_tone[other]))
        assert apart >= APART, (one, other, apart)
    person = Color.parse(chip_colours(THEMES[theme])[f"{CHIP_INK_PREFIX}muted"])
    for tone, ink in by_tone.items():
        assert _de(Color.parse(ink), person) >= APART, (tone, ink, person.hex)


def test_two_tones_a_theme_makes_one_are_still_kept_apart() -> None:
    """A theme of truecolours whose ``accent`` is its ``success`` (as ansi-dark's is): a coder
    and a tester still stand :data:`APART` apart, the later tone moved, readable still."""
    base = THEMES["textual-dark"]
    alike = dataclasses.replace(base, name="bf13-alike", accent=base.success)
    inks = role_inks(alike)
    coder, tester = Color.parse(inks["coder"]), Color.parse(inks["tester"])
    assert _de(coder, tester) >= APART
    assert inks["coder"] == role_inks(base)["tester"]  # the earlier tone keeps its ink
    ground = Color.parse(alike.to_color_system().generate()["background"])
    assert contrast_ratio(tester, ground) >= AA


def test_a_role_without_a_tone_is_the_other_row() -> None:
    for role in ("unassigned", "general-purpose", "ui-tester", "validator", "scribe", None):
        assert role_key(role) == OTHER_ROLE
    for role in ROLE_TONES:
        assert role_key(role) == role
