"""PL9: `rlx fleet gate` waits for the CPU as well as memory, and caps a pytest run's workers.

On 2026-12-03 the owner's Mac reached 2.1 load per CPU (load5 ~30 on 14 cores): every agent's
gated pytest started at once, because the gate read only memory while `fleet capacity` already
said "cpu load … busy". The gate now waits on spawn admission's own CPU reading and threshold
(`busy_load_per_cpu` over load5 / CPUs, and Linux's CPU pressure), says once what it waits for,
and at its bound runs the command anyway, saying so once. Memory still short at the bound runs
nothing and exits 75, as before.

Every reading here is a stub (`core.load.cpu_load`, `core.memory.headroom`) and time passes
only when the gate sleeps: no test reads the machine's real load, and none generates any.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from aisquare.cli.app import app
from aisquare.core import load, memory, paths
from aisquare.core.config import FleetSettings
from aisquare.services import fleet as fleet_service

#: 2.1 per CPU on 14 CPUs: the morning of 2026-12-03, busy at the default 1.0.
BUSY = load.CpuLoad(29.4, 14, None)
#: 0.1 per CPU: calm.
CALM = load.CpuLoad(1.4, 14, None)
ROOMY = 8_000
SHORT = 900
#: The stubbed wall clock's start: the start stamp's time, moved by the same sleeps.
WALL0 = 1_764_000_000.0


class Machine:
    """The stubbed machine: each reading answers the next of its queue (the last repeats),
    and the clock moves only when the gate sleeps, so a 15-minute wait is instant."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        cpu: Sequence[load.CpuLoad],
        free: Sequence[int | None] = (ROOMY,),
    ) -> None:
        self.cpu = list(cpu)
        self.free = list(free)
        self.slept: list[float] = []
        self.clock = 0.0
        self.reads = 0
        monkeypatch.setattr(load, "cpu_load", self._cpu)
        monkeypatch.setattr(memory, "headroom", self._memory)
        monkeypatch.setattr(fleet_service, "_sleep", self._sleep)
        monkeypatch.setattr(fleet_service, "_monotonic", lambda: self.clock)
        monkeypatch.setattr(fleet_service, "_wall", lambda: WALL0 + self.clock)

    def _cpu(self) -> load.CpuLoad:
        self.reads += 1
        return self.cpu.pop(0) if len(self.cpu) > 1 else self.cpu[0]

    def _memory(self) -> memory.Headroom:
        value = self.free.pop(0) if len(self.free) > 1 else self.free[0]
        return memory.Headroom(value, 16_384, "normal", None, "test")

    def _sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.clock += seconds


class Runs(list[list[str]]):
    """The commands the gate ran, and beside each the environment it was handed (``None``:
    this process's own, as ``subprocess.run`` reads it)."""

    def __init__(self) -> None:
        super().__init__()
        self.envs: list[Mapping[str, str] | None] = []


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> Runs:
    """The commands the gate ran, recorded instead of run: no child process at all, on any OS.
    Each exits 0."""
    seen = Runs()

    def run(command: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        seen.append(list(command))
        env = kwargs.get("env")
        seen.envs.append(dict(env) if isinstance(env, Mapping) else None)
        return subprocess.CompletedProcess(list(command), 0)

    monkeypatch.setattr(subprocess, "run", run)
    return seen


def _settings(monkeypatch: pytest.MonkeyPatch, **values: object) -> None:
    config = FleetSettings.model_validate(values)
    monkeypatch.setattr(fleet_service, "settings", lambda: config)


def _gate(runner: CliRunner, *args: str, json_output: bool = False) -> Result:
    head = ["--json"] if json_output else []
    return runner.invoke(
        app, [*head, "fleet", "gate", "--min-free-mb", "2048", *args], catch_exceptions=False
    )


WAITING_CPU = (
    "… waiting for the CPU: cpu load 2.10 per CPU (load5 29.4 / 14), busy at >= 1 per CPU;"
    " it waits up to {bound}, then runs anyway"
)
WAITING_MEMORY = (
    "… waiting for memory: 900 MB available, 2048 MB needed; it waits up to {bound},"
    " then runs nothing"
)
WAITING_BOTH = (
    "… waiting for memory and the CPU: 900 MB available, 2048 MB needed;"
    " cpu load 2.10 per CPU (load5 29.4 / 14), busy at >= 1 per CPU;"
    " it waits up to {bound}, then runs nothing while memory is short"
)
TURN = (
    "… waiting its turn: another gated run started under 5 s ago, and one starts every 5 s"
    " so each one's load shows before the next"
)
ANYWAY = (
    "… running anyway after {bound}: the CPU is still busy"
    " (cpu load 2.10 per CPU (load5 29.4 / 14), busy at >= 1 per CPU)"
)


# --- the CPU half ------------------------------------------------------------------------


def test_the_gate_waits_while_the_cpu_is_busy_and_starts_once_a_reading_is_under(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    machine = Machine(monkeypatch, cpu=[BUSY, BUSY, CALM])
    result = _gate(runner, "--wait", "15m", "--", "make", "check")
    assert result.exit_code == 0, result.output
    assert ran == [["make", "check"]], "run once, when the reading came under"
    assert machine.slept == [5.0, 5.0], "a reading every 5 s, and none after the calm one"
    assert result.stderr.splitlines() == [WAITING_CPU.format(bound="15m")], "said once"


def test_a_calm_cpu_starts_at_once(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    machine = Machine(monkeypatch, cpu=[CALM])
    result = _gate(runner, "--", "make", "check")
    assert result.exit_code == 0, result.output
    assert ran == [["make", "check"]]
    assert machine.slept == [] and machine.reads == 1
    assert result.stderr == "", "nothing to say when nothing held it"


def test_at_the_bound_a_busy_cpu_runs_the_command_anyway_and_says_so_once(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    machine = Machine(monkeypatch, cpu=[BUSY])
    result = _gate(runner, "--wait", "12s", "--", "make", "check")
    assert result.exit_code == 0, result.output
    assert ran == [["make", "check"]], "a slow run beats none"
    assert machine.slept == [5.0, 5.0, 2.0], "every 5 s, and no further than the bound"
    assert result.stderr.splitlines() == [
        WAITING_CPU.format(bound="12s"),
        ANYWAY.format(bound="12s"),
    ]


def test_memory_and_the_cpu_both_short_say_one_line_and_memory_decides(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    """Review of #765, 4: memory short and the CPU busy at once said "then runs nothing" and
    "then runs anyway" in two lines. Now one line names both, and says memory decides. Then
    memory back with the CPU still busy, then both fine: it runs on the fourth reading, with
    nothing more said."""
    machine = Machine(monkeypatch, cpu=[BUSY, BUSY, BUSY, CALM], free=[SHORT, SHORT, ROOMY])
    result = _gate(runner, "--wait", "15m", "--", "make", "check")
    assert result.exit_code == 0, result.output
    assert ran == [["make", "check"]]
    assert machine.slept == [5.0, 5.0, 5.0]
    assert result.stderr.splitlines() == [WAITING_BOTH.format(bound="15m")]


def test_memory_short_alone_then_the_cpu_says_each_once(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    """Control: one after the other, each is new, and each is said once."""
    machine = Machine(monkeypatch, cpu=[CALM, BUSY, BUSY, CALM], free=[SHORT, ROOMY])
    result = _gate(runner, "--wait", "15m", "--", "make", "check")
    assert result.exit_code == 0 and ran == [["make", "check"]]
    assert machine.slept == [5.0, 5.0, 5.0]
    assert result.stderr.splitlines() == [
        WAITING_MEMORY.format(bound="15m"),
        WAITING_CPU.format(bound="15m"),
    ]


def test_both_short_at_the_bound_runs_nothing_and_says_one_line(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    """Memory decides: exit 75, and never a word of running anyway."""
    Machine(monkeypatch, cpu=[BUSY], free=[SHORT])
    result = _gate(runner, "--wait", "12s", "--", "make", "check")
    assert result.exit_code == fleet_service.GATE_EXIT and ran == []
    assert result.stderr.splitlines() == [
        WAITING_BOTH.format(bound="12s"),
        "✗ not run: 900 MB available, 2048 MB needed for 12s",
    ]


def test_memory_short_at_the_bound_still_runs_nothing_and_exits_75_whatever_the_cpu(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    """Control: the CPU's run-anyway never overrides memory, whose bound refuses as before."""
    Machine(monkeypatch, cpu=[BUSY], free=[SHORT])
    result = _gate(runner, "--wait", "12s", "--", "make", "check")
    assert result.exit_code == fleet_service.GATE_EXIT
    assert ran == []
    assert "✗ not run: 900 MB available, 2048 MB needed for 12s" in result.stderr
    assert "running anyway" not in result.stderr


def test_linux_cpu_pressure_holds_the_gate_as_it_holds_a_spawn(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    """A calm load average with the kernel's CPU pressure at 55 (busy at `busy_cpu_psi`, 40):
    admission holds a spawn on it, so the gate holds a run."""
    pressed = load.CpuLoad(1.4, 14, 55.0)
    eased = load.CpuLoad(1.4, 14, 10.0)
    machine = Machine(monkeypatch, cpu=[pressed, eased])
    result = _gate(runner, "--", "make", "check")
    assert result.exit_code == 0, result.output
    assert machine.slept == [5.0]
    assert result.stderr.splitlines() == [
        "… waiting for the CPU: cpu pressure some avg60 55, busy at >= 40;"
        " it waits up to 15m, then runs anyway"
    ]


def test_an_unreadable_cpu_never_holds_a_run(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    """Windows has no load average: unknown is not busy, at admission and here."""
    machine = Machine(monkeypatch, cpu=[load.UNKNOWN_LOAD])
    result = _gate(runner, "--", "make", "check")
    assert result.exit_code == 0 and ran == [["make", "check"]]
    assert machine.slept == [] and result.stderr == ""


@pytest.mark.parametrize(
    ("threshold", "holds"),
    [(1.0, True), (3.0, False), (0.0, False)],
    ids=["default-1.0-holds", "raised-3.0-lets-2.1-pass", "off"],
)
def test_the_threshold_is_spawn_admission_s_own(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    ran: list[list[str]],
    threshold: float,
    holds: bool,
) -> None:
    _settings(monkeypatch, busy_load_per_cpu=threshold)
    machine = Machine(monkeypatch, cpu=[BUSY, CALM])
    result = _gate(runner, "--", "make", "check")
    assert result.exit_code == 0, result.output
    assert machine.slept == ([5.0] if holds else [])
    assert fleet_service.busy_thresholds(fleet_service.settings()).load_per_cpu == threshold


def test_the_bound_is_test_gate_wait_minutes_when_wait_is_not_given(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    _settings(monkeypatch, test_gate_wait_minutes=1)
    machine = Machine(monkeypatch, cpu=[BUSY])
    result = _gate(runner, "--", "make", "check")
    assert ran == [["make", "check"]]
    assert sum(machine.slept) == 60.0 and max(machine.slept) == 5.0
    assert result.stderr.splitlines()[-1] == ANYWAY.format(bound="1m")


def test_the_lines_are_plain_words(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    """What a person reads: no traceback, no internal name, no JSON, every line one sentence
    a person can act on. Each says what holds the run and what happens next."""
    monkeypatch.setattr(os, "cpu_count", lambda: 14)
    Machine(monkeypatch, cpu=[BUSY], free=[SHORT, ROOMY])
    result = _gate(runner, "--wait", "10s", "--", "pytest", "-n", "8")
    lines = result.stderr.splitlines()
    assert lines == [
        WAITING_BOTH.format(bound="10s"),
        ANYWAY.format(bound="10s"),
        "… -n 8 lowered to -n 3: the gate runs at most 3 test workers at a time",
    ]
    for line in lines:
        assert line.startswith("… ") and "\n" not in line
        for internal in ("Signal", "verdict", "GateResult", "{", "_", "[fleet]", "workers ("):
            assert internal not in line, (internal, line)


def test_json_says_it_in_its_one_object_and_never_in_prose(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    Machine(monkeypatch, cpu=[BUSY])
    result = _gate(runner, "--wait", "10s", "--", "make", "check", json_output=True)
    assert result.exit_code == 0, result.output
    assert result.stderr == "", "under --json the object says it all"
    [line] = result.stdout.strip().splitlines()
    report = json.loads(line)
    assert report["ran"] == ["make", "check"]
    assert report["ran_while_cpu_busy"] is True
    assert report["waited_seconds"] == 10.0
    assert report["cpu"] == {
        "name": "cpu load",
        "value": "2.10 per CPU (load5 29.4 / 14)",
        "threshold": ">= 1 per CPU",
        "verdict": "busy",
    }
    assert report["workers_cap"] is None, "make is no pytest"


# --- the test-worker cap -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "expected", "lowered"),
    [
        (["pytest", "-n", "auto", "tests"], ["pytest", "-n", "3", "tests"], False),
        (["pytest", "-n", "logical"], ["pytest", "-n", "3"], False),
        (["pytest", "-n", "8", "tests/a.py"], ["pytest", "-n", "3", "tests/a.py"], True),
        (["pytest", "-n", "2"], ["pytest", "-n", "2"], False),
        (["pytest", "-n", "3"], ["pytest", "-n", "3"], False),
        (["pytest", "-n", "0"], ["pytest", "-n", "0"], False),
        (["pytest", "-n8"], ["pytest", "-n3"], True),
        (["pytest", "-nauto"], ["pytest", "-n3"], False),
        (["pytest", "-n=8"], ["pytest", "-n=3"], True),
        (["pytest", "--numprocesses", "8"], ["pytest", "--numprocesses", "3"], True),
        (["pytest", "--numprocesses=auto"], ["pytest", "--numprocesses=3"], False),
        ([".venv/bin/python", "-m", "pytest", "-n", "auto"],
         [".venv/bin/python", "-m", "pytest", "-n", "3"], False),
        (["python3.12", "-X", "dev", "-m", "pytest", "-n", "8"],
         ["python3.12", "-X", "dev", "-m", "pytest", "-n", "3"], True),
        (["python", "-mpytest", "-n", "16"], ["python", "-mpytest", "-n", "3"], True),
        ([r"C:\venv\Scripts\pytest.exe", "-n", "auto"],
         [r"C:\venv\Scripts\pytest.exe", "-n", "3"], False),
        (["/x/.venv/bin/py.test", "-q", "-n", "12", "-x"],
         ["/x/.venv/bin/py.test", "-q", "-n", "3", "-x"], True),
        (["pytest", "tests"], ["pytest", "tests"], False),
        (["pytest", "-k", "gate", "--", "-n", "8"],
         ["pytest", "-k", "gate", "--", "-n", "8"], False),
        (["pytest", "-n", "eight"], ["pytest", "-n", "eight"], False),
        (["pytest", "-n"], ["pytest", "-n"], False),
        (["pytest", "-p", "no:randomly", "-n", "8"],
         ["pytest", "-p", "no:randomly", "-n", "3"], True),
        (["pytest", "-m", "slow", "-n8"], ["pytest", "-m", "slow", "-n3"], True),
    ],
)  # fmt: skip
def test_a_pytest_run_gets_at_most_the_cap(
    command: list[str], expected: list[str], lowered: bool
) -> None:
    capped = fleet_service.cap_test_workers(command, 3, cpus=14)
    assert capped.command == expected
    assert capped.cap == 3
    assert len(capped.said) == (1 if lowered else 0)
    if lowered:
        [line] = capped.said
        assert line.endswith("lowered to -n 3: the gate runs at most 3 test workers at a time")


@pytest.mark.parametrize(
    "command",
    [
        ["make", "test", "-n", "8"],
        ["python", "script.py", "-n", "8"],
        ["python", "-c", "import pytest", "-n", "8"],
        ["python", "-m", "mypy", "-n", "8"],
        ["ruff", "check", "-n"],
        ["uv", "run", "pytest", "-n", "8"],
        [],
    ],
)
def test_a_command_that_is_not_pytest_is_untouched(command: list[str]) -> None:
    capped = fleet_service.cap_test_workers(command, 3, cpus=14, environ={})
    assert capped.command == command and capped.cap is None and capped.said == ()
    assert capped.env == {}, "nothing added to its environment either"


def test_auto_never_asks_for_more_workers_than_the_machine_has() -> None:
    assert fleet_service.cap_test_workers(["pytest", "-n", "auto"], 3, cpus=2).command == [
        "pytest",
        "-n",
        "2",
    ]
    assert fleet_service.cap_test_workers(["pytest", "-n", "auto"], 3, cpus=None).command == [
        "pytest",
        "-n",
        "3",
    ]


def test_a_cap_of_zero_is_no_cap() -> None:
    capped = fleet_service.cap_test_workers(["pytest", "-n", "8"], 0, cpus=14)
    assert capped.command == ["pytest", "-n", "8"] and capped.cap is None


def test_the_default_cap_is_the_train_rule_s_three() -> None:
    assert FleetSettings().test_gate_workers == 3


@pytest.mark.parametrize(
    ("configured", "asked", "runs", "said"),
    [
        (None, "auto", "3", False),
        (None, "8", "3", True),
        (None, "2", "2", False),
        (5, "auto", "5", False),
        (5, "8", "5", True),
        (5, "4", "4", False),
        (0, "8", "8", False),
    ],
    ids=[
        "default-auto",
        "default-8-lowered",
        "default-2-kept",
        "five-auto",
        "five-8-lowered",
        "five-4-kept",
        "zero-no-cap",
    ],
)
def test_the_gate_runs_pytest_under_the_configured_cap_and_says_a_lowering_once(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    ran: list[list[str]],
    configured: int | None,
    asked: str,
    runs: str,
    said: bool,
) -> None:
    if configured is not None:
        _settings(monkeypatch, test_gate_workers=configured)
    monkeypatch.setattr(os, "cpu_count", lambda: 14)
    Machine(monkeypatch, cpu=[CALM])
    result = _gate(runner, "--", "pytest", "-n", asked, "tests/test_x.py")
    assert result.exit_code == 0, result.output
    assert ran == [["pytest", "-n", runs, "tests/test_x.py"]]
    cap = 3 if configured is None else configured
    expected = (
        [f"… -n {asked} lowered to -n {cap}: the gate runs at most {cap} test workers at a time"]
        if said
        else []
    )
    assert result.stderr.splitlines() == expected


def test_the_gate_leaves_a_command_that_is_not_pytest_as_it_is(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    Machine(monkeypatch, cpu=[CALM])
    result = _gate(runner, "--", "make", "test", "-n", "8", json_output=True)
    assert ran == [["make", "test", "-n", "8"]]
    report = json.loads(result.stdout)
    assert report["ran"] == ["make", "test", "-n", "8"] and report["workers_cap"] is None


def test_the_json_names_the_cap_a_pytest_ran_under(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    Machine(monkeypatch, cpu=[CALM])
    result = _gate(runner, "--", "pytest", "-n", "8", json_output=True)
    report = json.loads(result.stdout)
    assert report["ran"] == ["pytest", "-n", "3"] and report["workers_cap"] == 3
    assert result.stderr == ""


def test_the_cap_reaches_the_command_the_gate_runs_not_just_the_report(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]], tmp_path: Path
) -> None:
    """The recorded run is what `subprocess.run` was handed: the command the CLI runs, with
    `-n auto` as the cap, on a machine with more CPUs than that and on one with fewer."""
    Machine(monkeypatch, cpu=[CALM])
    for cpus, runs in ((14, "3"), (2, "2")):
        monkeypatch.setattr(os, "cpu_count", lambda cpus=cpus: cpus)
        _gate(runner, "--", "python", "-m", "pytest", "-n", "auto", str(tmp_path))
        assert ran.pop() == ["python", "-m", "pytest", "-n", runs, str(tmp_path)]
    assert ran == []


@pytest.mark.parametrize(
    "command",
    [
        ["pytest", "-k", "-n 8"],
        ["pytest", "-k", "-n8"],
        ["pytest", "-W", "-n8"],
        ["pytest", "--deselect", "-n9"],
        ["python", "-m", "pytest", "-m", "-n=12", "tests"],
    ],
    ids=["k-expression", "k-word", "W-value", "deselect-value", "m-value-under-python"],
)
def test_an_option_s_value_is_never_read_as_n(command: list[str]) -> None:
    """Review of #765, 1: ``-k "-n 8"`` came back as ``-k -n3``, which changed what the run
    selects; ``-W -n8`` and ``--deselect -n9`` were rewritten too. Only a word that IS xdist's
    option is rewritten, never another option's value: the command runs as written, with no
    line about it."""
    capped = fleet_service.cap_test_workers(command, 3, cpus=14, environ={})
    assert capped.command == command
    assert capped.said == ()


def test_a_value_after_an_option_s_value_is_still_capped() -> None:
    """Control: the value is stepped over, not the rest of the line."""
    capped = fleet_service.cap_test_workers(["pytest", "-k", "-n8", "-n", "8"], 3, cpus=14)
    assert capped.command == ["pytest", "-k", "-n8", "-n", "3"]
    assert len(capped.said) == 1


@pytest.mark.parametrize(
    ("environ", "cpus", "added"),
    [
        ({}, 14, {"PYTEST_XDIST_AUTO_NUM_WORKERS": "3"}),
        ({}, 2, {"PYTEST_XDIST_AUTO_NUM_WORKERS": "2"}),
        ({"PYTEST_XDIST_AUTO_NUM_WORKERS": "6"}, 14, {}),
    ],
    ids=["the-cap", "fewer-cpus", "the-person-s-own-kept"],
)
def test_auto_from_a_config_file_is_capped_through_xdist_s_own_variable(
    environ: dict[str, str], cpus: int, added: dict[str, str]
) -> None:
    """Review of #765, 3: ``-n auto`` in ``addopts``, ``PYTEST_ADDOPTS`` or an ini file never
    reaches argv, so only xdist's ``PYTEST_XDIST_AUTO_NUM_WORKERS`` can cap it. Set to the cap
    for a gated pytest, unless the person set it already; never for a cap of 0."""
    capped = fleet_service.cap_test_workers(["pytest", "tests"], 3, cpus=cpus, environ=environ)
    assert capped.command == ["pytest", "tests"]
    assert dict(capped.env) == added
    assert fleet_service.cap_test_workers(["pytest"], 0, cpus=cpus, environ={}).env == {}


def test_the_gate_hands_the_variable_to_the_pytest_it_runs_and_to_nothing_else(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: Runs
) -> None:
    monkeypatch.delenv("PYTEST_XDIST_AUTO_NUM_WORKERS", raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 14)
    Machine(monkeypatch, cpu=[CALM])
    _gate(runner, "--", "pytest", "tests")
    _gate(runner, "--", "make", "check")
    monkeypatch.setenv("PYTEST_XDIST_AUTO_NUM_WORKERS", "6")
    _gate(runner, "--", "pytest", "tests")
    assert ran == [["pytest", "tests"], ["make", "check"], ["pytest", "tests"]]
    first, other, kept = ran.envs
    assert first is not None and first["PYTEST_XDIST_AUTO_NUM_WORKERS"] == "3"
    assert first["PATH"] == os.environ["PATH"], "the rest of the environment as it was"
    assert other is None, "make runs in the environment it had"
    assert kept is None, "the person's own setting stands"


@pytest.mark.parametrize(
    ("wait", "said"), [("7", "7s"), ("7s", "7s"), ("2m", "2m"), ("1.5", "1.5s")]
)
def test_the_bound_is_said_with_its_unit(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]], wait: str, said: str
) -> None:
    """Review of #765, 6: ``--wait 7`` read "it waits up to 7". A bare number is seconds."""
    Machine(monkeypatch, cpu=[BUSY])
    result = _gate(runner, "--wait", wait, "--", "make", "check")
    assert result.stderr.splitlines() == [
        WAITING_CPU.format(bound=said),
        ANYWAY.format(bound=said),
    ]


# --- one start at a time (the herd) --------------------------------------------------------------


def _stamp() -> float:
    folder = paths.run_dir() / "locks"
    return float((folder / fleet_service.GATE_START_STAMP).read_text(encoding="ascii"))


def test_two_gates_waiting_on_the_cpu_never_start_together_when_it_frees(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    """Review of #765, 5: every gate waiting on a busy machine reads the same lagging load5,
    and when it dipped they all started at once. Two gates wait from the same moment; the
    reading frees for both 5 s later. The first starts then; the second, reading the same
    calm machine, waits its turn, says so once, and starts one interval later, so the
    first's load can show before it does."""
    machine = Machine(monkeypatch, cpu=[BUSY, CALM])
    first = _gate(runner, "--", "make", "first")
    first_slept, first_start = list(machine.slept), _stamp()
    machine.clock, machine.slept, machine.cpu = 0.0, [], [BUSY, CALM]  # the same moment
    second = _gate(runner, "--", "make", "second")
    assert first.exit_code == 0 and second.exit_code == 0, (first.output, second.output)
    assert ran == [["make", "first"], ["make", "second"]]
    assert first_slept == [5.0] and first_start == WALL0 + 5.0
    assert machine.slept == [5.0, 5.0], "the second's turn came one interval after the first"
    assert _stamp() - first_start == fleet_service.GATE_POLL_SECONDS
    assert first.stderr.splitlines() == [WAITING_CPU.format(bound="15m")]
    assert second.stderr.splitlines() == [WAITING_CPU.format(bound="15m"), TURN]


def test_a_gate_waits_its_turn_only_for_what_is_left_of_the_interval(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    machine = Machine(monkeypatch, cpu=[CALM])
    _gate(runner, "--", "make", "first")
    machine.clock += 1.5
    second = _gate(runner, "--", "make", "second")
    assert second.exit_code == 0
    assert machine.slept == [3.5]
    assert second.stderr.splitlines() == [TURN]


def test_the_bound_wins_over_the_turn(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    machine = Machine(monkeypatch, cpu=[CALM])
    _gate(runner, "--", "make", "first")
    second = _gate(runner, "--wait", "2s", "--", "make", "second")
    assert second.exit_code == 0 and ran == [["make", "first"], ["make", "second"]]
    assert machine.slept == [2.0], "no further than its bound"
    assert _stamp() == WALL0 + 2.0, "and its start is the one the next gate waits on"


def test_a_gate_with_no_command_takes_no_turn(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]]
) -> None:
    machine = Machine(monkeypatch, cpu=[CALM])
    assert _gate(runner).exit_code == 0
    assert _gate(runner, "--", "make", "check").exit_code == 0
    assert machine.slept == [], "a check that starts nothing holds nothing back"


@pytest.mark.parametrize("why", ["cpu-checks-off", "lock-refused", "stamp-unreadable"])
def test_the_turn_never_holds_a_run_on_itself(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, ran: list[list[str]], why: str
) -> None:
    """With the CPU checks turned off there is nothing to stagger on; a lock or a stamp that
    cannot be had lets the run start rather than hold it."""
    machine = Machine(monkeypatch, cpu=[CALM])
    if why == "cpu-checks-off":
        _settings(monkeypatch, busy_load_per_cpu=0.0)
    elif why == "lock-refused":

        def refused(*_args: object, **_kwargs: object) -> object:
            raise TimeoutError("held by another process")

        monkeypatch.setattr(fleet_service, "holding", refused)
    _gate(runner, "--", "make", "first")
    if why == "stamp-unreadable":
        (paths.run_dir() / "locks" / fleet_service.GATE_START_STAMP).write_text(
            "not a time", encoding="ascii"
        )
    second = _gate(runner, "--", "make", "second")
    assert second.exit_code == 0 and len(ran) == 2
    assert machine.slept == [] and second.stderr == ""
