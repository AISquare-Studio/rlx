"""The login item runs rlxd (#19, SP2; handoff addendum 7.2): where rlxd is installed beside
rlx, this home's LaunchAgent or user unit runs ``<rlxd> serve --at-login``, every other word of
it as 0.10.2 wrote it; and ``rlx service reconcile`` writes the choice off when the OS took the
item away, never adding it back.

On ``tests/test_service_at_login.py``'s stand-ins (``LoginOs`` for launchctl and systemctl, the
test's own folders for the items), on macOS's terms unless a test says Linux.
"""

from __future__ import annotations

import json
import plistlib
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from aisquare.cli.app import app
from aisquare.core.config import load_config
from aisquare.services import service_login, service_rlxd
from tests import test_service_at_login as at_login
from tests.conftest import LoginOs

default_home = at_login.default_home
login_os = at_login.login_os
linux = at_login.linux


def _rlx(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


@pytest.fixture
def rlxd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """rlxd installed beside rlx (a file that stands for it: nothing runs it here)."""
    program = tmp_path / "bin" / "rlxd"
    program.parent.mkdir(parents=True, exist_ok=True)
    program.write_text("#!/bin/sh\n", encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setattr(service_login, "installed_rlxd", lambda: program)
    return program


def _plist() -> dict[str, Any]:
    body: dict[str, Any] = plistlib.loads(service_login.item_path("launchd").read_bytes())
    return body


def _unit_lines() -> list[str]:
    return service_login.item_path("systemd").read_text(encoding="utf-8").splitlines()


# --- what the item runs -------------------------------------------------------------------------


def test_the_launch_agent_runs_rlxd_where_installed_and_is_otherwise_0102s(
    login_os: LoginOs, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert _rlx("service", "install").exit_code == 0
    before = _plist()
    assert before["ProgramArguments"][1:] == list(service_login.RUN_ARGS)
    _rlx("service", "uninstall")

    program = tmp_path / "bin" / "rlxd"
    program.parent.mkdir(parents=True, exist_ok=True)
    program.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(service_login, "installed_rlxd", lambda: program)
    assert _rlx("service", "install").exit_code == 0
    after = _plist()

    assert after["ProgramArguments"] == [str(program), "serve", "--at-login"]
    assert {k: v for k, v in after.items() if k != "ProgramArguments"} == {
        k: v for k, v in before.items() if k != "ProgramArguments"
    }, "its label, Aqua, KeepAlive, environment and log: all as 0.10.2 wrote them"


@pytest.mark.usefixtures("linux")
def test_the_user_unit_runs_rlxd_where_installed_and_is_otherwise_0102s(
    login_os: LoginOs, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert _rlx("service", "install").exit_code == 0
    before = _unit_lines()
    _rlx("service", "uninstall")

    program = tmp_path / "bin" / "rlxd"
    program.parent.mkdir(parents=True, exist_ok=True)
    program.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(service_login, "installed_rlxd", lambda: program)
    assert _rlx("service", "install").exit_code == 0
    after = _unit_lines()

    assert [line for line in after if line.startswith("ExecStart=")] == [
        f"ExecStart={program} serve --at-login"
    ]
    assert [line for line in after if not line.startswith("ExecStart=")] == [
        line for line in before if not line.startswith("ExecStart=")
    ], "Restart=, KillMode=, WantedBy= and its environment: all as 0.10.2 wrote them"
    # Still ours: the uninstall disables and removes the rlxd unit.
    assert _rlx("service", "uninstall").exit_code == 0
    assert not service_login.item_path("systemd").exists()


def test_a_named_homes_item_runs_rlxd_with_its_homes_variables(
    login_os: LoginOs, rlxd: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "named-home"
    monkeypatch.setattr(service_login, "_named_home", lambda: home)
    monkeypatch.setenv("RLX_HOME", str(home))
    assert _rlx("service", "install").exit_code == 0
    body = _plist()
    assert body["Label"].startswith(f"{service_login.LABEL}.")
    assert body["ProgramArguments"] == [str(rlxd), "serve", "--at-login"]
    assert body["EnvironmentVariables"]["RLX_HOME"] == str(home)


def test_a_checkout_writes_no_item_even_where_rlxd_is_installed(
    login_os: LoginOs, rlxd: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def a_checkout() -> Path:
        raise service_login.LoginError("this rlx is a checkout, which a login item should not run")

    monkeypatch.setattr(service_login, "entry_point", a_checkout)
    result = _rlx("service", "install")
    assert result.exit_code == 1 and "checkout" in result.output
    assert not service_login.item_path("launchd").exists()


def test_the_upgrades_refresh_moves_a_0102_item_to_rlxd_in_place_and_makes_none(
    login_os: LoginOs, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _rlx("service", "refresh")
    assert not service_login.item_path("launchd").exists(), "a refresh never makes one"
    assert _rlx("service", "install").exit_code == 0
    old = _plist()
    program = tmp_path / "bin" / "rlxd"
    program.parent.mkdir(parents=True, exist_ok=True)
    program.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(service_login, "installed_rlxd", lambda: program)

    assert _rlx("service", "refresh").exit_code == 0

    new = _plist()
    assert new["ProgramArguments"] == [str(program), "serve", "--at-login"]
    assert new["Label"] == old["Label"], "the same item, rewritten: no second one"
    assert len(list(service_login.item_path("launchd").parent.iterdir())) == 1


def test_without_rlxd_the_item_still_runs_rlx_service_run() -> None:
    assert service_login.service_argv()[1:] == list(service_login.RUN_ARGS)


# --- reconcile: the OS's removal is the person's choice too ---------------------------------------


def _removed(how: str, login_os: LoginOs, monkeypatch: pytest.MonkeyPatch) -> None:
    if how == "file":
        service_login.item_path(service_login.login_how()).unlink()
    elif how == "login items":
        login_os.reply("launchctl", "print-disabled", at_login.DOMAIN, said=at_login.DISABLED)
    else:  # systemd: disabled or masked
        login_os.reply("systemctl", "--user", "is-enabled", "rlx.service", code=1, said=how)


@pytest.mark.parametrize(
    "how", ["file", "login items", "disabled", "masked"], ids=lambda how: how.replace(" ", "-")
)
def test_reconcile_writes_the_choice_off_when_the_os_took_the_item_away_and_never_re_adds(
    how: str, login_os: LoginOs, rlxd: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if how in ("disabled", "masked"):
        monkeypatch.setattr(service_login, "_platform", lambda: "linux")
        monkeypatch.setattr(service_login, "_systemd_runs", lambda: True)
    assert _rlx("service", "install").exit_code == 0
    assert load_config().service.start_at_login is True
    _removed(how, login_os, monkeypatch)
    login_os.calls.clear()

    result = _rlx("--json", "service", "reconcile")

    assert result.exit_code == 0, result.output
    said = json.loads(result.stdout)
    assert said == {"autostart": {"choice": False, "registered": False}, "reconciled": True}
    assert load_config().service.start_at_login is False
    assert login_os.changes() == [], "never added back, the OS left as the person left it"
    again = json.loads(_rlx("--json", "service", "reconcile").stdout)
    assert again["reconciled"] is False, "written once"


def test_reconcile_leaves_an_item_in_place_and_a_choice_never_made_as_they_are(
    login_os: LoginOs, rlxd: Path
) -> None:
    never = json.loads(_rlx("--json", "service", "reconcile").stdout)
    assert never == {"autostart": {"choice": None, "registered": False}, "reconciled": False}
    assert load_config().service.start_at_login is None, "on by default, not written"
    _rlx("service", "install")
    on = json.loads(_rlx("--json", "service", "reconcile").stdout)
    assert on == {"autostart": {"choice": True, "registered": True}, "reconciled": False}
    text = _rlx("service", "reconcile")
    assert "start at login: on; registered" in text.output, text.output


def test_the_service_under_rlxd_tells_rlxd_start_at_login_as_it_reads_it() -> None:
    told: list[dict[str, Any]] = []
    pipe: Any = type(
        "P", (), {"autostart_to_rlxd": lambda self, said: told.append(said), "tray": None}
    )()
    read = (service_login.Autostart(False, False), True)
    part = service_rlxd.AutostartPart(pipe, read=lambda: read)

    health = part.tick_part()

    assert told == [{"choice": False, "registered": False}]
    assert health.state == "ok" and "taken away outside rlx" in (health.detail or "")
    assert part.every == service_rlxd.AUTOSTART_SECONDS == 600.0
    assert [p.name for p in service_rlxd.parts(pipe, 4242)][-2:] == ["autostart", "tray"]


@pytest.mark.usefixtures("linux")
def test_an_rlxd_unit_is_ours_to_refresh_where_rlxd_moved(
    login_os: LoginOs, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first, moved = tmp_path / "a" / "rlxd", tmp_path / "b" / "rlxd"
    for program in (first, moved):
        program.parent.mkdir(parents=True, exist_ok=True)
        program.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(service_login, "installed_rlxd", lambda: first)
    assert _rlx("service", "install").exit_code == 0
    monkeypatch.setattr(service_login, "installed_rlxd", lambda: moved)

    assert service_login.refresh_the_item() is True, "an rlxd unit is rlx's own"
    assert f"ExecStart={moved} serve --at-login" in _unit_lines()
