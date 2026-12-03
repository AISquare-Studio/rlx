"""SV1: after an install, an upgrade or the home's move, rlx's service (and with it the tray) runs
now, not only from the next login; a stopped service is said where the person looks for the tray.

Seen live on the owner's Mac (2026-12-03, the one-click upgrade 0.10.2 -> 0.10.2.1): no tray. The
login item was in place and on, but launchd had no job by its label, and the service did not
run: the upgrade started it again only if it ran before, and an item only refreshed is never
loaded. Every path here now starts it when it ran before or when it starts at login, as that
login would, and never one the person turned off.

No test runs the real ``launchctl`` or writes the real ``~/Library/LaunchAgents``
(``tests/conftest.py::no_real_login_item``), and none starts a real service
(``no_real_service``): the OS's start is its stand-in's ``kickstart`` or ``bootstrap``, after which
:class:`Running` reports the service it started.
"""

from __future__ import annotations

import os
import plistlib
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from aisquare.cli.app import app
from aisquare.core.version import __version__
from aisquare.services import service_host, service_login
from tests.conftest import LoginOs

DOMAIN = "gui/501"
DISABLED = f'disabled services = {{\n\t"{service_login.LABEL}" => disabled\n}}'
STARTS = {("launchctl", "kickstart"), ("launchctl", "bootstrap")}
"""How the OS is asked to start the service from its item: a loaded agent kickstarted, one not
loaded bootstrapped (``service_login.start_through_the_os``)."""


@pytest.fixture(autouse=True)
def default_home(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default home (no variable names it, as for a person), and no CI."""
    monkeypatch.setattr(service_login, "_named_home", lambda: None)
    monkeypatch.delenv("CI", raising=False)


@pytest.fixture
def login_os(no_real_login_item: LoginOs) -> LoginOs:
    return no_real_login_item


class AnInstance:
    """A running service as the registry reads it: what the steps say of one."""

    def __init__(self, pid: int, version: str) -> None:
        self.pid = pid
        self.version = version


class Running:
    """``service_host.running_service``'s stand-in: :attr:`before`, the service that runs as the
    test starts (none by default), until it is stopped; then none until the OS is asked to start
    one from its item, and then the one the OS started, on this release."""

    def __init__(self, login_os: LoginOs, before: AnInstance | None = None) -> None:
        self.login_os = login_os
        self.before = before
        self.stopped: list[int] = []

    def __call__(self, **_: Any) -> AnInstance | None:
        if self.before is not None:
            return self.before
        if any(call[:2] in STARTS for call in self.login_os.calls):
            return AnInstance(5150, __version__)
        return None

    def stop(self, **_: Any) -> bool:
        """``service_host.stop_service``'s stand-in: the one that ran, asked to quit."""
        if self.before is None:
            return False
        self.stopped.append(self.before.pid)
        self.before = None
        return True


@pytest.fixture
def running(login_os: LoginOs, monkeypatch: pytest.MonkeyPatch) -> Running:
    found = Running(login_os)
    monkeypatch.setattr(service_host, "running_service", found)
    monkeypatch.setattr(service_host, "stop_service", found.stop)
    return found


def _rlx(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


def _plist() -> Path:
    return service_login.item_path("launchd")


def _set_up(login_os: LoginOs) -> None:
    """The item added, as the first install or App settings' switch adds it; the calls it made
    forgotten, so each test sees only its own step's."""
    assert _rlx("service", "install", "--no-linger").exit_code == 0
    login_os.calls.clear()


def _started_through_the_os(login_os: LoginOs) -> bool:
    return any(call[:2] in STARTS for call in login_os.calls)


# --- the item's log folder ------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["added", "refreshed", "put-back"])
def test_every_item_rlx_writes_has_the_log_folder_it_names(
    how: str, login_os: LoginOs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The LaunchAgent's ``StandardErrorPath`` is in ``~/Library/Logs/rlx``, which the owner's Mac
    did not have: made whenever an item is written, refreshed or put back after a move that did
    not happen, not only when one is added. (launchd makes a missing one as it starts the job,
    measured on macOS 27.2; the folder is made all the same.)"""
    _set_up(login_os)
    folder = Path(plistlib.loads(_plist().read_bytes())["StandardErrorPath"]).parent
    assert folder.parts[-3:] == service_login.STDERR_FOLDER and folder.is_dir()
    if how != "added":
        folder.rmdir()  # as on the owner's Mac: the item there, its folder not
    if how == "refreshed":
        monkeypatch.setenv("PATH", os.pathsep.join((str(tmp_path / "new-bin"), "/usr/bin")))
        assert service_login.refresh_the_item() is True
    elif how == "put-back":
        taken = service_login.forget_at_login()
        assert not _plist().exists()
        assert service_login.put_back(taken) is not None
        assert _plist().is_file()

    assert folder.is_dir(), f"no {folder} once the item was {how}"


# --- the installers' step -------------------------------------------------------------------------


def test_the_installers_step_starts_a_service_set_to_start_at_login_now(
    login_os: LoginOs, running: Running
) -> None:
    """An install over a home whose item is set up only refreshes the item (a choice is on
    record), and launchd loads it at the next login. Now the step starts the service through
    the OS, from the install now in place, so the tray shows now."""
    _set_up(login_os)

    by_installer = _rlx("service", "install", "--if-undecided")

    assert by_installer.exit_code == 0, by_installer.output
    assert _started_through_the_os(login_os), login_os.calls
    assert "the rlx service runs now (pid 5150), as it starts at login" in by_installer.output


@pytest.mark.parametrize("how", ["off-in-rlx", "off-in-login-items", "item-removed"])
def test_the_installers_step_never_starts_a_service_the_person_turned_off(
    how: str, login_os: LoginOs, running: Running
) -> None:
    """Turned off in App settings (or ``rlx service uninstall``), in System Settings' Login Items,
    or its item removed: the step leaves the service stopped and asks the OS for nothing."""
    _set_up(login_os)
    if how == "off-in-rlx":
        assert _rlx("service", "uninstall").exit_code == 0
    elif how == "off-in-login-items":
        login_os.reply("launchctl", "print-disabled", DOMAIN, said=DISABLED)
    else:
        _plist().unlink()
    login_os.calls.clear()

    by_installer = _rlx("service", "install", "--if-undecided")

    assert by_installer.exit_code == 0, by_installer.output
    assert not _started_through_the_os(login_os), login_os.calls
    assert "runs" not in by_installer.output, by_installer.output


def test_the_installers_step_starts_a_service_of_another_release_again_on_this_one(
    login_os: LoginOs, running: Running
) -> None:
    """The installer replaced the code a running service runs: the step stops it and starts it
    again, through the OS, on the install now in place."""
    _set_up(login_os)
    running.before = AnInstance(4242, "0.10.1")

    by_installer = _rlx("service", "install", "--if-undecided")

    assert by_installer.exit_code == 0, by_installer.output
    assert running.stopped == [4242]
    assert _started_through_the_os(login_os), login_os.calls
    assert f"the rlx service runs again (pid 5150), on rlx {__version__}" in by_installer.output


def test_the_installers_step_leaves_a_service_of_this_release_as_it_runs(
    login_os: LoginOs, running: Running
) -> None:
    _set_up(login_os)
    running.before = AnInstance(4242, __version__)

    by_installer = _rlx("service", "install", "--if-undecided")

    assert by_installer.exit_code == 0, by_installer.output
    assert running.stopped == [] and not _started_through_the_os(login_os)
    assert "the rlx service runs (pid 4242)" in by_installer.output
