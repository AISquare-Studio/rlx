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

Native Windows has no rlx service of its own (``service_host.NOT_HERE``: it runs inside WSL, where
these steps run as on Linux), so the tests of a start or a stop are macOS's and Linux's, and one
test says what native Windows does: nothing.
"""

from __future__ import annotations

import json
import os
import plistlib
import sys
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

STARTS_A_SERVICE = pytest.mark.skipif(
    sys.platform == "win32",
    reason="native Windows has no rlx service of its own (service_host.NOT_HERE): the step and "
    "the refresh start and stop none there (test_on_native_windows_the_steps_leave_the_service_be)",
)
"""A test of a service the installers' step or the upgrade's refresh starts, stops or leaves
stopped: macOS's and Linux's. ``no_real_login_item`` gives the login item macOS's way on every OS,
and the service itself asks the real ``sys.platform`` (``cli.service._after_an_install``,
``service_host.start_service``)."""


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


@STARTS_A_SERVICE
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


@STARTS_A_SERVICE
@pytest.mark.parametrize("how", ["off-in-rlx", "off-in-login-items", "item-removed"])
def test_the_installers_step_never_starts_a_service_the_person_turned_off(
    how: str, login_os: LoginOs, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Turned off in App settings (or ``rlx service uninstall``), in System Settings' Login Items,
    or its item removed: the step leaves the service stopped. No start at all: the OS is asked
    for nothing, ``start_service`` is never called, and nothing is spawned in its place, which
    the suite's refused spawn would only have said as "did not start" (review of #788, m1)."""
    _set_up(login_os)
    if how == "off-in-rlx":
        assert _rlx("service", "uninstall").exit_code == 0
    elif how == "off-in-login-items":
        login_os.reply("launchctl", "print-disabled", DOMAIN, said=DISABLED)
    else:
        _plist().unlink()
    login_os.calls.clear()
    starts = _count_starts(monkeypatch)

    by_installer = _rlx("service", "install", "--if-undecided")

    assert by_installer.exit_code == 0, by_installer.output
    assert starts == [], starts
    assert not _started_through_the_os(login_os), login_os.calls
    assert "runs" not in by_installer.output, by_installer.output
    assert service_host.NOT_STARTED not in by_installer.output, by_installer.output


def _count_starts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every start the code under test asks for, in order: ``start_service`` (which goes on as
    it would), and the spawn it falls back on (refused, as the suite refuses it)."""
    starts: list[str] = []
    start = service_host.start_service

    def counted(**kwargs: Any) -> Any:
        starts.append("start_service")
        return start(**kwargs)

    def spawned(command: Any, out: Any) -> Any:
        starts.append("spawn")
        raise service_host.ServiceError("a test may not start a real rlx service")

    monkeypatch.setattr(service_host, "start_service", counted)
    monkeypatch.setattr(service_host, "_spawn_service", spawned)
    return starts


@STARTS_A_SERVICE
@pytest.mark.parametrize("fails", ["stop", "start"])
def test_a_restart_that_fails_says_whether_the_old_release_still_runs(
    fails: str, login_os: LoginOs, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A service of another release the step could not stop still runs that release, and says
    so; one it stopped and then could not start leaves nothing running, and says that, never
    that the old one still runs (review of #788, m2)."""
    _set_up(login_os)
    running.before = AnInstance(4242, "0.10.1")
    if fails == "stop":
        stuck = "the rlx service (pid 4242) did not stop within 10 s; it may still be finishing"

        def stop(**_: Any) -> bool:
            raise service_host.ServiceError(stuck)

        monkeypatch.setattr(service_host, "stop_service", stop)
    else:

        def start(**_: Any) -> Any:
            said = f"{service_host.NOT_STARTED} within 10 s (pid 77): boom"
            raise service_host.ServiceError(said)

        monkeypatch.setattr(service_host, "start_service", start)

    by_installer = _rlx("service", "install", "--if-undecided")

    assert by_installer.exit_code == 0, by_installer.output
    said = " ".join(by_installer.output.split())
    if fails == "stop":
        assert running.stopped == []
        assert f"the rlx service still runs rlx 0.10.1: {stuck}" in said, said
        assert "nothing runs" not in said, said
    else:
        assert running.stopped == [4242] and running() is None
        assert (
            "nothing runs now: the rlx service of rlx 0.10.1 stopped, then the rlx service did "
            "not start within 10 s (pid 77): boom"
        ) in said, said
        assert "still runs" not in said, said
        assert said.count("did not start") == 1, said


@pytest.mark.parametrize(
    "why",
    [
        f"{service_host.NOT_STARTED}: it wrote nothing in its log",
        f"{service_host.NOT_STARTED} within 10 s (pid 77): boom",
        service_host.NOT_HERE,
    ],
)
def test_a_failed_start_says_it_did_not_start_once(
    why: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``start_as_set`` (the step, the home's move) and the Tray row pass a start's own words on:
    they say it did not start already, and were wrapped in a second "did not start" (review of
    #788, n1). A reason that does not say it gets the words once."""
    from aisquare.cli.ui.views import settings_tray

    def start(**_: Any) -> Any:
        raise service_host.ServiceError(why)

    monkeypatch.setattr(service_host, "running_service", lambda **_: None)
    monkeypatch.setattr(service_host, "start_service", start)

    said = service_host.start_as_set(ran=True)
    line = settings_tray.not_started(why)

    assert said is not None and said.count("did not start") == 1, said
    assert line.count("did not start") == 1, line
    assert line.startswith("rlx's service did not start"), line
    rest = why.removeprefix(service_host.NOT_STARTED).removeprefix(": ")
    assert said.endswith(rest) and line.endswith(rest), (said, line)


@STARTS_A_SERVICE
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


@STARTS_A_SERVICE
def test_the_installers_step_leaves_a_service_of_this_release_as_it_runs(
    login_os: LoginOs, running: Running
) -> None:
    _set_up(login_os)
    running.before = AnInstance(4242, __version__)

    by_installer = _rlx("service", "install", "--if-undecided")

    assert by_installer.exit_code == 0, by_installer.output
    assert running.stopped == [] and not _started_through_the_os(login_os)
    assert "the rlx service runs (pid 4242)" in by_installer.output


# --- the upgrade's refresh, by the install it put in place --------------------------------------


@STARTS_A_SERVICE
def test_the_upgrades_refresh_starts_a_service_that_starts_at_login_from_its_new_item(
    login_os: LoginOs, running: Running, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every upgrade has the install it put in place rewrite the login item (``rlx service
    refresh``, ``lifecycle._refresh_the_login_item``), whichever release runs the upgrade, and
    one before this starts again only a service that ran before it: the owner's 0.10.2.1 starts
    no other on its way to this one. So the step starts one that starts at login, as the
    installers' step does, once the item is rewritten: the OS starts it from the item this
    install writes."""
    _set_up(login_os)
    monkeypatch.setenv("PATH", os.pathsep.join((str(tmp_path / "new-bin"), "/usr/bin")))
    order: list[str] = []
    write = service_login._write_item

    def written(item: Path, body: bytes) -> None:
        order.append("written")
        write(item, body)

    def asked(argv: Any) -> Any:
        order.append(" ".join(str(word) for word in argv[:2]))
        return login_os.run(argv)

    monkeypatch.setattr(service_login, "_write_item", written)
    monkeypatch.setattr(service_login, "_service_manager", asked)

    refreshed = _rlx("--json", "service", "refresh")

    assert refreshed.exit_code == 0, refreshed.output
    assert json.loads(refreshed.stdout) == {
        "refreshed": True,
        "service": "the rlx service runs now (pid 5150), as it starts at login",
    }
    first_start = min(
        order.index(start)
        for start in ("launchctl kickstart", "launchctl bootstrap")
        if start in order
    )
    assert order.index("written") < first_start, order


@STARTS_A_SERVICE
@pytest.mark.parametrize("how", ["off-in-rlx", "off-in-login-items", "item-removed"])
def test_the_upgrades_refresh_never_starts_a_service_the_person_turned_off(
    how: str, login_os: LoginOs, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refresh, as the installers' step: a service turned off in rlx, in Login Items or by
    removing its item is never started, not even spawned in the OS's place."""
    _set_up(login_os)
    if how == "off-in-rlx":
        assert _rlx("service", "uninstall").exit_code == 0
    elif how == "off-in-login-items":
        login_os.reply("launchctl", "print-disabled", DOMAIN, said=DISABLED)
    else:
        _plist().unlink()
    login_os.calls.clear()
    starts = _count_starts(monkeypatch)

    refreshed = _rlx("--json", "service", "refresh")

    assert refreshed.exit_code == 0, refreshed.output
    assert starts == [], starts
    assert not _started_through_the_os(login_os), login_os.calls
    assert json.loads(refreshed.stdout)["service"] is None, refreshed.stdout


# --- native Windows: no service of its own, none started or stopped ------------------------------


def test_on_native_windows_the_steps_leave_the_service_be(
    login_os: LoginOs, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Native Windows has no rlx service of its own: it runs inside WSL, where the installers'
    step and the upgrade's refresh run as on Linux (``service_host.NOT_HERE``). On Windows itself
    they stop none and start none, whatever runs, and say nothing of a service; the login item is
    the clean no-op ``test_service_at_login`` pins (#1879). Run as Windows on every OS, and
    natively on the Windows leg."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(service_login, "_platform", lambda: "win32")
    running.before = AnInstance(4242, "0.10.1")
    starts = _count_starts(monkeypatch)

    by_installer = _rlx("--json", "service", "install", "--if-undecided")
    refreshed = _rlx("--json", "service", "refresh")

    assert by_installer.exit_code == 0, by_installer.output
    assert refreshed.exit_code == 0, refreshed.output
    step = json.loads(by_installer.stdout)
    assert step["service"] is None and service_login.NOT_HERE in step["said"], step
    assert json.loads(refreshed.stdout) == {"refreshed": False, "service": None}
    assert running.stopped == [] and starts == [], (running.stopped, starts)
    assert login_os.calls == [], login_os.calls
