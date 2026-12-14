"""A real fleet on the test's own tmux server, for ``fleet ls --follow``'s live checks (#91).

``tests/conftest.py``'s ``no_real_fleet`` gives every test a ``TMUX_TMPDIR`` of its own, so the
fleet's ``-L asq`` server here is the test's, never the owner's. Its agents are real
``fleet spawn``s of a stand-in ``claude`` that prints one line and waits on stdin (Enter ends
it), each registered by its hooks as a real agent's is within seconds (SessionStart, then Stop:
``waiting``). A row whose hooks never ran has its screen read for Claude Code's trust question
on every listing, a capture no real fleet pays. POSIX and tmux only: the callers skip
elsewhere.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import paths
from aisquare.core.orchestrator import team_project
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from tests import fakebin

LIVE = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("tmux") is None,
    reason="a real tmux server is needed, which Windows and this box lack",
)


def rlx(*words: str, stdin: str | None = None) -> str:
    """``rlx words`` in this process; its stdout. It must succeed."""
    result = CliRunner().invoke(app, list(words), input=stdin)
    assert result.exit_code == 0, (words, result.output)
    return result.stdout


def hook(agent: FleetAgent, root: Path, event: str, name: str) -> None:
    """The hook ``name`` firing for ``agent``'s session, as Claude Code fires it."""
    said = {"session_id": agent.session_id, "cwd": str(root), "hook_event_name": event,
            "source": "startup", "prompt": "go"}  # fmt: skip
    rlx("hook", name, stdin=json.dumps(said))


def spawn(project: ProjectInfo, root: Path) -> FleetAgent:
    """One agent spawned in ``project``, registered by its hooks: ``waiting``. Looked at, as a
    hook that failed exits 0 too, and an agent it left unregistered reads ``waiting`` as well,
    its screen captured on every listing."""
    agent = fleet_service.spawn(project, "coder", worktree=False).agent
    hook(agent, root, "SessionStart", "session-start")
    hook(agent, root, "Stop", "stop")
    assert agent.session_id is not None
    with store_session() as store:
        session = store.get_session(agent.session_id)
    assert session is not None, f"{agent.label}'s hooks registered no session"
    assert session.last_seen_at >= agent.created_at, (session.last_seen_at, agent.created_at)
    return agent


def spawned_fleet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, projects: int, per: int
) -> list[tuple[ProjectInfo, Path, list[FleetAgent]]]:
    """``projects`` projects of ``per`` agents each, read until two reads 6 s apart agree."""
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
    made: list[tuple[ProjectInfo, Path, list[FleetAgent]]] = []
    for n in range(projects):
        root = tmp_path / f"project-{n}"
        root.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        monkeypatch.chdir(root)
        rlx("team", "on")
        info = team_project(root)
        with store_session() as store:
            store.onboard_project(info)
        made.append((info, root, [spawn(info, root) for _ in range(per)]))
    settle([info for info, _, _ in made])
    return made


def quiet() -> bool:
    """Whether no pane has printed for longer than ``fleet.ACTIVITY_WINDOW``."""
    _, printed = fleet_service.server().every_window()
    now = datetime.now(UTC)
    return all(now - at > fleet_service.ACTIVITY_WINDOW for at in printed.values())


def settle(projects: list[ProjectInfo], seconds: float = 120.0) -> None:
    """Until two reads of ``projects`` 6 s apart agree, the second of them with every pane
    :func:`quiet`: nothing changing, and nothing left to look at.

    A listing looks once at a waiting agent's screen when its pane drew something after its last
    hook and has been quiet since, for a dialog no hook tells of (``fleet._derive``). Here the
    hooks fire at once and the agent prints its line when ``launch`` has started it: on a slow
    runner the pane's quiet began after the last of these reads, and that look was a test's
    first read's (#90: twice in CI)."""
    deadline = time.monotonic() + seconds
    before = None
    while True:
        still = quiet()  # asked first: the read after it is the one that looks
        now = [
            [(s.agent.label, s.state, s.detail) for s in fleet_service.list_agents(p)]
            for p in projects
        ]
        if still and now == before:
            return
        assert time.monotonic() < deadline, now
        before = now
        time.sleep(6)


def follower_argv(*words: str) -> list[str]:
    """``rlx --json fleet ls --all words…`` as a process of this checkout."""
    return [sys.executable, "-m", "aisquare", "--json", "fleet", "ls", "--all", *words]


def child_env() -> dict[str, str]:
    """The test's environment, for a process it starts."""
    return dict(os.environ)


def read_line(fd: int, seconds: float) -> str:
    """One line from ``fd``, read with no buffer of Python's (``os.read``), within ``seconds``:
    a hang is a failure, never a stuck run."""
    import select

    got = b""
    deadline = time.monotonic() + seconds
    while not got.endswith(b"\n"):
        left = deadline - time.monotonic()
        assert left > 0, f"no line within {seconds} s: {got!r}"
        ready, _, _ = select.select([fd], [], [], left)
        if ready:
            chunk = os.read(fd, 1)
            assert chunk, f"the stream ended: {got!r}"
            got += chunk
    return got.decode("utf-8")


def reap_within(pid: int, seconds: float) -> tuple[int, float]:
    """``pid``'s exit code and the CPU it and its waited children spent (``os.wait4``), within
    ``seconds``: a process that does not end fails the test, after a SIGKILL."""
    import signal

    if sys.platform == "win32":  # the live checks skip there (LIVE); this says so to mypy
        raise NotImplementedError("os.wait4 is POSIX's")
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        done, status, usage = os.wait4(pid, os.WNOHANG)
        if done:
            return os.waitstatus_to_exitcode(status), usage.ru_utime + usage.ru_stime
        time.sleep(0.02)
    os.kill(pid, signal.SIGKILL)
    os.wait4(pid, 0)
    raise AssertionError(f"pid {pid} did not end within {seconds} s")


class FollowerProcess:
    """One ``rlx --json fleet ls … --follow`` process. ``collect``: its stdout lines read as they
    come, by a thread; without it the test reads its stdout itself (:func:`read_line`)."""

    def __init__(self, *words: str, collect: bool = True, env: dict[str, str] | None = None):
        import threading

        self.argv = follower_argv(*words)
        self.process = subprocess.Popen(
            self.argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env or child_env(),
        )
        self.lines: list[str] = []
        if collect:
            threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.lines.append(line.decode("utf-8"))

    def wait_for(self, count: int, seconds: float = 60.0) -> None:
        """Until ``count`` lines have come."""
        deadline = time.monotonic() + seconds
        while len(self.lines) < count:
            assert self.process.poll() is None, (self.argv, self.lines, self.stderr())
            assert time.monotonic() < deadline, (self.argv, self.lines)
            time.sleep(0.05)

    def stderr(self) -> str:
        """What it wrote on stderr: read once it has ended."""
        return self.process.stderr.read().decode("utf-8") if self.process.stderr else ""

    def reap(self, seconds: float = 10.0) -> tuple[int, float]:
        """Its exit code and the CPU it and its waited children spent, within ``seconds``."""
        code, spent = reap_within(self.process.pid, seconds)
        self.process.returncode = code
        return code, spent

    def end(self) -> float:
        """SIGTERM; it exits 0 with nothing on stderr, within 3 s. The CPU it spent."""
        import signal

        self.process.send_signal(signal.SIGTERM)
        code, spent = self.reap(3.0)
        assert code == 0, (self.argv, code, self.stderr())
        assert self.stderr() == "", self.argv
        return spent
