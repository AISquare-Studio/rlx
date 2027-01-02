"""The question about a project's own code, from every button in the app that starts an agent.

An agent that runs such code and asks nobody (opencode) comes back from a person's press as
``fleet.ProjectAsked`` before anything is started or stopped. Each button puts the question
(``cli.ui.project_code``) and presses again with the answer. The Spawn dialog is in
``tests/test_ui_project_code.py``, and what the service does with the answer in
``tests/test_project_trust.py``: here ``fleet``'s own functions are stood in for.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from textual.app import App
from textual.pilot import Pilot
from textual.widgets import Button, Static, TextArea

from aisquare.cli.ui.adopt_picker import ADOPT_VIA
from aisquare.cli.ui.manager_dialogs import ADD_VIA, AddManagerScreen, NewManager
from aisquare.cli.ui.project_code import ProjectCodeScreen
from aisquare.cli.ui.views import tmux_page
from aisquare.cli.ui.views.agent import RESTART_VIA
from aisquare.cli.ui.views.project import MANAGER_VIA
from aisquare.models import ProjectInfo
from aisquare.services import adopt as adopt_service
from aisquare.services import bossman as bossman_service
from aisquare.services import fleet as fleet_service
from aisquare.services import settings as settings_service
from aisquare.services import tmux_panes
from tests import test_spawn_when_busy_buttons as held_buttons
from tests import test_tmux_page as tmux_tests
from tests import test_ui_agent_actions as agent_actions
from tests import test_ui_bossman as bossman_tests
from tests import test_ui_managers as managers_tests
from tests import test_ui_project as project_tests
from tests.project_asks import QUESTION, Asks, answer_the_question
from tests.test_ui_agent_actions import CODER, choose, one_coder, open_view, press, right_click
from tests.test_ui_shell import Script, drive, fleet_app, settle, status
from tests.ui_workers import settle_page, settle_until

no_real_tmux = agent_actions.no_real_tmux
script = agent_actions.script
posted = agent_actions.posted
shop = managers_tests.shop
switched = agent_actions.switched
page_project = project_tests.project
world, tmux, adopt_spy = tmux_tests.world, tmux_tests.tmux, tmux_tests.adopt_spy
project, repo, ps = tmux_tests.project, tmux_tests.repo, tmux_tests.ps
claude_on_path = tmux_tests.claude_on_path

# --- one agent: Restart, Resume, Move -------------------------------------------------------------


@pytest.mark.parametrize("where", ["header", "menu"])
@pytest.mark.parametrize(
    ("button", "answers"),
    [("trust", (None, True)), ("without", (None, False)), ("cancel", (None,))],
)
def test_restart_asks_and_restarts_with_the_answer(
    tmp_path: Any,
    script: Script,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
    button: str,
    answers: tuple[bool | None, ...],
) -> None:
    one_coder(tmp_path, script, "exited")
    settings_service.stop_asking_first("restart")
    asks, calls = Asks(), agent_actions.Calls(script)

    def restart(target: ProjectInfo, label: str, **rest: Any) -> fleet_service.RestartReceipt:
        asks(rest.pop("press"))
        return calls.restart(target, label, size=rest["size"], agent_id=rest["agent_id"])

    monkeypatch.setattr(fleet_service, "restart", restart)
    monkeypatch.setattr(
        fleet_service, "project_of", lambda agent: agent_actions._project(agent.project_id)
    )

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        await settle(app)
        if where == "header":
            await press(pilot, await open_view(pilot, app, CODER), "restart")
        else:
            await choose(pilot, app, await right_click(pilot, app, CODER), "Restart")
        await answer_the_question(app, pilot, button)
        await settle_until(app, lambda: len(asks.presses) == len(answers))
        await settle(app)

    drive(go)
    assert asks.pressed(RESTART_VIA, *answers), asks.presses
    assert len(calls.restarted) == len(answers) - 1
    assert not [m for m in agent_actions.messages() if "could not restart" in m], "no red toast"


@pytest.mark.parametrize("view_open", [False, True], ids=["menu", "header"])
def test_move_asks_and_moves_with_the_answer(
    tmp_path: Any,
    script: Script,
    switched: agent_actions.Switched,
    monkeypatch: pytest.MonkeyPatch,
    view_open: bool,
) -> None:
    one_coder(tmp_path, script, "limited")
    asks = Asks()

    def switch(*args: Any, **rest: Any) -> fleet_service.SwitchReceipt:
        asks(rest.pop("press"))
        return switched(*args, **rest)

    monkeypatch.setattr(fleet_service, "switch", switch)

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        if view_open:
            view = await open_view(pilot, app, CODER)
            await settle(app)
            await press(pilot, view, "move")
        else:
            await settle(app)
            await choose(pilot, app, await right_click(pilot, app, CODER), "(80% left)")
        await answer_the_question(app, pilot, "trust")
        await settle_until(app, lambda: switched.calls)
        await settle(app)

    drive(go)
    assert asks.pressed(RESTART_VIA, None, True), asks.presses
    assert switched.calls == [("prj_a", "coder-auth", "claude-code:3", CODER)]
    refused = [m for m in agent_actions.messages() if m.startswith("coder-auth not moved")]
    assert not refused, "no red toast"


# --- Adopt ----------------------------------------------------------------------------------------


def test_adopt_from_accounts_asks_and_adopts_with_the_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asks, session = Asks(), "bbbbbbbb-2222"
    row = status("prj_a", "coder-1", "coder", "working").agent

    def adopt(ref: str, **rest: Any) -> fleet_service.SpawnReceipt:
        asks(rest["press"])
        agent = row.model_copy(update={"session_id": ref})
        return fleet_service.SpawnReceipt(agent=agent, asked_label=None, tmux_session="asq-w")

    monkeypatch.setattr(adopt_service, "adopt", adopt)

    async def go() -> list[tuple[str, str]]:
        host = held_buttons.AdoptHost()
        async with host.run_test(size=(100, 40)) as pilot:
            node = host.query_one(held_buttons.AdoptNode)
            node.flow._adopt_conversation_picked(session)
            await answer_the_question(host, pilot, "trust")
            await settle_until(host, lambda: any(t.startswith("✓ adopted") for t, _ in node.said))
            return node.said

    said = asyncio.run(go())
    assert asks.pressed(ADOPT_VIA, None, True), asks.presses
    assert ("Nothing was adopted: bbbbbbbb is as it was.", "dim") in said
    assert not [text for text, tone in said if tone == "error"], said


@pytest.mark.parametrize("button", ["trust", "cancel"])
def test_adopt_from_a_window_asks_before_the_agent_in_it_is_quit(
    world: tmux_tests.World,
    tmux: tmux_tests.PagedTmux,
    adopt_spy: tmux_tests.AdoptSpy,
    monkeypatch: pytest.MonkeyPatch,
    button: str,
) -> None:
    asks = Asks()
    monkeypatch.setattr(fleet_service, "ask_about_the_project", lambda press, *_: asks(press))

    async def go(pilot: Pilot[None], view: tmux_page.TmuxView) -> list[tuple[str, str, str]]:
        await tmux_tests._highlight(pilot, view, world.claude)
        await pilot.press("a")
        await settle_until(
            view.app, lambda: isinstance(view.app.screen, tmux_page.ConfirmPaneScreen)
        )
        await pilot.click("#tmux-confirm-yes")
        await settle_until(view.app, lambda: isinstance(view.app.screen, ProjectCodeScreen))
        typed = list(tmux.typed)
        await answer_the_question(view.app, pilot, button)
        await settle_page(view.app)
        return typed

    typed = tmux_tests._drive(tmux_panes.read, go)
    assert typed == [], "asked: nothing typed, it runs on"
    quit_there = (world.claude, "literal", "/exit") in tmux.typed
    if button == "cancel":
        assert not quit_there and not adopt_spy.adopted
    else:
        assert asks.pressed(tmux_page.TMUX_ADOPT_VIA, None, True), asks.presses
        assert quit_there and adopt_spy.pressed == asks.presses[1:]


# --- Spawn manager --------------------------------------------------------------------------------


def test_spawn_manager_asks_and_the_button_is_back_after_cancel(
    page_project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    asks = Asks()
    running: dict[str, Any] = {"manager": None}

    def spawn(target: ProjectInfo, role: str, **rest: Any) -> fleet_service.SpawnReceipt:
        assert role == "manager"
        asks(rest["press"])
        running["manager"] = agent = project_tests.fake_agent(target)
        return fleet_service.SpawnReceipt(agent=agent, asked_label=None, tmux_session="asq-x")

    monkeypatch.setattr(fleet_service, "spawn", spawn)
    monkeypatch.setattr(fleet_service, "manager_of", lambda target: running["manager"])

    async def scenario(pilot: Pilot[None], host: project_tests.Host) -> bool:
        await pilot.click("#start-manager")
        await answer_the_question(host, pilot, "cancel")
        await project_tests.settle(pilot)
        ready = not host.query_one("#start-manager", Button).disabled
        await pilot.click("#start-manager")
        await answer_the_question(host, pilot, "trust")
        await project_tests.settle(pilot)
        return ready

    assert project_tests.drive(page_project, scenario)
    assert asks.pressed(MANAGER_VIA, None, None, True), asks.presses
    assert running["manager"] is not None


# --- Add manager, and Bossman ---------------------------------------------------------------------


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("button", ["trust", "cancel"])
def test_add_manager_asks_and_its_dialog_stays_as_it_was_typed(button: str) -> None:
    asks = Asks()

    def add(new: NewManager, press: fleet_service.PersonsPress) -> fleet_service.SpawnReceipt:
        asks(press)
        return managers_tests.started(new.name)

    async def act(pilot: Pilot[None]) -> None:
        screen = await managers_tests.fill(pilot, "returns")
        await pilot.click("#add-manager-submit")
        await answer_the_question(pilot.app, pilot, button)
        if button == "cancel":
            await settle_until(pilot.app, lambda: pilot.app.screen is screen)
            assert screen.query_one("#add-manager-work", TextArea).text == "returns"
            assert not screen.query_one("#add-manager-submit", Button).disabled
            assert not screen.query_one("#add-manager-status").display, "nothing went wrong"
            await pilot.click("#add-manager-cancel")
        await settle_until(pilot.app, lambda: screen not in pilot.app.screen_stack)

    got = managers_tests.answers(AddManagerScreen("shop", managers_tests.SEATS, add), act)
    answered = (None, True) if button == "trust" else (None,)
    assert asks.pressed(ADD_VIA, *answered), asks.presses
    assert [receipt and receipt.agent.label for receipt in got] == [
        "returns" if button == "trust" else None
    ]


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("button", ["trust", "cancel"])
def test_opening_bossman_asks_and_after_cancel_its_button_is_there(
    monkeypatch: pytest.MonkeyPatch, button: str
) -> None:
    asks, by_opening = Asks(), list[bool]()

    def start(_project: ProjectInfo, *, opened: bool, size: object, press: object) -> None:
        by_opening.append(opened)
        asks(press)

    monkeypatch.setattr(bossman_service, "start_bossman", start)

    async def go(pilot: Pilot[None]) -> None:
        view = await managers_tests.open_project(pilot)
        app = fleet_app(pilot)
        await pilot.click(bossman_tests.TAB)
        await answer_the_question(app, pilot, button)
        await settle(app)
        tab = view.bossman_tab
        assert tab is not None and tab.refused is None, "nothing went wrong"
        if button == "cancel":
            assert tab.query_one("#start-manager", Button).display and not tab.starting
            view.active = "tab-board"
            await settle(app)
            view.active = "tab-bossman"
            await settle(app)
            assert len(asks.presses) == 1, "it does not ask again by itself"

    managers_tests.run(go)
    assert asks.pressed(MANAGER_VIA, *((None, True) if button == "trust" else (None,)))
    assert by_opening == [True, False][: len(asks.presses)]


# --- the question itself --------------------------------------------------------------------------


def test_enter_at_the_question_trusts_nothing() -> None:
    async def go() -> tuple[list[str], str, list[bool | None]]:
        answers: list[bool | None] = []
        host = App[None]()
        async with host.run_test(size=(80, 24)) as pilot:
            await host.push_screen(ProjectCodeScreen(QUESTION), answers.append)
            await pilot.pause()
            screen = host.screen
            buttons = [str(each.label) for each in screen.query(Button)]
            said = " ".join(str(each.visual) for each in screen.query(Static))
            assert all(each.region.bottom <= 24 for each in screen.query(Button))
            await pilot.press("enter")
            await pilot.pause()
        return buttons, said, answers

    buttons, said, answers = asyncio.run(go())
    assert buttons == ["Start without it", "Trust this project", "Cancel"]
    assert "Without it the agent starts all the same." in said
    assert answers == [False]
