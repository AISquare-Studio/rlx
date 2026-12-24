"""NM1: a project with no manager gives its Manager tab to an agent at work.

The tab was prose and a *Start manager* button whatever else the project ran. Now its first
active agent, in the sidebar's order, has the tab: the agent's own view (``AgentView``), under
one row that says there is no manager and keeps the button. Nothing at work, the tab is as it
was.

Driven in the real app over scripted rows, as ``test_ui_shell`` does; the panes are a fake tmux's
(``tests/pane_harness.py``), which records what reaches each agent.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from textual import events
from textual.geometry import Size
from textual.pilot import Pilot
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Static, Tabs

from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.confirm_action import ConfirmActionScreen
from aisquare.cli.ui.quit_menu import QuitProgress
from aisquare.cli.ui.sidebar import ProjectTitle, Sidebar
from aisquare.cli.ui.terminal import TerminalPane
from aisquare.cli.ui.views import agent as agent_view
from aisquare.cli.ui.views import project as project_view
from aisquare.cli.ui.views.agent import AgentView, MoveOffer
from aisquare.cli.ui.views.project import ManagerTab, stand_in
from aisquare.core import tmux as tmux_core
from aisquare.core.tmux import TmuxServer
from aisquare.models import FleetAgentStatus
from aisquare.services import delivery
from aisquare.services import fleet as fleet_service
from aisquare.services import settings as settings_service
from aisquare.services.captain import state as captain_state
from tests import test_ui_shell as ui_suite
from tests.pane_harness import FakePane, FakeTmux, bracketed_paste, post_terminal_input
from tests.test_ui_shell import (
    Script,
    card_for,
    drive,
    ended,
    fleet_app,
    refreshed,
    row_for,
    seed,
    settle,
    shown,
    status,
    to_the_sidebar,
)
from tests.ui_workers import settle_until, watch_until

# The tmux guard and the scripted listing of the UI suite (``no_real_tmux`` is autouse there).
no_real_tmux = ui_suite.no_real_tmux
script = ui_suite.script

SIZES = [(80, 24), (120, 40), (160, 48)]
PANES = {"reviewer-1": "%1", "coder-1": "%2", "coder-2": "%3", "manager": "%9"}


@pytest.fixture(autouse=True)
def tmux(monkeypatch: pytest.MonkeyPatch, no_real_tmux: list[tuple[str, ...]]) -> FakeTmux:
    """A pane per agent, each saying whose it is; what is asked is read by ``no_real_tmux``."""
    fake = FakeTmux(record=no_real_tmux)
    for label, pane_id in PANES.items():
        fake.panes[pane_id] = FakePane(screen=[f"the screen of {label}"] * 24)
    monkeypatch.setattr(tmux_core, "_tmux", fake)
    monkeypatch.setattr(TmuxServer, "binary", lambda self: "tmux")  # a machine without one
    return fake


@pytest.fixture(autouse=True)
def alpha(tmp_path: Path) -> None:
    seed(tmp_path, ("prj_a", "alpha", "amber-otter"), ("prj_b", "beta", "jade-lynx"))


def agent(label: str, state: str = "working", *, minute: int = 1, **kw: Any) -> FleetAgentStatus:
    made = status("prj_a", label, label.split("-")[0], state, minute=minute, **kw)
    row = made.agent.model_copy(update={"pane_id": PANES.get(label, "%8")})
    return made.model_copy(update={"agent": row})


async def open_project(pilot: Pilot[None], project_id: str = "prj_a") -> ManagerTab:
    app = fleet_app(pilot)
    await to_the_sidebar(app)
    await pilot.click(card_for(app, project_id).query_one(ProjectTitle))
    await settle(app)
    return app.query_one(f"#project-{project_id}").query_one(ManagerTab)


def beside(tab: ManagerTab) -> AgentView:
    assert tab.beside is not None, "the tab shows no agent"
    return tab.beside


def rows(app: FleetApp, widget: Widget) -> list[str]:
    """The text composited over ``widget``'s region, a row each: what the eye gets there."""
    strips = app.screen._compositor.render_full_update(simplify=True).strips
    region = widget.region
    return [
        "".join(strip.text for strip in strips[y])[region.x : region.right].rstrip()
        for y in range(region.y, region.bottom)
    ]


def focused(app: FleetApp) -> Widget | None:
    """Asked anew each time: mypy holds ``app.focused`` at what the last assert found."""
    return app.focused


def label_of(tab: ManagerTab) -> str | None:
    return None if tab.beside is None else tab.beside.status.agent.label


async def until(app: FleetApp, done: Callable[[], object]) -> None:
    """Settle until ``done``, a restart held meanwhile, and say so when it never was: the
    suite's own waits return quietly."""
    await settle_until(app, done, group="not-the-held-restart", timeout=10)
    assert done(), "never happened"


async def painted(app: FleetApp, pane: TerminalPane) -> None:
    await until(app, lambda: pane.frames > 0)


# --- what it looks like --------------------------------------------------------------------


@pytest.mark.parametrize("size", SIZES, ids=lambda size: f"{size[0]}x{size[1]}")
def test_the_agents_pane_has_the_tab_and_the_button_one_row_over_it(
    script: Script, size: tuple[int, int]
) -> None:
    script["prj_a"] = [agent("reviewer-1")]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        view = beside(tab)
        await painted(app, view.pane)
        strip, info, first, *_ = rows(app, tab)
        assert strip.split() == ["Start", "manager", "alpha", "has", "no", "manager", "yet"]
        assert "reviewer-1" in info and "Stop" in info and "Restart" in info
        assert first == "the screen of reviewer-1"
        button = tab.query_one("#start-manager", Button)
        assert button.region.height == 1 and button.region.x == tab.region.x + 1
        pane = view.pane.region
        assert (pane.width, pane.height) == (tab.region.width, tab.region.height - 2)
        assert pane.height >= 0.75 * app.size.height, "a major part of the screen"

    drive(go, size=size)


def test_a_long_project_name_is_cut_and_never_the_button(tmp_path: Path, script: Script) -> None:
    seed(tmp_path, ("prj_c", "a-repository-whose-name-is-longer-than-the-row", None))
    coder = agent("coder-1")
    row = coder.agent.model_copy(update={"project_id": "prj_c"})
    script["prj_c"] = [coder.model_copy(update={"agent": row})]

    async def go(pilot: Pilot[None]) -> None:
        tab = await open_project(pilot, "prj_c")
        strip, info, *_ = rows(fleet_app(pilot), tab)
        assert strip.startswith("  Start manager  a-repository-whose-name") and strip[-1] == "…"
        assert "coder-1" in info, "one row, not two"

    drive(go, size=(80, 24))


def test_with_no_agent_at_work_the_tab_is_the_empty_state_it_was(script: Script) -> None:
    """The prose, and the button at its own height with its margin, on the rows they had."""
    script["prj_a"] = [agent("reviewer-1", "exited", exit_status=0), agent("coder-1", "paused")]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        assert tab.beside is None and not tab.query(AgentView)
        said = rows(app, tab)
        assert said[0].strip() == "alpha has no manager yet."
        assert said[1].strip().startswith("Start one to task this project in prose: it plans")
        header, button = tab.query_one("#manager-header"), tab.query_one("#start-manager", Button)
        assert button.region.size == (16, 3) and button.region.x == tab.region.x + 1
        assert button.region.y == header.region.bottom + 1

    drive(go, size=(120, 40))


def test_the_first_frame_of_a_project_just_opened_is_already_the_agents(
    script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tab asks the service for a manager as it mounts, before the shell's frame reaches
    it: drawn from that answer alone, the empty state flashed by on every first open."""
    script["prj_a"] = [agent("reviewer-1")]
    prose: list[str] = []
    real = project_view.no_manager_text

    def recorded(project: Any, *args: Any, **kwargs: Any) -> Any:
        prose.append(project.id)
        return real(project, *args, **kwargs)

    monkeypatch.setattr(project_view, "no_manager_text", recorded)

    async def go(pilot: Pilot[None]) -> None:
        await open_project(pilot, "prj_b")
        assert "prj_b" in prose, "the premise: the prose is drawn where nothing is at work"
        assert label_of(await open_project(pilot)) == "reviewer-1"

    drive(go)
    assert "prj_a" not in prose


def test_a_manager_the_frame_lists_is_never_the_agent_beside_the_button(
    script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service says no manager (it answers apart from the frame): the tab opened on the
    manager's row as an agent's, under "no manager yet", until the frame's turn came."""
    manager = agent("manager", minute=0)
    script["prj_a"] = [manager, agent("coder-1")]
    assert stand_in([manager]) is None
    views: list[str] = []
    mounted = AgentView.on_mount

    def recorded(self: AgentView) -> None:
        views.append(self.status.agent.label)
        mounted(self)

    monkeypatch.setattr(AgentView, "on_mount", recorded)

    async def go(pilot: Pilot[None]) -> None:
        tab = await open_project(pilot)
        assert tab.query_one("#manager-pane", TerminalPane).pane_id == "%9"

    drive(go)
    assert views == []


@pytest.mark.parametrize(
    ("state", "said", "button"),
    [("exited", "alpha's manager exited (3)", "start"), ("paused", "is paused", "resume")],
)
def test_a_manager_that_stopped_keeps_its_words_and_its_way_back(
    script: Script, state: str, said: str, button: str
) -> None:
    """*Start manager* is refused beside a paused manager, so that one's button is *Resume*."""
    script["prj_a"] = [agent("manager", state, minute=0, exit_status=3), agent("coder-1")]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        assert label_of(tab) == "coder-1"
        assert said in rows(app, tab)[0]
        offered = {
            name: tab.query_one(f"#{name}-manager", Button).region.height
            for name in ("start", "resume")
        }
        assert offered == {"start": 0, "resume": 0, button: 1}

    drive(go)


def test_a_fleet_that_cannot_be_read_says_why_and_shows_no_agent_from_before(
    script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one-line header has no room for the reason, and the agents listed are an older read's."""
    script["prj_a"] = [agent("coder-1")]

    def unreadable(project: Any) -> Any:
        raise fleet_service.FleetUnavailable("tmux 3.1 is too old (need 3.2)")

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        assert label_of(tab) == "coder-1"
        monkeypatch.setattr(fleet_service, "manager_of", unreadable)
        tab.refresh_from_service()
        await settle(app)
        assert tab.beside is None
        assert "fleet unavailable: tmux 3.1 is too old (need 3.2)" in "\n".join(rows(app, tab))

    drive(go)


# --- which agent ---------------------------------------------------------------------------


def test_the_agent_is_the_first_active_one_in_the_sidebars_order() -> None:
    late, early = agent("coder-2", "waiting", minute=9), agent("coder-1", "working", minute=2)
    assert stand_in([late, early]) == early
    for state in ("attention", "limited", "unknown", "waiting"):
        first = agent("coder-1", state, minute=2)
        assert stand_in([late, first]) == first, state
    for state in ("exited", "lost", "paused"):
        assert stand_in([late, agent("coder-1", state, minute=2)]) == late, state
    held = early.model_copy(update={"state": "unknown", "held": True})
    assert stand_in([late, held]) == late, "its pane is another server's agent's"
    over = agent("coder-1", "working", minute=2, exit_status=0)
    assert stand_in([over]) is None and stand_in([]) is None


def test_the_agent_shown_stays_while_it_is_active_and_a_restart_keeps_its_place() -> None:
    first, second = agent("coder-1", minute=1), agent("coder-2", minute=2)
    assert stand_in([first, second], second.agent) == second, "no pane changes under a typist"
    again = agent("coder-2", minute=5)
    again = again.model_copy(
        update={"agent": again.agent.model_copy(update={"id": "agt_a_new", "label": "coder-2"})}
    )
    gone = agent("coder-2", "exited", minute=2, exit_status=0)
    assert stand_in([first, gone, again], second.agent) == again, "its label is the same agent"
    assert stand_in([first, gone], second.agent) == first


@pytest.mark.needs_captain
def test_the_captain_is_never_the_agent_of_its_homes_page(script: Script) -> None:
    """The home added as a project (D5) has the captain's row on its board: the captain's view
    is its own, with its own bar."""
    home = captain_state.home_project()
    captain = status(home.id, "captain", "captain", "waiting")
    coder = status(home.id, "coder-1", "coder", "working", minute=4)
    assert stand_in([captain]) is None
    assert stand_in([captain, coder]) == coder


# --- keys, focus and the guards -------------------------------------------------------------


def leased(pane_id: str) -> bool:
    server = TmuxServer(ui_suite.PRIVATE_SOCKET)
    return delivery.typing_lease(server, pane_id).exists()


def test_what_is_typed_reaches_the_agent_exactly_as_from_its_own_view(
    script: Script, tmux: FakeTmux
) -> None:
    """The same keys, a paste and an Enter in the agent's own view and on the tab: the same
    input at the same pane, and the typing lease every tell, nudge and key of the captain's
    and Remote's keeps off (``delivery.touch_typing_lease``)."""
    script["prj_a"] = [agent("reviewer-1"), agent("coder-1", minute=2)]

    async def typed(pilot: Pilot[None], pane: TerminalPane) -> list[tuple[str, ...]]:
        app = fleet_app(pilot)
        await painted(app, pane)
        pane.focus()
        await settle(app)
        assert focused(app) is pane
        lease = delivery.typing_lease(TmuxServer(ui_suite.PRIVATE_SOCKET), "%1")
        lease.unlink(missing_ok=True)
        pane._leased = None
        tmux.input.clear()
        await pilot.press("q", "x", "question_mark", "tab", "up", "shift+tab", "ctrl+c", "escape")
        post_terminal_input(app, bracketed_paste("two\nlines"))
        await pilot.press("enter")
        await settle(app)
        assert leased("%1") and not leased("%2")
        return [call for call in tmux.input if call[0] not in ("resize-window", "list-buffers")]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        await pilot.click(row_for(app, "agt_a_reviewer-1"))
        await settle(app)
        own_view = app.current_view()
        assert isinstance(own_view, AgentView)
        own = await typed(pilot, own_view.pane)
        here = await typed(pilot, beside(await open_project(pilot)).pane)
        assert len(own) >= 9 and here == own
        assert app.is_running, "q is the agent's, not the app's"

    drive(go)


def test_a_paste_with_the_keyboard_in_the_sidebar_reaches_the_agent_shown(
    script: Script, tmux: FakeTmux
) -> None:
    """#288's router counts live panes on screen: there is the one."""
    script["prj_a"] = [agent("reviewer-1")]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        await painted(app, beside(tab).pane)
        assert isinstance(focused(app), Sidebar)
        post_terminal_input(app, bracketed_paste("/Users/me/a file.png"))
        await settle(app)
        assert focused(app) is beside(tab).pane
        assert ("paste-buffer", "%1") in [call[:2] for call in tmux.input]

    drive(go)


def test_the_keyboard_reaches_the_button_and_the_pane_and_f12_leaves_it(script: Script) -> None:
    """Opening the project leaves the keyboard in the sidebar, as it does with a manager."""
    script["prj_a"] = [agent("reviewer-1")]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        assert isinstance(focused(app), Sidebar)
        stops = []
        for _ in range(6):
            await pilot.press("tab")
            stops.append(getattr(focused(app), "id", None))
        assert isinstance(app.query_one("#project-prj_a").query(Tabs).first(), Tabs)
        assert stops[1:] == [
            "start-manager", "agent-pause", "agent-stop", "agent-restart", "agent-pane",
        ]  # fmt: skip
        assert focused(app) is beside(tab).pane
        await pilot.press("f12")
        assert isinstance(focused(app), Sidebar)

    drive(go)


def test_back_from_the_agents_own_view_its_window_is_this_panes_size_again(
    script: Script, tmux: FakeTmux
) -> None:
    """The own view's pane is a few rows taller, and sizes the window to itself. This one sent
    the size it had sent before once only, and the agent kept drawing for the other."""
    script["prj_a"] = [agent("reviewer-1")]
    window = tmux.panes["%1"]

    async def sized(wanted: Size) -> None:
        await watch_until(lambda: (window.width, window.height) == wanted, timeout=5)
        assert (window.width, window.height) == wanted

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        size = beside(await open_project(pilot)).pane.content_size
        await sized(size)
        await pilot.click(row_for(app, "agt_a_reviewer-1"))
        await settle(app)
        own = app.current_view()
        assert isinstance(own, AgentView) and own.pane.content_size.height > size.height
        await sized(own.pane.content_size)
        await open_project(pilot)
        await sized(size)

    drive(go)


# --- what changes it -----------------------------------------------------------------------


def test_a_manager_that_starts_has_the_tab_at_once_and_none_of_the_agents_keys(
    script: Script, tmux: FakeTmux
) -> None:
    script["prj_a"] = [agent("reviewer-1")]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        beside(tab).pane.focus()
        await settle(app)
        script["prj_a"] = [agent("manager", minute=7), agent("reviewer-1")]
        await refreshed(app)
        await settle(app)
        manager = tab.query_one("#manager-pane", TerminalPane)
        assert tab.beside is None and not tab.query(AgentView)
        assert manager.pane_id == "%9" and manager.region.bottom == tab.region.bottom
        assert "manager" in rows(app, tab)[0] and "Start manager" not in "".join(rows(app, tab))
        assert isinstance(focused(app), Tabs), "not the manager's pane, nor the app's live keys"
        tmux.input.clear()
        await pilot.press("q", "x")
        await settle(app)
        assert app.is_running and not tmux.sent()

    drive(go)


@pytest.mark.parametrize("dialog", [False, True], ids=["in the open", "under a dialog"])
@pytest.mark.parametrize("others", [0, 1], ids=["alone", "an agent beside"])
@pytest.mark.parametrize("away", ["exited", "paused"])
def test_the_keyboard_waits_on_the_tabs_for_a_manager_that_comes_back(
    script: Script, tmux: FakeTmux, away: str, others: int, dialog: bool
) -> None:
    """A restart, *Restart agents* under its progress box, a kill rlx undoes: the manager's row
    ends, and a new one comes. The keyboard was in its pane. It went nowhere, where the app's
    keys are live, and the first ``q`` typed at the manager that was back quit the app. Nor does
    it wait on the button: the Enter of the sentence started a second manager."""
    rest = [agent("coder-1", minute=2)][:others]
    gone = agent("manager", away, exit_status=143 if away == "exited" else None)
    gone = gone.model_copy(update={"agent": ended(gone.agent, exit_status=143)})
    script["prj_a"] = [agent("manager"), *rest]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        main = app.screen
        pane = tab.query_one("#manager-pane", TerminalPane)
        pane.focus()
        await settle(app)
        if dialog:
            await app.push_screen(ModalScreen())
        script["prj_a"] = [gone, *rest]
        await refreshed(app)
        await settle(app)
        assert isinstance(main.focused, Tabs), "not the button, the agent beside it, nor nothing"
        assert (tab.beside is not None) is bool(others)
        row = agent("manager", minute=7)
        again = row.agent.model_copy(update={"id": "agt_a_again", "pane_id": "%8"})
        script["prj_a"] = [row.model_copy(update={"agent": again}), *rest]
        tmux.panes["%8"] = FakePane(screen=["the manager again"] * 24)
        await refreshed(app)
        await settle(app)
        if dialog:
            app.pop_screen()
            await settle(app)
        assert focused(app) is pane and pane.pane_id == "%8" and tab.beside is None
        tmux.input.clear()
        await pilot.press("q")
        await settle(app)
        assert app.is_running and tmux.sent() == [("-H", "71")]

    drive(go)


def test_the_button_starts_the_manager_from_over_the_agent(
    script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Enter on it, the keyboard's way, and the window is born the size the manager's pane
    will have (#149)."""
    running = agent("manager", minute=7)
    script["prj_a"] = [agent("reviewer-1")]
    sizes: list[tuple[int, int] | None] = []

    def spawn(project: Any, role: str, **kwargs: Any) -> fleet_service.SpawnReceipt:
        sizes.append(kwargs["size"])
        script["prj_a"] = [running, agent("reviewer-1")]
        return fleet_service.SpawnReceipt(running.agent, None, "asq-amber-otter")

    monkeypatch.setattr(fleet_service, "spawn", spawn)
    monkeypatch.setattr(
        fleet_service, "manager_of", lambda project: running.agent if sizes else None
    )
    monkeypatch.setattr(fleet_service, "status_of", lambda row: running)

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        tab.query_one("#start-manager", Button).focus()
        await pilot.press("enter")
        await settle(app)
        pane = tab.query_one("#manager-pane", TerminalPane)
        assert tab.beside is None and pane.pane_id == "%9", "at once, before the next frame"
        assert sizes == [pane.content_size]
        assert focused(app) is pane, "greyed while it starts, the button left it with nobody"

    drive(go)


def test_the_agent_stops_then_the_next_then_the_empty_state(script: Script, tmux: FakeTmux) -> None:
    """Nothing typed for the one that stopped reaches the next one, or the app's keys."""
    script["prj_a"] = [agent("reviewer-1"), agent("coder-1", minute=2)]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        first = beside(tab)
        first.pane.focus()
        await settle(app)
        script["prj_a"] = [agent("reviewer-1", "exited", exit_status=0), agent("coder-1", minute=2)]
        await refreshed(app)
        await settle(app)
        assert label_of(tab) == "coder-1" and tab.query(AgentView).nodes == [tab.beside]
        assert not first.is_attached, "the view left is removed, not kept"
        await painted(app, beside(tab).pane)
        assert "the screen of coder-1" in rows(app, tab)[2]
        assert isinstance(focused(app), Tabs)
        tmux.input.clear()
        await pilot.press("q", "x", "enter")
        await settle(app)
        assert app.is_running and not tmux.sent()
        script["prj_a"] = []
        await refreshed(app)
        await settle(app)
        assert tab.beside is None and "alpha has no manager yet." in rows(app, tab)[0]

    drive(go)


def test_another_project_and_back_is_the_same_view_of_the_same_agent(script: Script) -> None:
    """No flicker: the view is kept, its last rows with it, though a frame came meanwhile and
    an older agent was resumed, which sorts before it."""
    script["prj_a"] = [agent("coder-1", "paused", minute=0), agent("reviewer-1")]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        view = beside(tab)
        await painted(app, view.pane)
        await open_project(pilot, "prj_b")
        script["prj_a"] = [agent("coder-1", minute=0), agent("reviewer-1", "waiting")]
        await refreshed(app)
        assert (await open_project(pilot)) is tab and tab.beside is view
        assert "waiting" in shown(view.query_one("#agent-header", Static))
        assert "the screen of reviewer-1" in rows(app, tab)[2]

    drive(go)


@pytest.mark.parametrize("gone", ["reviewer-1", "manager"])
def test_a_paste_for_the_one_that_left_never_reaches_the_next(
    script: Script, tmux: FakeTmux, gone: str
) -> None:
    """A paste no widget took goes to the one live pane on screen (#288): the next agent's by
    then, and the Enter after it sent it. Until the person has been in that one's pane."""
    left = agent(gone, "exited", minute=0, exit_status=1)
    script["prj_a"] = [agent(gone, minute=0), agent("coder-1", minute=2)]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        pane = tab.query_one("#manager-pane", TerminalPane)
        await pilot.click(pane if gone == "manager" else beside(tab).pane, offset=(5, 5))
        script["prj_a"] = [left, agent("coder-1", minute=2)]
        await refreshed(app)
        await settle(app)
        assert label_of(tab) == "coder-1"
        tmux.input.clear()
        post_terminal_input(app, bracketed_paste("git push --force"))
        await pilot.press("enter")
        assert "not pasted: coder-1 is here now" in await ui_suite._toasts(app)
        assert isinstance(focused(app), Tabs), "the Enter started no manager"
        pasted = [call for call in tmux.input if call[0] in ("load-buffer", "paste-buffer")]
        assert not pasted and not tmux.sent()
        await pilot.click(beside(tab).pane, offset=(5, 5))
        await pilot.press("f12")
        assert isinstance(focused(app), Sidebar)
        post_terminal_input(app, bracketed_paste("ls"))
        await settle(app)
        assert ("paste-buffer", "%2") in [call[:2] for call in tmux.input], "the person's now"

    drive(go, notifications=True)


def test_opened_again_the_page_takes_a_paste_for_the_agent_it_shows(
    script: Script, tmux: FakeTmux
) -> None:
    """The person came to this agent: from the sidebar a file dropped is its own again (#288)."""
    script["prj_a"] = [agent("reviewer-1"), agent("coder-1", minute=2)]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        script["prj_a"] = [agent("coder-1", minute=2)]
        await refreshed(app)
        await settle(app)
        assert label_of(tab) == "coder-1" and isinstance(focused(app), Sidebar)
        await open_project(pilot, "prj_b")
        await open_project(pilot)
        tmux.input.clear()
        post_terminal_input(app, bracketed_paste("/Users/me/a file.png"))
        await settle(app)
        assert ("paste-buffer", "%2") in [call[:2] for call in tmux.input]

    drive(go)


@pytest.mark.parametrize("meanwhile", ["nothing", "restarted", "stopped"])
def test_back_from_another_window_the_keyboard_is_where_it_was(
    script: Script, tmux: FakeTmux, meanwhile: str
) -> None:
    """Textual holds the keyboard nowhere while another window is in front, and gives it back to
    the widget that had it: not to one removed meanwhile, and the next ``q`` quit the app."""
    other, again = agent("coder-1", minute=2), agent("reviewer-1", minute=6)
    new = again.agent.model_copy(update={"id": "agt_a_again", "pane_id": "%8"})
    tmux.panes["%8"] = FakePane(screen=["back again"] * 24)
    script["prj_a"] = [agent("reviewer-1"), other]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        view = beside(tab)
        view.pane.focus()
        await settle(app)
        app.post_message(events.AppBlur())
        await settle(app)
        assert focused(app) is None
        if meanwhile == "restarted":
            script["prj_a"] = [other, again.model_copy(update={"agent": new})]
        elif meanwhile == "stopped":
            script["prj_a"] = [other]
        await refreshed(app)
        await settle(app)
        assert focused(app) is None, "the other window has it"
        app.post_message(events.AppFocus())
        await settle(app)
        if meanwhile == "stopped":
            assert isinstance(focused(app), Tabs)
        else:
            assert focused(app) is beside(tab).pane
            assert (beside(tab) is view) is (meanwhile == "nothing")

    drive(go)


def test_the_wait_for_an_agent_outlasts_a_look_at_another_window(
    script: Script, tmux: FakeTmux
) -> None:
    """Back in front, Textual puts the keyboard on the tabs again: not the person's move."""
    row = agent("reviewer-1", minute=6)
    new = row.agent.model_copy(update={"id": "agt_a_again", "pane_id": "%8"})
    tmux.panes["%8"] = FakePane(screen=["back again"] * 24)
    script["prj_a"] = [agent("reviewer-1")]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        beside(tab).pane.focus()
        script["prj_a"] = []
        await refreshed(app)
        await settle(app)
        assert isinstance(focused(app), Tabs)
        for front in (False, True, False):
            app.post_message(events.AppFocus() if front else events.AppBlur())
            await settle(app)
        script["prj_a"] = [row.model_copy(update={"agent": new})]
        await refreshed(app)
        await settle(app)
        assert focused(app) is None
        app.post_message(events.AppFocus())
        await settle(app)
        assert focused(app) is beside(tab).pane

    drive(go)


# --- its own buttons, and the shell's --------------------------------------------------------


@pytest.fixture
def restart(monkeypatch: pytest.MonkeyPatch) -> Iterator[threading.Event]:
    """``fleet.restart`` held until the event is set; the new row is ``agt_a_again``."""
    go_on = threading.Event()

    def held(project: Any, label: str, **kwargs: Any) -> fleet_service.RestartReceipt:
        go_on.wait(20)
        old = agent(label).agent
        new = old.model_copy(update={"id": "agt_a_again", "pane_id": "%3"})
        return fleet_service.RestartReceipt(ended(old), new, True, True, "asq-amber-otter")

    monkeypatch.setattr(fleet_service, "restart", held)
    monkeypatch.setattr(
        "aisquare.cli.ui.views.agent.ask_first", lambda app, box, done: done()
    )  # the question is its own tests' business
    yield go_on
    go_on.set()


def test_its_restart_is_waited_for_and_the_keyboard_follows_it(
    script: Script, restart: threading.Event
) -> None:
    """While it runs, and for the one frame that may have been read before it ended, no other
    agent takes the tab; its new row does, with the keyboard, as its own view's has (#147)."""
    again = agent("coder-2", minute=6)
    row = again.agent.model_copy(update={"id": "agt_a_again", "label": "reviewer-1"})
    again = again.model_copy(update={"agent": row})
    other, gone = agent("coder-1", minute=2), agent("reviewer-1", "exited", exit_status=0)
    script["prj_a"] = [agent("reviewer-1"), other]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        view = beside(tab)
        await pilot.click(view.query_one("#agent-restart", Button))
        await until(app, lambda: view.acting)
        script["prj_a"] = [gone, other]  # stopped, its new row not written yet
        app.refresh_data()
        await until(app, lambda: view.status.state == "exited")
        assert tab.beside is view, "the view that waits for the restart's answer stays"
        assert isinstance(focused(app), Tabs), "greyed, the button left it with nobody (#147)"
        restart.set()
        await settle(app)
        assert not view.acting and tab.beside is view, "one frame without the new row is let by"
        script["prj_a"] = [gone, other, again]
        await refreshed(app)
        await settle(app)
        assert beside(tab).status.agent.id == "agt_a_again"
        assert focused(app) is beside(tab).pane

    drive(go)


@pytest.mark.parametrize(
    ("pressed", "asks", "others"),
    [
        ("restart", True, 1),
        ("restart", False, 1),
        ("restart", True, 0),
        ("pause", True, 1),
        ("pause", False, 1),
        ("move", False, 1),
        ("move", False, 0),
    ],
)
def test_a_button_pressed_on_the_tab_leaves_the_keyboard_with_its_agent_or_on_the_tabs(
    script: Script,
    tmux: FakeTmux,
    monkeypatch: pytest.MonkeyPatch,
    pressed: str,
    asks: bool,
    others: int,
) -> None:
    """The view greys its buttons while the call runs, the one just pressed with them, and
    Textual left the keyboard with nobody, or with the sidebar as the box closed: the ``q`` of
    what was typed next quit the app. An agent restarted or moved has it again; one paused has
    left, and it stays on the tabs."""
    if pressed == "move":
        offer = MoveOffer(ref="claude-code:3", name="spare", left=80.0)
        monkeypatch.setattr(agent_view, "move_offer", lambda status: offer)
    old = agent("reviewer-1", "limited" if pressed == "move" else "working")
    new = old.agent.model_copy(update={"id": "agt_a_again", "pane_id": "%8"})
    rest, off = [agent("coder-1", minute=2)][:others], ended(old.agent)
    tmux.panes["%8"] = FakePane(screen=["back again"] * 24)
    script["prj_a"] = [old, *rest]
    go_on = threading.Event()

    def answer(project: Any, label: str, **kwargs: Any) -> Any:
        go_on.wait(20)
        if pressed == "pause":
            script["prj_a"] = [old.model_copy(update={"agent": off, "state": "paused"}), *rest]
            return fleet_service.StopReceipt(off, [])
        script["prj_a"] = [*rest, FleetAgentStatus(agent=new, state="working")]
        if pressed == "move":
            return fleet_service.SwitchReceipt(off, new, 1, 3, True, "asq-amber-otter")
        return fleet_service.RestartReceipt(off, new, True, True, "asq-amber-otter")

    for name in ("restart", "pause_agent", "switch"):
        monkeypatch.setattr(fleet_service, name, answer)
    monkeypatch.setattr(settings_service, "asks_first", lambda kind: asks)

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        view = beside(tab)
        await pilot.click(view.query_one(f"#agent-{pressed}", Button))
        if asks:
            await until(app, lambda: isinstance(app.screen, ConfirmActionScreen))
            await pilot.press("enter")
        await until(app, lambda: view.acting)
        assert isinstance(focused(app), Tabs)
        await pilot.press("q")
        assert app.is_running
        go_on.set()
        await settle(app)
        await refreshed(app)
        await settle(app)
        tmux.input.clear()
        await pilot.press("q")
        await settle(app)
        assert app.is_running
        if pressed == "pause":
            assert label_of(tab) == "coder-1" and isinstance(focused(app), Tabs)
            assert not tmux.sent()
        else:
            assert beside(tab).status.agent.id == "agt_a_again"
            assert focused(app) is beside(tab).pane and tmux.sent() == [("-H", "71")]

    drive(go)


def test_back_in_the_window_while_a_restart_runs_the_keyboard_waits_for_its_end(
    script: Script, restart: threading.Event
) -> None:
    """Not into the pane of the agent being stopped, under the exit command typed there."""
    new = agent("reviewer-1", minute=6)
    row = new.agent.model_copy(update={"id": "agt_a_again", "pane_id": "%3"})
    script["prj_a"] = [agent("reviewer-1")]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        view = beside(tab)
        await pilot.click(view.query_one("#agent-restart", Button))
        await until(app, lambda: view.acting)
        for event in (events.AppBlur(), events.AppFocus()):
            app.post_message(event)
            await until(app, lambda: True)
        assert view.acting and isinstance(focused(app), Tabs)
        script["prj_a"] = [new.model_copy(update={"agent": row})]
        restart.set()
        await settle(app)
        await refreshed(app)
        await settle(app)
        assert beside(tab).status.agent.id == "agt_a_again"
        assert focused(app) is beside(tab).pane

    drive(go)


def test_a_restart_that_is_refused_leaves_the_keyboard_on_the_tabs(
    script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    script["prj_a"] = [agent("reviewer-1")]

    def refused(project: Any, label: str, **kwargs: Any) -> Any:
        raise fleet_service.FleetError("no room")

    monkeypatch.setattr(fleet_service, "restart", refused)
    monkeypatch.setattr(settings_service, "asks_first", lambda kind: False)

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        await pilot.click(beside(tab).query_one("#agent-restart", Button))
        await settle(app)
        assert label_of(tab) == "reviewer-1" and not beside(tab).acting
        assert isinstance(focused(app), Tabs)

    drive(go)


def test_a_restart_answered_with_a_manager_on_the_tab_is_not_remembered(
    script: Script, restart: threading.Event
) -> None:
    """The row it started was kept until the manager went: the tab opened on the first agent,
    and jumped to that one a frame later."""
    first = agent("coder-1", minute=0)
    script["prj_a"] = [agent("reviewer-1")]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        view = beside(tab)
        await pilot.click(view.query_one("#agent-restart", Button))
        await until(app, lambda: view.acting)
        script["prj_a"] = [agent("manager", minute=7)]
        app.refresh_data()
        await until(app, lambda: tab.beside is None)
        restart.set()
        await settle(app)
        again = agent("reviewer-1", minute=8)
        again = again.model_copy(
            update={"agent": again.agent.model_copy(update={"id": "agt_a_again"})}
        )
        script["prj_a"] = [first, again]
        for _ in range(2):
            await refreshed(app)
            assert label_of(tab) == "coder-1"

    drive(go)


def test_restart_agents_brings_the_same_agent_back_to_the_tab_with_the_keyboard(
    script: Script, tmux: FakeTmux
) -> None:
    """*Restart agents* (QR1) stops them all, then starts each again as a new row, under a box
    that says how far it is: another agent back first does not take the tab meanwhile."""

    def off(status: FleetAgentStatus) -> FleetAgentStatus:
        return status.model_copy(update={"agent": ended(status.agent)})

    def back(label: str, pane_id: str, minute: int) -> FleetAgentStatus:
        made = agent(label, minute=minute)
        new = {"id": f"agt_again_{label}", "pane_id": pane_id}
        return made.model_copy(update={"agent": made.agent.model_copy(update=new)})

    paused = [off(agent("reviewer-1", "paused")), off(agent("coder-1", "paused", minute=2))]
    script["prj_a"] = [agent("reviewer-1"), agent("coder-1", minute=2)]
    for pane_id in ("%21", "%22"):
        tmux.panes[pane_id] = FakePane(screen=["back again"] * 24)

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        beside(tab).pane.focus()
        await settle(app)
        await app.push_screen(QuitProgress("Restarting 2 agents", "Escape hides this."))
        for rows_now in (paused, [paused[0], back("coder-1", "%22", 8)]):
            script["prj_a"] = rows_now
            await refreshed(app)
            await settle(app)
            assert label_of(tab) == "reviewer-1"
        script["prj_a"] = [back("coder-1", "%22", 8), back("reviewer-1", "%21", 9)]
        app.pop_screen()
        await refreshed(app)
        await settle(app)
        assert beside(tab).status.agent.id == "agt_again_reviewer-1"
        assert focused(app) is beside(tab).pane and beside(tab).pane.pane_id == "%21"

    drive(go)


def test_a_manager_that_starts_during_its_restart_has_the_tab_and_the_answer_is_still_said(
    script: Script, restart: threading.Event
) -> None:
    """Removed at once, the view would have taken its worker with it: no toast, and an agent
    left to come back unsaid. It is hidden, and goes once it has heard."""
    script["prj_a"] = [agent("reviewer-1")]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        view = beside(tab)
        await pilot.click(view.query_one("#agent-restart", Button))
        await until(app, lambda: view.acting)
        script["prj_a"] = [agent("manager", minute=7), agent("reviewer-1")]
        app.refresh_data()
        await until(app, lambda: tab.beside is None)
        assert tab.query_one("#manager-pane", TerminalPane).display
        assert not view.display and view.is_attached and view.acting
        restart.set()
        assert "✓ restarted" in await ui_suite._toasts(app)
        await refreshed(app)
        await settle(app)
        assert not view.is_attached and not tab.query(AgentView)

    drive(go, notifications=True)


def test_a_restart_whose_row_never_comes_lets_the_next_agent_in(
    script: Script, restart: threading.Event
) -> None:
    script["prj_a"] = [agent("reviewer-1"), agent("coder-1", minute=2)]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        await pilot.click(beside(tab).query_one("#agent-restart", Button))
        script["prj_a"] = [agent("coder-1", minute=2)]
        restart.set()
        await settle(app)
        await refreshed(app)
        await settle(app)
        assert label_of(tab) == "coder-1"

    drive(go)


def test_stop_from_the_tab_stops_that_row_though_the_last_read_failed(
    script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A frame whose fleet read failed lists no agent, and Stop asked the open view (review of
    #240): the one on the tab is such a view."""
    script["prj_a"] = [agent("reviewer-1")]
    recorder = ui_suite.stopper(monkeypatch, agent("reviewer-1").agent)

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        assert app.snapshot is not None
        app.snapshot.agents["prj_a"] = []
        app.snapshot.notices["prj_a"] = "agents unavailable"
        await pilot.click(beside(tab).query_one("#agent-stop", Button))
        await until(app, lambda: ui_suite.stop_buttons_laid_out(app))
        await pilot.click("#stop-confirm")
        await settle(app)
        assert [call[-1] for call in recorder.calls] == ["agt_a_reviewer-1"]

    drive(go)


def test_the_rows_menu_acts_through_the_view_on_screen(
    script: Script, restart: threading.Event
) -> None:
    """Two views of one agent are open once its row was clicked too: the menu's Restart greys
    the buttons the person looks at, and its pane says nothing of going."""
    script["prj_a"] = [agent("reviewer-1")]

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        tab = await open_project(pilot)
        await pilot.click(row_for(app, "agt_a_reviewer-1"))
        await settle(app)
        own = app.current_view()
        assert isinstance(own, AgentView)
        app._agent_action(own.status, "restart")
        await until(app, lambda: own.acting)
        assert own.acting and not beside(tab).acting
        restart.set()
        await settle(app)
        await open_project(pilot)
        restart.clear()
        app._agent_action(own.status, "restart")
        await until(app, lambda: beside(tab).acting)
        assert beside(tab).acting and not own.acting

    drive(go)
