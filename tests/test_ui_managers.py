"""Several managers in one project, as the app draws them (board task 205): the sidebar's groups
and their line, one manager's view and board, the shared board, and the Add and Stop dialogs.

A project with one manager must look and work as it always did, so most of these have a twin that
says nothing changed there.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Button, DataTable, Input, RadioButton, Select, Static, TextArea

from aisquare.cli import watch as watch_mod
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.board import BoardPanel
from aisquare.cli.ui.busy_hold import BusyHoldScreen
from aisquare.cli.ui.manager_dialogs import (
    ADD_VIA,
    AddManager,
    AddManagerScreen,
    CarryOn,
    NewManager,
    StopManagerScreen,
    suggested_name,
)
from aisquare.cli.ui.managers import (
    PROJECT_BOARD,
    RAIL_CELLS,
    ManagerSeat,
    agents_of,
    arranged,
    seats_of,
)
from aisquare.cli.ui.sidebar import (
    AgentRow,
    AgentSelected,
    ProjectCard,
    ProjectSelected,
    SpawnAgent,
    StopAgent,
)
from aisquare.cli.ui.spawn import SpawnDialog
from aisquare.cli.ui.stop import StopAgentScreen
from aisquare.cli.ui.views.agent import AgentView, info_line
from aisquare.cli.ui.views.manager import ManagerView, ViewTabs
from aisquare.cli.ui.views.project import ProjectView
from aisquare.cli.ui.wrapped import ConversationScreen, WrappedLine
from aisquare.core.store import store_session
from aisquare.models import (
    FleetAgent,
    FleetAgentStatus,
    ManagerBoard,
    ProjectInfo,
    TaskStatus,
    TeamTask,
)
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services import wrap_up as wrap_up_service
from aisquare.services.conversation import Conversation
from aisquare.services.transcript import Page
from tests.test_ui_shell import (  # noqa: F401 (fixtures)
    drive,
    fleet_app,
    no_real_tmux,
    script,
    seed,
    settle,
    status,
)

DOCS = ManagerSeat("docs", "docs", "the guides")
API = ManagerSeat("api", "api", "the public API")
SEATS = (DOCS, API)
PID = "prj_shop"


def owned(
    label: str, role: str, manager: str | None, state: str = "working", minute: int = 0
) -> Any:
    row = status(PID, label, role, state, minute=minute)
    return row.model_copy(update={"agent": row.agent.model_copy(update={"manager": manager})})


def two() -> list[FleetAgentStatus]:
    """Two managers, listed as the fleet lists them: by when they started, mixed."""
    return [
        owned("docs", "manager", "docs", minute=0),
        owned("api", "manager", "api", minute=1),
        owned("coder-routes", "coder", "api", "attention", minute=2),
        owned("coder-pages", "coder", "docs", minute=3),
        owned("tester-links", "tester", "docs", minute=4),
        owned("stray", "coder", None, minute=5),
    ]


def shown(app: FleetApp) -> list[str]:
    return [row.status.agent.label for row in app.sidebar.query(AgentRow) if row.display]


def row_of(app: FleetApp, label: str) -> AgentRow:
    return next(row for row in app.sidebar.query(AgentRow) if row.status.agent.label == label)


def text_of(row: AgentRow) -> str:
    return "".join(segment.text for segment in row.render_line(0))


async def open_manager(pilot: Pilot[None], label: str) -> FleetApp:
    app = fleet_app(pilot)
    app.post_message(AgentSelected(PID, row_of(app, label).status.agent.id))
    await settle(app)
    await pilot.pause()
    return app


@pytest.fixture
def shop(tmp_path: Path, script: dict[str, list[FleetAgentStatus]]) -> None:  # noqa: F811
    seed(tmp_path, (PID, "shop", None))
    script[PID] = two()


def set_boards(seats: Sequence[ManagerSeat]) -> None:
    """The project's managers in the store: with one, none is written, as for any project."""
    now = datetime.now(tz=UTC)
    with store_session() as store:
        for board in store.manager_boards(PID):
            store.close_manager_board(PID, board.name, now)
        opened = [
            ManagerBoard(
                project_id=PID,
                name=seat.name,
                board_id=PID,
                work=seat.work,
                added_at=now + timedelta(seconds=n),
            )
            for n, seat in enumerate(seats)
        ]
        for n, board in enumerate(opened[1:]):
            store.open_manager_boards(opened[0] if n == 0 else None, board)
        for seat in seats:
            if seat.wrapping_up:
                store.set_manager_wrapping(PID, seat.name, now)


def in_store(rows: Sequence[FleetAgentStatus]) -> ProjectInfo:
    """``rows`` as the fleet's own records, for what the service reads there; their project."""
    with store_session() as store:
        for row in rows:
            store.upsert_fleet_agent(row.agent)
        project = store.get_project(PID)
    assert project is not None
    return project


def add_task(manager: str, status: TaskStatus = "todo", title: str = "write the guide") -> None:
    now = datetime.now(tz=UTC)
    task = TeamTask(
        id=f"tsk_{manager}",
        project_id=PID,
        key=manager,
        title=title,
        status=status,
        manager=manager,
        created_at=now,
        updated_at=now,
    )
    with store_session() as store:
        store.upsert_task(task)


def said(app: FleetApp) -> list[str]:
    return [note.message for note in app._notifications]


def run(
    go: Any, *, seats: Sequence[ManagerSeat] = SEATS, size: tuple[int, int] = (140, 40)
) -> None:
    async def with_managers(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        app.refresh_data()
        await settle(app)
        await go(pilot)

    set_boards(seats)
    drive(with_managers, size=size)


# --- whose agents are whose ----------------------------------------------------------------


def test_each_manager_is_followed_by_its_own_agents_and_nobodys_come_last() -> None:
    places = arranged(two(), SEATS)
    assert [(p.status.agent.label, p.seat, p.part) for p in places] == [
        ("docs", "docs", "top"),
        ("coder-pages", "docs", "middle"),
        ("tester-links", "docs", "end"),
        ("api", "api", "top"),
        ("coder-routes", "api", "end"),
        ("stray", None, None),
    ]


def test_one_manager_keeps_the_order_it_was_given_and_no_line() -> None:
    rows = two()
    assert [(p.status, p.part) for p in arranged(rows, SEATS[:1])] == [(r, None) for r in rows]
    assert [(p.status, p.part) for p in arranged(rows, ())] == [(r, None) for r in rows]


def test_a_manager_with_no_agents_has_no_line() -> None:
    places = arranged([owned("docs", "manager", "docs"), owned("api", "manager", "api")], SEATS)
    assert [p.part for p in places] == ["alone", "alone"]


def test_a_folded_group_keeps_its_agents_off_screen_and_counts_them() -> None:
    places = arranged(two(), SEATS, folded={"docs"})
    head = places[0]
    assert (head.part, len(head.hidden), head.shown) == ("folded", 2, True)
    assert [p.status.agent.label for p in places if not p.shown] == ["coder-pages", "tester-links"]


def test_a_managers_agents_are_counted_without_its_own_row() -> None:
    assert [s.agent.label for s in agents_of(two(), DOCS)] == ["coder-pages", "tester-links"]
    assert len(agents_of(two(), DOCS, own_row=True)) == 3


# --- the sidebar ---------------------------------------------------------------------------


@pytest.mark.usefixtures("shop")
def test_the_sidebar_groups_by_manager_and_the_line_takes_none_of_the_name() -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        assert shown(app) == ["docs", "coder-pages", "tester-links", "api", "coder-routes", "stray"]
        columns = [
            row_of(app, name).content_region.x + text_of(row_of(app, name)).index(name)
            for name in ("coder-pages", "stray")
        ]
        assert columns[0] == columns[1], "names line up as before"

    run(go)


@pytest.mark.usefixtures("shop")
def test_with_one_manager_the_rows_are_the_ones_drawn_without_any() -> None:
    drawn: list[list[str]] = []

    async def go(pilot: Pilot[None]) -> None:
        drawn.append([text_of(row) for row in fleet_app(pilot).sidebar.query(AgentRow)])

    run(go, seats=())
    run(go, seats=SEATS[:1])
    assert drawn[0] == drawn[1]


@pytest.mark.usefixtures("shop")
def test_selecting_a_manager_lights_its_group_and_no_other() -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        assert {r.status.agent.label for r in app.sidebar.query(AgentRow) if r.lit} == {
            "docs", "coder-pages", "tester-links",
        }  # fmt: skip
        assert not row_of(app, "docs").has_class("-in-lane"), "its own row keeps its own band"
        app = await open_manager(pilot, "coder-pages")
        assert not [r for r in app.sidebar.query(AgentRow) if r.lit], "an agent lights nothing"

    run(go)


@pytest.mark.usefixtures("shop")
def test_a_click_on_the_line_folds_the_group_and_opens_nothing() -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        before = app.sidebar.selected_key
        await pilot.click(row_of(app, "api"), offset=(2, 0))
        await pilot.pause()
        assert shown(app) == ["docs", "coder-pages", "tester-links", "api", "stray"]
        assert app.sidebar.selected_key == before
        assert "· 1 ●" in text_of(row_of(app, "api")), "one that needs you is still seen"
        app.refresh_data()
        await settle(app)
        assert "coder-routes" not in shown(app), "a frame leaves the fold alone"
        await pilot.click(row_of(app, "api"), offset=(2, 0))
        await pilot.pause()
        assert "coder-routes" in shown(app)

    run(go)


@pytest.mark.usefixtures("shop")
def test_a_click_beside_the_line_still_opens_the_agent() -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        row = row_of(app, "api")
        await pilot.click(row, offset=(2 + RAIL_CELLS, 0))
        await settle(app)
        assert app.sidebar.selected_key == row.selection_key
        assert "coder-routes" in shown(app)

    run(go)


@pytest.mark.usefixtures("shop")
def test_space_folds_the_highlighted_group_and_the_arrows_pass_over_it() -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        app.sidebar.focus()
        await pilot.press("space")
        assert shown(app) == ["docs", "api", "coder-routes", "stray"]
        await pilot.press("down")
        await settle(app)
        assert app.sidebar.selected_key == row_of(app, "api").selection_key
        await pilot.press("up", "space")
        assert "coder-pages" in shown(app)

    run(go)


@pytest.mark.usefixtures("shop")
def test_space_on_an_agent_of_nobodys_folds_the_card_as_before() -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "stray")
        app.sidebar.focus()
        await pilot.press("space")
        assert app.sidebar.query_one(ProjectCard).collapsed

    run(go)


# --- one manager's view, and the board they share ------------------------------------------


@pytest.fixture
def boards(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Which board each read asked for; ``"all"`` when it named none."""
    asked: list[object] = []
    real = team_service.board_read

    def read(*args: Any, manager: object = "all", **kwargs: Any) -> Any:
        asked.append(manager)
        return real(*args, **kwargs)

    monkeypatch.setattr(team_service, "board_read", read)
    return asked


@pytest.mark.usefixtures("shop")
def test_a_managers_board_tab_reads_that_managers_board_alone(boards: list[object]) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        view = app.current_view()
        assert isinstance(view, ManagerView)
        assert not view.query(BoardPanel), "no board is built until it is asked for"
        boards.clear()  # what the page open at the start read
        await pilot.click("#manager-tab-board")
        await settle(app)
        await pilot.pause()
        board = view.query_one(BoardPanel)
        assert board.display and set(boards) == {"docs"}
        assert {s.agent.label for s in board.agents or []} == {
            "docs",
            "coder-pages",
            "tester-links",
        }
        tabs, stop = view.query_one(ViewTabs), view.query_one("#agent-stop")
        assert tabs.region.y == stop.region.y and tabs.region.x < stop.region.x
        await pilot.click("#to-project-board")
        await settle(app)
        page = app.current_view()
        assert isinstance(page, ProjectView) and page.active == "tab-board"

    run(go)


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
@pytest.mark.parametrize("by", ["mouse", "keyboard"])
def test_carry_on_is_in_the_bar_while_a_manager_wraps_up_and_only_then(
    monkeypatch: pytest.MonkeyPatch, size: tuple[int, int], by: str
) -> None:
    asked: list[tuple[str, str]] = []
    wraps = {"docs": False}

    def seats_of(boards: Sequence[ManagerBoard], *_: object) -> tuple[ManagerSeat, ...]:
        return tuple(
            ManagerSeat(b.name, b.name, b.work or "", wrapping_up=wraps.get(b.name, False))
            for b in boards
        )

    def took_back(_app: FleetApp, event: CarryOn) -> None:
        asked.append((event.project_id, event.manager))
        wraps["docs"] = False

    monkeypatch.setattr("aisquare.cli.ui.app.seats_of", seats_of)
    monkeypatch.setattr(FleetApp, "on_carry_on", took_back, raising=False)

    async def frame(app: FleetApp, pilot: Pilot[None]) -> list[Button]:
        app.refresh_data()
        await settle(app)
        await pilot.pause()
        view = app.current_view()
        assert isinstance(view, ManagerView)
        return [button for button in view.query("#agent-bar GuardedButton") if button.display]  # type: ignore[misc]

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        before = [str(button.label) for button in await frame(app, pilot)]
        assert "Carry on" not in before
        wraps["docs"] = True
        buttons = await frame(app, pilot)
        assert [str(button.label) for button in buttons] == ["Carry on", *before]
        for button in buttons:  # each whole, inside the window
            assert button.region.width >= len(str(button.label))
            assert button.region.right <= size[0]
        if by == "mouse":
            await pilot.pause(0.5)  # the guard against a click aimed at what was there before
            assert await pilot.click("#manager-carry-on")
        else:
            buttons[0].focus()
            await pilot.pause()
            await pilot.press("enter")
        await until(pilot, lambda: bool(asked))
        assert asked == [(PID, "docs")]
        assert [str(button.label) for button in await frame(app, pilot)] == before
        assert app.screen.focused is not None and app.screen.focused.display

    run(go, size=size)


@pytest.mark.usefixtures("shop")
def test_an_agent_and_a_lone_manager_open_the_view_they_always_did() -> None:
    async def agent(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "coder-pages")
        assert type(app.current_view()) is AgentView

    async def lone(pilot: Pilot[None]) -> None:
        """The Agent view, and nothing more of a manager's on the screen."""
        app = await open_manager(pilot, "docs")
        view = app.current_view()
        assert isinstance(view, AgentView) and not view.query(BoardPanel)
        for more in ("ViewTabs", "#manager-carry-on", "#manager-info"):
            assert [node for node in view.query(more) if node.display] == []
        buttons = view.query("#agent-bar Button").results(Button)
        bar = [str(button.label) for button in buttons if button.is_on_screen]
        assert bar == ["Pause", "Stop", "Restart"]

    run(agent)
    run(lone, seats=SEATS[:1])


async def open_project(pilot: Pilot[None]) -> ProjectView:
    app = fleet_app(pilot)
    app.post_message(ProjectSelected(PID))
    await settle(app)
    await pilot.pause()
    view = app.current_view()
    assert isinstance(view, ProjectView)
    return view


@pytest.mark.usefixtures("shop")
def test_the_projects_page_is_the_shared_board_with_several_and_todays_with_one(
    boards: list[object],
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        view = await open_project(pilot)
        assert (
            view.active == "tab-board" and str(view.get_tab("tab-board").label) == "Project board"
        )
        assert not view.get_tab("tab-manager").display
        assert view.query_one("#add-manager", Button).region.width
        assert boards and boards[-1] == PROJECT_BOARD
        app = fleet_app(pilot)
        set_boards(SEATS[:1])  # the other's board was closed: as it always was
        app.refresh_data()
        await settle(app)
        assert view.get_tab("tab-manager").display
        assert str(view.get_tab("tab-board").label) == "Board"
        assert not view.query_one("#add-manager", Button).display

    run(go)


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize(
    ("seats", "tab"), [(SEATS, "tab-board"), (SEATS[:1], "tab-manager")], ids=["several", "one"]
)
def test_home_is_the_shared_board_with_several_managers_and_the_manager_with_one(
    seats: tuple[ManagerSeat, ...], tab: str
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        view = app.current_view()  # what the app opens on
        assert isinstance(view, ProjectView) and view.active == tab
        view.active = "tab-settings"
        await app.go_home()
        await settle(app)
        assert view.active == tab

    run(go, seats=seats)


@pytest.mark.usefixtures("shop")
def test_a_one_manager_projects_board_read_names_no_board(boards: list[object]) -> None:
    async def go(pilot: Pilot[None]) -> None:
        view = await open_project(pilot)
        view.active = "tab-board"
        await settle(fleet_app(pilot))
        assert boards and set(boards) == {"all"}

    run(go, seats=SEATS[:1])


@pytest.mark.usefixtures("shop")
def test_on_80x24_the_shared_board_shows_every_one_of_three_managers() -> None:
    async def go(pilot: Pilot[None]) -> None:
        view = await open_project(pilot)
        await pilot.pause()
        block = view.query_one("#sessions")
        assert block.content_size.height >= 3
        assert view.query_one("#tasks").region.height >= 6, "three rows of tasks to read"
        assert view.query_one("#detailwrap").region.height >= 3

    run(go, seats=(*SEATS, ManagerSeat("web", "web")), size=(80, 24))


# --- adding one, and stopping one ----------------------------------------------------------


@pytest.mark.parametrize(
    ("work", "taken", "name"),
    [
        ("returns and refunds", (), "returns"),
        ("the new search page", (), "search"),
        ("search by colour", ("search",), "search-2"),
        ("", (), ""),
        ("a b", (), ""),
        ("the project user guide", (), "guide"),  # two words that mean something else to rlx
        ("Write the docs", (), "docs"),
        ("Write the tests, unit and end to end", (), "tests"),
        ("Write the tests, unit and end to end", ("tests",), "tests-2"),
        ("Clean up and speed up the search page", (), "search"),
        ("Please write and ship the guides", (), "guides"),
        ("Work on the docs", (), "docs"),
        ("Look after the docs", (), "docs"),
        ("I want you to write the docs", (), "docs"),
        ("We need to fix the login page", (), "login"),
        ("You are to take care of returns", (), "returns"),
        ("Help with the search page", (), "search"),
        ("workers and queues", (), "workers"),
        ("write", (), "write"),  # with nothing after it, it is what there is
        ("work", (), "work"),
        ("Write it", (), "write"),
        ("write a manager", (), "write"),
        ("release notes and what to write in them", (), "release"),
    ],
)
def test_a_name_is_suggested_from_what_it_works_on(
    work: str, taken: tuple[str, ...], name: str
) -> None:
    assert suggested_name(work, taken) == name


def answers(screen: Any, act: Any) -> list[Any]:
    """What ``screen`` dismisses with after ``act``."""
    got: list[Any] = []

    async def go(pilot: Pilot[None]) -> None:
        pilot.app.push_screen(screen, got.append)
        await pilot.pause()
        await act(pilot)
        await pilot.pause()

    drive(go, size=(80, 24))
    return got


class Adding:
    """What *Add manager* starts a manager with: every call, and a scripted answer."""

    def __init__(self, *refusals: Exception) -> None:
        self.calls: list[tuple[NewManager, bool, str]] = []
        self.refusals = list(refusals)

    def __call__(
        self, new: NewManager, press: fleet_service.PersonsPress
    ) -> fleet_service.SpawnReceipt:
        self.calls.append((new, press.anyway, press.via))
        if self.refusals:
            raise self.refusals.pop(0)
        return started(new.name)


def started(name: str) -> fleet_service.SpawnReceipt:
    agent: FleetAgent = owned(name, "manager", name).agent
    return fleet_service.SpawnReceipt(agent=agent, asked_label=name, tmux_session="shop")


async def until(pilot: Pilot[None], true: Callable[[], bool]) -> None:
    """Wait for the dialog's worker to answer. A dialog is the app's screen from the moment it is
    pushed, before it has a word in it, so what is ``true`` counts once the screen is mounted."""
    for _ in range(200):
        await pilot.pause(0.02)
        if true() and pilot.app.screen.is_mounted:
            return
    raise AssertionError("it never answered")


@pytest.mark.usefixtures("shop")
def test_a_dialog_is_up_for_a_test_once_it_has_its_words(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its drawing is held back, as a slow machine does it (:func:`until`). A manager's: rlx
    looks at its board first, so the dialog comes while the test is already waiting."""
    in_store([row for row in two() if row.agent.role == "manager"])
    compose = StopAgentScreen._compose

    async def held(self: StopAgentScreen) -> None:
        await asyncio.sleep(0.2)
        await compose(self)

    monkeypatch.setattr(StopAgentScreen, "_compose", held)

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        app.post_message(StopAgent(PID, row_of(app, "docs").status.agent.id))
        await until(pilot, lambda: isinstance(app.screen, StopAgentScreen))
        words = " ".join(str(each.render()) for each in app.screen.query(Static))
        assert "Stop docs?" in words

    run(go)


async def fill(pilot: Pilot[None], work: str, name: str | None = None) -> AddManagerScreen:
    screen = pilot.app.screen
    assert isinstance(screen, AddManagerScreen)
    if name is not None:
        screen.query_one("#add-manager-name", Input).value = name
        await pilot.pause()
    screen.query_one("#add-manager-work", TextArea).insert(work)
    await pilot.pause()
    return screen


@pytest.mark.usefixtures("shop")
def test_adding_a_manager_that_starts_empty() -> None:
    async def act(pilot: Pilot[None]) -> None:
        screen = await fill(pilot, "returns and refunds")
        assert screen.query_one("#add-manager-name", Input).value == "returns"
        assert not screen.query_one("#add-manager-brief-row").display
        assert not screen.query_one("#add-manager-start-row").display, "a split is not there yet"
        await pilot.click("#add-manager-submit")
        await until(pilot, lambda: pilot.app.screen is not screen)

    add = Adding()
    got = answers(AddManagerScreen("shop", SEATS, add), act)
    assert add.calls == [(NewManager("returns", "returns and refunds"), False, ADD_VIA)]
    assert [receipt.agent.label for receipt in got] == ["returns"]


@pytest.mark.usefixtures("shop")
def test_a_refused_manager_is_said_beside_what_was_typed_and_can_be_tried_again() -> None:
    async def act(pilot: Pilot[None]) -> None:
        screen = await fill(pilot, "returns and refunds")
        await pilot.click("#add-manager-submit")
        await until(pilot, lambda: not screen.query_one("#add-manager-submit", Button).disabled)
        assert "an agent is called" in str(screen.query_one("#add-manager-status").render())
        assert screen.query_one("#add-manager-work", TextArea).text == "returns and refunds"
        submit = screen.query_one("#add-manager-submit", Button)
        assert pilot.app.focused is submit, "the keyboard goes on from where it was"
        screen.query_one("#add-manager-name", Input).value = "refunds"
        await until(pilot, lambda: not submit.has_class("-active"))  # a press's 0.2 s effect
        assert screen.query_one("#add-manager-submit").region.bottom <= 24, "said and in reach"
        await pilot.click("#add-manager-submit")
        await until(pilot, lambda: pilot.app.screen is not screen)

    add = Adding(fleet_service.FleetError("an agent is called 'returns' already"))
    got = answers(AddManagerScreen("shop", SEATS, add), act)
    assert [new.name for new, _, _ in add.calls] == ["returns", "refunds"]
    assert [receipt.agent.label for receipt in got] == ["refunds"]


@pytest.mark.usefixtures("shop")
def test_a_manager_held_on_a_busy_computer_is_started_by_spawn_anyway_alone() -> None:
    async def act(pilot: Pilot[None]) -> None:
        screen = await fill(pilot, "returns")
        await pilot.click("#add-manager-submit")
        await until(pilot, lambda: isinstance(pilot.app.screen, BusyHoldScreen))
        await pilot.click("#busy-hold-anyway")
        await until(pilot, lambda: pilot.app.screen not in (screen, held_by(pilot)))

    def held_by(pilot: Pilot[None]) -> object:
        return pilot.app.screen if isinstance(pilot.app.screen, BusyHoldScreen) else None

    add = Adding(fleet_service.BusyHeld("Busy.", "It may slow.", "load 4", kind="busy"))
    got = answers(AddManagerScreen("shop", SEATS, add), act)
    assert [anyway for _, anyway, _ in add.calls] == [False, True]
    assert [receipt.agent.label for receipt in got] == ["returns"]


@pytest.mark.usefixtures("shop")
def test_add_manager_starts_it_in_the_project_asked_and_opens_it(
    script: dict[str, list[FleetAgentStatus]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[str, str, str, str]] = []

    def add(
        project: Any, name: str, work: str, *, brief: Any, split_from: Any, press: Any
    ) -> fleet_service.SpawnReceipt:
        assert brief is None and split_from is None, "it starts empty"
        asked.append((project.id, name, work, press.via))
        script[PID] = [*two(), owned(name, "manager", name, minute=9)]
        set_boards([*SEATS, ManagerSeat(name, name, work)])
        return started(name)

    monkeypatch.setattr(fleet_service, "add_manager", add)

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        app.post_message(AddManager(PID))
        await until(pilot, lambda: isinstance(app.screen, AddManagerScreen))
        await fill(pilot, "returns and refunds")
        await pilot.click("#add-manager-submit")
        await until(pilot, lambda: "returns" in shown(app))
        await settle(app)
        assert asked == [(PID, "returns", "returns and refunds", ADD_VIA)]
        assert [seat.name for seat in app.sidebar.managers[PID]] == ["docs", "api", "returns"]
        view = app.current_view()
        assert isinstance(view, ManagerView) and view.status.agent.label == "returns"

    run(go)


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("source", ["api", "manager"], ids=["several", "one"])
def test_a_manager_is_split_off_from_the_one_chosen_with_its_brief(
    script: dict[str, list[FleetAgentStatus]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    """Also from the only manager a project has, which no board names yet."""
    asked: list[tuple[str, str, str | None, str | None]] = []
    if source == "manager":
        script[PID] = [owned("manager", "manager", None), owned("coder-pages", "coder", None)]

    def add(
        project: Any, name: str, work: str, *, brief: Any, split_from: Any, press: Any
    ) -> fleet_service.SpawnReceipt:
        asked.append((name, work, brief, split_from))
        return started(name)

    monkeypatch.setattr(fleet_service, "add_manager", add)

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        app.post_message(AddManager(PID))
        await until(pilot, lambda: isinstance(app.screen, AddManagerScreen))
        screen = await fill(pilot, "webhooks")
        screen.query_one("#add-split", RadioButton).value = True
        await pilot.pause()
        screen.query_one("#add-manager-from", Select).value = source
        screen.query_one("#add-manager-brief", TextArea).insert("Start with retries.")
        await pilot.pause()
        await pilot.click("#add-manager-submit")
        await until(pilot, lambda: bool(asked))
        assert asked == [("webhooks", "webhooks", "Start with retries.", source)]

    run(go, seats=SEATS if source == "api" else ())


@pytest.mark.usefixtures("shop")
def test_a_project_with_no_manager_is_offered_its_first(
    script: dict[str, list[FleetAgentStatus]],  # noqa: F811
) -> None:
    script[PID] = [owned("coder-pages", "coder", None)]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        app.post_message(AddManager(PID))
        await until(pilot, lambda: isinstance(app.screen, SpawnDialog))
        await settle(app)
        assert app.screen.query_one("#spawn-role", Select).value == "manager"

    run(go, seats=())


@pytest.mark.usefixtures("shop")
def test_adding_a_manager_split_off_from_a_running_one_fits_80x24() -> None:
    async def act(pilot: Pilot[None]) -> None:
        screen = pilot.app.screen
        screen.query_one("#add-manager-work", TextArea).insert("webhooks")
        screen.query_one("#add-split", RadioButton).value = True
        screen.query_one("#add-manager-from", Select).value = "api"
        await pilot.pause()
        screen.query_one("#add-manager-brief", TextArea).insert("Start with retries.")
        assert screen.query_one("#add-manager-submit").region.bottom <= 24
        await pilot.click("#add-manager-submit")
        await until(pilot, lambda: pilot.app.screen is not screen)

    add = Adding()
    answers(AddManagerScreen("shop", SEATS, add, splits=True), act)
    asked = NewManager("webhooks", "webhooks", "api", "Start with retries.")
    assert add.calls == [(asked, False, ADD_VIA)]


@pytest.mark.usefixtures("shop")
def test_a_name_typed_by_hand_is_kept_and_one_in_use_is_refused() -> None:
    async def act(pilot: Pilot[None]) -> None:
        screen = pilot.app.screen
        screen.query_one("#add-manager-name", Input).value = "api"
        await pilot.pause()
        screen.query_one("#add-manager-work", TextArea).insert("returns")
        await pilot.pause()
        assert screen.query_one("#add-manager-name", Input).value == "api"
        await pilot.click("#add-manager-submit")
        await pilot.pause()
        assert pilot.app.screen is screen, "refused: the dialog stays open"
        assert "called api" in str(screen.query_one("#add-manager-status").render())
        await pilot.press("escape")

    add = Adding()
    assert answers(AddManagerScreen("shop", SEATS, add), act) == [None]
    assert not add.calls, "nothing was started"


@pytest.mark.usefixtures("shop")
def test_a_closed_managers_name_is_asked_of_the_service_and_its_refusal_is_said() -> None:
    """One called ``manager`` that was closed can come back; whether it can is the core's word."""

    async def act(pilot: Pilot[None]) -> None:
        screen = pilot.app.screen
        screen.query_one("#add-manager-name", Input).value = "manager"
        await pilot.pause()
        screen.query_one("#add-manager-work", TextArea).insert("the parser")
        await pilot.pause()
        await pilot.click("#add-manager-submit")
        status = screen.query_one("#add-manager-status", Static)
        await until(pilot, lambda: "means something else" in str(status.render()))
        await pilot.press("escape")

    asked: list[str] = []

    def add(new: NewManager, press: fleet_service.PersonsPress) -> fleet_service.SpawnReceipt:
        asked.append(new.name)
        raise fleet_service.FleetError("'manager' means something else to rlx")

    assert answers(AddManagerScreen("shop", SEATS, add), act) == [None]
    assert asked == ["manager"]


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize(
    ("press", "answer"),
    [("#stop-wrap-up", "wrap-up"), ("#stop-now", "stop-now"), ("#stop-manager-cancel", None)],
)
def test_stopping_a_manager_with_agents_answers_what_was_chosen(
    press: str, answer: str | None
) -> None:
    async def act(pilot: Pilot[None]) -> None:
        await pilot.click(press)

    leaves = fleet_service.Leaves(("coder-1", "coder-2"), tasks=1, wrapping=False)
    assert answers(StopManagerScreen("docs", leaves), act) == [answer]


def test_one_that_wraps_up_already_is_offered_stop_now_alone() -> None:
    async def act(pilot: Pilot[None]) -> None:
        screen = pilot.app.screen
        head = str(screen.query_one("#stop-manager-head", Static).render())
        assert head.endswith("when it has finished. It waits for your answer.")
        assert not screen.query("#stop-wrap-up")
        assert screen.focused is not None and screen.focused.id == "stop-manager-cancel"
        await pilot.click("#stop-now")

    leaves = fleet_service.Leaves(("coder-1", "coder-2"), tasks=1, wrapping=True)
    screen = StopManagerScreen("docs", leaves, "waits for your answer")
    assert answers(screen, act) == ["stop-now"]


def test_one_that_has_stopped_and_left_its_agents_is_offered_stop_now_alone() -> None:
    async def act(pilot: Pilot[None]) -> None:
        screen = pilot.app.screen
        words = " ".join(str(each.render()) for each in screen.query(Static) if each.display)
        assert "2 agents running and 1 open task. The manager itself is gone." in words
        assert "Its agents stop now. Their conversations are kept" in words
        assert not screen.query("#stop-wrap-up")
        await pilot.click("#stop-now")

    leaves = fleet_service.Leaves(("coder-1", "coder-2"), tasks=1, wrapping=True, stopped=True)
    assert answers(StopManagerScreen("docs", leaves), act) == ["stop-now"]


@pytest.mark.parametrize(
    ("row", "board", "said"),
    [
        ("your answer", "#14", "wrapping up, waits for your answer"),
        ("", "#14", "wrapping up"),
        (None, "#14", "wrapping up, waits for #14"),
        (None, None, "wrapping up"),
    ],
    ids=["its row", "nothing any more", "no row", "neither"],
)
def test_what_it_waits_for_is_its_rows_word_and_else_its_boards(
    row: str | None, board: str | None, said: str
) -> None:
    """The row is asked for each frame; the board has what the last look found."""
    now = datetime.now(tz=UTC)
    boards = [
        ManagerBoard(project_id=PID, name="docs", board_id=PID, added_at=now),
        ManagerBoard(project_id=PID, name="web", board_id=PID, added_at=now),
    ]
    boards[0] = boards[0].model_copy(update={"wrapping_since": now, "wrapping_waits": board})
    rows = [
        each.model_copy(update={"wrapping": row}) if each.agent.label == "docs" else each
        for each in two()
    ]
    docs, web = seats_of(boards, rows)
    assert (docs.wraps, web.wraps) == (said, None)


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("size", [(160, 48), (80, 24)])
def test_one_that_wraps_up_says_what_it_waits_for_in_its_bar_and_on_the_shared_board(
    size: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whole at 80 columns too, where its account gives way, and for a longer wait or name the
    words before it."""
    wait = "waits for your answer"

    def seats_of(boards: Sequence[ManagerBoard], *_: object) -> tuple[ManagerSeat, ...]:
        waits = {"docs": wait}
        return tuple(
            ManagerSeat(b.name, b.name, b.work or "", b.name in waits, waits.get(b.name, ""))
            for b in boards
        )

    monkeypatch.setattr("aisquare.cli.ui.app.seats_of", seats_of)

    def drawn(widget: Widget) -> str:
        rows = (widget.render_line(y) for y in range(widget.size.height))
        return "\n".join("".join(part.text for part in row) for row in rows)

    async def go(pilot: Pilot[None]) -> None:
        await open_manager(pilot, "docs")
        view = pilot.app.query_one(ManagerView)
        lines = [line for line in view.query("#agent-header, #manager-info") if line.is_on_screen]
        assert any("docs  ▶ wrapping up, waits for your answer" in drawn(line) for line in lines)
        board = await open_board(pilot)
        said = drawn(board.query_one("#sessions", Static)).splitlines()
        docs = next(line for line in said if "docs" in line)
        assert "docs  ▶ wrapping up, waits for your answer" in docs and "…" not in docs
        assert not any("wrapping" in line for line in said if line != docs)
        nonlocal wait
        wait = "waits for reviewer-ranking-2"
        fleet_app(pilot).refresh_data()
        await settle(fleet_app(pilot))
        await pilot.pause()
        said = drawn(board.query_one("#sessions", Static)).splitlines()
        docs = next(line for line in said if "docs" in line)
        assert wait in docs and "…" not in docs and ("wrapping up" in docs) is (size[0] > 80)
        await open_manager(pilot, "docs")
        lines = [line for line in view.query("#agent-header, #manager-info") if line.is_on_screen]
        words = f"wrapping up, {wait}" if size[0] > 80 else wait
        assert any(f"docs  ▶ {words}" in drawn(line) for line in lines)

    run(go, size=size)


@pytest.mark.parametrize("width", [40, 47, 48, 120])
def test_a_narrow_info_line_keeps_the_label_and_the_wait(width: int) -> None:
    row = next(each for each in two() if each.agent.role == "manager")
    row = row.model_copy(update={"agent": row.agent.model_copy(update={"label": "checkout"})})
    wait = "waits for your answer"
    line = info_line(row, width=width, word=f"wrapping up, {wait}", short=wait).plain
    assert "checkout  " in line and wait in line
    assert ("wrapping up" in line) is (width >= 48), "the whole line is 48"


async def press_stop(pilot: Pilot[None], label: str, screen: type[Any]) -> FleetApp:
    app = await open_manager(pilot, label)
    await pilot.click("#agent-stop")
    await until(pilot, lambda: isinstance(app.screen, screen))
    await pilot.pause()
    return app


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize(
    ("seats", "agents"), [(SEATS, False), (SEATS[:1], True)], ids=["no agents", "one manager"]
)
def test_stop_asks_what_it_always_asked(seats: tuple[ManagerSeat, ...], agents: bool) -> None:
    """Of a manager with no agent running and no open task, and of a project's only one."""
    in_store([row for row in two() if agents or row.agent.role == "manager"])

    async def go(pilot: Pilot[None]) -> None:
        app = await press_stop(pilot, "docs", StopAgentScreen)
        assert isinstance(app.screen, StopAgentScreen) and len(app.screen_stack) == 2

    run(go, seats=seats)


@pytest.mark.usefixtures("shop")
def test_stop_asks_of_a_manager_with_open_tasks_and_no_agent_too() -> None:
    """Its board is what the choice is about."""
    in_store([row for row in two() if row.agent.role == "manager"])
    add_task("docs")

    async def go(pilot: Pilot[None]) -> None:
        app = await press_stop(pilot, "docs", StopManagerScreen)
        words = " ".join(str(each.render()) for each in app.screen.query(Static))
        assert "It has no agent running and 1 open task." in words
        assert "It stops now. Its conversation is kept" in words

    run(go)


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("asks", [True, False], ids=["asks", "dont-ask-again"])
def test_wrap_up_and_carry_on_from_the_bar(monkeypatch: pytest.MonkeyPatch, asks: bool) -> None:
    """Over the core's own calls: only what the fleet says of its rows is made up. A plain stop's
    *Don't ask again* does not answer this one."""
    monkeypatch.setattr("aisquare.cli.ui.app.settings_service.asks_first", lambda _what: asks)
    in_store([row for row in two() if row.agent.manager])  # one of nobody's becomes the first's
    add_task("docs")

    def wrapping() -> list[str]:
        with store_session() as store:
            return [b.name for b in store.manager_boards(PID) if b.wrapping_since is not None]

    async def go(pilot: Pilot[None]) -> None:
        app = await press_stop(pilot, "docs", StopManagerScreen)
        dialog = app.screen
        assert isinstance(dialog, StopManagerScreen)
        assert (dialog.agents, dialog.tasks) == (2, 1)
        await pilot.click("#stop-wrap-up")
        await until(pilot, lambda: wrapping() == ["docs"])
        await until(pilot, lambda: "docs is wrapping up" in " ".join(said(app)))
        view = app.current_view()
        assert isinstance(view, ManagerView)
        carry_on = view.query_one("#manager-carry-on", Button)
        await until(pilot, lambda: carry_on.display)
        assert view.seat is not None
        assert view.seat.wraps == "wrapping up, waits for #1", "the open task on its board"
        await pilot.pause(0.5)
        await pilot.click("#manager-carry-on")
        await until(pilot, lambda: wrapping() == [])
        await until(pilot, lambda: "docs carries on" in said(app))
        await until(pilot, lambda: not carry_on.display)

    run(go)


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("late", [(), ("coder-pages", "tester-links")], ids=["none", "two"])
def test_carry_on_names_the_agents_that_were_stopped_by_then(
    monkeypatch: pytest.MonkeyPatch, late: tuple[str, ...]
) -> None:
    """The core's own answer, over the agents its wrap-up says it has stopped."""
    in_store([row for row in two() if row.agent.manager])
    wraps = [ManagerSeat("docs", "docs", "the guides", wrapping_up=True), *SEATS[1:]]
    monkeypatch.setattr(wrap_up_service, "stopped_so_far", lambda *_: late)

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        await pilot.click("#manager-carry-on")
        await until(pilot, lambda: "docs carries on" in said(app))
        warned = [note for note in app._notifications if note.title == "docs"]
        assert len(warned) == bool(late)
        for note in warned:
            assert note.message == (  # and no command, in the app
                "coder-pages, tester-links were stopped by then; ask docs to bring them back"
            )

    run(go, seats=wraps)


@pytest.mark.usefixtures("shop")
def test_a_carry_on_that_came_too_late_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    """The core's own answer once rlx has begun to quit it: no word that it carries on."""
    in_store([row for row in two() if row.agent.manager])
    set_wraps = [ManagerSeat("docs", "docs", "the guides", wrapping_up=True), *SEATS[1:]]
    monkeypatch.setattr(wrap_up_service, "quits", lambda _store, _session: True)

    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        await pilot.click("#manager-carry-on")
        await until(pilot, lambda: any("too late" in each for each in said(app)))
        late = next(note for note in app._notifications if "too late" in note.message)
        assert late.title == "docs does not carry on"
        assert "docs had finished, and has quit" in late.message
        assert "docs carries on" not in said(app)

    run(go, seats=set_wraps)


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize(
    ("ended", "words"),
    [(("coder-pages", "tester-links"), "✓ stopped 2 agents of docs"), ((), None)],
    ids=["its agents", "none"],
)
def test_stop_now_on_one_that_had_stopped_says_what_it_stopped(
    monkeypatch: pytest.MonkeyPatch, ended: tuple[str, ...], words: str | None
) -> None:
    rows = {row.agent.label: row.agent for row in two()}
    in_store(two())
    failed = () if ended else (("coder-pages", "tmux is away"),)

    def stop(project: ProjectInfo, name: str) -> fleet_service.StoppedManager:
        receipts = tuple(fleet_service.StopReceipt(rows[each], []) for each in ended)
        return fleet_service.StoppedManager(receipts, failed)

    monkeypatch.setattr(fleet_service, "stop_manager", stop)

    async def go(pilot: Pilot[None]) -> None:
        app = await press_stop(pilot, "docs", StopManagerScreen)
        await pilot.click("#stop-now")
        await until(pilot, lambda: (words or "tmux is away") in said(app))
        assert not any(each.startswith("✓ stopped docs") for each in said(app))

    run(go)


@pytest.mark.usefixtures("shop")
def test_stop_now_stops_it_with_its_agents_and_says_which_would_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = {row.agent.label: row.agent for row in two()}
    asked: list[str] = []
    in_store(two())

    def stop(project: ProjectInfo, name: str) -> fleet_service.StoppedManager:
        asked.append(name)
        ended = [fleet_service.StopReceipt(rows[each], []) for each in ("docs", "coder-pages")]
        return fleet_service.StoppedManager(tuple(ended), (("tester-links", "tmux is away"),))

    monkeypatch.setattr(fleet_service, "stop_manager", stop)

    async def go(pilot: Pilot[None]) -> None:
        app = await press_stop(pilot, "docs", StopManagerScreen)
        await pilot.click("#stop-now")
        await until(pilot, lambda: "✓ stopped docs and 1 agent" in said(app))
        assert asked == ["docs"]
        assert "tmux is away" in said(app), "one that would not stop is named"
        await until(pilot, lambda: not [n for n in said(app) if n.startswith("stopping")])
        await until(pilot, lambda: isinstance(app.current_view(), ProjectView))

    run(go)


def without_docs() -> list[FleetAgentStatus]:
    return [row for row in two() if row.agent.label != "docs"]


async def gone_line(pilot: Pilot[None]) -> tuple[BoardPanel, str, int]:
    """The project board, docs' line in its list of managers, and the row it stands on."""
    board = await open_board(pilot)
    block = board.query_one("#sessions", Static)
    lines = ["".join(part.text for part in block.render_line(y)) for y in range(block.size.height)]
    found = [(y, line) for y, line in enumerate(lines) if "doc" in line]
    assert len(found) == 1
    return board, found[0][1], found[0][0]


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("size", [(160, 48), (80, 24)])
@pytest.mark.parametrize("by", ["mouse", "keyboard"])
def test_one_that_is_gone_keeps_its_line_and_is_stopped_from_there(
    script: dict[str, list[FleetAgentStatus]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    size: tuple[int, int],
    by: str,
) -> None:
    """A stop of docs and its agents that was cut off: docs has no row, its two agents run."""
    script[PID] = without_docs()
    in_store(without_docs())
    rows = {row.agent.label: row.agent for row in two()}
    asked: list[str] = []

    def stop(project: ProjectInfo, name: str) -> fleet_service.StoppedManager:
        asked.append(name)
        receipts = [fleet_service.StopReceipt(rows[e], []) for e in ("coder-pages", "tester-links")]
        return fleet_service.StoppedManager(tuple(receipts), ())

    monkeypatch.setattr("aisquare.services.managers.has_gone", lambda *_: True)
    monkeypatch.setattr(fleet_service, "stop_manager", stop)

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        board, line, y = await gone_line(pilot)
        acts = "s Start again  x Stop now" if size[0] > 80 else "s Start  x Stop"
        assert f"◌ 2 run on  {acts}  m Board" in line and "…" not in line
        assert "docs" not in shown(app), "nothing new in the sidebar"
        if by == "mouse":
            await pilot.click("#sessions", offset=(line.index("run on") + 1, y + 1))
            await pilot.pause()
            assert not isinstance(app.screen, StopManagerScreen), "only its Stop now is a button"
            await pilot.click("#sessions", offset=(line.index("x Stop") + 3, y + 1))
        else:
            board.query_one("#tasks").focus()
            await pilot.press("x")
        await until(pilot, lambda: isinstance(app.screen, StopManagerScreen))
        await pilot.pause()
        head = str(app.screen.query_one("#stop-manager-head", Static).render())
        assert "Stop docs?" in head and "The manager itself is gone." in head
        assert asked == [], "it asks first"
        await pilot.click("#stop-now")
        await until(pilot, lambda: "✓ stopped 2 agents of docs" in said(app))
        assert asked == ["docs"]

    run(go, size=size)


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize(
    ("name", "says"),
    [
        ("doc", "◌ 1 runs on  s Start  x Stop  m Board"),
        ("doc-page", "◌ gone  s Start  x Stop  m Board"),
        ("docs-pages", "◌  s Start  x Stop  m Board"),
        ("docs-and-all-guides-too", "◌  s Start  x Stop  m Board"),
    ],
)
def test_all_a_gone_ones_line_offers_is_whole_at_80_columns(
    script: dict[str, list[FleetAgentStatus]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    says: str,
) -> None:
    script[PID] = [owned("api", "manager", "api"), owned("coder-pages", "coder", name, minute=1)]
    monkeypatch.setattr("aisquare.services.managers.has_gone", lambda *_: True)

    async def go(pilot: Pilot[None]) -> None:
        _board, line, _y = await gone_line(pilot)
        whole = name if len(name) < 13 else "docs-an…es-too"
        assert f"{whole}  " in line and says in line and line.count("…") == whole.count("…")

    run(go, seats=(ManagerSeat(name, name, "the guides"), API), size=(80, 24))


@pytest.mark.usefixtures("shop")
def test_stop_now_on_a_gone_ones_line_says_when_nothing_is_left(
    script: dict[str, list[FleetAgentStatus]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The line is a frame old: its agents have ended since."""
    script[PID] = without_docs()
    in_store([row for row in two() if row.agent.label == "api"])
    monkeypatch.setattr("aisquare.services.managers.has_gone", lambda *_: True)

    async def go(pilot: Pilot[None]) -> None:
        board, _line, _y = await gone_line(pilot)
        board.query_one("#tasks").focus()
        await pilot.press("x")
        app = fleet_app(pilot)
        await until(pilot, lambda: "docs has no agent left running" in said(app))
        assert len(app.screen_stack) == 1, "there is nothing to ask"

    run(go)


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("seats", [SEATS, SEATS[:1]], ids=["several", "one"])
def test_x_on_a_board_where_nobody_is_gone_does_nothing(seats: tuple[ManagerSeat, ...]) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        board = await open_board(pilot)
        board.query_one("#tasks").focus()
        before = (app.screen, said(app))
        await pilot.press("x")
        await settle(app)
        assert (app.screen, said(app)) == before
        assert "Stop now" not in str(board.query_one("#sessions", Static).render())

    run(go, seats=seats)


@pytest.mark.usefixtures("shop")
def test_a_refused_stop_now_leaves_everything_and_says_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    in_store(two())

    def stop(project: ProjectInfo, name: str) -> fleet_service.StoppedManager:
        raise fleet_service.FleetError("tmux did not answer")

    monkeypatch.setattr(fleet_service, "stop_manager", stop)

    async def go(pilot: Pilot[None]) -> None:
        app = await press_stop(pilot, "docs", StopManagerScreen)
        await pilot.click("#stop-now")
        await until(pilot, lambda: "tmux did not answer" in said(app))
        assert isinstance(app.current_view(), ManagerView)
        await until(pilot, lambda: not [n for n in said(app) if n.startswith("stopping")])

    run(go)


# --- the line that stays -------------------------------------------------------------------


def wrapped_up(name: str) -> None:
    """``name`` has wrapped up, as the core leaves it: its board closed, its row ended, and the
    line that says so on the board."""
    at = datetime.now(tz=UTC)
    row = next(each.agent for each in two() if each.agent.label == name)
    row = row.model_copy(update={"session_id": f"ses_{name}", "ended_at": row.created_at})
    add_task(name, "done", f"the last of {name}")
    with store_session() as store:
        board = next(each for each in store.manager_boards(PID) if each.name == name)
        store.upsert_fleet_agent(row)
        store.close_manager_board(PID, name, at)
        wrap_up_service._say_it_ended(store, PID, row, board)


async def open_board(pilot: Pilot[None]) -> BoardPanel:
    view = await open_project(pilot)
    view.active = "tab-board"
    await settle(fleet_app(pilot))
    await pilot.pause()
    return view.query_one(BoardPanel)


def line_of(board: BoardPanel) -> str | None:
    line = board.query_one(WrappedLine)
    return str(line.query_one("#wrapped-said", Static).render()) if line.display else None


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
def test_a_manager_that_has_wrapped_up_leaves_one_line_until_it_is_hidden(
    size: tuple[int, int],
) -> None:
    """The newest first, then the one before; with one manager left too. Hidden, it stays so."""
    more = ManagerSeat("returns", "returns", "refunds")

    async def go(pilot: Pilot[None]) -> None:
        board = await open_board(pilot)
        assert line_of(board) is None
        wrapped_up("docs")
        board.refresh_data()
        said = "docs has wrapped up. It finished 1 task, the last #1 the last of docs."
        assert line_of(board) == said
        wrapped_up("api")
        board.refresh_data()
        await pilot.pause()
        assert (line_of(board) or "").startswith("api has wrapped up")
        for button in board.query("WrappedLine Button"):
            assert button.region.right <= size[0] and button.region.width >= 4
        assert await pilot.click("#wrapped-hide")
        await pilot.pause()
        assert line_of(board) == said, "the one before it"
        focused = board.query_one("#tasks", DataTable)
        focused.focus()  # as every key of the board, from anywhere in it
        await pilot.press("h")
        await pilot.pause()
        assert line_of(board) is None
        assert pilot.app.focused is focused, "the keyboard stays put"
        await pilot.press("h", "e")
        await pilot.pause()
        assert board.is_on_screen and pilot.app.screen is board.screen, "no line: no key of it"
        board.start_over()
        await pilot.pause()
        assert line_of(board) is None, "read again, it is still hidden"

    run(go, seats=[*SEATS, more], size=size)


@pytest.mark.usefixtures("shop")
def test_a_project_with_one_manager_reads_no_line_and_shows_none() -> None:
    async def go(pilot: Pilot[None]) -> None:
        assert line_of(await open_board(pilot)) is None

    run(go, seats=SEATS[:1])


@pytest.mark.usefixtures("shop")
def test_its_conversation_is_read_a_page_at_a_time_and_the_text_stays_still(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[str, int | None]] = []

    def read(project: ProjectInfo, ref: str, *, before: int | None = None) -> Conversation:
        asked.append((ref, before))
        which = "new" if before is None else "old"
        page = Page([f"{which} {n}" for n in range(60)], None if before else "900", not before)
        return Conversation(ref, "docs", page)

    monkeypatch.setattr("aisquare.services.conversation.read_conversation", read)

    async def go(pilot: Pilot[None]) -> None:
        board = await open_board(pilot)
        wrapped_up("docs")
        board.refresh_data()
        await pilot.pause()
        board.query_one("#tasks", DataTable).focus()
        await pilot.press("e")
        await until(pilot, lambda: isinstance(pilot.app.screen, ConversationScreen))
        screen = pilot.app.screen
        older = screen.query_one("#conversation-older", Button)
        pages = screen.query_one("#conversation-pages")
        await until(pilot, lambda: not older.disabled and pages.scroll_y > 0)
        assert pages.scroll_y == pages.max_scroll_y, "it opens on the end"
        pages.scroll_to(y=10, animate=False, immediate=True)
        from_end = pages.max_scroll_y - pages.scroll_y
        await pilot.press("o")
        await until(pilot, lambda: len(asked) == 2 and pages.virtual_size.height == 120)
        await pilot.pause()
        assert asked == [("ses_docs", None), ("ses_docs", 900)]
        assert pages.max_scroll_y - pages.scroll_y == from_end
        assert older.disabled, "this is where it starts"
        await pilot.press("escape")
        await until(pilot, lambda: pilot.app.screen is not screen)

    run(go)


@pytest.mark.usefixtures("shop")
def test_a_conversation_that_is_not_kept_says_so() -> None:
    async def go(pilot: Pilot[None]) -> None:
        board = await open_board(pilot)
        wrapped_up("docs")
        board.refresh_data()
        await pilot.pause()
        await pilot.click("#wrapped-read")
        await until(pilot, lambda: isinstance(pilot.app.screen, ConversationScreen))
        text = pilot.app.screen.query_one("#conversation-text", Static)
        await until(pilot, lambda: str(text.render()) != "reading …")
        assert "no agent and no session here" in str(text.render())

    run(go)


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("seats", [SEATS, SEATS[:1]], ids=["several", "one"])
def test_board_w_says_whose_each_task_is_with_several_managers(
    seats: Sequence[ManagerSeat], monkeypatch: pytest.MonkeyPatch
) -> None:
    set_boards(seats)
    add_task("docs", title="write the guide")
    add_task(PROJECT_BOARD, title="prices in cents")
    with store_session() as store:
        project = store.get_project(PID)
    assert project is not None

    async def go() -> list[str]:
        app = watch_mod._build_app_class(interval=3600.0, project=project)()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            table = app.board.query_one("#tasks", DataTable)
            return [str(table.get_row_at(row)[2]) for row in range(table.row_count)]

    titles = asyncio.run(go())
    whose = ("docs · ", "project board · ") if len(seats) > 1 else ("", "")
    assert f"{whose[0]}write the guide" in titles, titles
    assert f"{whose[1]}prices in cents" in titles, titles


@pytest.mark.usefixtures("shop")
def test_spawn_asks_whose_agent_it_is_and_opens_on_the_selected_group() -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "coder-routes")
        app.post_message(SpawnAgent(PID))
        await settle(app)
        await pilot.pause()
        dialog = app.screen
        assert isinstance(dialog, SpawnDialog)
        assert dialog.query_one("#spawn-manager-row").display
        assert dialog.chosen_manager == "api"
        assert dialog.spawn_kwargs()["manager"] == "api"
        dialog.query_one("#spawn-manager", Select).value = "@none"
        assert dialog.chosen_manager is None
        assert "manager" not in dialog.spawn_kwargs()

    async def lone(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "docs")
        app.post_message(SpawnAgent(PID))
        await settle(app)
        await pilot.pause()
        dialog = app.screen
        assert isinstance(dialog, SpawnDialog)
        assert not dialog.query("#spawn-manager-row"), "nothing to ask: the form it always was"
        assert dialog.chosen_manager is None
        assert "manager" not in dialog.spawn_kwargs()

    run(go)
    run(lone, seats=SEATS[:1])


@pytest.mark.usefixtures("shop")
def test_one_that_carries_on_from_a_teammate_is_that_teammates_managers() -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = await open_manager(pilot, "coder-routes")
        app.post_message(SpawnAgent(PID))
        await settle(app)
        await pilot.pause()
        dialog = app.screen
        assert isinstance(dialog, SpawnDialog)
        dialog._source = owned("coder-pages", "coder", "docs")
        dialog._apply_handoff()
        assert not dialog.query_one("#spawn-manager-row").display
        assert dialog.chosen_manager is None, "the service keeps the teammate's own"

    run(go)
