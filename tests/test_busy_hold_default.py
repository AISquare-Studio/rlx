"""A busy Mac holds a new agent for 15 seconds by default, not 5 minutes (0.10.5).

``[fleet] busy_hold_minutes`` defaults to 0.25 (``config.BUSY_HOLD_DEFAULT_MINUTES``), the
owner's own setting made the default: a spawn held while the machine is busy may be tried
again 15 s later, when the machine is read again, and the burst guard's window on a calm
machine is the same 15 s. A ``busy_hold_minutes`` in a person's config still wins. Nothing
else in admission changed: tests/test_fleet_auto_admission.py times its holds by a person's
own 5 minutes, and still passes as it did.

Driven as that file drives the fleet (its fake machine and clock, tests/test_fleet_service.py's
in-memory tmux), without its five-minute setting.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core import config as config_module
from aisquare.core.config import FleetSettings, load_config
from aisquare.models import ProjectInfo
from aisquare.services import fleet as fleet_service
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
    """With none set, a held spawn's retry is 15 s out; ``rlx config set
    fleet.busy_hold_minutes 5`` (the default before 0.10.5) makes it 5 minutes, through the
    real settings read."""
    machine.busy()
    _three(project)
    with pytest.raises(fleet_service.CapacityRefused) as default:
        _coder(project)
    assert default.value.retry_at == NOW + FIFTEEN_SECONDS
    assert settings_service.set_value("fleet.busy_hold_minutes", "5") == "5.0"
    assert load_config().fleet.busy_hold_minutes == 5
    now[0] = NOW + FIFTEEN_SECONDS  # the default's hold ran out: the machine is read again
    with pytest.raises(fleet_service.CapacityRefused) as held:
        _coder(project)
    assert held.value.retry_at == now[0] + timedelta(minutes=5)
