"""AD1: spawning when the machine is busy.

The owner pressed Spawn in the app's Spawn dialog on a busy machine and got a red wall of text
naming settings, an ISO time and a retry five minutes out, with nothing to press that would
help: the hold answered every press from a reading over three minutes old. Now:

- a PERSON's press (the dialog's Spawn, ``fleet.PersonsPress``) reads the machine afresh,
  never a hold's reading, and is held in two plain lines with the numbers dim under them,
  beside *Spawn anyway*;
- *Spawn anyway* starts the agent over auto admission's hold and no other refusal, logged as
  the person's choice, and nothing an agent can reach asks for it;
- an AGENT's held spawn (the CLI's path) waits at most 15 s: the reading it is answered by is
  at most 15 s old, and its retry at most 15 s out.

Driven as ``tests/test_fleet_auto_admission.py`` drives auto admission (the fleet suite's
fixtures, its in-memory tmux, the probes faked), and the dialog as ``tests/test_ui_spawn.py``
opens it, over the real ``fleet.spawn``.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import typer
from rich.text import Text
from textual.pilot import Pilot
from textual.widgets import Button, Static, Switch
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui import spawn as spawn_ui
from aisquare.cli.ui.spawn import SpawnDialog
from aisquare.core import load, paths
from aisquare.core import tmux as tmux_core
from aisquare.core.config import FleetSettings, load_config
from aisquare.core.store import store_session
from aisquare.core.tmux import Completed
from aisquare.models import ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import project as project_service
from tests import test_fleet_auto_admission as admission_suite
from tests import test_fleet_service as fleet_suite
from tests.test_fleet_auto_admission import NOW, Machine
from tests.test_fleet_service import FakeTmux, _coder, _settings
from tests.test_ui_spawn import Host, note, settle
from tests.ui_workers import released, settle_until_held

tmux = fleet_suite.tmux
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project
plain_project = fleet_suite.plain_project
# A person's own busy_hold_minutes = 5 saved, as the admission file's tests run (0.10.5 made
# the default 15 s): the burst guard's window is then 5 minutes, and AD1 still holds an
# agent's spawn for 15 s at most. Autouse, for every test that drives the machine.
five_minute_hold = admission_suite.five_minute_hold

SRC = Path(__file__).resolve().parents[1] / "src" / "aisquare"
LOG = "admission.jsonl"
ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch) -> Machine:
    return Machine(monkeypatch)


@pytest.fixture
def now(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    """``fleet``'s clock, moved by a test: ``now[0]``."""
    at = [NOW]
    monkeypatch.setattr(fleet_service, "_now", lambda: at[0])
    return at


@pytest.fixture(autouse=True)
def no_nudges(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fleet_service, "nudge_manager", lambda *a, **k: True)


@pytest.fixture(autouse=True)
def no_real_tmux(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The in-memory tmux answers the fleet; nothing here reaches a real tmux server."""
    ran: list[tuple[str, ...]] = []

    def record(argv: Sequence[str], stdin: bytes | None) -> Completed:
        ran.append(tuple(argv))
        return Completed(1, "", "no server running (a test addresses no real fleet)\n")

    monkeypatch.setattr(tmux_core, "_tmux", record)
    yield
    assert [argv for argv in ran if "-V" not in argv] == [], ran[:2]


def _press(*, anyway: bool = False) -> fleet_service.PersonsPress:
    return fleet_service.PersonsPress(anyway=anyway, via=spawn_ui.PRESSED_VIA)


def _at_the_floor(project: ProjectInfo) -> None:
    """Three agents, admitted below the floor however busy the machine is."""
    for _ in range(3):
        _coder(project)


def _log() -> list[dict[str, Any]]:
    path = paths.aisquare_home() / "fleet" / LOG
    if not path.is_file():
        return []
    return [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines()]


def _live(project: ProjectInfo) -> list[str]:
    with store_session() as store:
        return [a.label for a in store.fleet_agents(project.id, live_only=True)]


# --- a person's press: a fresh reading, plain words ------------------------------------------


def test_a_persons_press_reads_the_machine_afresh_inside_an_agents_hold(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    """An agent's spawn inside the hold is answered by the hold, without a probe; the person's
    press seconds later reads the machine itself, which has calmed, and spawns. A person's
    saved busy_hold_minutes (5 here) changes nothing for a press."""
    assert load_config().fleet.busy_hold_minutes == 5
    machine.busy()
    _at_the_floor(project)
    with pytest.raises(fleet_service.CapacityRefused):
        _coder(project)
    machine.calm()
    now[0] = NOW + timedelta(seconds=5)
    asked = machine.probes
    with pytest.raises(fleet_service.CapacityRefused):
        _coder(project)  # an agent's retry: the hold answers
    assert machine.probes == asked, "the agent's retry was answered by the hold"
    receipt = fleet_service.spawn(project, "coder", worktree=False, press=_press())
    assert machine.probes == asked + 1, "the press read the machine itself"
    assert receipt.agent.label == "coder-4"
    assert fleet_service.holds() == [], "calm at the press: the hold is forgotten"


@pytest.mark.parametrize(
    ("make_busy", "headline", "number"),
    [
        (Machine.busy, "This computer is busy right now", "3.86 per CPU"),
        (
            lambda m: setattr(m, "pressure", "warn"),
            "This computer is short on memory right now",
            "warn",
        ),
        (lambda m: setattr(m, "thermal", 2), "This computer is running hot right now", "heavy"),
    ],
    ids=["load", "memory", "thermal"],
)
def test_a_held_press_is_said_in_plain_words_with_the_numbers_apart(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    make_busy: Any,
    headline: str,
    number: str,
) -> None:
    """What is going on, what another agent would do, and the numbers on a line of their own:
    no setting's name, no clock time, no retry."""
    make_busy(machine)
    _at_the_floor(project)
    with pytest.raises(fleet_service.BusyHeld) as held:
        fleet_service.spawn(project, "coder", worktree=False, press=_press())
    name = project_service.display_name(project)
    said = held.value
    assert said.code == "capacity_busy" and said.retry_at is None and said.kind == "busy"
    assert said.headline == f"{headline}, and {name} already has 3 agents running."
    assert said.consequence == "Another agent may slow everything down."
    assert str(said) == f"{said.headline} {said.consequence}"
    assert number in said.details and "3 running" in said.details, said.details
    assert "load5" not in said.details, "the per-CPU figure alone"
    assert "the first 3 always start" in said.details
    for words in (str(said), said.details):
        for setting in ("busy_floor", "max_agents", "busy_", "[fleet]", "retry", "watch"):
            assert setting not in words, (setting, words)
        assert not ISO_TIME.search(words), words
    assert len(tmux.spawned) == 3, "nothing started"


def test_a_press_held_by_the_burst_guard_is_said_plainly_too(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    """A calm machine whose project just started its burst: the person reads why another one
    now is a risk the load cannot show yet."""
    for _ in range(5):
        _coder(project)
    with pytest.raises(fleet_service.BusyHeld) as held:
        fleet_service.spawn(project, "coder", worktree=False, press=_press())
    said = held.value
    assert said.kind == "burst" and said.retry_at is None
    name = project_service.display_name(project)
    assert said.headline == f"{name} already has 5 agents running, and 2 of them only just started."
    assert "busy_burst" not in str(said) and "retry" not in str(said)
    assert "2 started in the last 5 min past the first 3" in said.details


# --- Spawn anyway: the person's choice, over the hold alone ----------------------------------


def test_spawn_anyway_starts_the_agent_over_the_hold_and_logs_the_persons_choice(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    machine.busy()
    _at_the_floor(project)
    receipt = fleet_service.spawn(project, "coder", worktree=False, press=_press(anyway=True))
    assert receipt.agent.label == "coder-4" and len(_live(project)) == 4
    assert any(n.startswith("started anyway, as you chose") for n in receipt.notes), receipt.notes
    [line] = [row for row in _log() if row["outcome"] == "spawn_anyway"]
    assert (line["who"], line["via"], line["kind"]) == ("person", spawn_ui.PRESSED_VIA, "busy")
    assert (line["project"], line["live"], line["busy_floor"]) == (project.id, 3, 3)
    assert "cpu load 3.86 per CPU" in line["signal"]
    assert line["at"] == NOW.isoformat(timespec="seconds")
    assert (line["agent"], line["label"]) == (receipt.agent.id, "coder-4")
    # The hold keeps its purpose: an agent's spawn is still held.
    with pytest.raises(fleet_service.CapacityRefused) as agents:
        _coder(project)
    assert not isinstance(agents.value, fleet_service.BusyHeld)
    assert "is held, nothing started" in str(agents.value)


def test_spawn_anyway_starts_the_agent_over_the_burst_guard(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    for _ in range(5):
        _coder(project)
    receipt = fleet_service.spawn(project, "coder", worktree=False, press=_press(anyway=True))
    assert receipt.agent.label == "coder-6"
    [line] = [row for row in _log() if row["outcome"] == "spawn_anyway"]
    assert line["kind"] == "burst" and line["signal"].startswith("burst:")


@pytest.mark.parametrize(
    "case",
    [
        "max_agents_per_project",
        "max_agents_total",
        "min_free_mb",
        "memory pressure critical",
        "a group's max_agents",
        "an account that cannot run",
        "an unknown role",
        "a second manager",
        "a worktree in a folder that is not a repository",
    ],
)
def test_every_other_refusal_still_refuses_under_spawn_anyway(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    plain_project: ProjectInfo,
    tmp_path: Path,
    machine: Machine,
    now: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    """*Spawn anyway* overrides auto admission's hold alone: the hard caps the person set, the
    memory floor, an account, a role and a project still refuse, busy machine or not."""
    machine.busy()
    _at_the_floor(project)
    target, role = project, "coder"
    extra: dict[str, Any] = {"worktree": False}
    code: str | None = None
    if case == "max_agents_per_project":
        _settings(monkeypatch, max_agents_per_project=3)
        code = "capacity_project"
    elif case == "max_agents_total":
        _settings(monkeypatch, max_agents_total=3)
        code = "capacity_fleet"
    elif case == "min_free_mb":
        machine.available_mb = 100
        code = "capacity_memory"
    elif case == "memory pressure critical":
        machine.pressure = "critical"
        code = "capacity_memory"
    elif case == "a group's max_agents":
        from aisquare.services import parent as parent_service

        monkeypatch.setattr(parent_service, "cap_refusal", lambda store, pid: "at max_agents")
        code = "capacity_group"
    elif case == "an account that cannot run":
        extra["account"] = "97"
    elif case == "an unknown role":
        role = "no-such-role"
    elif case == "a second manager":
        fleet_service.spawn(project, "manager")
        role = "manager"
    else:
        target, extra = plain_project, {"worktree": True}
    started = len(tmux.spawned)
    with pytest.raises(fleet_service.FleetError):
        # Without it: this refusal, or (for one asked after auto admission) the hold.
        fleet_service.spawn(target, role, **extra, press=_press())
    with pytest.raises(fleet_service.FleetError) as refused:
        fleet_service.spawn(target, role, **extra, press=_press(anyway=True))
    assert not isinstance(refused.value, fleet_service.BusyHeld), str(refused.value)
    if code is not None:
        assert getattr(refused.value, "code", None) == code, str(refused.value)
    assert len(tmux.spawned) == started, "nothing started"
    assert not [row for row in _log() if row["outcome"] == "spawn_anyway"]


def test_spawn_anyway_still_meets_the_ergo_slots_refusal(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Past the hold, the spawn goes on to every later refusal: an Anthropic model asked of
    an Amazon Ergo slot is refused in Ergo's words, before a window opens."""
    from aisquare.core import claude_accounts as accounts_core
    from tests.test_ergo_provider import _ergo_marked
    from tests.test_fleet_service import _two_slots_with_usage

    _two_slots_with_usage(monkeypatch, work=10, personal=10)
    ergo = _ergo_marked(next(one for one in accounts_core.managed_accounts() if one.slot == 2))
    machine.busy()
    _at_the_floor(project)
    started = len(tmux.spawned)
    with pytest.raises(fleet_service.FleetError) as refused:
        fleet_service.spawn(
            project,
            "coder",
            worktree=False,
            account=str(ergo.slot),
            model="claude-opus-5-5",
            press=_press(anyway=True),
        )
    assert "Amazon Ergo" in str(refused.value), str(refused.value)
    assert len(tmux.spawned) == started


# --- nothing an agent can reach asks for it --------------------------------------------------


def _every_command(command: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[Any, Any]]:
    """Every command under ``command`` (typer's own click), with its path of names."""
    yield path, command
    for name, sub in (getattr(command, "commands", None) or {}).items():
        yield from _every_command(sub, (*path, name))


def test_spawn_anyway_is_reachable_from_the_dialog_alone(tmp_path: Path) -> None:
    """No command of the CLI (``rlx``, ``aisquare``: one app, the board's ``task``, ``note``
    and ``fleet tell`` among it) takes an option or argument for it; no setting holds it; no
    environment variable is read for it; and the one place in the source that asks for it is
    the app's Spawn dialog, whose button it is."""
    root = typer.main.get_command(app)
    commands = list(_every_command(root))
    reached = {path for path, _ in commands}
    assert {("fleet", "spawn"), ("fleet", "tell"), ("task", "claim"), ("note",)} <= reached, (
        "the scan reaches the agents' commands"
    )
    for path, command in commands:
        for param in command.params:
            named = " ".join([param.name or "", *getattr(param, "opts", ())]).lower()
            helped = (getattr(param, "help", "") or "").lower()
            assert "anyway" not in named and param.name != "press", (path, named)
            assert "spawn anyway" not in helped, (path, helped)
    assert not [name for name in FleetSettings.model_fields if "anyway" in name]
    asked_for_it: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        where = path.relative_to(SRC).as_posix()
        assert not re.search(r"environ[^\n]*ANYWAY|getenv\([^)]*ANYWAY", text, re.I), where
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name == "PersonsPress" and any(k.arg == "anyway" for k in node.keywords):
                asked_for_it.append(where)
    assert asked_for_it == ["cli/ui/spawn.py"], asked_for_it
    # And there it is a button of the dialog.
    source = (SRC / "cli" / "ui" / "spawn.py").read_text(encoding="utf-8")
    assert 'Button("Spawn anyway", id="spawn-anyway")' in source


# --- an agent's held spawn: 15 s at most ------------------------------------------------------


def test_an_agents_held_spawn_reads_at_most_15_s_old_and_retries_at_most_15_s_out(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    """With a person's ``busy_hold_minutes = 5`` saved, an agent's held spawn is still told to
    retry in 15 s, is answered by the hold for at most 15 s, and then by the probes again."""
    assert load_config().fleet.busy_hold_minutes == 5
    machine.busy()
    _at_the_floor(project)
    with pytest.raises(fleet_service.CapacityRefused) as held:
        _coder(project)
    assert held.value.retry_at is not None
    assert held.value.retry_at - NOW <= timedelta(seconds=15)
    assert str(held.value).endswith("; retry in 15 s"), str(held.value)
    [hold] = fleet_service.holds()
    assert hold.until - hold.held_at <= timedelta(seconds=15)
    asked = machine.probes
    now[0] = NOW + timedelta(seconds=14)
    with pytest.raises(fleet_service.CapacityRefused, match=r"read 14 s ago; retry in 1 s$"):
        _coder(project)
    assert machine.probes == asked
    machine.calm()
    now[0] = NOW + timedelta(seconds=15)
    assert _coder(project).label == "coder-4", "15 s on: the probes answer, and it is calm"
    assert machine.probes == asked + 1


def test_a_hold_an_older_build_wrote_for_minutes_answers_for_15_s_at_most(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    """The owner's hold, as 0.10.4 wrote it: five minutes. Read now, it ends 15 s after it
    began, so an agent's retry 20 s on is answered by the machine, not by that reading."""
    _at_the_floor(project)
    old = {
        "held_at": NOW.isoformat(),
        "until": (NOW + timedelta(minutes=5)).isoformat(),
        "signal": "cpu load 1.98 per CPU (load5 27.7 / 14), busy at >= 1 per CPU",
        "project": "THEIA",
        "kind": "busy",
    }
    with store_session() as store:
        store.set_meta("fleet:busy_hold:" + project.id, json.dumps(old))
    [hold] = fleet_service.holds()
    assert hold.until == NOW + timedelta(seconds=15)
    now[0] = NOW + timedelta(seconds=20)
    assert _coder(project).label == "coder-4", "calm, read now"


def test_an_agents_spawn_held_by_the_burst_guard_retries_in_15_s_and_is_counted_again(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    """The manager's own case (the contract's ADDED section): a calm machine, five agents,
    two of them just started. The sixth, an agent's, is told to retry in 15 s, not in
    minutes, with no setting to edit; retried then, the admits are counted again and it is
    held again; once the oldest admit ages out of the window, it starts. The guard still
    admits two per window."""
    _at_the_floor(project)
    now[0] = NOW + timedelta(minutes=1)
    _coder(project)
    _coder(project)
    now[0] = NOW + timedelta(minutes=2)
    with pytest.raises(fleet_service.CapacityRefused) as held:
        _coder(project)
    message = str(held.value)
    assert held.value.retry_at == now[0] + timedelta(seconds=15)
    assert message.endswith("burst of spawns; retry in 15 s"), message
    assert "[fleet]" not in message and message.count("retry") == 1, message
    [hold] = fleet_service.holds()
    assert hold.burst and hold.until == now[0] + timedelta(seconds=15)
    now[0] += timedelta(seconds=15)
    with pytest.raises(fleet_service.CapacityRefused) as again:
        _coder(project)
    assert again.value.retry_at == now[0] + timedelta(seconds=15), "counted again, held again"
    now[0] = NOW + timedelta(minutes=6)  # the first admit is five minutes old
    assert _coder(project).label == "coder-6"
    assert len(tmux.spawned) == 6


def test_setting_the_busy_hold_says_agents_still_wait_15_s_at_most() -> None:
    """``rlx config set fleet.busy_hold_minutes 5`` (0.10.5's way to keep the old hold) says
    what it now changes: how long a burst counts, never how long an agent waits."""
    result = CliRunner().invoke(app, ["config", "set", "fleet.busy_hold_minutes", "5"])
    assert result.exit_code == 0, result.output
    said = " ".join(result.stdout.split())
    assert "Agents held while the machine is busy still wait 15 s at most" in said, said
    assert "how long a burst of new agents counts (5 min)" in said, said
    assert "never longer" in said, said
    shorter = CliRunner().invoke(app, ["config", "set", "fleet.busy_hold_minutes", "0.1"])
    assert "counts (6 s)" in " ".join(shorter.stdout.split()), shorter.output


def test_the_clis_json_says_a_retry_15_s_out(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine.busy()
    _at_the_floor(project)
    monkeypatch.chdir(project.root)
    result = CliRunner().invoke(app, ["--json", "fleet", "spawn", "coder", "--no-worktree"])
    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    retry = (NOW + timedelta(seconds=15)).isoformat(timespec="seconds")
    assert (payload["error"], payload["hint"]) == ("capacity_busy", f"retry_at {retry}")
    assert "max_agents_per_project" not in payload["detail"], payload["detail"]
    assert payload["detail"].count("retry") == 1, payload["detail"]


# --- the dialog --------------------------------------------------------------------------------


def _drive(project: ProjectInfo, scenario: Any) -> tuple[Any, Host]:
    import asyncio

    async def run() -> tuple[Any, Host]:
        host = Host(project)
        async with host.run_test(size=(120, 50)) as pilot:
            await settle(pilot)
            dialog = host.screen
            assert isinstance(dialog, SpawnDialog)
            dialog.query_one("#spawn-worktree", Switch).value = False
            await settle(pilot)
            return await scenario(pilot, host, dialog), host

    return asyncio.run(run())


def _anyway(dialog: SpawnDialog) -> Button:
    return dialog.query_one("#spawn-anyway", Button)


def _status_styles(dialog: SpawnDialog) -> list[str]:
    content = dialog.query_one("#spawn-status", Static).content
    assert isinstance(content, Text), content
    return [str(content.style), *(str(span.style) for span in content.spans)]


async def _press_spawn(pilot: Pilot[Any], dialog: SpawnDialog, selector: str) -> None:
    await released(pilot, dialog.query_one(selector, Button))
    await pilot.click(selector)
    await settle(pilot)


def test_the_dialog_shows_the_plain_hold_and_spawn_anyway_and_spawn_checks_again(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owner's case through the real spawn: held, the dialog says so in two plain lines,
    the numbers dim under them, and offers *Spawn anyway*. A second *Spawn* reads the machine
    again (the reader is asked twice, inside the 15 s an agent's hold would answer for): still
    busy, the same words with the new numbers; calmer, it spawns."""
    reads: list[load.Reading] = []
    real_read = load.read

    def reader(thresholds: load.Thresholds) -> load.Reading:
        reading = real_read(thresholds)
        reads.append(reading)
        return reading

    machine.busy()
    _at_the_floor(project)
    monkeypatch.setattr(load, "read", reader)  # from here, the dialog's presses alone
    name = project_service.display_name(project)

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> list[Any]:
        assert not _anyway(dialog).display, "no hold yet: no Spawn anyway"
        await _press_spawn(pilot, dialog, "#spawn-submit")
        first = [note(dialog, "#spawn-status"), note(dialog, "#spawn-busy-details")]
        styles = _status_styles(dialog)
        shown_anyway = _anyway(dialog).display and not _anyway(dialog).disabled
        machine.load5 = 28.0  # 2.00 per CPU: still busy, a new number
        now[0] = NOW + timedelta(seconds=3)
        await _press_spawn(pilot, dialog, "#spawn-submit")
        second = [note(dialog, "#spawn-status"), note(dialog, "#spawn-busy-details")]
        machine.calm()
        now[0] = NOW + timedelta(seconds=6)
        await _press_spawn(pilot, dialog, "#spawn-submit")
        await settle_until_held(pilot.app, lambda: bool(host.results), what="the receipt")
        return [first, styles, shown_anyway, second, list(host.results)]

    (first, styles, shown_anyway, second, results), _ = _drive(project, scenario)
    status, details = first
    assert status == (
        f"This computer is busy right now, and {name} already has 3 agents running.\n"
        "Another agent may slow everything down."
    )
    assert details is not None and "3.86 per CPU" in details and "3 running" in details
    assert not any("red" in style for style in styles), styles
    assert shown_anyway
    assert second[0] == status and second[1] is not None and "2.00 per CPU" in second[1]
    assert len(reads) == 3, "every press read the machine"
    [receipt] = results
    assert isinstance(receipt, fleet_service.SpawnReceipt) and receipt.agent.label == "coder-4"
    assert not [row for row in _log() if row["outcome"] == "spawn_anyway"]


def test_spawn_anyway_in_the_dialog_spawns_over_the_hold_and_logs_it(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    machine.busy()
    _at_the_floor(project)

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> list[Any]:
        await _press_spawn(pilot, dialog, "#spawn-submit")
        assert _anyway(dialog).display
        await _press_spawn(pilot, dialog, "#spawn-anyway")
        await settle_until_held(pilot.app, lambda: bool(host.results), what="the receipt")
        return list(host.results)

    [receipt], _ = _drive(project, scenario)
    assert isinstance(receipt, fleet_service.SpawnReceipt) and receipt.agent.label == "coder-4"
    [line] = [row for row in _log() if row["outcome"] == "spawn_anyway"]
    assert (line["who"], line["via"], line["live"]) == ("person", spawn_ui.PRESSED_VIA, 3)


def test_a_refusal_that_is_no_hold_offers_no_spawn_anyway(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hard cap is said as before, in the status line, with no *Spawn anyway* beside it."""
    machine.busy()
    _at_the_floor(project)
    _settings(monkeypatch, max_agents_per_project=3)

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> list[Any]:
        await _press_spawn(pilot, dialog, "#spawn-submit")
        return [note(dialog, "#spawn-status"), _anyway(dialog).display]

    (status, anyway), _ = _drive(project, scenario)
    assert status is not None and "max_agents_per_project = 3" in status
    assert anyway is False
