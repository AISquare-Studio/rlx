"""AS1b: ``[fleet] auto_stop_finished = false`` turns auto-stop off, the watcher's included.

The off switch was read by the Stop's arm and the refused spawn's sweeps alone. The watcher's
tick, which every manager's cycle starts, called ``autostop.reap_finished`` under ``[watch]
auto_stop`` only, and ``reap_finished`` never read the flag: with it off, a coder idle in
review was stopped all the same, by the tick and by any call of ``reap_finished``.

The flag is now read in ``reap_finished`` itself, which every automatic caller calls as it
is (the tick, a refused spawn, a busy project's count), and again by the worker an earlier
Stop armed, when it wakes. A person's own ``fleet reap --finished`` (``asked``) still stops
what has finished, and its ``--dry-run`` still lists it.

Driven as ``tests/test_fleet_autostop_done.py`` drives auto-stop: its coder in review, the
fleet's in-memory ``FakeTmux``, a process table written by hand, the idle window crossed by
moving ``autostop``'s clock. Every test here fails before AS1b but the two marked controls,
which pin what AS1b leaves as it was.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core.config import WatchSettings, load_config, save_config
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import autostop
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services import watch as watch_service
from tests import test_fleet_autostop as autostop_suite
from tests import test_fleet_autostop_done as done_suite
from tests import test_fleet_service as fleet_suite
from tests.test_fleet_auto_admission import _no_needs
from tests.test_fleet_service import FakeTmux

tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project
later = autostop_suite.later
tree = autostop_suite.tree
nudges = autostop_suite.nudges
armed = autostop_suite.armed
slept = autostop_suite.slept
_live = autostop_suite._live
_verdict = autostop_suite._verdict
_coder_in_review = done_suite._coder_in_review
_head = done_suite._head
_park = done_suite._park
_parked = done_suite._parked
_read_up = done_suite._read_up
_resumable = done_suite._resumable
_row = done_suite._row

pytestmark = pytest.mark.usefixtures("tree", "later")


def _finished_flag(on: bool) -> None:
    """``rlx config set fleet.auto_stop_finished <on>``, as the release notes tell a person."""
    config = load_config()
    config.fleet.auto_stop_finished = on
    save_config(config)


def _watcher(*, auto_stop: bool = True) -> watch_service.Watcher:
    """The watcher every manager's cycle starts, ``[watch] auto_stop`` at its default unless
    said: one tick of it, as the service runs it, without tidy's job."""
    settings = WatchSettings(auto_stop=auto_stop)
    return watch_service.Watcher(settings, needs_sources=_no_needs, stale=False, tidy=False)


def _in_review(coder: FleetAgent) -> str:
    """The coder has finished by the one predicate: what keeps it is the flag alone."""
    verdict = _verdict(coder)
    assert verdict.finished, verdict.blocked
    return str(verdict.reason)


# --- off: nothing stops it on its own ---------------------------------------------------------


def test_off_the_watchers_tick_stops_nothing(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, nudges: list[str]
) -> None:
    """The probe that found it: ``auto_stop_finished = false``, ``[watch] auto_stop`` at its
    default, a coder in review idle past the 5 minutes. One tick stopped it."""
    coder, task = _coder_in_review(project, tmux)
    _finished_flag(False)
    assert _in_review(coder) == f"its task #{task.number} is in review, handed off by it"

    report = _watcher().tick()

    assert report.stopped == [], report.stopped
    assert _live(coder) and not _parked(_row(coder))


@pytest.mark.parametrize(
    "caller",
    [
        # The watcher's tick and a refused spawn's sweep (fleet._admit_or_make_room).
        pytest.param(lambda project: autostop.reap_finished(autostop.every_project()), id="all"),
        # A busy project's count (fleet._after_stopping_finished's own call).
        pytest.param(lambda project: autostop.reap_finished([project]), id="project"),
    ],
)
def test_off_reap_finished_as_the_automatic_callers_call_it_stops_nothing(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    caller: Callable[[ProjectInfo], list[autostop.Finished]],
) -> None:
    """With no ``asked``, as every caller but a person's ``fleet reap --finished`` calls it:
    nothing stopped, and nothing listed (no agent's pane is read for it)."""
    coder, _ = _coder_in_review(project, tmux)
    _finished_flag(False)
    _in_review(coder)

    assert caller(project) == []
    assert _live(coder)


def test_off_a_busy_projects_count_stops_nothing(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """``fleet._after_stopping_finished``, the capacity_busy and burst paths' stop, called
    past its callers' own check of the flag: the count is the one it was given, and no note
    says a worker was stopped."""
    coder, _ = _coder_in_review(project, tmux)
    _finished_flag(False)
    _in_review(coder)
    notes: list[str] = []

    assert fleet_service._after_stopping_finished(project, 1, notes) == 1
    assert notes == [] and _live(coder)


def test_off_the_worker_an_earlier_stop_armed_stops_nothing(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    armed: list[list[str]],
    slept: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Armed while the flag was on, its worker sleeps the idle window; turned off meanwhile,
    the worker that wakes stops nothing."""
    coder, _ = _coder_in_review(project, tmux)
    autostop_suite._stop_hook(coder, monkeypatch)
    token = autostop_suite._token(coder)
    assert len(armed) == 1, "on, its Stop armed the worker"
    _finished_flag(False)
    assert coder.session_id is not None

    said = autostop.check(coder.session_id, after=305, token=token)

    assert (said, _live(coder)) == ("kept: auto_stop_finished is off", True)
    assert slept == [305], "it slept its window, then read the flag"


def test_off_a_persons_fleet_reap_finished_still_stops_it(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Off, the watcher leaves the coder; the person who asked, with ``fleet reap
    --finished``, gets it listed by ``--dry-run`` and stopped without it."""
    coder, task = _coder_in_review(project, tmux)
    _finished_flag(False)
    assert _watcher().tick().stopped == [] and _live(coder)
    reason = f"its task #{task.number} is in review, handed off by it"

    def reap(*dry_run: str) -> dict[str, dict[str, object]]:
        argv = ["--json", "fleet", "reap", "--finished", *dry_run, "--project", project.id]
        result = CliRunner().invoke(app, argv)
        assert result.exit_code == 0, result.output
        return {row["label"]: row for row in json.loads(result.stdout)}

    listed = reap("--dry-run")[coder.label]
    assert (listed["finished"], listed["stopped"], listed["reason"]) == (True, False, reason)
    assert _live(coder)

    stopped = reap()[coder.label]
    assert stopped["stopped"] is True and not _live(coder) and _parked(_row(coder))


# --- controls: what AS1b leaves as it was ------------------------------------------------------


def test_control_with_defaults_the_tick_stops_the_coder_and_watch_auto_stop_off_keeps_it(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Control (passes before AS1b too): with every default the tick parks the coder in
    review, and ``[watch] auto_stop = false`` alone still keeps the watcher's hands off."""
    coder, _ = _coder_in_review(project, tmux)
    assert load_config().fleet.auto_stop_finished is True, "the default is on"
    _in_review(coder)

    assert _watcher(auto_stop=False).tick().stopped == [] and _live(coder)

    report = _watcher().tick()

    assert report.stopped == [coder.label], report.stopped
    assert not _live(coder) and _parked(_row(coder))


def test_control_off_a_parked_agent_still_wakes_when_told(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    """Control (passes before AS1b too): a wake stops nothing, so the flag leaves it be. One
    parked while the flag was on, with a note to its label, is woken by the tick with it
    off, its session resumed."""
    coder, _ = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)
    _finished_flag(False)
    team_service.add_note("rebase on rc", to_role=coder.label, project_id=project.id)
    spawned = len(tmux.spawned)

    report = _watcher().tick()

    assert len(report.woken) == 1 and report.woken[0].startswith(coder.label), report.woken
    assert report.stopped == [] and len(tmux.spawned) == spawned + 1
    assert not _parked(_head(project, coder.label))
