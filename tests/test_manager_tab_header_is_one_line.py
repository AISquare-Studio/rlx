"""MH1: over its pane the Manager tab shows one line, the manager's info line.

Two more sat under it: the team counted per role and state (``λ 2▶  ✓ 1◦  · board for detail``,
a click opened the Board) and a hint (``type to the manager as you would to any Claude session ·
F12 returns to the sidebar``), two rows in a narrow terminal. Both are gone, and their rows are
the pane's. What they said is elsewhere: each agent on its sidebar row, the detail on the Board
tab, F12 in the help. A manager that is not running keeps its prose and its button, while no
agent of the project is at work (one that is has the tab: tests/test_no_manager_shows_an_agent.py).

Driven in the real app over scripted rows, as ``test_ui_shell`` does; every claim reads the
cells the app composites, not the widgets it would look them up by.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from textual.geometry import Region
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Button, Static, TabbedContent

from aisquare.cli.ui import icons
from aisquare.cli.ui.app import FleetApp, HelpScreen
from aisquare.cli.ui.sidebar import STATE_CHIP, ProjectTitle, Sidebar
from aisquare.cli.ui.terminal import TerminalPane
from aisquare.models import FleetAgentStatus
from aisquare.services import fleet as fleet_service
from aisquare.services.needs import MARK
from tests import test_ui_shell as ui_suite
from tests.test_ui_shell import (
    Script,
    card_for,
    drive,
    fleet_app,
    on_screen,
    on_slot,
    row_for,
    seed,
    session_use,
    settle,
    status,
    to_the_sidebar,
)

# The tmux guard and the scripted listing of the UI suite (``no_real_tmux`` is autouse there:
# every tmux call is held to a private socket).
no_real_tmux = ui_suite.no_real_tmux
script = ui_suite.script

SIZES = [(160, 48), (100, 30), (80, 24), (60, 24)]
"""A wide terminal, a laptop's, the classic one, and one under ``Panes.ONE_PANE_BELOW``."""
GONE = ("board for detail", "type to the manager", "returns to the sidebar")
"""Words of the two lines, none of them shown anywhere else on the tab."""

sizes = pytest.mark.parametrize("size", SIZES, ids=lambda size: f"{size[0]}x{size[1]}")


def _frame(manager: str, *, exit_status: int | None = None) -> list[FleetAgentStatus]:
    """The manager in ``manager``'s state over a team that filled the team line."""
    return [
        on_slot(status("prj_a", "manager", "manager", manager, exit_status=exit_status), 2),
        on_slot(status("prj_a", "coder-1", "coder", "working", minute=1), 2),
        status("prj_a", "coder-2", "coder", "waiting", minute=2),
        status("prj_a", "tester-1", "tester", "waiting", minute=3),
        status("prj_a", "reviewer-1", "reviewer", "attention", minute=4),
    ]


def _rows(app: FleetApp, region: Region) -> list[str]:
    """The text composited in ``region``, a row each: what the eye gets there."""
    strips = app.screen._compositor.render_full_update(simplify=True).strips
    rows = []
    for y in range(region.y, region.bottom):
        (strip,) = strips[y]
        rows.append(strip.crop(region.x, region.right).text.strip())
    return rows


def _over(app: FleetApp, view: Widget, pane: Widget) -> list[str]:
    """The rows of ``view`` above ``pane``."""
    top = view.region
    return _rows(app, Region(top.x, top.y, top.width, pane.region.y - top.y))


async def _manager_tab(pilot: Pilot[None]) -> Widget:
    app = fleet_app(pilot)
    await to_the_sidebar(app)
    await pilot.click(card_for(app, "prj_a").query_one(ProjectTitle))
    await settle(app)
    view = app.query_one("#project-prj_a", TabbedContent)
    assert view.active == "tab-manager", "the premise: the Manager tab is the one shown"
    return view.query_one("#manager-tab")


@sizes
@pytest.mark.parametrize("state", ["working", "waiting"])
def test_over_the_managers_pane_is_its_info_line_and_nothing_else(
    tmp_path: Path, script: Script, size: tuple[int, int], state: str
) -> None:
    seed(tmp_path, ("prj_a", "alpha", "amber-otter"))
    script["prj_a"] = _frame(state)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        tab = await _manager_tab(pilot)
        pane = tab.query_one("#manager-pane", TerminalPane)
        seen = {
            "over the pane": _over(app, tab, pane),
            "tab": " ".join(" ".join(_rows(app, tab.region)).split()),
            "pane to the end": pane.region.bottom == tab.region.bottom,
        }
        await to_the_sidebar(app)
        # What the team line counted: every agent on its own row, with its own mark.
        seen["sidebar"] = {
            label: on_screen(row_for(app, f"agt_a_{label}"))
            for label in ("coder-1", "coder-2", "tester-1", "reviewer-1")
        }
        return seen

    seen = drive(go, headroom=session_use((2, 42.0)), size=size)
    chip = STATE_CHIP[state][0]
    [line] = seen["over the pane"]  # one row, and no blank one left behind
    assert line.startswith(f"{icons.ROLE_ICON['manager']} manager  {chip} {state}"), line
    assert not [words for words in GONE if words in seen["tab"]], seen["tab"]
    assert seen["pane to the end"], "the rows the two lines took are the pane's"
    marks = {"coder-1": "▶", "coder-2": "◦", "tester-1": "◦", "reviewer-1": MARK}
    for label, mark in marks.items():
        assert label in seen["sidebar"][label] and mark in seen["sidebar"][label], seen["sidebar"]


@sizes
def test_a_stopped_managers_tab_keeps_its_prose_and_button_and_drops_the_team_line(
    tmp_path: Path, script: Script, size: tuple[int, int]
) -> None:
    seed(tmp_path, ("prj_a", "alpha", "amber-otter"))
    manager, *team = _frame("exited", exit_status=0)
    script["prj_a"] = [manager, *(one.model_copy(update={"state": "exited"}) for one in team)]

    async def go(pilot: Pilot[None]) -> tuple[str, bool, int]:
        app = fleet_app(pilot)
        tab = await _manager_tab(pilot)
        header, button = tab.query_one("#manager-header"), tab.query_one("#start-manager", Button)
        between = button.region.y - header.region.bottom - button.styles.margin.top
        return " ".join(" ".join(_rows(app, tab.region)).split()), button.display, between

    text, button, between = drive(go, headroom=session_use((2, 42.0)), size=size)
    assert text.startswith("alpha's manager exited (0). Start manager begins a new session."), text
    assert button is True and between == 0, "the button is right under the prose"
    assert not [words for words in GONE if words in text], text


@sizes
def test_another_agents_tab_is_its_info_line_over_its_pane_as_before(
    tmp_path: Path, script: Script, size: tuple[int, int]
) -> None:
    """The Agent view draws the same widget (``InfoLine``) and never had the two lines: the
    one row, whose buttons share it, then the pane."""
    seed(tmp_path, ("prj_a", "alpha", "amber-otter"))
    script["prj_a"] = _frame("working")

    async def go(pilot: Pilot[None]) -> tuple[list[str], bool]:
        app = fleet_app(pilot)
        await to_the_sidebar(app)
        await pilot.click(row_for(app, "agt_a_coder-1"))
        await settle(app)
        view = app.query_one("#agent-agt_a_coder-1")
        pane = view.query_one("#agent-pane", TerminalPane)
        return _over(app, view, pane), pane.region.bottom == view.region.bottom

    [line], to_the_end = drive(go, headroom=session_use((2, 42.0)), size=size)
    assert line.startswith(f"{icons.ROLE_ICON['coder']} coder-"), line
    assert "Pause" in line and "Stop" in line, line
    assert to_the_end


def test_f12_still_leaves_the_managers_pane_and_the_help_still_says_so(
    tmp_path: Path, script: Script
) -> None:
    """The one thing the hint alone said on this tab: the key works, and the help names it."""
    seed(tmp_path, ("prj_a", "alpha", "amber-otter"))
    script["prj_a"] = _frame("waiting")

    async def go(pilot: Pilot[None]) -> tuple[bool, bool, str]:
        app = fleet_app(pilot)
        tab = await _manager_tab(pilot)
        pane = tab.query_one("#manager-pane", TerminalPane)
        pane.focus()
        await settle(app)
        typed_into = app.focused is pane
        await pilot.press("f12")
        await settle(app)
        back = app.focused is app.query_one(Sidebar)
        await pilot.press("question_mark")
        await settle(app)
        assert isinstance(app.screen, HelpScreen)
        return typed_into, back, app.screen.keys_text().plain

    typed_into, back, help_text = drive(go)
    assert typed_into and back
    [line] = [row for row in help_text.splitlines() if "back to the sidebar" in row]
    assert line.split()[0] == "F12", line


def test_silence_takes_the_managers_mark_off_its_line_and_gives_it_back(
    tmp_path: Path, script: Script
) -> None:
    """Silence mode (OA2) redraws the Manager tab's line at the click, as it did the two."""
    seed(tmp_path, ("prj_a", "alpha", "amber-otter"))
    script["prj_a"] = _frame("attention")

    async def go(pilot: Pilot[None]) -> list[str]:
        app = fleet_app(pilot)
        header = (await _manager_tab(pilot)).query_one("#manager-header", Static)
        said = [ui_suite.shown(header)]
        for _ in range(2):
            await pilot.click("#silence-toggle")
            await settle(app)
            said.append(ui_suite.shown(header))
        return said

    before, silent, after = drive(go)
    assert MARK in before and MARK not in silent and after == before, (before, silent, after)


def test_the_managers_window_is_born_as_tall_as_the_pane_that_shows_it(
    tmp_path: Path, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    """*Start manager* measures the tab before the pane shows (#149). Under one line the pane
    has all of its rows but one; with three still allowed for, the window is born two short."""
    seed(tmp_path, ("prj_a", "alpha", "amber-otter"))
    sizes_asked: list[tuple[int, int] | None] = []
    running = _frame("working")[0]

    def spawn(project: object, role: str, **kwargs: Any) -> fleet_service.SpawnReceipt:
        sizes_asked.append(kwargs["size"])
        script["prj_a"] = [running]
        return fleet_service.SpawnReceipt(
            agent=running.agent, asked_label=None, tmux_session="asq-amber-otter"
        )

    monkeypatch.setattr(fleet_service, "spawn", spawn)

    async def go(pilot: Pilot[None]) -> tuple[int, int]:
        app = fleet_app(pilot)
        tab = await _manager_tab(pilot)
        tab.query_one("#start-manager", Button).press()
        await settle(app)
        app.refresh_data()
        await settle(app)
        pane = tab.query_one("#manager-pane", TerminalPane)
        assert pane.display, "the premise: the manager runs, and its pane shows"
        return pane.size.width, pane.size.height

    shown_at = drive(go)
    assert sizes_asked == [shown_at]
