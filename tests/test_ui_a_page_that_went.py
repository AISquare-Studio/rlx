"""What is asked of a page once it has gone, or while it goes (board task 205): nothing breaks.

A page asks for things to be done once the screen is drawn, and a dialog's answer comes when the
person gives it. The page may have gone by then, with a manager that wrapped up or an agent that
stopped, and rlx ended with ``NoMatches``: Textual's ``is_mounted`` stays true for good, and a
page on its way out loses its parts before it goes itself (``ticks.whole``).

No test here waits for the right moment. The screen is held as it draws, so what was asked of it
waits; a part that stays until it is let go holds a page half gone. The test lets each go.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from textual import events
from textual.geometry import Size
from textual.message import Message
from textual.pilot import Pilot
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import Button, Static

from aisquare.cli.ui.app import FleetApp, HelpScreen
from aisquare.cli.ui.board import BoardPanel
from aisquare.cli.ui.confirm_action import RESTART, ConfirmActionScreen
from aisquare.cli.ui.divider import Divider
from aisquare.cli.ui.manager_dialogs import ProjectBoardWanted
from aisquare.cli.ui.sidebar import AgentSelected, ProjectSelected
from aisquare.cli.ui.spawn import SpawnDialog
from aisquare.cli.ui.stopped_board import StoppedBoardScreen
from aisquare.cli.ui.ticks import whole
from aisquare.cli.ui.views.agent import AgentView, open_view
from aisquare.cli.ui.views.bossman import BossmanView
from aisquare.cli.ui.views.manager import BOARD, SESSION, BoardLine, ManagerView
from aisquare.cli.ui.views.project import ProjectView
from aisquare.models import FleetAgentStatus, ProjectInfo
from aisquare.services import fleet as fleet_service
from tests.test_ui_bossman import with_bossman
from tests.test_ui_managers import (  # noqa: F401 (fixtures)
    DOCS,
    PID,
    SEATS,
    in_store,
    open_manager,
    owned,
    run,
    shop,
    two,
)
from tests.test_ui_shell import (  # noqa: F401 (fixtures)
    fleet_app,
    no_real_tmux,
    refreshed,
    script,
    settle,
)
from tests.ui_workers import watch_until

Rows = dict[str, list[FleetAgentStatus]]
pytestmark = pytest.mark.usefixtures("shop")

HALF, GONE = "while it goes", "once it has gone"
BOXES = "#agent-bar, BoardLine, BoardPanel, ManagerTab"
PARTS = "InfoLine, TerminalPane, #board-whose, #feed, #tasks"


@pytest.fixture
def errors(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What would have ended rlx, in its own words."""
    raised: list[str] = []
    monkeypatch.setattr(FleetApp, "_handle_exception", lambda _app, exc: raised.append(repr(exc)))
    return raised


class Stays(Static):
    """A part that goes only once it is let go: what it is in waits, its other parts gone."""

    def __init__(self) -> None:
        super().__init__("")
        self.let_go = asyncio.Event()

    async def on_unmount(self) -> None:
        await self.let_go.wait()


async def held(app: FleetApp) -> asyncio.Event:
    """The screen, held as it draws until the event is set: what is asked of it waits."""
    begun, drawn = asyncio.Event(), asyncio.Event()

    async def draw() -> None:
        begun.set()
        await drawn.wait()

    app.screen.call_after_refresh(draw)
    await begun.wait()
    return drawn


def waiting(app: FleetApp) -> int:
    """How many things wait for the screen to be drawn."""
    return len(app.screen._callbacks)


async def taken_away(page: Widget, how: str) -> Callable[[], Awaitable[None]]:
    """``page`` gone, or half gone: its boxes there yet, each without its own parts. What comes
    back lets the rest of it go."""
    kept: list[Stays] = []
    if how == HALF:
        for box in [page, *page.query(BOXES)]:
            kept.append(Stays())
            await box.mount(kept[-1])
    parts = list(page.query(PARTS))
    going = page.remove()
    if how == GONE:
        await going
    else:
        await watch_until(lambda: not any(part.is_attached for part in parts))
    assert parts and page.is_attached is (how == HALF) and not whole(page), "the premise"

    async def rest() -> None:
        for part in kept:
            part.let_go.set()
        await going

    return rest


async def its_page(pilot: Pilot[None], tab: str = SESSION) -> tuple[FleetApp, ManagerView]:
    """A manager's page with ``tab`` in front, its board built."""
    app = await open_manager(pilot, "docs")
    page = app.current_view()
    assert isinstance(page, ManagerView)
    for each in (BOARD, tab):
        page.show_tab(each)
        await settle(app)
    return app, page


def larger(widget: Widget) -> None:
    widget.post_message(events.Resize(Size(120, 36), Size(120, 36)))


# --- once the screen is drawn ----------------------------------------------------------------


@pytest.mark.parametrize("how", [HALF, GONE])
@pytest.mark.parametrize("asked", ["bar", "board", "tab", "row"])
def test_what_a_managers_page_wanted_once_drawn_comes_after_the_page_went(
    errors: list[str], asked: str, how: str
) -> None:
    """The window made larger as a manager that has wrapped up goes: its bar is measured and its
    board's lines are counted once the screen is drawn. Its Board tab picked, or its row in the
    sidebar: it gets the keyboard then."""
    asks: list[int] = []

    async def go(pilot: Pilot[None]) -> None:
        app, page = await its_page(pilot, BOARD if asked == "board" else SESSION)
        board = page.query_one(BoardPanel)
        board.unseen = 2
        drawn = await held(app)
        before = waiting(app)
        if asked == "bar":
            larger(page)
        elif asked == "board":
            larger(board)
        elif asked == "tab":
            page.show_tab(BOARD, goes_in=True)
        else:
            app._focus_pane(page.id or "")
        await watch_until(lambda: waiting(app) > before)
        asks.append(waiting(app) - before)
        rest = await taken_away(page, how)
        drawn.set()
        await watch_until(lambda: not waiting(app))
        await rest()
        await settle(app)

    run(go)
    assert asks[0] >= 1, "the premise: it waited for the screen"
    assert errors == []


@pytest.mark.parametrize("how", [HALF, GONE])
def test_the_board_the_managers_share_is_asked_for_and_the_projects_page_goes(
    errors: list[str], how: str
) -> None:
    """*Project board* in a manager's own board gives the keyboard to the shared one once that is
    drawn; and its team block is fitted again then. The project was removed meanwhile."""
    asks: list[int] = []

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        app.post_message(ProjectSelected(PID))
        await settle(app)
        page = app.current_view()
        assert isinstance(page, ProjectView)
        drawn = await held(app)
        before = waiting(app)
        await app.on_project_board_wanted(ProjectBoardWanted(PID))
        larger(page.query_one(BoardPanel))
        await watch_until(lambda: waiting(app) > before + 1)
        asks.append(waiting(app) - before)
        rest = await taken_away(page, how)
        drawn.set()
        await watch_until(lambda: not waiting(app))
        await rest()
        await settle(app)

    run(go)
    assert asks[0] >= 2, "the premise: both waited for the screen"
    assert errors == []


@pytest.mark.parametrize("how", [HALF, GONE])
@pytest.mark.parametrize("dialog", [HelpScreen, SpawnDialog])
def test_a_dialog_closed_before_it_was_drawn_leaves_nothing_to_be_done(
    monkeypatch: pytest.MonkeyPatch, errors: list[str], dialog: type[Screen[Any]], how: str
) -> None:
    """Help opened over a board goes to the board's keys once it is drawn; the Spawn dialog greys
    its *manager* then, where one runs. Closed at once, what they asked for is left to the screen
    under them."""
    asks: list[int] = []

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        reads_on = asyncio.Event()

        async def slowly(_dialog: Widget, _message: Message) -> None:
            await reads_on.wait()

        # Textual's own handler, which hands the request to the screen in front, runs after it.
        monkeypatch.setattr(dialog, "_on_invoke_later", slowly, raising=False)
        monkeypatch.setattr(FleetApp, "_focus_on_the_board", lambda _app: True)
        drawn = await held(app)
        under, before = app.screen, waiting(app)
        if dialog is HelpScreen:
            app.action_help()
        else:
            app.push_screen(SpawnDialog(in_store(two()), accounts=None))
        await watch_until(lambda: isinstance(app.screen, dialog) and app.screen.is_mounted)
        opened = app.screen
        kept = Stays()
        if how == HALF:
            await opened.mount(kept)
        parts = [part for part in opened.children if part is not kept]
        app.pop_screen()
        assert app.screen is under
        reads_on.set()
        await watch_until(lambda: not any(part.is_attached for part in parts))
        if how == GONE:
            await watch_until(lambda: not opened.is_attached)
        asks.append(waiting(app) - before)
        assert parts and opened.is_attached is (how == HALF) and not whole(opened), "the premise"
        drawn.set()
        await watch_until(lambda: not waiting(app))
        kept.let_go.set()
        await settle(app)

    run(go)
    assert asks[0] >= 1, "the premise: it was left to the screen under it"
    assert errors == []


# --- a call that comes late ------------------------------------------------------------------


@pytest.mark.parametrize("how", [HALF, GONE])
def test_a_page_that_went_takes_whatever_is_handed_to_it(errors: list[str], how: str) -> None:
    """Every way the shell, a frame or the screen reaches a page, its board, or the Manager tab:
    none of them looks for what is no longer there."""
    raised: list[str] = []
    calls: list[tuple[str, Callable[[], object]]] = []

    async def go(pilot: Pilot[None]) -> None:
        app, page = await its_page(pilot, BOARD)
        board, line = page.query_one(BoardPanel), page.query_one(BoardLine)
        divider = board.query_one("#detail-divider", Divider)
        app.post_message(ProjectSelected(PID))
        await settle(app)
        project = app.current_view()
        assert isinstance(project, ProjectView)
        tab = project.manager_tab
        tab.status, tab._left = page.status, [page]
        shut = StoppedBoardScreen(project.project, "docs", SEATS, two())
        ended = page.status.model_copy(update={"state": "exited"})
        rests = [await taken_away(each, how) for each in (page, project)]
        board.unseen = 2
        calls.extend(
            [
                ("a frame", lambda: page.refresh_status(ended)),
                ("its agents", lambda: page.show_agents(two())),
                ("its row gone", lambda: page.show_over(DOCS, 0, wrapped=True, now=None)),
                ("alone again", lambda: page.show_seat(None, several=False)),
                ("use", lambda: page.show_usage({("claude", 1): 3.0})),
                ("names", lambda: page.show_named(not page.named)),
                ("silence", page.show_silence),
                ("its bar", page._fit_actions),
                ("its info line", page._paint_info),
                ("its keyboard", lambda: page._go_in(app.focused)),
                ("its keyboard, from its row", lambda: app._focus_unless_typing(page)),
                ("the board's day", board._date_the_top),
                ("the board's new lines", board._recount_unseen),
                ("the board's team", board._refit_team),
                ("the board's agents", lambda: board.show_agents(two())),
                ("the board's silence", board.show_silence),
                ("the board's keyboard", lambda: app._focus_board(board)),
                ("the board's sizes", lambda: divider._restore(9)),
                ("a stopped manager's board", lambda: shut._take_keys(board)),
                ("whose board", lambda: line.show(DOCS, "stopped")),
                ("the Manager tab's use", lambda: tab.show_usage({("claude", 1): 3.0})),
                ("the Manager tab's silence", tab.show_silence),
                ("the Manager tab's last view", tab._remove_left),
            ]
        )
        for name, call in calls:
            try:
                call()
            except Exception as exc:
                raised.append(f"{name}: {exc!r}")
        for rest in reversed(rests):
            await rest()
        await settle(app)

    run(go)
    assert len(calls) == 23 and raised == []
    assert errors == []


@pytest.mark.parametrize("how", [HALF, GONE])
def test_bossmans_page_and_tab_that_went_take_whatever_is_handed_to_them(
    errors: list[str],
    how: str,
    script: Rows,  # noqa: F811
) -> None:
    """As a manager's do: its row leaves the list with its window, and its page may go then."""
    script[PID] = with_bossman()
    raised: list[str] = []
    calls: list[tuple[str, Callable[[], object]]] = []

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        app.post_message(AgentSelected(PID, script[PID][-1].agent.id))
        await settle(app)
        page = app.current_view()
        assert isinstance(page, BossmanView)
        app.post_message(ProjectSelected(PID))
        await settle(app)
        project = app.current_view()
        assert isinstance(project, ProjectView) and project.bossman_tab is not None
        tab = project.bossman_tab
        ended = page.status.model_copy(update={"state": "exited"})
        rests = [await taken_away(each, how) for each in (page, project)]
        calls.extend(
            [
                ("its row gone", lambda: page.show_left("stopped")),
                ("back", lambda: page.show_left("back")),
                ("a frame", lambda: page.refresh_status(ended)),
                ("its bar", page._fit_actions),
                ("its tab's use", lambda: tab.show_usage({("claude", 1): 3.0})),
                ("its tab's silence", tab.show_silence),
            ]
        )
        for name, call in calls:
            try:
                call()
            except Exception as exc:
                raised.append(f"{name}: {exc!r}")
        for rest in reversed(rests):
            await rest()
        await settle(app)

    run(go)
    assert len(calls) == 6 and raised == []
    assert errors == []


# --- a question answered late ----------------------------------------------------------------


@pytest.mark.parametrize("project_too", [False, True], ids=["it stopped", "its project went"])
def test_a_restart_confirmed_after_its_agent_stopped_off_screen_runs_all_the_same(
    script: Rows,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    errors: list[str],
    project_too: bool,
) -> None:
    """Restart picked in an agent's menu, its page open but another in front. While the question
    is up the agent stops, which takes its page away at the next frames: the page stays for the
    answer, and the restart runs. With its project removed the page goes at once, and so there is
    nothing left to restart."""
    restarted: list[str] = []
    row = owned("coder-pages", "coder", "docs", minute=3)

    def restart(_project: ProjectInfo, label: str, **_: Any) -> fleet_service.RestartReceipt:
        restarted.append(label)
        return fleet_service.RestartReceipt(
            replaced=row.agent,
            started=row.agent,
            resumed=True,
            was_running=False,
            tmux_session="asq-shop",
        )

    monkeypatch.setattr(fleet_service, "restart", restart)
    seen: list[object] = []

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "coder-pages")
        app.post_message(ProjectSelected(PID))
        await settle(app)
        app._agent_action(row, RESTART)
        await watch_until(lambda: isinstance(app.screen, ConfirmActionScreen))
        page = open_view(app.content, row.agent.id)
        assert isinstance(page, AgentView) and page is not app.current_view()
        script[PID] = [
            each.model_copy(update={"state": "exited"}) if each.agent.id == row.agent.id else each
            for each in two()
        ]
        for _frame in range(3):
            await refreshed(app)
            await settle(app)
        seen.append(page.is_attached)
        if project_too:
            await app._remove_views([page])
        app.screen.query_one("#restart-confirm", Button).press()
        await watch_until(lambda: not isinstance(app.screen, ConfirmActionScreen))
        await settle(app)

    run(go)
    assert seen == [True], "a page stays while its question is up"
    assert restarted == ([] if project_too else ["coder-pages"])
    assert errors == []
