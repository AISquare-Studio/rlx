"""#91, acceptance 3: ``fleet ls --follow`` is quiet and cheap over a fleet where nothing changes.

rlx.app's whole budget while visible is 1% of a core. With ``--every-project --follow`` over 15
agents in 3 projects, and ``--follow`` over one project's 5, nothing changing for 60 s, each
follower prints only its start batch (with ``synced``) and spends under 0.6 s of CPU, its own
and its tmux clients' (``RUSAGE_CHILDREN``, as ``os.wait4`` reports a child's).

On the suite's REAL tmux, on the test's private socket (``tests/conftest.py``'s
``no_real_fleet``: every ``-L`` name resolves under a ``TMUX_TMPDIR`` of the test's own, never
the owner's ``asq``). The agents are real ``fleet spawn``s of a stand-in ``claude`` that prints
one line and waits. Skipped where tmux is missing (CI's Linux test job installs it) and on
Windows. The start-up cost is no steady cost: each follower is measured twice, ended at its
start batch and 60 s later, and the steady cost is the difference.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import paths
from aisquare.core.orchestrator import team_project
from aisquare.core.store import store_session
from aisquare.models import ProjectInfo
from aisquare.services import fleet as fleet_service
from tests import fakebin

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("tmux") is None,
    reason="the cost is measured on a real tmux server, which Windows and this box lack",
)

QUIET_SECONDS = 60.0
BUDGET_SECONDS = 0.6
"""1% of a core over :data:`QUIET_SECONDS`."""
PROJECTS = 3
AGENTS_PER_PROJECT = 5


@dataclass
class Follower:
    """One ``rlx --json fleet ls … --follow`` process, its lines read as they come."""

    argv: list[str]
    process: subprocess.Popen[str]
    lines: list[str] = field(default_factory=list)
    _reader: threading.Thread | None = None

    @classmethod
    def start(cls, *words: str) -> Follower:
        argv = [sys.executable, "-m", "aisquare", "--json", "fleet", "ls", "--all", *words]
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        follower = cls(argv, process)
        follower._reader = threading.Thread(target=follower._read, daemon=True)
        follower._reader.start()
        return follower

    def _read(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.lines.append(line)

    def wait_for(self, count: int, seconds: float = 60.0) -> None:
        deadline = time.monotonic() + seconds
        while len(self.lines) < count:
            assert self.process.poll() is None, (self.argv, self.lines, self._stderr())
            assert time.monotonic() < deadline, (self.argv, self.lines)
            time.sleep(0.05)

    def _stderr(self) -> str:
        return self.process.stderr.read() if self.process.stderr else ""

    def end(self) -> float:
        """SIGTERM, and the CPU it and its waited children spent, in seconds."""
        self.process.send_signal(signal.SIGTERM)
        _, status, usage = os.wait4(self.process.pid, 0)
        self.process.returncode = os.waitstatus_to_exitcode(status)
        assert self.process.returncode == 0, (self.argv, self.process.returncode, self._stderr())
        return usage.ru_utime + usage.ru_stime


def _rlx(*words: str, stdin: str | None = None) -> None:
    result = CliRunner().invoke(app, list(words), input=stdin)
    assert result.exit_code == 0, (words, result.output)


def _repo(where: Path) -> Path:
    where.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=where, check=True)
    return where


@pytest.fixture
def fleet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[ProjectInfo]]:
    """15 agents in 3 projects on the test's own tmux server, each a stand-in ``claude``
    that prints a line and waits, read until two reads 6 s apart agree (nothing changing)."""
    bin_dir = tmp_path / "bin"
    fakebin.executable_fake(
        bin_dir, "claude", windows="", posix='echo "fake claude: $*"\nread line'
    )
    fakebin.prepend_to_path(bin_dir, monkeypatch)
    paths.ensure_home()
    paths.config_path().write_text(
        "[fleet]\nmax_agents_per_project = 10\nmin_free_mb = 0\nmax_agents_total = 0\n",
        encoding="utf-8",
    )
    projects: list[ProjectInfo] = []
    for n in range(PROJECTS):
        root = _repo(tmp_path / f"project-{n}")
        monkeypatch.chdir(root)
        _rlx("team", "on")
        info = team_project(root)
        with store_session() as store:
            store.onboard_project(info)
        for _ in range(AGENTS_PER_PROJECT):
            agent = fleet_service.spawn(info, "coder", worktree=False).agent
            # What its hooks say, as a real agent's do within seconds: started, then waiting.
            # (An agent whose hooks never ran has its screen read for the trust question on
            # every listing, a capture a real fleet never pays.)
            for event, hook in (("SessionStart", "session-start"), ("Stop", "stop")):
                said = {"session_id": agent.session_id, "cwd": str(root),
                        "hook_event_name": event, "source": "startup"}  # fmt: skip
                _rlx("hook", hook, stdin=json.dumps(said))
        projects.append(info)
    deadline = time.monotonic() + 120
    before = None
    while True:
        now = [
            [(s.agent.label, s.state, s.detail) for s in fleet_service.list_agents(p)]
            for p in projects
        ]
        if now == before:
            break
        assert time.monotonic() < deadline, now
        before = now
        time.sleep(6)
    assert sum(len(rows) for rows in now) == PROJECTS * AGENTS_PER_PROJECT, now
    yield projects


@pytest.mark.usefixtures("keychain_fake_for_children")
def test_a_quiet_fleet_prints_its_start_alone_and_costs_under_1_percent_of_a_core(
    fleet: list[ProjectInfo],
) -> None:
    one = fleet[0]
    # Each follower's start alone: ended at its start batch.
    every_start = Follower.start("--every-project", "--follow")
    single_start = Follower.start("-P", one.id, "--follow")
    every_start.wait_for(PROJECTS + 1)
    single_start.wait_for(1)
    start_cost = {"every": every_start.end(), "single": single_start.end()}
    # Then each again, kept 60 s past its start batch.
    every = Follower.start("--every-project", "--follow")
    single = Follower.start("-P", one.id, "--follow")
    every.wait_for(PROJECTS + 1)
    single.wait_for(1)
    time.sleep(QUIET_SECONDS)
    total_cost = {"every": every.end(), "single": single.end()}
    steady = {name: total_cost[name] - start_cost[name] for name in total_cost}
    print(f"start {start_cost}, start + {QUIET_SECONDS:.0f} s {total_cost}, steady {steady}")

    assert len(every.lines) == PROJECTS + 1, every.lines  # the start batch, then synced
    assert '"synced": true' in every.lines[-1], every.lines
    assert len(single.lines) == 1, single.lines
    for name, spent in steady.items():
        assert spent < BUDGET_SECONDS, f"{name}: {spent:.3f} s in {QUIET_SECONDS:.0f} s ({steady})"
