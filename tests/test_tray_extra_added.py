"""0.10.3 adds a missing ``tray`` extra by itself (PL15, the owner's ruling).

0.10.1's upgrade keeps only the extras its receipt records, and it runs on 0.10.1's code, so a
jump from 0.10.1 straight to this release arrives without ``tray``: no menu bar or tray icon,
and ``rlx service status`` says the extra is not installed. With nothing newer, the release's own
upgrade then installed nothing, so a second ``rlx upgrade`` did not fix it either.

Now the plan reads a missing extra as something to install (``install_route.tray_to_add``,
``UpgradePlan.tray_only``): ``rlx upgrade`` and the app's Update reinstall the release that
runs, with the extra, through the same flow and guards as any upgrade (the service stopped and
started again, asq and the launchers refused). Only for a uv tool from PyPI on macOS or on Linux
outside WSL whose receipt lacks it. uv, PyPI and the new install's processes are the
``machine`` fakes: nothing here runs uv or the installer, and nothing reaches the real home.
The row, the dialog and the reopen's toast are tests/test_ui_update_tray.py's; the jump with a
home from before 0.10.2 to move too is tests/test_home_migration.py's.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core.store import store_session
from aisquare.services import install_route, lifecycle, updates
from aisquare.services import settings as settings_service
from aisquare.services.install_route import LatestRelease
from tests.installer_seams import no_real_installer  # noqa: F401 — autouse, applied by import
from tests.test_lifecycle_upgrade import (  # noqa: F401 — machine: a fixture, applied by import
    _TIKTOKEN,
    Machine,
    _facts,
    _prefix,
    _receipt,
    machine,
)
from tests.test_ui_doctor_handoff import Terminal, terminal  # noqa: F401

CURRENT = "0.10.3"
"""The release that runs, and PyPI's latest: nothing newer is out."""
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)

#: The OSes, as the route records its platform and the environment says WSL.
PLATFORMS = {
    "macos": ("darwin", {}),
    "linux": ("linux", {}),
    "wsl": ("linux", {"WSL_DISTRO_NAME": "Ubuntu"}),
    "windows": ("win32", {}),
}
#: Where the tray is in this release: macOS, and Linux outside WSL.
TRAY_HERE = {"macos", "linux"}
#: How the install came: a uv tool from PyPI (the one-line installer's), an editable checkout,
#: and a folder of wheels with no index (``--no-index --find-links``).
ROUTES = ("pypi", "editable", "wheels")
#: What the receipt records beside ``--with tiktoken`` (0.10.1's installer added no extra).
EXTRAS: tuple[tuple[str, ...], ...] = ((), ("serve",), ("tray",), ("serve", "tray"))


@pytest.fixture(autouse=True)
def no_wsl_here(monkeypatch: pytest.MonkeyPatch) -> None:
    """Linux here is Linux outside WSL unless a test says otherwise: neither WSL variable, and a
    /proc/version that says nothing of WSL (tests/test_tray_upgrade.py's)."""
    monkeypatch.setattr("aisquare.core.clipboard._PROC_VERSION", Path("/nonexistent/version"))
    for name in ("WSL_DISTRO_NAME", "WSL_INTEROP"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def a_tray_could_run_here(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A session the tray would show in once added (``install_route.tray_could_run``, through
    the real ``service_tray.why_no_tray``), whatever the host: a Linux desktop with a session
    bus, and the Mac's login session, not SSH. ``[tray] enabled`` is the scratch config's
    default, on. A test that says otherwise takes one of them away. The bus is systemd's user
    bus, ``$XDG_RUNTIME_DIR/bus``: a runtime folder with none in it is no bus the tray's D-Bus
    library can reach (SV3)."""
    run = tmp_path / "run"
    run.mkdir(parents=True, exist_ok=True)
    (run / "bus").touch()
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    monkeypatch.setattr("aisquare.core.login_session.remote_session", lambda: False)


def _requirement(route: str, extras: tuple[str, ...]) -> str:
    listed = f", extras = {json.dumps(list(extras))}" if extras else ""
    source = ', editable = "/src/aisquare-cli"' if route == "editable" else ""
    return f'{{ name = "aisquare-cli"{listed}{source} }}'


def _write_receipt(prefix: Path, route: str, extras: tuple[str, ...]) -> None:
    tail = (
        '\n[tool.options]\nno-index = true\nfind-links = ["/wheels"]\n' if route == "wheels" else ""
    )
    text = _receipt(_requirement(route, extras), _TIKTOKEN, tail=tail)
    (prefix / install_route.RECEIPT_NAME).write_text(text, encoding="utf-8")


def _running(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    route: str = "pypi",
    extras: tuple[str, ...] = (),
    platform: str = "darwin",
    current: str = CURRENT,
) -> Path:
    """The RUNNING install: its prefix, its receipt and its OS, as ``install_route.detect``
    reads them, uv on PATH, and ``current`` the release that runs. Its prefix."""
    prefix = _prefix(tmp_path / "uv")
    _write_receipt(prefix, route, extras)
    (prefix / "bin" / "aisquare").write_text("#!/bin/sh\n", encoding="utf-8")
    found = _facts(prefix, platform=platform)
    monkeypatch.setattr(install_route, "facts", lambda: found)
    monkeypatch.setattr(install_route, "find_uv", lambda: "/usr/bin/uv")
    monkeypatch.setattr(lifecycle, "__version__", current)
    monkeypatch.setattr(updates, "__version__", current)
    return prefix


_EXTRAS_IN = re.compile(r"aisquare-cli\[([^\]]*)\]")


def _uv_writes_its_receipt(
    monkeypatch: pytest.MonkeyPatch, prefix: Path, *, records: bool = True
) -> None:
    """uv as the fake: the ``machine`` fixture's records the command and answers its exit, and
    a run that succeeds writes the receipt uv would, with the extras the command asked for
    (``records``: a uv that left the receipt as it was, when false)."""
    recorded = install_route.run_installer

    def run_installer(argv: Any, *, env: Any, to_stderr: bool) -> int:
        code = recorded(argv, env=env, to_stderr=to_stderr)
        found = _EXTRAS_IN.search(argv[-1])
        if code == 0 and records:
            asked = tuple(found.group(1).split(",")) if found else ()
            _write_receipt(prefix, "pypi", asked)
        return code

    monkeypatch.setattr(install_route, "run_installer", run_installer)


def _extras(argv: list[str] | tuple[str, ...]) -> list[str]:
    found = _EXTRAS_IN.search(argv[-1])
    return found.group(1).split(",") if found else []


# --- the matrix (acceptance 1) -----------------------------------------------------------------


@pytest.mark.parametrize("extras", EXTRAS, ids=lambda extras: "+".join(extras) or "none")
@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("where", list(PLATFORMS))
def test_the_missing_extra_is_added_only_to_a_pypi_uv_tool_on_an_os_with_the_tray(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
    where: str,
    route: str,
    extras: tuple[str, ...],
) -> None:
    """With nothing newer out, the plan reinstalls the release that runs ONLY for a uv tool
    from PyPI, on macOS or Linux outside WSL, whose receipt has no ``tray``: every recorded
    extra and the ``--with`` kept, the floor the release that runs. Every other cell installs
    nothing (or, where rlx does not run the reinstall, is told its own command, unchanged)."""
    platform, env = PLATFORMS[where]
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    _running(tmp_path, monkeypatch, route=route, extras=extras, platform=platform)
    machine.latest = LatestRelease(CURRENT)
    adds = route == "pypi" and where in TRAY_HERE and "tray" not in extras

    found = install_route.detect()
    plan = lifecycle.upgrade_plan()

    assert install_route.tray_to_add(found) is adds
    assert plan.tray is adds and plan.tray_only is adds
    if plan.runnable and plan.update_available is False:
        # PyPI asked and nothing newer: the extra alone is something to install.
        assert plan.up_to_date is not adds, "a reinstall exactly when the extra is added"
    else:
        # rlx runs nothing here (a checkout, Windows), or cannot compare (an index of its own):
        # as before, with no tray of its own (control).
        assert not adds and not plan.up_to_date
    assert _extras(plan.argv) == [*extras, *(["tray"] if adds else [])], plan.argv
    assert plan.argv[plan.argv.index("--with") + 1] == "tiktoken", "every --with kept"
    if route == "editable":
        assert plan.argv[-2] == "-e", plan.argv
    else:
        assert plan.argv[-1].endswith(f">={CURRENT}"), "the floor is the release that runs"
    if adds:
        assert plan.runnable and plan.target is None and plan.update_available is False
        assert plan.argv[-3:-1] == ("--refresh-package", "aisquare-cli")


def test_the_tray_s_words_follow_the_os() -> None:
    assert install_route.tray_icon("darwin") == "menu bar icon"
    assert install_route.tray_icon("linux") == "tray icon"


def test_a_receipt_that_could_not_be_read_adds_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
) -> None:
    """It is reported with its reason, never run (``not_automated``): nothing is added."""
    prefix = _running(tmp_path, monkeypatch)
    (prefix / install_route.RECEIPT_NAME).write_text("[tool\nnot toml", encoding="utf-8")

    route = install_route.detect()

    assert route.receipt is not None and route.receipt.unreadable is not None
    assert install_route.tray_to_add(route) is False
    assert lifecycle.upgrade_plan(check=True).tray is False


# --- the 0.10.1 jumper (acceptance 2) -----------------------------------------------------------


def test_a_jump_from_0_10_1_ends_with_an_install_that_adds_the_tray_with_nothing_newer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
    runner: CliRunner,
) -> None:
    """0.10.1's upgrade left this release with the receipt 0.10.1's installer wrote: no extra,
    ``--with tiktoken``. PyPI has nothing newer; ``rlx upgrade`` reinstalls the release that
    runs with ``tray`` among the extras, and says so in one line."""
    prefix = _running(tmp_path, monkeypatch)
    machine.latest = LatestRelease(CURRENT)
    machine.new_version = CURRENT
    _uv_writes_its_receipt(monkeypatch, prefix)

    checked = runner.invoke(app, ["upgrade", "--check"])
    as_json = runner.invoke(app, ["--json", "upgrade", "--check"])
    dry = runner.invoke(app, ["upgrade", "--dry-run"])
    assert machine.installs == [], "--check and --dry-run install nothing"
    result = runner.invoke(app, ["upgrade", "--yes"])
    again = runner.invoke(app, ["upgrade", "--yes"])

    assert checked.exit_code == 0, checked.output
    assert "latest: 0.10.3 (you have it)" in checked.output
    assert "menu bar icon: this install lacks rlx's tray extra — `rlx upgrade` adds it" in (
        checked.output
    )
    payload = json.loads(as_json.stdout)
    assert payload["adds_tray"] is True and payload["update_available"] is False
    assert "rlx 0.10.3: adds the menu bar icon (the tray extra), the release kept" in dry.output
    assert result.exit_code == 0, result.output
    assert len(machine.installs) == 1, "one reinstall"
    argv = machine.installs[0][0]
    assert argv[:4] == ["uv", "tool", "install", "--force"]
    assert argv[-1] == "aisquare-cli[tray]>=0.10.3" and "tray" in _extras(argv)
    assert argv[argv.index("--with") + 1] == "tiktoken"
    assert "adding the menu bar icon to rlx 0.10.3: uv tool install" in result.output
    assert "✓ the menu bar icon was added to rlx 0.10.3 (the tray extra)" in result.output
    assert "keep 0.10.3 until they are restarted" not in result.output, "nothing to restart for"
    assert install_route.tray_to_add(install_route.detect()) is False, "the receipt records it"
    assert again.exit_code == 0 and "is up to date" in again.output, again.output
    assert len(machine.installs) == 1, "once it has the extra, nothing more is installed"


@pytest.mark.parametrize(
    "latest", ["0.10.2.1", "0.10.2"], ids=["pypi-at-the-hotfix", "pypi-behind"]
)
def test_a_jump_from_0_10_1_to_the_hotfix_0_10_2_1_gets_the_same_release_offer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
    runner: CliRunner,
    latest: str,
) -> None:
    """The 0.10.2.1 hotfix carries this (the manager, after the owner's call): its four-part
    version is installed by 0.10.1's upgrade (no tray), and PyPI's latest is 0.10.2.1 too, or
    still 0.10.2. Either is nothing newer: the check offers the icon alone, as the same release,
    and the upgrade reinstalls 0.10.2.1 with the extra, its floor the four parts."""
    prefix = _running(tmp_path, monkeypatch, current="0.10.2.1")
    machine.latest = LatestRelease(latest)
    machine.new_version = "0.10.2.1"
    _uv_writes_its_receipt(monkeypatch, prefix)

    offer = updates.check_for_release(NOW)
    plan = lifecycle.upgrade_plan()
    result = runner.invoke(app, ["upgrade", "--yes"])

    assert offer == updates.Offer(
        version="0.10.2.1", current="0.10.2.1", runnable=True, announce=False, tray="menu bar icon"
    )
    assert offer.tray_only and not offer.home_only
    assert plan.update_available is False and plan.tray_only and not plan.up_to_date
    assert result.exit_code == 0, result.output
    assert [install[0][-1] for install in machine.installs] == ["aisquare-cli[tray]>=0.10.2.1"]
    assert "✓ the menu bar icon was added to rlx 0.10.2.1 (the tray extra)" in result.output
    assert updates.check_for_release(NOW) is None, "once added, no row"


def test_the_hotfix_s_four_parts_are_one_release_and_newer_than_0_10_2() -> None:
    """What the offer and the plan compare with (``install_route.version_key``)."""
    assert install_route.same_version("0.10.2.1", "0.10.2.1")
    assert lifecycle.newer_release("0.10.2.1", "0.10.2.1") is False
    assert lifecycle.newer_release("0.10.2.1", "0.10.2") is True, "control: not 0.10.2"
    assert lifecycle.newer_release("0.10.3", "0.10.2.1") is True
    offer = updates.Offer("0.10.2.1", "0.10.2.1", runnable=True, announce=False, tray="tray icon")
    assert offer.tray_only
    assert not updates.Offer(
        "0.10.3", "0.10.2.1", runnable=True, announce=True, tray="tray icon"
    ).tray_only, "control: a newer release is an update"


def test_the_home_s_move_alone_is_read_as_one_release_too() -> None:
    """Review of #748, NIT 6: ``Offer.home_only`` compared the text, ``tray_only`` the
    releases. ``0.10.3`` and ``0.10.3.0`` are one release."""
    move = "~/.aisquare → ~/.rlx"
    assert updates.Offer(
        "0.10.3.0", "0.10.3", runnable=True, announce=False, home_move=move
    ).home_only
    assert not updates.Offer(
        "0.10.4", "0.10.3", runnable=True, announce=True, home_move=move
    ).home_only, "control: a newer release is an update"


def test_at_a_terminal_the_question_names_the_icon(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
    runner: CliRunner,
    terminal: Terminal,  # noqa: F811
) -> None:
    _running(tmp_path, monkeypatch, platform="linux")
    machine.latest = LatestRelease(CURRENT)

    result = runner.invoke(app, ["upgrade"], input="n\n")

    assert "Add the tray icon to rlx 0.10.3?" in result.output, result.output
    assert "nothing changed" in result.output and machine.installs == []


def test_the_app_s_update_adds_it_and_reopens_at_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
    runner: CliRunner,
    terminal: Terminal,  # noqa: F811
) -> None:
    """The ⬆ row's *Restart & add* is the one-click upgrade: no question, the same reinstall,
    and rlx back at once; the reopened rlx's one line says the icon was added."""
    prefix = _running(tmp_path, monkeypatch)
    machine.latest = LatestRelease(CURRENT)
    machine.new_version = CURRENT
    _uv_writes_its_receipt(monkeypatch, prefix)
    updates.record_press([], tray=True)

    result = runner.invoke(app, ["upgrade", "--one-click"])
    reopened = updates.reattach_after_update()

    assert result.exit_code == 0, result.output
    assert len(machine.installs) == 1 and "tray" in _extras(machine.installs[0][0])
    assert terminal.prompts == [] and terminal.reopened == [["ui", "--after-update"]]
    assert reopened is not None and reopened.tray == "menu bar icon" and reopened.tray_added
    assert reopened.toast() == "✓ the menu bar icon was added to rlx 0.10.3 — 0 agents reattached"


@pytest.mark.parametrize(
    ("platform", "icon"),
    [("darwin", "menu bar icon"), ("linux", "tray icon")],
    ids=["macos", "linux"],
)
def test_the_reopen_names_the_icon_by_the_install_route_s_platform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, icon: str
) -> None:
    """Review of #748, MAJOR 1: the reopen named the icon by ``sys.platform``, so CI on Linux
    and Windows read "tray icon" for a macOS route. It reads the route's platform, as the offer
    and the dialog that asked for it do; on any one host, one of these two failed before."""
    _running(tmp_path, monkeypatch, extras=("tray",), platform=platform)
    updates.record_press([], tray=True)

    reopened = updates.reattach_after_update()

    assert reopened is not None and reopened.tray == icon and reopened.tray_added


@pytest.mark.parametrize("left", [True, False], ids=["home-left", "home-moved"])
def test_the_reopen_of_a_tray_press_reads_whether_the_home_still_has_to_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, left: bool
) -> None:
    """Review of #748, MINOR 4: a press for the tray and the home whose add worked and whose
    move stopped reopened as information. It reads the home after the press: one still to move
    is said, and the app shows it as a warning, as a press for the move always was."""
    _running(tmp_path, monkeypatch, extras=("tray",))
    move = "~/.aisquare → ~/.rlx" if left else None
    monkeypatch.setattr(lifecycle, "home_move_left", lambda: (move, None))
    updates.record_press([], tray=True)

    reopened = updates.reattach_after_update()

    assert reopened is not None and reopened.home_left is left and reopened.tray_added
    assert reopened.toast() == (
        "the menu bar icon was added to rlx 0.10.3, but the home's move is not finished — 0 agents"
        " reattached"
        if left
        else "✓ the menu bar icon was added to rlx 0.10.3 — 0 agents reattached"
    )


def test_control_a_press_without_the_tray_never_reads_the_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A press for the move alone reopens as it did before PL15 (its own warning)."""
    _running(tmp_path, monkeypatch, extras=("tray",))
    monkeypatch.setattr(lifecycle, "home_move_left", lambda: ("~/.aisquare → ~/.rlx", None))
    updates.record_press([])

    reopened = updates.reattach_after_update()

    assert reopened is not None and reopened.home_left is False and reopened.tray is None
    assert (
        reopened.toast()
        == "rlx 0.10.3 is still installed: the update did not move it — 0 agents reattached"
    )


def test_the_json_report_says_the_run_was_to_add_the_tray_and_whether_it_did(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
    runner: CliRunner,
) -> None:
    """Review of #748, NIT 7: the plan's ``--json`` said ``adds_tray``, the report did not."""
    prefix = _running(tmp_path, monkeypatch)
    machine.latest = LatestRelease(CURRENT)
    machine.new_version = CURRENT
    _uv_writes_its_receipt(monkeypatch, prefix)

    result = runner.invoke(app, ["--json", "upgrade", "--yes"])

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["adds_tray"] is True and report["tray_problem"] is None
    assert report["upgraded"] is True and report["version"] == CURRENT


# --- a failed add (acceptance 3) ---------------------------------------------------------------


def test_a_failed_add_is_said_once_and_never_tried_again_by_itself(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
    runner: CliRunner,
    terminal: Terminal,  # noqa: F811
) -> None:
    """uv fails: the run says so once, in plain words, and installs once; the reopened app's
    one line names no command (R13); the hourly check offers the row again and runs nothing."""
    prefix = _running(tmp_path, monkeypatch)
    machine.latest = LatestRelease(CURRENT)
    machine.new_version = CURRENT
    machine.installer_exit = 1
    _uv_writes_its_receipt(monkeypatch, prefix)
    updates.record_press([], tray=True)

    result = runner.invoke(app, ["upgrade", "--one-click"])
    reopened = updates.reattach_after_update()
    offers = [updates.check_for_release(NOW + timedelta(hours=hour)) for hour in range(3)]

    output = " ".join(result.output.split())
    assert result.exit_code == 1, result.output
    assert len(machine.installs) == 1, "tried once"
    assert output.count("the menu bar icon was not added") == 1, result.output
    assert "rlx 0.10.3 is still installed" in output
    assert terminal.prompts == ["Press Enter to go back to rlx "], "read before rlx reopens"
    assert terminal.reopened == [["ui", "--after-update"]]
    assert reopened is not None and reopened.tray_added is False
    said = reopened.toast()
    assert (
        said == "the menu bar icon was not added: rlx 0.10.3 runs as it did — 0 agents reattached"
    )
    assert "`" not in said and "upgrade" not in said and "uv " not in said, "no command (R13)"
    assert all(offer is not None and offer.tray_only for offer in offers)
    assert not any(offer is not None and offer.announce for offer in offers), "never toasted"
    assert len(machine.installs) == 1, "the check never runs the add itself"


def test_a_uv_that_says_yes_and_records_no_tray_is_no_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
    runner: CliRunner,
) -> None:
    """The exit code is not the evidence (``lifecycle._verify``): the receipt the run left is."""
    prefix = _running(tmp_path, monkeypatch)
    machine.latest = LatestRelease(CURRENT)
    machine.new_version = CURRENT
    _uv_writes_its_receipt(monkeypatch, prefix, records=False)

    result = runner.invoke(app, ["upgrade", "--yes"])

    assert result.exit_code == 1, result.output
    assert (
        "the menu bar icon was not added: uv reported success but the install still lacks the "
        "tray extra. rlx 0.10.3 is still installed." in " ".join(result.output.split())
    ), result.output
    assert "reinstall from nothing" not in result.output, "the install works as it did"


# --- what changes nothing (acceptance 4) --------------------------------------------------------


@pytest.mark.parametrize("extras", [("tray",), ("serve", "tray")], ids=["tray", "serve+tray"])
def test_a_home_that_has_the_extra_reinstalls_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
    runner: CliRunner,
    extras: tuple[str, ...],
) -> None:
    _running(tmp_path, monkeypatch, extras=extras)
    machine.latest = LatestRelease(CURRENT)

    checked = runner.invoke(app, ["upgrade", "--check"])
    result = runner.invoke(app, ["upgrade", "--yes"])
    offer = updates.check_for_release(NOW)

    assert "nothing to upgrade" in checked.output and "icon" not in checked.output
    assert result.exit_code == 0, result.output
    assert "rlx 0.10.3 is up to date (PyPI's latest is 0.10.3) — nothing to do" in result.output
    assert machine.installs == [], "no reinstall"
    assert offer is None, "no row"


def test_an_upgrade_from_0_10_2_to_0_10_3_is_as_it_was(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
    runner: CliRunner,
) -> None:
    """0.10.2's installer and upgrade add the extra, so its install has it: the move to a newer
    release installs as before, says what it said, and the reopen reads 0.10.2's record (which
    says nothing of the tray) as it did."""
    prefix = _running(tmp_path, monkeypatch, extras=("tray",), current="0.10.2")
    machine.latest = LatestRelease(CURRENT)
    machine.new_version = CURRENT
    _uv_writes_its_receipt(monkeypatch, prefix)
    with store_session() as store:
        # What 0.10.2's press writes: no "tray".
        store.set_ui_state(
            updates.PRESSED_KEY,
            json.dumps({"previous": "0.10.2", "at": datetime.now(UTC).isoformat(), "agents": []}),
        )

    plan = lifecycle.upgrade_plan()
    result = runner.invoke(app, ["upgrade", "--yes"])
    monkeypatch.setattr(updates, "__version__", CURRENT)
    reopened = updates.reattach_after_update()

    assert plan.tray is False and plan.tray_only is False
    assert result.exit_code == 0, result.output
    assert [install[0][-1] for install in machine.installs] == ["aisquare-cli[tray]>=0.10.2"]
    assert "upgrading rlx 0.10.2 → 0.10.3" in result.output
    assert "✓ rlx 0.10.3 (was 0.10.2) — checked in a new process" in result.output
    assert "keep 0.10.2 until they are restarted" in result.output
    assert "icon" not in result.output
    assert reopened is not None and reopened.tray is None
    assert reopened.toast() == "✓ rlx 0.10.3 — 0 agents reattached"


def test_a_newer_release_adds_it_as_every_upgrade_of_such_an_install_does(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
    runner: CliRunner,
) -> None:
    """#34's M2, unchanged: the update to a newer release carries the extra; it is no
    tray-only run, and says the version it moved to."""
    prefix = _running(tmp_path, monkeypatch)
    machine.latest = LatestRelease("0.10.4")
    machine.new_version = "0.10.4"
    _uv_writes_its_receipt(monkeypatch, prefix)

    plan = lifecycle.upgrade_plan()
    result = runner.invoke(app, ["upgrade", "--yes"])

    assert plan.tray is True and plan.tray_only is False and plan.update_available is True
    assert result.exit_code == 0, result.output
    assert machine.installs[0][0][-1] == "aisquare-cli[tray]>=0.10.3"
    assert "✓ rlx 0.10.4 (was 0.10.3) — checked in a new process" in result.output


def test_a_pin_of_the_release_that_runs_is_still_nothing_to_do(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
    runner: CliRunner,
) -> None:
    """``--version`` asks for a release, which is what runs: that stays nothing to do."""
    _running(tmp_path, monkeypatch)

    result = runner.invoke(app, ["upgrade", "--version", CURRENT, "--yes"])

    assert result.exit_code == 0 and "already the version asked for" in result.output
    assert machine.installs == []


# --- the app's offer ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("platform", "words"), [("darwin", "menu bar icon"), ("linux", "tray icon")]
)
def test_with_nothing_newer_the_check_offers_the_icon_alone_and_announces_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
    platform: str,
    words: str,
) -> None:
    _running(tmp_path, monkeypatch, platform=platform)
    machine.latest = LatestRelease(CURRENT)

    offer = updates.check_for_release(NOW)

    assert offer == updates.Offer(
        version=CURRENT, current=CURRENT, runnable=True, announce=False, tray=words
    )
    assert offer.tray_only and not offer.home_only


def test_a_newer_release_s_offer_carries_the_icon_and_is_an_update(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
) -> None:
    _running(tmp_path, monkeypatch)
    machine.latest = LatestRelease("0.10.4")

    offer = updates.check_for_release(NOW)

    assert offer is not None and offer.version == "0.10.4" and offer.announce
    assert offer.tray == "menu bar icon" and not offer.tray_only


@pytest.mark.parametrize(
    "setting",
    [
        "off",
        "never-answered",
        "no-uv",
        "windows",
    ],
)
def test_no_icon_offer_where_asq_cannot_add_it_or_was_told_not_to_ask(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
    setting: str,
) -> None:
    """``[updates] check = false`` keeps asq from PyPI, which the add installs from; a check
    that never had an answer cannot say nothing is newer; and an install asq does not update
    itself (uv gone from PATH, Windows) gets no row for it."""
    _running(tmp_path, monkeypatch, platform="win32" if setting == "windows" else "darwin")
    machine.latest = LatestRelease(CURRENT)
    if setting == "off":
        settings_service.set_value("updates.check", "false")
    elif setting == "never-answered":
        machine.latest = LatestRelease(None, "PyPI could not be reached")
    elif setting == "no-uv":
        monkeypatch.setattr(install_route, "find_uv", lambda: None)

    assert updates.check_for_release(NOW) is None


def test_a_check_that_cannot_read_the_install_offers_no_icon(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
) -> None:
    """The check never fails on it: no row, no error."""
    _running(tmp_path, monkeypatch)
    machine.latest = LatestRelease(CURRENT)

    def unreadable(_route: Any) -> bool:
        raise OSError("the receipt went away")

    monkeypatch.setattr(install_route, "tray_to_add", unreadable)

    assert updates.check_for_release(NOW) is None


def _offer_plan_and_upgrade(runner: CliRunner) -> tuple[Any, ...]:
    """The hourly check's offer, the plan, and an ``rlx upgrade --yes``, for the 0.10.1
    jumper's install (no extra, nothing newer) on the route's platform."""
    offer = updates.check_for_release(NOW)
    plan = lifecycle.upgrade_plan()
    result = runner.invoke(app, ["upgrade", "--yes"])
    return offer, plan, result


def test_a_tray_turned_off_in_app_settings_is_neither_offered_nor_added(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
    runner: CliRunner,
) -> None:
    """Review of #748, MINOR 2: ``[tray] enabled = false`` (App settings ▸ Tray, which
    ``service_tray.why_no_tray`` says as "off in App settings") kept a standing *Add rlx's
    menu bar icon* row, and ``rlx upgrade`` reinstalled for an icon turned off. Now neither:
    nothing newer is up to date, as before PL15. Turned on again, the add is offered."""
    _running(tmp_path, monkeypatch)
    machine.latest = LatestRelease(CURRENT)
    settings_service.set_value("tray.enabled", "false")

    offer, plan, result = _offer_plan_and_upgrade(runner)
    settings_service.set_value("tray.enabled", "true")
    on_again = updates.check_for_release(NOW + timedelta(days=2))

    assert offer is None, offer
    assert plan.tray is False and plan.up_to_date, plan
    assert result.exit_code == 0 and "is up to date" in result.output, result.output
    assert machine.installs == [], "no reinstall for an icon turned off"
    assert on_again is not None and on_again.tray_only and not on_again.announce, on_again


@pytest.mark.parametrize(
    ("platform", "session"),
    [
        ("linux", {"DISPLAY": None}),
        ("linux", {"XDG_RUNTIME_DIR": None}),
        ("darwin", {"over_ssh": "yes"}),
    ],
    ids=["linux-no-desktop", "linux-no-session-bus", "macos-over-ssh"],
)
def test_no_add_where_the_tray_could_not_show_once_added(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
    runner: CliRunner,
    platform: str,
    session: dict[str, str | None],
) -> None:
    """MINOR 2's other half: every other reason ``why_no_tray`` gives but the missing extra
    itself. A Linux box with no desktop session (or no session bus), and a Mac reached over
    SSH, whose menu bar is the login session's: no row, and no reinstall."""
    _running(tmp_path, monkeypatch, platform=platform)
    machine.latest = LatestRelease(CURRENT)
    for name, value in session.items():
        if name == "over_ssh":
            monkeypatch.setattr("aisquare.core.login_session.remote_session", lambda: True)
        elif value is None:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)

    offer, plan, result = _offer_plan_and_upgrade(runner)

    assert install_route.tray_could_run(platform) is False
    assert install_route.tray_to_add(install_route.detect()) is False
    assert offer is None, offer
    assert plan.tray is False and plan.up_to_date, plan
    assert result.exit_code == 0 and "is up to date" in result.output, result.output
    assert machine.installs == [], "no reinstall for an icon that could not show"


def test_control_the_add_is_offered_where_the_tray_could_show(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
) -> None:
    """The same jumper, on in App settings, in a desktop session: offered, and planned."""
    _running(tmp_path, monkeypatch, platform="linux")
    machine.latest = LatestRelease(CURRENT)

    offer = updates.check_for_release(NOW)

    assert install_route.tray_could_run("linux") is True
    assert offer is not None and offer.tray_only and offer.tray == "tray icon", offer
    assert lifecycle.upgrade_plan().tray_only


# --- the press's record -------------------------------------------------------------------------


@pytest.mark.parametrize("tray", [True, False])
def test_the_press_records_whether_it_adds_the_tray(tray: bool) -> None:
    updates.record_press([], tray=tray)

    press = updates.take_press()

    assert press is not None and press.tray is tray


def test_a_reopen_that_cannot_read_the_install_says_the_icon_was_not_added(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Never a failure to look at the agents: the one line says the icon was not added."""

    def broken() -> Any:
        raise OSError("gone")

    monkeypatch.setattr(install_route, "detect", broken)
    updates.record_press([], tray=True)

    reopened = updates.reattach_after_update()

    assert reopened is not None and reopened.tray is not None and not reopened.tray_added


@pytest.mark.parametrize(
    ("previous", "version", "fields", "said"),
    [
        (
            CURRENT,
            CURRENT,
            {"kept": ("coder-1",), "tray": "tray icon", "tray_added": True},
            "✓ the tray icon was added to rlx 0.10.3 — 1 agent reattached",
        ),
        (
            CURRENT,
            "0.10.4",
            {"tray": "menu bar icon", "tray_added": True},
            "✓ rlx 0.10.4 and its menu bar icon — 0 agents reattached",
        ),
        (
            CURRENT,
            CURRENT,
            {},
            "rlx 0.10.3 is still installed: the update did not move it — 0 agents reattached",
        ),
    ],
    ids=["added", "with-an-update", "control-no-tray"],
)
def test_the_reopen_s_one_line(
    previous: str, version: str, fields: dict[str, Any], said: str
) -> None:
    assert updates.Reattached(previous, version, **fields).toast() == said
