"""A busy Mac holds a new agent for 15 seconds by default, not 5 minutes (0.10.5).

``[fleet] busy_hold_minutes`` defaults to 0.25 (``config.BUSY_HOLD_DEFAULT_MINUTES``), the
owner's own setting made the default: a spawn held while the machine is busy may be tried
again 15 s later, when the machine is read again, and the burst guard's window on a calm
machine is the same 15 s. A ``busy_hold_minutes`` in a person's config still wins: it sets the
burst guard's window, and a shorter hold, while no hold lasts longer than 15 s (AD1). A hold or
a window under a minute reads in seconds wherever a person meets it (``per 15 s``, ``in 15 s``,
``read 10 s ago``), never ``0.25 min`` or ``0m 11s``; a minute or more reads as before. Nothing
else in admission changed: tests/test_fleet_auto_admission.py times its holds by a person's
own 5 minutes, and still passes as it did.

Driven as that file drives the fleet (its fake machine and clock, tests/test_fleet_service.py's
in-memory tmux), without its five-minute setting.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import config as config_module
from aisquare.core.claude_accounts import format_reset
from aisquare.core.config import FleetSettings, load_config
from aisquare.core.store import store_session
from aisquare.core.tmux import WindowInfo
from aisquare.models import ProjectInfo
from aisquare.services import diagnostics
from aisquare.services import fleet as fleet_service
from aisquare.services import project as project_service
from aisquare.services import settings as settings_service
from tests import test_fleet_auto_admission as admission
from tests import test_fleet_service as fleet_suite
from tests.test_fleet_auto_admission import NOW, Machine, _live, _three
from tests.test_fleet_service import FakeTmux, _coder

# The admission file's fixtures, not its five-minute setting (``five_minute_hold``).
machine = admission.machine
now = admission.now
nudges = admission.nudges
tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project

FIFTEEN_SECONDS = timedelta(seconds=15)


def test_the_hold_is_15_seconds_by_default() -> None:
    assert config_module.BUSY_HOLD_DEFAULT_MINUTES == 0.25
    assert FleetSettings().busy_hold_minutes == 0.25
    assert load_config().fleet.busy_hold_minutes == 0.25  # no config file: the default


def test_a_held_spawn_may_be_tried_again_15_seconds_later(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    """A busy machine at the floor: the fourth is held, its retry at most 15 s out; inside
    the hold it is held again without a probe; 15 s on, the machine is read again."""
    machine.busy()
    _three(project)
    with pytest.raises(fleet_service.CapacityRefused) as held:
        _coder(project)
    assert held.value.code == "capacity_busy"
    assert held.value.retry_at is not None
    assert held.value.retry_at - NOW <= FIFTEEN_SECONDS
    assert held.value.retry_at == NOW + FIFTEEN_SECONDS
    [hold] = fleet_service.holds()
    assert hold.until == NOW + FIFTEEN_SECONDS
    asked = machine.probes
    now[0] = NOW + timedelta(seconds=10)
    with pytest.raises(fleet_service.CapacityRefused):
        _coder(project)
    assert machine.probes == asked, "no probe inside the hold"
    machine.calm()
    now[0] = NOW + FIFTEEN_SECONDS
    assert _coder(project).label == "coder-4"
    assert machine.probes == asked + 1, "read again once the 15 s ran out"


def test_the_burst_guards_window_is_15_seconds_by_default(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    """A calm machine: the floor's 3, then ``busy_burst`` (2) more, then the next is held
    until the oldest of those two is 15 s old, not 5 minutes."""
    _three(project)
    now[0] = NOW + timedelta(seconds=1)
    _coder(project)
    now[0] = NOW + timedelta(seconds=2)
    _coder(project)
    assert len(_live(project)) == 5
    now[0] = NOW + timedelta(seconds=3)
    with pytest.raises(fleet_service.CapacityRefused) as held:
        _coder(project)
    assert held.value.retry_at == NOW + timedelta(seconds=1) + FIFTEEN_SECONDS
    now[0] = NOW + timedelta(seconds=1) + FIFTEEN_SECONDS
    assert _coder(project).label == "coder-6", "the oldest admit aged out: one seat"


def test_a_busy_hold_minutes_in_the_config_still_wins(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    """``rlx config set fleet.busy_hold_minutes 5`` (the default before 0.10.5), read through
    the real settings read, makes the burst guard's window 5 minutes: admits a minute apart
    fill it, where the default's 15 s lets them through
    (:func:`test_the_burst_guards_window_is_15_seconds_by_default`). Neither hold makes an
    agent wait longer than 15 s for it (AD1): each retry is 15 s out at most."""
    assert settings_service.set_value("fleet.busy_hold_minutes", "5") == "5.0"
    assert load_config().fleet.busy_hold_minutes == 5
    _three(project)
    now[0] = NOW + timedelta(minutes=1)
    _coder(project)
    now[0] = NOW + timedelta(minutes=2)
    _coder(project)
    with pytest.raises(fleet_service.CapacityRefused) as burst:
        _coder(project)
    assert "in the last 5 min" in str(burst.value), str(burst.value)
    assert burst.value.retry_at == now[0] + FIFTEEN_SECONDS, "not when the burst ages out"
    machine.busy()
    now[0] = NOW + timedelta(minutes=10)  # the burst aged out: only the busy machine holds it
    with pytest.raises(fleet_service.CapacityRefused) as held:
        _coder(project)
    assert held.value.retry_at == now[0] + FIFTEEN_SECONDS, "a busy hold: 15 s at most (AD1)"


# --- the words: under a minute, in seconds -------------------------------------------------


def test_a_hold_or_window_under_a_minute_reads_in_seconds() -> None:
    """``span_said``: the default's 0.25 is ``15 s``, never ``0.25 min``; from a minute up, as
    it read before."""
    assert fleet_service.span_said(0.25) == "15 s"
    assert fleet_service.span_said(0.5) == "30 s"
    assert fleet_service.span_said(1) == "1 min"
    assert fleet_service.span_said(5) == "5 min"
    assert fleet_service.span_said(2.5) == "2.5 min"


def test_a_wait_under_a_minute_reads_in_seconds_never_0m() -> None:
    """``left_said``: ``11 s``, never ``0m 11s``; ``4m 59s`` from a minute up, as before."""
    assert fleet_service.left_said(11) == "11 s"
    assert fleet_service.left_said(59) == "59 s"
    assert fleet_service.left_said(60) == "1m 00s"
    assert fleet_service.left_said(299) == "4m 59s"


def test_a_retry_under_a_minute_reads_in_seconds_not_in_1m() -> None:
    """``retry_said``: ``in 15 s``, where an account reset's words round it up to ``in 1m``;
    from a minute up, those words."""
    assert format_reset(NOW + FIFTEEN_SECONDS, now=NOW) == "in 1m"
    assert fleet_service.retry_said(NOW + FIFTEEN_SECONDS, NOW) == "in 15 s"
    later = NOW + timedelta(minutes=5)
    assert fleet_service.retry_said(later, NOW) == format_reset(later, now=NOW) == "in 5m"


def test_a_retry_reads_in_seconds_only_between_0_and_60_seconds_out() -> None:
    """``retry_said``'s edges (RP3c tester, seq 12455): 1 s and 59 s out in seconds; a whole
    minute out, and a hold already lifting (0 s), in an account reset's words, never ``in 60 s``
    or ``in 0 s``."""
    assert fleet_service.retry_said(NOW + timedelta(seconds=1), NOW) == "in 1 s"
    assert fleet_service.retry_said(NOW + timedelta(seconds=59), NOW) == "in 59 s"
    minute = NOW + timedelta(seconds=60)
    assert fleet_service.retry_said(minute, NOW) == format_reset(minute, now=NOW) == "in 1m"
    assert fleet_service.retry_said(NOW, NOW) == format_reset(NOW, now=NOW) == "now"


def test_a_busy_holds_refusal_says_its_read_and_retry_in_seconds(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
) -> None:
    machine.busy()
    _three(project)
    with pytest.raises(fleet_service.CapacityRefused):
        _coder(project)
    now[0] = NOW + timedelta(seconds=10)
    with pytest.raises(fleet_service.CapacityRefused) as again:
        _coder(project)
    message = str(again.value)
    assert message.endswith("read 10 s ago; retry in 5 s"), message  # said once (AD1)
    assert "0m" not in message, message


def test_a_burst_says_15_s_in_its_refusal_fleet_capacity_and_the_doctor(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    runner: CliRunner,
) -> None:
    """The burst guard at its 15 s window, in each place a person reads it."""
    _three(project)
    now[0] = NOW + timedelta(seconds=1)
    _coder(project)
    now[0] = NOW + timedelta(seconds=2)
    _coder(project)
    now[0] = NOW + timedelta(seconds=3)
    with pytest.raises(fleet_service.CapacityRefused) as held:
        _coder(project)
    message = str(held.value)
    assert "burst: 2 agents started above busy_floor in the last 15 s, busy_burst = 2" in message
    assert message.endswith("; retry in 13 s"), message  # said once (AD1)
    assert "0.25" not in message and "0m" not in message, message
    lines = runner.invoke(app, ["fleet", "capacity"]).stdout.splitlines()
    name = project_service.display_name(project)
    assert (
        "burst:    at most 2 new agents per project per 15 s above busy_floor (busy_burst)"
    ) in lines, lines
    assert any(
        line.startswith(f"held:     {name}, retry in 13 s (burst: 2 agents started above ")
        and "in the last 15 s" in line
        for line in lines
    ), lines
    assert lines[-1] == (
        f"⚠ a spawn would be admitted, held in {name}: 2 agents started in the last 15 s with "
        "3 or more running, the most a project may start in that time"
    )
    row = diagnostics._check_fleet_capacity()
    assert "admission auto, at most 2 new agents per 15 s in a project running 3" in row.detail
    assert f"held in {name}: 2 agents started in the last 15 s with 3 or more" in row.detail
    assert "0.25" not in row.detail, row.detail


def test_fleet_capacity_says_a_full_burst_no_spawn_was_held_by_in_seconds(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    runner: CliRunner,
) -> None:
    """A burst full before any spawn was held by it: ``fleet capacity`` says it from the burst's
    own ledger, not a hold, its retry and window in seconds as everywhere else (``in 13 s``,
    ``in the last 15 s``), never ``in 1m`` or ``0.25 min`` (RP3c tester, seq 12455)."""
    _three(project)
    now[0] = NOW + timedelta(seconds=1)
    _coder(project)
    now[0] = NOW + timedelta(seconds=2)
    _coder(project)
    now[0] = NOW + timedelta(seconds=3)
    assert fleet_service.holds() == [], "no spawn was held: the line is the burst's own"
    lines = runner.invoke(app, ["fleet", "capacity"]).stdout.splitlines()
    name = project_service.display_name(project)
    assert (
        f"held:     {name}, retry in 13 s (burst: 2 agents started above busy_floor in the "
        "last 15 s)"
    ) in lines, lines
    assert not [line for line in lines if "0.25" in line or "in 1m" in line], lines


def test_a_spawn_that_races_into_the_burst_says_15_s_as_it_backs_out(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The burst's settlement (``_verify_burst``): a spawn whose admit another spawn beat to
    the burst's last seat backs out, and says the 15 s window in seconds, never ``0.25 min``
    (RP3c tester, seq 12455; tests/test_fleet_auto_admission.py races it at 5 minutes)."""
    for _ in range(4):
        _coder(project)
    original = tmux.spawn_window

    def spawn_then_race(*args: object, **kwargs: object) -> WindowInfo:
        window = original(*args, **kwargs)  # type: ignore[arg-type]
        key = fleet_service._BUSY_BURST_KEY + project.id
        with store_session() as store:  # a parallel spawn records its admit here
            text = store.ui_state(key)
            admits = [*json.loads(text or "[]"), [NOW.isoformat(), "agt_racer"]]
            assert store.replace_ui_state(key, text, json.dumps(admits))
        return window

    monkeypatch.setattr(tmux, "spawn_window", spawn_then_race)
    with pytest.raises(fleet_service.CapacityRefused) as raced:
        _coder(project)
    message = str(raced.value)
    assert (
        "that would be 3 agents started above busy_floor = 3 in the last 15 s (busy_burst = 2) "
        "— another spawn took the burst's last seat while this one was starting; retry in 15 s"
    ) in message, message
    assert "retry at" not in message and "or later" not in message, message
    assert "0.25" not in message and "min" not in message, message


def test_the_watchers_freed_line_to_the_manager_says_15_s(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    nudges: list[str],
) -> None:
    """A burst hold that ages out wakes the project's manager (``capacity_freed``); its line
    says the 15 s window in seconds too (``freed_holds``), never ``0.25 min``."""
    _three(project)
    now[0] = NOW + timedelta(seconds=1)
    _coder(project)
    now[0] = NOW + timedelta(seconds=2)
    _coder(project)
    now[0] = NOW + timedelta(seconds=3)
    with pytest.raises(fleet_service.CapacityRefused):
        _coder(project)
    watcher = admission._watcher()
    assert watcher.tick(NOW + timedelta(seconds=10)).new == [], "inside the 15 s window"
    [item] = watcher.tick(NOW + timedelta(seconds=20)).new
    assert item.kind == "capacity_freed" and item.summary == (
        "a held spawn may start: fewer than busy_burst = 2 agents started above busy_floor in "
        "the last 15 s — retry it"
    )
