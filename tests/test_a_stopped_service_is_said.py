"""SV1: where a person looks for the missing tray, a stopped rlx service is said in plain words,
with the one button that starts it: the Doctor's ``service`` row, and App settings ▸ Tray.

The owner's Mac had no tray after an upgrade: the service was stopped, and nothing in rlx said
so. A stopped service is no need and rings no bell (relax); asq never names the command (R13).
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Button, Static, TabbedContent

from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.sidebar import AppSettingsSelected
from aisquare.cli.ui.views.app_settings import PREFERENCES_TAB
from aisquare.cli.ui.views.doctor import names_a_command, ui_way
from aisquare.cli.ui.views.settings_tray import (
    NOT_RUNNING,
    SERVICE_LINE,
    SERVICE_ROW,
    START_BUTTON,
    START_LABEL,
    STARTED,
    TrayToggle,
)
from aisquare.core import paths, program
from aisquare.core.version import __version__
from aisquare.models import CheckStatus, DoctorCheck
from aisquare.services import diagnostics, install_route, onboarding, service_host, service_login
from tests.test_ui_shell import drive, fleet_app, settle
from tests.test_ui_shell import no_real_tmux as _no_real_tmux

no_real_tmux = _no_real_tmux

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="native Windows has no rlx service of its own"
)

TITLE = "Start rlx's service"
ICON = install_route.tray_icon(sys.platform)
"""The icon the row names: the menu bar's on macOS, the tray's on Linux (SV2)."""


class AnInstance:
    def __init__(self, pid: int, version: str) -> None:
        self.pid = pid
        self.version = version


def _at_login(*, on: bool, why_off: str | None = None) -> Any:
    return SimpleNamespace(on=on, why_off=why_off)


def _row(
    monkeypatch: pytest.MonkeyPatch, *, runs: bool, on: bool, in_app: bool = False
) -> DoctorCheck:
    """The Doctor's service row over a service that runs or not, set to start at login or not;
    read as asq reads it (``in_app``) or at a shell."""
    paths.aisquare_home().mkdir(parents=True, exist_ok=True)  # else the row waits for `home`'s
    instance = AnInstance(4242, __version__) if runs else None
    status = {"parts": {"tray": {"state": "ok", "detail": "the tray runs (pid 9)"}}}
    monkeypatch.setattr(
        service_host,
        "service_status",
        lambda: SimpleNamespace(instance=instance, status=status if runs else None),
    )
    monkeypatch.setattr(
        service_login,
        "at_login_state",
        lambda: _at_login(on=on, why_off=None if on else service_login.OFF_IN_RLX),
    )
    if in_app:
        monkeypatch.setenv(program.IN_APP_ENV, "1")
    else:
        monkeypatch.delenv(program.IN_APP_ENV, raising=False)
    row = diagnostics._check_service()
    assert row is not None
    return row


def _buttons(row: DoctorCheck) -> list[onboarding.FixCommand]:
    return [fix for fix in onboarding.fix_commands([row]) if fix.check == "service"]


# --- the Doctor's service row ---------------------------------------------------------------------


def test_the_doctor_reads_a_running_service_as_ok_with_nothing_to_press(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = _row(monkeypatch, runs=True, on=True)

    assert row.status is CheckStatus.ok
    assert row.detail == f"runs (pid 4242), rlx {__version__}; its {ICON} shows; it starts at login"
    assert row.fix is None and row.offer is None
    assert _buttons(row) == []


def test_a_stopped_service_set_to_start_at_login_is_a_warning_with_its_start_button(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owner's case: on at login, not running, so no tray. A warning (the ⚠ count beside
    Settings), never a failure, with one button; asq says the button, never the command."""
    row = _row(monkeypatch, runs=False, on=True, in_app=True)

    assert row.status is CheckStatus.warn
    assert row.detail == f"not running, so the {ICON} does not show; it starts at login"
    assert row.fix == program.words("service", "start")
    (button,) = _buttons(row)
    assert (button.argv, button.title, button.quiet) == (("service", "start"), TITLE, False)
    said = ui_way(row, {"service": button.title})
    assert said == f"{TITLE} below fixes it"
    assert not names_a_command(row.detail) and not names_a_command(said)


def test_a_service_the_person_turned_off_is_ok_and_its_start_is_a_quiet_offer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Turned off at login by the person: not a problem, and nothing starts it by itself; the
    button is there if they want it now. At a shell the row names the command."""
    in_app = _row(monkeypatch, runs=False, on=False, in_app=True)
    at_a_shell = _row(monkeypatch, runs=False, on=False)

    assert in_app.status is CheckStatus.ok
    assert in_app.detail == (
        f"not running, so the {ICON} does not show; it does not start at login: "
        f"{service_login.OFF_IN_RLX}"
    )
    (button,) = _buttons(in_app)
    assert (button.argv, button.title, button.quiet) == (("service", "start"), TITLE, True)
    said = ui_way(in_app, {"service": button.title})
    assert said == f"{TITLE} below, if you want it"
    assert not names_a_command(in_app.detail) and not names_a_command(said)
    assert at_a_shell.detail.endswith(f"; `{program.words('service', 'start')}` starts it")


def test_the_start_button_runs_rlx_service_start_and_is_a_machine_fix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``KNOWN_FIXES`` is the whole surface of what one click can run: the row's button is
    ``service start`` exactly, run for the machine, never a pane."""
    (button,) = _buttons(_row(monkeypatch, runs=False, on=True))
    assert (button.scope, button.pane, button.interactive) == ("machine", False, False)


# --- App settings ▸ Tray --------------------------------------------------------------------------


class Service:
    """``running_service`` and ``start_service``'s stand-ins: a service that runs once it is
    started; or a start that fails, saying ``fails``."""

    def __init__(self, *, runs: bool, fails: str | None = None) -> None:
        self.runs = runs
        self.fails = fails
        self.starts = 0

    def running(self, **_: Any) -> AnInstance | None:
        return AnInstance(5150, __version__) if self.runs else None

    def start(self, **_: Any) -> AnInstance:
        self.starts += 1
        if self.fails is not None:
            raise service_host.ServiceError(self.fails)
        self.runs = True
        return AnInstance(5150, __version__)


def _tray_page(
    service: Service, monkeypatch: pytest.MonkeyPatch, *, press: bool = False
) -> dict[str, Any]:
    """App settings ▸ User preferences, where the Tray rows are, as the page first shows; then,
    with ``press``, once its button is pressed. What the service row showed each time."""
    monkeypatch.setattr(service_host, "running_service", service.running)
    monkeypatch.setattr(service_host, "start_service", service.start)
    rang: list[str] = []
    monkeypatch.setattr(FleetApp, "bell", lambda self: rang.append("bell"))

    def seen(toggle: TrayToggle) -> dict[str, Any]:
        line = toggle.query_one(f"#{SERVICE_LINE}", Static)
        button = toggle.query_one(f"#{START_BUTTON}", Button)
        return {
            "shown": toggle.query_one(f"#{SERVICE_ROW}").display,
            "line": str(line.render()),
            "button": str(button.label),
            "disabled": button.disabled,
        }

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected())
        await settle(app)
        app.query_one("#app-settings-tabs", TabbedContent).active = PREFERENCES_TAB
        await settle(app)
        toggle = app.query_one(TrayToggle)
        result: dict[str, Any] = {"first": seen(toggle)}
        if press:
            toggle.query_one(f"#{START_BUTTON}", Button).press()
            await settle(app)
            result["pressed"] = seen(toggle)
        result["toasts"] = [str(n.message) for n in app._notifications]
        result["rang"] = rang
        return result

    return drive(go, notifications=True, size=(100, 40))


def test_the_tray_page_says_a_stopped_service_and_starts_it_with_one_button(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = Service(runs=False)

    seen = _tray_page(service, monkeypatch, press=True)

    assert seen["first"] == {
        "shown": True,
        "line": NOT_RUNNING,
        "button": START_LABEL,
        "disabled": False,
    }
    assert NOT_RUNNING == "rlx's service is not running, so its icon does not show."
    assert not names_a_command(NOT_RUNNING) and not names_a_command(START_LABEL)
    assert service.starts == 1
    assert seen["pressed"]["shown"] is False
    assert STARTED in seen["toasts"], seen["toasts"]
    assert seen["rang"] == [], "a stopped service is no need: nothing rings"


def test_the_tray_page_says_nothing_of_a_service_that_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = Service(runs=True)

    seen = _tray_page(service, monkeypatch)

    assert seen["first"]["shown"] is False
    assert service.starts == 0
    assert not any("service" in toast for toast in seen["toasts"]), seen["toasts"]


def test_a_start_that_fails_says_why_and_leaves_the_button_to_try_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    why = "it did not answer within 10s"
    service = Service(runs=False, fails=why)

    seen = _tray_page(service, monkeypatch, press=True)

    assert service.starts == 1
    assert seen["pressed"] == {
        "shown": True,
        "line": f"rlx's service did not start: {why}",
        "button": START_LABEL,
        "disabled": False,
    }
    assert STARTED not in seen["toasts"]
    assert seen["rang"] == []
