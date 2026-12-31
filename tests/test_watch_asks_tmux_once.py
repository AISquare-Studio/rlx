"""WT1: a watcher's look asks each tmux server once, not once per project and agent.

With 32 agents on 21 projects a tick started some 260 tmux processes: the scan of what needs a
person, the look for what went quiet and the look for finished workers each listed every project,
and asked about each agent, on their own. Each now reads one answer (``one_answer_per_server``),
as the app's tick does. What they find is the same, and what is stopped is decided as before: by
the agent's own pane, asked at that moment.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from aisquare.core.store import store_session
from aisquare.models import ProjectInfo
from aisquare.services import autostop, watch
from aisquare.services import fleet as fleet_service
from tests import test_fleet_service as fleet_suite
from tests.test_fleet_autostop import (
    _live,
    _result,
    _unread,
    _worker,
    later,  # noqa: F401 — a fixture
    tree,  # noqa: F401 — a fixture
)
from tests.test_fleet_service import FakeTmux
from tests.test_ui_tick_budget import (
    AGENTS_EACH,
    STARTED,
    TMUX_ONLY,
    WITH_AGENTS,
    Panes,
    fleet,  # noqa: F401 — a fixture
)

tmux = fleet_suite.tmux
clock = fleet_suite.clock
repo = fleet_suite.repo
project = fleet_suite.project
claude_on_path = fleet_suite.claude_on_path


def _asks(panes: Panes) -> list[str]:
    """The verbs asked since the last clear, screens apart: those are each agent's own."""
    verbs = ("list-panes", "display-message", "capture-pane")
    said = [next((a for a in call if a in verbs), "?") for call in panes.calls]
    return [verb for verb in said if verb != "capture-pane"]


@TMUX_ONLY
def test_every_project_s_listing_reads_one_answer_and_says_the_same(
    fleet: tuple[list[ProjectInfo], Panes],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    projects, panes = fleet
    monkeypatch.setattr(fleet_service, "_now", lambda: STARTED + timedelta(hours=1))
    fleet_service.take_census()
    seated = projects[:WITH_AGENTS]
    alone = {p.id: fleet_service.list_agents(p) for p in seated}  # the one look at each screen
    panes.calls.clear()
    assert {p.id: fleet_service.list_agents(p) for p in seated} == alone
    before = len(_asks(panes))
    panes.calls.clear()
    with fleet_service.one_answer_per_server():
        assert {p.id: fleet_service.list_agents(p) for p in seated} == alone
        rows = [status.agent for statuses in alone.values() for status in statuses]
        assert [fleet_service.status_of(row).state for row in rows] == [
            status.state for statuses in alone.values() for status in statuses
        ]
    assert len(rows) == WITH_AGENTS * AGENTS_EACH
    assert _asks(panes) == ["list-panes"] and before >= 2 * WITH_AGENTS
    panes.calls.clear()
    fleet_service.list_agents(seated[0])
    assert _asks(panes), "outside it, each listing asks for itself, as ever"


@TMUX_ONLY
def test_an_agent_started_after_the_answer_is_asked_about_on_its_own(
    fleet: tuple[list[ProjectInfo], Panes],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The answer cannot name a pane made since: it is no lost agent for that."""
    projects, panes = fleet
    monkeypatch.setattr(fleet_service, "_now", lambda: STARTED + timedelta(hours=1))
    fleet_service.take_census()
    with fleet_service.one_answer_per_server():
        [first, *_] = fleet_service.list_agents(projects[0])
        with store_session() as store:
            row = first.agent.model_copy(
                update={"id": "agt_new", "label": "coder-new", "pane_id": "%77"}
            )
            store.upsert_fleet_agent(row)
        panes.add(fleet_service.session_name("proj-00"), "%77")
        fleet_service.take_census()
        states = {s.agent.label: s.state for s in fleet_service.list_agents(projects[0])}
    assert states["coder-new"] == first.state != "lost"


@TMUX_ONLY
def test_a_whole_tick_asks_a_server_once_a_look(
    fleet: tuple[list[ProjectInfo], Panes],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _projects, panes = fleet
    monkeypatch.setattr(fleet_service, "_now", lambda: STARTED + timedelta(hours=1))
    fleet_service.take_census()
    watcher = watch.Watcher(tidy=False)
    watcher.tick(STARTED + timedelta(hours=1))
    panes.calls.clear()
    watcher.tick(STARTED + timedelta(hours=1, minutes=1))
    assert 1 <= len(_asks(panes)) <= 6, f"three looks at 10 projects, 30 agents: {_asks(panes)}"


@pytest.mark.usefixtures("claude_on_path", "tree", "later")
def test_a_worker_told_something_after_the_look_is_not_stopped(
    tmux: FakeTmux, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """By the one answer it had finished; by its own pane and row, asked at the stop, not."""
    workers = [_worker(project, tmux) for _ in range(3)]
    for worker in workers[:2]:
        _result(worker)
    real, looked = autostop.finished, []

    def finished(status: Any, *args: Any, **kwargs: Any) -> Any:
        verdict = real(status, *args, **kwargs)
        looked.append(status.agent.id)
        if len(looked) == len(workers):  # the look at all is over; now the first is told more
            _unread(workers[0], tmux)
        return verdict

    monkeypatch.setattr(autostop, "finished", finished)
    done = autostop.reap_finished([project])
    assert [found.verdict.agent.id for found in done] == [worker.id for worker in workers]
    assert [found.stopped for found in done] == [False, True, False]
    assert [_live(worker) for worker in workers] == [True, False, True]
    assert len(looked) == 5, "each once, and the two that had finished again at their stop"


@pytest.mark.usefixtures("claude_on_path", "tree", "later")
def test_the_look_for_finished_workers_shares_its_answer_and_the_stop_does_not(
    tmux: FakeTmux, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = _worker(project, tmux)
    _result(worker)
    shared: list[bool] = []
    real = fleet_service.status_of

    def status_of(agent: Any, **kwargs: Any) -> Any:
        shared.append(fleet_service._ONE_ANSWER.get() is not None)
        return real(agent, **kwargs)

    monkeypatch.setattr(fleet_service, "status_of", status_of)
    assert [found.stopped for found in autostop.reap_finished([project])] == [True]
    assert shared[:2] == [True, False] and not any(shared[1:])
