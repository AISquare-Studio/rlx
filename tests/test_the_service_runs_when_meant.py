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
import os
import plistlib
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
from aisquare.services import diagnostics, install_route, service_host, service_login
from aisquare.services import updates as updates_service
from tests.asq_elsewhere import asq_running
from tests.conftest import USER_HOME_VARS, LoginOs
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
    assert row.detail == (
        "not running, so the tray does not show; it starts at login; "
        "its last start failed: its log said why"
    )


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


class _Ended:
    """A service child that has ended, as ``subprocess.Popen`` gives it."""

    pid = 4343

    def poll(self) -> int:
        return 0

    def wait(self) -> int:
        return 0


@STARTS_A_SERVICE
def test_a_failed_childs_own_reason_is_said_once(
    login_os: LoginOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The child (``rlx service run``) ends saying ``✗ not started: <why>``: the start's words say
    why once, with no "did not start: ✗ not started:" (tester's NIT 1, seq 8825), which the
    installer and every update's refresh show."""
    why = "rlx 0.10.2 (pid 77) runs another release on this home"

    def ended(command: Any, out: Any) -> _Ended:
        out.write(f"✗ not started: {why}\n".encode())
        out.flush()
        return _Ended()

    monkeypatch.setattr(service_host, "_spawn_service", ended)
    monkeypatch.setattr(service_host, "running_service", lambda **_: None)
    paths.aisquare_home().mkdir(parents=True, exist_ok=True)

    with pytest.raises(service_host.ServiceError) as failed:
        service_host.start_service()

    assert str(failed.value) == f"{service_host.NOT_STARTED}: {why}"


def test_held_back_prunes_nothing_from_the_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """``held_back`` reads only (tester's NIT 2, seq 8825): a dead rlx's record stays for the
    registry's own readers to prune."""
    monkeypatch.setattr(instances, "live_instances", _LIVE_INSTANCES)
    with asq_running(hold_lock=False, version=OLDER) as dead:
        record = instances.registry_dir() / f"{dead.id}.json"

        assert service_host.held_back() is None, "a dead rlx holds nothing back"

        assert record.exists(), "pruned"
        assert _LIVE_INSTANCES() == [] and not record.exists(), "control: a record pruning takes"


_CHECKOUT = "an editable install of /src/rlx (uv)"


@STARTS_A_SERVICE
@pytest.mark.parametrize(
    ("why", "said"),
    [
        pytest.param(
            f"{service_host.NOT_STARTED}: its log said why",
            "its last start failed: its log said why",
            id="its-log",
        ),
        pytest.param(
            f"{service_host.NOT_STARTED} within 10 s (pid 4242): it wrote nothing",
            "its last start did not come up within 10 s (pid 4242): it wrote nothing",
            id="within-10-s",
        ),
        pytest.param(
            service_host.not_started(service_host._not_an_install(_CHECKOUT, item=True)),
            f"its last start failed: this rlx is {_CHECKOUT}, which starts the home's service "
            "only through its login item, and the OS did not start it from there; an installed "
            "rlx starts it",
            id="not-an-install",
        ),
        pytest.param(
            service_host.not_started(service_host._not_an_install(_CHECKOUT, item=False)),
            f"its last start failed: this rlx is {_CHECKOUT}, which starts the home's service "
            "only through its login item, and none is set up; an installed rlx sets one up and "
            "starts it",
            id="not-an-install-no-item",
        ),
        pytest.param(
            service_host.not_started(service_host.FROM_AN_SSH_LOGIN),
            f"its last start failed: {service_host.FROM_AN_SSH_LOGIN}",
            id="ssh",
        ),
        pytest.param(
            service_host.not_started(f"the {service_host.SERVICE} already runs on this home"),
            "its last start failed: the service already runs on this home",
            id="a-lost-race",
        ),
    ],
)
def test_the_doctor_in_asq_says_the_last_starts_why_naming_no_command(
    why: str, said: str, login_os: LoginOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R13 (review seq 8818): the start's own why begins ``the rlx service did not start``, which
    in asq reads as a command to type; the row says what the start met without those words."""
    from aisquare.cli.ui.views.doctor import names_a_command
    from aisquare.core import program

    _the_owners_item(login_os)
    monkeypatch.setattr(service_host, "_last_start", service_host.AtStart(why_not=why))
    monkeypatch.setattr(program, "_in_app", True)
    assert program.in_app() and names_a_command(why), "control: in asq, and the why names one"

    row = _row(monkeypatch)

    assert row.status is CheckStatus.warn
    assert row.detail == f"not running, so the tray does not show; it starts at login; {said}"
    assert not names_a_command(row.detail), row.detail


@STARTS_A_SERVICE
def test_a_start_someone_asks_for_forgets_asqs_last_start(
    login_os: LoginOs, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A start since asq's that failed (``rlx service start``, the Doctor's): its why is no longer
    the service's, should it stop again before asq's next start (review seq 8818, NIT E)."""
    _the_owners_item(login_os)
    why = f"{service_host.NOT_STARTED}: its log said why"
    monkeypatch.setattr(service_host, "_last_start", service_host.AtStart(why_not=why))
    assert service_host.last_start_why() == why, "control"

    started = CliRunner().invoke(cli_app, ["service", "start"])

    assert started.exit_code == 0, started.output
    assert running() is not None and service_host.last_start_why() is None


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
        assert "none is set up" in outcome.why_not, "not that the OS did not start one (NIT C)"
        assert running() is None


_NOT_AN_INSTALL = service_login.not_an_install
"""The real check, which :func:`default_home` stands in for."""


_A_WHEEL = (
    "installed from /src/rlx/dist/aisquare_cli-0.10.3-py3-none-any.whl (uv pip), not from PyPI"
)


@pytest.mark.parametrize(
    ("kind", "receipt", "said"),
    [
        pytest.param(install_route.EDITABLE, None, _CHECKOUT, id="editable"),
        pytest.param(install_route.VENV, None, "a development venv at /src/rlx/.venv", id="venv"),
        pytest.param(install_route.UVX, None, "a uvx run from uv's cache", id="uvx"),
        pytest.param(install_route.LOCAL_SOURCE, None, _A_WHEEL, id="a-wheel-in-a-plain-venv"),
        pytest.param(install_route.LOCAL_SOURCE, "a receipt", None, id="a-uv-tool-from-a-folder"),
        pytest.param(install_route.UV_TOOL, "a receipt", None, id="a-uv-tool"),
        pytest.param(
            None, None, "an rlx whose install could not be told (no route read)", id="untold"
        ),
    ],
)
def test_not_an_install_takes_one_that_cannot_be_told_as_no_install(
    kind: str | None, receipt: str | None, said: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A checkout, a development venv and uvx's cache are no install; nor is a plain venv with
    rlx from a local wheel, a folder or git (``uv pip install .``, no uv receipt), where a uv
    tool from the same is (tester's MINOR 1, seq 8825); nor, on the safe side, one whose
    install cannot be told (review seq 8818, NIT B)."""

    def detect() -> Any:
        if kind is None:
            raise OSError("no route read")
        described = said or f"a {kind} install at /src/rlx"  # an install is described too
        return SimpleNamespace(kind=kind, receipt=receipt, describe=lambda: described)

    monkeypatch.setattr(install_route, "detect", detect)

    assert _NOT_AN_INSTALL() == said


@STARTS_A_SERVICE
@pytest.mark.parametrize("case", ["undecided-no-item", "the-owners-item", "stopped-by-you"])
def test_from_a_checkout_the_doctors_row_is_ok_and_offers_no_start(
    case: str, login_os: LoginOs, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A checkout's, a development venv's or uvx's Doctor: its service row is not amber for good,
    and has no button, whose start would run that copy's code as the home's service; it says
    that the installed rlx runs it (tester's MINOR 3, seq 8825; RELAX)."""
    from aisquare.cli.ui.views.doctor import names_a_command
    from aisquare.core import program

    if case == "stopped-by-you":
        _stopped_by_you(running)
    elif case == "the-owners-item":
        _the_owners_item(login_os)
    assert case == "stopped-by-you" or service_login.meant_to_run(), "control: meant to run"
    monkeypatch.setattr(service_login, "not_an_install", lambda: _CHECKOUT)
    monkeypatch.setattr(program, "_in_app", True)

    row = _row(monkeypatch)

    assert row.status is CheckStatus.ok
    assert row.fix is None and row.offer is None, "no button runs the checkout's code"
    assert row.detail.startswith(
        "not running: stopped by you, " if case == "stopped-by-you" else "not running, so "
    ), row.detail
    assert row.detail.endswith(
        f"; this rlx is {_CHECKOUT}, which does not run the home's service: the installed rlx does"
    ), row.detail
    assert not names_a_command(row.detail), row.detail


# --- a scratch HOME never reaches the person's own service (the manager's ruling, seq 8825) -------

_NAMED_HOME = service_login._named_home
"""The real rule, which :func:`default_home` stands in for."""


def _home_folder_is(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``folder`` is the user's home folder as ``Path.home()`` reads it on this OS: ``HOME``,
    and on Windows ``USERPROFILE``, which is the one it reads there. Set by ``HOME`` alone, the
    account's own login read as a scratch one on Windows, its home tagged (WN1)."""
    for name in USER_HOME_VARS:
        monkeypatch.setenv(name, str(folder))


@pytest.fixture
def account(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """This account's own home folder, as the user database has it, with its default home made;
    HOME (and USERPROFILE on Windows) is set to it, and no variable names a home, as in a
    person's own login."""
    folder = tmp_path / "account"
    (folder / ".rlx").mkdir(parents=True)
    monkeypatch.setattr(service_login, "_named_home", _NAMED_HOME)
    monkeypatch.setattr(service_login, "_account_home", lambda: folder)
    _home_folder_is(folder, monkeypatch)
    monkeypatch.delenv(paths.HOME_ENV_VAR, raising=False)
    monkeypatch.delenv(paths.RLX_HOME_ENV, raising=False)
    return folder


@pytest.mark.parametrize(
    ("home", "variable", "default"),
    [
        pytest.param("account", None, True, id="a-persons-own-login"),
        pytest.param("account", "account/.rlx", True, id="a-variable-naming-it"),
        pytest.param("scratch", "account/.rlx", True, id="a-scratch-home-naming-it"),
        pytest.param("account", "account/elsewhere", False, id="a-named-home"),
        pytest.param("scratch", None, False, id="a-scratch-home"),
        pytest.param("scratch", "scratch/.rlx", False, id="a-scratch-homes-own-rlx"),
    ],
)
def test_the_default_home_is_the_accounts_own_whatever_home_says(
    home: str, variable: str | None, default: bool, account: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default home, with the default label and unit, is ~/.rlx in the account's own home
    folder, however it is reached. Under a scratch HOME (a sandbox's, a probe's, a harness's)
    the home is tagged, as a home a variable names is."""
    root = account.parent
    _home_folder_is(root / home, monkeypatch)
    if variable is not None:
        monkeypatch.setenv(paths.RLX_HOME_ENV, str(root / variable))

    tag = service_login.home_tag()

    if default:
        assert tag is None
        assert service_login.label() == service_login.LABEL == "studio.aisquare.rlx.service"
        assert service_login.unit_name() == "rlx.service"
    else:
        assert tag is not None
        assert service_login.label() == f"{service_login.LABEL}.{tag}"
        assert service_login.unit_name() == f"rlx-{tag}.service"


@STARTS_A_SERVICE
def test_the_accounts_own_default_home_is_still_on_by_default_and_started(
    account: Path, login_os: LoginOs, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other side of the rule (the manager, seq 8827): with the real rule, the default home
    in the account's own folder (as the user database has it) is still on by default, and asq's
    start sets its item up under the default label, and launchd starts it. No scratch harness
    can show this live any more; the tester's runs with a stand-in launchctl did (seq 8825)."""
    monkeypatch.setattr(service_host, "_spawn_service", _no_spawn)
    assert paths.aisquare_home() == account / ".rlx", "control: the account's own default home"
    assert service_login.home_tag() is None and service_login.label() == service_login.LABEL
    assert service_login.on_by_default() and service_login.meant_to_run()

    assert service_host.start_when_meant() == service_host.AtStart(started=True)
    assert _plist().name == f"{service_login.LABEL}.plist" and _plist().exists()
    default = (str(_plist()), f"gui/501/{service_login.LABEL}")  # bootstrap's, or kickstart's
    assert any(call[:2] in STARTS and call[-1] in default for call in login_os.calls), (
        login_os.calls
    )
    assert running() is not None


def test_a_scratch_home_whose_account_folder_cannot_be_read_is_tagged(
    account: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sandbox that refuses a read of the account's own folder: the safe side, a named home."""
    home_of = paths.home_of

    def refused(environment: Any = None, *, user_home: Path | None = None) -> Any:
        if user_home is not None:
            raise PermissionError(f"the sandbox refused {user_home}")
        return home_of(environment)

    _home_folder_is(account.parent / "scratch", monkeypatch)
    monkeypatch.setattr(paths, "home_of", refused)

    assert service_login.home_tag() is not None


@STARTS_A_SERVICE
@pytest.mark.parametrize("named_by", ["nothing", "RLX_HOME"])
def test_a_scratch_home_never_reaches_the_persons_own_service(
    named_by: str, account: Path, login_os: LoginOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner's ruling: a sandbox, a probe or a harness that sets HOME to a scratch folder,
    with no variable or with RLX_HOME=$HOME/.rlx, once wrote the DEFAULT label's item, which
    asq's start bootstrapped into the person's own launchd domain, where it kicked the person's
    own service. Its home is tagged now, is not meant to run, and asq's start asks the OS
    nothing; the installers' step sets up no item there, saying why."""
    scratch = account.parent / "scratch"
    scratch.mkdir()
    _home_folder_is(scratch, monkeypatch)
    if named_by == "RLX_HOME":
        monkeypatch.setenv(paths.RLX_HOME_ENV, str(scratch / ".rlx"))
    paths.aisquare_home().mkdir(parents=True, exist_ok=True)
    assert paths.aisquare_home() == scratch / ".rlx", "control: the scratch home is this one's"

    assert service_login.home_tag() is not None
    assert service_login.label() != service_login.LABEL
    assert not service_login.on_by_default() and not service_login.meant_to_run()
    assert service_host.start_when_meant() == service_host.AtStart()
    said = service_login.register_by_default(by_installer=True)

    assert login_os.calls == [], "nothing asked of launchd"
    assert not list(service_login.launch_agents_dir().glob("*.plist")), "no item set up"
    assert "a named home gets a login item only when asked" in said, said
    assert ("named by RLX_HOME" if named_by == "RLX_HOME" else "named by HOME, a folder") in said


@STARTS_A_SERVICE
def test_a_scratch_homes_item_set_up_when_asked_names_its_home(
    account: Path, login_os: LoginOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asked for (``rlx service install``) under a scratch HOME, its item carries the home: the OS
    runs an item with the account's own HOME, where the default home is the person's."""
    scratch = account.parent / "scratch"
    scratch.mkdir()
    _home_folder_is(scratch, monkeypatch)
    paths.aisquare_home().mkdir(parents=True, exist_ok=True)

    body = plistlib.loads(service_login.item_body("launchd"))

    assert body["Label"] == service_login.label() != service_login.LABEL
    assert body["EnvironmentVariables"][paths.RLX_HOME_ENV] == str(scratch / ".rlx")


def test_the_accounts_own_home_is_read_from_the_user_database_not_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform == "win32":  # an `if`, not a skipif: mypy's platform check reads only this
        pytest.skip("native Windows has no user database (pwd)")
    import pwd

    monkeypatch.setenv("HOME", str(tmp_path))

    assert service_login._account_home() == Path(pwd.getpwuid(os.getuid()).pw_dir) != tmp_path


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


@STARTS_A_SERVICE
@pytest.mark.parametrize("route", ["the-installers-step", "an-updates-refresh"])
@pytest.mark.parametrize("off", ["off-in-rlx", "off-in-login-items", "a-named-home"])
def test_a_service_turned_off_stays_off_after_the_installers_step_and_every_refresh(
    route: str, off: str, login_os: LoginOs, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not only asq's start: the installers' step and every update's refresh leave a service the
    person turned off, or a named home's nobody asked for, as it is (tester's MINOR 2, seq 8825:
    a mutant that dropped ``start_as_set``'s check passed the suite)."""
    started: list[str] = []
    monkeypatch.setattr(service_host, "start_service", lambda **_: started.append("here"))
    paths.aisquare_home().mkdir(parents=True, exist_ok=True)
    if off == "off-in-rlx":
        _choose(False)
    elif off == "off-in-login-items":  # set up in rlx, then turned off in System Settings
        _the_owners_item(login_os)
        _choose(True)
        login_os.reply(
            "launchctl",
            "print-disabled",
            said=f'disabled services = {{\n\t"{service_login.LABEL}" => disabled\n}}',
        )
    else:
        monkeypatch.setattr(service_login, "_named_home", lambda: Path("/elsewhere"))
    assert not service_login.meant_to_run(), "control: turned off"
    argv = {
        "the-installers-step": ["service", "install", "--if-undecided"],
        "an-updates-refresh": ["service", "refresh"],
    }[route]

    done = CliRunner().invoke(cli_app, argv)

    assert done.exit_code == 0, done.output
    assert started == [] and running() is None, done.output
    assert not any(call[:2] in STARTS for call in login_os.calls), login_os.calls


@STARTS_A_SERVICE
@pytest.mark.parametrize("item", ["in-place", "removed-since"])
@pytest.mark.parametrize("route", ["the-installers-step", "asqs-start"])
def test_an_undecided_homes_service_turned_off_in_login_items_stays_off(
    route: str, item: str, login_os: LoginOs, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The manager's ruling (a) on #876: nothing chosen in rlx on the default home, and launchd
    lists its label as disabled (turned off in System Settings ▸ General ▸ Login Items), its item
    in place or removed since. The installers' step takes it off no list and starts nothing,
    and says it is turned off; asq's start leaves it too. The step's ``register_at_login`` ran
    ``launchctl enable`` and started it (rc's #33 rule did the same)."""
    started: list[str] = []
    monkeypatch.setattr(service_host, "start_service", lambda **_: started.append("here"))
    monkeypatch.setattr(service_host, "_spawn_service", _no_spawn)
    if item == "in-place":
        _the_owners_item(login_os)
    else:
        paths.aisquare_home().mkdir(parents=True, exist_ok=True)
    login_os.reply(
        "launchctl",
        "print-disabled",
        said=f'disabled services = {{\n\t"{service_login.LABEL}" => disabled\n}}',
    )
    assert service_login.read_choice() is None, "control: nothing chosen in rlx"
    assert not service_login.meant_to_run()

    if route == "the-installers-step":
        done = CliRunner().invoke(cli_app, ["service", "install", "--if-undecided"])
        assert done.exit_code == 0, done.output
        said = f"it is {service_login.OFF_IN_LOGIN_ITEMS}, and an install leaves it off"
        assert said in done.output, done.output
    else:
        assert service_host.start_when_meant() == service_host.AtStart()

    assert started == [] and running() is None
    assert login_os.changes() == [], "no launchctl enable, bootstrap or kickstart"
    assert service_login.read_choice() is None, "nothing recorded"
    assert _plist().exists() is (item == "in-place"), "no item set up"


def test_a_login_state_that_cannot_be_read_is_no_start_after_an_install_or_an_update(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The safe side, where the OS's login state cannot be read: not on by default, not meant to
    run, and no start after an install or an update (tester's MINOR 2, seq 8825)."""

    def unreadable() -> Any:
        raise OSError("launchctl answered nothing")

    def start_service(**_: Any) -> Any:
        raise AssertionError("started")

    monkeypatch.setattr(service_login, "at_login_state", unreadable)
    monkeypatch.setattr(service_host, "running_service", lambda **_: None)
    monkeypatch.setattr(service_host, "start_service", start_service)

    assert service_login.on_by_default() is False
    assert service_login.meant_to_run() is False
    assert service_host.start_as_set(ran=False) is None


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
