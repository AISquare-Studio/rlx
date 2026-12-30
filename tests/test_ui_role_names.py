"""``[ui] names`` (NT1) in the running app: App settings ▸ Display ▸ *Names*, its form for a
person's own names, and every tab, button, row and line that calls a role by its name.

What agents, commands and files read of it (one line, and nothing) is in ``test_role_names``.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from rich.cells import cell_len
from textual.pilot import Pilot
from textual.widgets import Button, Input, Select, Static, TabbedContent, Tabs
from textual.widgets._select import SelectOverlay
from textual.widgets._tabs import Underline

from aisquare.cli.ui import icons
from aisquare.cli.ui import names as shown_names
from aisquare.cli.ui.agent_menu import AgentMenu
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.board import BoardPanel, empty_tasks, nothing_needs_you
from aisquare.cli.ui.manager_dialogs import AddManagerScreen, StopManagerScreen
from aisquare.cli.ui.names_dialog import OwnNamesScreen
from aisquare.cli.ui.sidebar import (
    AgentRow,
    AgentSelected,
    AppSettingsSelected,
    OpenAgentMenu,
    ProjectSelected,
    SettingsSelected,
    SpawnAgent,
)
from aisquare.cli.ui.spawn import SpawnDialog
from aisquare.cli.ui.views.app_settings import (
    DISPLAY_TAB,
    NAMES_CHOICE,
    OWN_NAMES_BUTTON,
    THEME_TITLES,
    UiSettingsChanged,
)
from aisquare.cli.ui.views.doctor import DoctorView
from aisquare.cli.ui.views.fleet_bulk import ConfirmBulk, row_text
from aisquare.cli.ui.views.project import ProjectView, no_manager_text
from aisquare.cli.ui.views.settings_captain import CaptainToggle
from aisquare.core import experimental, paths
from aisquare.core.config import load_config
from aisquare.core.role_names import CHOICES, OWN, PLAIN, ROLES, THEMES, RoleNames, names_of
from aisquare.models import BOSSMAN, DoctorCheck, FleetAgentStatus, ProjectInfo
from aisquare.services import bossman as bossman_service
from aisquare.services import fleet as fleet_service
from aisquare.services import settings as settings_service
from aisquare.services.captain import state as captain_state
from aisquare.services.fleet import Leaves
from tests import toast_log
from tests.test_ui_managers import PID, SEATS, open_project, owned, row_of, run, text_of
from tests.test_ui_shell import fleet_app, no_real_tmux, script, seed, settle, status

__all__ = ["no_real_tmux", "script"]

Go = Callable[[Pilot[None]], Awaitable[None]]
OWN_ONES = {"captain": "Juniper", "manager": "Pip", "coder": "Bix", "tester": "Momo"}


@pytest.fixture(autouse=True)
def plain_after(monkeypatch: pytest.MonkeyPatch) -> None:
    """The names drawn are the process's: put back after each test, for the next file's."""
    monkeypatch.setattr(shown_names, "_drawn", RoleNames())
    monkeypatch.setattr(shown_names, "_labels", frozenset())


def rows() -> list[FleetAgentStatus]:
    """Agents called only by their role, and agents with a name of their own."""
    return [
        owned("manager", "manager", "docs", "waiting", minute=0),
        owned("coder-cart", "coder", "docs", minute=1),
        owned("tester", "tester", "docs", minute=2),
        owned("reviewer", "reviewer", "docs", "waiting", minute=3),
        owned("api", "manager", "api", minute=4),
        owned("coder", "coder", "api", minute=5),
        owned("my-role", "my-role", None, minute=6),
    ]


@pytest.fixture
def shop(
    tmp_path: Path,
    script: dict[str, list[FleetAgentStatus]],
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, list[FleetAgentStatus]]:
    monkeypatch.setenv(experimental.CAPTAIN_ENV, "1")
    # Opening Bossman's tab starts it: here it answers that its person stopped it.
    monkeypatch.setattr(bossman_service, "start_bossman", lambda *_, **__: None)
    seed(tmp_path, (PID, "shop", None))
    script[PID] = rows()
    home = captain_state.home_project().id
    script[home] = [status(home, "captain", "captain", "waiting")]
    return script


def text(app: FleetApp) -> list[str]:
    """Every line the terminal shows."""
    strips = app.screen._compositor.render_full_update(simplify=True).strips
    return ["".join(segment.text for segment in strip).rstrip() for strip in strips]


def markers_rest(app: FleetApp) -> bool:
    """Whether the line under each row of tabs marks the open one. It slides there from 20 ms after
    a tab is called something else, so on a slow machine the page has its new names, and is the
    same twice, before it moves (Windows CI)."""
    for tabs in app.screen.query(Tabs):
        tab, line = tabs.active_tab, tabs.query_one(Underline)
        if tab is not None and tabs.region.area:
            span = tab.virtual_region.shrink(tab.styles.gutter).column_span
            if (line.highlight_start, line.highlight_end) != span:
                return False
    return True


async def still(pilot: Pilot[None]) -> list[str]:
    """:func:`text` once it is the same twice, and the marker under the tabs has come to rest: a
    rebuilt table is one frame narrow."""
    app = fleet_app(pilot)
    before: list[str] = []
    for _ in range(100):
        await settle(app)
        await pilot.pause(0.02)
        moving = not markers_rest(app)
        now = text(app)
        narrow = any(re.search(r"title\s{1,4}owner", line) for line in now)
        if now == before and not narrow and not moving:
            return now
        before = now
        if narrow:
            # At times a board's table is drawn before it has measured its columns, and stays so
            # until its next read, which an hour's refresh here never makes.
            for board in app.screen.query(BoardPanel):
                board.refresh_data()
    raise AssertionError("the screen never came to rest")


async def names_select(pilot: Pilot[None]) -> Select[str]:
    app = fleet_app(pilot)
    app.post_message(AppSettingsSelected())
    await settle(app)
    app.query_one("#app-settings-tabs", TabbedContent).active = DISPLAY_TAB
    await settle(app)
    return app.query_one(f"#{NAMES_CHOICE}", Select)


async def choose(pilot: Pilot[None], theme: str) -> Select[str]:
    select = await names_select(pilot)
    select.focus()
    select.value = theme
    await settle(fleet_app(pilot))
    return select


# --- what the app says ------------------------------------------------------------------------


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("theme", ["corporate", "family", "sizes"])
def test_the_sidebar_names_the_roles_and_leaves_each_agents_own_name(theme: str) -> None:
    seen: dict[str, str] = {}

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        seen.update({row.status.agent.label: text_of(row) for row in app.sidebar.query(AgentRow)})

    settings_service.set_names(theme)
    run(go)
    names = names_of(theme)
    for role in ("manager", "tester", "reviewer", "coder"):
        assert f" {names.called(role)} " in seen[role], seen[role]
    for label in ("coder-cart", "api", "my-role"):
        assert f" {label} " in seen[label], seen[label]


@pytest.mark.usefixtures("shop")
def test_the_tabs_the_buttons_and_the_rows_say_the_name_and_a_sentence_the_role() -> None:
    """A name stands where it is a name. In a sentence, and in a title over several, the plain word
    stays (the manager's ruling, 22230)."""
    seen: dict[str, str] = {}

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        await open_project(pilot)
        seen["board"] = "\n".join(await still(pilot))
        app.post_message(AgentSelected(PID, row_of(app, "manager").status.agent.id))
        seen["manager"] = "\n".join(await still(pilot))
        app.post_message(ProjectSelected(PID))
        await settle(app)
        await pilot.click("#add-manager")
        await settle(app)
        assert isinstance(app.screen, AddManagerScreen)
        seen["add"] = "\n".join(await still(pilot))

    settings_service.set_names("family")
    run(go)
    assert "Add Big Sis" in seen["board"] and "Grandma" in seen["board"]
    assert "Each manager's own are on its board" in seen["board"]
    assert "─ managers ─" in seen["board"].replace("  ", " "), "the block's title, over several"
    assert "Add a Big Sis to shop" in seen["add"] and "what this manager should" in seen["add"]
    assert seen["manager"].count("Big Sis") >= 3, "its row, its tab and its header"


@pytest.mark.usefixtures("shop")
def test_a_sentence_says_a_name_only_as_the_label_of_the_tab_or_button_it_points_to() -> None:
    seen: dict[str, str] = {}

    async def go(pilot: Pilot[None]) -> None:
        await welcome_page(pilot)
        seen["welcome"] = "\n".join(await still(pilot))
        await captain_page(pilot)
        seen["captain"] = "\n".join(await still(pilot))

    settings_service.set_names("family")
    run(go)
    assert "Every project, its manager and the agents" in seen["welcome"]
    assert "3  Big Sis" in seen["welcome"], "the step's title"
    assert "Message the captain" in seen["captain"]
    assert nothing_needs_you().endswith("the manager is working; talk to it on the Big Sis tab")
    assert "The manager writes them" in empty_tasks() and "on the Big Sis tab" in empty_tasks()
    shop = ProjectInfo(id=PID, root=Path("/shop"))
    ended = owned("manager", "manager", None, "exited")
    said = no_manager_text(shop, None, exited=ended).plain
    assert "shop's manager exited" in said and "Start Big Sis begins a new session" in said


async def project_page(pilot: Pilot[None]) -> None:
    await open_project(pilot)


async def bossman_page(pilot: Pilot[None]) -> None:
    """Bossman's tab, where nobody runs yet: its page and its button."""
    view = await open_project(pilot)
    view.active = "tab-bossman"
    await pilot.pause(0.1)
    await settle(fleet_app(pilot))
    assert view.bossman_tab is not None
    assert view.bossman_tab.query_one("#start-manager", Button).display


async def manager_page(pilot: Pilot[None]) -> None:
    app = fleet_app(pilot)
    app.post_message(AgentSelected(PID, row_of(app, "manager").status.agent.id))


async def manager_board(pilot: Pilot[None]) -> None:
    await manager_page(pilot)
    await settle(fleet_app(pilot))
    await pilot.click("#manager-tab-board")


async def agent_page(pilot: Pilot[None]) -> None:
    app = fleet_app(pilot)
    app.post_message(AgentSelected(PID, row_of(app, "tester").status.agent.id))


async def captain_page(pilot: Pilot[None]) -> None:
    app = fleet_app(pilot)
    home = captain_state.home_project().id
    app.post_message(AgentSelected(home, f"agt_{home.removeprefix('prj_')}_captain"))


async def welcome_page(pilot: Pilot[None]) -> None:
    app = fleet_app(pilot)
    await app.action_welcome()
    await settle(app)
    assert type(app.current_view()).__name__ == "WelcomeView"


async def hub_page(pilot: Pilot[None]) -> None:
    fleet_app(pilot).post_message(SettingsSelected())


async def settings_page(pilot: Pilot[None]) -> None:
    fleet_app(pilot).post_message(AppSettingsSelected())


async def experimental_page(pilot: Pilot[None]) -> None:
    fleet_app(pilot).post_message(AppSettingsSelected("experimental"))


PAGES: list[tuple[Go, int]] = [
    (project_page, 2),
    (project_page, 1),
    (project_page, 0),
    (bossman_page, 2),
    (manager_page, 2),
    (manager_board, 2),
    (agent_page, 2),
    (captain_page, 2),
    (welcome_page, 2),
    (hub_page, 2),
    (settings_page, 2),
    (experimental_page, 2),
]


@pytest.mark.parametrize(
    ("page", "managers"), PAGES, ids=[f"{page.__name__}-{n}" for page, n in PAGES]
)
def test_a_change_shows_at_once_on_every_open_page_and_leaves_nothing_behind(
    shop: dict[str, list[FleetAgentStatus]], page: Go, managers: int
) -> None:
    """The page open while the names change is the page an app started with them draws, and back
    in Plain it is what it was, line for line."""
    if managers < 2:
        shop[PID] = [owned("coder-cart", "coder", None, minute=1)][: 1 - managers]
        if managers:
            shop[PID] = [row for row in rows() if row.agent.manager == "docs"]
    drawn: dict[str, list[str]] = {}

    async def switching(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        await page(pilot)
        drawn["plain"] = await still(pilot)
        for theme in ("family", PLAIN):
            ui = settings_service.set_names(theme)
            app.post_message(UiSettingsChanged(ui))
            drawn["back" if theme == PLAIN else "live"] = await still(pilot)

    async def fresh(pilot: Pilot[None]) -> None:
        await page(pilot)
        drawn["fresh"] = await still(pilot)

    seats = SEATS[:managers]
    run(switching, seats=seats)
    settings_service.set_names("family")
    run(fresh, seats=seats)
    assert drawn["live"] == drawn["fresh"]
    assert drawn["back"] == drawn["plain"] != drawn["live"]


@pytest.mark.usefixtures("shop")
def test_another_theme_of_colours_labels_nothing_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only names that changed are written again. A tab given its own label once more draws its
    underline from nothing: seen in a picture, on every change of the colours."""
    ran: list[str] = []
    real = ProjectView._names_changed

    def counted(view: ProjectView) -> None:
        ran.append("ran")
        real(view)

    monkeypatch.setattr(ProjectView, "_names_changed", counted)

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        await open_project(pilot)
        app.theme = next(name for name in app.available_themes if name != app.theme)
        await still(pilot)
        ran.append("names")
        app.post_message(UiSettingsChanged(settings_service.set_names("family")))
        await still(pilot)

    run(go)
    assert ran == ["names", "ran"]


def test_bossmans_row_tab_and_button_say_its_name_and_its_page_the_role(
    shop: dict[str, list[FleetAgentStatus]],
) -> None:
    seen: dict[str, str] = {}

    async def go(pilot: Pilot[None]) -> None:
        await bossman_page(pilot)
        seen["page"] = "\n".join(await still(pilot))

    async def runs(pilot: Pilot[None]) -> None:
        row = row_of(fleet_app(pilot), BOSSMAN)
        seen["row"], seen["label"] = text_of(row), row.status.agent.label

    settings_service.set_names("family")
    run(go)
    assert "Start Mom" in seen["page"]
    assert any(line.split("│")[-1].split()[:1] == ["Mom"] for line in seen["page"].split("\n")), (
        "its tab"
    )
    assert "Bossman talks to all of shop's managers for you." in seen["page"]
    shop[PID] = [*rows(), owned(BOSSMAN, BOSSMAN, None, "waiting", minute=9)]
    run(runs)
    assert " Mom " in seen["row"] and seen["label"] == BOSSMAN


# --- where the plain name stays ---------------------------------------------------------------


LONG = {"bossman": "The Big Boss of Shop", "manager": "Minister of the Shop"}
WIDE = {"bossman": "\u5e97" * 10, "manager": "\u9577" * 10}


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("size", [(80, 24), (160, 48)], ids=["80x24", "160x48"])
def test_the_add_button_covers_no_tab_however_long_the_names_are(size: tuple[int, int]) -> None:
    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        view = await open_project(pilot)
        add = view.query_one("#add-manager", Button)
        whole = f"{icons.SPAWN_ICON} Add manager"
        assert (str(add.label), add.tooltip) == (whole, None)
        picks = [(theme, None) for theme in THEMES] + [(OWN, LONG), (OWN, WIDE), (PLAIN, None)]
        for theme, own in picks:
            settings_service.set_names(theme, own)
            app.post_message(UiSettingsChanged(settings_service.ui_settings()))
            await still(pilot)
            tabs = [view.get_tab(name) for name in ("tab-bossman", "tab-board", "tab-settings")]
            last = max(tab.region.right for tab in tabs) - 1  # the space after its word
            assert add.region.x >= last, (theme, own, str(add.label))
            assert add.region.right <= view.region.right, (theme, own, str(add.label))
            assert add.region.width == cell_len(str(add.label)) + 2, (theme, own)
            said = shown_names.said("manager")
            if str(add.label) == f"{icons.SPAWN_ICON} Add {said}":
                assert add.tooltip is None
            else:
                assert size == (80, 24) and theme != PLAIN, (theme, str(add.label))
                assert add.tooltip == f"Add {said}"
        assert str(add.label) == whole

    run(go, seats=SEATS, size=size)


@pytest.mark.usefixtures("shop")
def test_a_question_before_a_stop_says_the_plain_role() -> None:
    seen: list[str] = []

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        app.push_screen(StopManagerScreen("docs", Leaves(("coder-cart",), 1, wrapping=False)))
        seen.append("\n".join(await still(pilot)))

    settings_service.set_names("family")
    run(go)
    dialog = seen[0]
    assert "manager" in dialog.lower() and "docs" in dialog


BULK: tuple[fleet_service.BulkAction, ...] = ("stop", "pause", "restart", "resume")


def plan_of(
    action: fleet_service.BulkAction, agents: Sequence[FleetAgentStatus]
) -> fleet_service.BulkPlan:
    where = ProjectInfo(id=PID, root=Path("/w/shop"))
    return fleet_service.BulkPlan(
        action,
        managers_only=False,
        rows=tuple(fleet_service.BulkRow(where, row) for row in agents),
        projects=(where,),
    )


@pytest.mark.parametrize("action", BULK)
def test_a_question_that_ends_or_changes_agents_lists_each_by_its_label_and_role(
    action: fleet_service.BulkAction,
) -> None:
    """*Stop every running agent?* and its pause, restart and resume twins: each row is what the
    fleet has, in every theme, and no two agents read the same where a manager is called what
    another is labelled."""
    agents = [*rows(), status(PID, "bossman", BOSSMAN, "waiting")]
    plan = plan_of(action, agents)
    plain = [row_text(action, row).plain for row in plan.rows]
    assert len(set(plain)) == len(plain)
    for agent, line in zip(agents, plain, strict=True):
        assert line.startswith(f"{agent.agent.label} · {agent.agent.role} · ")
    for theme in CHOICES:
        shown_names.draw(names_of(theme, {"manager": "api", "coder": "Bix"}))
        assert [row_text(action, row).plain for row in plan.rows] == plain, theme


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("action", BULK)
def test_the_open_question_shows_no_name_a_person_picked(
    monkeypatch: pytest.MonkeyPatch, action: fleet_service.BulkAction
) -> None:
    seen: list[str] = []

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        monkeypatch.setattr(fleet_service, "bulk_plan", lambda *_, **__: plan_of(action, rows()))
        app.push_screen(ConfirmBulk(action))
        await settle(app)
        dialog = app.screen.query_one("#bulk-box")
        lines = await still(pilot)
        box = dialog.region
        seen.extend(line[box.x : box.right] for line in lines[box.y : box.bottom])

    settings_service.set_names("family")
    run(go, size=(140, 48))
    dialog = "\n".join(seen)
    assert "manager · manager · " in dialog and "coder · coder · " in dialog
    assert not [name for name in THEMES["family"].names if name in dialog]


def _draws_names(node: ast.ClassDef) -> bool:
    return any(
        (isinstance(each, ast.Name) and each.id in ("names", "row_name")) for each in ast.walk(node)
    )


def test_no_other_dialog_says_a_name_but_the_ones_that_start_an_agent() -> None:
    """Each dialog of the app that draws a role's name, listed: two that start an agent, the help,
    and the menu under a row, whose title is that row's. A question that ends or changes one is
    none of them, and its module does not know the names."""
    ui = Path(shown_names.__file__).parent
    found = set()
    for path in ui.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ClassDef) and _draws_names(node):
                bases = [ast.unparse(base) for base in node.bases]
                if any("Screen" in base or "_Dialog" in base for base in bases):
                    found.add(node.name)
    assert found == {"SpawnDialog", "AddManagerScreen", "HelpScreen", "AgentMenu"}
    for asks in ("stop.py", "fresh.py", "confirm_action.py", "quit_menu.py", "views/fleet_bulk.py"):
        assert "aisquare.cli.ui import names" not in (ui / asks).read_text(encoding="utf-8")
        assert "icons, names" not in (ui / asks).read_text(encoding="utf-8")


@pytest.mark.usefixtures("shop")
def test_the_menu_under_a_row_is_titled_as_the_row_is() -> None:
    seen: dict[str, str] = {}

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        for label in ("manager", "coder-cart", "tester"):
            row = row_of(app, label)
            app.post_message(OpenAgentMenu(PID, row.status.agent.id, row.region))
            await settle(app)
            assert isinstance(app.screen, AgentMenu)
            seen[label] = str(app.screen.query_one("#agent-menu-title", Static).render())
            await pilot.press("escape")
            await settle(app)

    settings_service.set_names("family")
    run(go)
    assert seen == {"manager": "Big Sis", "coder-cart": "coder-cart", "tester": "Baby"}


def test_with_no_manager_to_ask_the_tab_is_called_what_it_is_called(
    script: dict[str, list[FleetAgentStatus]], tmp_path: Path
) -> None:
    seed(tmp_path, (PID, "shop", None))
    script[PID] = []
    told: list[str] = []

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        said = toast_log.record(app)
        app.post_message(
            DoctorView.AskManager(DoctorCheck(name="disk", status="fail", detail="full"), None)
        )
        await settle(app)
        told.extend(said)

    settings_service.set_names("family")
    run(go, seats=SEATS[:1])
    assert told == ["no manager runs to ask — start one from a project's Big Sis tab"]


def test_a_row_keeps_its_label_while_another_agent_is_called_what_its_role_is(
    shop: dict[str, list[FleetAgentStatus]],
) -> None:
    """A person calls managers *api*, and one manager is labelled so: its row alone says api. The
    other says manager until that one is gone, then its role's name; the tab says it all along."""
    seen: dict[str, Any] = {}
    shop[PID].append(status(PID, "bossman", BOSSMAN, "waiting"))

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        view = await open_project(pilot)
        seen["both"] = [text_of(row_of(app, label)) for label in ("manager", "api", "bossman")]
        seen["tab"] = str(view.get_tab("tab-manager").label)
        shop[PID] = [row for row in shop[PID] if row.agent.label not in ("api", "coder-cart")]
        app.refresh_data()
        await settle(app)
        seen["alone"] = [text_of(row_of(app, label)) for label in ("manager", "bossman")]

    settings_service.set_names(OWN, {"manager": "Api", "bossman": "coder cart"})
    run(go)
    manager, api, bossman = seen["both"]
    assert " manager " in manager and "Api" not in manager
    assert " api " in api and "manager" not in api
    assert "Bossman" in bossman and "coder cart" not in bossman
    assert seen["tab"] == "Api"
    manager, bossman = seen["alone"]
    assert " Api " in manager and "coder cart" in bossman


# --- the setting ------------------------------------------------------------------------------


@pytest.mark.usefixtures("shop")
def test_choosing_a_theme_saves_it_draws_it_at_once_and_ctrl_z_puts_the_one_before_back() -> None:
    seen: dict[str, Any] = {}

    def now(app: FleetApp) -> tuple[str, str]:
        return load_config().ui.names, text_of(row_of(app, "manager")).split()[2]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        told = toast_log.record(app)
        assert not paths.config_path().exists(), "drawing the default writes nothing"
        select = await choose(pilot, "space")
        seen["space"] = now(app)
        await choose(pilot, "rides")
        seen["rides"] = now(app)
        select.focus()
        await pilot.press("ctrl+z")
        await settle(app)
        seen["undone"] = (*now(app), select.value)
        seen["told"] = [said for said in told if said.startswith("Saved")]

    run(go)
    assert seen["space"] == ("space", "Planet") and seen["rides"] == ("rides", "Car")
    assert seen["undone"] == ("space", "Planet", "space")
    assert seen["told"] == [
        "Saved Names: Space · Undo: ctrl+z",
        "Saved Names: Rides · Undo: ctrl+z",
    ]


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("size", [(160, 48), (80, 24)], ids=["wide", "80x24"])
def test_the_list_shows_every_theme_with_its_six_names(size: tuple[int, int]) -> None:
    """Whole, at 80x24 too: no name is cut in two, and each line under a theme is set in. Typing
    finds a theme, as in every other list."""
    seen: dict[str, str] = {}

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        select = await names_select(pilot)
        select.focus()
        await pilot.press("enter")
        await settle(app)
        overlay = select.query_one(SelectOverlay)
        room = overlay.scrollable_content_region.width
        for theme, option in zip(CHOICES, overlay.options, strict=True):
            seen[theme] = str(option.prompt)
            assert max(map(len, seen[theme].split("\n"))) <= room, seen[theme]
        await pilot.press("f", "a", "m")
        seen["typed"] = str(overlay.highlighted)
        await pilot.press("enter")
        await settle(app)

    run(go, size=size)
    for theme in CHOICES:
        title, *under = seen[theme].split("\n")
        assert title == THEME_TITLES[theme] + (" (default)" if theme == PLAIN else "")
        assert under and all(line[:2] == "  " and line[2] != " " for line in under), under
        if theme == OWN:
            continue
        for name in THEMES[theme].names:
            assert any(name in line for line in under), (name, under)
    assert seen["typed"] == str(CHOICES.index("family"))
    assert load_config().ui.names == "family"


@pytest.mark.usefixtures("shop")
def test_your_own_asks_for_the_names_and_nothing_changes_until_they_are_saved() -> None:
    seen: dict[str, Any] = {}

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        select = await choose(pilot, "family")
        select.value = OWN
        await settle(app)
        assert isinstance(app.screen, OwnNamesScreen)
        seen["asked"] = load_config().ui.names
        fields = {role: app.screen.query_one(f"#own-name-{role}", Input) for role in ROLES}
        seen["shows"] = [(field.value, field.placeholder) for field in fields.values()]
        await pilot.press("escape")
        await settle(app)
        seen["cancelled"] = (load_config().ui.names, select.value)

        select.value = OWN
        await settle(app)
        for role, name in {**OWN_ONES, "tester": "Pip"}.items():
            app.screen.query_one(f"#own-name-{role}", Input).value = name
        await pilot.click("#own-names-save")
        await settle(app)
        line = app.screen.query_one("#own-names-status", Static)
        seen["refused"] = (line.display, str(line.render()), app.focused.id if app.focused else "")
        app.screen.query_one("#own-name-tester", Input).value = OWN_ONES["tester"]
        await settle(app)
        seen["quiet"] = line.display
        await pilot.press("enter")
        await settle(app)
        ui = load_config().ui
        seen["saved"] = (ui.names, load_config().called.names, select.value)
        seen["row"] = text_of(row_of(app, "tester")), text_of(row_of(app, "reviewer"))
        button = app.query_one(f"#{OWN_NAMES_BUTTON}", Button)
        seen["again"] = button.region.height
        select.focus()
        await pilot.press("ctrl+z")
        await settle(app)
        ui = load_config().ui
        seen["undone"] = (ui.names, ui.own_names.model_dump(), select.value, button.region.height)

    run(go)
    assert seen["asked"] == "family", "nothing is saved before the form is"
    assert seen["shows"] == [("", name) for name in THEMES[PLAIN].names]
    assert seen["cancelled"] == ("family", "family")
    assert seen["refused"] == (True, "Manager and Tester cannot both be Pip.", "own-name-tester")
    assert seen["quiet"] is False
    assert seen["saved"] == (OWN, OWN_ONES, OWN)
    tester, reviewer = seen["row"]
    assert " Momo " in tester and " reviewer " in reviewer, "an empty one keeps the plain name"
    assert seen["again"] == 1
    assert seen["undone"] == ("family", dict.fromkeys(ROLES, ""), "family", 0)


@pytest.mark.usefixtures("shop")
def test_a_file_that_cannot_be_written_puts_the_choice_back_and_says_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def refuses(*_a: object, **_kw: object) -> None:
        raise OSError("the disk is full")

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        told = toast_log.record(app)
        select = await names_select(pilot)
        monkeypatch.setattr(settings_service, "set_names", refuses)
        select.value = "family"
        await settle(app)
        seen["after"] = (select.value, " manager " in text_of(row_of(app, "manager")))
        seen["told"] = [said for said in told if "the disk is full" in said]

    run(go)
    assert seen["after"] == (PLAIN, True) and len(seen["told"]) == 1


@pytest.mark.usefixtures("shop")
def test_a_theme_changes_no_icon() -> None:
    drawn: dict[str, list[str]] = {}

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        for theme in THEMES:
            app.post_message(UiSettingsChanged(settings_service.set_names(theme)))
            await settle(app)
            drawn[theme] = [
                mark
                for row in app.sidebar.query(AgentRow)
                for mark in text_of(row)
                if mark in marks
            ]

    marks = {icons.role_icon(role) for role in ROLES if role != "bossman"}
    run(go)
    assert len(drawn) == len(THEMES) and len(drawn[PLAIN]) == 8, drawn[PLAIN]
    assert all(found == drawn[PLAIN] for found in drawn.values())


@pytest.mark.usefixtures("shop")
def test_a_role_is_picked_and_set_by_its_name_with_the_role_beside_it() -> None:
    """The spawn dialog and the roles' settings are by role: the role is said too, and what is
    started is the role."""
    seen: dict[str, Any] = {}

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected("experimental"))
        await settle(app)
        seen["box"] = str(app.query_one(CaptainToggle).query_one("#captain-toggle").label)  # type: ignore[attr-defined]
        await pilot.press("escape")
        app.post_message(SpawnAgent())
        await settle(app)
        assert isinstance(app.screen, SpawnDialog)
        role = app.screen.query_one("#spawn-role", Select)
        seen["roles"] = [str(prompt) for prompt, _value in role._options]
        seen["values"] = [value for _prompt, value in role._options]

    settings_service.set_names("family")
    run(go)
    assert seen["box"] == "Grandma (captain)"
    assert "Kid (coder)" in seen["roles"] and "Baby (tester)" in seen["roles"]
    assert "coder" in seen["values"] and "Kid" not in seen["values"]
