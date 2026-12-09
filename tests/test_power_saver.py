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
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import load, locking, paths, process_table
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

#: One ``ps -A -o pid=,ppid=,pcpu=,rss=,etime=`` at :data:`T0`: a tmux server (100) with three
#: panes, coder-1 (200, its claude 201: 2.3 GB), coder-2 (210, 211: 1.0 GB) and the manager
#: (300, 301: 3.5 GB, the largest); rlx's own window (400); and a browser (999) that is never
#: rlx's. Read later, every ``etime`` is that much older (:func:`_aged`).
PS = """\
    1     0   0.0     1000 10-00:00:00
  100     1   2.0     2000    01:00:00
  200   100  10.0   300000       01:00
  201   200 100.0  2000000       01:00
  210   100   5.0   200000       01:00
  211   210  40.0   800000       01:00
  300   100   3.0   500000       01:00
  301   300  20.0  3000000       01:00
  400     1   5.0   400000       01:00
  999     1 300.0  5000000       01:00
"""
AGENT_PIDS = [200, 201, 210, 211, 300, 301]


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
        pid, ppid, cpu, rss, etime = line.split()
        age = _etime(_seconds(etime) + int(by.total_seconds()))
        lines.append(f"{pid:>5} {ppid:>5} {cpu:>5} {rss:>8} {age:>12}")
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
        self.holds_released = 0
        self.state_file = tmp_path / "power-saver.json"
        self.lock = tmp_path / "power-saver.lock"

    def seams(self, platform: str = "linux") -> ps.Seams:
        return ps.Seams(
            rows=lambda: [row for row in self.rows if row.label not in self.paused],
            roots=lambda rows: {r.id: self.roots[r.id] for r in rows if r.id in self.roots},
            read_ps=lambda: None if self.ps is None else _aged(self.ps, self.now - T0),
            machine=lambda: TEN,
            pressure=lambda: self.pressure,  # type: ignore[arg-type,return-value]
            own=lambda: [400],
            priority=self.priority,
            note=lambda row, text: self.notes.append((row.label, text)),
            idle=lambda row: row.label in self.idle,
            pause=lambda row: self.paused.append(row.label),
            resume=self._resume,
            release_holds=self._release_holds,
            clock=lambda: self.now,
            platform=platform,
        )

    def _resume(self, paused: ps.Paused) -> bool:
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
    fleet.ps = fleet.ps.replace("  211   210  40.0   800000       01:00\n", "")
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
    assert [text for _, text in fleet.notes].count(ps.NOTE_OFF) == 1, "told once, as it turned off"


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
        "  211   210  40.0   800000       01:00\n", "  211     1   9.0   100000      -00:55\n"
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

    linux = ps.LinuxPriority(call=call, run=run, ionice="io")
    assert linux.lower_priority([5, 6]) == frozenset([5, 6])
    assert linux.restore_priority([5, 6]) == frozenset([5])
    prio = getattr(os, "PRIO_PROCESS", 0)
    assert calls == [(prio, 5, 19), (prio, 6, 19), (prio, 5, 0)]
    assert ran_ == [["io", "-c", "3", "-p", "5", "6"], ["io", "-c", "0", "-p", "5", "6"]]


def test_a_nice_kept_low_is_counted_and_said_at_turn_off(fleet: Fleet) -> None:
    class KeepsSome(Recorded):
        def restore_priority(self, pids: Sequence[int]) -> frozenset[int]:
            super().restore_priority(pids)
            return frozenset(pids[1:])

    fleet.priority = KeepsSome()
    fleet.tick(_on())
    report = fleet.tick(OFF, after=timedelta(seconds=5))
    assert report.state.kept_low == 1
    assert "1 kept their lower priority (only root may raise it here)" in report.did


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


def test_memory_over_two_minutes_pauses_the_largest_idle_agent_one_a_tick_never_a_manager(
    fleet: Fleet,
) -> None:
    over = _on(memory_percent=35)  # rlx reads 72%
    for seconds in (0, 60, 115):
        fleet.tick(over, after=timedelta(seconds=seconds))
    assert fleet.paused == [], "not before two minutes in a row"
    fleet.tick(over, after=timedelta(minutes=2))
    assert fleet.paused == ["coder-1"], "the largest idle one (2.3 GB); the manager's 3.5 never"
    fleet.tick(over, after=timedelta(minutes=2, seconds=5))
    assert fleet.paused == ["coder-1", "coder-2"], "one more a tick while still over"
    fleet.tick(over, after=timedelta(minutes=2, seconds=10))
    assert fleet.paused == ["coder-1", "coder-2"], "only the manager is left: never paused"
    kept = [each.label for each in fleet.state().paused]
    assert kept == ["coder-1", "coder-2"]


def test_an_agent_mid_turn_is_never_paused_the_next_largest_idle_one_is(fleet: Fleet) -> None:
    fleet.idle = {"coder-2", "manager"}  # coder-1 is working
    over = _on(memory_percent=35)
    fleet.tick(over)
    fleet.tick(over, after=timedelta(minutes=2))
    assert fleet.paused == ["coder-2"]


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
    assert "still paused: coder-1 (tried again every 1 min while off)" in said

    waiting = fleet.tick(OFF, after=timedelta(minutes=3, seconds=30))
    assert waiting.skipped == "off; still paused: coder-1 (tried again every 1 min while off)"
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
    _fresh(ps.Usage(41.0, 9.0, "normal"))
    assert ps.busy_signal() is None, "off: no signal at all"
    settings_service.set_power_saver(True)
    signal = ps.busy_signal()
    assert signal is not None and signal.name == "power saver" and signal.busy
    if sys.platform != "win32":
        assert signal.said().startswith("power saver on, rlx at 41% CPU · 9% memory, busy at 25%")
    _fresh(ps.Usage(12.0, 9.0, "normal"))
    under = ps.busy_signal()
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
