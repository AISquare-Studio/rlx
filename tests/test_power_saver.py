"""PS1: power saver keeps rlx's agents to a CPU and memory budget while the person needs the
machine (``services.power_saver``).

The owner, on a call or sharing a screen, found the browser stalling while a dozen agents ran
test suites. Power saver measures rlx's own share of the machine with one ``ps`` a tick (every
agent's pane tree, the tmux server and rlx's own processes) and, while it is on, takes four
steps: background priority for every agent process, a hold on spawns and gated runs while rlx
is over a limit, a note to each running manager, and, with memory over for two minutes, a pause
of the largest idle agent, one a tick, never a manager. Turned off it undoes exactly what it did.

Every reading and every act here is injected (``power_saver.Seams``): a fixed ``ps`` table, a
recorded priority, a recorded board. The one real process whose priority a test changes is a
``sleep`` the test starts itself, on macOS, and ends.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import file_events, load, locking, paths, process_table
from aisquare.core.config import PowerSaverSettings, load_config
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import power_saver as ps
from aisquare.services import settings as settings_service
from tests import test_fleet_auto_admission as admission
from tests import test_fleet_gate_cpu as gate_suite
from tests import test_fleet_service as fleet_suite
from tests.rendered import plain
from tests.test_fleet_service import FakeTmux, _coder

tmux = fleet_suite.tmux
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project
machine = admission.machine
ran = gate_suite.ran

T0 = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
#: Ten CPUs and 10,000,000 KiB: every share below is a round sum over ten.
TEN = ps.Machine(cpus=10, total_kb=10_000_000)

#: One ``ps -A -o pid=,ppid=,pcpu=,rss=,etime=,state=,comm=`` at :data:`T0`: a tmux server
#: (100) with three panes, coder-1 (200, its MCP server 201: 2.3 GB), coder-2 (210, 211: 1.0 GB)
#: and the manager (300, 301: 3.5 GB, the largest); rlx's own window (400); and a browser (999)
#: that is never rlx's. No agent runs a shell of its tools: nothing of its own runs. Read later,
#: every ``etime`` is that much older (:func:`_aged`).
PS = """\
    1     0   0.0     1000 10-00:00:00 S /sbin/launchd
  100     1   2.0     2000    01:00:00 S tmux
  200   100  10.0   300000       01:00 S claude
  201   200 100.0  2000000       01:00 S node
  210   100   5.0   200000       01:00 S claude
  211   210  40.0   800000       01:00 S node
  300   100   3.0   500000       01:00 S claude
  301   300  20.0  3000000       01:00 S node
  400     1   5.0   400000       01:00 S python3
  999     1 300.0  5000000       01:00 S browser
"""
AGENT_PIDS = [200, 201, 210, 211, 300, 301]


RULE = "─" * 80
IDLE_SCREEN = [
    "⏺ Done.",
    "",
    RULE,
    "\u276f ",  # Claude Code's prompt mark
    RULE,
    "  ⏵⏵ auto mode on (shift+tab to cycle) · ← for agents",
]
"""Claude Code idle at its empty prompt, nothing of its own in the background."""
SHELL_SCREEN = [
    *IDLE_SCREEN[:-1],
    "  ⏵⏵ auto mode on (shift+tab to cycle) · 1 shell · ← for agents",
]
"""The same, with a ``run_in_background`` Bash still running: its footer's pill."""


def _seconds(etime: str) -> int:
    """A line's ``etime`` as seconds; negative (``-00:55``) for a process started after T0."""
    if etime.startswith("-"):
        return -(process_table.parse_etime(etime[1:]) or 0)
    return process_table.parse_etime(etime) or 0


def _etime(seconds: int) -> str:
    days, rest = divmod(seconds, 86_400)
    hours, rest = divmod(rest, 3_600)
    minutes, left = divmod(rest, 60)
    clock = f"{hours:02d}:{minutes:02d}:{left:02d}"
    return f"{days}-{clock}" if days else clock


def _aged(text: str, by: timedelta) -> str:
    """``text``, a ``ps`` as at T0, read ``by`` later: every ``etime`` that much older, as a
    real machine's are, so each process's start (``power_saver.starts``) stays where it was."""
    lines = []
    for line in text.splitlines():
        pid, ppid, cpu, rss, etime, *command = line.split(None, 5)
        age = _etime(_seconds(etime) + int(by.total_seconds()))
        lines.append(f"{pid:>5} {ppid:>5} {cpu:>5} {rss:>8} {age:>12} {''.join(command)}".rstrip())
    return "\n".join(lines) + "\n"


def _row(label: str, *, role: str = "coder", project_id: str = "prj_a") -> FleetAgent:
    return FleetAgent(
        id=f"agt_{label}",
        project_id=project_id,
        label=label,
        role=role,
        pane_id="%1",
        cwd=Path("/work"),
        created_at=T0,
    )


def _on(**limits: int) -> PowerSaverSettings:
    return PowerSaverSettings.model_validate({"enabled": True, **limits})


OFF = PowerSaverSettings()


class Recorded:
    """Priority, recorded: each call's pids; every pid goes through."""

    def __init__(self) -> None:
        self.lowered: list[list[int]] = []
        self.restored: list[list[int]] = []

    def lower_priority(self, pids: Sequence[int]) -> frozenset[int]:
        self.lowered.append(list(pids))
        return frozenset(pids)

    def restore_priority(self, pids: Sequence[int]) -> frozenset[int]:
        self.restored.append(list(pids))
        return frozenset(pids)


class Fleet:
    """A fleet in memory: rows, their panes' pids, one ``ps`` text, and what each step did."""

    def __init__(self, tmp_path: Path) -> None:
        self.rows = [_row("coder-1"), _row("coder-2"), _row("manager", role="manager")]
        self.roots = {"agt_coder-1": 200, "agt_coder-2": 210, "agt_manager": 300}
        self.ps: str | None = PS
        self.now = T0
        self.pressure = "normal"
        self.idle = {"coder-1", "coder-2", "manager"}
        self.priority = Recorded()
        self.notes: list[tuple[str, str]] = []
        self.paused: list[str] = []
        self.resumed: list[str] = []
        self.resume_fails = False
        self.projects_paused: set[str] = set()
        """Labels whose project the owner paused since, as ``fleet.is_paused`` reads it."""
        self.holds_released = 0
        self.screens: dict[str, list[str] | None] = {}
        self.sessions: dict[int, int] = {}
        """Each process's session id, as ``getsid`` answers it; none listed, none read."""
        self.state_file = tmp_path / "power-saver.json"
        self.lock = tmp_path / "power-saver.lock"
        self.store_takes = timedelta(0)
        """How long the store's read takes on the fleet's clock, before each ``ps``."""

    def _rows(self) -> list[FleetAgent]:
        self.now += self.store_takes
        return [row for row in self.rows if row.label not in self.paused]

    def seams(self, platform: str = "linux") -> ps.Seams:
        return ps.Seams(
            rows=self._rows,
            roots=lambda rows: {r.id: self.roots[r.id] for r in rows if r.id in self.roots},
            read_ps=lambda: None if self.ps is None else _aged(self.ps, self.now - T0),
            machine=lambda: (TEN, self.pressure),  # type: ignore[arg-type,return-value]
            own=lambda: [400],
            priority=self.priority,
            note=lambda row, text: self.notes.append((row.label, text)),
            idle=lambda row: row.label in self.idle,
            pause=lambda row: self.paused.append(row.label),
            resume=self._resume,
            release_holds=self._release_holds,
            screen=lambda row: self.screens.get(row.label, IDLE_SCREEN),
            clock=lambda: self.now,
            platform=platform,
            session_of=self.sessions.get,
        )

    def _resume(self, paused: ps.Paused) -> bool:
        if paused.label in self.projects_paused:
            raise ps.StaysPaused(f"{paused.label} stays paused with its project")
        if self.resume_fails:
            raise fleet_service.FleetError(f"{paused.label} would not start")
        self.resumed.append(paused.label)
        self.paused.remove(paused.label)
        return True

    def _release_holds(self) -> int:
        self.holds_released += 1
        return 1

    def tick(self, settings: PowerSaverSettings, *, after: timedelta | None = None) -> ps.Report:
        if after is not None:
            self.now = T0 + after
        return ps.tick_power_saver(
            self.seams(), settings=settings, state_file=self.state_file, lock_file=self.lock
        )

    def state(self) -> ps.State:
        return ps.read_state(self.state_file)


@pytest.fixture
def fleet(tmp_path: Path) -> Fleet:
    return Fleet(tmp_path)


# --- the settings: on a step, inside the range, and said when moved --------------------------


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ({}, (False, 25, 35)),
        ({"cpu_percent": 95, "memory_percent": 3}, (False, 80, 20)),
        ({"cpu_percent": 5, "memory_percent": 99}, (False, 10, 80)),
        ({"cpu_percent": 27, "memory_percent": 33}, (False, 25, 35)),
        ({"cpu_percent": "40", "memory_percent": 52.5}, (False, 40, 50)),
        ({"enabled": True, "cpu_percent": 30}, (True, 30, 35)),
    ],
)
def test_a_limit_is_kept_on_its_range_and_step(
    given: dict[str, Any], kept: tuple[Any, ...]
) -> None:
    settings = PowerSaverSettings.model_validate(given)
    assert (settings.enabled, settings.cpu_percent, settings.memory_percent) == kept


def test_a_clamp_is_said_never_silent() -> None:
    settings = PowerSaverSettings.model_validate({"cpu_percent": 95, "memory_percent": 35})
    assert settings.clamp_lines() == [
        "cpu_percent was 95: it is 10 to 80 in steps of 5, so 80 is used"
    ]
    assert PowerSaverSettings().clamp_lines() == [], "control: nothing moved, nothing said"


@pytest.mark.parametrize("value", [True, "lots", None, float("nan")])
def test_a_limit_that_is_no_percentage_is_refused(value: object) -> None:
    with pytest.raises(ValidationError):
        PowerSaverSettings.model_validate({"cpu_percent": value})


def test_config_set_moves_a_limit_onto_its_range_and_says_so() -> None:
    result = CliRunner().invoke(app, ["config", "set", "power_saver.cpu_percent", "95"])
    assert result.exit_code == 0, result.output
    assert load_config().power_saver.cpu_percent == 80
    assert "note: cpu_percent is 10 to 80 in steps of 5: 95 was moved to 80" in result.stderr
    again = CliRunner().invoke(app, ["config", "set", "power_saver.cpu_percent", "45"])
    assert "moved" not in again.stderr, "control: a value on a step is not said"


def test_a_hand_edited_file_out_of_range_reads_clamped_and_status_says_so() -> None:
    config = paths.config_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("config_version = 3\n[power_saver]\ncpu_percent = 3\n", encoding="utf-8")
    assert load_config().power_saver.cpu_percent == 10
    status = CliRunner().invoke(app, ["power-saver", "status"])
    assert "note: cpu_percent was 3: it is 10 to 80 in steps of 5, so 10 is used" in status.stdout


# --- the share: one ps, every tree once --------------------------------------------------------


def test_the_share_sums_every_agent_tree_the_tmux_server_and_rlx_over_the_machine() -> None:
    table = process_table.parse(PS)
    usage = ps.share_of_rlx(table, [200, 210, 300], [400], TEN, pressure="normal", singles=[100])
    # CPU: 2 + 10 + 100 + 5 + 40 + 3 + 20 + 5 = 185 over 10 CPUs x 100. The browser's 300 never.
    # Memory: 7,202,000 KiB over 10,000,000.
    assert usage == ps.Usage(18.5, 72.0, "normal", agents=3, processes=8)


def test_a_process_in_two_trees_is_counted_once_and_a_gone_root_not_at_all() -> None:
    table = process_table.parse(PS)
    once = ps.share_of_rlx(table, [200], [200, 201], TEN)
    assert (once.cpu_percent, once.memory_percent, once.processes) == (11.0, 23.0, 2)
    gone = ps.share_of_rlx(table, [200, 777], [], TEN)
    assert gone.agents == 1, "a pane whose process is gone is no agent of the table"


def test_a_machine_that_could_not_be_read_reads_no_share() -> None:
    table = process_table.parse(PS)
    usage = ps.share_of_rlx(table, [200], [], ps.Machine(None, None))
    assert (usage.cpu_percent, usage.memory_percent) == (None, None)
    assert ps.judge(usage, _on(cpu_percent=10)).over is False, "unread is over nothing"


# --- over and under ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cpu", "memory", "pressure", "platform", "over"),
    [
        (25.0, 35.0, "normal", "darwin", (False, False, False)),  # at a limit is not over it
        (25.1, 10.0, "normal", "darwin", (True, False, False)),
        (10.0, 35.1, "normal", "linux", (False, True, False)),
        (10.0, 10.0, "warn", "darwin", (False, False, True)),
        (10.0, 10.0, "critical", "darwin", (False, False, True)),
        (10.0, 10.0, "warn", "linux", (False, False, False)),  # macOS's pressure only
        (90.0, 90.0, "warn", "darwin", (True, True, True)),
    ],
)
def test_over_and_under_each_limit_and_macos_memory_pressure(
    cpu: float, memory: float, pressure: str, platform: str, over: tuple[bool, bool, bool]
) -> None:
    usage = ps.Usage(cpu, memory, pressure)  # type: ignore[arg-type]
    verdict = ps.judge(usage, _on(cpu_percent=25, memory_percent=35), platform)
    assert (verdict.cpu, verdict.memory, verdict.pressure) == over
    assert verdict.over is any(over)
    assert verdict.memory_over is (over[1] or over[2])


# --- step 1: background priority -------------------------------------------------------------


def test_every_agent_process_is_lowered_once_new_ones_as_seen_and_all_restored_on_off(
    fleet: Fleet,
) -> None:
    fleet.tick(_on())
    assert fleet.priority.lowered == [AGENT_PIDS], "every agent tree, never rlx, tmux or else"
    fleet.tick(_on(), after=timedelta(seconds=5))
    assert fleet.priority.lowered == [AGENT_PIDS], "nothing new, nothing called"

    assert fleet.ps is not None
    fleet.ps += "  212   211  30.0   100000       00:05\n"  # coder-2 started a test run
    fleet.tick(_on(), after=timedelta(seconds=10))
    assert fleet.priority.lowered == [AGENT_PIDS, [212]], "the new process alone"
    assert set(fleet.state().lowered) == {*AGENT_PIDS, 212}

    fleet.tick(OFF, after=timedelta(seconds=15))
    assert fleet.priority.restored == [sorted([*AGENT_PIDS, 212])]
    assert all(pid not in (100, 400, 999, 1) for call in fleet.priority.lowered for pid in call)
    assert fleet.state().on is False and not fleet.state().lowered


def test_an_ended_process_is_forgotten_and_one_started_under_a_lowered_one_is_restored_too(
    fleet: Fleet,
) -> None:
    fleet.tick(_on())
    assert fleet.ps is not None
    fleet.ps = fleet.ps.replace("  211   210  40.0   800000       01:00 S node\n", "")
    fleet.tick(_on(), after=timedelta(seconds=5))
    assert 211 not in fleet.state().lowered, "ended: forgotten, never restored as someone else"
    # One more under coder-1 that no tick saw lowered: it took its parent's priority.
    fleet.ps += "  205   201  10.0    10000       00:01\n"
    fleet.tick(OFF, after=timedelta(seconds=6))
    assert fleet.priority.restored == [[200, 201, 205, 210, 300, 301]]


def test_with_ps_unread_at_turn_off_no_pid_is_touched_and_a_later_off_tick_puts_them_back(
    fleet: Fleet,
) -> None:
    """Unread, the pids it lowered are never restored as they are (one may be another
    process's since, which a restore would take out of the background it chose): kept, said,
    and put back by the first off tick ``RETRY_EVERY`` later that reads ``ps``."""
    fleet.tick(_on())
    read, fleet.ps = fleet.ps, None
    report = fleet.tick(OFF, after=timedelta(seconds=5))
    assert fleet.priority.restored == []
    assert set(report.state.lowered) == set(AGENT_PIDS) and report.state.left_to_undo
    said = report.said()
    assert "not done: ps could not be read" in said
    assert "6 process(es) still at background priority" in said

    fleet.ps = read
    waiting = fleet.tick(OFF, after=timedelta(seconds=35))
    assert waiting.skipped is not None and waiting.skipped.startswith("off; 6 process(es)")
    assert fleet.priority.restored == [], "tried again once a minute, not every tick"
    fleet.tick(OFF, after=timedelta(seconds=5) + ps.RETRY_EVERY)
    assert fleet.priority.restored == [AGENT_PIDS]
    assert not fleet.state().left_to_undo
    assert fleet.tick(OFF, after=timedelta(minutes=3)).skipped == "off", "nothing left"
    told = [text for _, text in fleet.notes if text.startswith("Power saver is off")]
    unread = ps.note_off(0, len(AGENT_PIDS), "linux")
    assert told == [unread], "told once, as it turned off"
    assert "normal priority back once rlx can read ps" in unread, "no claim it is back"


def test_a_lowered_process_that_detached_or_whose_tmux_did_not_answer_is_put_back_on_off(
    fleet: Fleet,
) -> None:
    """A pid it lowered is forgotten only once ``ps`` no longer lists it, never because it left
    an agent's tree: one that detached (``setsid``, a double fork: launchd's now), and a whole
    tree whose tmux server did not answer at the off tick, are put back all the same."""
    assert fleet.ps is not None
    fleet.ps += "  202   201   1.0    10000       00:30\n"  # coder-1's child
    fleet.tick(_on())
    assert 202 in fleet.state().lowered
    fleet.ps = fleet.ps.replace("  202   201", "  202     1")  # it detached
    fleet.tick(_on(), after=timedelta(seconds=5))
    assert 202 in fleet.state().lowered, "detached, still the process it lowered"
    del fleet.roots["agt_coder-2"]  # coder-2's tmux did not answer at the off tick
    fleet.tick(OFF, after=timedelta(seconds=10))
    assert fleet.priority.restored == [sorted([*AGENT_PIDS, 202])]
    assert not fleet.state().left_to_undo


def test_a_pid_reused_since_is_another_process_and_never_touched(fleet: Fleet) -> None:
    """Each pid is kept with its start: one ``ps`` lists with another start is another
    process (here one of the person's, in coder-2's claude's pid), which turning off never
    restores, and which is forgotten as the one it lowered."""
    fleet.tick(_on())
    assert fleet.ps is not None
    # coder-2's claude ended; 55 s after T0 a process of the person's took its pid.
    fleet.ps = fleet.ps.replace(
        "  211   210  40.0   800000       01:00 S node\n",
        "  211     1   9.0   100000      -00:55\n",
    )
    report = fleet.tick(OFF, after=timedelta(minutes=1))
    assert fleet.priority.restored == [[200, 201, 210, 300, 301]]
    assert 211 not in report.state.lowered and not report.state.left_to_undo


def test_macos_priority_is_what_taskpolicy_b_calls_and_0_puts_it_back() -> None:
    calls: list[tuple[int, int, int]] = []

    def call(which: int, who: int, prio: int) -> None:
        if who == 77:
            raise ProcessLookupError(who)  # ended meanwhile
        calls.append((which, who, prio))

    darwin = ps.DarwinPriority(call=call)
    assert darwin.lower_priority([5, 77, 6]) == frozenset([5, 6])
    assert darwin.restore_priority([5]) == frozenset([5])
    assert calls == [(4, 5, 0x1000), (4, 6, 0x1000), (4, 5, 0)]


def test_linux_priority_is_nice_19_and_idle_io_and_a_nice_only_root_can_raise_is_said() -> None:
    calls: list[tuple[int, int, int]] = []
    ran_: list[list[str]] = []

    def call(which: int, who: int, prio: int) -> None:
        if prio == 0 and who == 6:
            raise PermissionError(who)  # RLIMIT_NICE: an unprivileged user may not raise it
        calls.append((which, who, prio))

    def run(argv: Sequence[str]) -> int:
        ran_.append(list(argv))
        return 0

    linux = ps.LinuxPriority(call=call, run=run, ionice="io", threads=lambda pid: [pid])
    assert linux.lower_priority([5, 6]) == frozenset([5, 6])
    assert linux.restore_priority([5, 6]) == frozenset([5])
    prio = getattr(os, "PRIO_PROCESS", 0)
    assert calls == [(prio, 5, 19), (prio, 6, 19), (prio, 5, 0)]
    assert ran_ == [["io", "-c", "3", "-p", "5", "6"], ["io", "-c", "0", "-p", "5", "6"]]


def test_linux_sets_every_thread_of_each_process_and_ionice_names_each_thread() -> None:
    """On Linux a nice value and an I/O class are each thread's: ``setpriority`` on the pid
    sets its first thread alone, so every one under ``/proc/<pid>/task`` is set. A thread that
    ended meanwhile costs nothing; the process's own thread failing is the process's failure."""
    calls: list[tuple[int, int]] = []
    ran_: list[list[str]] = []
    tasks = {5: [5, 51, 52], 6: [6]}

    def call(which: int, who: int, prio: int) -> None:
        if who == 52:
            raise ProcessLookupError(who)  # ended between the listing and the call
        calls.append((who, prio))

    def run(argv: Sequence[str]) -> int:
        ran_.append(list(argv))
        return 0

    linux = ps.LinuxPriority(call=call, run=run, ionice="io", threads=tasks.__getitem__)
    assert linux.lower_priority([5, 6]) == frozenset([5, 6])
    assert calls == [(5, 19), (51, 19), (6, 19)]
    assert ran_ == [["io", "-c", "3", "-p", "5", "51", "52", "6"]]
    assert linux.restore_priority([5]) == frozenset([5])
    assert calls[3:] == [(5, 0), (51, 0)]


def test_a_process_with_no_task_folder_is_its_one_thread(tmp_path: Path) -> None:
    assert ps._threads(10**9) == [10**9], "no such /proc folder: the pid alone"


class RestoresNothing(Recorded):
    """As :class:`ps.LinuxPriority` restores for an unprivileged user (``EPERM``: only root
    lowers a nice value): every pid tried, none put back."""

    def restore_priority(self, pids: Sequence[int]) -> frozenset[int]:
        super().restore_priority(pids)
        return frozenset()


def _inline(run: Callable[[], None]) -> None:
    """The service part's tick run on the caller's thread: its health at once."""
    run()


def test_a_process_kept_low_at_turn_off_is_kept_said_and_tried_again_until_it_ends(
    fleet: Fleet,
) -> None:
    """Turning off says what it could not put back, and goes on saying it: the Now line, the
    service's health and every later off tick, which tries again, until each process ends. The
    managers' note claims no normal priority then, and says what keeps a lower one."""
    from aisquare.services import service_host

    fleet.priority = RestoresNothing()
    fleet.tick(_on())
    report = fleet.tick(OFF, after=timedelta(seconds=5))
    state = fleet.state()
    assert set(state.kept_low) == set(AGENT_PIDS)
    told = {text for _, text in fleet.notes if text.startswith("Power saver is off")}
    assert told == {ps.note_off(len(AGENT_PIDS), 0, "linux")}
    assert "normal priority" not in next(iter(told)) and "keep nice 19" in next(iter(told))
    assert state.left_to_undo and not state.undo_failed
    kept = ps.kept_low_said(len(AGENT_PIDS))
    assert report.said().count(kept) == 1, "the Now line says it, once"
    health = service_host.PowerSaverPart(tick=lambda: report, start=_inline).tick_part()
    assert health.state == "off" and kept in (health.detail or ""), "said, not an error"

    tried = len(fleet.priority.restored)
    waiting = fleet.tick(OFF, after=timedelta(seconds=30))
    assert waiting.skipped == f"off; {kept}; {ps.retry_said()}", "never a bare off"
    later = fleet.tick(OFF, after=timedelta(minutes=3))
    assert later.skipped is None and len(fleet.priority.restored) > tried, "tried again"
    assert set(fleet.state().kept_low) == set(AGENT_PIDS)

    fleet.ps = PS.replace("  211   210  40.0   800000       01:00 S node\n", "")
    fleet.tick(OFF, after=timedelta(minutes=5))
    assert set(fleet.state().kept_low) == set(AGENT_PIDS) - {211}, "one ended: forgotten"
    fleet.ps = "".join(
        line + "\n" for line in PS.splitlines() if int(line.split()[0]) not in AGENT_PIDS
    )
    fleet.tick(OFF, after=timedelta(minutes=7))
    assert fleet.state().kept_low == {} and not fleet.state().left_to_undo
    assert fleet.tick(OFF, after=timedelta(minutes=9)).skipped == "off", "all ended: off"


def test_status_measured_here_says_kept_low_only_of_what_ps_still_lists(fleet: Fleet) -> None:
    """PS1 review, NIT B: Linux kept coder-2's two processes at nice 19 at an off from the
    command line alone, and no rlx is left to tick. Status, measured here once the off tick's
    reading is stale, says "Kept low" only of what its ``ps`` still lists as those processes:
    not one that ended, nor another process given an ended one's pid. With none left it says
    plain off. The file is left as it is: forgetting them is a tick's."""
    from aisquare.cli import power_saver as cli_power_saver

    fleet.priority = RestoresNothing()
    fleet.tick(_on())
    fleet.tick(OFF, after=timedelta(seconds=5))
    assert set(fleet.state().kept_low) == set(AGENT_PIDS)

    def status(after: timedelta) -> tuple[ps.Now, list[str]]:
        fleet.now = T0 + after
        found = ps.now_reading(
            fleet.seams(), settings=OFF, state_file=fleet.state_file, at=fleet.now
        )
        return found, cli_power_saver._status_lines(found, None)

    found, lines = status(timedelta(minutes=2))
    assert found.measured and set(found.state.kept_low) == set(AGENT_PIDS), "control: all run"
    assert lines[0] == "Power saver is off, with some of it not yet undone."

    assert fleet.ps is not None
    fleet.ps = fleet.ps.replace("  211   210  40.0   800000       01:00 S node\n", "").replace(
        "  210   100   5.0   200000       01:00 S claude\n",
        "  210     1   0.0     1000      -02:30 S other\n",  # its pid given to another since
    )
    found, lines = status(timedelta(minutes=3))
    assert set(found.state.kept_low) == set(AGENT_PIDS) - {210, 211}
    assert f"  Kept low:      {ps.kept_low_said(4)}" in lines

    fleet.ps = "".join(
        line + "\n" for line in PS.splitlines() if int(line.split()[0]) not in AGENT_PIDS
    )
    found, lines = status(timedelta(minutes=4))
    assert found.state.kept_low == {} and not found.state.left_to_undo
    assert lines[0].startswith("Power saver is off. ")
    assert not [line for line in lines if "Kept low" in line or "Retried" in line]
    assert set(fleet.state().kept_low) == set(AGENT_PIDS), "the file is the next tick's"


def test_what_an_agent_detached_at_once_is_put_back_at_off_by_its_session(fleet: Fleet) -> None:
    """A tool's ``cmd &`` whose shell exits at once: the process took coder-1's background
    priority, and launchd had it before any tick saw it in a tree. It is still in coder-1's
    pane's session, so off puts it back. Not one that left the session (``setsid``), nor one
    in it from before power saver turned on, which never took the lower priority."""
    fleet.sessions = {200: 200, 201: 200, 210: 210, 211: 210, 300: 300, 301: 300}
    fleet.tick(_on())
    assert set(fleet.state().sessions) == {200, 210, 300}, "each lowered root leads its own"
    assert fleet.ps is not None
    fleet.ps += (
        "  777     1   0.0     1000      -01:00 S sleep\n"  # coder-1's, detached at once
        "  778     1   0.0     1000      -01:00 S sleep\n"  # left the session: setsid
        "  779     1   0.0     1000       05:00 S sleep\n"  # in it from before power saver
    )
    fleet.sessions |= {777: 200, 778: 778, 779: 200}
    fleet.tick(OFF, after=timedelta(minutes=3))
    restored = {pid for call in fleet.priority.restored for pid in call}
    assert set(AGENT_PIDS) | {777} <= restored
    assert not restored & {778, 779}
    assert fleet.state().sessions == {} and not fleet.state().left_to_undo


def test_a_session_whose_leader_pid_is_another_process_now_is_not_the_agents(
    fleet: Fleet,
) -> None:
    """coder-1's pane ended and its pid is another process's since: a process of that other
    session is never touched, however its session id reads."""
    fleet.sessions = {200: 200, 201: 200}
    fleet.tick(_on())
    assert fleet.ps is not None
    fleet.ps = fleet.ps.replace(
        "  200   100  10.0   300000       01:00 S claude\n",
        "  200     1   1.0     1000      -02:00 S other\n"
        "  777   200   0.0     1000      -02:30 S sleep\n",
    )
    fleet.sessions |= {777: 200}
    fleet.tick(OFF, after=timedelta(minutes=3))
    restored = {pid for call in fleet.priority.restored for pid in call}
    assert 201 in restored, "control: coder-1's own child, still the one lowered, goes back"
    assert not restored & {200, 777}


def test_while_on_a_pane_given_an_ended_panes_pid_is_followed_by_its_own_session(
    fleet: Fleet,
) -> None:
    """PS1 review, NIT A (``_agent_sessions``' check while on): coder-1's pane ends, and the
    pid that led its session is given to a new agent pane, which leads a session of its own
    (a pid is given again once no session holds it). The session kept while on is the new
    pane's, by its leader's own start, so what it starts and detaches at once is put back at
    off. Kept with the ended pane's start, it was nobody's session at off, and that process
    stayed at background priority."""
    fleet.sessions = {200: 200, 201: 200}
    fleet.tick(_on())
    first = fleet.state().sessions[200]
    assert fleet.ps is not None
    fleet.ps = fleet.ps.replace(
        "  200   100  10.0   300000       01:00 S claude\n"
        "  201   200 100.0  2000000       01:00 S node\n",
        "  200   100   1.0     1000      -02:00 S claude\n",  # the new pane, 2 min after T0
    )
    fleet.tick(_on(), after=timedelta(minutes=3))
    assert fleet.state().sessions[200] - first == timedelta(minutes=3), "the new leader's start"
    fleet.ps += "  777     1   0.0     1000      -04:00 S sleep\n"  # the new pane's, detached
    fleet.sessions |= {777: 200}
    fleet.tick(OFF, after=timedelta(minutes=5))
    restored = {pid for call in fleet.priority.restored for pid in call}
    assert 777 in restored
    assert fleet.state().sessions == {} and not fleet.state().left_to_undo


def test_the_captains_tree_is_never_lowered_nor_its_session_kept(fleet: Fleet) -> None:
    """The owner's own chat stays at normal priority while every other agent's tree, the
    managers' included, is lowered (``never_lowered``, by its row as the pause knows it)."""
    from aisquare.core.workspace import project_id_for
    from aisquare.services.captain import brain

    home = project_id_for(paths.aisquare_home().resolve())
    captain = _row("captain-1", project_id=home).model_copy(update={"cwd": brain.brain_dir()})
    fleet.rows.append(captain)
    fleet.roots[captain.id] = 500
    assert fleet.ps is not None
    fleet.ps += (
        "  500   100   1.0   400000       01:00 S claude\n"
        "  501   500   0.0   100000       01:00 S node\n"
    )
    fleet.sessions = {200: 200, 210: 210, 300: 300, 500: 500}
    fleet.tick(_on())
    lowered = {pid for call in fleet.priority.lowered for pid in call}
    assert set(AGENT_PIDS) <= lowered, "control: every other agent's tree, the manager's too"
    assert not lowered & {500, 501}
    assert set(fleet.state().sessions) == {200, 210, 300}
    assert ps.never_lowered(captain) and not ps.never_lowered(_row("coder-1", project_id=home))


class EndsDuringRestore(Recorded):
    """A restore during which ``pid`` ends: its call fails (``ESRCH``, as ``_each`` drops it),
    and the next ``ps`` no longer lists it. Every other pid goes through."""

    def __init__(self, fleet: Fleet, pid: int) -> None:
        super().__init__()
        self.fleet, self.pid = fleet, pid

    def restore_priority(self, pids: Sequence[int]) -> frozenset[int]:
        super().restore_priority(pids)
        assert self.fleet.ps is not None
        self.fleet.ps = "".join(
            line + "\n" for line in self.fleet.ps.splitlines() if int(line.split()[0]) != self.pid
        )
        return frozenset(pids) - {self.pid}


def test_a_process_that_ends_during_the_restore_is_not_kept_low(fleet: Fleet) -> None:
    """macOS's restore drops a pid that ended under it (ESRCH) as not restored: the second ps no
    longer lists it, so it is done, not "kept low ... not this user's to change"."""
    fleet.tick(_on())
    fleet.priority = EndsDuringRestore(fleet, 211)
    report = fleet.tick(OFF, after=timedelta(seconds=5))
    assert fleet.priority.restored[0] == AGENT_PIDS, "211 was tried with the rest"
    assert fleet.state().kept_low == {} and not fleet.state().left_to_undo
    assert "keep" not in report.said() and ps.note_off(0, 0) == ps.NOTE_OFF


class SlowRestoresNothing(RestoresNothing):
    """A restore that takes ``took`` on the fleet's clock (Linux's ionice and a setpriority per
    thread, on a loaded machine) and puts nothing back (``EPERM``)."""

    def __init__(self, fleet: Fleet, took: timedelta) -> None:
        super().__init__()
        self.fleet, self.took = fleet, took

    def restore_priority(self, pids: Sequence[int]) -> frozenset[int]:
        self.fleet.now += self.took
        return super().restore_priority(pids)


def test_each_ps_read_is_stamped_with_the_clock_right_after_it(fleet: Fleet) -> None:
    """The store's read before ps, and a slow restore before the second ps, each take 10 s, past
    START_SLACK. Stamped with the tick's own clock read, every start would move by that much and
    read as another process: kept-low pids forgotten at the next try, lowered ones lost."""
    true = ps.starts(process_table.parse(PS), T0)
    fleet.store_takes = timedelta(seconds=10)
    fleet.tick(_on())
    assert fleet.state().lowered == {pid: true[pid] for pid in AGENT_PIDS}, "while on"
    fleet.priority = SlowRestoresNothing(fleet, timedelta(seconds=10))
    fleet.tick(OFF, after=timedelta(minutes=1))
    assert fleet.state().kept_low == {pid: true[pid] for pid in AGENT_PIDS}, "at off"
    tried = len(fleet.priority.restored)
    fleet.tick(OFF, after=timedelta(minutes=3))
    assert len(fleet.priority.restored) > tried, "the same processes, tried again"
    assert fleet.state().kept_low == {pid: true[pid] for pid in AGENT_PIDS}


def test_what_was_kept_low_is_said_for_its_platform() -> None:
    assert ps.kept_low_said(6, "linux") == (
        "6 process(es) keep nice 19 until they end (only root can undo it)"
    )
    assert "keep background priority until they end" in ps.kept_low_said(2, "darwin")
    assert ps.note_off(0, 2, "darwin") == (
        "Power saver is off: carry on. Spawns and test runs are no longer held for it; "
        "2 process(es) get normal priority back once rlx can read ps."
    )


def test_linux_says_its_lasting_nice_19_before_on_and_windows_takes_no_tick() -> None:
    """Said before on, so it says the lowering outlasts off: the section's one line, and the
    CLI's note, which has no width to keep to, with why as well."""
    short, whole = ps.before_on_said("linux"), ps.before_on_said("linux", why=True)
    assert (short, whole) == (ps.LINUX_KEPT_LOW, ps.LINUX_KEPT_LOW_WHY)
    assert short is not None and "nice 19 until it ends" in short
    assert whole is not None and "until they end: only root can undo it" in whole
    for elsewhere in ("darwin", "win32"):
        assert ps.before_on_said(elsewhere) is None
        assert ps.before_on_said(elsewhere, why=True) is None
    assert (ps.ticks_here("win32"), ps.ticks_here("darwin"), ps.ticks_here("linux")) == (
        False,
        True,
        True,
    )


@pytest.mark.skipif(sys.platform != "darwin", reason="PRIO_DARWIN_BG is macOS's")
def test_on_macos_a_scratch_child_goes_to_background_priority_and_back() -> None:
    """The one real process a test changes: a ``sleep`` this test starts, and ends."""
    child = subprocess.Popen(["/bin/sleep", "60"])

    def scheduling_priority() -> int:
        out = subprocess.run(
            ["/bin/ps", "-o", "pri=", "-p", str(child.pid)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return int(out.strip())

    try:
        before = scheduling_priority()
        assert ps.DarwinPriority().lower_priority([child.pid]) == frozenset([child.pid])
        lowered = scheduling_priority()
        assert ps.DarwinPriority().restore_priority([child.pid]) == frozenset([child.pid])
        after = scheduling_priority()
    finally:
        child.kill()
        child.wait()
    assert lowered < before, (before, lowered)
    assert after == before, (before, after)


# --- step 3: the managers' note ---------------------------------------------------------------


def test_each_manager_is_told_as_it_turns_on_then_at_most_every_ten_minutes_while_over(
    fleet: Fleet,
) -> None:
    fleet.rows.append(_row("lead", role="manager", project_id="prj_b"))  # another board
    fleet.rows.append(_row("manager-2", role="manager"))  # the same board: one note there
    over = _on(cpu_percent=10, memory_percent=80)  # rlx reads 18.5% CPU, 72% memory
    fleet.tick(over)
    assert [label for label, _ in fleet.notes] == ["manager", "lead"]
    first = fleet.notes[0][1]
    assert first.startswith("Your person needs the machine right now (power saver: 10% CPU")
    assert "Don't start test suites or builds, don't spawn" in first

    for minutes in (1, 5, 9):
        fleet.tick(over, after=timedelta(minutes=minutes))
    assert len(fleet.notes) == 2, "not again inside ten minutes"
    fleet.tick(over, after=timedelta(minutes=10))
    assert len(fleet.notes) == 4, "again at ten, each board once"

    under = _on(cpu_percent=25, memory_percent=80)
    fleet.tick(under, after=timedelta(minutes=30))
    assert len(fleet.notes) == 4, "under the limits: no note however long since"

    fleet.tick(OFF, after=timedelta(minutes=31))
    assert fleet.notes[-2:] == [("manager", ps.NOTE_OFF), ("lead", ps.NOTE_OFF)]
    assert ps.NOTE_OFF.startswith("Power saver is off: carry on.")


def test_a_board_that_refuses_a_note_costs_no_other(fleet: Fleet) -> None:
    fleet.rows.append(_row("lead", role="manager", project_id="prj_b"))
    seams = fleet.seams()

    def note(row: FleetAgent, text: str) -> None:
        if row.label == "manager":
            raise OSError("board locked")
        fleet.notes.append((row.label, text))

    seams.note = note
    report = ps.tick_power_saver(
        seams, settings=_on(), state_file=fleet.state_file, lock_file=fleet.lock
    )
    assert [label for label, _ in fleet.notes] == ["lead"]
    assert report.state.problem is not None and "board locked" in report.state.problem


# --- step 4: pausing idle agents ---------------------------------------------------------------


def test_memory_over_two_minutes_pauses_the_largest_idle_agent_a_minute_apart_never_a_manager(
    fleet: Fleet,
) -> None:
    over = _on(memory_percent=35)  # rlx reads 72%
    for seconds in (0, 60, 115):
        fleet.tick(over, after=timedelta(seconds=seconds))
    assert fleet.paused == [], "not before two minutes in a row"
    fleet.tick(over, after=timedelta(minutes=2))
    assert fleet.paused == ["coder-1"], "the largest idle one (2.3 GB); the manager's 3.5 never"
    for seconds in (5, 30, 59):
        fleet.tick(over, after=timedelta(minutes=2, seconds=seconds))
    assert fleet.paused == ["coder-1"], "not another within PAUSE_EVERY of the last"
    fleet.tick(over, after=timedelta(minutes=3))
    assert fleet.paused == ["coder-1", "coder-2"], "one more a minute on, while still over"
    fleet.tick(over, after=timedelta(minutes=4, seconds=10))
    assert fleet.paused == ["coder-1", "coder-2"], "only the manager is left: never paused"
    kept = [each.label for each in fleet.state().paused]
    assert kept == ["coder-1", "coder-2"]


def test_an_agent_mid_turn_is_never_paused_the_next_largest_idle_one_is(fleet: Fleet) -> None:
    fleet.idle = {"coder-2", "manager"}  # coder-1 is working
    over = _on(memory_percent=35)
    fleet.tick(over)
    fleet.tick(over, after=timedelta(minutes=2))
    assert fleet.paused == ["coder-2"]


GATED = """\
    1     0   0.0     1000 10-00:00:00 S /sbin/launchd
  100     1   2.0     2000    03:00:00 S tmux
  200   100   1.0   900000    02:00:00 S claude
  202   200   0.5   150000    01:59:58 S node
  203   200   0.0     1000    01:00:00 S caffeinate
  220   200   0.0     3000       04:00 S /bin/zsh
  221   220   0.0    20000       04:00 S rlx
  222   221   0.0  4000000       04:00 S pytest
  210   100   1.0   600000    02:00:00 S claude
  212   210  30.0   150000    01:59:57 S node
  300   100   1.0   500000    02:00:00 S claude
  400     1   5.0   400000       01:00 S python3
"""
"""coder-1 (200) idle at its prompt, with a gated pytest it started in the background four
minutes ago, waiting its turn at 0% CPU (220 the Bash tool's shell, 221 ``rlx fleet gate``,
222 the pytest), its MCP server (202) and its ``caffeinate`` (203); coder-2 (210) with its MCP
server busy at 30% (212). coder-1 is the largest by its tree (5.07 GB) and by its own memory
(1.05 GB to 750 MB)."""


def test_an_agent_with_a_gated_test_run_going_is_never_paused_the_next_one_is(
    fleet: Fleet,
) -> None:
    """A pause would kill the run, waiting its turn at 0% CPU as much as running: idle means
    idle AND nothing of its own running. Its MCP servers and helpers are the agent's own,
    busy or not."""
    fleet.ps = GATED
    over = _on(memory_percent=35)
    for minutes in (0, 2, 3, 4, 5):
        fleet.tick(over, after=timedelta(minutes=minutes))
    assert fleet.paused == ["coder-2"], "coder-1 never, while its run goes on"


@pytest.mark.parametrize(
    "screen",
    [SHELL_SCREEN, None, ["⏺ Done.", "no input box drawn"]],
    ids=["a-background-shell-pill", "no-capture", "no-input-box"],
)
def test_an_agent_whose_screen_shows_background_work_or_cannot_be_read_is_never_paused(
    fleet: Fleet, screen: list[str] | None
) -> None:
    """Claude Code's ``1 shell`` pill, an idle CPU or not: its background Bash runs. A screen not
    captured, or with no input box to read a footer under, fails closed."""
    fleet.screens["coder-1"] = screen
    over = _on(memory_percent=35)
    for minutes in (0, 2, 3):
        fleet.tick(over, after=timedelta(minutes=minutes))
    assert fleet.paused == ["coder-2"]


def test_an_agents_own_memory_is_its_tree_less_what_its_tools_started() -> None:
    """What a pause frees for good, by which the agents are ranked: a run's memory goes when
    the run ends, not with the agent."""
    from aisquare.services import fleet_top

    table = process_table.parse(GATED)
    coder_1, coder_2 = _row("coder-1"), _row("coder-2")
    assert fleet_top.agent_rss_kb(coder_1, table, 200) == 1_051_000, "not the run's 4 GB"
    assert fleet_top.agent_rss_kb(coder_2, table, 210) == 750_000
    assert fleet_top.agent_rss_kb(coder_2, table, 999) == 0, "a root ps does not list"
    reading = ps.Reading(
        rows=[coder_1, coder_2], roots={coder_1.id: 200, coder_2.id: 210}, table=table, usage=None
    )
    assert reading.agents_own_rss(coder_1) == 1_051_000


def test_the_roots_are_the_panes_the_launch_records_place_never_the_stores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every act of the fleet's goes through the launch record (``fleet.resolve_place``): a row
    is measured, lowered and paused by the pane its record places; a row no record places,
    or one rewritten in the store, is left alone."""
    from aisquare.core.tmux import PanePids
    from aisquare.services import fleet_top

    rows = [_row("coder-1"), _row("coder-2")]  # both say pane %1 in the store
    placed = {"agt_coder-1": rows[0].model_copy(update={"pane_id": "%7"})}

    def place(row: FleetAgent) -> FleetAgent:
        if row.id not in placed:
            raise fleet_service.FleetError(f"{row.label} is not placed: no launch record")
        return placed[row.id]

    class Server:
        socket, path = "s", None

        def pane_pids(self) -> PanePids:
            return PanePids({"%1": 11, "%7": 77}, T0 - timedelta(hours=1))

    monkeypatch.setattr(fleet_service, "placed_row", place)
    roots = fleet_top.agent_roots(rows, server_of=lambda row: Server())  # type: ignore[arg-type,return-value]
    assert roots == {"agt_coder-1": 77}


def test_own_work_running_says_why_and_fails_closed() -> None:
    """The one predicate PS1 and AS1 share (``fleet_top.own_work_running``), as power saver
    asks it."""
    from aisquare.services import fleet_top

    table = process_table.parse(GATED)
    coder = _row("coder-1")

    def asked(lines: list[str] | None, table: Any, root: int | None) -> str | None:
        return fleet_top.own_work_running(coder, root=root, table=table, lines=lines)

    said = asked(IDLE_SCREEN, table, 200)
    assert said is not None and "pytest (pid 222)" in said, said
    assert asked(IDLE_SCREEN, table, 210) is None, "its busy MCP server is its own"
    shown = asked(SHELL_SCREEN, table, 210)
    assert shown is not None and "1 shell" in shown
    assert asked(None, table, 210) is not None, "no capture: fails closed"
    assert asked(["no box"], table, 210) is not None, "no footer: fails closed"
    assert asked(IDLE_SCREEN, None, 210) is not None, "no ps: fails closed"
    assert asked(IDLE_SCREEN, table, None) is not None, "no root: fails closed"
    nameless = GATED.replace("01:59:57 S node", "01:59:57 S")  # its MCP server, read with no name
    unnamed = process_table.parse(nameless)
    assert asked(IDLE_SCREEN, unnamed, 210) is not None, "a child with no name: fails closed"


@pytest.mark.parametrize(
    ("footer", "pills"),
    [
        ("  ⏵⏵ auto mode on (shift+tab to cycle) · ← for agents", []),
        ("  ⏵⏵ auto mode on (shift+tab to cycle) · 1 shell · ← for agents", ["1 shell"]),
        ("  2 shells · 1 monitor", ["2 shells", "1 monitor"]),
        ("  1 background agent · 3 MCP tasks", ["1 background agent", "3 MCP tasks"]),
        ("  ⏸ manual mode on · 1 Artifact comment monitor", ["1 Artifact comment monitor"]),
    ],
)
def test_background_tasks_reads_the_pills_under_the_input_box(
    footer: str, pills: list[str]
) -> None:
    from aisquare.core import claude_screen

    assert claude_screen.background_tasks([*IDLE_SCREEN[:-1], footer]) == pills
    assert claude_screen.background_tasks(["1 shell", "no box"]) is None


def test_the_captains_row_is_never_paused_whatever_the_captain_switch_says() -> None:
    """As the fleet's own bulk pause knows it (``fleet.is_the_captains_row``): the home's row in
    the captain's folder, whatever its role says."""
    from aisquare.core.workspace import project_id_for
    from aisquare.services.captain import brain

    home = project_id_for(paths.aisquare_home().resolve())
    captain = _row("captain-1", project_id=home).model_copy(update={"cwd": brain.brain_dir()})
    assert ps.never_paused(captain)
    assert ps.never_paused(_row("lead", role="manager"))
    assert not ps.never_paused(_row("coder-1", project_id=home))
    chosen = ps.pick_to_pause([ps.Candidate(captain, 9_000), ps.Candidate(_row("c"), 1)], bool)
    assert chosen is not None and chosen.label == "c"


def test_at_off_ps_is_read_once_more_for_a_child_forked_during_the_restore(fleet: Fleet) -> None:
    """A child forked between the off tick's ``ps`` and its parent's restore took the background
    priority: the read after the restore finds it and puts it back too."""
    fleet.tick(_on())
    assert fleet.ps is not None
    texts = [fleet.ps, fleet.ps + "  205   201  10.0    10000      -00:06\n"]
    seams = fleet.seams()
    seams.read_ps = lambda: _aged(texts.pop(0) if len(texts) > 1 else texts[0], fleet.now - T0)
    fleet.now = T0 + timedelta(seconds=6)
    ps.tick_power_saver(seams, settings=OFF, state_file=fleet.state_file, lock_file=fleet.lock)
    assert fleet.priority.restored == [[200, 201, 210, 211, 300, 301], [205]]
    assert fleet.state().lowered == {}


def test_one_headroom_a_tick_for_the_machine_and_its_pressure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aisquare.core import memory

    asked: list[int] = []
    real = memory.headroom

    def headroom() -> Any:
        asked.append(1)
        return real()

    monkeypatch.setattr(memory, "headroom", headroom)
    machine, pressure = ps.machine_now()
    assert asked == [1]
    assert machine.cpus == os.cpu_count() and isinstance(pressure, str | None)


def test_memory_that_drops_under_starts_the_two_minutes_again(fleet: Fleet) -> None:
    over, under = _on(memory_percent=35), _on(memory_percent=80)
    fleet.tick(over)
    fleet.tick(under, after=timedelta(minutes=1))
    fleet.tick(over, after=timedelta(minutes=2))
    fleet.tick(over, after=timedelta(minutes=3))
    assert fleet.paused == [], "over again from minute 2: two minutes not yet"
    fleet.tick(over, after=timedelta(minutes=4))
    assert fleet.paused == ["coder-1"]


def test_cpu_over_alone_pauses_nothing(fleet: Fleet) -> None:
    over = _on(cpu_percent=10, memory_percent=80)
    for minutes in (0, 3, 6):
        fleet.tick(over, after=timedelta(minutes=minutes))
    assert fleet.paused == []


def test_macos_memory_pressure_alone_counts_as_memory_over_for_the_pause(fleet: Fleet) -> None:
    fleet.pressure = "warn"
    under = _on(memory_percent=80)
    for minutes in (0, 2):
        fleet.now = T0 + timedelta(minutes=minutes)
        ps.tick_power_saver(
            fleet.seams("darwin"), settings=under, state_file=fleet.state_file, lock_file=fleet.lock
        )
    assert fleet.paused == ["coder-1"]


@pytest.mark.parametrize(
    ("memory_percent", "paused"), [(80, []), (10, ["coder-1"])], ids=["pressure alone", "share too"]
)
def test_no_agent_is_paused_for_memory_macos_file_event_service_holds(
    memory_percent: int, paused: list[str], fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pause would cost an agent and bring none of fseventsd's memory back (FS1). rlx's own
    share over its limit is another matter: that a pause does bring back."""
    monkeypatch.setattr(file_events, "footprint_bytes", lambda: 63 * 1024**3)
    fleet.pressure = "warn"
    for minutes in (0, 2):
        fleet.now = T0 + timedelta(minutes=minutes)
        report = ps.tick_power_saver(
            fleet.seams("darwin"),
            settings=_on(memory_percent=memory_percent),
            state_file=fleet.state_file,
            lock_file=fleet.lock,
        )
    assert fleet.paused == paused
    assert report.state.over_memory, "still over: the managers are told, spawns are held"
    assert "fseventsd, macOS's file-event service, holds 63 GB" in report.said()


def test_off_leaves_an_agent_paused_with_its_project_and_forgets_it(fleet: Fleet) -> None:
    """The owner paused coder-1's whole project after power saver paused it: turning off starts
    nothing, says so, and keeps no record to try again (the project's resume is the owner's)."""
    over = _on(memory_percent=35)
    fleet.tick(over)
    fleet.tick(over, after=timedelta(minutes=2))
    assert fleet.paused == ["coder-1"]
    fleet.projects_paused = {"coder-1"}
    report = fleet.tick(OFF, after=timedelta(minutes=3))
    assert fleet.resumed == [] and fleet.state().paused == ()
    assert "coder-1 stays paused with its project" in report.did
    assert not fleet.state().left_to_undo and report.state.problem is None


def test_a_resume_that_fails_is_kept_said_and_tried_again_by_a_later_off_tick(
    fleet: Fleet,
) -> None:
    """Off forgets nothing it could not undo: the paused agent whose resume failed stays in the
    state, the "Now:" line says so, and the next off tick a minute on resumes it."""
    over = _on(memory_percent=35)
    fleet.tick(over)
    fleet.tick(over, after=timedelta(minutes=2))
    assert fleet.paused == ["coder-1"]
    fleet.resume_fails = True
    report = fleet.tick(OFF, after=timedelta(minutes=3))
    assert [each.label for each in fleet.state().paused] == ["coder-1"]
    said = report.said()
    assert "not done: resume coder-1: FleetError: coder-1 would not start" in said
    assert f"still paused: coder-1; {ps.retry_said()}" in said

    waiting = fleet.tick(OFF, after=timedelta(minutes=3, seconds=30))
    assert waiting.skipped == f"off; still paused: coder-1; {ps.retry_said()}"
    fleet.resume_fails = False
    fleet.tick(OFF, after=timedelta(minutes=4))
    assert fleet.resumed == ["coder-1"] and fleet.state().paused == ()
    assert [text for _, text in fleet.notes].count(ps.NOTE_OFF) == 1, "told once, as it turned off"


def test_turning_off_releases_power_savers_holds_so_carry_on_is_true(fleet: Fleet) -> None:
    fleet.tick(_on())
    report = fleet.tick(OFF, after=timedelta(seconds=5))
    assert fleet.holds_released == 1
    assert "released 1 hold on spawns" in report.did


def test_turning_off_resumes_exactly_the_agents_it_paused(fleet: Fleet) -> None:
    fleet.rows.append(_row("coder-3"))  # paused by the person, not by power saver
    over = _on(memory_percent=35)
    fleet.tick(over)
    fleet.tick(over, after=timedelta(minutes=2))
    assert fleet.paused == ["coder-1"]
    fleet.tick(OFF, after=timedelta(minutes=3))
    assert fleet.resumed == ["coder-1"], "only what power saver paused"
    assert fleet.state().paused == ()


def test_pick_to_pause_asks_largest_first_and_stops_at_the_first_idle() -> None:
    asked: list[str] = []
    rows = {
        "big": ps.Candidate(_row("big"), 900),
        "manager": ps.Candidate(_row("manager", role="manager"), 5000),
        "mid": ps.Candidate(_row("mid"), 500),
        "small": ps.Candidate(_row("small"), 100),
    }

    def idle(row: FleetAgent) -> bool:
        asked.append(row.label)
        return row.label != "big"

    chosen = ps.pick_to_pause(rows.values(), idle)
    assert chosen is not None and chosen.label == "mid"
    assert asked == ["big", "mid"], "the manager never asked; small never reached"


# --- one tick at a time, and the TUI's ----------------------------------------------------------


@pytest.mark.parametrize("by", ["service", "asq", ps.CLI_TICK])
def test_a_tick_keeps_who_took_it(fleet: Fleet, by: str) -> None:
    """So status can tell a running rlx's tick from the CLI's own, which keeps to nothing."""
    seams = fleet.seams()
    ps.tick_power_saver(
        seams, settings=_on(), state_file=fleet.state_file, lock_file=fleet.lock, by=by
    )
    assert fleet.state().ticked_by == by
    fleet.now = T0 + timedelta(seconds=5)
    ps.tick_power_saver(
        seams, settings=OFF, state_file=fleet.state_file, lock_file=fleet.lock, by=by
    )
    assert fleet.state().ticked_by == by


def test_a_tick_while_another_holds_the_lock_does_nothing(fleet: Fleet) -> None:
    with locking.holding(fleet.lock, wait_s=0):
        report = fleet.tick(_on(cpu_percent=10))
    assert report.skipped == "another rlx enforces power saver"
    assert fleet.notes == [] and fleet.priority.lowered == []


def test_off_with_nothing_to_undo_a_tick_reads_and_does_nothing(fleet: Fleet) -> None:
    report = fleet.tick(OFF)
    assert report.skipped == "off"
    assert not fleet.state_file.exists()


def test_the_tuis_tick_waits_its_turn_and_skips_an_off_switch_with_nothing_to_undo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ps, "_tui_ticked", None)
    clock = [100.0]

    def due(settings: PowerSaverSettings, at: float) -> bool:
        clock[0] = at
        return ps.tui_tick_due(settings, clock=lambda: clock[0])

    assert due(OFF, 100.0) is False, "off, nothing on in the state: no tick, no lock, no write"
    assert [due(_on(), 106.0), due(_on(), 108.0), due(_on(), 111.0)] == [True, False, True]

    ps.write_state(ps.State(on=True))
    assert due(OFF, 120.0) is True, "off with steps to undo: it ticks"
    ps.write_state(ps.State(paused=(ps.Paused("agt_x", "prj_a", "coder-1", T0),)))
    assert due(OFF, 130.0) is True, "off, a resume left to try again: it ticks"
    ps.write_state(ps.State())
    assert due(OFF, 140.0) is False


def test_the_state_reads_back_and_a_broken_file_reads_as_none(tmp_path: Path) -> None:
    state = ps.State(
        on=True,
        since=T0,
        measured_at=T0,
        usage=ps.Usage(18.5, 72.0, "warn", 3, 8),
        over_cpu=True,
        lowered={5: T0 - timedelta(minutes=1), 6: T0},
        paused=(ps.Paused("agt_x", "prj_a", "coder-1", T0),),
        last_note_at=T0,
        problem="resume coder-1: FleetError: no",
        tried_at=T0,
    )
    path = tmp_path / "state.json"
    ps.write_state(state, path)
    assert ps.read_state(path) == state
    path.write_text("{not json", encoding="utf-8")
    assert ps.read_state(path) == ps.State()
    started = T0.isoformat()
    lowered = ["x", 5, {"pid": 5}, {"pid": 6, "started": "noon"}, {"pid": 7, "started": started}]
    path.write_text(json.dumps({"on": "yes", "lowered": lowered, "paused": [{}]}), "utf-8")
    assert ps.read_state(path).lowered == {7: T0}, "a pid with no start is no pid it can tell"


# --- step 2: the hold -------------------------------------------------------------------------


def _fresh(usage: ps.Usage) -> None:
    """A tick's reading of a moment ago, as the service leaves one."""
    ps.write_state(ps.State(on=True, measured_at=datetime.now(UTC), usage=usage))


def test_the_signal_is_none_while_off_and_names_power_saver_while_over() -> None:
    """On Windows there is no signal, on or off: rlx runs no fleet there to hold a spawn of."""
    _fresh(ps.Usage(41.0, 9.0, "normal"))
    assert ps.busy_signal() is None, "off: no signal at all"
    settings_service.set_power_saver(True)
    windows = sys.platform == "win32"
    signal = ps.busy_signal()
    if windows:
        assert signal is None, "Windows: on, and still no signal"
    else:
        assert signal is not None and signal.name == "power saver" and signal.busy
        assert signal.said().startswith("power saver on, rlx at 41% CPU · 9% memory, busy at 25%")
    _fresh(ps.Usage(12.0, 9.0, "normal"))
    under = ps.busy_signal()
    if windows:
        assert under is None, "Windows: under the limits, no signal either"
    else:
        assert under is not None and under.verdict == "ok"


def test_power_saver_goes_first_among_the_busy_signals() -> None:
    signal = load.Signal("power saver", "on, rlx at 41% CPU", "25% CPU", "busy")
    reading = load.evaluate(
        load.CpuLoad(54.0, 14, None),  # the CPU busy as well
        ps_headroom(),
        load.Thermal(0, "test"),
        load.Thresholds(),
        first=(signal,),
    )
    assert reading.busy == signal, "the person's own limit says why first"


def ps_headroom() -> Any:
    from aisquare.core import memory

    return memory.Headroom(65_536, 131_072, "normal", None, "test")


AGENT = "ses_manager_1"
"""A spawn an agent asks for (``fleet spawn … --as <its session>``); ``user`` is the person's."""


@pytest.mark.skipif(sys.platform == "win32", reason="rlx runs no fleet on Windows")
@pytest.mark.parametrize("cap", ["auto", "5"])
def test_an_agents_spawn_is_held_at_any_count_and_the_persons_is_started_with_a_note(
    cap: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: admission.Machine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """While rlx is over the person's limit (the machine itself calm): an agent's spawn is held
    with no agent running, by auto admission and by a fixed max_agents_per_project alike; the
    person's own spawn starts, its receipt saying power saver is on. Under the limit, the
    watcher wakes the manager and the agent's spawn starts, its hold released."""
    monkeypatch.setattr(fleet_service, "nudge_manager", lambda *a, **k: True)
    settings_service.set_value("fleet.max_agents_per_project", cap)
    settings_service.set_power_saver(True)
    _fresh(ps.Usage(41.0, 9.0, "normal"))
    with pytest.raises(fleet_service.CapacityRefused, match="power saver on, rlx at 41% CPU") as no:
        _coder(project, spawned_by=AGENT)
    assert "a spawn an agent asks for waits while it is, whatever the count" in str(no.value)
    [hold] = fleet_service.holds()
    assert hold.saver and hold.kind == "power-saver"
    capacity = CliRunner().invoke(app, ["--json", "fleet", "capacity"])
    assert "power saver" in capacity.stdout

    mine = fleet_service.spawn(project, "coder", worktree=False)
    assert any(
        note.startswith("power saver is on and rlx is over its limit") for note in mine.notes
    )
    assert fleet_service.freed_holds() == [], "still over: nothing to wake for"

    _fresh(ps.Usage(12.0, 9.0, "normal"))
    [freed] = fleet_service.freed_holds()
    assert freed.why == "power saver no longer reads rlx over its limit"
    _coder(project, spawned_by=AGENT)
    assert fleet_service.holds() == [], "admitted under the limit: its hold released"


@pytest.mark.skipif(sys.platform == "win32", reason="rlx runs no fleet on Windows")
def test_off_an_agents_spawn_is_not_held_and_a_resume_never_is(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: admission.Machine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control: the same reading with power saver off holds nothing."""
    monkeypatch.setattr(fleet_service, "nudge_manager", lambda *a, **k: True)
    _fresh(ps.Usage(41.0, 9.0, "normal"))
    _coder(project, spawned_by=AGENT)
    assert fleet_service.holds() == [] and ps.busy_signal() is None


def test_release_takes_away_power_savers_holds_and_no_other() -> None:
    """Turning off (``Seams.release_holds``) forgets power saver's holds at once, so the "carry
    on" note is true; a busy machine's hold stays."""
    now = datetime.now(UTC)
    until = now + timedelta(minutes=5)
    saver = fleet_service.Hold("prj_s", now, until, "power saver on, rlx at 41% CPU", saver=True)
    busy = fleet_service.Hold("prj_b", now, until, "cpu load 2.0 per CPU, busy at >= 1.0")
    with store_session() as store:
        for hold in (saver, busy):
            store.set_meta(fleet_service._BUSY_HOLD_META + hold.project_id, hold.as_meta())
    assert {hold.project_id: hold.kind for hold in fleet_service.holds()} == {
        "prj_s": "power-saver",
        "prj_b": "busy",
    }
    assert fleet_service.release_power_saver_holds() == 1
    assert [hold.project_id for hold in fleet_service.holds()] == ["prj_b"]


# --- step 2: the gate, one run at a time ----------------------------------------------------------


def _busy_saver(monkeypatch: pytest.MonkeyPatch, busy: bool = True) -> None:
    signal = load.Signal("power saver", "on, rlx at 41% CPU", "25% CPU", "busy" if busy else "ok")
    monkeypatch.setattr(fleet_service, "power_saver_signals", lambda: (signal,))


def _another_gated_run() -> Path:
    """A gated run going: its mark, by a pid that is alive and not this one (the parent)."""
    folder = paths.run_dir() / "locks" / fleet_service.GATE_RUNS
    folder.mkdir(parents=True, exist_ok=True)
    mark = folder / str(os.getppid())
    mark.write_text("0\n", encoding="ascii")
    return mark


def test_while_over_a_gate_waits_for_the_gated_run_going_then_runs_anyway_at_its_bound(
    monkeypatch: pytest.MonkeyPatch, ran: gate_suite.Runs
) -> None:
    gate_suite.Machine(monkeypatch, cpu=[gate_suite.CALM])
    _busy_saver(monkeypatch)
    other = _another_gated_run()
    result = gate_suite._gate(CliRunner(), "--wait", "60s", "--", "pytest", "-q")
    assert result.exit_code == 0, result.output
    said = plain(result.stderr)
    assert said.count("waiting for the gated run already going: power saver") == 1, said
    assert "running anyway after 60s, beside the gated run already going: power saver" in said
    assert len(ran) == 1 and ran[0][:2] == ["pytest", "-q"]
    assert other.exists(), "the other run's mark is its own"


def test_while_over_a_gate_with_no_other_run_starts_at_once_and_marks_its_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate_suite.Machine(monkeypatch, cpu=[gate_suite.CALM])
    _busy_saver(monkeypatch)
    during: list[list[int]] = []

    def run(command: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        during.append(fleet_service.gate_runs())
        return subprocess.CompletedProcess(list(command), 0)

    monkeypatch.setattr(subprocess, "run", run)
    result = gate_suite._gate(CliRunner(), "--wait", "60s", "--", "make", "test")
    assert result.exit_code == 0, result.output
    assert during == [[os.getpid()]], "its mark while its command runs"
    assert fleet_service.gate_runs() == [], "taken away as it ends"
    assert "waiting" not in plain(result.stderr)


def test_a_mark_whose_gate_is_gone_holds_nothing_and_is_taken_away(
    monkeypatch: pytest.MonkeyPatch, ran: gate_suite.Runs
) -> None:
    gate_suite.Machine(monkeypatch, cpu=[gate_suite.CALM])
    _busy_saver(monkeypatch)
    folder = paths.run_dir() / "locks" / fleet_service.GATE_RUNS
    folder.mkdir(parents=True, exist_ok=True)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    (folder / str(gone.pid)).write_text("0\n", encoding="ascii")
    result = gate_suite._gate(CliRunner(), "--wait", "60s", "--", "true")
    assert result.exit_code == 0 and "waiting" not in plain(result.stderr)
    assert not (folder / str(gone.pid)).exists()


@pytest.mark.parametrize("saver", ["off", "under"])
def test_without_power_saver_over_another_gated_run_holds_nothing(
    monkeypatch: pytest.MonkeyPatch, ran: gate_suite.Runs, saver: str
) -> None:
    gate_suite.Machine(monkeypatch, cpu=[gate_suite.CALM])
    if saver == "under":
        _busy_saver(monkeypatch, busy=False)
    _another_gated_run()
    result = gate_suite._gate(CliRunner(), "--wait", "60s", "--", "true")
    assert result.exit_code == 0
    assert "waiting" not in plain(result.stderr)
    assert len(ran) == 1
