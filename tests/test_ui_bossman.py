"""Bossman on screen (BM1): the first tab and the first row of a project with several managers,
and nothing of it anywhere else."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Static

from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.click_guard import GuardedButton
from aisquare.cli.ui.managers import ManagerSeat
from aisquare.cli.ui.spawn import role_choices
from aisquare.cli.ui.views import app_settings
from aisquare.cli.ui.views import bossman as bossman_view
from aisquare.cli.ui.views.project import ProjectView
from aisquare.core import role_names
from aisquare.core.config import FleetRoleSettings, FleetSettings
from aisquare.models import BOSSMAN, DoctorCheck, FleetAgentStatus
from aisquare.services import bossman as bossman_service
from aisquare.services import diagnostics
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

    def start(_project: object, *, opened: bool = False, size: object = None) -> None:
        asked.append(opened)

    monkeypatch.setattr(bossman_service, "start_bossman", start)
    monkeypatch.setattr(bossman_view, "OPEN_WAIT", 0.01)
    return asked


def with_bossman(state: str = "waiting") -> list[FleetAgentStatus]:
    return [*two(), owned(BOSSMAN, BOSSMAN, None, state, minute=9)]


def tabs(view: ProjectView) -> list[str]:
    names = ("tab-bossman", "tab-manager", "tab-board", "tab-settings")
    panes = {pane.id for pane in view.query("TabPane")}
    return [str(view.get_tab(n).label) for n in names if n in panes and view.get_tab(n).display]


async def opened(pilot: Pilot[None], view: ProjectView) -> FleetApp:
    app = fleet_app(pilot)
    view.active = "tab-bossman"
    await pilot.pause(0.1)
    await settle(app)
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


@pytest.mark.usefixtures("shop")
def test_passing_over_the_tab_starts_nothing(
    starts: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bossman_view, "OPEN_WAIT", 600.0)  # however slow the machine is

    async def go(pilot: Pilot[None]) -> None:
        view = await open_project(pilot)
        view.active = "tab-bossman"
        await pilot.pause()
        tab = view.bossman_tab
        assert tab is not None and tab._soon is not None, "it is about to start"
        view.active = "tab-settings"
        await pilot.pause()
        assert tab._soon is None, "and no longer is"
        tab._opened()  # as one whose time was up while the tab was left
        assert starts == []

    run(go)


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
        words = " ".join(str(each.render()) for each in view.bossman_tab.query(Static))
        assert "the computer is busy" in words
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
    monkeypatch.setitem(role_names.PLAIN, BOSSMAN, "Chief")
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
    row = owned(BOSSMAN, BOSSMAN, None, "paused", minute=9)
    at = row.agent.created_at + timedelta(minutes=1)
    left = row.agent.model_copy(update={"ended_at": at, "paused_at": at})
    script[PID] = [*two(), row.model_copy(update={"agent": left})]

    async def go(pilot: Pilot[None]) -> None:
        view = await open_project(pilot)
        await opened(pilot, view)
        assert view.bossman_tab is not None
        words = " ".join(str(each.render()) for each in view.bossman_tab.query(Static))
        assert "Bossman is paused." in words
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
