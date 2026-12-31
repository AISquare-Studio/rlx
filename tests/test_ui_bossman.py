"""Bossman on screen (BM1): the first tab and the first row of a project with several managers,
and nothing of it anywhere else."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Static, Tabs

from aisquare.cli.ui import names as shown_names
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.click_guard import GuardedButton
from aisquare.cli.ui.managers import ManagerSeat, running_of
from aisquare.cli.ui.sidebar import AgentSelected
from aisquare.cli.ui.spawn import role_choices
from aisquare.cli.ui.terminal import TerminalPane
from aisquare.cli.ui.views import app_settings
from aisquare.cli.ui.views.agent import AgentRestarted
from aisquare.cli.ui.views.bossman import BossmanView
from aisquare.cli.ui.views.project import ProjectView
from aisquare.core.config import FleetRoleSettings, FleetSettings, load_config
from aisquare.models import BOSSMAN, DoctorCheck, FleetAgentStatus
from aisquare.services import bossman as bossman_service
from aisquare.services import diagnostics
from aisquare.services import fleet as fleet_service
from aisquare.services import managers as managers_service
from aisquare.services import settings as settings_service
from tests.test_tui_login import _found
from tests.test_ui_managers import (
    SEATS,
    open_project,
    owned,
    row_of,
    run,
    set_boards,
    shop,
    shown,
    text_of,
    two,
)
from tests.test_ui_shell import fleet_app, no_real_tmux, script, settle

__all__ = ["no_real_tmux", "script", "shop"]

PID = "prj_shop"
Script = dict[str, list[FleetAgentStatus]]


@pytest.fixture
def starts(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Every start the tab asks for, by whether opening it was all that asked."""
    asked: list[bool] = []

    def start(
        _project: object, *, opened: bool = False, size: object = None, press: object = None
    ) -> None:
        asked.append(opened)

    monkeypatch.setattr(bossman_service, "start_bossman", start)
    return asked


def with_bossman(state: str = "waiting") -> list[FleetAgentStatus]:
    return [*two(), owned(BOSSMAN, BOSSMAN, None, state, minute=9)]


def tabs(view: ProjectView) -> list[str]:
    names = ("tab-bossman", "tab-manager", "tab-board", "tab-settings")
    panes = {pane.id for pane in view.query("TabPane")}
    return [str(view.get_tab(n).label) for n in names if n in panes and view.get_tab(n).display]


TAB = "#--content-tab-tab-bossman"


async def opened(pilot: Pilot[None], view: ProjectView) -> FleetApp:
    """Bossman's tab, clicked."""
    app = fleet_app(pilot)
    assert await pilot.click(TAB)
    await settle(app)
    assert view.active == "tab-bossman"
    return app


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize(
    ("seats", "expected"),
    [
        (SEATS[:1], ["Manager", "Board", "Settings"]),
        (SEATS, ["Bossman", "Project board", "Settings"]),
    ],
    ids=["one", "several"],
)
def test_the_tabs_of_a_project(
    seats: tuple[ManagerSeat, ...], expected: list[str], starts: list[bool]
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        assert tabs(await open_project(pilot)) == expected
        assert starts == [], "a look at the project starts nothing"

    run(go, seats=seats)


@pytest.mark.usefixtures("shop", "starts")
def test_none_of_the_tabs_runs_the_doctor_or_shows_the_aisquare_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """As on the tabs of a project with one manager (``ProjectView.TAB_IDS``), which the
    doctor's and the login's own tests open one by one."""
    ran: list[object] = []

    def doctor(*, cwd: Path | None = None) -> list[DoctorCheck]:
        ran.append(cwd)
        return []

    monkeypatch.setattr(diagnostics, "doctor", doctor)

    async def go(pilot: Pilot[None]) -> None:
        view = await open_project(pilot)
        app = fleet_app(pilot)
        for tab in ("tab-bossman", "tab-board", "tab-settings", "tab-bossman"):
            view.active = tab
            await settle(app)
            assert view.active == tab
            assert _found(app) == set()
        assert ran == []

    run(go)


@pytest.mark.usefixtures("shop")
def test_the_tab_comes_with_the_second_manager_and_goes_with_it(starts: list[bool]) -> None:
    async def go(pilot: Pilot[None]) -> None:
        view = await open_project(pilot)
        app = await opened(pilot, view)
        set_boards(SEATS[:1])
        app.refresh_data()
        await settle(app)
        assert tabs(view) == ["Manager", "Board", "Settings"]
        assert view.active == "tab-manager", "who stood on it stands on the manager's"
        set_boards(SEATS)
        app.refresh_data()
        await settle(app)
        assert tabs(view) == ["Bossman", "Project board", "Settings"]

    run(go)


@pytest.mark.usefixtures("shop")
def test_opening_the_tab_starts_it_once_and_its_button_starts_one_that_was_stopped(
    starts: list[bool],
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        view = await open_project(pilot)
        app = await opened(pilot, view)
        assert starts == [True]
        view.active = "tab-board"
        await settle(app)
        await opened(pilot, view)
        assert starts == [True], "one its person stopped waits for its button"
        assert view.bossman_tab is not None
        button = view.bossman_tab.query_one("#start-manager", GuardedButton)
        assert button.display and str(button.label) == "Start Bossman"
        button.press()
        await settle(app)
        assert starts == [True, False]

    run(go)


async def _by_its_name(pilot: Pilot[None]) -> None:
    assert await pilot.click(TAB)


async def _by_the_line_under_it(pilot: Pilot[None]) -> None:
    await pilot.click(TAB, offset=(2, 1))


async def _by_enter(pilot: Pilot[None]) -> None:
    await pilot.press("enter")


OPENS = {"a click": _by_its_name, "the line": _by_the_line_under_it, "Enter": _by_enter}


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("opens", list(OPENS.values()), ids=list(OPENS))
def test_the_arrow_keys_pass_over_the_tab_and_a_click_or_enter_opens_it(
    opens: Callable[[Pilot[None]], Awaitable[None]], starts: list[bool]
) -> None:
    """However long the tab is shown meanwhile: no clock says what counts as opened."""

    async def go(pilot: Pilot[None]) -> None:
        view = await open_project(pilot)
        app = fleet_app(pilot)
        view.query(Tabs).first().focus()
        for key, tab in (
            ("left", "tab-bossman"),
            ("left", "tab-settings"),
            ("right", "tab-bossman"),
        ):
            await pilot.press(key)
            await settle(app)
            assert view.active == tab
            assert starts == [], f"{key} shows {tab}, and that is all"
        assert view.bossman_tab is not None
        assert view.bossman_tab.query_one("#start-manager", GuardedButton).display
        await opens(pilot)
        await settle(app)
        assert view.active == "tab-bossman" and starts == [True]

    run(go)


@pytest.mark.usefixtures("shop")
def test_a_click_elsewhere_on_the_row_opens_nothing(starts: list[bool]) -> None:
    async def go(pilot: Pilot[None]) -> None:
        view = await open_project(pilot)
        await pilot.mouse_down(TAB)
        await pilot.mouse_up("#--content-tab-tab-board")  # drawn off it: no click
        assert await pilot.click("#--content-tab-tab-settings")
        await settle(fleet_app(pilot))
        assert view.active == "tab-settings"
        await pilot.press("enter")
        await settle(fleet_app(pilot))
        assert starts == []

    run(go)


def _ended(state: str = "exited", **agent: Any) -> FleetAgentStatus:
    row: FleetAgentStatus = owned(BOSSMAN, BOSSMAN, None, state, minute=9)
    at = row.agent.created_at + timedelta(minutes=1)
    left = row.agent.model_copy(update={"ended_at": at, **agent})
    return row.model_copy(update={"agent": left})


def _said_on(view: ProjectView) -> str:
    assert view.bossman_tab is not None
    return " ".join(str(each.render()) for each in view.bossman_tab.query(Static))


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("keys", [["enter"], ["left", "right", "enter"]], ids=["again", "round"])
def test_the_enter_of_a_sentence_typed_to_one_that_ends_is_no_order(
    keys: list[str], script: Script, starts: list[bool]
) -> None:
    script[PID] = with_bossman()

    async def go(pilot: Pilot[None]) -> None:
        view = await open_project(pilot)
        app = fleet_app(pilot)
        tab = view.bossman_tab
        assert tab is not None
        app.screen.set_focus(tab.query_one("#manager-pane", TerminalPane))
        await settle(app)
        script[PID] = [*two(), _ended(ended_by="died", exit_status=137)]
        app.refresh_data()
        await settle(app)
        row = view.query(Tabs).first()
        assert app.screen.focused is row, "the keyboard rests on the tabs"
        await pilot.press("enter")
        await settle(app)
        assert starts == []
        for key in keys:  # its person's own way there
            await pilot.press(key)
            await settle(app)
        assert starts == [True]

    run(go)


@pytest.mark.usefixtures("shop", "starts")
def test_the_tab_says_that_it_was_stopped(script: Script, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its row leaves the list with its window, whoever stopped it and wherever."""
    script[PID] = with_bossman()
    said = "Bossman is stopped. Its conversation is kept."
    stopped = _ended(ended_by="stopped").agent

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        view = await opened(pilot, await open_project(pilot)) and app.current_view()
        assert isinstance(view, ProjectView) and said not in _said_on(view)
        script[PID] = two()
        app.refresh_data()
        await settle(app)
        assert said in _said_on(view)
        script[PID] = with_bossman()
        app.refresh_data()
        await settle(app)
        script[PID] = [*two(), _ended(ended_by="died")]
        app.refresh_data()
        await settle(app)
        assert "Bossman exited." in _said_on(view) and said not in _said_on(view)

    run(go)
    script[PID] = two()
    monkeypatch.setattr(bossman_service, "stopped_bossman", lambda _project: stopped)

    async def later(pilot: Pilot[None]) -> None:
        view = await open_project(pilot)
        assert said not in _said_on(view)
        await opened(pilot, view)
        assert said in _said_on(view), "its tab opened after that, and nothing started"

    run(later)


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("rests", [True, False], ids=["by rlx", "by someone"])
def test_its_page_says_what_became_of_it(
    rests: bool, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    script[PID] = with_bossman()
    row = script[PID][-1].agent
    rows = [row, *(row.model_copy(update={"id": f"agt_{again}"}) for again in ("again", "third"))]
    last = [row]
    monkeypatch.setattr(managers_service, "gone_row", lambda _project, name: last[0])
    monkeypatch.setattr(bossman_service, "is_resting", lambda _row: rests)

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        app.post_message(AgentSelected(PID, row.id))
        await settle(app)
        page = app.current_view()
        assert isinstance(page, BossmanView)
        before = page.pane.placeholder
        script[PID] = two()
        set_boards(SEATS[: 1 if rests else 2])
        app.refresh_data()
        await settle(app)
        said = page.pane.placeholder
        assert said != before and ("so Bossman rests" in said) == rests
        assert ("Restart brings it back" in said) != rests
        assert page.query_one("#agent-restart", GuardedButton).display != rests
        assert not page.query_one("#agent-stop", GuardedButton).display
        again = owned(BOSSMAN, BOSSMAN, None, minute=10)
        script[PID] = [
            *two(),
            again.model_copy(update={"agent": again.agent.model_copy(update={"id": "agt_again"})}),
        ]
        app.refresh_data()
        await settle(app)
        assert page.pane.placeholder == "Bossman is back. Its row in the sidebar opens it."
        script[PID] = two()
        for last[0] in rows[1:]:  # and once more, with no frame that has it running
            app.refresh_data()
            await settle(app)
            assert ("Restart brings it back" in page.pane.placeholder) != rests
            assert page.status.agent.id == last[0].id, "the one that Restart starts again"
            assert not page.query_one("#agent-stop", GuardedButton).display
        set_boards(SEATS)
        app.refresh_data()
        await settle(app)
        assert "Restart brings it back" in page.pane.placeholder, "there are several again"
        fourth = row.model_copy(update={"id": "agt_fourth"})
        script[PID] = [*two(), again.model_copy(update={"agent": fourth})]
        receipt = fleet_service.RestartReceipt(last[0], fourth, True, False, "asq")
        page.post_message(AgentRestarted(receipt))
        await settle(app)
        shown_now = app.current_view()
        assert isinstance(shown_now, BossmanView) and shown_now.status.agent.id == "agt_fourth"

    run(go)


@pytest.mark.usefixtures("shop")
def test_what_its_page_says_of_it_goes_by_the_name_its_row_has(
    script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At once, too, where the names change while the page says it."""
    monkeypatch.setattr(shown_names, "_drawn", shown_names.drawn())  # put back after the test
    script[PID] = with_bossman()
    row = script[PID][-1].agent
    monkeypatch.setattr(managers_service, "gone_row", lambda _project, name: row)
    monkeypatch.setattr(bossman_service, "is_resting", lambda _row: False)

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        app.post_message(AgentSelected(PID, row.id))
        await settle(app)
        script[PID] = two()
        app.refresh_data()
        await settle(app)
        page = app.current_view()
        assert isinstance(page, BossmanView)
        assert page.pane.placeholder.startswith("Bossman is stopped.")
        for theme, name in (("family", "Mom"), ("space", "Sun"), ("plain", "Bossman")):
            settings_service.set_names(theme)
            app.post_message(app_settings.UiSettingsChanged(load_config().ui))
            await settle(app)
            assert page.pane.placeholder.startswith(f"{name} is stopped."), theme

    run(go)


@pytest.mark.usefixtures("shop", "starts")
@pytest.mark.parametrize(
    ("how", "said"),
    [
        ({"ended_by": "died", "exit_status": 137}, "Bossman exited (137)."),
        ({"ended_by": "died"}, "Bossman exited."),
        ({"ended_by": "stopped", "exit_status": 0}, "Bossman is stopped."),
    ],
    ids=["a crash", "an exit", "a stop"],
)
def test_the_tab_says_that_it_ended(how: dict[str, Any], said: str, script: Script) -> None:
    script[PID] = [*two(), _ended(**how)]

    async def go(pilot: Pilot[None]) -> None:
        view = await open_project(pilot)
        view.active = "tab-bossman"
        await settle(fleet_app(pilot))
        assert f"{said} Its conversation is kept." in _said_on(view)
        assert view.bossman_tab is not None
        assert view.bossman_tab.query_one("#start-manager", GuardedButton).display

    run(go)


@pytest.mark.usefixtures("shop")
def test_a_record_that_gives_it_a_manager_is_drawn_all_the_same(script: Script) -> None:
    """Two rows of one agent cannot be drawn: the app closed on it, and would not open again."""
    script[PID] = [*two(), owned(BOSSMAN, BOSSMAN, "docs", minute=9)]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        names = shown(app)
        assert names[0] == BOSSMAN and names.count(BOSSMAN) == 1
        assert sorted(names) == sorted(row.agent.label for row in script[PID])
        app.refresh_data()
        await settle(app)
        assert shown(app) == names

    run(go)
    assert running_of(script[PID], "docs") == 2, "its coder and its tester"


@pytest.mark.usefixtures("shop")
def test_one_that_cannot_start_says_why_and_can_be_asked_again(
    monkeypatch: pytest.MonkeyPatch, starts: list[bool]
) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise RuntimeError("the computer is busy")

    async def go(pilot: Pilot[None]) -> None:
        view = await open_project(pilot)
        monkeypatch.setattr(bossman_service, "start_bossman", refuse)
        await opened(pilot, view)
        assert view.bossman_tab is not None
        assert "the computer is busy" in _said_on(view)
        assert view.bossman_tab.query_one("#start-manager", GuardedButton).display

    run(go)


@pytest.mark.usefixtures("shop")
def test_its_row_is_the_first_and_in_nobodys_group(script: Script) -> None:
    script[PID] = with_bossman()

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        assert shown(app)[0] == BOSSMAN
        assert "Bossman" in text_of(row_of(app, BOSSMAN))
        assert app.current_view() is not None
        view = await open_project(pilot)
        assert view.active == "tab-bossman", "while it runs, home is where it is"

    run(go)


@pytest.mark.usefixtures("shop")
def test_its_name_on_screen_comes_from_one_place(
    script: Script,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(shown_names, "_drawn", shown_names.drawn())  # put back after the test
    settings_service.set_names("own", {BOSSMAN: "Chief"})
    script[PID] = with_bossman()

    async def go(pilot: Pilot[None]) -> None:
        view = await open_project(pilot)
        app = fleet_app(pilot)
        assert tabs(view)[0] == "Chief"
        assert "Chief" in text_of(row_of(app, BOSSMAN))
        assert row_of(app, BOSSMAN).status.agent.label == BOSSMAN, "its label stays"

    run(go)


@pytest.mark.usefixtures("shop")
def test_a_paused_one_is_said_to_be_paused_and_not_started(
    script: Script,
    starts: list[bool],
) -> None:
    paused_at = datetime.now(tz=UTC)
    script[PID] = [*two(), _ended("paused", paused_at=paused_at)]

    async def go(pilot: Pilot[None]) -> None:
        view = await open_project(pilot)
        await opened(pilot, view)
        assert view.bossman_tab is not None
        assert "Bossman is paused." in _said_on(view)
        assert starts == []
        assert not view.bossman_tab.query_one("#start-manager", GuardedButton).display

    run(go)


def test_no_list_of_roles_to_start_offers_it() -> None:
    assert BOSSMAN not in role_choices([BOSSMAN, "docs-writer"])
    assert "docs-writer" in role_choices([BOSSMAN, "docs-writer"])


def test_settings_has_its_row_only_with_several_managers() -> None:
    plain = FleetSettings()
    bound = plain.model_copy(
        update={"roles": {**plain.roles, BOSSMAN: FleetRoleSettings(persona="calm")}}
    )
    one = app_settings.role_order(plain)
    assert BOSSMAN not in one
    assert app_settings.role_order(bound) == one, "nothing of it with one manager"
    for fleet in (plain, bound):
        several = app_settings.role_order(fleet, several_managers=True)
        assert several[several.index("manager") + 1] == BOSSMAN
        assert [role for role in several if role != BOSSMAN] == one


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("seats", [SEATS, SEATS[:1]], ids=["several", "one"])
def test_the_settings_page_as_it_opens(
    seats: tuple[ManagerSeat, ...], tmp_path: Path, starts: list[bool]
) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app: Any = fleet_app(pilot)
        app.post_message(app_settings_selected())
        await settle(app)
        page = app.query_one("#app-settings", app_settings.AppSettingsView)
        assert (BOSSMAN in page._roles) is (len(seats) > 1)

    run(go, seats=seats)


def app_settings_selected() -> Any:
    from aisquare.cli.ui.sidebar import AppSettingsSelected

    return AppSettingsSelected()
