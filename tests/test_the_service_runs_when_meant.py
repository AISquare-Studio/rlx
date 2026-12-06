"""SV2: on a Mac, rlx's service runs, and its menu bar icon shows, whenever it is meant to run.

The owner's Mac (2026-12-05, read-only): the login item was in place, launchd had never loaded it,
``[service]`` was never chosen, and the service had never run; the Mac had not logged in since the
item was written. Nothing loads an item in place but unloaded except a step of an install or an
update, whose words were thrown away, and asq, where the owner lives, never started the service.

Now asq's start starts it, quietly, once per start, when it is meant to run
(``service_login.meant_to_run``: on at login, or undecided on the default home), through the OS
where its login item is set up (which loads one launchd has not); never one the person turned off.
One that will not start is the Doctor's service row's to say, with why (whether the icon is up is
SV3's line there). Every update ends with it running on the new release, from either starting
point: a service of the old release running, or none. ``rlx service install`` ends with it
running, and the installer shows the step's own words (tests/test_install_script_functions.py).

No test runs the real ``launchctl`` or writes the real ``~/Library/LaunchAgents``
(``tests/conftest.py::no_real_login_item``), and none starts a real service (``no_real_service``).
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from textual.app import App
from typer.testing import CliRunner

from aisquare.cli.app import app as cli_app
from aisquare.cli.ui import app as ui_app
from aisquare.cli.ui import instance_gate
from aisquare.cli.ui.app import FleetApp
from aisquare.core import instance_scan, instances, paths
from aisquare.core.config import load_config, save_config
from aisquare.core.version import __version__
from aisquare.models import CheckStatus
from aisquare.services import diagnostics, service_host, service_login
from aisquare.services import updates as updates_service
from tests.asq_elsewhere import asq_running
from tests.conftest import LoginOs
from tests.test_the_service_runs_after_an_install import STARTS, AnInstance, Running
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.ui_workers import settle_page

no_real_tmux = _no_real_tmux

STARTS_A_SERVICE = pytest.mark.skipif(
    sys.platform == "win32",
    reason="native Windows has no rlx service of its own (service_host.NOT_HERE)",
)
NOT_LOADED = "Could not find service in domain for user gui: 501"
OLDER = "0.10.2"
"""A release before this one, whatever this tree says: until the train's bump it says 0.10.2.1,
the owner's, which would read here as this release."""
_LIVE_INSTANCES = instances.live_instances
"""The registry's own read, which :func:`default_home` stands in for."""


@pytest.fixture(autouse=True)
def default_home(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default home (no variable names it, as for a person), no CI, a local login session,
    an installed rlx (the suite runs from a checkout), nothing else registered (the suite's own
    registry is the test's), and no earlier start of asq's remembered."""
    monkeypatch.setattr(service_login, "_named_home", lambda: None)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(service_host, "keychain_out_of_reach", lambda: False)
    monkeypatch.setattr(service_login, "not_an_install", lambda: None)
    monkeypatch.setattr(instances, "live_instances", lambda **_: [])
    monkeypatch.setattr(service_host, "_last_start", None)


@pytest.fixture
def login_os(no_real_login_item: LoginOs) -> LoginOs:
    return no_real_login_item


@pytest.fixture
def running(login_os: LoginOs, monkeypatch: pytest.MonkeyPatch) -> Running:
    found = Running(login_os)
    monkeypatch.setattr(service_host, "running_service", found)
    monkeypatch.setattr(service_host, "stop_service", found.stop)
    return found


def _plist() -> Path:
    return service_login.item_path("launchd")


def _the_owners_item(login_os: LoginOs) -> None:
    """The owner's Mac: rlx's item in place, launchd with no job by its label, nothing chosen."""
    paths.aisquare_home().mkdir(parents=True, exist_ok=True)
    service_login._write_item(_plist(), service_login.item_body("launchd"))
    login_os.reply("launchctl", "print", code=113, said=NOT_LOADED)
    assert service_login.read_choice() is None


def _choose(on: bool | None) -> None:
    paths.aisquare_home().mkdir(parents=True, exist_ok=True)
    config = load_config()
    config.service.start_at_login = on
    save_config(config)


def _another_release() -> instances.Instance:
    now = datetime.now(UTC)
    return instances.Instance(
        id="asq-old",
        version=OLDER,
        schema=instances.describe_this_process().schema,
        kind="native",
        host=instances.host_name(),
        pid=4242,
        tty=None,
        started_at=now,
        heartbeat=now,
    )


# --- the rule: meant to run -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "meant"),
    [
        ("the-owners-item", True),
        ("chosen-on", True),
        ("undecided-no-item", True),
        ("undecided-a-named-home", False),
        ("off-in-rlx", False),
        ("removed-outside-rlx", False),
        ("off-in-login-items", False),
        ("config-unreadable", False),
    ],
)
def test_the_service_is_meant_to_run_unless_the_person_turned_it_off(
    case: str, meant: bool, login_os: LoginOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On at login, or undecided on the default home (on by default); never off in rlx, in Login
    Items, removed outside rlx while the choice says on, a named home nobody asked for, or a
    choice that cannot be read."""
    paths.aisquare_home().mkdir(parents=True, exist_ok=True)
    if case in ("the-owners-item", "off-in-login-items"):
        _the_owners_item(login_os)
    if case == "chosen-on":
        _the_owners_item(login_os)
        _choose(True)
    if case == "undecided-a-named-home":
        monkeypatch.setattr(service_login, "_named_home", lambda: Path("/elsewhere"))
    if case == "off-in-rlx":
        _choose(False)
    if case == "removed-outside-rlx":
        _choose(True)
    if case == "off-in-login-items":
        login_os.reply(
            "launchctl",
            "print-disabled",
            said=f'disabled services = {{\n\t"{service_login.LABEL}" => disabled\n}}',
        )
    if case == "config-unreadable":
        paths.config_path().write_text("[service\n", encoding="utf-8")

    assert service_login.meant_to_run() is meant


# --- asq's start ----------------------------------------------------------------------------------


@STARTS_A_SERVICE
def test_asqs_start_loads_the_owners_unloaded_item_and_the_service_runs(
    login_os: LoginOs, running: Running
) -> None:
    """The owner's case: an item launchd never loaded is loaded (bootstrapped), which starts the
    service, as the next login would; not left for that login."""
    _the_owners_item(login_os)

    outcome = service_host.start_when_meant()

    assert outcome == service_host.AtStart(started=True)
    assert ("launchctl", "bootstrap", "gui/501", str(_plist())) in login_os.calls
    assert running() is not None


@STARTS_A_SERVICE
def test_asqs_start_sets_up_an_undecided_default_homes_item_first_and_launchd_starts_it(
    login_os: LoginOs, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Undecided on the default home, no item yet: on by default, so it runs. The item is set up
    first, as the installers set it up (review of #876, MINOR 4), so the service is launchd's, its
    own responsible process, and comes back after a reboot; never started directly."""
    monkeypatch.setattr(service_host, "_spawn_service", _no_spawn)
    paths.aisquare_home().mkdir(parents=True, exist_ok=True)
    assert service_login.on_by_default(), "control: on by default, no item"

    assert service_host.start_when_meant() == service_host.AtStart(started=True)
    assert _plist().exists() and service_login.read_choice() is True
    assert any(call[:2] in STARTS for call in login_os.calls), login_os.calls
    assert running() is not None


@STARTS_A_SERVICE
@pytest.mark.parametrize("case", ["runs-already", "off-in-rlx", "off-in-login-items", "removed"])
def test_asqs_start_leaves_a_running_or_turned_off_service_be(
    case: str, login_os: LoginOs, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One that runs is left as it is; one the person turned off stays off: nothing asked of the
    OS that starts it, nothing started directly."""
    monkeypatch.setattr(service_host, "_spawn_service", _no_spawn)
    if case == "runs-already":
        running.before = AnInstance(77, __version__)
        _the_owners_item(login_os)
    elif case == "off-in-rlx":
        _choose(False)
    elif case == "off-in-login-items":
        _the_owners_item(login_os)
        login_os.reply(
            "launchctl",
            "print-disabled",
            said=f'disabled services = {{\n\t"{service_login.LABEL}" => disabled\n}}',
        )
    else:
        _choose(True)  # on, and its item removed outside rlx

    assert service_host.start_when_meant() == service_host.AtStart()
    assert not any(call[:2] in STARTS for call in login_os.calls), login_os.calls


def _no_spawn(command: Any, out: Any) -> Any:
    raise AssertionError(f"started directly: {command}")


@STARTS_A_SERVICE
def test_beside_an_rlx_of_another_release_it_says_why_and_tries_nothing(
    login_os: LoginOs, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The release gate refuses a service beside a live asq of another release, and at login
    that refusal exits 0, which launchd never retries: asq's start says why at once, for the
    Doctor, and asks nothing of the OS (no ten seconds waiting for a start that is refused)."""
    _the_owners_item(login_os)
    old = _another_release()
    monkeypatch.setattr(instances, "live_instances", lambda **_: [old])
    monkeypatch.setattr(service_host, "_spawn_service", _no_spawn)

    outcome = service_host.start_when_meant()

    assert outcome.started is False and outcome.why_not is not None
    assert outcome.why_not.startswith(service_host.NOT_STARTED + ": ")
    assert f"{old.label} runs another release on this home" in outcome.why_not
    assert not any(call[:2] in STARTS for call in login_os.calls), login_os.calls


@STARTS_A_SERVICE
def test_from_an_ssh_login_it_is_left_to_the_os_never_started_directly(
    login_os: LoginOs, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From an SSH login the OS is asked; a copy started directly there would hold the home's
    one service where the login Keychain and the menu bar are out of reach."""
    _the_owners_item(login_os)
    login_os.reply("launchctl", "bootstrap", code=125, said="Domain does not support it")
    monkeypatch.setattr(service_host, "keychain_out_of_reach", lambda: True)
    monkeypatch.setattr(service_host, "_spawn_service", _no_spawn)
    monkeypatch.setattr(service_login, "wait_for", lambda found, timeout: found())

    outcome = service_host.start_when_meant()

    assert outcome == service_host.AtStart(
        why_not=service_host.not_started(service_host.FROM_AN_SSH_LOGIN)
    )


@STARTS_A_SERVICE
def test_a_start_that_fails_is_said_for_the_doctor_and_never_raises(
    login_os: LoginOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    _the_owners_item(login_os)
    monkeypatch.setattr(service_host, "running_service", lambda **_: None)

    def refused(**_: Any) -> Any:
        raise service_host.ServiceError(f"{service_host.NOT_STARTED}: its log said why")

    monkeypatch.setattr(service_host, "start_service", refused)
    why = f"{service_host.NOT_STARTED}: its log said why"

    assert service_host.start_when_meant() == service_host.AtStart(why_not=why)
    assert service_host.last_start_why() == why, "kept for the Doctor's row"
    row = _row(monkeypatch)
    assert row.status is CheckStatus.warn
    assert row.detail == f"not running, so the tray does not show; it starts at login; {why}"


@STARTS_A_SERVICE
def test_a_start_another_asq_won_reads_as_running_not_failed(
    login_os: LoginOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two asqs opened at once: the second's start is refused as one runs already, which is no
    failure for the Doctor to say."""
    _the_owners_item(login_os)
    runs: list[AnInstance] = []
    monkeypatch.setattr(service_host, "running_service", lambda **_: runs[0] if runs else None)

    def refused(**_: Any) -> Any:
        runs.append(AnInstance(77, __version__))  # the other asq's, started meanwhile
        raise service_host.ServiceError("the rlx service already runs on this home (pid 77)")

    monkeypatch.setattr(service_host, "start_service", refused)

    assert service_host.start_when_meant() == service_host.AtStart()


# --- a stop the person asked for stays stopped (review of #876, MAJOR 1) --------------------------


def _stopped_by_you(running: Running) -> None:
    """``rlx service stop``, as a person runs it (the tray's Quit rlx now runs it too), with a
    service of this release running from the owner's item."""
    _the_owners_item(running.login_os)
    running.before = AnInstance(4242, __version__)
    stopped = CliRunner().invoke(cli_app, ["service", "stop"])
    assert stopped.exit_code == 0, stopped.output
    assert running.stopped == [4242] and running() is None


@STARTS_A_SERVICE
def test_a_stop_the_person_asked_for_holds_at_asqs_start_and_reads_ok(
    login_os: LoginOs, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is still meant to run (it starts at login), and nothing runs: asq's start leaves it
    stopped, and the Doctor's row is ok, stopped by you, with the start button: nothing failed,
    so no warning (RELAX)."""
    monkeypatch.setattr(service_host, "_spawn_service", _no_spawn)
    _stopped_by_you(running)
    assert service_login.meant_to_run(), "control: still meant to run"

    assert service_host.start_when_meant() == service_host.AtStart()
    assert not any(call[:2] in STARTS for call in login_os.calls), login_os.calls
    row = _row(monkeypatch)
    assert row.status is CheckStatus.ok
    assert row.detail.startswith(
        f"not running: {service_host.STOPPED_BY_YOU}, so the tray does not show; it starts at login"
    ), row.detail
    assert row.fix is None and row.offer is not None, "the start button, quiet: no warning's fix"


def _next_login() -> None:
    """launchd's start at the next login: ``rlx service run --at-login``, the home's service for a
    moment (asked to stop at once)."""
    stop = threading.Event()
    stop.set()
    service_host.run_service(stop=stop, parts=[], signals=False)


@STARTS_A_SERVICE
@pytest.mark.parametrize("ended_by", ["service-start", "an-install", "an-update", "the-next-login"])
def test_a_stop_holds_until_a_start_someone_asks_for_an_install_an_update_or_the_next_login(
    ended_by: str, login_os: LoginOs, running: Running
) -> None:
    """Any of these ends the stop; asq's next start then starts it again when it is not running."""
    _stopped_by_you(running)
    assert service_host.stopped_by_you(), "control: the stop is recorded"

    if ended_by == "the-next-login":
        _next_login()
    else:
        argv = {
            "service-start": ["service", "start"],
            "an-install": ["service", "install", "--if-undecided"],
            "an-update": ["service", "refresh"],
        }[ended_by]
        done = CliRunner().invoke(cli_app, argv)
        assert done.exit_code == 0, done.output
        assert running() is not None, "started"

    assert not service_host.stopped_by_you()


# --- from a checkout, a development venv or uvx: only through the OS (review of #876, MINOR 2) ----


@STARTS_A_SERVICE
@pytest.mark.parametrize("home", ["owners-item", "no-item"])
def test_from_a_checkout_asqs_start_goes_only_through_the_os(
    home: str, login_os: LoginOs, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An asq from a checkout, a development venv or uvx must never make its own code the home's
    service: through the item's installed rlx, or not at all, said for the Doctor; no item is set
    up from here either (``entry_point`` refuses one)."""
    how = "an editable install of /src/rlx (uv)"
    monkeypatch.setattr(service_login, "not_an_install", lambda: how)
    monkeypatch.setattr(service_host, "_spawn_service", _no_spawn)

    def register_by_default(**_: Any) -> str:
        raise AssertionError("an item set up from a checkout")

    monkeypatch.setattr(service_login, "register_by_default", register_by_default)
    if home == "owners-item":
        _the_owners_item(login_os)
    else:
        paths.aisquare_home().mkdir(parents=True, exist_ok=True)

    outcome = service_host.start_when_meant()

    if home == "owners-item":
        assert outcome == service_host.AtStart(started=True)
        assert ("launchctl", "bootstrap", "gui/501", str(_plist())) in login_os.calls
    else:
        assert outcome.started is False and outcome.why_not is not None
        assert f"this rlx is {how}" in outcome.why_not
        assert running() is None


# --- every update: it runs on the new release, from either starting point ------------------------


def _from(start: str, home: str, running: Running, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The update's starting point (seq 8722): a service of the old release running, as on the
    owner's Mac since 18:17 (``old-runs``), or none (``none-runs``), as on most of the dev team's;
    on the owner's home (its item in place, nothing chosen) or one with no item yet, which is on by
    default (``no-item``). Every start asked for, in order: through the OS, or here."""
    started: list[str] = []
    if start == "old-runs":
        running.before = AnInstance(4242, OLDER)
    if home == "owners-item":
        _the_owners_item(running.login_os)
        return started
    paths.aisquare_home().mkdir(parents=True, exist_ok=True)

    def start_service(**_: Any) -> AnInstance:
        started.append("here")
        running.before = AnInstance(5150, __version__)  # it runs now, on this release
        return running.before

    monkeypatch.setattr(service_host, "start_service", start_service)
    return started


_STARTING_POINTS = pytest.mark.parametrize(
    ("start", "home"),
    [
        ("old-runs", "owners-item"),
        ("none-runs", "owners-item"),
        ("old-runs", "no-item"),
        ("none-runs", "no-item"),
    ],
)


@STARTS_A_SERVICE
@_STARTING_POINTS
def test_the_installers_step_ends_with_this_release_running_from_either_starting_point(
    start: str, home: str, login_os: LoginOs, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The installer, fresh or run again: its step (``service install --if-undecided``, whose
    words it now shows) ends with the service running on the release it put in place. An old
    one goes, and the new one starts through the OS from the item the step sets up."""
    _from(start, home, running, monkeypatch)

    by_installer = CliRunner().invoke(cli_app, ["service", "install", "--if-undecided"])

    assert by_installer.exit_code == 0, by_installer.output
    now = running()
    assert now is not None and now.version == __version__, by_installer.output
    assert running.stopped == ([4242] if start == "old-runs" else [])
    assert any(call[:2] in STARTS for call in login_os.calls), login_os.calls


@STARTS_A_SERVICE
@_STARTING_POINTS
def test_every_updates_refresh_ends_with_this_release_running_from_either_starting_point(
    start: str, home: str, login_os: LoginOs, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``rlx upgrade``, asq's Update and Doctor's Update are one upgrade, and every upgrade, of
    whichever release, has the install it put in place run ``rlx service refresh``: 0.10.2.1's
    stops a running service first and then only finds the one this step started
    (``start_service`` returns one that runs). So this step ends with it running on this
    release. One of the old release that still runs is stopped and started again here. With no
    item, it is on by default and is started here, which the step never did (SV2): the item is
    the installers', and an upgrade never makes one."""
    started = _from(start, home, running, monkeypatch)

    refreshed = CliRunner().invoke(cli_app, ["--json", "service", "refresh"])

    assert refreshed.exit_code == 0, refreshed.output
    now = running()
    assert now is not None and now.version == __version__, refreshed.output
    said = json.loads(refreshed.stdout)["service"]
    if start == "old-runs":
        assert running.stopped == [4242]
        assert said == f"the rlx service runs again (pid 5150), on rlx {__version__}"
    elif home == "owners-item":
        assert said == "the rlx service runs now (pid 5150), as it starts at login"
    else:
        assert said == "the rlx service runs now (pid 5150), as it is on by default"
    assert started == ([] if home == "owners-item" else ["here"])
    assert not _plist().exists() or home == "owners-item", "an upgrade never makes the item"


# --- asq: once per start, quietly ---------------------------------------------------------------


def _open_asq(
    service_start: ui_app.ServiceStart | None, *, after_update: bool = False
) -> tuple[list[str], int]:
    """One asq start, ticking its refresh a few times: every toast it asked for, and how many
    times the Doctor ran. The start ends once the start-up checks have begun, so a read again
    after it is a second run, never one that takes the place of a first not yet begun (the
    Doctor's worker is exclusive)."""
    doctors: list[int] = []
    first_read = threading.Event()

    def doctor() -> list[Any]:
        doctors.append(1)
        first_read.set()
        return []

    def start() -> service_host.AtStart:
        assert service_start is not None
        first_read.wait(10)
        return service_start()

    app = FleetApp(
        refresh_seconds=0.05,
        doctor=doctor,
        service_start=None if service_start is None else start,
        after_update=after_update,
    )
    said = _toasts_of(app)

    async def run() -> None:
        async with app.run_test(size=(140, 40), notifications=True) as pilot:
            await settle_page(app)
            await pilot.pause(0.3)  # several refresh ticks
            await settle_page(app)

    asyncio.run(run())
    return said, len(doctors)


def _toasts_of(app: FleetApp) -> list[str]:
    """Every toast ``app`` asks for, as it asks: the screen shows only the newest three, and a
    start with no network has its headroom warnings to show, which put a later one under
    "+N more" (a toast added to the start's end went unseen there)."""
    said: list[str] = []
    notify = app.notify

    def spy(message: Any, *args: Any, **kwargs: Any) -> None:
        said.append(str(message))
        notify(message, *args, **kwargs)

    app.notify = spy  # type: ignore[method-assign]
    return said


@pytest.mark.parametrize("after_update", [False, True], ids=["a-start", "the-update-reopen"])
@pytest.mark.parametrize("started", [False, True])
def test_asq_starts_the_service_once_per_start_quietly(
    monkeypatch: pytest.MonkeyPatch, after_update: bool, started: bool
) -> None:
    """Once per start, the update's reopen among them, never on a tick; no toast, no bell. A
    start that started it reads the Doctor again (its first read may predate the start)."""
    if after_update:
        monkeypatch.setattr(updates_service, "reattach_after_update", lambda: None)
    rang: list[str] = []
    monkeypatch.setattr(App, "bell", lambda _app: rang.append("bell"))
    asked: list[str] = []

    def service_start() -> service_host.AtStart:
        asked.append("start")
        return service_host.AtStart(started=started)

    toasts, doctors = _open_asq(service_start, after_update=after_update)

    assert asked == ["start"]
    assert doctors == (2 if started else 1)
    assert not any("service" in toast for toast in toasts), toasts
    assert rang == []


def test_a_start_that_failed_is_no_toast_and_no_bell(monkeypatch: pytest.MonkeyPatch) -> None:
    rang: list[str] = []
    monkeypatch.setattr(App, "bell", lambda _app: rang.append("bell"))
    why = f"{service_host.NOT_STARTED}: asq 0.10.2.1 (pid 4242) runs another release"

    toasts, doctors = _open_asq(lambda: service_host.AtStart(why_not=why))

    assert not any("service" in toast for toast in toasts), toasts
    assert (rang, doctors) == ([], 2), "the Doctor read again, for the start's why"


def test_an_app_a_test_builds_starts_no_service(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the asq a person opens starts it (``run_ui``); a FleetApp built without the seam
    starts no worker for it."""
    asked: list[str] = []
    started: list[str] = []
    real = ui_app.FleetApp._start_the_service

    def spy(self: FleetApp) -> None:
        asked.append("asked")
        real(self)

    def start_when_meant() -> service_host.AtStart:
        started.append("started")
        return service_host.AtStart(started=True)

    monkeypatch.setattr(ui_app.FleetApp, "_start_the_service", spy)
    monkeypatch.setattr(service_host, "start_when_meant", start_when_meant)

    _toasts, doctors = _open_asq(None)

    assert asked == ["asked"], "control: the start is asked at mount"
    assert (started, doctors) == ([], 1)


_NO_PID = 4_194_305
"""A pid no process has: above every system's highest (Linux's ``pid_max`` at most 2^22)."""


@STARTS_A_SERVICE
@pytest.mark.parametrize("old_kind", ["native", "service"], ids=["an-old-asq", "an-old-service"])
def test_the_reopen_after_the_update_starts_the_service_once_the_old_release_has_quit(
    old_kind: instances.Kind,
    login_os: LoginOs,
    running: Running,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first start after 0.10.2.1 to 0.10.3 (seq 8701, 8722): the service is started on the
    new release only once the old release's rlx has gone: an asq open elsewhere, or its service,
    if the update's own start again (``service refresh``) did not replace it. Beside an old asq,
    the release gate would refuse the service, and at login that refusal exits 0, never retried:
    so asq's start holds back; an old service that runs, it leaves be. ``run_ui`` passes the
    instance gate first, which asks the old one to quit and waits for it to go, and only then runs
    the app whose start starts the service: once, quietly, on the update's reopen. The real
    registry and gate; the old one stands in from here (``tests/asq_elsewhere.py``)."""
    monkeypatch.setattr(instances, "live_instances", _LIVE_INSTANCES)
    monkeypatch.setattr(instances, "attached_kind", lambda env=None: "native")  # no tmux asked
    monkeypatch.setattr(instance_scan, "unregistered_uis", lambda registered: [])  # no ps
    monkeypatch.setattr(instance_gate, "_interactive", lambda: True)
    monkeypatch.setattr(updates_service, "check_for_release", lambda now=None: None)
    monkeypatch.setattr(updates_service, "reattach_after_update", lambda: None)
    rang: list[str] = []
    monkeypatch.setattr(App, "bell", lambda _app: rang.append("bell"))
    _the_owners_item(login_os)
    order: list[object] = []
    old_asq = ExitStack()
    old = old_asq.enter_context(asq_running(version=OLDER, kind=old_kind, pid=_NO_PID))
    if old_kind == "service":
        running.before = AnInstance(_NO_PID, OLDER)

    def confirm(question: str) -> bool:
        order.append(question)
        return True

    def request_quit(instance: instances.Instance, *, by: instances.Instance) -> None:
        order.append(f"asked {instance.label} to quit")
        old_asq.close()  # it quits: its record and its lock go
        running.before = None

    start_when_meant = service_host.start_when_meant

    def start() -> service_host.AtStart:
        outcome = start_when_meant()
        order.append(outcome)
        return outcome

    monkeypatch.setattr(instance_gate, "_confirm", confirm)
    monkeypatch.setattr(instances, "request_quit", request_quit)
    monkeypatch.setattr(service_host, "start_when_meant", start)
    said: list[str] = []
    doctors: list[int] = []

    def doctor() -> list[Any]:
        doctors.append(1)
        return []

    def run(app: FleetApp) -> None:
        """The app ``run_ui`` built, run headless as :func:`_open_asq` runs one."""
        spied = _toasts_of(app)

        async def drive() -> None:
            async with app.run_test(size=(140, 40), notifications=True) as pilot:
                await settle_page(app)
                await pilot.pause(0.3)
                await settle_page(app)

        try:
            asyncio.run(drive())
        finally:
            said.extend(spied)

    monkeypatch.setattr(FleetApp, "run", run)
    held = start_when_meant()
    if old_kind == "native":
        assert held.why_not is not None and f"{old.label} runs another release" in held.why_not
    else:
        assert held == service_host.AtStart(), "one runs: the gate, not the start, ends it"
    assert not any(call[:2] in STARTS for call in login_os.calls), "control: none started beside it"

    ui_app.run_ui(after_update=True, doctor=doctor, refresh_seconds=0.05)

    assert order == [
        instance_gate.QUESTION,
        f"asked {old.label} to quit",
        service_host.AtStart(started=True),
    ]
    assert [call for call in login_os.calls if call[:2] in STARTS] == [
        ("launchctl", "bootstrap", "gui/501", str(_plist()))
    ]
    assert running() is not None and len(doctors) == 2
    assert not any("service" in toast.lower() for toast in said), said
    assert rang == [] and instances.this_registration() is None


# --- the Doctor's service row ---------------------------------------------------------------------


def _row(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The Doctor's service row, with no service running."""
    paths.aisquare_home().mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(service_host, "service_status", lambda: SimpleNamespace(instance=None))
    row = diagnostics._check_service()
    assert row is not None
    return row


@STARTS_A_SERVICE
def test_the_doctor_names_the_rlx_that_holds_the_service_back(
    login_os: LoginOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    _the_owners_item(login_os)
    old = _another_release()
    monkeypatch.setattr(instances, "live_instances", lambda **_: [old])

    row = _row(monkeypatch)

    assert row.status is CheckStatus.warn
    assert row.detail.startswith("not running, so the tray does not show; it starts at login; ")
    assert f"{old.label} runs another release on this home" in row.detail
    assert "not started:" not in row.detail
    assert row.fix is not None


@STARTS_A_SERVICE
def test_an_undecided_default_home_with_no_service_is_a_warning(
    login_os: LoginOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On by default and not running: rlx failed to start it, which warns (no bell, no need)."""
    row = _row(monkeypatch)

    assert row.status is CheckStatus.warn
    assert row.detail == (
        "not running, so the tray does not show; it does not start at login: "
        f"{service_login.NEVER_ON}"
    )


# --- rlx service install --------------------------------------------------------------------------


@STARTS_A_SERVICE
def test_service_install_starts_it_now_when_launchd_cannot_load_it(
    login_os: LoginOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over SSH, say, launchd will not load the item into this session: the install still ends
    with the service running, started here, and says so; not only "at your next login"."""
    login_os.reply("launchctl", "print", code=113, said=NOT_LOADED)
    login_os.reply("launchctl", "bootstrap", code=125, said="Domain does not support it")
    runs: list[AnInstance] = []
    monkeypatch.setattr(service_host, "running_service", lambda **_: runs[0] if runs else None)

    def start_service(**_: Any) -> AnInstance:
        runs.append(AnInstance(5150, __version__))
        return runs[0]

    monkeypatch.setattr(service_host, "start_service", start_service)

    result = CliRunner().invoke(cli_app, ["service", "install", "--no-linger"])

    assert result.exit_code == 0, result.output
    assert len(runs) == 1
    assert "the rlx service runs now (pid 5150), as it starts at login" in result.output
