"""An update that stops with the old install half removed runs the installer again (UP1).

uv removes the old install and then makes the new one. Working agents run hooks and status
lines from it meanwhile, and one that writes a cache file into a folder being removed stops uv
with "Directory not empty": ``rlx`` was then gone, until the person ran the printed command.
The same command works the second time, so the update runs it itself, at most twice more, and
only where files of the old install are gone. A failure that removed nothing reads as it did.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import program
from aisquare.services import install_route, lifecycle, service_host
from tests.installer_seams import no_real_installer  # noqa: F401 — autouse, applied by import
from tests.test_lifecycle_upgrade import (
    Machine,
    Tool,
    _a_service,
    _hooked,
    _one_object,
    _prefix,
    _receipt,
    _record,
    machine,  # noqa: F401
    tool,  # noqa: F401
)
from tests.test_moving_back_starts_the_service_again import THE_PING, UPGRADE

AGAIN = "the install stopped partway, as it can while agents use rlx. Trying again"
UV_EXIT = 2


@pytest.fixture
def held(tool: Tool, monkeypatch: pytest.MonkeyPatch) -> Path:  # noqa: F811
    """A module of the running install, with a cache file beside it; the rlx service runs, and
    ``rlx`` is this install's as long as its script is there."""
    module = tool.prefix / "lib" / "aisquare" / "hook.py"
    (module.parent / "__pycache__").mkdir(parents=True)
    module.write_text("old", encoding="utf-8")
    (module.parent / "__pycache__" / "hook.pyc").write_text("old", encoding="utf-8")
    monkeypatch.setattr(service_host, "stop_service", lambda **_: True)
    monkeypatch.setattr(service_host, "running_service", lambda **_: None)
    monkeypatch.setattr(service_host, "start_service", lambda **_: _a_service(8, "0.9.1"))
    monkeypatch.setattr(program, "ours_on_path", lambda _name: tool.script.exists())
    program.word.cache_clear()
    return module


def _uv(
    monkeypatch: pytest.MonkeyPatch,
    machine: Machine,  # noqa: F811
    *runs: Callable[[], int],
) -> None:
    """uv's runs in turn, each recorded in ``machine.installs``."""
    left = list(runs)

    def run_installer(argv: Any, *, env: Any, to_stderr: bool) -> int:
        machine.installs.append((list(argv), dict(env), to_stderr))
        return left.pop(0)()

    monkeypatch.setattr(install_route, "run_installer", run_installer)


def _flat(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.parametrize("failures", [1, 2])
def test_an_install_that_stopped_partway_is_run_again_and_ends_as_a_clean_one(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    held: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failures: int,
) -> None:
    """The install that lost only some files still answers its version: the files tell."""
    _record(_hooked(tmp_path / "claude", tool.script))

    def stops() -> int:
        held.unlink(missing_ok=True)
        return UV_EXIT

    def works() -> int:
        held.write_text("new", encoding="utf-8")
        return 0

    _uv(monkeypatch, machine, works)
    clean = runner.invoke(app, ["upgrade", "--yes"])
    machine.installs.clear()
    _uv(monkeypatch, machine, *[stops] * failures, works)

    result = runner.invoke(app, ["upgrade", "--yes"])

    assert result.exit_code == 0, result.output
    assert len(machine.installs) == failures + 1
    assert len({tuple(argv) for argv, _env, _err in machine.installs}) == 1, "the same command"
    assert machine.slept == [lifecycle.INSTALL_AGAIN_SECONDS] * failures
    assert result.stdout.count(AGAIN) == 1, "said once, calmly"
    rest = [line for line in result.stdout.splitlines() if AGAIN not in line]
    assert rest == clean.stdout.splitlines(), "the service, the hooks and the end: all the same"
    assert "✓ hooks re-connected in" in clean.stdout and "runs again (pid 8)" in clean.stdout


@pytest.mark.parametrize("as_json", [False, True], ids=["said", "json"])
@pytest.mark.parametrize("ran", [True, False], ids=["the service ran", "no service"])
def test_an_install_that_never_finishes_names_what_brings_rlx_back(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    held: Path,
    monkeypatch: pytest.MonkeyPatch,
    ran: bool,
    as_json: bool,
) -> None:
    monkeypatch.setattr(service_host, "stop_service", lambda **_: ran)

    def stops() -> int:
        shutil.rmtree(tool.prefix, ignore_errors=True)
        return UV_EXIT

    _uv(monkeypatch, machine, stops, stops, stops)
    monkeypatch.setattr(
        install_route,
        "run_captured",
        lambda argv, *, timeout: install_route.Captured(None, error="No such file or directory"),
    )

    result = runner.invoke(app, [*(["--json"] if as_json else []), "upgrade", "--yes"])

    assert result.exit_code == 1, result.output
    assert len(machine.installs) == 1 + lifecycle.INSTALL_AGAIN_TRIES == 3
    said = _flat(result.stderr)
    command = install_route.command_line(machine.installs[0][0])
    if as_json:  # one object, with the command; the rest beside it, as before
        assert _one_object(result.stdout) == {
            "error": "upgrade_failed",
            "hint": command,
            "detail": "uv exited 2",
        }
        assert ("to recover, run `rlx service start`, then `rlx agents" in said) is ran, said
        return
    by_hand = f"Run it again by hand: {command}"
    start = f"{install_route.INSTALLER_ONE_LINER} — then run `rlx service start` and `rlx agents"
    assert "the upgrade failed: uv exited 2" in said and by_hand in said, said
    assert install_route.INSTALLER_ONE_LINER in said, said
    assert (start in said[said.index(by_hand) :]) is ran, said
    assert f"(its output is above). Your agents and your board are kept. {by_hand}" in said, said
    assert "stays stopped" not in _flat(result.output), "how to start it is said once, last"


def test_a_failure_that_removed_nothing_is_not_run_again_and_reads_as_before(
    runner: CliRunner,
    tool: Tool,  # noqa: F811
    machine: Machine,  # noqa: F811
    held: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No network, or a version no index has: uv resolves first, so rlx is as it was. A cache
    file that went meanwhile says nothing."""

    def refused() -> int:
        (held.parent / "__pycache__" / "hook.pyc").unlink()
        return UV_EXIT

    _uv(monkeypatch, machine, refused)
    machine.new_version = "0.9.0"

    result = runner.invoke(app, ["upgrade", "--yes"])

    assert result.exit_code == 1, result.output
    assert len(machine.installs) == 1 and machine.slept == []
    assert "Trying again" not in result.output
    command = install_route.command_line(machine.installs[0][0])
    assert _flat(result.stderr) == (
        "✗ the upgrade failed: uv exited 2 (its output is above). rlx 0.9.0 is still installed. "
        f"Run it again by hand: {command}"
    )
    assert "runs again (pid 8)" in result.stdout, "the service it stopped is back"


@pytest.mark.skipif(sys.platform == "win32", reason="the rlx service runs on macOS and Linux")
@pytest.mark.parametrize("works", [True, False], ids=["the second run works", "none works"])
def test_a_process_whose_own_install_is_removed_under_it_still_tries_again(
    tmp_path: Path, works: bool
) -> None:
    """As a person's ``rlx upgrade`` is: from uv's first run on, it can import nothing of rlx's."""
    prefix = _prefix(tmp_path / "uv", _receipt('{ name = "aisquare-cli" }', python="3.13"))
    script = prefix / "bin" / "aisquare"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    _record(_hooked(tmp_path / "claude", script))
    record = tmp_path / "record.json"
    first = "    sys.meta_path.insert(0, Replaced())\n    return 0\n"
    asked = "    ran.append(list(argv))\n"
    assert UPGRADE.count(first) == 1 == UPGRADE.count(asked), "control: the seams to change"
    program_text = UPGRADE.replace(
        first,
        "    import shutil\n    runs.append(1)\n"
        "    if len(runs) == 1:\n        sys.meta_path.insert(0, Replaced())\n"
        "        shutil.rmtree(prefix)\n"
        f"    if {works} and len(runs) == 2:\n"
        "        (prefix / 'bin').mkdir(parents=True)\n"
        "        (prefix / 'bin' / 'aisquare').touch()\n        return 0\n"
        "    return 2\n",
    ).replace(
        asked,
        asked + "    if not prefix.exists():\n"
        "        return install_route.Captured(None, error='No such file or directory')\n",
    )

    done = subprocess.run(
        [sys.executable, "-P", "-c", "runs = []\n" + program_text, str(prefix), str(record)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    refused = json.loads(record.read_text(encoding="utf-8"))["refused"]
    assert set(refused) <= {THE_PING}, "imported before the installer runs, or not at all"
    said = _flat(done.stdout)
    assert "Traceback" not in done.stderr, done.stderr
    assert said.count(AGAIN) == 1, said
    if works:
        assert done.returncode == 0, done.stderr
        assert "✓ rlx 0.10.5 (was 0.10.6)" in said and "✓ hooks re-connected in" in said, said
        assert "· the rlx service runs again (pid 4242), on 0.10.5" in said, said
    else:
        assert done.returncode == 1, done.stderr
        assert "service start` and `" in _flat(done.stderr), done.stderr
        assert "Your agents and your board are kept" in _flat(done.stderr), done.stderr
