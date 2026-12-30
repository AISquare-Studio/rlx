"""A manager's view that is open while its project changes (board task 205, the review of 1038):
where the keyboard goes, from one manager to several and back, a wrap-up to its very end, and
the whole view by keyboard.

Each test drives the view that is open through the change. One built after it says nothing about
the one a person has in front of them.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from textual import events
from textual.app import App, ComposeResult
from textual.containers import Vertical
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Input,
    OptionList,
    RadioButton,
    Select,
    Static,
    TextArea,
)
from textual.widgets._footer import FooterKey

from aisquare.cli.ui.agent_menu import AgentMenu
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.board import BoardPanel, TeamBlock, ended_words
from aisquare.cli.ui.manager_dialogs import (
    AddManager,
    AddManagerScreen,
    ManagerBoardWanted,
    ProjectBoardWanted,
    StopManagerScreen,
)
from aisquare.cli.ui.managers import ManagerSeat
from aisquare.cli.ui.sidebar import AgentRow, AgentSelected, ProjectCard, StopAgent
from aisquare.cli.ui.stop import StopAgentScreen
from aisquare.cli.ui.stopped_board import StoppedBoardScreen
from aisquare.cli.ui.terminal import TerminalPane
from aisquare.cli.ui.views.agent import AgentView, InfoLine
from aisquare.cli.ui.views.manager import ManagerView, ViewTabs
from aisquare.cli.ui.views.project import ProjectView
from aisquare.core.store import store_session
from aisquare.models import FleetAgentStatus
from aisquare.services import fleet as fleet_service
from aisquare.services import managers, wrap_up
from aisquare.services import settings as settings_service
from tests.fleet_fakes import list_agents_as
from tests.test_ui_managers import (  # noqa: F401 (fixtures)
    API,
    DOCS,
    PID,
    SEATS,
    add_task,
    fill,
    in_store,
    open_manager,
    owned,
    row_of,
    run,
    said,
    set_boards,
    shop,
    two,
    until,
)
from tests.test_ui_shell import (  # noqa: F401 (fixtures)
    fleet_app,
    no_real_tmux,
    script,
    settle,
    to_the_sidebar,
)

Rows = dict[str, list[FleetAgentStatus]]
pytestmark = pytest.mark.usefixtures("shop")


@pytest.fixture
def typed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str | None, object]]:
    """What reached an agent, by its pane's label: keys, a paste, all of it goes this one way."""
    sent: list[tuple[str | None, object]] = []

    def forward(pane: TerminalPane, _kind: str, value: object) -> bool:
        sent.append((pane.label, value))
        return True

    monkeypatch.setattr(TerminalPane, "_forward", forward)
    return sent


def alone(label: str = "docs") -> list[FleetAgentStatus]:
    """The project while ``label`` is its only manager: no row says whose it is."""
    return [
        owned(label, "manager", None, minute=0),
        owned("coder-pages", "coder", None, minute=3),
        owned("tester-links", "tester", None, minute=4),
    ]


async def frame(pilot: Pilot[None]) -> FleetApp:
    """The next frame, as the timer reads it, and what it changed drawn."""
    app = fleet_app(pilot)
    app.refresh_data()
    await settle(app)
    await pilot.pause()
    return app


async def click_row(pilot: Pilot[None], label: str) -> AgentView:
    app = fleet_app(pilot)
    assert await pilot.click(row_of(app, label))
    await settle(app)
    await pilot.pause()
    view = app.current_view()
    assert isinstance(view, AgentView) and view.status.agent.label == label
    return view


async def show_board(pilot: Pilot[None]) -> BoardPanel:
    """The Board tab of the manager's view that is open, by the mouse."""
    app = fleet_app(pilot)
    assert await pilot.click("#manager-tab-board")
    await settle(app)
    await pilot.pause()
    view = app.current_view()
    assert view is not None
    return view.query_one(BoardPanel)


def holds(app: FleetApp, widget: Widget) -> bool:
    """Whether the keyboard is in ``widget``."""
    focused = app.screen.focused
    return focused is not None and widget in focused.ancestors_with_self


def drawn(view: Widget, query: str) -> bool:
    """Whether ``query``'s widget is on the screen."""
    return any(node.is_on_screen and node.region.area > 0 for node in view.query(query))


def board_words(board: BoardPanel) -> tuple[str, str]:
    """What a board says needs the person, every line of it, and what its tasks' table says."""
    table = board.query_one("#tasks", DataTable)
    rows = [str(cell) for key in table.rows for cell in table.get_row(key)]
    lane = board.query_one("#needs-you-lane")
    said_there = [str(line.render()) for line in lane.query(Static) if line.display]
    return "\n".join(said_there), " ".join(" ".join(rows).split())


def footer(app: FleetApp) -> dict[str, str]:
    """The footer's keys that show, each whole, and their words."""
    bar = app.screen.query_one(Footer)
    keys = [key for key in bar.query(FooterKey) if key.region.area]
    assert all(key.region.right <= bar.region.right for key in keys)
    return {key.key_display: key.description for key in keys}


# --- no key goes to a pane that is not on the screen ----------------------------------------


@pytest.mark.parametrize("away", [True, False], ids=["by another agent", "its own row again"])
def test_back_at_a_manager_whose_board_shows_the_board_has_the_keyboard(
    typed: list[tuple[str | None, object]], away: bool
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        await open_manager(pilot, "docs")
        board = await show_board(pilot)
        app = fleet_app(pilot)
        assert holds(app, board), "a click on the tab gives it the keyboard"
        if away:
            await click_row(pilot, "coder-pages")
        view = await click_row(pilot, "docs")
        assert drawn(view, "BoardPanel") and not drawn(view, "#agent-pane")
        assert holds(app, board)
        folded = "done" in board.folds
        await pilot.press("d", "enter")
        await pilot.pause()
        assert ("done" in board.folds) is not folded, "the board heard its key"
        assert typed == []

    run(go)


def test_below_70_columns_the_board_has_the_keyboard_each_time_it_comes_back(
    typed: list[tuple[str | None, object]],
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        board = await show_board(pilot)
        view = app.current_view()
        assert isinstance(view, AgentView)
        for _ in range(2):
            await pilot.press(view.escape_key)
            await settle(app)
            assert not board.is_on_screen and holds(app, app.sidebar)
            await pilot.press(view.escape_key)
            await settle(app)
            await pilot.pause()
            assert board.is_on_screen and holds(app, board)
        folded = "done" in board.folds
        await pilot.press("d", "enter")
        await pilot.pause()
        assert ("done" in board.folds) is not folded and typed == []

    run(go, size=(60, 30))


async def behind_the_board_tab(pilot: Pilot[None]) -> TerminalPane:
    app = await open_manager(pilot, "docs")
    view = app.current_view()
    assert isinstance(view, AgentView)
    await show_board(pilot)
    return view.pane


async def behind_another_view(pilot: Pilot[None]) -> TerminalPane:
    app = await open_manager(pilot, "docs")
    view = app.current_view()
    assert isinstance(view, AgentView)
    await click_row(pilot, "coder-pages")
    return view.pane


async def behind_the_sidebar(pilot: Pilot[None]) -> TerminalPane:
    app = await open_manager(pilot, "docs")
    view = app.current_view()
    assert isinstance(view, AgentView)
    await to_the_sidebar(app)
    return view.pane


@pytest.mark.parametrize(
    ("hide", "size"),
    [
        (behind_the_board_tab, (140, 40)),
        (behind_another_view, (140, 40)),
        (behind_the_sidebar, (60, 30)),
    ],
    ids=["the board tab", "another view", "the sidebar, below 70 columns"],
)
def test_a_pane_that_is_hidden_takes_no_keyboard_and_sends_nothing(
    typed: list[tuple[str | None, object]],
    hide: Callable[[Pilot[None]], Any],
    size: tuple[int, int],
) -> None:
    """At both ends: it is not given the keyboard, and one that has it still sends nothing."""

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        pane = await hide(pilot)
        assert pane.pane_id is not None and not pane.is_on_screen
        had = app.screen.focused
        pane.focus()
        await settle(app)
        assert app.screen.focused is had and had is not pane
        for key in ("a", "enter"):
            pane.on_key(events.Key(key, key if len(key) == 1 else "\r"))
        pane.on_paste(events.Paste("rm the pages"))
        await settle(app)
        assert typed == []

    run(go, size=size)


def test_a_one_manager_projects_pane_behind_its_other_tabs_sends_nothing(
    script: Rows,  # noqa: F811
    typed: list[tuple[str | None, object]],
) -> None:
    script[PID] = alone()

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        page = app.current_view()
        assert isinstance(page, ProjectView) and page.active == "tab-manager"
        pane = page.query_one("#manager-pane", TerminalPane)
        pane.focus()
        await settle(app)
        await pilot.press("a")
        assert typed == [("docs", "a")], "while it shows, it is the agent's"
        for tab in ("tab-board", "tab-settings"):
            page.active = tab
            pane.on_key(events.Key("b", "b"))  # before the hide has been heard, too
            await settle(app)
            pane.focus()
            await settle(app)
            assert app.screen.focused is not pane
            pane.on_key(events.Key("b", "b"))
        assert typed == [("docs", "a")]

    run(go, seats=(DOCS,))


def test_any_pane_in_something_hidden_is_no_place_for_the_keyboard(
    typed: list[tuple[str | None, object]],
) -> None:
    """The sign-in's pane, the Doctor's, an editor's: each is in a box that hides it."""

    class Box(App[None]):
        def compose(self) -> ComposeResult:
            with Vertical(id="box"):
                yield TerminalPane("%1", escape_key="f12", label="box")
            yield Input()

    async def go() -> None:
        app = Box()
        async with app.run_test() as pilot:
            pane = app.query_one(TerminalPane)
            pane.focus()
            await pilot.pause()
            assert app.focused is pane
            app.query_one("#box").display = False
            pane.on_key(events.Key("a", "a"))
            assert typed == []
            await pilot.pause()
            pane.focus()
            await pilot.pause()
            assert app.focused is not pane
            app.query_one("#box").display = True
            await pilot.pause()
            pane.focus()
            await pilot.pause()
            assert app.focused is pane, "shown again, it takes the keyboard as before"

    asyncio.run(go())


# --- the open view follows the project ------------------------------------------------------


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
def test_the_open_view_gets_its_tabs_when_a_second_manager_is_added(
    script: Rows,  # noqa: F811
    typed: list[tuple[str | None, object]],
    size: tuple[int, int],
) -> None:
    script[PID] = alone()

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        view = app.current_view()
        assert isinstance(view, AgentView)
        pane = view.pane
        await until(pilot, lambda: holds(app, pane))
        assert not drawn(view, "ViewTabs") and not drawn(view, "#manager-carry-on")
        await pilot.press("h", "i")
        pane.scrollback = 7
        set_boards(SEATS)
        script[PID] = two()
        await frame(pilot)
        assert app.current_view() is view and view.pane is pane
        assert drawn(view, "ViewTabs"), "at once, in the view that is open"
        assert pane.scrollback == 7 and holds(app, pane), "scrolled and typed as it was"
        await pilot.press("!")
        assert [value for _label, value in typed] == ["h", "i", "!"]
        board = await show_board(pilot)
        assert {row.agent.label for row in board.agents or []} == {
            "docs",
            "coder-pages",
            "tester-links",
        }
        with store_session() as store:
            store.set_manager_wrapping(PID, "docs", datetime.now(tz=UTC))
        await frame(pilot)
        assert drawn(view, "#manager-carry-on")
        script[PID] = [row for row in two() if row.agent.label != "tester-links"]
        await frame(pilot)
        assert "tester-links" not in {row.agent.label for row in board.agents or []}

    run(go, seats=(DOCS,), size=size)


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
@pytest.mark.parametrize("on", ["session", "board", "search"])
def test_the_open_view_is_the_plain_one_again_when_one_manager_is_left(
    script: Rows,  # noqa: F811
    typed: list[tuple[str | None, object]],
    on: str,
    size: tuple[int, int],
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        view = app.current_view()
        assert isinstance(view, AgentView)
        pane = view.pane
        await until(pilot, lambda: holds(app, pane))
        await pilot.press("h")
        pane.scrollback = 7
        if on != "session":
            board = await show_board(pilot)
            if on == "search":
                await pilot.press("slash", "p")
                assert board.stream_filter == "p"
        set_boards((DOCS,))
        script[PID] = alone()
        await frame(pilot)
        assert app.current_view() is view and view.pane is pane
        assert drawn(view, "#agent-pane") and pane.scrollback == 7
        for gone in ("ViewTabs", "BoardPanel", "BoardLine", "#manager-carry-on"):
            assert not drawn(view, gone)
        if on == "session":
            assert holds(app, pane)
            await pilot.press("i")
            assert [value for _label, value in typed] == ["h", "i"]
            return
        # What was being typed was meant for the board: not a word of it is the manager's, and
        # none of it is a key of the app's (``q`` quits it).
        await pilot.press("q", "x", "enter")
        await settle(app)
        app.app_focus = False  # another window, and this one again
        await pilot.pause()
        app.app_focus = True
        await pilot.pause()
        await pilot.press("q", "enter")
        await settle(app)
        assert [value for _label, value in typed] == ["h"]
        assert app.is_running and app.screen is app.screen_stack[0]
        assert await pilot.click("#agent-pane")
        await pilot.press("i")
        assert [value for _label, value in typed] == ["h", "i"], "a click there, and it is"
        # Several again: its board is there again, with what was searched for.
        set_boards(SEATS)
        script[PID] = two()
        await frame(pilot)
        assert drawn(view, "ViewTabs") and drawn(view, "#agent-pane")
        if on == "search":
            assert (await show_board(pilot)).stream_filter == "p"

    run(go, size=size)


@pytest.mark.parametrize("on", ["the manager's board", "the project's page"])
def test_what_changed_while_another_window_was_in_front_leaves_no_key_loose(
    script: Rows,  # noqa: F811
    typed: list[tuple[str | None, object]],
    on: str,
) -> None:
    """Textual gives the keyboard back to the widget that had it, also where it is hidden by
    then; with nothing to give it to, the app's own keys are live and ``q`` quits."""
    first, then = (two(), alone()) if on == "the manager's board" else (alone(), two())
    script[PID] = first

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        if on == "the manager's board":
            await open_manager(pilot, "docs")
            await show_board(pilot)
        else:
            page = app.current_view()
            assert isinstance(page, ProjectView)
            page.query_one("#manager-pane", TerminalPane).focus()
            await settle(app)
        app.app_focus = False
        await pilot.pause()
        set_boards((DOCS,) if on == "the manager's board" else SEATS)
        script[PID] = then
        await frame(pilot)
        app.app_focus = True
        await settle(app)
        await pilot.pause()
        focused = app.screen.focused
        assert focused is not None and all(node.display for node in focused.ancestors_with_self)
        assert not isinstance(focused, TerminalPane)
        await pilot.press("q", "enter")
        await settle(app)
        assert app.is_running and app.screen is app.screen_stack[0] and typed == []

    run(go, seats=SEATS if on == "the manager's board" else (DOCS,))


def test_a_b_that_comes_when_one_manager_is_left_shows_its_session(
    script: Rows,  # noqa: F811
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        view = app.current_view()
        assert isinstance(view, AgentView)
        set_boards((DOCS,))
        script[PID] = alone()
        await frame(pilot)
        app.post_message(AgentSelected(PID, view.status.agent.id, board=True))
        await settle(app)
        await pilot.pause()
        assert drawn(view, "#agent-pane") and holds(app, view.pane)

    run(go)


def test_the_projects_page_follows_too_and_no_key_goes_astray(
    script: Rows,  # noqa: F811
    typed: list[tuple[str | None, object]],
) -> None:
    script[PID] = alone()

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        page = app.current_view()
        assert isinstance(page, ProjectView) and page.active == "tab-manager"
        pane = page.query_one("#manager-pane", TerminalPane)
        pane.focus()
        await settle(app)
        await pilot.press("h")
        pane.scrollback = 7
        set_boards(SEATS)
        script[PID] = two()
        await frame(pilot)
        assert page.active == "tab-board" and not pane.is_on_screen
        assert app.screen.focused is not None and app.screen.focused.is_on_screen
        await pilot.press("i", "enter")
        await settle(app)
        set_boards((DOCS,))
        script[PID] = alone()
        await frame(pilot)
        assert app.current_view() is page
        page.active = "tab-manager"
        await settle(app)
        assert pane.is_on_screen and pane.scrollback == 7
        assert typed == [("docs", "h")]

    run(go, seats=(DOCS,))


@pytest.mark.parametrize("width", [70, 74, 78, 80, 82, 86, 90, 100])
def test_an_only_managers_bar_is_laid_out_as_any_agents(
    script: Rows,  # noqa: F811
    width: int,
) -> None:
    """What the view has hidden for a second manager takes no room from the first."""
    script[PID] = alone()

    async def go(pilot: Pilot[None]) -> None:
        bars = []
        for label in ("docs", "coder-pages"):
            app = await open_manager(pilot, label)
            view = app.current_view()
            assert isinstance(view, AgentView)
            buttons = [b for b in view.query("#agent-bar Button") if b.is_on_screen]
            bars.append([(str(b.render()), b.region) for b in buttons])
            assert view.query_one("#agent-header").visible
        assert bars[0] == bars[1] and len(bars[0]) == 3

    run(go, seats=(DOCS,), size=(width, 30))


# --- a wrap-up is shown to its end ----------------------------------------------------------


def last_one(waits: str | None = "your answer") -> list[FleetAgentStatus]:
    """api alone, docs' board closed: only its row still says that it wraps up."""
    rows = [
        owned("api", "manager", "api", "waiting", minute=1),
        owned("coder-routes", "coder", "api", minute=2),
    ]
    rows[0] = rows[0].model_copy(update={"wrapping": waits})
    return rows


def info_of(view: Widget) -> str:
    """The info line that shows: in the bar, or under it where the bar has no room."""
    lines = [line for line in view.query(InfoLine) if line.region.area and line.visible]
    assert len(lines) == 1
    return "".join(part.text for part in lines[0].render_line(0))


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
@pytest.mark.parametrize("opened", ["before", "after"])
def test_the_last_of_several_that_wrap_up_is_shown_so_to_its_end(
    script: Rows,  # noqa: F811
    opened: str,
    size: tuple[int, int],
) -> None:
    script[PID] = [*last_one(), owned("docs", "manager", "docs", minute=0)]
    wraps = tuple(ManagerSeat(seat.id, seat.name, seat.work, wrapping_up=True) for seat in SEATS)

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        if opened == "before":
            await open_manager(pilot, "api")
        with store_session() as store:
            store.close_manager_board(PID, "docs", datetime.now(tz=UTC))
        script[PID] = last_one()
        await frame(pilot)
        assert not app.sidebar.managers.get(PID), "no project of several any more"
        if opened == "after":
            await open_manager(pilot, "api")
        view = app.current_view()
        assert isinstance(view, AgentView)
        assert drawn(view, "#manager-carry-on") and not drawn(view, "ViewTabs")
        assert "wrapping up" in info_of(view) and "your answer" in info_of(view)
        assert "wrap up" in "".join(part.text for part in row_of(app, "api").render_line(0))
        script[PID] = last_one("coder-routes")
        await frame(pilot)
        assert "coder-routes" in info_of(view), "what it waits for is the last look's"
        await pilot.pause(0.5)  # the guard against a click aimed at what was there before
        await pilot.click("#manager-carry-on")
        await until(pilot, lambda: "api carries on" in said(app))
        script[PID] = last_one(None)
        await frame(pilot)
        assert "wrapping up" not in info_of(view) and not drawn(view, "#manager-carry-on")
        assert "wrap up" not in "".join(part.text for part in row_of(app, "api").render_line(0))

    in_store(script[PID])
    run(go, seats=wraps, size=size)


def test_the_last_of_several_that_wrap_up_is_asked_the_right_stop_question(
    script: Rows,  # noqa: F811
) -> None:
    script[PID] = [*last_one(), owned("docs", "manager", "docs", minute=0)]
    in_store(script[PID])
    add_task("api")
    wraps = tuple(ManagerSeat(seat.id, seat.name, seat.work, wrapping_up=True) for seat in SEATS)

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "api")
        with store_session() as store:
            store.close_manager_board(PID, "docs", datetime.now(tz=UTC))
        script[PID] = last_one()
        await frame(pilot)
        await pilot.click("#agent-stop")
        await until(pilot, lambda: len(app.screen_stack) > 1)
        await pilot.pause()
        assert isinstance(app.screen, StopManagerScreen)
        head = str(app.screen.query_one("#stop-manager-head", Static).render())
        assert "1 agent running and 1 open task" in head and "It is wrapping up" in head
        assert "It waits for your answer." in head
        assert not app.screen.query("#stop-wrap-up")

    run(go, seats=wraps)


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
def test_the_projects_page_says_that_its_last_manager_wraps_up(
    script: Rows,  # noqa: F811
    size: tuple[int, int],
) -> None:
    script[PID] = last_one()
    in_store(script[PID])
    wraps = tuple(ManagerSeat(seat.id, seat.name, seat.work, wrapping_up=True) for seat in SEATS)

    async def go(pilot: Pilot[None]) -> None:
        with store_session() as store:
            store.close_manager_board(PID, "docs", datetime.now(tz=UTC))
        app = await frame(pilot)
        page = app.current_view()
        assert isinstance(page, ProjectView)
        page.active = "tab-manager"
        await settle(app)
        await pilot.pause()
        # Where the row is narrow the wait is what is said, as in the manager's own view.
        says = "wrapping up, waits for your answer" if size[0] > 80 else "waits for your answer"
        assert says in info_of(page)
        assert drawn(page, "#carry-on-manager")
        await pilot.pause(0.5)
        await pilot.click("#carry-on-manager")
        await until(pilot, lambda: "api carries on" in said(app))
        script[PID] = last_one(None)
        await frame(pilot)
        assert "waits for" not in info_of(page) and not drawn(page, "#carry-on-manager")

    run(go, seats=wraps, size=size)


# --- the whole view by keyboard -------------------------------------------------------------


def names(widget: Widget | None) -> str:
    return "" if widget is None else widget.id or type(widget).__name__


@pytest.mark.parametrize("size", [(160, 48), (80, 24)])
def test_every_tab_and_button_of_a_managers_view_works_by_keyboard(
    monkeypatch: pytest.MonkeyPatch,
    typed: list[tuple[str | None, object]],
    size: tuple[int, int],
) -> None:
    """From the sidebar, where the escape key leads out of the agent's pane."""
    pressed: list[str] = []
    monkeypatch.setattr(FleetApp, "on_carry_on", lambda _app, _event: pressed.append("carry on"))
    monkeypatch.setattr(FleetApp, "on_stop_agent", lambda _app, _event: pressed.append("stop"))

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        view = app.current_view()
        assert isinstance(view, AgentView)
        await until(pilot, lambda: holds(app, view.pane))
        await pilot.press(view.escape_key)
        await settle(app)
        assert holds(app, app.sidebar)
        await pilot.press("tab")
        await pilot.pause()
        assert isinstance(app.screen.focused, ViewTabs)
        keys = footer(app)
        assert keys["←"] == "Manager" and keys["→"] == "Board"
        await pilot.press("right")
        await settle(app)
        await pilot.pause()
        board = view.query_one(BoardPanel)
        assert board.is_on_screen and isinstance(app.screen.focused, ViewTabs)
        await pilot.press("left")
        await settle(app)
        assert view.pane.is_on_screen and not board.is_on_screen
        await pilot.press("right", "enter")
        await settle(app)
        await pilot.pause()
        assert holds(app, board), "Enter goes into what the tab shows"
        stops = []
        for _ in range(12):  # back over the bar, as shift+tab goes
            await pilot.press("shift+tab")
            await pilot.pause()
            stops.append(names(app.screen.focused))
            if isinstance(app.screen.focused, ViewTabs):
                break
        assert {"to-project-board", "agent-stop", "agent-pause", "manager-carry-on"} <= set(stops)
        assert stops[-1] == "manager-tabs"
        for button in ("manager-carry-on", "agent-stop"):
            while names(app.screen.focused) != button:
                await pilot.press("tab")
                await pilot.pause()
            await pilot.press("enter")
            await settle(app)
        assert pressed == ["carry on", "stop"]
        while names(app.screen.focused) != "to-project-board":
            await pilot.press("tab")
            await pilot.pause()
        await pilot.press("enter")
        await settle(app)
        await pilot.pause()
        page = app.current_view()
        assert isinstance(page, ProjectView) and page.active == "tab-board"
        assert holds(app, page.query_one(BoardPanel)), "and the keyboard with it"
        assert typed == []

    wraps = (ManagerSeat("docs", "docs", "the guides", wrapping_up=True), API)
    run(go, seats=wraps, size=size)


@pytest.mark.parametrize("size", [(160, 48), (80, 24), (60, 30)])
@pytest.mark.parametrize("on", ["#tasks", "#manager-tabs", "#to-project-board", "#agent-stop"])
def test_the_escape_key_leads_from_a_managers_board_to_the_sidebar(
    typed: list[tuple[str | None, object]], on: str, size: tuple[int, int]
) -> None:
    """As it does from the session, whichever of the view's parts has the keyboard."""

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        await show_board(pilot)
        view = app.current_view()
        assert isinstance(view, ManagerView)
        app.set_focus(view.query_one(on))
        await pilot.pause()
        assert holds(app, view)
        await pilot.press("f12")
        await settle(app)
        await pilot.pause()
        assert holds(app, app.sidebar) and drawn(app.screen, "Sidebar")
        assert view.tab == "board" and typed == []
        # Then the same from the session, and the keys there are the agent's own.
        view = await click_row(pilot, "docs")
        assert isinstance(view, ManagerView)
        view.show_tab("session", goes_in=True)
        await settle(app)
        await pilot.pause()
        await pilot.press("x", "f12")
        await pilot.pause()
        assert holds(app, app.sidebar) and [value for _label, value in typed] == ["x"]

    run(go, size=size)


def test_with_one_manager_the_escape_key_is_what_it_was_in_its_view(
    script: Rows,  # noqa: F811
) -> None:
    script[PID] = alone()

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        view = app.current_view()
        assert view is not None
        stop = view.query_one("#agent-stop", Button)
        app.set_focus(stop)
        await pilot.press("f12")
        await pilot.pause()
        assert app.screen.focused is stop, "wide, it is a key of the pane's alone"

    run(go, seats=())


@pytest.mark.parametrize("theme", ["rlx", "textual-light", "ansi-dark"])
def test_the_tab_shown_says_that_it_has_the_keyboard(theme: str) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        app.theme = theme
        view = app.current_view()
        assert isinstance(view, AgentView)
        tabs, tab = view.query_one(ViewTabs), view.query_one("#manager-tab-session")

        async def look(widget: Widget) -> tuple[object, ...]:
            app.screen.set_focus(widget)
            await settle(app)
            await pilot.pause()
            style = next(iter(tab.render_line(0))).style
            assert style is not None
            return (style.bgcolor, style.color, style.reverse)

        # Not against the sidebar: the side without the keyboard fades, and would differ by that.
        without, held = await look(view.pane), await look(tabs)
        assert without != held

    run(go)


@pytest.mark.parametrize("size", [(160, 48), (101, 30), (80, 24), (60, 30)])
def test_b_on_a_managers_row_opens_its_board_and_the_footer_says_so(
    typed: list[tuple[str | None, object]], size: tuple[int, int]
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        await to_the_sidebar(app)
        app.sidebar.focus()
        await settle(app)
        await pilot.pause()
        keys = footer(app) if size[0] >= 80 else {}
        if keys:
            assert keys["b"] == "board"
            assert {"?", "q", "R", "r"} <= set(keys), "nothing it had is pushed off but Welcome"
        await pilot.press("b")
        await settle(app)
        await pilot.pause()
        view = app.current_view()
        assert isinstance(view, AgentView)
        assert drawn(view, "BoardPanel") and holds(app, view.query_one(BoardPanel))
        await to_the_sidebar(app)
        app.sidebar.select(f"agent:{row_of(app, 'coder-pages').status.agent.id}")
        app.sidebar.focus()
        await settle(app)
        await pilot.pause()
        if size[0] >= 80:
            assert "b" not in footer(app), "an agent has no board of its own"
        await pilot.press("b")
        await settle(app)
        assert typed == []

    run(go, size=size)


def test_with_one_manager_b_is_no_key_and_the_footer_is_the_one_it_was(
    script: Rows,  # noqa: F811
) -> None:
    script[PID] = alone()

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        app.sidebar.focus()
        await settle(app)
        await pilot.pause()
        assert "b" not in footer(app) and footer(app)["w"] == "welcome"
        await pilot.press("b")
        await settle(app)
        view = app.current_view()
        assert isinstance(view, AgentView) and drawn(view, "#agent-pane")
        assert not view.query(BoardPanel)

    run(go, seats=(DOCS,))


def test_the_help_lists_b(script: Rows) -> None:  # noqa: F811
    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        app.sidebar.focus()
        await pilot.press("question_mark")
        await pilot.pause()
        text = str(app.screen.query_one("#helpbox Static", Static).render())
        assert "its board, in a project with several managers" in " ".join(text.split())

    run(go)


# --- the smaller ones -----------------------------------------------------------------------


def test_project_board_opens_the_board_wherever_the_page_was_left() -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        page = app.current_view()
        assert isinstance(page, ProjectView)
        page.active = "tab-settings"
        await settle(app)
        await open_manager(pilot, "docs")
        await show_board(pilot)
        await pilot.click("#to-project-board")
        await settle(app)
        await pilot.pause()
        assert app.current_view() is page and page.active == "tab-board"

    run(go)


def unread(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fleet's read of the project fails: a frame with a notice, and none of its agents."""

    def fails(*_args: Any, **_kwargs: Any) -> list[FleetAgentStatus]:
        raise fleet_service.FleetError("tmux did not answer")

    list_agents_as(monkeypatch, fails)


def test_a_frame_that_could_not_read_the_agents_leaves_a_managers_board_as_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        board = await show_board(pilot)
        before = {row.agent.label for row in board.agents or []}
        assert before == {"docs", "coder-pages", "tester-links"}
        unread(monkeypatch)
        await frame(pilot)
        assert app.snapshot is not None and PID in app.snapshot.notices
        assert {row.agent.label for row in board.agents or []} == before
        app.post_message(AddManager(PID))
        await settle(app)
        await pilot.pause()
        assert isinstance(app.screen, AddManagerScreen), "it has two: another can be added"
        assert not any("first manager" in note for note in said(app))

    run(go)


def test_add_manager_with_the_agents_unread_and_no_manager_known_says_so(
    script: Rows,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script[PID] = alone()

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        unread(monkeypatch)
        await frame(pilot)
        app.post_message(AddManager(PID))
        await settle(app)
        await pilot.pause()
        assert len(app.screen_stack) == 1
        assert "tmux did not answer" in " ".join(said(app))
        assert not any("first manager" in note for note in said(app))

    run(go, seats=(DOCS,))


def test_two_quick_presses_of_stop_ask_once(monkeypatch: pytest.MonkeyPatch) -> None:
    in_store([row for row in two() if row.agent.manager])
    looks: list[str] = []
    real = fleet_service.leaves_agents

    def look(project: Any, name: str) -> Any:
        looks.append(name)
        return real(project, name)

    monkeypatch.setattr(fleet_service, "leaves_agents", look)

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        view = app.current_view()
        assert isinstance(view, AgentView)
        stop = view.query_one("#agent-stop", Button)
        stop.press()
        stop.press()
        await until(pilot, lambda: isinstance(app.screen, StopManagerScreen))
        await settle(app)
        await pilot.pause()
        assert looks == ["docs"] and len(app.screen_stack) == 2
        await pilot.press("escape")
        await settle(app)
        await pilot.pause()
        assert len(app.screen_stack) == 1, "answered once, it is answered"
        stop.press()
        await until(pilot, lambda: isinstance(app.screen, StopManagerScreen))
        assert looks == ["docs", "docs"], "and a later press asks again, of how it is then"

    run(go)


def test_the_first_and_the_second_press_of_one_with_nothing_left_ask_once() -> None:
    in_store([row for row in two() if row.agent.role == "manager"])

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        view = app.current_view()
        assert isinstance(view, AgentView)
        stop = view.query_one("#agent-stop", Button)
        stop.press()
        stop.press()
        await until(pilot, lambda: isinstance(app.screen, StopAgentScreen))
        await settle(app)
        await pilot.pause()
        assert len(app.screen_stack) == 2

    run(go)


# --- a manager that has stopped is started again from its line ------------------------------


@pytest.mark.parametrize("size", [(160, 48), (80, 24)])
@pytest.mark.parametrize("by", ["mouse", "keyboard"])
def test_one_that_has_stopped_is_started_again_from_its_line(
    script: Rows,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    size: tuple[int, int],
    by: str,
) -> None:
    script[PID] = [row for row in two() if row.agent.manager == "api"]
    in_store(two())
    docs = next(row.agent for row in two() if row.agent.label == "docs")
    asked: list[tuple[str, str | None]] = []

    def restart(project: Any, label: str, **kw: Any) -> Any:
        asked.append((label, kw.get("agent_id")))
        script[PID] = two()
        raise fleet_service.AlreadyBack("docs is back", docs)

    monkeypatch.setattr(managers, "has_gone", lambda _project, name: name == "docs")
    monkeypatch.setattr(managers, "gone_row", lambda *_: None if asked else docs)
    monkeypatch.setattr(fleet_service, "restart", restart)

    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        page = app.current_view()
        assert isinstance(page, ProjectView)
        block = page.query_one("#sessions", Static)
        lines = ["".join(p.text for p in block.render_line(y)) for y in range(block.size.height)]
        ((y, line),) = [(y, line) for y, line in enumerate(lines) if "docs" in line]
        assert "not running  s Start again" in line and "Stop now" not in line
        assert not any("Start again" in other for other in lines if other is not line)
        if by == "mouse":
            await pilot.click("#sessions", offset=(line.index("not running") + 1, y + 1))
            await settle(app)
            assert asked == [], "only its words are the button"
            await pilot.click("#sessions", offset=(line.index("Start again") + 3, y + 1))
        else:
            page.query_one("#tasks").focus()
            await pilot.press("s", "s")
        await until(pilot, lambda: bool(asked))
        await settle(app)
        assert asked == [("docs", docs.id)] and "docs is back" in said(app)
        await frame(pilot)
        lines = ["".join(p.text for p in block.render_line(y)) for y in range(block.size.height)]
        assert not any("Start again" in line for line in lines)
        page.query_one("#tasks").focus()
        await pilot.press("s")
        await settle(app)
        assert len(asked) == 1, "with nobody stopped it is no key"

    run(go, size=size)


@pytest.mark.parametrize("size", [(160, 48), (80, 24)])
@pytest.mark.parametrize("by", ["mouse", "keyboard"])
@pytest.mark.parametrize("left", [0, 2], ids=["none of its agents", "two of its agents"])
def test_a_lost_one_is_started_again_from_its_line_and_has_its_board_there(
    script: Rows,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    size: tuple[int, int],
    by: str,
    left: int,
) -> None:
    """Its tmux window was closed: the listing has its row, and the store no word of an end."""
    lost = owned("docs", "manager", "docs", "lost", minute=0)
    script[PID] = [lost, *(row for row in two()[1:] if left or row.agent.manager != "docs")]
    in_store(two())
    asked: list[tuple[str, str | None]] = []

    def restart(project: Any, label: str, **kw: Any) -> Any:
        asked.append((label, kw.get("agent_id")))
        script[PID] = two()
        raise fleet_service.AlreadyBack("docs is back", lost.agent)

    monkeypatch.setattr(fleet_service, "restart", restart)

    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        page = app.current_view()
        assert isinstance(page, ProjectView)
        y, line = manager_lines(app)["docs"]
        assert "✗ lost" in line and "Start again" in line and "Board" in line
        assert ("lost, 2 run on" in line) is (left > 0 and size == (160, 48))
        assert "Start again" not in manager_lines(app)["api"][1]

        async def ask(key: str, word: str) -> None:
            if by == "mouse":
                block = page.query_one("#sessions")  # a manager's board has one too
                await pilot.click(block, offset=(line.index(word) + 3, y + 1))
            else:
                page.query_one("#tasks").focus()
                await pilot.press(key)

        await ask("m", "Board")
        await until(pilot, lambda: isinstance(app.current_view(), ManagerView))
        view = app.current_view()
        assert isinstance(view, ManagerView) and view.tab == "board"
        await until(pilot, lambda: bool(view.query("#needs-you-lane Static")))
        await settle(app)
        lane, body = board_words(view.query_one(BoardPanel))
        assert "docs is down: open it to restart it" in lane
        assert "is working" not in lane and "Manager tab" not in body
        assert "✗ lost" in whose_line(view)
        names = shown_buttons(view)
        assert names[:2] == ["Manager", "Board"] and len(names) == 3
        assert names[2].startswith("Restart")
        await app.on_project_board_wanted(ProjectBoardWanted(PID))
        await settle(app)
        await pilot.pause()
        await ask("s", "Start again")
        await until(pilot, lambda: bool(asked))
        await settle(app)
        assert asked == [("docs", lost.agent.id)] and "docs is back" in said(app)
        await frame(pilot)
        assert "Start again" not in manager_lines(app)["docs"][1]

    run(go, size=size)


def test_a_lost_one_is_named_so_wherever_one_that_is_down_is(
    script: Rows,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In Add manager it writes no brief, and its name is taken; from another stopped one's
    board, *Next* shows its board."""
    script[PID] = [
        owned("docs", "manager", "docs", "lost", minute=0),
        *(row for row in two() if row.agent.label == "coder-pages"),
    ]
    in_store(two())
    api = next(row.agent for row in two() if row.agent.label == "api")
    monkeypatch.setattr(managers, "has_gone", lambda _project, name: name == "api")
    monkeypatch.setattr(managers, "gone_row", lambda _p, name: api if name == "api" else None)

    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        app.post_message(ManagerBoardWanted(PID, "api"))
        await stopped_board(pilot, "api")
        await pilot.press("m")
        screen = await stopped_board(pilot, "docs")
        head = str(screen.query_one("#stopped-whose", Static).render())
        assert "✗ lost, 1 agent runs on" in head and "running" not in head
        shown = [b.id for b in screen.query("#stopped-head Button") if b.display]
        assert shown == ["stopped-start", "stopped-next", "stopped-close"]
        await pilot.press("escape")
        app.post_message(AddManager(PID))
        await until(pilot, lambda: isinstance(app.screen, AddManagerScreen))
        adding = await fill(pilot, "the index", "docs")
        adding.query_one("#add-manager-submit", Button).press()
        await pilot.pause()
        note = str(adding.query_one("#add-manager-status", Static).render())
        assert note == "docs is lost. Start again is on its line on the project board."
        adding.query_one("#add-manager-name", Input).value = "index"
        adding.query_one("#add-split", RadioButton).value = True
        await pilot.pause()
        adding.query_one("#add-manager-from", Select).value = "docs"
        await pilot.pause()
        adding.query_one("#add-manager-submit", Button).press()
        await pilot.pause()
        note = str(adding.query_one("#add-manager-status", Static).render())
        assert note.startswith("docs is not running and cannot write a brief")

    run(go, size=(160, 48))


@pytest.mark.parametrize(
    ("seat", "how"),
    [
        (ManagerSeat("docs", "docs", stopped=True), "has stopped"),
        (ManagerSeat("docs", "docs", gone=True), "has ended"),
        (ManagerSeat("docs", "docs", lost=True), "is lost"),
    ],
)
def test_add_manager_with_the_name_of_one_that_is_down_says_where_it_is_started_again(
    seat: ManagerSeat, how: str
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        app.push_screen(AddManagerScreen("shop", (seat, API), lambda *_: None))  # type: ignore[arg-type]
        await pilot.pause()
        await fill(pilot, "the guides", "docs")
        app.screen.query_one("#add-manager-submit", Button).press()
        await pilot.pause()
        words = str(app.screen.query_one("#add-manager-status", Static).render())
        assert words == f"docs {how}. Start again is on its line on the project board."

    run(go)


# --- every manager stopped: each has its line, its board and its start ------------------------


@pytest.fixture
def all_down(
    script: Rows,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> list[str]:
    """Both managers of the project stopped, a task open on each one's board, no agent running;
    what is started again, by name, which is up in the next frame."""
    script[PID] = []
    in_store(two())
    add_task("docs", title="the first guide")
    add_task("api", title="the routes")
    rows = {row.agent.label: row for row in two()}
    started: list[str] = []

    def restart(project: Any, label: str, **kw: Any) -> Any:
        assert kw["agent_id"] == rows[label].agent.id
        started.append(label)
        script[PID] = [rows[name] for name in started]
        raise fleet_service.AlreadyBack(f"{label} is back", rows[label].agent)

    monkeypatch.setattr(managers, "has_gone", lambda _project, name: name not in started)
    monkeypatch.setattr(
        managers, "gone_row", lambda _project, name: None if name in started else rows[name].agent
    )
    monkeypatch.setattr(fleet_service, "restart", restart)
    return started


def manager_lines(app: FleetApp) -> dict[str, tuple[int, str]]:
    """The project board's managers, by name: the row each line is on, and what it says."""
    page = app.current_view()
    assert isinstance(page, ProjectView)
    block = page.query_one("#sessions", Static)
    lines = ["".join(p.text for p in block.render_line(y)) for y in range(block.size.height)]
    return {
        name: (y, line) for y, line in enumerate(lines) for name in ("docs", "api") if name in line
    }


async def stopped_board(pilot: Pilot[None], name: str) -> StoppedBoardScreen:
    app = fleet_app(pilot)
    await until(
        pilot, lambda: isinstance(app.screen, StoppedBoardScreen) and app.screen.called == name
    )
    await settle(app)
    screen = app.screen
    assert isinstance(screen, StoppedBoardScreen)
    return screen


def titles(screen: StoppedBoardScreen) -> list[str]:
    (board,) = screen.query(BoardPanel)
    return sorted(task.title for task in board._all_tasks)


@pytest.mark.parametrize("size", [(160, 48), (80, 24)])
def test_with_every_manager_stopped_each_board_opens_and_each_starts_by_keyboard(
    all_down: list[str], size: tuple[int, int]
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        lines = manager_lines(app)
        assert set(lines) == {"docs", "api"}
        for _y, line in lines.values():
            assert "Start again" in line and "Board" in line and "…" not in line
        page = app.current_view()
        assert page is not None
        page.query_one("#tasks").focus()
        await pilot.press("m")
        first = await stopped_board(pilot, "docs")
        assert titles(first) == ["the first guide"]
        await pilot.press("m")
        await stopped_board(pilot, "api")
        assert titles(first) == ["the routes"]
        assert isinstance(app.focused, Widget) and first in app.focused.ancestors
        await pilot.press("m")
        await stopped_board(pilot, "docs")
        await pilot.press("m")
        await stopped_board(pilot, "api")
        await pilot.press("s")  # the second of the two lines, whose key on the page is docs'
        await until(pilot, lambda: all_down == ["api"])
        await settle(app)
        assert len(app.screen_stack) == 1 and "api is back" in said(app)
        await frame(pilot)
        assert "Start again" not in manager_lines(app)["api"][1]
        page.query_one("#tasks").focus()
        await pilot.press("s")
        await until(pilot, lambda: all_down == ["api", "docs"])
        await frame(pilot)
        assert not any("Start again" in line for _y, line in manager_lines(app).values())

    run(go, size=size)


@pytest.mark.parametrize("size", [(160, 48), (80, 24)])
def test_with_every_manager_stopped_each_board_opens_and_each_starts_by_mouse(
    all_down: list[str], size: tuple[int, int]
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        y, line = manager_lines(app)["api"]
        await pilot.click("#sessions", offset=(line.index("Board") + 3, y + 1))
        screen = await stopped_board(pilot, "api")
        assert titles(screen) == ["the routes"]
        head = str(screen.query_one("#stopped-whose", Static).render())
        assert head.startswith("api's board · not running")
        await pilot.click("#stopped-next")
        await stopped_board(pilot, "docs")
        await pilot.click("#stopped-close")
        await until(pilot, lambda: len(app.screen_stack) == 1)
        assert all_down == [], "looking at a board starts nobody"
        y, line = manager_lines(app)["docs"]
        await pilot.click("#sessions", offset=(line.index("Board") + 3, y + 1))
        await stopped_board(pilot, "docs")
        await pilot.click("#stopped-start")
        await until(pilot, lambda: all_down == ["docs"])

    run(go, size=size)


def test_a_stopped_ones_board_goes_back_a_step_at_a_time_and_then_closes(
    all_down: list[str],
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        app.post_message(ManagerBoardWanted(PID, "docs"))
        screen = await stopped_board(pilot, "docs")
        await pilot.press("slash", "g", "u")
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen is screen, "that was out of the filter"
        await pilot.press("escape")
        await until(pilot, lambda: len(app.screen_stack) == 1)
        assert all_down == []

    run(go)


def test_a_manager_started_elsewhere_meanwhile_is_not_offered_on_its_board(
    script: Rows,  # noqa: F811
    all_down: list[str],
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        app.post_message(ManagerBoardWanted(PID, "docs"))
        screen = await stopped_board(pilot, "docs")
        assert screen.query_one("#stopped-start").display
        assert str(screen.query_one(Vertical).border_subtitle).startswith("s start again")
        all_down.append("docs")
        script[PID] = [row for row in two() if row.agent.label == "docs"]
        await frame(pilot)
        assert not screen.query_one("#stopped-start").display
        assert "docs's board · running" in str(screen.query_one("#stopped-whose", Static).render())
        assert "start again" not in str(screen.query_one(Vertical).border_subtitle)
        await pilot.press("s")
        await settle(app)
        assert app.screen is screen and all_down == ["docs"]

    run(go)


def test_a_gone_ones_board_offers_to_stop_what_runs_on(
    script: Rows,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [row for row in two() if row.agent.label != "docs"]
    script[PID] = rows
    in_store(rows)
    monkeypatch.setattr(managers, "has_gone", lambda _project, name: name == "docs")

    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        page = app.current_view()
        assert page is not None
        page.query_one("#tasks").focus()
        await pilot.press("m")
        screen = await stopped_board(pilot, "docs")
        head = str(screen.query_one("#stopped-whose", Static).render())
        assert "gone, 2 agents run on" in head
        assert screen.query_one("#stopped-start").display, "it can be started beside them"
        assert not screen.query_one("#stopped-next").display, "api runs, and has a view"
        await pilot.press("m")
        await settle(app)
        assert app.screen is screen
        await pilot.press("x")
        await until(pilot, lambda: isinstance(app.screen, StopManagerScreen))

    run(go)


def test_the_board_of_one_that_still_has_a_row_is_its_views(
    script: Rows,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its window stands, crashed: the sidebar lists it, so its view has the board."""
    script[PID] = [owned("docs", "manager", "docs", "exited", minute=0), *two()[1:3]]
    in_store(two())
    monkeypatch.setattr(managers, "has_gone", lambda _project, name: name == "docs")

    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        y, line = manager_lines(app)["docs"]
        assert "Start again" in line
        await pilot.click("#sessions", offset=(line.index("Board") + 3, y + 1))
        await settle(app)
        await pilot.pause()
        view = app.current_view()
        assert isinstance(view, ManagerView) and view.status.agent.label == "docs"
        assert view.tab == "board" and len(app.screen_stack) == 1

    run(go)


def test_add_manager_with_every_manager_stopped_is_its_own_dialog(all_down: list[str]) -> None:
    """Not the Spawn dialog, which starts the one called manager."""

    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        app.post_message(AddManager(PID))
        await until(pilot, lambda: len(app.screen_stack) == 2)
        assert isinstance(app.screen, AddManagerScreen) and all_down == []

    run(go)


@pytest.mark.parametrize("tasks", [True, False], ids=["with tasks", "with none"])
def test_no_board_sends_a_person_to_a_manager_tab_that_is_not_there(
    script: Rows,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tasks: bool,
) -> None:
    script[PID] = [owned("api", "manager", "api"), owned("coder-routes", "coder", "api", minute=2)]
    in_store(two())
    if tasks:
        add_task("docs")
    monkeypatch.setattr(managers, "has_gone", lambda _project, name: name == "docs")

    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        page = app.current_view()
        assert page is not None
        lane, body = board_words(page.query_one(BoardPanel))
        assert lane == "nothing needs you"
        assert "No open tasks here. Each manager's own are on its board." in body
        app.post_message(ManagerBoardWanted(PID, "docs"))
        screen = await stopped_board(pilot, "docs")
        lane, body = board_words(screen.query_one(BoardPanel))
        assert lane == "nothing needs you" and "Manager tab" not in body
        assert ("No open tasks." in body) is not tasks
        await pilot.press("escape")
        api = next(row.agent.id for row in two() if row.agent.label == "api")
        app.post_message(AgentSelected(PID, api, board=True))
        await until(pilot, lambda: isinstance(app.current_view(), ManagerView))
        view = app.current_view()
        assert view is not None
        await until(pilot, lambda: bool(view.query("#needs-you-lane Static")))
        await settle(app)
        lane, body = board_words(view.query_one(BoardPanel))
        assert "Manager tab" in lane and "Manager tab" in body, "it is the tab beside this one"

    run(go)


# --- a manager that has ended, in the view a person has open ----------------------------------


def shown_buttons(view: AgentView) -> list[str]:
    """The buttons of the view's bar that are on screen, its tabs too, from the left."""
    bar = view.query_one("#agent-bar")
    found = [b for b in bar.query(Button) if all(n.display for n in b.ancestors_with_self)]
    return [str(b.label) for b in sorted(found, key=lambda b: b.region.x)]


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
@pytest.mark.parametrize("left", ["several", "one"])
def test_the_open_view_of_one_that_wrapped_up_and_quit_says_so(
    script: Rows,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    typed: list[tuple[str | None, object]],
    left: str,
    size: tuple[int, int],
) -> None:
    """``left``: how many managers the project has once docs has gone."""
    rows = [row for row in two() if row.agent.manager in ("docs", "api")]
    docs = rows[0].model_copy(update={"wrapping": "its turn to end"})
    script[PID] = [docs, *(row for row in rows if row.agent.manager == "api")]
    in_store(script[PID])
    add_task("docs", "done", "the first guide")
    wraps = [ManagerSeat("docs", "docs", "the guides", wrapping_up=True), API]
    if left == "several":
        wraps.append(ManagerSeat("web", "web"))
    quit_: list[str] = []
    monkeypatch.setattr(
        managers, "gone_row", lambda _project, name: docs.agent if name in quit_ else None
    )
    done = wrap_up.Ended("docs", datetime.now(tz=UTC), 1, ((1, "the first guide"),), None, 1)
    monkeypatch.setattr(wrap_up, "ended", lambda _project: [done] if quit_ else [])
    asked: list[tuple[str, str | None]] = []

    def restart(project: Any, label: str, **kw: Any) -> Any:
        asked.append((label, kw.get("agent_id")))
        raise fleet_service.FleetError("not in a test")

    monkeypatch.setattr(fleet_service, "restart", restart)

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        view = app.current_view()
        assert isinstance(view, ManagerView)
        assert {"Carry on", "Pause", "Stop"} <= set(shown_buttons(view))
        # Its row goes a moment before it is known that it has ended: nothing is said yet.
        script[PID] = [row for row in rows if row.agent.manager == "api"]
        with store_session() as store:
            store.close_manager_board(PID, "docs", datetime.now(tz=UTC))
        await frame(pilot)
        assert "Carry on" in shown_buttons(view) and "exited" not in info_of(view)
        quit_.append("docs")
        await frame(pilot)
        await pilot.pause()
        assert app.current_view() is view
        assert shown_buttons(view) == ["Manager", "Board", "Start again"]
        assert "exited" in info_of(view) and "wrapping up" not in info_of(view)
        said_there = " ".join(view.pane.placeholder.split())
        assert said_there.startswith("docs has wrapped up and quit. Start again brings it back")
        assert view.pane.pane_id is None
        view.pane.focus()
        await pilot.press("h", "i", "enter")
        assert typed == []
        view.show_tab("board")
        await settle(app)
        await until(pilot, lambda: bool(view.query("#needs-you-lane Static")))
        await settle(app)
        board = view.query_one(BoardPanel)
        assert drawn(view, "BoardPanel") and board.manager is not None
        assert board.manager.id == "docs"
        assert board_words(board)[0] == "nothing needs you"
        assert "No open tasks." in board_words(board)[1] and "Manager" not in board_words(board)[1]
        assert whose_line(view) == "docs's board · wrapped up and quit · the guides"
        view.show_tab("session")
        view.query_one("#agent-restart", Button).press()
        await until(pilot, lambda: bool(asked) or len(app.screen_stack) == 2)
        if not asked:
            assert "Start docs again?" in str(app.screen.query(Static).first().render())
            await pilot.press("enter")
        await until(pilot, lambda: bool(asked))
        await settle(app)
        assert asked == [("docs", docs.agent.id)]
        assert shown_buttons(view) == ["Manager", "Board", "Start again"], "and it stays"

    run(go, seats=wraps, size=size)


def test_the_open_view_of_one_that_was_stopped_says_what_runs_on_and_when_it_is_back(
    script: Rows,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script[PID] = two()
    in_store(two())
    docs = next(row for row in two() if row.agent.label == "docs")
    down = [True]
    monkeypatch.setattr(managers, "has_gone", lambda _project, name: name == "docs" and down[0])
    monkeypatch.setattr(
        managers, "gone_row", lambda _p, name: docs.agent if name == "docs" and down[0] else None
    )

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        view = app.current_view()
        assert isinstance(view, ManagerView)
        script[PID] = [row for row in two() if row.agent.label != "docs"]
        await frame(pilot)
        assert "docs is not running; 2 of its agents run on." in view.pane.placeholder
        assert shown_buttons(view) == ["Manager", "Board", "Start again"]
        script[PID] = [row for row in two() if row.agent.manager == "api"]
        await frame(pilot)
        assert view.pane.placeholder.startswith("docs is not running. Start again")
        # Started from the project board, or at a shell: it is in a row of its own by now.
        down[0] = False
        new = docs.model_copy(update={"agent": docs.agent.model_copy(update={"id": "agt_new"})})
        script[PID] = [new, *two()[1:]]
        await frame(pilot)
        assert shown_buttons(view) == ["Manager", "Board"]
        assert view.pane.placeholder == "docs runs again. Its row in the sidebar opens it."

    run(go)


@pytest.mark.parametrize("starts", [1, 3])
@pytest.mark.parametrize("ends_as", ["gone", "a dead window first", "gone at the end", "unseen"])
def test_start_again_starts_the_row_it_ran_in_last_and_shows_the_new_one(
    script: Rows,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    starts: int,
    ends_as: str,
) -> None:
    """Stopped, started from somewhere else, ``starts`` times, and stopped again, its page open
    all the while, also where no frame saw it run. Pinned to the row the page was opened with,
    *Start again* was refused: "docs is another agent now". It starts the last one, and the page
    gives way to the new row's, as after any restart."""
    script[PID] = two()
    in_store(two())
    docs = next(row for row in two() if row.agent.label == "docs")
    others = [row for row in two() if row.agent.label != "docs"]
    last: list[FleetAgentStatus] = [docs]
    down = [False]
    monkeypatch.setattr(managers, "has_gone", lambda _project, name: name == "docs" and down[0])
    monkeypatch.setattr(
        managers, "gone_row", lambda _p, name: last[0].agent if name == "docs" and down[0] else None
    )
    asked: list[str | None] = []

    def as_row(row_id: str, **now: object) -> FleetAgentStatus:
        agent = docs.agent.model_copy(update={"id": row_id})
        return docs.model_copy(update={"agent": agent, **now})

    def restart(project: Any, label: str, **kw: Any) -> fleet_service.RestartReceipt:
        asked.append(kw.get("agent_id"))
        new = as_row("agt_by_the_page")
        script[PID] = [new, *others]
        down[0] = False
        return fleet_service.RestartReceipt(
            replaced=last[0].agent,
            started=new.agent,
            resumed=True,
            was_running=False,
            tmux_session="asq-shop",
        )

    monkeypatch.setattr(fleet_service, "restart", restart)

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        view = app.current_view()
        assert isinstance(view, ManagerView)

        async def stopped() -> None:
            if ends_as == "a dead window first":
                dead = last[0].model_copy(update={"state": "exited"})
                script[PID] = [dead, *others]
                await frame(pilot)
            script[PID], down[0] = others, True
            await frame(pilot)
            assert shown_buttons(view) == ["Manager", "Board", "Start again"]

        await stopped()
        for number in range(1, starts + 1):
            last[0], down[0] = as_row(f"agt_elsewhere_{number}"), False
            script[PID] = [last[0], *others]
            if ends_as != "unseen":
                await frame(pilot)
                assert shown_buttons(view) == ["Manager", "Board"]
            if ends_as != "gone at the end" or number == starts:
                await stopped()  # else restarted there, and seen in one row after the other
        assert app.current_view() is view, "the page stays, and is the one that asks"
        view.query_one("#agent-restart", Button).press()
        await until(pilot, lambda: bool(asked) or len(app.screen_stack) == 2)
        if not asked:
            await pilot.press("enter")
        await until(pilot, lambda: bool(asked))
        await settle(app)
        await until(pilot, lambda: app.current_view() is not view)
        assert asked == [f"agt_elsewhere_{starts}"]
        shown = app.current_view()
        assert isinstance(shown, ManagerView) and shown.status.agent.id == "agt_by_the_page"
        assert {"Pause", "Stop"} <= set(shown_buttons(shown))

    run(go)


def test_one_whose_dead_window_is_still_listed_is_offered_its_restart_and_its_board(
    script: Rows,  # noqa: F811
) -> None:
    script[PID] = two()
    in_store(two())
    seats = (ManagerSeat("docs", "docs", "the guides", wrapping_up=True), API)

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        view = app.current_view()
        assert isinstance(view, ManagerView)
        assert "Carry on" in shown_buttons(view)
        script[PID] = [owned("docs", "manager", "docs", "exited", minute=0), *two()[1:]]
        await frame(pilot)
        names = shown_buttons(view)
        assert names[:2] == ["Manager", "Board"] and len(names) == 3
        assert names[2].startswith("Restart")
        assert "exited" in info_of(view) and "wrapping up" not in info_of(view)

    run(go, seats=seats)


def ended_row(how: str) -> Any:
    """docs' own row once it has ended: ``crashed``, or stopped for a replacement that then did
    ``not`` start, whose window has gone."""
    row = owned("docs", "manager", "docs", "exited", minute=0)
    ended = {"ended_at": datetime.now(tz=UTC), "exit_status": 0 if how == "not restarted" else 1}
    agent = row.agent.model_copy(update=ended)
    return row.model_copy(update={"agent": agent, "not_restarted": how == "not restarted"})


def ended_as(how: str) -> list[FleetAgentStatus]:
    """The project's rows once docs has ended: ``crashed``, its window still listed, or stopped
    with its agents running on."""
    left = [row for row in two() if row.agent.label != "docs"]
    if how == "crashed":
        return [owned("docs", "manager", "docs", "exited", minute=0), *left]
    return left


@pytest.fixture
def ends(script: Rows, monkeypatch: pytest.MonkeyPatch) -> list[bool]:  # noqa: F811
    """Whether docs has ended, for the store's word on it: append to it, and it has."""
    script[PID] = two()
    in_store(two())
    docs = two()[0].agent
    ended: list[bool] = []
    monkeypatch.setattr(managers, "has_gone", lambda _p, name: name == "docs" and bool(ended))
    monkeypatch.setattr(
        managers, "gone_row", lambda _p, name: docs if name == "docs" and ended else None
    )
    return ended


def whose_line(view: AgentView) -> str:
    return str(view.query_one("#board-whose", Static).render())


def whose_drawn(view: AgentView) -> str:
    """The same line as the screen has it, in the room there is."""
    line = view.query_one("#board-whose", Static)
    return "".join(part.text for part in line.render_line(0)).rstrip()


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
@pytest.mark.parametrize("tasks", [True, False], ids=["with tasks", "with none"])
@pytest.mark.parametrize("how", ["crashed", "stopped"])
def test_the_board_tab_that_is_open_says_that_its_manager_has_ended(
    script: Rows,  # noqa: F811
    ends: list[bool],
    how: str,
    tasks: bool,
    size: tuple[int, int],
) -> None:
    if tasks:
        add_task("docs")

    async def go(pilot: Pilot[None]) -> None:
        await open_manager(pilot, "docs")
        board = await show_board(pilot)
        view = fleet_app(pilot).current_view()
        assert isinstance(view, ManagerView)
        lane, body = board_words(board)
        assert lane.startswith("nothing needs you")
        assert ("on the Manager tab" in body) is not tasks, "its session is beside it"
        assert whose_line(view) == "docs's board · the guides"
        ends.append(True)
        script[PID] = ended_as(how)
        await frame(pilot)
        assert drawn(view, "BoardPanel") and view.query_one(BoardPanel) is board
        lane, body = board_words(board)
        assert "is working" not in lane and "Manager tab" not in lane
        assert "Manager tab" not in body and ("No open tasks." in body) is not tasks
        whole = size == (140, 40)
        assert ("gone, 2 agents run on" if whole else "2 run on") in whose_drawn(view)
        await pilot.resize_terminal(80, 24)
        await pilot.pause()
        assert "2 run on" in whose_drawn(view), "in the room it has by now"
        # It runs again, in this row or in one of its own.
        ends.clear()
        new = two()[0]
        if how == "stopped":
            new = new.model_copy(update={"agent": new.agent.model_copy(update={"id": "agt_new"})})
        script[PID] = [new, *two()[1:]]
        await frame(pilot)
        lane, body = board_words(board)
        here = how == "crashed"
        assert ("on the Manager tab" in body) is (here and not tasks)
        assert ("runs again" in whose_line(view)) is not here
        assert "gone" not in whose_line(view)

    run(go, size=size)


@pytest.mark.parametrize("size", [(160, 48), (80, 24)])
@pytest.mark.parametrize("by", ["mouse", "keyboard"])
@pytest.mark.parametrize("how", ["not restarted", "crashed", "cut off"])
def test_a_gone_one_is_started_again_from_its_line_its_agents_running_on(
    script: Rows,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    size: tuple[int, int],
    by: str,
    how: str,
) -> None:
    script[PID] = two()[1:] if how == "cut off" else [ended_row(how), *two()[1:]]
    in_store(two())
    docs = two()[0].agent
    asked: list[tuple[str, str | None]] = []

    def restart(project: Any, label: str, **kw: Any) -> Any:
        asked.append((label, kw.get("agent_id")))
        script[PID] = two()
        raise fleet_service.AlreadyBack("docs is back", docs)

    monkeypatch.setattr(managers, "has_gone", lambda _project, name: name == "docs")
    monkeypatch.setattr(managers, "gone_row", lambda *_: None if asked else docs)
    monkeypatch.setattr(fleet_service, "restart", restart)

    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        page = app.current_view()
        assert isinstance(page, ProjectView)
        y, line = manager_lines(app)["docs"]
        assert "2 run on" in line and "x Stop" in line and "m Board" in line
        lane = " ".join(board_words(page.query_one(BoardPanel))[0].split())
        why = {"not restarted": "docs didn't restart: open it to restart it", "cut off": ""}
        assert why.get(how, "docs is down: open it to restart it") in lane
        assert ("docs" in lane) is (how != "cut off"), "a stop that a person asked for"
        if by == "mouse":
            block = page.query_one("#sessions")
            await pilot.click(block, offset=(line.index("s Start") + 3, y + 1))
        else:
            page.query_one("#tasks").focus()
            await pilot.press("s", "s")
        await until(pilot, lambda: bool(asked))
        await settle(app)
        assert asked == [("docs", docs.id)] and "docs is back" in said(app)
        await frame(pilot)
        assert "Start" not in manager_lines(app)["docs"][1]

    run(go, size=size)


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
def test_one_that_did_not_restart_is_opened_from_the_sidebar_as_one_that_crashed(
    script: Rows,  # noqa: F811
    ends: list[bool],
    size: tuple[int, int],
) -> None:
    """Its view was closed: its row is there, and the view it opens says how it is."""
    script[PID] = [ended_row("not restarted"), *two()[1:]]
    ends.append(True)

    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        assert "docs" in [row.status.agent.label for row in app.sidebar.query(AgentRow)]
        await open_manager(pilot, "docs")
        board = await show_board(pilot)
        await settle(app)
        view = app.current_view()
        assert isinstance(view, ManagerView)
        lane, body = board_words(board)
        assert "docs didn't restart" in lane
        assert "is working" not in lane and "Manager tab" not in body
        assert "2 run on" in whose_line(view) or "2 agents run on" in whose_line(view)
        names = shown_buttons(view)
        assert names[:2] == ["Manager", "Board"] and len(names) == 3
        assert names[2].startswith("Restart")

    run(go, size=size)


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
def test_one_whose_replacement_did_not_start_is_said_to_have_ended(
    script: Rows,  # noqa: F811
    size: tuple[int, int],
) -> None:
    """A move at the usage limit, with nobody watching: the stop has worked, the start has not.
    The store's own word on it, nothing standing in."""
    docs, *others = two()
    rows = [docs.model_copy(update={"agent": docs.agent.model_copy(update={"session_id": "s1"})})]
    script[PID] = [*rows, *others]
    in_store(script[PID])

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        board = await show_board(pilot)
        view = app.current_view()
        assert isinstance(view, ManagerView) and "is working" in board_words(board)[0]
        script[PID] = others
        with store_session() as store:
            ended = store.end_fleet_agent(rows[0].agent.id, exit_status=0, ended_by="stopped")
        await frame(pilot)
        assert whose_line(view) == "docs's board · the guides", "it may run again yet"
        with store_session() as store:
            fleet_service._emit_exit(store, ended, why=fleet_service.HANDOVER_FAILED)
        await frame(pilot)
        lane, body = board_words(board)
        assert "is working" not in lane and "Manager tab" not in body
        gone = "gone, 2 agents run on" if size == (140, 40) else "2 run on"
        assert whose_line(view).startswith("docs's board · ") and gone in whose_line(view)
        assert "Start again" in shown_buttons(view)
        await app.on_project_board_wanted(ProjectBoardWanted(PID))
        await settle(app)
        await pilot.pause()
        line = manager_lines(app)["docs"][1]
        assert "run on" in line and "s Start" in line and "x Stop" in line and "Board" in line
        page = app.current_view()
        assert page is not None
        page.query_one("#tasks").focus()  # a manager's board has one too
        await pilot.press("m")
        screen = await stopped_board(pilot, "docs")
        shown = [b.id for b in screen.query("#stopped-head Button") if b.display]
        assert "stopped-start" in shown and "stopped-stop" in shown

    run(go, size=size)


@pytest.mark.parametrize("left", [True, False], ids=["its agents run on", "none does"])
def test_a_store_that_cannot_say_leaves_the_line_and_the_board_of_a_stopped_one(
    script: Rows,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    left: bool,
) -> None:
    """The agents were read, and whether docs has ended could not be: what was known stands."""
    others = [row for row in two()[1:] if left or row.agent.manager != "docs"]
    script[PID] = others
    in_store(two())
    monkeypatch.setattr(managers, "has_gone", lambda _p, name: name == "docs")

    def locked(_project: str, _name: str) -> bool:
        raise sqlite3.OperationalError("database is locked")

    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        does = "Stop now" if left else "Start again"
        before = manager_lines(app)["docs"][1]
        assert does in before
        app.post_message(ManagerBoardWanted(PID, "docs"))
        screen = await stopped_board(pilot, "docs")

        def head() -> tuple[str, list[str | None]]:
            whose = str(screen.query_one("#stopped-whose", Static).render())
            return whose, [b.id for b in screen.query("#stopped-head Button") if b.display]

        was = head()
        assert "stopped-start" in was[1] and "running" not in was[0].replace("not running", "")
        monkeypatch.setattr(managers, "has_gone", locked)
        await frame(pilot)
        assert head() == was
        await pilot.press("escape")
        await frame(pilot)
        assert manager_lines(app)["docs"][1] == before
        script[PID] = two()
        await frame(pilot)
        line = manager_lines(app)["docs"][1]
        assert "working" in line and does not in line, "its row says that it runs"

    run(go, size=(140, 40))


def test_the_board_tab_of_one_that_is_paused_does_not_say_that_it_is_working(
    script: Rows,  # noqa: F811
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        await open_manager(pilot, "docs")
        board = await show_board(pilot)
        view = fleet_app(pilot).current_view()
        assert isinstance(view, ManagerView) and "is working" in board_words(board)[0]
        script[PID] = [owned("docs", "manager", "docs", "paused", minute=0), *two()[1:]]
        await frame(pilot)
        lane, body = board_words(board)
        assert lane == "nothing needs you" and "Manager tab" not in body
        assert whose_line(view) == "docs's board · paused · the guides"
        assert "Resume" in shown_buttons(view), "it has not ended"
        script[PID] = two()
        await frame(pilot)
        assert "is working" in board_words(board)[0] and "Manager tab" in board_words(board)[1]

    run(go)


@pytest.mark.parametrize("shown", [True, False], ids=["on the Board tab", "on the Manager tab"])
def test_the_board_of_one_that_has_ended_goes_on_saying_what_needs_the_person(
    script: Rows,  # noqa: F811
    ends: list[bool],
    shown: bool,
) -> None:
    """Its agents run on: what one asks shows there, and goes with it. ``shown``: what the
    person looks at meanwhile; they come to the Board tab in the end."""
    routes = [row for row in two() if row.agent.manager == "api"]
    waits = owned("coder-pages", "coder", "docs", "attention", minute=3)
    tester = owned("tester-links", "tester", "docs", minute=4)

    async def go(pilot: Pilot[None]) -> None:
        await open_manager(pilot, "docs")
        board = await show_board(pilot)
        view = fleet_app(pilot).current_view()
        assert isinstance(view, ManagerView)

        async def says(rows: list[FleetAgentStatus]) -> str:
            script[PID] = rows
            if not shown:
                view.show_tab("session")
            await frame(pilot)
            if not shown:
                view.show_tab("board")
                await settle(fleet_app(pilot))
                await pilot.pause()
            return board_words(board)[0]

        assert "coder-pages" not in await says(two())
        ends.append(True)
        assert "coder-pages" not in await says(ended_as("stopped"))
        assert "coder-pages" in await says([*routes, waits, tester])
        assert "gone, 2 agents run on" in whose_line(view)
        assert "coder-pages" not in await says([*routes, tester]), "stopped as it waited"
        assert "gone, 1 agent runs on" in whose_line(view)
        assert await says(routes) == "nothing needs you"
        assert "not running" in whose_line(view)

    run(go)


def looks(view: ManagerView) -> tuple[object, ...]:
    """All that a frame can change of a manager's view, as the person sees it."""
    board = view.query_one(BoardPanel)
    return (
        shown_buttons(view),
        view.tab,
        view.pane.placeholder,
        view.pane.pane_id,
        info_of(view),
        whose_line(view),
        board_words(board),
        [row.agent.label for row in board.agents or []],
    )


@pytest.mark.parametrize("tab", ["session", "board"])
@pytest.mark.parametrize("how", ["runs", "crashed", "stopped", "closed"])
def test_a_frame_that_could_not_be_read_changes_nothing_on_an_open_view(
    script: Rows,  # noqa: F811
    ends: list[bool],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    tab: str,
) -> None:
    """``closed``: stopped with nothing open, so its board is closed, and api is the only one."""

    async def go(pilot: Pilot[None]) -> None:
        await open_manager(pilot, "docs")
        await show_board(pilot)
        app = fleet_app(pilot)
        view = app.current_view()
        assert isinstance(view, ManagerView)
        view.show_tab(tab)
        if how != "runs":
            ends.append(True)
            script[PID] = ended_as(how)
        if how == "closed":
            script[PID] = [row for row in two() if row.agent.manager == "api"]
            with store_session() as store:
                store.close_manager_board(PID, "docs", datetime.now(tz=UTC))
        await frame(pilot)
        before = looks(view)
        rows = script[PID]
        with monkeypatch.context() as patched:
            unread(patched)
            for _ in range(2):
                await frame(pilot)
                assert app.snapshot is not None and PID in app.snapshot.notices
                assert looks(view) == before
        list_agents_as(monkeypatch, lambda project, **_kw: list(script.get(project.id, [])))
        await frame(pilot)
        assert app.snapshot is not None and PID not in app.snapshot.notices
        assert looks(view) == before, "nor does the one after it"
        assert shown_buttons(view)[:2] == ["Manager", "Board"]
        # And it is fed again: docs is started elsewhere.
        ends.clear()
        new = two()[0]
        new = new.model_copy(update={"agent": new.agent.model_copy(update={"id": "agt_new"})})
        script[PID] = [new, *(row for row in rows if row.agent.label != "docs")]
        await frame(pilot)
        assert "docs runs again" in view.pane.placeholder

    run(go)


@pytest.mark.parametrize("asks", ["pause", "stop"])
def test_what_a_question_says_of_its_agents_stands_where_they_could_not_be_read(
    monkeypatch: pytest.MonkeyPatch, asks: str
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        monkeypatch.setattr(fleet_service, "leaves_agents", lambda *_a, **_kw: None)
        unread(monkeypatch)
        await frame(pilot)
        assert await pilot.click(f"#agent-{asks}")
        await until(pilot, lambda: len(app.screen_stack) > 1)
        await pilot.pause()
        asked = " ".join(str(line.render()) for line in app.screen.query(Static))
        assert "its 2 agents keep running" in " ".join(asked.split())

    run(go)


def test_a_gone_ones_board_keeps_its_stop_through_a_frame_that_could_not_be_read(
    script: Rows,  # noqa: F811
    ends: list[bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ends.append(True)
    script[PID] = ended_as("stopped")

    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        page = app.current_view()
        assert page is not None
        page.query_one("#tasks").focus()
        line = manager_lines(app)["docs"]
        await pilot.press("m")
        screen = await stopped_board(pilot, "docs")

        def there() -> tuple[object, ...]:
            head = str(screen.query_one("#stopped-whose", Static).render())
            buttons = [b.id for b in screen.query("#stopped-head Button") if b.display]
            return head, buttons, screen.query_one(Vertical).border_subtitle

        before = there()
        assert "gone, 2 agents run on" in str(before[0]) and "stopped-stop" in str(before[1])
        unread(monkeypatch)
        await frame(pilot)
        assert app.snapshot is not None and PID in app.snapshot.notices
        assert there() == before
        await pilot.press("escape")
        await pilot.pause()
        assert manager_lines(app)["docs"] == line
        app.post_message(ManagerBoardWanted(PID, "docs"))
        screen = await stopped_board(pilot, "docs")
        assert there() == before, "one opened by now too"
        await pilot.press("x")
        await until(pilot, lambda: isinstance(app.screen, StopManagerScreen))

    run(go)


def test_the_open_view_of_one_stopped_as_it_wrapped_up_does_not_say_that_it_has(
    script: Rows,  # noqa: F811
    ends: list[bool],
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        await open_manager(pilot, "docs")
        await show_board(pilot)
        view = fleet_app(pilot).current_view()
        assert isinstance(view, ManagerView) and "wrapping up" in info_of(view)
        ends.append(True)
        script[PID] = [row for row in two() if row.agent.manager == "api"]
        await frame(pilot)
        assert view.pane.placeholder.startswith("docs is not running. Start again brings it back")
        assert "not running" in whose_line(view)

    run(go, seats=[ManagerSeat("docs", "docs", "the guides", wrapping_up=True), API])


@pytest.mark.parametrize("to", ["the pane", "nothing"])
def test_a_paste_in_the_moment_a_pane_is_hidden_goes_to_no_agent(
    monkeypatch: pytest.MonkeyPatch, to: str
) -> None:
    """The last frame drew it, so ``is_on_screen`` still says that it is there."""
    pasted: list[str] = []
    monkeypatch.setattr(TerminalPane, "paste_text", lambda _pane, text: pasted.append(text))

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        view = app.current_view()
        assert isinstance(view, ManagerView)
        app.on_paste(events.Paste("for docs"))
        assert pasted == ["for docs"], "to the one pane on the screen"
        pasted.clear()
        app.set_focus(view.pane if to == "the pane" else app.sidebar)
        await pilot.pause()
        kept = app.screen.focused
        view.show_tab("board")
        assert view.pane.is_on_screen and view.pane.hidden_away
        event = events.Paste("the owner's words")
        if to == "the pane":
            view.pane.on_paste(event)
        app.on_paste(event)
        assert pasted == [] and app.screen.focused is kept
        await settle(app)
        await pilot.pause()
        assert "nothing to paste into" in " ".join(said(app))

    run(go)


@pytest.mark.parametrize(
    ("state", "words"),
    [
        ("paused", "docs is paused."),
        ("exited", "docs has exited."),
        ("working", "docs runs again."),
    ],
)
def test_one_that_is_in_another_row_by_now_is_said_to_be_as_that_row_is(
    script: Rows,  # noqa: F811
    ends: list[bool],
    state: str,
    words: str,
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        await open_manager(pilot, "docs")
        await show_board(pilot)
        view = fleet_app(pilot).current_view()
        assert isinstance(view, ManagerView)
        ends.append(True)
        script[PID] = ended_as("stopped")
        await frame(pilot)
        ends.clear()
        new = owned("docs", "manager", "docs", state, minute=9)
        new = new.model_copy(update={"agent": new.agent.model_copy(update={"id": "agt_new"})})
        script[PID] = [new, *two()[1:]]
        await frame(pilot)
        assert view.pane.placeholder == f"{words} Its row in the sidebar opens it."
        assert words.removeprefix("docs ").rstrip(".") in whose_line(view)
        assert shown_buttons(view) == ["Manager", "Board"]
        # That row goes too: till it is known to have ended, and not to be restarted, no word.
        script[PID] = two()[1:]
        await frame(pilot)
        assert view.pane.placeholder.startswith(words)
        ends.append(True)
        await frame(pilot)
        assert view.pane.placeholder.startswith("docs is not running; 2 of its agents run on.")
        assert shown_buttons(view) == ["Manager", "Board", "Start again"]

    run(go)


def test_an_only_managers_view_that_has_ended_is_as_any_agents(
    script: Rows,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No store read for it, and nothing in it changes: as before there were several."""
    script[PID] = alone()
    in_store(alone())
    asked: list[str] = []
    monkeypatch.setattr(managers, "gone_row", lambda _project, name: asked.append(name))

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        view = app.current_view()
        assert view is not None
        before = shown_buttons(view), info_of(view)  # type: ignore[arg-type]
        script[PID] = alone()[1:]
        await frame(pilot)
        assert (shown_buttons(view), info_of(view)) == before  # type: ignore[arg-type]
        assert asked == []

    run(go, seats=())


# --- the questions and the needs of one of several --------------------------------------------


@pytest.mark.parametrize(
    ("agents", "says"),
    [
        (2, "This is one of the project's managers; its 2 agents keep running."),
        (1, "This is one of the project's managers; its agent keeps running."),
        (0, "This is one of the project's managers. It has no agent running."),
    ],
)
@pytest.mark.parametrize("by", ["view", "menu"])
def test_pause_and_stop_say_of_one_of_several_what_is_so(
    script: Rows,  # noqa: F811
    agents: int,
    says: str,
    by: str,
) -> None:
    own = [owned(f"coder-{n}", "coder", "docs", minute=n + 3) for n in range(agents)]
    script[PID] = [*two()[:2], *own]
    in_store(script[PID])

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs" if by == "view" else "api")
        docs = script[PID][0]
        app._agent_action(docs, "pause")
        await until(pilot, lambda: len(app.screen_stack) == 2)
        words = " ".join(str(part.render()) for part in app.screen.query(Static))
        assert says in words and "the project's manager;" not in words
        await pilot.press("escape")
        await until(pilot, lambda: len(app.screen_stack) == 1)
        if agents:
            return
        app.post_message(StopAgent(PID, docs.agent.id))
        await until(pilot, lambda: isinstance(app.screen, StopAgentScreen))
        words = " ".join(str(part.render()) for part in app.screen.query(Static))
        assert says in words and "keep running" not in words

    run(go)


def test_a_manager_that_is_down_is_named_where_there_are_several(
    script: Rows,  # noqa: F811
) -> None:
    def crashed(row: FleetAgentStatus) -> FleetAgentStatus:
        ended = row.agent.model_copy(update={"exit_status": 1, "ended_at": datetime.now(tz=UTC)})
        return row.model_copy(update={"agent": ended, "state": "exited"})

    lane_of: dict[str, list[str]] = {}

    async def go(pilot: Pilot[None]) -> None:
        for which in ("docs", "docs and api"):
            script[PID] = [
                crashed(row) if row.agent.label in which.split(" and ") else row
                for row in two()[:2]
            ]
            app = await frame(pilot)
            page = app.current_view()
            assert page is not None
            lane = page.query_one("#needs-you-lane")
            texts = [str(part.render()) for part in lane.query(Static) if part.display]
            lane_of[which] = [text for text in texts if "down" in text]

    run(go)
    assert ["docs is down" in text for text in lane_of["docs"]] == [True]
    assert [text.split("✗ ")[1] for text in lane_of["docs and api"]] == [
        "docs is down: open it to restart it",
        "api is down: open it to restart it",
    ]


# --- splitting off from one that is not running -------------------------------------------------


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
def test_one_that_is_not_running_is_split_off_from_with_a_persons_brief_alone(
    script: Rows,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    size: tuple[int, int],
) -> None:
    script[PID] = [owned("docs", "manager", "docs", "exited", minute=0), *two()[1:]]
    in_store(script[PID])
    asked: list[tuple[str | None, str | None]] = []

    def add_manager(project: Any, name: str, work: str, **kw: Any) -> Any:
        asked.append((kw["split_from"], kw["brief"]))
        raise fleet_service.FleetError("not in a test")

    monkeypatch.setattr(fleet_service, "add_manager", add_manager)

    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        app.post_message(AddManager(PID))
        await until(pilot, lambda: isinstance(app.screen, AddManagerScreen))
        screen = app.screen
        await fill(pilot, "the shop's pages", "pages")
        screen.query_one("#add-split", RadioButton).value = True
        await pilot.pause()
        source = screen.query_one("#add-manager-from", Select)
        note = screen.query_one("#add-manager-note", Static)
        brief = screen.query_one("#add-manager-brief", TextArea)
        assert source.value == "api", "it opens on one that runs"
        assert "api carries on with the rest" in str(note.render())
        source.value = "docs"
        await pilot.pause()
        assert str(note.render()).startswith(
            "docs is not running and cannot write a brief. The new manager gets yours"
        )
        assert "carries on" not in str(note.render()) and "writes it" not in str(brief.placeholder)
        assert screen.region.contains_region(note.region) and note.region.height > 0
        screen.query_one("#add-manager-submit", Button).press()
        await pilot.pause()
        status = str(screen.query_one("#add-manager-status", Static).render())
        assert status == (
            "docs is not running and cannot write a brief: write what pages needs to know."
        )
        assert asked == [] and screen.focused is brief
        brief.insert("the shop has two pages")
        screen.query_one("#add-manager-submit", Button).press()
        await until(pilot, lambda: bool(asked))
        assert asked == [("docs", "the shop has two pages")]

    run(go, size=size)


def test_one_that_went_down_while_the_dialog_was_open_is_not_asked_for_a_brief(
    script: Rows,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script[PID] = two()
    in_store(two())
    asked: list[str] = []
    monkeypatch.setattr(fleet_service, "add_manager", lambda *_a, **_kw: asked.append("add"))

    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        app.post_message(AddManager(PID))
        await until(pilot, lambda: isinstance(app.screen, AddManagerScreen))
        screen = app.screen
        await fill(pilot, "the shop's pages", "pages")
        screen.query_one("#add-split", RadioButton).value = True
        screen.query_one("#add-manager-from", Select).value = "docs"
        await pilot.pause()
        script[PID] = [owned("docs", "manager", "docs", "exited", minute=0), *two()[1:]]
        await frame(pilot)
        screen.query_one("#add-manager-submit", Button).press()
        status = screen.query_one("#add-manager-status", Static)
        await until(pilot, lambda: "cannot write a brief" in str(status.render()))
        assert asked == [] and app.screen is screen

    run(go)


# --- where things stand in a line ---------------------------------------------------------------


@pytest.mark.parametrize("size", [(140, 40), (80, 24), (100, 30)])
def test_folding_a_manager_leaves_its_state_where_it_was(size: tuple[int, int]) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)

        def states() -> dict[str, int]:
            found = {}
            for name in ("docs", "api"):
                line = "".join(part.text for part in row_of(app, name).render_line(0))
                found[name] = next(at for at, mark in enumerate(line) if mark in "▶◦●")
            return found

        before = states()
        app.sidebar.query_one(ProjectCard).toggle_seat("docs")
        await settle(app)
        line = "".join(part.text for part in row_of(app, "docs").render_line(0))
        assert " · 2" in line and states() == before
        assert before["docs"] == before["api"]

    run(go, size=size)


def test_a_long_name_leaves_every_line_its_count_of_agents_at_80_columns(
    script: Rows,  # noqa: F811
) -> None:
    long = "the-shop-and-all-its-pages"[:24]
    script[PID] = [
        *two(),
        owned(long, "manager", long, minute=6),
        owned("coder-shop", "coder", long, minute=7),
    ]
    in_store(script[PID])

    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        page = app.current_view()
        assert isinstance(page, ProjectView)
        block = page.query_one("#sessions", Static)
        lines = ["".join(p.text for p in block.render_line(y)) for y in range(block.size.height)]
        counts = {line.split()[1]: line for line in lines if "agent" in line}
        assert len(counts) == 3, lines
        assert "2 agents" in counts["docs"] and "1 agent" in counts["api"]
        ((name, line),) = [(n, li) for n, li in counts.items() if n not in ("docs", "api")]
        assert "1 agent" in line and "…" in name
        assert name.startswith("the-sh") and name.endswith(long[-3:])

    run(go, seats=(*SEATS, ManagerSeat(long, long)), size=(80, 24))


# --- one that has ended with none of its agents running is taken off the list -----------------


@pytest.fixture
def stops(monkeypatch: pytest.MonkeyPatch, script: Rows) -> list[tuple[str, Any]]:  # noqa: F811
    """The stops asked for; each takes the row off the list, as the service does."""
    asked: list[tuple[str, Any]] = []

    def stop(project: Any, label: str, **kw: Any) -> fleet_service.StopReceipt:
        asked.append((label, kw.get("agent_id")))
        row = next(row for row in script[PID] if row.agent.label == label)
        script[PID] = [each for each in script[PID] if each is not row]
        return fleet_service.StopReceipt(row.agent, [], marked_only=True)

    monkeypatch.setattr(fleet_service, "stop", stop)
    monkeypatch.setattr(managers, "has_gone", lambda _p, name: name == "docs")
    return asked


def buttons_of(view: AgentView) -> list[str]:
    return [str(b.label) for b in view.query("#agent-bar Button").results(Button) if b.display]


@pytest.mark.parametrize("size", [(160, 48), (80, 24)])
@pytest.mark.parametrize("by", ["mouse", "keyboard"])
@pytest.mark.parametrize("how", ["not restarted", "crashed"])
def test_one_that_ended_with_no_agent_left_is_removed_from_its_line(
    script: Rows,  # noqa: F811
    stops: list[tuple[str, Any]],
    how: str,
    by: str,
    size: tuple[int, int],
) -> None:
    row = ended_row(how)
    script[PID] = [row, *(each for each in two() if each.agent.manager == "api")]
    in_store(script[PID])

    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        y, line = manager_lines(app)["docs"]
        how_it_is = "not running" if size[0] > 80 else "ended"
        assert f"◌ {how_it_is}  s Start  x Remove  m Board" in line and "Stop now" not in line
        page = app.current_view()
        assert page is not None
        if by == "mouse":
            await pilot.click("#sessions", offset=(line.index("Remove") + 2, y + 1))
        else:
            page.query_one("#tasks").focus()
            await pilot.press("x")
        await until(pilot, lambda: isinstance(app.screen, StopAgentScreen))
        await pilot.pause()
        asks = str(app.screen.query_one("#stop-question", Static).render())
        assert "Remove docs from the list?" in asks
        kept = "its last screen was kept" in asks
        assert kept is (how == "crashed"), "one that did not start again left none"
        assert ("could not be started again" in asks) is (how == "not restarted")
        assert stops == [], "it asks first"
        confirm = app.screen.query_one("#stop-confirm", Button)
        assert str(confirm.label) == "Remove", "the word that opened it"
        assert "Remove takes it off the list" in asks and "Stop" not in asks
        await pilot.click("#stop-confirm")
        await until(pilot, lambda: bool(stops) and not isinstance(app.screen, StopAgentScreen))
        assert stops == [("docs", row.agent.id)]
        await frame(pilot)
        assert "x Remove" not in manager_lines(app)["docs"][1], "it is off the list"
        assert "s Start again  m Board" in manager_lines(app)["docs"][1]

    run(go, size=size)


def _entries(app: FleetApp) -> list[str]:
    menu = app.screen
    assert isinstance(menu, AgentMenu), type(menu).__name__
    options = menu.query_one(OptionList)
    return [str(options.get_option_at_index(i).prompt) for i in range(options.option_count)]


async def _row_menu(pilot: Pilot[None], label: str) -> list[str]:
    """The entries of the menu on ``label``'s row, opened by the right button."""
    app = fleet_app(pilot)
    await pilot.click(row_of(app, label), button=3)
    await until(pilot, lambda: isinstance(app.screen, AgentMenu))
    await settle(app)
    return _entries(app)


@pytest.mark.parametrize("how", ["not restarted", "crashed"])
@pytest.mark.parametrize("size", [(160, 48), (80, 24)])
def test_the_menu_of_its_row_says_remove_as_the_question_it_opens_does(
    script: Rows,  # noqa: F811
    stops: list[tuple[str, Any]],
    how: str,
    size: tuple[int, int],
) -> None:
    row = ended_row(how)
    script[PID] = [row, *(each for each in two() if each.agent.manager == "api")]
    in_store(script[PID])

    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        entries = await _row_menu(pilot, "docs")
        assert "■ Remove" in entries and not any("Stop" in entry for entry in entries), entries
        options = app.screen.query_one(OptionList)
        options.highlighted = entries.index("■ Remove")
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, StopAgentScreen))
        await pilot.pause()
        assert str(app.screen.query_one("#stop-confirm", Button).label) == "Remove"
        assert stops == [], "it asks first"
        await pilot.click("#stop-confirm")
        await until(pilot, lambda: bool(stops) and not isinstance(app.screen, StopAgentScreen))
        assert stops == [("docs", row.agent.id)]

    run(go, size=size)


def test_the_menu_says_stop_wherever_something_is_left_to_stop(
    script: Rows,  # noqa: F811
) -> None:
    """One that has ended while an agent of its runs is asked about as *Stop now*; one that
    runs, one that is paused and an agent that has exited are stopped as ever."""
    seen: dict[str, list[str]] = {}

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        others = [each for each in two() if each.agent.label not in ("docs", "coder-routes")]
        exited = owned("coder-routes", "coder", "api", "exited", minute=2)
        for name, row in (
            ("ended, an agent runs on", ended_row("crashed")),
            ("running", two()[0]),
            ("paused", owned("docs", "manager", "docs", "paused")),
        ):
            script[PID] = [row, exited, *others]
            in_store(script[PID])
            await frame(pilot)
            seen[name] = await _row_menu(pilot, "docs")
            await pilot.press("escape")
            await settle(app)
        seen["an exited agent"] = await _row_menu(pilot, "coder-routes")

    run(go)
    assert len(seen) == 4
    for name, entries in seen.items():
        assert "■ Stop" in entries and "■ Remove" not in entries, (name, entries)


def test_the_menu_of_a_manager_that_never_had_another_beside_it_says_stop_once_it_has_exited(
    script: Rows,  # noqa: F811
) -> None:
    script[PID] = [owned("manager", "manager", None, "exited")]
    seen: list[str] = []

    async def go(pilot: Pilot[None]) -> None:
        await frame(pilot)
        seen.extend(await _row_menu(pilot, "manager"))

    run(go, seats=())
    assert "■ Stop" in seen and "■ Remove" not in seen


@pytest.mark.parametrize("whose", ["an agent", "a manager that never had another beside it"])
def test_an_exited_row_that_is_no_manager_of_several_is_asked_about_as_ever(whose: str) -> None:
    label, role = ("coder-pages", "coder") if whose == "an agent" else ("manager", "manager")
    row = owned(label, role, "docs" if role == "coder" else None, "exited")
    seen: list[str] = []

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        project = in_store(two())
        app.push_screen(StopAgentScreen(project, row))
        await settle(app)
        seen.append(str(app.screen.query_one("#stop-confirm", Button).label))
        seen.append(str(app.screen.query_one("#stop-question", Static).render()))

    run(go)
    assert seen[0] == "Stop" and seen[1].endswith("Stop removes it from the list.")


@pytest.mark.parametrize("how", ["not restarted", "crashed"])
@pytest.mark.parametrize("left", [True, False], ids=["an agent runs on", "none does"])
def test_the_view_of_one_that_ended_has_remove_once_none_of_its_agents_runs(
    script: Rows,  # noqa: F811
    stops: list[tuple[str, Any]],
    how: str,
    left: bool,
) -> None:
    script[PID] = two()
    in_store(two())
    row = ended_row(how)

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        view = app.current_view()
        assert isinstance(view, ManagerView)
        assert "Stop" in buttons_of(view) and "Remove" not in buttons_of(view)
        others = [each for each in two()[1:] if left or each.agent.manager != "docs"]
        script[PID] = [row, *others]
        await frame(pilot)
        assert ("Remove" in buttons_of(view)) is not left and "Stop" not in buttons_of(view)
        if left:  # its agents end one by one, and nothing else of the view changes
            script[PID] = [row, *(each for each in others if each.agent.manager != "docs")]
            await frame(pilot)
            assert "Remove" in buttons_of(view)
        with store_session() as store:
            for each in two():
                if each.agent.manager != "api":  # nobody's are the first manager's there
                    store.end_fleet_agent(each.agent.id, exit_status=0, ended_by="stopped")
        await pilot.click("#agent-stop")
        await until(pilot, lambda: isinstance(app.screen, StopAgentScreen))
        await pilot.pause()
        await pilot.click("#stop-confirm")
        await until(pilot, lambda: bool(stops))
        assert stops == [("docs", row.agent.id)]
        script[PID] = two()
        await frame(pilot)
        again = await open_manager(pilot, "docs")
        assert isinstance(again.current_view(), ManagerView)
        assert "Stop" in buttons_of(again.current_view())  # type: ignore[arg-type]

    run(go)


# --- what it waits for before it quits, under needs you ----------------------------------------


def lane_of(app: FleetApp) -> str:
    return board_words(app.current_view().query_one(BoardPanel))[0]  # type: ignore[union-attr]


@pytest.mark.parametrize("size", [(160, 48), (80, 24)])
@pytest.mark.parametrize("by", ["mouse", "keyboard"])
def test_a_wrap_up_that_waits_for_its_person_is_under_needs_you_and_opens_from_there(
    script: Rows,  # noqa: F811
    by: str,
    size: tuple[int, int],
) -> None:
    quiet = [each.model_copy(update={"state": "working"}) for each in two()]
    asks = [
        row.model_copy(update={"wrapping": "your answer"}) if row.agent.label == "docs" else row
        for row in quiet
    ]
    script[PID] = quiet

    async def go(pilot: Pilot[None]) -> None:
        app = await frame(pilot)
        assert "nothing needs you" in lane_of(app)
        script[PID] = asks
        await frame(pilot)
        assert "● docs waits for your answer before it quits" in lane_of(app)
        settings_service.set_display_choice("bell", False)
        await frame(pilot)
        assert "waits for your answer" not in lane_of(app), "silence hides one that waits"
        settings_service.set_display_choice("bell", True)
        await frame(pilot)
        page = app.current_view()
        assert page is not None
        if by == "mouse":
            await pilot.click("#lane-0")
        else:
            page.query_one("#tasks").focus()
            await pilot.press("1")
        await until(pilot, lambda: isinstance(app.current_view(), ManagerView))
        view = app.current_view()
        assert isinstance(view, ManagerView) and view.status.agent.label == "docs"
        assert view.tab == "session", "where it is answered"

    run(go, size=size)


@pytest.mark.parametrize(
    ("room", "says"),
    [
        (47, "◌ not running  s Start again  x Remove  m Board"),
        (46, "◌ not running  s Start  x Remove  m Board"),
        (41, "◌ not running  s Start  x Remove  m Board"),
        (40, "◌ ended  s Start  x Remove  m Board"),
        (35, "◌ ended  s Start  x Remove  m Board"),
        (34, "◌  s Start  x Remove  m Board"),
        (9, "◌  s Start  x Remove  m Board"),
    ],
)
def test_that_it_is_not_running_is_worth_more_than_the_second_words(room: int, says: str) -> None:
    docs = ManagerSeat("docs", "docs", stopped=True, listed=True)
    state, offers = ended_words(docs, 0, room)
    keys = {TeamBlock.STARTS: "s", TeamBlock.STOPS: "x", TeamBlock.BOARDS: "m"}
    assert "  ".join([state, *(f"{keys[asks]} {words}" for asks, words in offers)]) == says
