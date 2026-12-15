"""#88: the fleet's host, tmux or rlxd (``[fleet] host``), and a fleet with agents on both.

``[fleet] host`` is read by a spawn alone. An agent keeps its own host: a restart or a resume
brings it back there whatever the setting says now, or is refused there (pin (e)), and never
falls back to the other host. A host a new agent cannot start on is refused the same way
(pin (c)). Every verb acts on an agent by its own host: tmux's fake (``tests.test_fleet_service
.FakeTmux``) for one, :class:`FakeRlxd` (rlxd's ``pty.*`` methods, as ``rlxd call`` answers
them) for the other.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import launch_seal, paths
from aisquare.core.orchestrator import FLEET_AGENT_ENV_VAR
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import rlxd_host
from aisquare.services.rlxd_host import RlxdUnreachable
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    _board_session,
    _settings,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)

STARTED = "2026-12-13T10:00:00Z"


class FakeRlxd:
    """rlxd's PTY methods as ``rlxd call`` answers them, for one home: what the fleet asks
    (``pty.spawn``, ``pty.list``, ``pty.screen``, ``pty.write``, ``pty.kill``, ``status``),
    and every PTY's process as the process table names it (:meth:`names`)."""

    def __init__(self) -> None:
        self.running = True
        self.installed = True
        self.serves = 0
        """How many times ``rlxd serve --detach`` was run (``rlxd_host._serve_detached``)."""
        self.ptys: dict[str, dict[str, Any]] = {}
        self.spawned: list[dict[str, Any]] = []
        self.typed: list[tuple[str, str, str]] = []
        self.killed: list[str] = []
        self.commands: dict[int, str] = {}
        """Each PTY's process as ``ps`` names it: the agent, once its launcher exec'd it."""
        self.screens: dict[str, list[str]] = {}
        self.service_wanted = False
        """``status.service.wanted``: rlxd runs the rlx service (#19's login item)."""
        self.runs = 0
        self.jobs: list[dict[str, Any]] = []
        self.clients: dict[str, int] = {"cli": 1}
        self.stops = 0
        """How many times it agreed to stop (``stop_if_idle``)."""
        self.unanswering: str | None = None
        """A wedged rlxd: what every call fails with, though it runs and so do its PTYs."""
        self.pid = 4242
        self.asked: list[str] = []
        self._count = 0

    def _held(self) -> str | None:
        """What ``stop_if_idle`` refuses for, in rlxd's words and order
        (``rlxd/crates/rlxd/src/server.rs``'s ``held``)."""
        live = sum(not pty["exited"] for pty in self.ptys.values())
        enabled = sum(bool(j["enabled"] and not j["paused"]) for j in self.jobs)
        if self.service_wanted:
            return "rlxd runs the service, which its login item keeps"
        if live:
            return f"rlxd holds {live} live PTY{'' if live == 1 else 's'}"
        if self.runs:
            return f"rlxd has {self.runs} run{'' if self.runs == 1 else 's'} going or queued"
        if enabled:
            return f"rlxd has {enabled} enabled job{'' if enabled == 1 else 's'}"
        held = [role for role in ("app", "tui", "remote") if self.clients.get(role)]
        return f"rlxd has a connected {' and '.join(held)} client" if held else None

    def serve(self) -> None:
        if not self.installed:
            raise rlxd_host.RlxdMissing
        if self.running:
            raise RlxdUnreachable("already_running: an rlxd already runs for this home")
        self.pid += 1
        self.running = True
        self.serves += 1

    def names(self, pids: Sequence[int]) -> dict[int, str]:
        return {pid: self.commands[pid] for pid in pids if pid in self.commands}

    def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.asked.append(method)
        if not self.installed:
            raise rlxd_host.RlxdMissing
        if self.unanswering is not None:
            raise rlxd_host.RlxdTimedOut(self.unanswering)
        if not self.running:
            raise RlxdUnreachable("not_running: rlxd is not running for this home")
        if method == "stop_if_idle":
            held = self._held()
            if held is not None:
                raise RlxdUnreachable(f"not_idle: {held}")
            self.running = False
            self.stops += 1
            return {"pid": self.pid}
        if method == "status":
            return {
                "pid": self.pid,
                "service": {"wanted": self.service_wanted, "restarts": 0},
                "runs": {"live": self.runs, "queued": 0},
                "jobs": {"count": len(self.jobs)},
                "clients": dict(self.clients),
            }
        if method == "job.list":
            return {"jobs": [dict(job) for job in self.jobs]}
        if method == "pty.spawn":
            self._count += 1
            pty_id = f"{self._count:032x}"
            pid = 40_000 + self._count
            self.ptys[pty_id] = {
                "pty_id": pty_id,
                "label": params.get("label"),
                "argv": list(params["argv"]),
                "cwd": params.get("cwd") or "/",
                "pid": pid,
                "cols": params["cols"],
                "rows": params["rows"],
                "started_at": STARTED,
                "exited": False,
            }
            self.commands[pid] = "claude"
            self.spawned.append({**params, "pty_id": pty_id})
            return {"pty_id": pty_id}
        if method == "pty.list":
            return {"ptys": [dict(pty) for pty in self.ptys.values()]}
        pty_id = str(params.get("pty_id"))
        pty = self.ptys.get(pty_id)
        if pty is None:
            raise RlxdUnreachable(f"unknown_pty: no PTY {pty_id}")
        if method == "pty.screen":
            rows = int(pty["rows"])
            lines = (self.screens.get(pty_id, []) + [""] * rows)[:rows]
            return {
                "pty_id": pty_id,
                "text": "".join(f"{line}\n" for line in lines),
                "cursor": {"x": 0, "y": 0, "visible": True},
                "cols": pty["cols"],
                "rows": rows,
                "alternate": False,
                "history": 0,
                "exited": pty["exited"],
                "seq": 1,
            }
        if method == "pty.write":
            if "keys" in params:
                self.typed.extend((pty_id, "key", key) for key in params["keys"])
                last = [t for p, k, t in self.typed if p == pty_id and k != "key"][-1:]
                if "Enter" in params["keys"] and last == ["/exit"]:  # the agent ends, as told
                    pty.update(exited=True, status=0)
                    self.commands.pop(int(pty["pid"]), None)
            elif "paste" in params:
                self.typed.append((pty_id, "paste", params["paste"]))
            else:
                self.typed.append((pty_id, "text", params["text"]))
            return {}
        if method == "pty.kill":
            pty.update(exited=True, signal=9)
            self.commands.pop(int(pty["pid"]), None)
            self.killed.append(pty_id)
            return {}
        if method == "pty.resize":
            return {}
        raise AssertionError(f"the fleet asked rlxd for {method}")


@pytest.fixture
def fake_rlxd(monkeypatch: pytest.MonkeyPatch) -> FakeRlxd:
    """This home's rlxd, faked at ``rlxd_host``'s seams: its command line, its start, its
    install, and the process table."""
    fake = FakeRlxd()
    monkeypatch.setattr(rlxd_host, "_call_rlxd", fake.call)
    monkeypatch.setattr(rlxd_host, "_serve_detached", fake.serve)
    monkeypatch.setattr(rlxd_host, "installed", lambda: fake.installed)
    monkeypatch.setattr(rlxd_host, "process_names", fake.names)
    monkeypatch.setattr(rlxd_host, "_pause", lambda seconds: None)
    monkeypatch.setattr(rlxd_host, "_SETTLED", {})  # its PTY ids are this test's alone
    return fake


def _spawn_coder(info: ProjectInfo) -> FleetAgent:
    return fleet_service.spawn(info, "coder", worktree=False).agent


def test_a_spawn_with_the_setting_on_rlxd_starts_a_pty_and_no_tmux_window(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _settings(monkeypatch, host="rlxd")
    receipt = fleet_service.spawn(project, "coder", worktree=False)
    agent = receipt.agent

    assert tmux.spawned == [], "nothing on tmux"
    [spawned] = fake_rlxd.spawned
    # In memory its pane is its handle, its PTY; its row has no tmux pane.
    pty_id = spawned["pty_id"]
    assert (agent.host, agent.pty_id, agent.pane_id) == ("rlxd", pty_id, pty_id)
    with store_session() as store:
        [row] = store._conn.execute(  # type: ignore[attr-defined]
            "SELECT pane_id, pty_id, host FROM fleet_agent WHERE id = ?", (agent.id,)
        ).fetchall()
        assert tuple(row) == ("", pty_id, "rlxd")
        read = store.get_fleet_agent(agent.id)
    assert read is not None and read.pane_id == pty_id
    assert agent.tmux_socket == fleet_service.RLXD_SOCKET and agent.socket_path is None
    assert receipt.tmux_session is None
    # Its label, folder and the variable rlx.app attributes its writes by (acceptance 5).
    assert spawned["label"] == agent.label
    assert spawned["cwd"] == str(project.root)
    assert spawned["env"][FLEET_AGENT_ENV_VAR] == agent.id
    assert spawned["argv"][1:4] == ["-m", "aisquare", "launch"] or "launch" in spawned["argv"]
    # Where its record places it: the PTY, at rlxd's place.
    record = launch_seal.read(agent.id)
    assert isinstance(record, launch_seal.LaunchRecord) and record.window is not None
    assert (record.window.host, record.window.pty_id) == ("rlxd", agent.pty_id)
    placed = fleet_service.resolve_place(agent)
    assert isinstance(placed, fleet_service.Placed) and placed.rewritten is None
    assert placed.pane.pane_id == agent.pty_id
    assert isinstance(placed.pane.server(), rlxd_host.RlxdHost)


def test_fleet_ls_shows_an_agent_on_rlxd_live_with_its_handle_and_null_tmux_keys(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _settings(monkeypatch, host="rlxd")
    agent = _spawn_coder(project)
    [status] = fleet_service.list_agents(project)

    assert status.agent.id == agent.id and status.state not in ("lost", "exited", "unknown")
    row = fleet_service.row_json(status)
    assert row["host"] == "rlxd" and row["tmux_session"] is None
    assert row["agent"]["pty_id"] == agent.pty_id
    for key in ("pane_id", "tmux_socket", "socket_path"):
        assert key in row["agent"] and row["agent"][key] is None, key
    assert "host" not in row["agent"], "the row says it, as pinned"

    fake_rlxd.ptys[str(agent.pty_id)]["exited"] = True  # its process ended on its own
    [ended] = fleet_service.list_agents(project, live_only=False)
    assert ended.state in ("exited", "ended", "lost") or ended.agent.ended_at is not None


def test_rlxd_down_is_started_for_a_spawn(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _settings(monkeypatch, host="rlxd")
    fake_rlxd.running = False
    agent = _spawn_coder(project)
    assert fake_rlxd.serves == 1 and agent.host == "rlxd" and tmux.spawned == []


def test_a_spawn_on_an_unusable_rlxd_is_host_unavailable_and_never_falls_back_to_tmux(
    both_hosts_here: None,
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _settings(monkeypatch, host="rlxd")
    fake_rlxd.running = fake_rlxd.installed = False
    with pytest.raises(fleet_service.HostUnavailable) as refused:
        _spawn_coder(project)
    assert refused.value.ref == "fleet.host"
    assert "daemon install" in refused.value.hint
    assert "config set fleet.host tmux" in refused.value.hint
    assert refused.value.cause == "rlxd is not installed beside rlx"
    assert tmux.spawned == [] and fake_rlxd.spawned == []


def test_a_spawn_on_tmux_without_tmux_is_host_unavailable_and_never_falls_back_to_rlxd(
    both_hosts_here: None,
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _settings(monkeypatch, host="tmux")
    tmux.installed = False
    with pytest.raises(fleet_service.HostUnavailable) as refused:
        _spawn_coder(project)
    assert refused.value.ref == "fleet.host"
    assert refused.value.hint.startswith("Install tmux, or run ")
    assert refused.value.hint.endswith("config set fleet.host rlxd")
    assert tmux.spawned == [] and fake_rlxd.spawned == []


def test_a_mixed_fleet_lists_tells_and_stops_each_agent_on_its_own_host(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _settings(monkeypatch, host="tmux")
    on_tmux = _spawn_coder(project)
    _settings(monkeypatch, host="rlxd")  # a flip moves nobody (acceptance 3)
    on_rlxd = _spawn_coder(project)
    assert (on_tmux.host, on_rlxd.host) == ("tmux", "rlxd")
    assert len(tmux.spawned) == 1 and len(fake_rlxd.spawned) == 1

    hosts = {s.agent.label: s.agent.host for s in fleet_service.list_agents(project)}
    assert hosts == {on_tmux.label: "tmux", on_rlxd.label: "rlxd"}

    tmux.set_command(on_tmux.pane_id, "claude")
    for agent in (on_tmux, on_rlxd):
        _board_session(agent, "waiting")
        result = fleet_service.tell(project, agent.label, f"hello {agent.label}")
        assert result.delivered, result.how
    assert tmux.typed == [
        (on_tmux.pane_id, "paste", f"hello {on_tmux.label}"),
        (on_tmux.pane_id, "key", "Enter"),
    ]
    assert fake_rlxd.typed == [
        (str(on_rlxd.pty_id), "paste", f"hello {on_rlxd.label}"),
        (str(on_rlxd.pty_id), "key", "Enter"),
    ]

    fleet_service.stop(project, on_rlxd.label, force=True)
    assert fake_rlxd.killed == [on_rlxd.pty_id] and on_tmux.pane_id not in tmux.killed
    fleet_service.stop(project, on_tmux.label, force=True)
    assert on_tmux.pane_id in tmux.killed and fake_rlxd.killed == [on_rlxd.pty_id]


@pytest.mark.parametrize("own", ["rlxd", "tmux"])
def test_a_restart_brings_a_stopped_agent_back_on_its_own_host_under_a_flipped_setting(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    own: str,
) -> None:
    other = "tmux" if own == "rlxd" else "rlxd"
    _settings(monkeypatch, host=own)
    agent = _spawn_coder(project)
    fleet_service.stop(project, agent.label, force=True)
    _settings(monkeypatch, host=other)
    before = (len(tmux.spawned), len(fake_rlxd.spawned))

    started = fleet_service.restart(project, agent.label).started

    assert started.host == own
    grew = (len(tmux.spawned) - before[0], len(fake_rlxd.spawned) - before[1])
    assert grew == ((0, 1) if own == "rlxd" else (1, 0)), "on its own host, nothing on the other"


def test_a_restart_with_its_own_rlxd_unusable_is_refused_naming_the_agent(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _settings(monkeypatch, host="rlxd")
    agent = _spawn_coder(project)
    fleet_service.stop(project, agent.label, force=True)
    _settings(monkeypatch, host="tmux")
    fake_rlxd.running = fake_rlxd.installed = False

    with pytest.raises(fleet_service.HostUnavailable) as refused:
        fleet_service.restart(project, agent.label)

    assert refused.value.ref == agent.label, "pin (e): the agent, not fleet.host"
    assert refused.value.hint.endswith("then restart the agent")
    assert tmux.spawned == [] and len(fake_rlxd.spawned) == 1, "nothing started anywhere"


def test_a_restart_with_its_own_rlxd_down_starts_it(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _settings(monkeypatch, host="rlxd")
    agent = _spawn_coder(project)
    fleet_service.stop(project, agent.label, force=True)
    fake_rlxd.running = False
    started = fleet_service.restart(project, agent.label).started
    assert fake_rlxd.serves == 1 and started.host == "rlxd" and tmux.spawned == []


# --- cleanup: the host the setting does not name winds down when it is empty --------------


def test_the_last_tmux_agent_ended_with_the_setting_on_rlxd_ends_the_asq_server(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _settings(monkeypatch, host="tmux")
    agent = _spawn_coder(project)
    _settings(monkeypatch, host="rlxd")
    tmux.die(agent.pane_id, 0)  # it exited; remain-on-exit keeps its dead pane
    fleet_service.list_agents(project)  # the listing notices the end
    assert tmux.sessions == {} and not tmux.running, "its sessions killed, the server ended"
    assert fake_rlxd.stops == 0, "the host the setting names is left as it is"


def test_a_live_tmux_pane_keeps_the_asq_server_whatever_the_setting(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _settings(monkeypatch, host="tmux")
    agent = _spawn_coder(project)
    _settings(monkeypatch, host="rlxd")
    wound = fleet_service.wind_down_other_host()
    assert (wound.host, wound.stopped) == ("tmux", False)
    assert wound.kept is not None and "1 live pane" in wound.kept
    assert not tmux.server_killed and agent.pane_id not in tmux.killed


def test_with_the_setting_on_tmux_the_tmux_server_is_left_as_today(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _settings(monkeypatch, host="tmux")
    agent = _spawn_coder(project)
    tmux.die(agent.pane_id, 0)
    fleet_service.list_agents(project)
    assert not tmux.server_killed and tmux.sessions, "its own dead window lingers, as today"


def test_the_last_rlxd_agent_stopped_with_the_setting_on_tmux_stops_rlxd(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    _settings(monkeypatch, host="rlxd")
    agent = _spawn_coder(project)
    _settings(monkeypatch, host="tmux")
    result = runner.invoke(app, ["fleet", "stop", agent.label, "-P", project.id, "--force"])
    assert result.exit_code == 0, result.output
    assert fake_rlxd.stops == 1 and "rlxd stopped" in result.output
    assert not tmux.server_killed


@pytest.mark.parametrize(
    ("holder", "said"),
    [
        ("pty", "1 live PTY"),
        ("job", "1 enabled job"),
        ("client", "a connected app client"),
        ("service", "runs the service"),
        ("run", "1 run going"),
    ],
)
def test_anything_live_keeps_rlxd_running_with_its_reason(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    holder: str,
    said: str,
) -> None:
    _settings(monkeypatch, host="tmux")
    if holder == "pty":  # a PTY that is no agent's
        fake_rlxd.call("pty.spawn", {"argv": ["sh"], "cols": 80, "rows": 24, "label": "mine"})
    elif holder == "job":
        fake_rlxd.jobs.append({"job_id": "j1", "enabled": True, "paused": False})
        fake_rlxd.jobs.append({"job_id": "j2", "enabled": True, "paused": True})  # held by neither
        fake_rlxd.jobs.append({"job_id": "j3", "enabled": False, "paused": False})
    elif holder == "client":
        fake_rlxd.clients["app"] = 1
    elif holder == "service":
        fake_rlxd.service_wanted = True
    else:
        fake_rlxd.runs = 1
    wound = fleet_service.wind_down_other_host()
    assert (wound.host, wound.stopped) == ("rlxd", False) and fake_rlxd.stops == 0
    assert wound.kept is not None and said in wound.kept, wound.kept
    shown = runner.invoke(app, ["fleet", "ls", "-P", project.id])
    assert shown.exit_code == 0, shown.output
    assert said in shown.output, "fleet ls says why in one line"


def test_flipping_the_setting_with_the_other_host_empty_stops_it(
    both_hosts_here: None,
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    project: ProjectInfo,  # noqa: F811
    runner: CliRunner,
) -> None:
    result = runner.invoke(app, ["--json", "config", "set", "fleet.host", "tmux"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == '{"fleet.host":"tmux"}' or result.output.strip() == (
        '{"fleet.host": "tmux"}'
    ), "pin (b): stdout is the stored value alone"
    assert fake_rlxd.stops == 1


def test_an_empty_rlxd_not_running_is_left_alone(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _settings(monkeypatch, host="tmux")
    fake_rlxd.running = False
    assert fleet_service.wind_down_other_host() == fleet_service.WoundDown("rlxd")
    assert fake_rlxd.stops == 0 and fake_rlxd.serves == 0


# --- the CLI's refusals: pins (c) and (e) --------------------------------------------------


def test_pin_c_spawn_on_an_unusable_host_says_host_unavailable_naming_the_setting(
    both_hosts_here: None,
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    _settings(monkeypatch, host="rlxd")
    fake_rlxd.running = fake_rlxd.installed = False
    result = runner.invoke(
        app, ["--json", "fleet", "spawn", fleet_service.PLAIN_ROLE, "-P", project.id]
    )
    assert result.exit_code == 1, result.output
    said = json.loads(result.output)
    assert set(said) == {"error", "ref", "hint", "detail"}
    assert (said["error"], said["ref"]) == ("host_unavailable", "fleet.host")
    assert said["hint"].endswith("config set fleet.host tmux")
    assert said["detail"] == "rlxd is not installed beside rlx"
    assert tmux.spawned == []


def test_pin_e_restart_on_its_own_unusable_host_says_host_unavailable_naming_the_agent(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    _settings(monkeypatch, host="rlxd")
    agent = _spawn_coder(project)
    fleet_service.stop(project, agent.label, force=True)
    _settings(monkeypatch, host="tmux")
    fake_rlxd.running = fake_rlxd.installed = False
    result = runner.invoke(app, ["--json", "fleet", "restart", agent.label, "-P", project.id])
    assert result.exit_code == 1, result.output
    said = json.loads(result.output)
    assert set(said) == {"error", "ref", "hint", "detail"}
    assert (said["error"], said["ref"]) == ("host_unavailable", agent.label)
    assert said["hint"].endswith("then restart the agent")
    assert tmux.spawned == []


# --- attach, and native Windows ------------------------------------------------------------


def test_attach_by_label_reaches_each_agent_on_its_own_host(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from aisquare.services import upgrade_daemons

    binary = tmp_path / ("rlxd.exe" if sys.platform == "win32" else "rlxd")
    monkeypatch.setattr(upgrade_daemons, "installed_rlxd", lambda: binary)
    _settings(monkeypatch, host="rlxd")
    on_rlxd = _spawn_coder(project)
    _settings(monkeypatch, host="tmux")
    on_tmux = _spawn_coder(project)

    rlxd_attach = fleet_service.agent_attach(project, on_rlxd.label)
    assert rlxd_attach.argv == [str(binary), "attach", on_rlxd.pty_id]
    assert set(rlxd_attach.env) == {"RLX_HOME", "AISQUARE_HOME"}, "rlxd's socket is rlx's home's"
    tmux_attach = fleet_service.agent_attach(project, on_tmux.label)
    assert tmux_attach.env == {} and "attach" in " ".join(tmux_attach.argv)

    monkeypatch.setattr(upgrade_daemons, "installed_rlxd", lambda: None)
    with pytest.raises(fleet_service.HostUnavailable) as refused:
        fleet_service.agent_attach(project, on_rlxd.label)
    assert refused.value.ref == on_rlxd.label


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows' own default, unpatched")
def test_with_no_setting_native_windows_itself_runs_the_fleet_on_rlxd(
    real_fleet_default: None,
) -> None:
    assert not paths.config_path().exists()
    assert fleet_service.settings().host == "rlxd" == fleet_service.spawn_host()


def test_with_no_setting_the_fleet_runs_on_this_platforms_own_host(
    real_fleet_default: None,
) -> None:
    here = "rlxd" if sys.platform == "win32" else "tmux"
    assert fleet_service.settings().host == here


def test_native_windows_runs_the_whole_fleet_on_rlxd(
    native_windows_here: None,
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Q5 of #88: spawn, ls, tell, stop, restart and attach on native Windows, with no
    setting (its default is rlxd) and no tmux anywhere."""
    from aisquare.services import upgrade_daemons

    monkeypatch.setattr(upgrade_daemons, "installed_rlxd", lambda: tmp_path / "rlxd.exe")
    assert fleet_service.settings().host == "rlxd"
    agent = _spawn_coder(project)
    assert agent.host == "rlxd" and fake_rlxd.spawned
    [status] = fleet_service.list_agents(project)
    assert status.agent.host == "rlxd" and status.state not in ("lost", "unknown")
    _board_session(agent, "waiting")
    assert fleet_service.tell(project, agent.label, "hello").delivered
    assert fleet_service.agent_attach(project, agent.label).argv[1:] == ["attach", agent.pty_id]
    fleet_service.stop(project, agent.label, force=True)
    assert fake_rlxd.killed == [agent.pty_id]
    started = fleet_service.restart(project, agent.label).started
    assert started.host == "rlxd" and len(fake_rlxd.spawned) == 2


@pytest.mark.parametrize("held", [None, "tmux"], ids=["the default", "tmux, written by hand"])
def test_on_native_windows_the_fix_never_names_the_host_it_has_not(
    tmux: FakeTmux,  # noqa: F811
    native_windows_here: None,
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    held: str | None,
) -> None:
    """A ``tmux`` written into the file by hand is read as tmux, and refused at the spawn as
    any missing host is, with a fix that works there; ``config set`` takes no ``tmux``."""
    tmux.installed = fake_rlxd.installed = False
    if held is not None:
        paths.config_path().parent.mkdir(parents=True, exist_ok=True)
        paths.config_path().write_text(f'[fleet]\nhost = "{held}"\n', encoding="utf-8")
    assert fleet_service.settings().host == (held or "rlxd")
    with pytest.raises(fleet_service.HostUnavailable) as refused:
        _spawn_coder(project)
    assert refused.value.ref == "fleet.host"
    assert refused.value.hint == (
        "Install rlxd with rlx daemon install"
        if held is None
        else "Run rlx config set fleet.host rlxd: native Windows has no tmux"
    )
    assert tmux.spawned == [] and fake_rlxd.spawned == []


def test_a_setting_flip_leaves_a_running_agent_where_it_runs(
    both_hosts_here: None,
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    runner: CliRunner,
) -> None:
    """Acceptance 3 of #88, through the config as `config set` writes it: a flip moves,
    restarts and signals no running agent, and its host stays up for it."""
    assert runner.invoke(app, ["config", "set", "fleet.host", "rlxd"]).exit_code == 0
    agent = _spawn_coder(project)
    pty = fake_rlxd.ptys[str(agent.pty_id)]
    before = (pty["pid"], len(fake_rlxd.typed))

    flipped = runner.invoke(app, ["config", "set", "fleet.host", "tmux"])

    assert flipped.exit_code == 0, flipped.output
    assert fake_rlxd.stops == 0 and fake_rlxd.killed == []
    assert (pty["pid"], len(fake_rlxd.typed), pty["exited"]) == (*before, False)
    [status] = fleet_service.list_agents(project)
    assert (status.agent.id, status.agent.host) == (agent.id, "rlxd")
    assert tmux.spawned == []


def test_the_tuis_view_of_an_agent_on_rlxd_does_nothing_by_process() -> None:
    """By process, on the UI's thread, the view of an agent on rlxd does nothing: what a person
    types goes through the pane's own connection (tests/test_rlxd_pane.py, #89)."""
    asked: list[str] = []

    def call(method: str, params: dict[str, Any]) -> dict[str, Any]:
        asked.append(method)
        return {}

    view = rlxd_host.RlxdView(fleet_service.RLXD_SOCKET, call=call)
    view.send_keys("a" * 32, "Enter")
    view.send_literal("a" * 32, "/exit")
    view.paste("a" * 32, "hello")
    view.send_bytes("a" * 32, b"x")
    view.resize("a" * 32, 80, 24)
    assert view.resize_unless_owned("a" * 32, 80, 24, owner_pid=1) is None
    assert asked == []
    agent = FleetAgent.model_validate(
        {
            "id": "agt_v",
            "project_id": "prj_v",
            "label": "coder-1",
            "role": "coder",
            "binary": "claude",
            "tmux_socket": fleet_service.RLXD_SOCKET,
            "pane_id": "",
            "cwd": "/",
            "created_at": "2026-12-13T10:00:00Z",
            "host": "rlxd",
            "pty_id": "b" * 32,
        }
    )
    assert isinstance(fleet_service.view_server(agent, None), rlxd_host.RlxdView)


@pytest.mark.parametrize("own", ["rlxd", "tmux"])
@pytest.mark.parametrize("left", ["lost", "stopped", "paused"])
def test_a_lost_stopped_or_paused_agent_comes_back_on_its_own_host(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    own: str,
    left: str,
) -> None:
    """Acceptance 4 of #88: under a flipped setting, a restart (a resume for a paused one)
    starts the agent on its own host and nothing on the other."""
    other = "tmux" if own == "rlxd" else "rlxd"
    _settings(monkeypatch, host=own)
    agent = _spawn_coder(project)
    if left == "lost":  # its window gone under it, its row still live
        if own == "rlxd":
            del fake_rlxd.ptys[str(agent.pty_id)]
        else:
            tmux.vanish(agent.pane_id)
    elif left == "stopped":
        fleet_service.stop(project, agent.label, force=True)
    else:
        fleet_service.pause_agent(project, agent.label, force=True)
    _settings(monkeypatch, host=other)
    before = (len(tmux.spawned), len(fake_rlxd.spawned))

    started = fleet_service.restart(
        project, agent.label, verb="resume" if left == "paused" else "restart"
    ).started

    assert started.host == own and started.label == agent.label
    grew = (len(tmux.spawned) - before[0], len(fake_rlxd.spawned) - before[1])
    assert grew == ((0, 1) if own == "rlxd" else (1, 0)), "on its own host, nothing on the other"


def test_with_no_tmux_anywhere_a_spawn_on_rlxd_runs(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Handoff 1.8's Accept: with tmux absent and ``fleet.host`` rlxd, a spawn runs, and the
    listing has the agent live on rlxd."""
    _settings(monkeypatch, host="rlxd")
    tmux.installed = False
    agent = _spawn_coder(project)
    [status] = fleet_service.list_agents(project)
    assert (status.agent.id, status.agent.host) == (agent.id, "rlxd")
    assert status.state not in ("lost", "unknown", "exited")
