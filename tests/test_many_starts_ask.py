"""*Restart all* and a card's *Resume agents* where some of the starts wait for the person's answer
about a project's own code: the others go on, then the question comes, once a project, and with
the answer the ones that waited are started (``views.fleet_bulk.ask_and_start_the_rest``). One
agent's buttons are in ``tests/test_every_start_button_asks.py``."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from textual.pilot import Pilot

from aisquare.cli.ui.busy_hold import BusyHoldScreen
from aisquare.cli.ui.views.fleet_bulk import BULK_WORKER, RESUME_VIA
from aisquare.cli.ui.views.settings_hub import FLEET_VIA
from aisquare.models import ProjectInfo
from aisquare.services import fleet as fleet_service
from tests import test_ui_fleet_bulk as bulk_tests
from tests import test_ui_pause_resume as pause_tests
from tests import toast_log
from tests.project_asks import Asks, answer_the_question
from tests.test_ui_project_cards import _menu
from tests.test_ui_shell import Script, fleet_app, settle
from tests.ui_workers import settle_page, settle_until

no_tmux, script, two_projects = bulk_tests.no_tmux, bulk_tests.script, bulk_tests.two_projects
paused, acting_on_paused = pause_tests.paused, pause_tests.acting_on_paused


class AsksForAlpha(bulk_tests.Acted):
    """The restarts, each press recorded. alpha's agents wait for the person's answer; beta's
    coder-1 is held by auto admission until *Spawn anyway*."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        self.asks = Asks()
        self.answered = False
        self.done: list[str] = []

    def restart(
        self, project: ProjectInfo, label: str, **kwargs: Any
    ) -> fleet_service.RestartReceipt:
        press, agent = kwargs["press"], str(kwargs["agent_id"])
        assert isinstance(press, fleet_service.PersonsPress)
        if project.id == "prj_a" and not self.answered:
            self.asks(press)
            self.answered = True  # kept by the first, so the second meets no question
        if agent == "agt_b_coder-1" and not press.anyway:
            raise bulk_tests.HELD
        self.done.append(agent)
        return super().restart(project, label, **kwargs)


@pytest.fixture
def asking(monkeypatch: pytest.MonkeyPatch, two_projects: Script) -> Iterator[AsksForAlpha]:
    bulk_tests._ROWS[:] = [row for rows in two_projects.values() for row in rows]
    yield AsksForAlpha(monkeypatch)
    bulk_tests._ROWS.clear()


@pytest.mark.parametrize("button", ["trust", "cancel"])
def test_restart_all_asks_once_a_project_and_starts_the_ones_that_waited(
    asking: AsksForAlpha, button: str
) -> None:
    """The others are restarted; the question comes once the run is over, and with the answer the
    ones that waited are started, no other a second time. A hold is still offered after it, after
    *Cancel* too."""

    async def go(pilot: Pilot[None]) -> list[str]:
        app = fleet_app(pilot)
        told = toast_log.record(app)
        dialog = await bulk_tests._open(pilot, "restart")
        bulk_tests._confirm(dialog).press()
        await answer_the_question(app, pilot, button)
        await settle_until(app, lambda: isinstance(app.screen, BusyHoldScreen))
        await pilot.click("#busy-hold-anyway")
        await settle_until(app, lambda: "agt_b_coder-1" in asking.done, group=BULK_WORKER)
        await settle_page(app)
        return list(told)

    toasts = bulk_tests.drive(go)
    waited = {"agt_a_manager", "agt_a_coder-1"} if button == "trust" else set()
    assert sorted(asking.done) == sorted({"agt_b_manager", "agt_b_coder-1", *waited})
    assert asking.asks.pressed(FLEET_VIA, *([None, None, True] if waited else [None, None]))
    [first, *_] = [t for t in toasts if t.startswith("restarted ")]
    assert "rlx asks you about their project first. Not started: " in first, first
    assert "failed: " not in first and not [t for t in toasts if t.startswith("could not")], toasts


def test_a_cards_resume_agents_asks_and_resumes_them(
    acting_on_paused: pause_tests.Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    asks, resumed, real = Asks(), [], acting_on_paused.restart
    kept: list[bool] = []

    def restart(target: ProjectInfo, label: str, **rest: Any) -> fleet_service.RestartReceipt:
        assert rest["verb"] == "resume"
        if not kept:
            asks(rest["press"])
            kept.append(True)
        resumed.append(label)
        return real(target, label, **rest)

    monkeypatch.setattr(fleet_service, "restart", restart)

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        app.sidebar.open_menu("prj_a")
        await settle(app)
        await _menu(pilot, "resume")
        bulk_tests._confirm(app.screen).press()  # type: ignore[arg-type]
        await answer_the_question(app, pilot, "trust")
        await settle_until(app, lambda: len(resumed) == 2, group=BULK_WORKER)
        await settle_page(app)

    bulk_tests.drive(go)
    assert asks.pressed(RESUME_VIA, None, None, True), asks.presses
    assert sorted(resumed) == ["coder-1", "manager"]
