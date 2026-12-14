"""#103: ``rlx doctor --only fleet-hosts``, the doctor's fleet host rows and nothing else run.

rlx.app reads ``fleet host tmux`` once after an action of its own that started the server. The
whole doctor reads the Keychain once per Claude account, and an app must never be what makes macOS
ask for it. So the narrow form is held to both halves: its rows are the whole doctor's, word for
word, and it starts no process but the hosts' own, connects to nothing and writes nothing.

An rlx from before it answers as to any option it does not know, exit 2. rlx.app takes that for a
failed check, and never runs the whole doctor in its place.
"""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from aisquare.cli.app import app
from aisquare.core import feature_use, paths, responsible, sharing
from aisquare.core.store import store_session
from aisquare.models import CheckStatus, DoctorCheck
from aisquare.services import active_ping, diagnostics, rlxd_host
from aisquare.services import fleet as fleet_service

ONLY = ("doctor", "--only", "fleet-hosts")
OWN = responsible.Owner(own=True, name="own")
AN_APP = responsible.Owner(own=False, name="pid 88101 (iTerm2)", app=True)


def _rlx(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


def _rows(result: Result) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = json.loads(result.stdout)
    return rows


class _Server:
    """The fleet's tmux server as the doctor's row asks it: up, pid 4242."""

    def available(self) -> bool:
        return True

    def server_absent(self) -> bool:
        return False

    def server_pid(self) -> int:
        return 4242


@pytest.fixture
def both_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    """tmux, which an app owns, and rlxd, rlx's own and kept though agents start on tmux."""
    owners = {4242: AN_APP, 4343: OWN}
    paths.ensure_home()
    monkeypatch.setattr(diagnostics, "_fleet_server", lambda socket: _Server())
    monkeypatch.setattr(rlxd_host, "status_or_none", lambda call=None: {"pid": 4343})
    monkeypatch.setattr(responsible, "owner", lambda pid, resolve=None: owners[pid])
    monkeypatch.setattr(
        fleet_service, "other_host_kept", lambda config=None: "stays up: rlxd holds 1 live PTY"
    )


# --- the same rows --------------------------------------------------------------------------------


def test_its_rows_are_the_whole_doctors_word_for_word(both_hosts: None) -> None:
    every = _rows(_rlx("--json", "doctor"))
    whole = [row for row in every if row["name"].startswith("fleet host")]
    assert len(every) > len(whole)
    narrow = _rlx("--json", *ONLY)
    assert narrow.exit_code == 0, narrow.output
    assert _rows(narrow) == whole
    tmux, rlxd = whole
    assert (tmux["name"], tmux["status"]) == ("fleet host tmux", "warn")
    assert "; responsible: pid 88101 (iTerm2)" in tmux["detail"] and tmux["fix"]
    assert (rlxd["name"], rlxd["status"]) == ("fleet host rlxd", "ok")
    assert "; responsible: own" in rlxd["detail"] and "holds 1 live PTY" in rlxd["detail"]


def test_the_envelope_holds_the_same_rows_and_no_fixes(both_hosts: None) -> None:
    bare = _rows(_rlx("--json", *ONLY))
    versioned = _rlx("--json", "--schema-version", "1", *ONLY)
    assert versioned.exit_code == 0, versioned.output
    assert json.loads(versioned.stdout) == {
        "schema_version": 1,
        "ok": True,
        "data": {"checks": bare, "fixes": []},
    }


def test_a_person_reads_the_same_lines(both_hosts: None) -> None:
    said = _rlx(*ONLY).output
    assert "fleet host tmux: the tmux server" in said and "fleet host rlxd: rlxd runs" in said


def test_no_host_running_is_no_rows_and_exit_0(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rlxd_host, "status_or_none", lambda call=None: None)
    monkeypatch.setattr(_Server, "server_absent", lambda self: True)
    monkeypatch.setattr(diagnostics, "_fleet_server", lambda socket: _Server())
    monkeypatch.setattr(fleet_service, "other_host_kept", lambda config=None: None)
    paths.ensure_home()
    done = _rlx("--json", *ONLY)
    assert (done.exit_code, _rows(done)) == (0, [])


def test_a_failing_row_exits_1_as_the_whole_doctors_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failing = DoctorCheck(name="fleet host tmux", status=CheckStatus.fail, detail="x")
    monkeypatch.setattr(diagnostics, "_check_fleet_hosts", lambda: [failing])
    assert _rlx("--json", *ONLY).exit_code == 1


# --- and nothing else -----------------------------------------------------------------------------


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every program a command starts and every address it connects to, by name."""
    seen: list[str] = []
    real_popen, real_connect = subprocess.Popen.__init__, socket.socket.connect

    def popen(self: Any, args: Any, *rest: Any, **options: Any) -> None:
        seen.append(Path(args if isinstance(args, str) else str(args[0])).name)
        real_popen(self, args, *rest, **options)

    def connect(self: socket.socket, address: Any) -> None:
        seen.append(f"connect {address}")
        real_connect(self, address)

    monkeypatch.setattr(subprocess.Popen, "__init__", popen)
    monkeypatch.setattr(socket.socket, "connect", connect)
    return seen


@pytest.fixture
def counted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What the CLI does around a command a person runs: its use counted, a shipment, a ping."""
    seen: list[str] = []
    monkeypatch.setattr(feature_use, "record", lambda path, *a, **k: seen.append(path))
    monkeypatch.setattr(sharing, "start_background_ship", lambda *a, **k: seen.append("ship"))
    monkeypatch.setattr(active_ping, "start_background", lambda *a, **k: seen.append("ping"))
    return seen


def _files(home: Path) -> dict[str, tuple[int, int]]:
    """Every file and folder of ``home``: its size, and when it was last written."""
    return {
        str(path.relative_to(home)): (path.lstat().st_size, path.lstat().st_mtime_ns)
        for path in [home, *home.rglob("*")]
    }


@pytest.fixture
def a_fleet_server() -> Iterator[int]:
    """The fleet's own tmux server, real, in the test's private folder: its pid."""
    if sys.platform == "win32" or shutil.which("tmux") is None:
        pytest.skip("no tmux here")
    paths.ensure_home()
    with store_session():
        pass  # the store as a home in use has it
    server = fleet_service.server()
    server.spawn_window("asq-one", name="coder-1", cwd=Path("/tmp"), command=["sleep", "60"])
    pid = server.server_pid()
    assert pid is not None
    yield pid
    server.kill_server()


def test_on_a_real_server_it_asks_tmux_alone_and_writes_nothing(
    a_fleet_server: int, started: list[str], counted: list[str]
) -> None:
    """No ``security``, no agent's ``--version``, no connection: every process it starts is
    seen, whatever check would have started it."""
    home = paths.aisquare_home()
    before = _files(home)
    done = _rlx("--json", *ONLY)
    assert done.exit_code == 0, done.output
    [row] = _rows(done)
    assert row["name"] == "fleet host tmux" and f"(pid {a_fleet_server})" in row["detail"]
    assert set(started) == {"tmux"}, started
    assert _files(home) == before
    assert counted == [], "an app's look is no use of a person's"


def test_the_whole_doctor_is_what_the_recorders_would_see(
    both_hosts: None, started: list[str], counted: list[str]
) -> None:
    """The control: the same recorders, on the doctor rlx.app must not run."""
    _rlx("--json", "doctor")
    assert started, "the whole doctor starts programs"
    assert counted == ["cli.doctor", "ship", "ping"]


# --- what it refuses ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "more",
    [
        ["--only", "keychain"],
        ["--only", "fleet-hosts", "--live"],
        ["--only", "fleet-hosts", "--fix"],
        ["--only"],
    ],
    ids=["an unknown name", "--live", "--fix", "no name"],
)
def test_a_usage_error_exits_2_and_runs_no_check(
    more: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[str] = []
    monkeypatch.setattr(diagnostics, "doctor", lambda **_: ran.append("doctor"))
    monkeypatch.setattr(diagnostics, "doctor_only", lambda only: ran.append("only"))
    monkeypatch.setattr(diagnostics, "apply_fixes", lambda: ran.append("fixes"))
    bare = _rlx("--json", "doctor", *more)
    assert bare.exit_code == 2 and json.loads(bare.stdout)["error"] == "usage", bare.output
    versioned = _rlx("--json", "--schema-version", "1", "doctor", *more)
    assert versioned.exit_code == 2, versioned.output
    assert json.loads(versioned.stdout)["error"]["code"] == "usage"
    assert ran == []
