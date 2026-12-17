"""Turning off start at login never ends an agent (#19, SP3; the manager's ruling on board 11475):
the item goes on every OS, so nothing starts at the next login, and the rlxd the OS started from
it stops only if it holds nothing but the service. One that holds an agent, or anything else,
runs on, and the reply says what it holds.

``tests/conftest.py``'s ``LoginOs`` ends the rlxd an item runs when it is told to stop the item,
whatever that rlxd holds, as launchd and systemd do.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from aisquare.cli.app import app
from aisquare.core.config import load_config
from aisquare.services import service_login
from tests import test_service_at_login as at_login
from tests.conftest import LoginOs, LoginRlxd

default_home = at_login.default_home
login_os = at_login.login_os

BUSY = "rlxd holds 3 live PTYs"
SAID = f"{BUSY}, so it runs on; it does not start at your next login"


def _rlx(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


@pytest.fixture(params=["launchd", "systemd", "task"])
def how(
    request: pytest.FixtureRequest,
    login_os: LoginOs,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    """Each OS's way in turn, its item in place and running rlxd."""
    way = str(request.param)
    program = tmp_path / "bin" / "rlxd"
    program.parent.mkdir(parents=True, exist_ok=True)
    program.write_text("", encoding="utf-8")
    platform = {"launchd": "darwin", "systemd": "linux", "task": "win32"}[way]
    monkeypatch.setattr(service_login, "installed_rlxd", lambda: program)
    monkeypatch.setattr(service_login, "_platform", lambda: platform)
    monkeypatch.setattr(service_login, "_systemd_runs", lambda: True)
    monkeypatch.setattr(service_login, "UNLOAD_POLL", 0.0)
    installed = _rlx("service", "install", "--no-linger")
    assert installed.exit_code == 0, installed.output
    assert service_login.at_login_state().on
    login_os.calls.clear()
    return way


def _started(login_os: LoginOs, **given: Any) -> LoginRlxd:
    login_os.rlxds[None] = LoginRlxd(**given)
    return login_os.rlxds[None]


def _gone(login_os: LoginOs) -> bool:
    """Nothing is left to start rlxd at the next login."""
    how = service_login.login_how()
    return not service_login.item_path(how).exists() and login_os.tasks == {}


def test_a_busy_rlxd_runs_on_and_the_reply_says_why(how: str, login_os: LoginOs) -> None:
    rlxd = _started(login_os, holds=BUSY)

    off = _rlx("--json", "service", "uninstall")

    assert off.exit_code == 0, off.output
    assert rlxd.running and rlxd.ended_holding is None, "its agents were ended"
    assert json.loads(off.stdout)["said"] == SAID
    assert _gone(login_os) and load_config().service.start_at_login is False
    assert not service_login.at_login_state().on
    told = login_os.changes()
    if how == "launchd":
        assert told == [("launchctl", "disable", f"gui/501/{service_login.LABEL}")]
    elif how == "systemd":
        assert ("systemctl", "--user", "disable", service_login.UNIT) in told
        assert not any("--now" in call for call in told)
    else:
        assert told == [("schtasks", "/Delete", "/TN", "rlx", "/F")]


def test_a_person_is_told_the_same(how: str, login_os: LoginOs) -> None:
    _started(login_os, holds=BUSY)
    off = _rlx("service", "uninstall")
    assert SAID in " ".join(off.output.split())


def test_an_idle_rlxd_stops_with_its_item(how: str, login_os: LoginOs) -> None:
    rlxd = _started(login_os)

    off = _rlx("--json", "service", "uninstall")

    assert off.exit_code == 0, off.output
    assert not rlxd.running and _gone(login_os)
    assert "said" not in json.loads(off.stdout)
    assert rlxd.asked == [("stop_if_idle", {"with_service": True})], "rlxd decides, in one step"


@pytest.mark.parametrize("code", ["unreachable", "unknown_method"])
def test_an_rlxd_that_cannot_say_what_it_holds_runs_on(
    how: str, login_os: LoginOs, code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It may run the fleet: no answer is no word that it holds nothing."""
    rlxd = _started(login_os, holds=BUSY)
    rlxd.unanswering = code
    off = _rlx("--json", "service", "uninstall")
    assert off.exit_code == 0, off.output
    assert rlxd.running and rlxd.ended_holding is None and _gone(login_os)
    assert "so it runs on" in json.loads(off.stdout)["said"]


def test_an_rlxd_the_person_started_is_not_asked_to_stop(how: str, login_os: LoginOs) -> None:
    """The OS did not start it, so the item taken away is nothing to it."""
    rlxd = _started(login_os, at_login=False)
    off = _rlx("--json", "service", "uninstall")
    assert off.exit_code == 0, off.output
    assert rlxd.running and rlxd.asked == [] and _gone(login_os)


def test_turned_on_again_the_item_starts_at_login(how: str, login_os: LoginOs) -> None:
    """macOS's label went on the disabled list with the busy rlxd's item: it comes off."""
    _started(login_os, holds=BUSY)
    _rlx("service", "uninstall")
    login_os.calls.clear()
    on = _rlx("service", "install", "--no-linger")
    assert on.exit_code == 0, on.output
    assert service_login.at_login_state().on
    if how == "launchd":
        assert ("launchctl", "enable", f"gui/501/{service_login.LABEL}") in login_os.calls


def test_another_homes_busy_rlxd_survives_every_item_going(
    how: str, login_os: LoginOs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``rlx uninstall``'s step takes every home's item away, and each home has its own rlxd."""
    other = tmp_path / "other-home"
    other.mkdir()
    with monkeypatch.context() as named:
        named.setenv("RLX_HOME", str(other))
        named.setattr(service_login, "_named_home", lambda: other)
        assert _rlx("service", "install", "--no-linger").exit_code == 0
    ours, theirs = _started(login_os), LoginRlxd(holds=BUSY)
    login_os.rlxds[other] = theirs

    taken = service_login.forget_at_login()

    assert len(taken.items) == 2 and _gone(login_os)
    assert not ours.running
    assert theirs.running and theirs.ended_holding is None
    assert not any(call[:2] == ("launchctl", "disable") for call in login_os.calls), (
        "an uninstall's step turns nothing off for good: an install is on by default again"
    )
