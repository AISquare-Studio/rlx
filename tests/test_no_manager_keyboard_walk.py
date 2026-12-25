"""NM2: whatever the Manager tab shows next, the keyboard is never with nobody.

The rule, as a whole and not case by case: after any change of what the tab shows, the keyboard is
in the pane of the agent shown, on the page's tabs, or in the field the person is typing in; and in
the pane whenever the agent shown is the one the person was with. With nobody it is where the app's
own keys are live, and the ``q`` of a sentence typed at an agent quit rlx (#147). And what is typed
or pasted reaches the agent the person chose, or no one.

A random walk over what changes the tab, theirs (a press of its buttons, a dialog, another project,
another window) and everybody else's (an agent ends, a manager comes), with ``q`` and a paste after
each step. The fleet is a stand-in that changes its rows as the service does. A walk that fails
says its seed and its steps.
"""

from __future__ import annotations

import random
import threading
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from textual import events
from textual.pilot import Pilot
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Tabs

from aisquare.cli.ui import agent_menu as agent_menu_module
from aisquare.cli.ui.confirm_action import ConfirmActionScreen
from aisquare.cli.ui.sidebar import ProjectTitle
from aisquare.cli.ui.terminal import TerminalPane
from aisquare.cli.ui.views import agent as agent_view_module
from aisquare.cli.ui.views.agent import AgentView, MoveOffer
from aisquare.cli.ui.views.project import ManagerTab
from aisquare.models import FleetAgent, FleetAgentStatus
from aisquare.services import fleet as fleet_service
from aisquare.services import settings as settings_service
from tests import test_no_manager_shows_an_agent as suite
from tests.pane_harness import FakePane, FakeTmux, bracketed_paste, post_terminal_input
from tests.test_no_manager_shows_an_agent import agent, focused, open_project, until
from tests.test_ui_shell import (
    Script,
    card_for,
    drive,
    ended,
    fleet_app,
    refreshed,
    settle,
    stop_buttons_laid_out,
    to_the_sidebar,
)

no_real_tmux = suite.no_real_tmux
script = suite.script
tmux = suite.tmux
alpha = suite.alpha

AGENTS = ("coder-1", "coder-2", "tester-1")
STEPS = 12
OVER = ("exited", "paused")


class StandIn:
    """The project's fleet: its rows, and the service's calls that change them."""

    def __init__(self, script: Script, tmux: FakeTmux) -> None:
        self.script, self.tmux = script, tmux
        self.rows: dict[str, FleetAgentStatus] = {}
        self.made = 0
        self.whose: dict[str, str] = {}
        """Each pane's agent, by its label."""
        self.asks = True
        """Whether Restart and Pause ask first."""
        self.go_on = threading.Event()
        """Clear, a call that starts or ends an agent has begun and not answered."""
        self.go_on.set()

    def put(self, label: str, state: str = "working") -> FleetAgent:
        """A new row of ``label``, in a new pane."""
        self.made += 1
        row = agent(label, state, minute=self.made)
        new = {"id": f"agt_a_{label}_{self.made}", "pane_id": f"%{100 + self.made}"}
        made = row.agent.model_copy(update=new)
        self.tmux.panes[new["pane_id"]] = FakePane(screen=[f"the screen of {label}"] * 24)
        self.whose[new["pane_id"]] = label
        self.rows[label] = row.model_copy(update={"agent": made})
        self.write()
        return made

    def turn(self, label: str, state: str) -> FleetAgent:
        """The row of ``label`` as it is once in ``state``."""
        row = self.rows[label]
        now = ended(row.agent) if state in OVER else row.agent
        self.rows[label] = row.model_copy(update={"agent": now, "state": state})
        self.write()
        return now

    def write(self) -> None:
        self.script["prj_a"] = list(self.rows.values())

    def alive(self, label: str) -> bool:
        return label in self.rows and self.rows[label].state not in OVER

    # what the UI calls, off its thread

    def restart(self, project: Any, label: str, **_: Any) -> fleet_service.RestartReceipt:
        old = self.turn(label, "exited")
        self.go_on.wait(20)
        return fleet_service.RestartReceipt(old, self.put(label), True, True, "asq-amber-otter")

    def switch(self, project: Any, label: str, **_: Any) -> fleet_service.SwitchReceipt:
        old = self.turn(label, "exited")
        self.go_on.wait(20)
        return fleet_service.SwitchReceipt(old, self.put(label), 1, 3, True, "asq-amber-otter")

    def end(self, state: str) -> Callable[..., fleet_service.StopReceipt]:
        def call(
            project: Any, label: str, *, grace: float = 5.0, **_: Any
        ) -> fleet_service.StopReceipt:
            self.go_on.wait(20)
            return fleet_service.StopReceipt(self.turn(label, state), [])

        return call

    def spawn(self, project: Any, role: str, **_: Any) -> fleet_service.SpawnReceipt:
        self.go_on.wait(20)
        return fleet_service.SpawnReceipt(self.put(role), None, "asq-amber-otter")

    def manager_of(self, project: Any) -> FleetAgent | None:
        here = project.id == "prj_a" and self.alive("manager")
        return self.rows["manager"].agent if here else None

    def status_of(self, row: FleetAgent) -> FleetAgentStatus:
        return next(status for status in self.rows.values() if status.agent.id == row.id)


@pytest.fixture
def fleet(monkeypatch: pytest.MonkeyPatch, script: Script, tmux: FakeTmux) -> StandIn:
    made = StandIn(script, tmux)
    for name in ("restart", "switch", "spawn", "manager_of", "status_of"):
        monkeypatch.setattr(fleet_service, name, getattr(made, name))
    monkeypatch.setattr(fleet_service, "pause_agent", made.end("paused"))
    monkeypatch.setattr(fleet_service, "stop", made.end("exited"))
    monkeypatch.setattr(settings_service, "asks_first", lambda kind: kind == "stop" or made.asks)

    def offer(status: FleetAgentStatus) -> MoveOffer | None:
        limited = status.state == "limited"
        return MoveOffer(ref="claude-code:3", name="spare", left=80.0) if limited else None

    monkeypatch.setattr(agent_view_module, "move_offer", offer)
    monkeypatch.setattr(agent_menu_module, "move_offer", offer)
    return made


class Walk:
    def __init__(self, pilot: Pilot[None], fleet: StandIn, seed: int) -> None:
        self.pilot, self.app, self.fleet = pilot, fleet_app(pilot), fleet
        self.rng = random.Random(seed)
        self.chosen: str | None = None
        """The label the person types at: whose pane they clicked, or whose button they pressed."""
        self.steps: list[str] = [f"seed {seed}"]
        self.looked = 0
        """How often the rule was looked at."""
        self.tab: ManagerTab

    # --- the rule ---------------------------------------------------------------------------

    def pane(self) -> TerminalPane | None:
        """The pane on the tab, whichever agent's."""
        if self.tab.status is not None:
            return self.tab.query_one("#manager-pane", TerminalPane)
        return None if self.tab.beside is None else self.tab.beside.pane

    def shown(self) -> str | None:
        status = self.tab.status or (self.tab.beside.status if self.tab.beside else None)
        return None if status is None else status.agent.label

    async def holds(self) -> None:
        """The rule, then ``q`` and a paste."""
        self.looked += 1
        await settle(self.app)
        said, main = " / ".join(self.steps), self.app.screen_stack[0]
        assert self.app.is_running, said
        at, pane = main.focused, self.pane()
        assert at is not None and (at is pane or isinstance(at, Tabs)), (at, said)
        if self.app.screen is main and pane is not None and self.shown() == self.chosen:
            assert at is pane, ("its agent is there, and it is not with it", said)
        self.fleet.tmux.input.clear()
        await self.pilot.press("q")
        post_terminal_input(self.app, bracketed_paste("pasted"))
        await settle(self.app)
        assert self.app.is_running, f"q quit rlx: {said}"
        sent = [call for call in self.fleet.tmux.input if call[0] in ("send-keys", "paste-buffer")]
        heard = [self.fleet.whose[call[1]] for call in sent]
        there = self.app.screen is main and pane is not None and at is pane and pane.pane_id
        assert heard == ([self.chosen] * 2 if there else []), (heard, self.chosen, said)

    async def frame(self) -> None:
        await refreshed(self.app)

    # --- everybody else's changes --------------------------------------------------------------

    def change(self, *, but: str | None = None) -> None:
        """An agent, or the manager, ends, is paused, meets its limit, or comes back."""
        label = self.rng.choice([name for name in ("manager", *AGENTS) if name != but])
        if self.fleet.alive(label):
            state = self.rng.choice(["exited", "paused", "limited", "working"])
            self.fleet.turn(label, state)
        else:
            state = "back"
            self.fleet.put(label)
        self.steps.append(f"{label} {state}")

    async def changed(self) -> None:
        self.change()

    async def changed_under_a_dialog(self) -> None:
        self.steps.append("a dialog")
        await self.app.push_screen(ModalScreen())
        for _ in range(self.rng.randint(1, 2)):
            self.change()
            await self.frame()
            await self.holds()
        self.app.pop_screen()
        self.steps.append("closed")

    async def changed_behind_another_window(self) -> None:
        self.steps.append("another window")
        self.app.post_message(events.AppBlur())
        await settle(self.app)
        for _ in range(self.rng.randint(0, 2)):
            self.change()
            await self.frame()
        self.app.post_message(events.AppFocus())
        self.steps.append("back")

    async def changed_while_a_field_is_typed_in(self) -> None:
        """The card's rename: the keyboard stays in it whatever the tab does."""
        self.steps.append("a rename")
        await to_the_sidebar(self.app)
        await self.pilot.click(card_for(self.app, "prj_a").query_one(ProjectTitle))
        await self.pilot.press("f2")
        await settle(self.app)
        field = focused(self.app)
        assert isinstance(field, Input), self.steps
        for _ in range(2):
            self.change()
            await self.frame()
            before = field.value
            await self.pilot.press("q")
            await settle(self.app)
            assert focused(self.app) is field and field.value.count("q") == before.count("q") + 1, (
                focused(self.app),
                self.steps,
            )
        await self.pilot.press("escape")
        await self.clicked()

    # --- the person's -------------------------------------------------------------------------

    async def clicked(self) -> None:
        """Into the pane shown, or onto the tabs with none."""
        await settle(self.app)
        pane = self.pane()
        if pane is None or pane.pane_id is None:
            self.app.query_one("#project-prj_a").query(Tabs).first().focus()
        else:
            await self.pilot.click(pane, offset=(5, 5))
            self.chosen = self.fleet.whose[pane.pane_id]
        await settle(self.app)
        self.steps.append(f"in the pane of {self.chosen}" if pane else "on the tabs")

    async def another_project_and_back(self) -> None:
        self.steps.append("another project")
        await open_project(self.pilot, "prj_b")
        for _ in range(self.rng.randint(0, 2)):
            self.change()
            await self.frame()
        await open_project(self.pilot)
        await self.clicked()

    async def pressed(self) -> None:
        """A button the tab shows, clicked or with Enter, its box answered; while its call runs a
        frame lands, and somebody else may change something too."""
        await self.frame()
        view, buttons = self.tab.beside, ["#start-manager"]
        if view is not None:
            buttons += ["#agent-restart", "#agent-pause", "#agent-stop", "#agent-move"]
        offered = [
            button
            for name in buttons
            for button in self.tab.query(name).results(Button)
            if button.is_on_screen and button.focusable
        ]
        if not offered:
            return await self.clicked()
        button = self.rng.choice(offered)
        self.chosen = "manager" if view is None else view.status.agent.label
        if button.id == "start-manager":
            self.chosen = "manager"
        self.fleet.asks = self.rng.random() < 0.5
        self.steps.append(f"{button.id} for {self.chosen}{' asked' if self.fleet.asks else ''}")
        self.fleet.go_on.clear()
        try:
            await self.press(button)
            if button.id == "agent-stop":
                await until(self.app, lambda: stop_buttons_laid_out(self.app))
                self.fleet.go_on.set()
                await self.pilot.press("enter")
            elif isinstance(self.app.screen, ConfirmActionScreen):
                await self.pilot.press("enter")
            await until(self.app, lambda: self.under_way(view) or self.fleet.go_on.is_set())
            if not self.fleet.go_on.is_set():
                for _ in range(self.rng.randint(0, 2)):
                    if self.rng.random() < 0.5:
                        self.change(but=self.chosen)
                    self.app.refresh_data()
                    await until(self.app, lambda: True)
                    await self.holds_meanwhile()
        finally:
            self.fleet.go_on.set()

    def under_way(self, view: AgentView | None) -> bool:
        start = self.tab.query_one("#start-manager", Button)
        return start.disabled or (view is not None and view.acting)

    async def press(self, button: Button) -> None:
        if self.rng.random() < 0.5:
            await self.pilot.click(button)
        else:
            button.focus()
            await self.pilot.press("enter")
        await self.pilot.pause()

    async def holds_meanwhile(self) -> None:
        """The rule while a call runs, whose worker :func:`settle` would wait for."""
        at, said = self.app.screen_stack[0].focused, " / ".join([*self.steps, "meanwhile"])
        assert at is not None and (at is self.pane() or isinstance(at, Tabs)), (at, said)
        await self.pilot.press("q")
        assert self.app.is_running, f"q quit rlx: {said}"

    async def go(self) -> None:
        for label in self.rng.sample(AGENTS, 2):
            self.fleet.put(label)
        if self.rng.random() < 0.5:
            self.fleet.put("manager")
        await self.frame()
        self.tab = await open_project(self.pilot)
        await self.clicked()
        steps: list[Callable[[], Awaitable[None]]] = [
            self.changed,
            self.changed,
            self.pressed,
            self.pressed,
            self.pressed,
            self.changed_under_a_dialog,
            self.changed_behind_another_window,
            self.changed_while_a_field_is_typed_in,
            self.another_project_and_back,
            self.clicked,
        ]
        for _ in range(STEPS):
            await self.rng.choice(steps)()
            if self.rng.random() < 0.7:  # else the next one comes before a frame has it
                await self.frame()
            await self.holds()


@pytest.mark.parametrize("seed", range(6))
def test_the_keyboard_is_never_with_nobody_whatever_the_tab_shows_next(
    fleet: StandIn, seed: int
) -> None:
    async def go(pilot: Pilot[None]) -> int:
        walk = Walk(pilot, fleet, seed)
        await walk.go()  # it looks at the rule after each step
        return walk.looked

    assert drive(go) >= STEPS
