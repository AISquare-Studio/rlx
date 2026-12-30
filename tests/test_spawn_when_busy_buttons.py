"""AD1, review round 2 (finding 1): a person's other spawn buttons, held on a busy machine.

The Spawn dialog's own hold is in ``tests/test_spawn_when_busy.py``. An agent's *Restart* (its
view's header, its ⋯ menu) and Accounts ▸ *Adopt a conversation…* are a person's spawn
buttons too (the contract's point 2): each sends ``fleet.PersonsPress``, so auto admission reads
the machine afresh; held, the app says it as the dialog does, two plain lines with the numbers
dim under them (``busy_hold.BusyHoldScreen``), never the agents' text (``busy_floor = 3``,
``load5``, ``retry in 10 s``) in a red toast; and *Spawn anyway* presses again as the person's
choice. Settings ▸ tmux's *Adopt* is in ``tests/test_tmux_page.py``.

Driven through the whole app as ``tests/test_ui_agent_actions.py`` drives it (its scripted
fleet, ``fleet.restart`` stood in for), and the Accounts page's flow over a small host.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest
from rich.text import Text
from textual.app import App, ComposeResult
from textual.pilot import Pilot
from textual.widgets import Static
from textual.worker import Worker

from aisquare.cli.ui.adopt_picker import ADOPT_VIA, AdoptFlow
from aisquare.cli.ui.busy_hold import BusyHoldScreen
from aisquare.cli.ui.terminal import PANE_GONE
from aisquare.cli.ui.views.agent import RESTART_VIA, AgentView
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import adopt as adopt_service
from aisquare.services import fleet as fleet_service
from aisquare.services import settings as settings_service
from tests import test_ui_agent_actions as agent_actions
from tests.test_ui_agent_actions import (
    CODER,
    Calls,
    choose,
    messages,
    one_coder,
    open_view,
    press,
    right_click,
)
from tests.test_ui_shell import Script, drive, fleet_app, settle
from tests.ui_workers import settle_until

#: Re-exported so pytest collects them here: the real-tmux guard and the toast log are
#: autouse there, and here.
no_real_tmux = agent_actions.no_real_tmux
script = agent_actions.script
posted = agent_actions.posted

HELD = fleet_service.BusyHeld(
    "This computer is busy right now, and alpha already has 3 agents running.",
    "Another agent may slow everything down.",
    "cpu load 3.86 per CPU, busy from 1 per CPU · 3 running · the first 3 always start",
    kind="busy",
)
"""Auto admission's hold of a person's press, as ``fleet`` says it."""
PARTS = ("said", "details", "left")


def _said(box: BusyHoldScreen) -> list[str]:
    """The box's three texts, as the eye reads them: the two lines, the numbers, what was left."""
    out = []
    for part in PARTS:
        content = box.query_one(f"#busy-hold-{part}", Static).content
        assert isinstance(content, Text), content
        out.append(content.plain)
    return out


class HeldOnce(Calls):
    """``fleet.restart``, held by auto admission at its first press, then started: each call's
    press recorded."""

    def __init__(self, script: Script) -> None:
        super().__init__(script)
        self.presses: list[object] = []

    def restart(
        self,
        project: ProjectInfo,
        label: str,
        *,
        size: tuple[int, int] | None = None,
        agent_id: str | None = None,
        **rest: object,
    ) -> fleet_service.RestartReceipt:
        self.presses.append(rest.get("press"))
        if len(self.presses) == 1:
            raise HELD
        return super().restart(project, label, size=size, agent_id=agent_id)


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch, script: Script) -> HeldOnce:
    recorder = HeldOnce(script)
    monkeypatch.setattr(fleet_service, "pause_agent", recorder.pause_agent)
    monkeypatch.setattr(fleet_service, "restart", recorder.restart)
    monkeypatch.setattr(
        fleet_service, "project_of", lambda agent: agent_actions._project(agent.project_id)
    )
    return recorder


PLAIN = fleet_service.PersonsPress(via=RESTART_VIA)
ANYWAY = fleet_service.PersonsPress(anyway=True, via=RESTART_VIA)


def test_restart_of_an_exited_agent_is_held_in_plain_words_and_spawn_anyway_restarts_it(
    tmp_path: Path, script: Script, held: HeldOnce
) -> None:
    """The header's *Restart* on an exited agent: a person's press, held as the dialog says a
    hold, with what was left as it was; *Spawn anyway* restarts it as the person's choice."""
    one_coder(tmp_path, script, "exited")
    settings_service.stop_asking_first("restart")

    async def go(pilot: Pilot[None]) -> list[str]:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        await press(pilot, view, "restart")
        await settle_until(app, lambda: isinstance(app.screen, BusyHoldScreen))
        box = app.screen
        assert isinstance(box, BusyHoldScreen), type(box).__name__
        said = _said(box)
        assert app.focused is not None and app.focused.id == "busy-hold-cancel", "Enter: no"
        await pilot.click("#busy-hold-anyway")
        await settle_until(app, lambda: held.restarted)
        return said

    said, details, left = drive(go)
    assert said == f"{HELD.headline}\n{HELD.consequence}"
    assert details == HELD.details
    assert left == "Nothing was started: coder-auth is as it was."
    assert held.presses == [PLAIN, ANYWAY]
    assert [(call[1], call[2]) for call in held.restarted] == [("coder-auth", CODER)]
    assert not [m for m in messages() if "could not restart" in m], "no red toast"


@pytest.mark.parametrize("where", ["header", "menu"])
def test_a_restart_of_an_agent_that_is_already_back_is_news_not_an_error(
    tmp_path: Path, script: Script, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """Another restart brought it back first (#1014): the agent is up, so no red toast says it
    could not be restarted."""
    row = one_coder(tmp_path, script, "exited").agent
    settings_service.stop_asking_first("restart")
    said = "coder-auth is already back (agt_new, started 3 s ago) — no second copy was started"

    def already(project: ProjectInfo, label: str, **rest: object) -> fleet_service.RestartReceipt:
        raise fleet_service.AlreadyBack(said, row.model_copy(update={"id": "agt_new"}))

    monkeypatch.setattr(fleet_service, "restart", already)

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        await settle(app)
        if where == "header":
            await press(pilot, await open_view(pilot, app, CODER), "restart")
        else:
            await choose(pilot, app, await right_click(pilot, app, CODER), "Restart")
        await settle_until(app, lambda: said in messages())

    drive(go)
    # No tmux runs here, and the view's own pane says so.
    about_it = [
        n
        for n in agent_actions.POSTED
        if "coder-auth" in str(n.message) and PANE_GONE not in str(n.message)
    ]
    assert [(str(n.message), n.severity) for n in about_it] == [(said, "information")]


@pytest.mark.parametrize("answer", ["cancel", "escape"])
def test_a_held_restart_cancelled_restarts_nothing(
    tmp_path: Path, script: Script, held: HeldOnce, answer: str
) -> None:
    one_coder(tmp_path, script, "exited")
    settings_service.stop_asking_first("restart")

    async def go(pilot: Pilot[None]) -> bool:
        app = fleet_app(pilot)
        view = await open_view(pilot, app, CODER)
        await press(pilot, view, "restart")
        await settle_until(app, lambda: isinstance(app.screen, BusyHoldScreen))
        if answer == "cancel":
            await pilot.click("#busy-hold-cancel")
        else:
            await pilot.press("escape")
        await settle(app)
        return isinstance(app.screen, BusyHoldScreen)

    assert drive(go) is False
    assert held.presses == [PLAIN] and held.restarted == []


def test_the_menus_restart_with_no_view_open_is_held_in_plain_words_too(
    tmp_path: Path, script: Script, held: HeldOnce
) -> None:
    """The agent's ⋯ menu, no view of it open: the same press, the same box, the same choice."""
    one_coder(tmp_path, script, "exited")
    settings_service.stop_asking_first("restart")

    async def go(pilot: Pilot[None]) -> tuple[list[str], int]:
        app = fleet_app(pilot)
        await settle(app)
        await choose(pilot, app, await right_click(pilot, app, CODER), "Restart")
        await settle_until(app, lambda: isinstance(app.screen, BusyHoldScreen))
        box = app.screen
        assert isinstance(box, BusyHoldScreen), type(box).__name__
        said = _said(box)
        await pilot.click("#busy-hold-anyway")
        await settle_until(app, lambda: held.restarted)
        return said, len(list(app.query(AgentView)))

    (said, _details, left), views = drive(go)
    assert said == f"{HELD.headline}\n{HELD.consequence}"
    assert left == "Nothing was started: coder-auth is as it was."
    assert views == 0, "the menu opened no view"
    assert held.presses == [PLAIN, ANYWAY]
    assert [(call[1], call[2]) for call in held.restarted] == [("coder-auth", CODER)]
    assert not [m for m in messages() if "could not restart" in m], "no red toast"


# --- Accounts ▸ Adopt a conversation… ----------------------------------------------------------


class AdoptNode(Static):
    """The Accounts page's part in :class:`AdoptFlow`: it runs the flow's workers, hands their
    ends to it, and keeps what the flow said."""

    def __init__(self) -> None:
        super().__init__("accounts")
        self.said: list[tuple[str, str]] = []
        self.flow = AdoptFlow(self, lambda text, tone: self.said.append((text, tone)))

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        self.flow.adoption_answered(event.worker, event.state)


class AdoptHost(App[None]):
    def compose(self) -> ComposeResult:
        yield AdoptNode()


def test_a_held_adopt_from_accounts_is_said_plainly_and_spawn_anyway_adopts_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The conversation picked: adopted as a person's press, held in plain words with what was
    left as it was; *Spawn anyway* adopts it as their choice. The notice line says it, dim."""
    pressed: list[fleet_service.PersonsPress | None] = []

    def adopt(
        ref: str,
        *,
        role: str = "coder",
        label: str | None = None,
        press: fleet_service.PersonsPress | None = None,
    ) -> fleet_service.SpawnReceipt:
        pressed.append(press)
        if len(pressed) == 1:
            raise HELD
        agent = FleetAgent(
            id="agt_1",
            project_id="prj_w",
            label="coder-1",
            role="coder",
            pane_id="%1",
            cwd=Path("/w"),
            created_at=datetime.now(tz=UTC),
            session_id=ref,
        )
        return fleet_service.SpawnReceipt(agent=agent, asked_label=None, tmux_session="asq-w")

    monkeypatch.setattr(adopt_service, "adopt", adopt)

    async def go() -> tuple[list[str], list[tuple[str, str]]]:
        host = AdoptHost()
        async with host.run_test() as pilot:
            node = host.query_one(AdoptNode)
            node.flow._adopt_conversation_picked("bbbbbbbb-2222")
            await settle_until(host, lambda: isinstance(host.screen, BusyHoldScreen))
            box = host.screen
            assert isinstance(box, BusyHoldScreen), type(box).__name__
            said = _said(box)
            await pilot.click("#busy-hold-anyway")
            await settle_until(host, lambda: any(t.startswith("✓ adopted") for t, _ in node.said))
            return said, list(node.said)

    said, notices = asyncio.run(go())
    assert said == [
        f"{HELD.headline}\n{HELD.consequence}",
        HELD.details,
        "Nothing was adopted: bbbbbbbb is as it was.",
    ]
    assert pressed == [
        fleet_service.PersonsPress(via=ADOPT_VIA),
        fleet_service.PersonsPress(anyway=True, via=ADOPT_VIA),
    ]
    tones = dict(notices)
    assert tones[f"{HELD.headline} Nothing was adopted."] == "dim", notices
    assert not [text for text, tone in notices if tone == "error"], notices
    assert notices[-1][0].startswith("✓ adopted bbbbbbbb as coder-1"), notices


def test_every_text_the_hold_box_shows_is_a_text_never_markup() -> None:
    """A project's name is the person's own, and can carry ``[brackets]``."""
    named = fleet_service.BusyHeld(
        "[alpha] is busy.", "Another agent may slow it.", "[x]", kind="busy"
    )

    async def go() -> list[str]:
        class Host(App[None]):
            def on_mount(self) -> None:
                self.push_screen(BusyHoldScreen(named, "Nothing was quit: [b]x[/b] runs on."))

        async with Host().run_test() as pilot:
            await pilot.pause()
            box = pilot.app.screen
            assert isinstance(box, BusyHoldScreen)
            return _said(box)

    assert asyncio.run(go()) == [
        "[alpha] is busy.\nAnother agent may slow it.",
        "[x]",
        "Nothing was quit: [b]x[/b] runs on.",
    ]
