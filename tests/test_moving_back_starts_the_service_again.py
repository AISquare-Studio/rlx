"""Moving back with ``rlx upgrade --version`` while the rlx service runs (RB1).

The upgrade stops the service, runs uv, and starts the service again from the process that
began it, whose own package uv has by then replaced with the older release's. A module that
process first imports only then is one the older release may not have. Going back from 0.10.6
to 0.10.5 ended there, in a traceback over ``services.agent_marks``: the service stayed
stopped, the hooks were not re-connected and no report was printed.

Two latches: a fresh ``rlx upgrade`` process that can import nothing more of rlx's once its
installer has run still finishes the move, and a start that fails for any reason is a line in
the report, with the commands that recover, never the end of the run.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import orchestrator, spawn
from aisquare.services import install_route, service_host
from tests.installer_seams import no_real_installer  # noqa: F401 — autouse, applied by import
from tests.test_lifecycle_upgrade import (
    Machine,
    Tool,
    _hooked,
    _one_object,
    _prefix,
    _receipt,
    _record,
    machine,  # noqa: F401
    tool,  # noqa: F401
)

RECOVER = "; to recover, run `rlx service start`, then `rlx agents refresh-hooks --recorded`"
"""How a failed start's line ends after a move: the service, then the hooks."""
START_IT = "; to recover, run `rlx service start`"
"""How it ends where the release did not change, whose hooks nothing touched."""

# --- a process whose package was replaced under it ------------------------------------------------

UPGRADE = """
import json, sys, types
from pathlib import Path

from aisquare.cli.app import main
from aisquare.services import install_route, lifecycle

prefix, record = Path(sys.argv[1]), Path(sys.argv[2])
refused, started, ran = [], [], []
facts = install_route.Facts(
    prefix=prefix,
    base_prefix=prefix.parent / "base-python",
    executable=prefix / "bin" / "python",
    platform="linux",
    python_version="3.13",
)
install_route.facts = lambda: facts
install_route.tray_extra_here = lambda *_a, **_k: False
install_route.find_uv = lambda: "/usr/bin/uv"
install_route.fetch_latest = lambda *_a, **_k: install_route.LatestRelease("0.10.6")
lifecycle.__version__ = "0.10.6"
lifecycle._stop_the_service = lambda _command: True


class Replaced:
    def find_spec(self, name, path=None, target=None):
        if name == "aisquare" or name.startswith("aisquare."):
            refused.append(name)
            raise ImportError(f"cannot import {name}: the package was replaced")
        return None


def popen(argv, **options):
    started.append({"argv": list(argv), "env": sorted(options["env"])})
    host = sys.modules["aisquare.services.service_host"]
    host.running_service = lambda **_k: types.SimpleNamespace(pid=4242, version="0.10.5")
    return types.SimpleNamespace(pid=4242, wait=lambda: 0, poll=lambda: None)


def run_installer(argv, *, env, to_stderr):
    host = sys.modules["aisquare.services.service_host"]
    host.running_service = lambda **_k: None
    host.subprocess = types.SimpleNamespace(Popen=popen, DEVNULL=-3, STDOUT=-2)
    sys.meta_path.insert(0, Replaced())
    return 0


def run_captured(argv, *, timeout):
    ran.append(list(argv))
    said = "aisquare 0.10.5" if argv[-1] == "--version" else "ok"
    return install_route.Captured(0, said + chr(10))


install_route.run_installer = run_installer
install_route.run_captured = run_captured
sys.argv = ["rlx", "upgrade", "--version", "0.10.5", "--yes"]
try:
    main(prog_name="rlx")
finally:
    record.write_text(json.dumps({"refused": refused, "started": started, "ran": ran}))
"""
"""``rlx upgrade --version 0.10.5`` in a process of its own, as a person's is: what it holds by
the time uv runs is what the command itself imported, never what the suite did. Its seams (uv,
PyPI, the new install's answers, the service's process) are stand-ins, and from the installer on
no module of rlx's can be imported any more. What it asked for is written to its second
argument."""

THE_PING = "aisquare.services.active_ping"
"""The one module a command may ask for after it is done (``cli.app._ping_today``): the day's
ping, whose every failure is swallowed, so a move that lost it lost one count."""


@pytest.mark.skipif(sys.platform == "win32", reason="the rlx service runs on macOS and Linux")
@pytest.mark.parametrize("marked", [False, True], ids=["a person's shell", "an agent's pane"])
def test_a_move_back_starts_the_service_with_nothing_imported_after_the_installer(
    tmp_path: Path, marked: bool
) -> None:
    prefix = _prefix(tmp_path / "uv", _receipt('{ name = "aisquare-cli" }', python="3.13"))
    script = prefix / "bin" / "aisquare"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    config_dir = _hooked(tmp_path / "claude", script)
    _record(config_dir)
    record = tmp_path / "record.json"
    marks = {orchestrator.FLEET_AGENT_ENV_VAR: "coder-1", "CLAUDECODE": "1"} if marked else {}

    done = subprocess.run(
        [sys.executable, "-P", "-c", UPGRADE, str(prefix), str(record)],
        env={**os.environ, **marks},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    held = json.loads(record.read_text(encoding="utf-8"))
    assert set(held["refused"]) <= {THE_PING}, "imported before the installer runs, or not at all"
    python = str(prefix / "bin" / "python")
    [service] = held["started"]
    assert service["argv"] == [python, "-P", "-m", "aisquare", "service", "run"]
    left = {orchestrator.FLEET_AGENT_ENV_VAR, *spawn.agent_identity_env_vars()}
    assert not left & set(service["env"]), "the service is the person's, whoever's shell it was"
    assert [str(script), "agents", "refresh-hooks", "claude-code"] == held["ran"][-1][:4]
    said = " ".join(done.stdout.split())
    assert "✓ rlx 0.10.5 (was 0.10.6)" in said, said
    assert "✓ hooks re-connected in" in said, said
    assert "· the rlx service runs again (pid 4242), on 0.10.5" in said, said


# --- a start that fails ---------------------------------------------------------------------------

FAILURES: list[tuple[Exception, str]] = [
    (
        ImportError("cannot import name 'agent_marks' from 'aisquare.services'"),
        "ImportError: cannot import name 'agent_marks' from 'aisquare.services'",
    ),
    (
        FileNotFoundError(2, "No such file or directory", "python"),
        "FileNotFoundError: [Errno 2] No such file or directory: 'python'",
    ),
    (
        service_host.ServiceError(f"{service_host.NOT_STARTED}: no room on the disk"),
        "no room on the disk",
    ),
]


@pytest.fixture
def failing(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> tuple[Exception, str]:
    """A service that ran, and whose start after the installer raises ``request.param``."""
    raised, why = request.param

    def start_service(**_: Any) -> Any:
        raise raised

    monkeypatch.setattr(service_host, "stop_service", lambda **_: True)
    monkeypatch.setattr(service_host, "start_service", start_service)
    return raised, why


by_failure = pytest.mark.parametrize(
    "failing", FAILURES, ids=[type(raised).__name__ for raised, _ in FAILURES], indirect=True
)


@by_failure
def test_a_failed_start_still_reconnects_the_hooks_and_says_how_to_recover(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failing: tuple[Exception, str],
) -> None:
    config_dir = _hooked(tmp_path / "claude", tool.script)
    _record(config_dir)
    monkeypatch.setattr("aisquare.services.lifecycle.__version__", "0.10.6")
    machine.new_version = "0.10.5"

    result = runner.invoke(app, ["--json", "upgrade", "--version", "0.10.5", "--yes"])

    assert result.exit_code == 0, result.output
    report = _one_object(result.stdout)
    assert (report["version"], report["upgraded"]) == ("0.10.5", True)
    assert [(hook["config_dir"], hook["refreshed"]) for hook in report["hooks"]] == [
        (str(config_dir), True)
    ]
    assert f"the rlx service did not start again: {failing[1]}{RECOVER}" in report["notes"]


@by_failure
def test_a_failed_start_after_a_failed_install_leaves_the_installs_own_answer(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    failing: tuple[Exception, str],
) -> None:
    """Nothing was installed, so the hooks are as they were: only the service is to start."""
    monkeypatch.setattr("aisquare.services.lifecycle.__version__", "0.10.6")
    machine.installer_exit, machine.new_version = 2, "0.10.6"

    result = runner.invoke(app, ["upgrade", "--version", "0.10.5", "--yes"])

    assert result.exit_code == 1, result.output
    said = " ".join(result.output.split())
    assert f"· the rlx service did not start again: {failing[1]}{START_IT} ✗ " in said, said
    assert "the upgrade failed: " in said, said


@pytest.mark.parametrize(
    ("release", "recover"), [("0.10.5", RECOVER), ("0.10.1", "")], ids=["service", "no service"]
)
def test_a_service_left_stopped_as_the_new_install_did_not_answer_says_how_to_recover(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    release: str,
    recover: str,
) -> None:
    """The start that was not tried is said the same way, but for a release with no service to
    start."""
    answer = install_route.run_captured

    def run_captured(argv: Any, *, timeout: float) -> install_route.Captured:
        if list(argv[-2:]) == ["service", "--help"]:
            return install_route.Captured(None, error="no answer within 60 s")
        return answer(argv, timeout=timeout)

    monkeypatch.setattr(install_route, "run_captured", run_captured)
    monkeypatch.setattr(service_host, "stop_service", lambda **_: True)
    monkeypatch.setattr("aisquare.services.lifecycle.__version__", "0.10.6")
    machine.new_version = release

    result = runner.invoke(app, ["--json", "upgrade", "--version", release, "--yes"])

    assert result.exit_code == 0, result.output
    said = f"the rlx service stays stopped: {release} could not be asked (no answer within 60 s)"
    assert said + recover in _one_object(result.stdout)["notes"]


@by_failure
def test_a_failed_start_after_ctrl_c_is_said_and_the_run_ends_as_interrupted(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    failing: tuple[Exception, str],
) -> None:
    """What uv left behind is not known, so both commands are named."""

    def interrupted(*_: Any, **__: Any) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(install_route, "run_installer", interrupted)

    result = runner.invoke(app, ["upgrade", "--yes"])

    assert result.exit_code == 130, result.output
    said = " ".join(result.output.split())
    assert f"· the rlx service did not start again: {failing[1]}{RECOVER}" in said, said
