"""The tray's add, then the end of a home's move that stopped, resumes what it paused (PL15
with HF1).

Review of #748, MAJOR 3: the app's press runs ``rlx upgrade``, the ``tray`` extra's add and then
the home's move by the NEW install (``lifecycle.upgrade`` → ``lifecycle.move_home_in``), not the
move alone (``move_home_here``). So the add's run must finish the move and resume as the move
alone does, and say each step as it comes. Since 0.10.8 an upgrade finishes a move that began,
and begins none.

HF1's busy home (``test_home_move_pauses_and_resumes``'s ``home``: two projects, each a manager
and a coder; the watcher, the service and Remote) on ``test_home_migration``'s ``installed``,
made a Mac jumper to 0.10.3 whose receipt lacks the extra. uv, PyPI and the new install's
processes are fakes, the mover runs in this process (tests/conftest.py::no_real_mover), and
nothing reads or writes this machine's home, fleet, tmux or Keychain.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import paths
from aisquare.services import service_host, updates
from tests.installer_seams import no_real_installer  # noqa: F401 — autouse, applied by import
from tests.test_codex_account_switch import codex_on_path  # noqa: F401
from tests.test_fleet_pause_resume import tmux  # noqa: F401
from tests.test_home_migration import (  # noqa: F401
    PAUSING_MOVE,
    Installed,
    _a_mac_jumper_to_0_10_3,
    installed,
    keychain,
    old_home,
    user_home,
)
from tests.test_home_move_pauses_and_resumes import (  # noqa: F401
    RESUMED,
    Home,
    _assert_all_back,
    _stopped_before_its_first_step,
    home,
)
from tests.test_ui_doctor_handoff import Terminal, terminal  # noqa: F401

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the fake `security` is a POSIX script, as the real one is"
)


def _restarted_as_the_real_start_answers(busy: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """The upgrade stopped the service before its install and starts it again after the move,
    saying the release it runs on: the real start's answer, the running record (HF1's
    stand-in answers only the pid its move's resume reads)."""

    def start_service(*, timeout: float = 0, argv: Any = None) -> SimpleNamespace:
        busy.service.start(timeout=timeout, argv=argv)
        return SimpleNamespace(pid=4321, version="0.10.3")

    monkeypatch.setattr(service_host, "start_service", start_service)


def test_a_mac_jumper_s_add_then_finishes_the_move_says_each_step_and_resumes_it(
    home: Home,  # noqa: F811
    installed: Installed,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stopped_before_its_first_step()
    installs = _a_mac_jumper_to_0_10_3(installed, monkeypatch)
    _restarted_as_the_real_start_answers(home, monkeypatch)

    result = CliRunner().invoke(app, ["upgrade", "--yes"])

    assert result.exit_code == 0, result.output
    assert installs == ["aisquare-cli[tray]>=0.10.3"], installs
    movers = [argv for argv in installed.captured if "move-home" in argv]
    assert [argv[-4:] for argv in movers] == [PAUSING_MOVE], installed.captured
    said = result.output
    # Each step as the new install's mover makes it, as the move alone says them.
    assert "… resuming manager on alpha" in said and "… resuming coder-1 on beta" in said, said
    assert "✓ the menu bar icon was added to rlx 0.10.3 (the tray extra)" in said
    assert "✓ the home moved: ~/.aisquare → ~/.rlx" in said
    assert "resumed 3 agents" in said
    assert paths.home_of() == (home.new, paths.NEW)
    _assert_all_back(home, root=home.new)


def test_the_app_s_press_reads_the_lines_then_reopens_as_itself_with_the_press_dropped(
    home: Home,  # noqa: F811
    installed: Installed,  # noqa: F811
    terminal: Terminal,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tester of #748, MAJOR 1, their probe: the app's press (``--one-click``), its 3
    live agents recorded as the app records them. asq reopened at once over the step lines,
    "the home moved", what stayed paused and the backup note, and reattached the press: "0
    agents reattached, 3 left as they were". As after the move alone: one Enter, the press
    dropped, asq opened as itself, every agent back."""
    _stopped_before_its_first_step()
    installs = _a_mac_jumper_to_0_10_3(installed, monkeypatch)
    _restarted_as_the_real_start_answers(home, monkeypatch)
    updates.record_press([home.agents[key] for key in RESUMED], tray=True)

    result = CliRunner().invoke(app, ["upgrade", "--one-click"])

    assert result.exit_code == 0, result.output
    assert installs == ["aisquare-cli[tray]>=0.10.3"], installs
    said = result.output
    assert "… resuming manager on alpha" in said and "✓ the home moved" in said, said
    assert terminal.prompts == ["Press Enter to go back to rlx "], "read before rlx reopens"
    assert terminal.reopened == [["ui"]], "as itself, as after the move alone"
    assert updates.take_press() is None, "the press is dropped, not reattached"
    _assert_all_back(home, root=home.new)
