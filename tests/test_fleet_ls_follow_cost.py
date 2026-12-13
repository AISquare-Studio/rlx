"""#91, acceptance 3: ``fleet ls --follow`` is quiet and cheap over a fleet where nothing changes.

rlx.app's whole budget while visible is 1% of a core. With ``--every-project --follow`` over 15
agents in 3 projects, and ``--follow`` over one project's 5, nothing changing for 60 s, each
follower prints only its start batch (with ``synced``) and spends under 0.6 s of CPU, its own
and its tmux clients' (``RUSAGE_CHILDREN``, as ``os.wait4`` reports a child's).

On the suite's REAL tmux, on the test's private socket (``tests/conftest.py``'s
``no_real_fleet``: every ``-L`` name resolves under a ``TMUX_TMPDIR`` of the test's own, never
the owner's ``asq``). The agents are real ``fleet spawn``s of a stand-in ``claude`` that prints
one line and waits. Skipped where tmux is missing (CI's Linux test job installs it) and on
Windows. The start-up cost is no steady cost: each follower is measured twice, ended at its
start batch and 60 s later, and the steady cost is the difference.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from tests.live_fleet import LIVE, FollowerProcess, spawned_fleet

pytestmark = LIVE

QUIET_SECONDS = 60.0
BUDGET_SECONDS = 0.6
"""1% of a core over :data:`QUIET_SECONDS`."""
PROJECTS = 3
AGENTS_PER_PROJECT = 5


HISTORY = 500
"""Ended rows across the projects for the history-sized check (the manager's, #91): ``--all``
lists them all, and each is derived once (``fleet._statuses``'s ``settled``)."""


@pytest.fixture
def fleet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> list[ProjectInfo]:
    """15 agents in 3 projects on the test's own tmux server, nothing changing; and ``param``
    ended rows of earlier agents, spread over the projects."""
    made = spawned_fleet(tmp_path, monkeypatch, PROJECTS, AGENTS_PER_PROJECT)
    ended = getattr(request, "param", 0)
    now = datetime.now(UTC)
    with store_session() as store:
        for n in range(ended):
            project, root, _ = made[n % PROJECTS]
            began = now - timedelta(days=2, minutes=n)
            store.upsert_fleet_agent(
                FleetAgent(
                    id=f"agt_history_{n:04d}",
                    project_id=project.id,
                    label=f"history-{n}",
                    role="coder",
                    pane_id=f"%{10_000 + n}",
                    cwd=root,
                    created_at=began,
                    ended_at=began + timedelta(minutes=30),
                    exit_status=0,
                )
            )
    return [project for project, _, _ in made]


@pytest.mark.parametrize(
    "fleet", [0, HISTORY], ids=["15 live rows", "and 500 ended"], indirect=True
)
@pytest.mark.usefixtures("keychain_fake_for_children")
def test_a_quiet_fleet_prints_its_start_alone_and_costs_under_1_percent_of_a_core(
    fleet: list[ProjectInfo],
) -> None:
    one = fleet[0]
    # Each follower's start alone: ended at its start batch.
    every_start = FollowerProcess("--every-project", "--follow")
    single_start = FollowerProcess("-P", one.id, "--follow")
    every_start.wait_for(PROJECTS + 1, seconds=120)
    single_start.wait_for(1, seconds=120)
    start_cost = {"every": every_start.end(), "single": single_start.end()}
    # Then each again, kept 60 s past its start batch.
    every = FollowerProcess("--every-project", "--follow")
    single = FollowerProcess("-P", one.id, "--follow")
    every.wait_for(PROJECTS + 1)
    single.wait_for(1)
    time.sleep(QUIET_SECONDS)
    total_cost = {"every": every.end(), "single": single.end()}
    steady = {name: total_cost[name] - start_cost[name] for name in total_cost}
    print(f"start {start_cost}, start + {QUIET_SECONDS:.0f} s {total_cost}, steady {steady}")

    assert len(every.lines) == PROJECTS + 1, every.lines  # the start batch, then synced
    assert '"synced": true' in every.lines[-1], every.lines
    assert len(single.lines) == 1, single.lines
    for name, spent in steady.items():
        assert spent < BUDGET_SECONDS, f"{name}: {spent:.3f} s in {QUIET_SECONDS:.0f} s ({steady})"
