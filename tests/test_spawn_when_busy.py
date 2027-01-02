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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import typer
from rich.text import Text
from textual.pilot import Pilot
from textual.widgets import Button, RadioButton, Select, Static, Switch
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui import spawn as spawn_ui
from aisquare.cli.ui.spawn import SpawnDialog
from aisquare.core import load, paths
from aisquare.core import tmux as tmux_core
from aisquare.core.config import FleetSettings, load_config
from aisquare.core.ids import new_agent_id
from aisquare.core.store import store_session
from aisquare.core.tmux import Completed, WindowInfo
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import project as project_service
from aisquare.services import settings as settings_service
from tests import test_fleet_auto_admission as admission_suite
from tests import test_fleet_service as fleet_suite
from tests import test_ui_spawn as ui_spawn_suite
from tests.test_fleet_auto_admission import NOW, Machine
from tests.test_fleet_service import FakeTmux, _coder, _settings
from tests.test_ui_spawn import HandOffRecorder, Host, note, settle, teammate
from tests.ui_workers import released, settle_page, settle_until_held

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
    # A level busy from itself says it once (tester's early note, NIT 2): never "warn, busy
    # from warn"; a load still says where busy begins.
    reading = said.details.split(" · ")[0]
    assert reading.count(number) == 1, reading
    assert ("busy from" in reading) == (number == "3.86 per CPU"), reading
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


PERSONS_BUTTONS = {
    "cli/ui/spawn.py",  # the Spawn dialog's Spawn, and its Spawn anyway
    "cli/ui/busy_hold.py",  # Spawn anyway where the dialog cannot say a hold
    "cli/ui/views/agent.py",  # an agent's Restart and Resume, its header's and its menu's
    "cli/ui/adopt_picker.py",  # Accounts, Adopt a conversation
    "cli/ui/views/tmux_page.py",  # Settings, tmux, Adopt
    "cli/ui/views/settings_hub.py",  # Settings, Fleet, Restart all and Resume all
    "cli/ui/views/project.py",  # a project's Spawn manager, and Bossman's tab
    "cli/ui/app.py",  # a card's Resume agents
    "cli/ui/manager_dialogs.py",  # Add manager, which only a person decides
}
"""The modules a person's press is built in: the app's own buttons, and nothing else."""
ANYWAY_BUTTONS = {"cli/ui/spawn.py", "cli/ui/busy_hold.py"}
"""Those whose press can ask for *Spawn anyway*: the buttons of that name alone."""
NEVER_HELD = {"cli/ui/views/project.py"}
"""Auto admission holds no manager; a card's Resume agents is held as little, and shares its
module with an agent menu's Restart, which is."""


def _presses_built(text: str) -> list[tuple[int, bool]]:
    """Every ``PersonsPress`` built in ``text`` (a module's source), however it is named, with
    its line and whether it can ask for *Spawn anyway*: any argument but ``via`` and
    ``ends_unlisted`` (``anyway=``, positional, ``**`` spread), or a ``replace(..., anyway=...)``
    of one. ``ends_unlisted`` is the yes to another question (HM1: closing the window an agent
    still runs in), and passes no hold."""
    found: list[tuple[int, bool]] = []
    for node in ast.walk(ast.parse(text)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name == "PersonsPress":
            anyway = bool(node.args) or any(
                k.arg not in ("via", "ends_unlisted") for k in node.keywords
            )
            found.append((node.lineno, anyway))
        elif name == "replace" and any(k.arg == "anyway" for k in node.keywords):
            found.append((node.lineno, True))
    return found


def test_the_scan_finds_a_press_built_any_way() -> None:
    """Review of AD1, finding 5: the scan read ``PersonsPress(anyway=...)`` alone, so a
    ``PersonsPress(True)``, a plain ``PersonsPress()`` or a ``replace`` on an agent's path
    passed it."""
    assert _presses_built("fleet_service.PersonsPress(True)") == [(1, True)]
    assert _presses_built("PersonsPress()") == [(1, False)]
    assert _presses_built("x = 1\nPersonsPress(via='rlx app')") == [(2, False)]
    assert _presses_built("PersonsPress(via='rlx app', ends_unlisted=True)") == [(1, False)]
    assert _presses_built("PersonsPress(ends_unlisted=True, anyway=True)") == [(1, True)]
    assert _presses_built("PersonsPress(**asked)") == [(1, True)]
    assert _presses_built("PersonsPress(anyway=False)") == [(1, True)]
    assert _presses_built("dataclasses.replace(press, anyway=True)") == [(1, True)]
    assert _presses_built("replace(row, label='x'); fleet.spawn(p, 'coder', press=press)") == []


def test_spawn_anyway_is_reachable_from_the_apps_buttons_alone(tmp_path: Path) -> None:
    """No command of the CLI (``rlx``, ``aisquare``: one app, the board's ``task``, ``note``
    and ``fleet tell`` among it) takes an option or argument for it; no setting holds it; no
    environment variable is read for it. A person's press is built by the app's own spawn
    buttons alone (the Spawn dialog, an agent's Restart and Resume, the two Adopts, Restart all
    and Resume all, Spawn manager), and one that can ask for *Spawn anyway* by the buttons of
    that name alone. Each of them says a hold, where one can be, and asks about a project's
    own code."""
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
    built: dict[str, list[tuple[int, bool]]] = {}
    offered: list[str] = []
    restarts: list[str] = []  # a hold said by the agent view's own words for one
    asks: list[str] = []  # a press meets the question about a project's own code: all do
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        where = path.relative_to(SRC).as_posix()
        assert not re.search(r"environ[^\n]*ANYWAY|getenv\([^)]*ANYWAY", text, re.I), where
        if found := _presses_built(text):
            built[where] = found
        if "offer_spawn_anyway(" in text and not where.endswith("busy_hold.py"):
            offered.append(where)
        if "said_held_restart(" in text:
            restarts.append(where)
        if where in PERSONS_BUTTONS and re.search(
            r"\b(ask_and_press_again|ask_and_start_the_rest)\(", text
        ):
            asks.append(where)
    assert set(built) == PERSONS_BUTTONS, built
    assert {where for where, found in built.items() if any(a for _, a in found)} == (
        ANYWAY_BUTTONS
    ), built
    held = PERSONS_BUTTONS - ANYWAY_BUTTONS - NEVER_HELD
    assert {*offered, *restarts} == held, (offered, restarts)
    assert set(asks) == PERSONS_BUTTONS - {"cli/ui/busy_hold.py"}, asks
    # And there it is a button of that name.
    for where, button in (
        ("cli/ui/spawn.py", '"Spawn anyway",\n                        armed_label='),
        ("cli/ui/busy_hold.py", 'Button("Spawn anyway", id="busy-hold-anyway")'),
    ):
        assert button in (SRC / where).read_text(encoding="utf-8"), where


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


@pytest.mark.parametrize(
    ("minutes", "span"),
    [("0.0001", "1 s"), ("0.33", "20 s"), ("0.999", "1 min"), ("2.33333", "2.3 min")],
)
def test_the_busy_hold_help_rounds_its_span_as_a_person_says_it(minutes: str, span: str) -> None:
    """Tester's early note, NIT 3: ``0.0001`` said "(0.006 s)"."""
    said = settings_service.what_it_changes("fleet.busy_hold_minutes", minutes)
    assert said is not None and f"counts ({span})," in said, said


def test_setting_the_busy_hold_to_0_says_the_burst_guard_is_off_and_it_is(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tester's early note, NIT 3: ``0`` said "a burst of new agents counts (0 s)". It says what
    0 does, and does it: a held agent's retry reads the machine again at once, and a calm
    project above the floor is never held by the burst guard."""
    result = CliRunner().invoke(app, ["config", "set", "fleet.busy_hold_minutes", "0"])
    assert result.exit_code == 0, result.output
    said = " ".join(result.stdout.split())
    assert "may try again at once, and each try reads the machine again" in said, said
    assert "the burst guard is off" in said and "(0 s)" not in said, said
    _settings(monkeypatch, busy_hold_minutes=0.0)
    machine.busy()
    _at_the_floor(project)
    probes = machine.probes
    with pytest.raises(fleet_service.CapacityRefused) as held:
        fleet_service.spawn(project, "coder", worktree=False, spawned_by="agt_some_manager")
    assert held.value.retry_at is not None and held.value.retry_at <= now[0], "at once"
    with pytest.raises(fleet_service.CapacityRefused):
        fleet_service.spawn(project, "coder", worktree=False, spawned_by="agt_some_manager")
    assert machine.probes == probes + 2, "the retry read the machine again"
    machine.calm()
    for _ in range(4):  # busy_burst 2 a window; a window of 0 counts none
        fleet_service.spawn(project, "coder", worktree=False, spawned_by="agt_some_manager")
    assert len(_live(project)) == 7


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


# --- review of AD1, round 2: every way in, races, the clock, the burst -----------------------


def _anyways() -> list[dict[str, Any]]:
    return [row for row in _log() if row["outcome"] == "spawn_anyway"]


def test_continue_from_fork_carries_the_press_to_the_forks_admission(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    """The dialog's Continue from, Fork (``hand_off`` to ``spawn``): held in a person's words,
    and with Spawn anyway started over the hold, logged as the dialog's."""
    machine.busy()
    _at_the_floor(project)
    with pytest.raises(fleet_service.BusyHeld) as held:
        fleet_service.hand_off(project, "coder-1", press=_press())
    assert held.value.kind == "busy" and len(tmux.spawned) == 3
    receipt = fleet_service.hand_off(project, "coder-1", press=_press(anyway=True))
    assert len(_live(project)) == 4
    [line] = _anyways()
    assert (line["via"], line["agent"]) == (spawn_ui.PRESSED_VIA, receipt.started.agent.id)


def test_continue_from_take_over_carries_the_press_to_the_restart(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    """Take over an exited teammate (``hand_off`` to ``restart`` to ``_respawn``): its start is
    admitted as a new one, held in a person's words, and Spawn anyway restarts it."""
    for _ in range(4):
        _coder(project)  # calm: the floor's three, and one of the burst
    with store_session() as store:
        [gone] = [a for a in store.fleet_agents(project.id, live_only=True) if a.label == "coder-4"]
    tmux.die(gone.pane_id, 0)
    machine.busy()
    with pytest.raises(fleet_service.BusyHeld) as held:
        fleet_service.hand_off(project, "coder-4", mode="take_over", press=_press())
    assert held.value.kind == "busy" and "retry" not in str(held.value)
    started = len(tmux.spawned)
    receipt = fleet_service.hand_off(
        project, "coder-4", mode="take_over", press=_press(anyway=True)
    )
    assert len(tmux.spawned) == started + 1
    [line] = _anyways()
    assert (line["via"], line["agent"]) == (spawn_ui.PRESSED_VIA, receipt.started.agent.id)


def _racer(project: ProjectInfo) -> FleetAgent:
    return FleetAgent(
        id=new_agent_id(),
        project_id=project.id,
        label="coder-racer",
        role="coder",
        pane_id="%99",
        cwd=project.root,
        created_at=datetime.now(tz=UTC) - timedelta(seconds=1),
    )


def test_a_persons_press_that_loses_the_floors_last_seat_is_said_in_their_words(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review of AD1, finding 2: a busy machine, two agents, the press admitted to the floor's
    last seat; another spawn takes it while this one starts. The back-out is said as a
    person's hold, never the agents' text with its setting and retry, in red."""
    machine.busy()
    _coder(project)
    _coder(project)
    original = tmux.spawn_window

    def spawn_then_race(*args: object, **kwargs: object) -> WindowInfo:
        window = original(*args, **kwargs)  # type: ignore[arg-type]
        with store_session() as store:  # a parallel spawn here takes the last seat
            store.upsert_fleet_agent(_racer(project))
        return window

    monkeypatch.setattr(tmux, "spawn_window", spawn_then_race)
    with pytest.raises(fleet_service.BusyHeld) as raced:
        fleet_service.spawn(project, "coder", worktree=False, press=_press())
    said = raced.value
    name = project_service.display_name(project)
    assert said.kind == "busy" and said.retry_at is None
    assert (
        said.headline
        == f"This computer is busy right now, and {name} already has 3 agents running."
    )
    for words in (str(said), said.details):
        assert "busy_floor" not in words and "retry" not in words, words
    assert len(_live(project)) == 3, "backed out"


def _burst_racer(project: ProjectInfo, tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another spawn records its admit while this one starts: the burst's last seat goes."""
    original = tmux.spawn_window

    def spawn_then_race(*args: object, **kwargs: object) -> WindowInfo:
        window = original(*args, **kwargs)  # type: ignore[arg-type]
        key = fleet_service._BUSY_BURST_KEY + project.id
        with store_session() as store:
            text = store.ui_state(key)
            admits = [*json.loads(text or "[]"), [NOW.isoformat(), "agt_racer"]]
            assert store.replace_ui_state(key, text, json.dumps(admits))
        return window

    monkeypatch.setattr(tmux, "spawn_window", spawn_then_race)


def _ledger(project: ProjectInfo) -> list[str]:
    with store_session() as store:
        text = store.ui_state(fleet_service._BUSY_BURST_KEY + project.id)
    return [ident for _at, ident in json.loads(text or "[]")]


def test_spawn_anyway_is_never_backed_out_by_the_burst_and_its_race_is_logged(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review of AD1, finding 2: a calm machine, one seat left in the burst at the press, which
    another spawn takes while Spawn anyway's agent starts. It stays: the person chose it over
    the guard. Its admit is recorded past the full burst, and the override logged."""
    for _ in range(4):
        _coder(project)
    _burst_racer(project, tmux, monkeypatch)
    receipt = fleet_service.spawn(project, "coder", worktree=False, press=_press(anyway=True))
    assert receipt.agent.label in _live(project) and len(_live(project)) == 5
    assert _ledger(project)[-2:] == ["agt_racer", receipt.agent.id]
    [line] = _anyways()
    assert (line["kind"], line["agent"], line["live"]) == ("burst", receipt.agent.id, 4)


def test_a_plain_press_that_loses_the_bursts_last_seat_is_said_in_their_words(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for _ in range(4):
        _coder(project)
    _burst_racer(project, tmux, monkeypatch)
    with pytest.raises(fleet_service.BusyHeld) as raced:
        fleet_service.spawn(project, "coder", worktree=False, press=_press())
    said = raced.value
    name = project_service.display_name(project)
    assert said.kind == "burst" and said.retry_at is None
    assert said.headline == f"{name} already has 4 agents running, and 1 of them only just started."
    assert "2 started in the last 5 min past the first 3 · 4 running" in said.details
    assert "busy_burst" not in str(said) and "retry" not in str(said)
    assert len(_live(project)) == 4 and _anyways() == []


def test_a_clock_set_back_never_puts_an_agents_retry_more_than_15_s_out(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    """Review of AD1, finding 3: the hold began at NOW; the clock is then set back ten minutes.
    An agent's spawn is still told to retry in 15 s, never in 10m 15s, and the hold's reading
    (taken "later" than now, of no known age) answers nothing: the machine is read again."""
    machine.busy()
    _at_the_floor(project)
    with pytest.raises(fleet_service.CapacityRefused):
        _coder(project)
    now[0] = NOW - timedelta(minutes=10)
    [hold] = fleet_service.holds()
    assert hold.until - now[0] <= timedelta(seconds=15), hold
    asked = machine.probes
    with pytest.raises(fleet_service.CapacityRefused) as held:
        _coder(project)
    assert held.value.retry_at is not None
    assert held.value.retry_at - now[0] <= timedelta(seconds=15)
    assert str(held.value).endswith("; retry in 15 s"), str(held.value)
    assert machine.probes == asked + 1, "read again"
    [hold] = fleet_service.holds()
    assert hold.held_at == now[0], "the hold begun 'later' was replaced by this reading's"


def test_a_spawn_anyway_start_counts_in_the_burst_the_agents_meet_next(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    """Review of AD1, finding 4: Spawn anyway over a busy hold at the floor. The machine calms
    a minute on: the agents get what is left of the burst (one), not a whole burst on top of
    the agent the person started, which the load has not caught up with either."""
    machine.busy()
    _at_the_floor(project)
    anyway = fleet_service.spawn(project, "coder", worktree=False, press=_press(anyway=True))
    assert _ledger(project) == [anyway.agent.id], "its start is in the burst"
    machine.calm()
    now[0] = NOW + timedelta(minutes=1)
    assert _coder(project).label == "coder-5"
    now[0] = NOW + timedelta(minutes=2)
    with pytest.raises(fleet_service.CapacityRefused, match="burst of spawns"):
        _coder(project)


def test_the_agents_burst_text_counts_the_agents_started_not_the_setting(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    """Tester's round 2 NIT 2: a Spawn anyway past a full burst made three new agents in the
    window, and the next agent read "burst: 2 agents started", the setting's 2."""
    for _ in range(5):
        _coder(project)  # three below the floor, then the burst's two
    fleet_service.spawn(project, "coder", worktree=False, press=_press(anyway=True))
    with pytest.raises(fleet_service.CapacityRefused) as held:
        _coder(project)
    assert "burst: 3 agents started above busy_floor in the last 5 min, busy_burst = 2" in str(
        held.value
    ), str(held.value)


def test_a_burst_held_press_counts_the_new_agents_that_still_run_not_the_setting(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    """Review of AD1, finding 4: of the burst's two new agents, one was stopped since. The
    person reads one, and the two started, never ``busy_burst``'s 2 as if both ran."""
    for _ in range(5):
        _coder(project)
    with store_session() as store:
        [last] = [a for a in store.fleet_agents(project.id, live_only=True) if a.label == "coder-5"]
        store.end_fleet_agent(last.id, ended_by="stopped")
    with pytest.raises(fleet_service.BusyHeld) as held:
        fleet_service.spawn(project, "coder", worktree=False, press=_press())
    name = project_service.display_name(project)
    assert held.value.headline == (
        f"{name} already has 4 agents running, and 1 of them only just started."
    )
    assert "2 started in the last 5 min past the first 3 · 4 running" in held.value.details


def test_spawn_anyway_says_1_agent_not_1_agents(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review of AD1, finding 6 (a NIT): ``busy_floor = 1``, one agent running."""
    _settings(monkeypatch, busy_floor=1, busy_hold_minutes=5.0)
    machine.busy()
    _coder(project)
    receipt = fleet_service.spawn(project, "coder", worktree=False, press=_press(anyway=True))
    assert any("already ran 1 agent and the machine was busy" in n for n in receipt.notes), (
        receipt.notes
    )


def test_a_power_saver_hold_is_15_s_with_5_minutes_saved(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review of AD1, finding 5: power saver's hold of an agent's spawn lasts 15 s too, with a
    person's busy_hold_minutes = 5 saved, and says its retry once."""
    assert load_config().fleet.busy_hold_minutes == 5
    over = load.Signal("rlx cpu", "120% of 1 core", "100%", "busy")
    monkeypatch.setattr(fleet_service, "_power_saver_busy", lambda: over)
    with pytest.raises(fleet_service.CapacityRefused) as held:
        _coder(project, spawned_by="agt_some_manager")
    assert held.value.retry_at == NOW + timedelta(seconds=15)
    assert str(held.value).endswith("; retry in 15 s"), str(held.value)
    [hold] = fleet_service.holds()
    assert hold.saver and hold.until - hold.held_at == timedelta(seconds=15)


def test_asking_admission_first_says_a_hold_and_starts_and_records_nothing(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``fleet.ask_admission``, what Settings, tmux, Adopt asks before it quits the agent in a
    pane (finding 7): the refusal spawn would make, with nothing started, no admit recorded
    and no override logged (the spawn that follows asks again, and logs its own)."""
    machine.busy()
    _at_the_floor(project)
    with pytest.raises(fleet_service.BusyHeld):
        fleet_service.ask_admission(project, press=_press())
    notes = fleet_service.ask_admission(project, press=_press(anyway=True))
    assert any(n.startswith("started anyway, as you chose") for n in notes), notes
    assert len(tmux.spawned) == 3 and len(_live(project)) == 3
    assert _anyways() == [] and _ledger(project) == []
    _settings(monkeypatch, max_agents_per_project=3)
    with pytest.raises(fleet_service.CapacityRefused) as capped:
        fleet_service.ask_admission(project, press=_press(anyway=True))
    assert capped.value.code == "capacity_project", "a hard cap, under Spawn anyway too"


# --- the dialog --------------------------------------------------------------------------------


def _drive(
    project: ProjectInfo, scenario: Any, *, projects: Sequence[ProjectInfo] | None = None
) -> tuple[Any, Host]:
    import asyncio

    async def run() -> tuple[Any, Host]:
        host = Host(project, projects=projects)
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


def test_spawn_anyway_goes_when_the_dialog_moves_to_another_project(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    plain_project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    """Review of AD1, finding 5: the hold said was the last project's. Another project picked
    in the dialog, *Spawn anyway* and the numbers go with it, and a press there checks that
    project afresh."""
    machine.busy()
    _at_the_floor(project)

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> list[Any]:
        await _press_spawn(pilot, dialog, "#spawn-submit")
        held = [_anyway(dialog).display, note(dialog, "#spawn-busy-details") is not None]
        dialog.query_one("#spawn-project", Select).value = plain_project.id
        await settle(pilot)
        moved = [
            dialog.project.id,
            _anyway(dialog).display,
            note(dialog, "#spawn-busy-details"),
        ]
        return [held, moved]

    (held, moved), _ = _drive(project, scenario, projects=[project, plain_project])
    assert held == [True, True], "held first: Spawn anyway and the numbers shown"
    assert moved == [plain_project.id, False, None], moved


# --- the dialog: Spawn anyway is the held press's alone (tester's early note, MAJOR) ----------

teammates = ui_spawn_suite.teammates
hand_offs = ui_spawn_suite.hand_offs


def _hold_line(dialog: SpawnDialog) -> list[Any]:
    """What says a hold: the status line, the numbers, and *Spawn anyway*."""
    return [
        note(dialog, "#spawn-status"),
        note(dialog, "#spawn-busy-details"),
        _anyway(dialog).display,
    ]


@pytest.mark.parametrize("change", ["take over", "fork", "role"])
def test_spawn_anyway_and_the_hold_go_on_any_change_of_teammate_how_or_role(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    hand_offs: HandOffRecorder,
    teammates: list[Any],
    change: str,
) -> None:
    """The tester's repro: Spawn held, then Continue from a working teammate and Take over.
    Spawn anyway stayed beside Take over, and one press of it took the teammate over with no
    ask. The hold was the plain spawn's: any change of teammate, Fork or Take over, or role
    takes the hold line and Spawn anyway away, and Take over asks first as it always did."""
    machine.busy()
    _at_the_floor(project)
    teammates.append(teammate(project, label="coder-1", state="working"))

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> list[Any]:
        await _press_spawn(pilot, dialog, "#spawn-submit")
        held = _hold_line(dialog)
        if change == "role":
            dialog.query_one("#spawn-role", Select).value = "tester"
        else:
            dialog.query_one("#spawn-from", Select).value = teammates[0].agent.id
            await settle(pilot)
            button = "#spawn-take-over" if change == "take over" else "#spawn-fork"
            dialog.query_one(button, RadioButton).value = True
        await settle(pilot)
        after = _hold_line(dialog)
        _anyway(dialog).press()  # hidden: does nothing
        await settle(pilot)
        armed = None
        if change == "take over":
            dialog.query_one("#spawn-submit", Button).press()  # the first asks
            await settle(pilot)
            armed = str(dialog.query_one("#spawn-submit", Button).label)
        return [held, after, armed]

    (held, after, armed), _ = _drive(project, scenario)
    assert held[0] is not None and held[0].startswith("This computer is busy"), held
    assert held[1] is not None and held[2] is True, held
    assert after == [None, None, False], after
    assert hand_offs.calls == [], "nothing taken over, forked or spawned"
    if change == "take over":
        assert armed == "Stop coder-1? click again"
    assert len(tmux.spawned) == 3


class HeldTakeOver(HandOffRecorder):
    """``fleet.hand_off``, held by auto admission at its first press (an exited teammate's
    take-over is a restart, and can be held), then answered."""

    def __call__(
        self, project: ProjectInfo, source: str, **kwargs: object
    ) -> fleet_service.HandoffReceipt:
        if not self.calls:
            self.calls.append((project.id, source, dict(kwargs)))
            raise fleet_service.BusyHeld(
                "This computer is busy right now, and repo already has 3 agents running.",
                "Another agent may slow everything down.",
                "cpu load 3.86 per CPU, busy from 1 per CPU · 3 running · the first 3 always start",
                kind="busy",
            )
        return super().__call__(project, source, **kwargs)


def test_spawn_anyway_over_a_held_take_over_asks_first_as_take_over_does(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
    teammates: list[Any],
) -> None:
    """A take-over held (an exited teammate's restart): Spawn anyway beside it asks first, as
    Take over does, and only its second press takes the teammate over, as the person's
    choice."""
    recorder = HeldTakeOver()
    monkeypatch.setattr(fleet_service, "hand_off", recorder)
    teammates.append(teammate(project, label="coder-1", state="exited"))

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> list[Any]:
        dialog.query_one("#spawn-from", Select).value = teammates[0].agent.id
        await settle(pilot)
        dialog.query_one("#spawn-take-over", RadioButton).value = True
        await settle(pilot)
        submit = dialog.query_one("#spawn-submit", Button)
        submit.press()
        await settle(pilot)
        submit.press()
        await settle(pilot)
        held = _hold_line(dialog)
        _anyway(dialog).press()
        await settle(pilot)
        asked = [len(recorder.calls), str(_anyway(dialog).label)]
        _anyway(dialog).press()
        await settle_until_held(pilot.app, lambda: bool(host.results), what="the receipt")
        return [held, asked]

    (held, asked), _ = _drive(project, scenario)
    assert held[2] is True and held[0] is not None, held
    assert asked == [1, "Stop coder-1? click again"], "the first press asks"
    [(_, _, first), (_, _, second)] = recorder.calls
    assert first["mode"] == second["mode"] == "take_over"
    assert first["press"] == _press() and second["press"] == _press(anyway=True)


def test_asking_admission_ends_a_dead_panes_row_first_as_spawn_does(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review of AD1 round 2, finding 3: with max 3 and one of the three panes dead, the ask
    answered "already runs 3 agents" and the spawn then started one, since spawn ends a dead
    pane's row before it counts. The ask does too, so it never refuses where spawn starts."""
    _settings(monkeypatch, max_agents_per_project=3)
    _at_the_floor(project)
    with store_session() as store:
        dead = store.fleet_agents(project.id, live_only=True)[0]
    tmux.die(dead.pane_id, 0)
    assert fleet_service.ask_admission(project, press=_press()) is not None
    with store_session() as store:
        assert dead.id not in {a.id for a in store.fleet_agents(project.id, live_only=True)}
    started = _coder(project)  # the dead one's label is free again
    assert started.id != dead.id and len(_live(project)) == 3


def test_two_spawns_racing_into_one_hold_log_it_once(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    """Review of AD1 round 2, NIT 5: a hold begun "later" was replaced as a clock set back,
    so a second agent whose clock read 5 ms before the first's wrote a second hold and a
    second capacity_busy line. A race's skew keeps the one hold; a clock set back further
    still replaces it (``test_a_clock_set_back_never_puts_an_agents_retry_more_than_15_s_out``)."""
    machine.busy()
    _at_the_floor(project)
    with pytest.raises(fleet_service.CapacityRefused):
        _coder(project)
    now[0] = NOW - timedelta(milliseconds=5)
    with pytest.raises(fleet_service.CapacityRefused):
        _coder(project)
    assert len([row for row in _log() if row["outcome"] == "capacity_busy"]) == 1, _log()


@pytest.mark.parametrize("change", ["role", "fork"])
def test_a_hold_that_lands_after_the_form_changed_offers_no_spawn_anyway(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    teammates: list[Any],
    hand_offs: HandOffRecorder,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """Review of AD1 round 2, finding 1: Role and Continue from stay editable while the check
    runs. A coder's spawn held, the role changed to tester before the answer: Spawn anyway was
    shown beside the tester, and one press of it started a tester that was never held. The
    hold now lands only beside the form that was pressed; changed, the dialog says so, and the
    next press checks what it says now."""
    import threading

    machine.busy()
    _at_the_floor(project)
    teammates.append(teammate(project, label="coder-1", state="working"))
    gate = threading.Event()
    real = fleet_service.spawn

    def held_back(*args: Any, **kwargs: Any) -> fleet_service.SpawnReceipt:
        assert gate.wait(10), "the test never let the check answer"
        return real(*args, **kwargs)

    monkeypatch.setattr(fleet_service, "spawn", held_back)

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> list[Any]:
        dialog.query_one("#spawn-submit", Button).press()
        await pilot.pause()
        if change == "role":
            dialog.query_one("#spawn-role", Select).value = "tester"
        else:
            dialog.query_one("#spawn-from", Select).value = teammates[0].agent.id
        await pilot.pause()
        await pilot.pause()
        gate.set()
        await settle_until_held(pilot.app, lambda: not dialog._spawning, what="the check's answer")
        await settle_page(pilot.app)
        landed = _hold_line(dialog)
        _anyway(dialog).press()  # hidden: does nothing
        await settle(pilot)
        return [landed, len(host.results)]

    (landed, results), _ = _drive(project, scenario)
    status, details, anyway = landed
    assert status == "The form changed while it was checked: press again to check it as it is."
    assert details is None and anyway is False, landed
    assert results == 0 and hand_offs.calls == [] and len(tmux.spawned) == 3
