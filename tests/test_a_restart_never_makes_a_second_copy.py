"""A restart brings an agent back once: one conversation, at most one live agent (#1014).

Two restarts of one agent at about the same time both succeeded. The second met the first's
live label, took the next one as a new spawn does (``merge-2``), and resumed the same session:
two agents worked from one conversation. rlx's own revive of a killed agent, Restart all and
a hand-over's replacement met a person's restart the same way. Now the row an agent is brought
back with is written only while no live row holds its label or its session; the loser closes
its own window and says who is back, and a new agent still gets the next label.

The other half is as much the point: a row the store calls live whose agent is gone (its window
closed, its tmux server or the machine restarted) never stands in a restart's way.

Each race is made to happen, not waited for: the other restart runs whole inside the first
one, at the step named (:func:`_meanwhile`).
"""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from aisquare.cli import launch as launch_module
from aisquare.cli.app import app
from aisquare.cli.ui.views import fleet_bulk
from aisquare.core import launch_seal, orchestrator
from aisquare.core import tmux as tmux_core
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxError, WindowInfo
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import (
    come_back,
    delivery,
    first_run,
    home_migration,
    hooks,
    needs,
    power_saver,
    quit_choices,
    revive,
)
from aisquare.services import fleet as fleet_service
from aisquare.services import project as project_service
from aisquare.services import team as team_service
from aisquare.services.captain import brain
from aisquare.services.captain import state as captain_state
from tests import test_fleet_auto_admission as admission_suite
from tests import test_fleet_service as fleet_suite
from tests.test_fleet_auto_admission import Machine
from tests.test_fleet_service import (
    FakeTmux,
    _add_task,
    _coder,
    _events,
    _first_lines,
    _flag,
    _on_disk,
    _two_slots_with_usage,
    _with_transcript,
)

tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project
machine = admission_suite.machine
nudges = admission_suite.nudges  # autouse: no manager is woken for real

LABEL = "merge"
SIGTERM = 143
EARLY = "_respawn"
"""The other restart lands after this one read the agent, before it starts anything."""
AT_THE_WRITE = "_write_row"
"""The other restart lands once this one's window is open, before its row is written."""
WHEN = pytest.mark.parametrize("when", [EARLY, AT_THE_WRITE])


@pytest.fixture(autouse=True)
def _a_calm_fleet(tmux: FakeTmux, claude_on_path: Path, machine: Machine) -> None:
    """Claude Code at its idle box in every pane, on a machine with room."""
    tmux.draws_box = tmux.box_at_once = True


def _agent(project: ProjectInfo, tmp_path: Path, label: str = LABEL, **kwargs: Any) -> FleetAgent:
    """A running coder whose conversation is on disk: bringing it back resumes it."""
    agent = _coder(project, label=label, **kwargs)
    _on_disk(agent, tmp_path)
    return agent


def _killed(tmux: FakeTmux, project: ProjectInfo, agent: FleetAgent) -> FleetAgent:
    """``agent`` ended by a signal from outside rlx, as the next listing records it."""
    tmux.die(agent.pane_id, SIGTERM)
    fleet_service.list_agents(project)
    row = _row(agent.id)
    assert (row.ended_by, row.exit_status) == ("died", SIGTERM), "the premise"
    return row


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _row(agent_id: str) -> FleetAgent:
    with store_session() as store:
        row = store.get_fleet_agent(agent_id)
    assert row is not None
    return row


def _live(project: ProjectInfo) -> list[FleetAgent]:
    with store_session() as store:
        return store.fleet_agents(project.id, live_only=True)


def _windows(tmux: FakeTmux, conversation: str) -> list[str]:
    """The panes that stand, alive, in which a ``claude`` of ``conversation`` was started."""
    return [
        str(spawned["pane_id"])
        for spawned in tmux.spawned
        if (facts := tmux.facts.get(str(spawned["pane_id"]))) is not None
        and not facts.dead
        and any(conversation in word for word in spawned["command"])  # type: ignore[attr-defined]
    ]


def _session_of(tmux: FakeTmux, row: FleetAgent) -> str:
    """The tmux session that holds ``row``'s window."""
    [name] = [
        name for name, held in tmux.sessions.items() if row.pane_id in {w.pane_id for w in held}
    ]
    return name


def _one_copy(tmux: FakeTmux, project: ProjectInfo, was: FleetAgent) -> FleetAgent:
    """The one live agent on ``was``'s conversation: under its own label, in one window."""
    assert was.session_id is not None
    here = [row for row in _live(project) if row.session_id == was.session_id]
    assert [row.label for row in here] == [was.label]
    assert not [row for row in _live(project) if row.label.startswith(f"{was.label}-")]
    assert _windows(tmux, was.session_id) == [here[0].pane_id], "and one window"
    return here[0]


def _meanwhile(monkeypatch: pytest.MonkeyPatch, when: str, other: Callable[[], Any]) -> list[Any]:
    """``other`` runs whole, once, as the next call of ``fleet.<when>`` begins: a second hand's
    restart that lands there. What it returned is in the list."""
    real = getattr(fleet_service, when)
    waiting, came = [other], []

    def step(*args: Any, **kwargs: Any) -> Any:
        if waiting:
            came.append(waiting.pop()())
        return real(*args, **kwargs)

    monkeypatch.setattr(fleet_service, when, step)
    return came


def _restart(project: ProjectInfo, label: str = LABEL, **kwargs: Any) -> Any:
    return fleet_service.restart(project, label, **kwargs)


def _starts(tmux: FakeTmux) -> list[str]:
    """The row id each window was opened for, in order."""
    return [str(each["env"][orchestrator.FLEET_AGENT_ENV_VAR]) for each in tmux.spawned]  # type: ignore[index]


# --- the reported cases: two hands on one agent --------------------------------------------------


@WHEN
def test_two_restarts_of_one_agent_bring_back_one(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    dead = _killed(tmux, project, _agent(project, tmp_path))
    came = _meanwhile(monkeypatch, when, lambda: _restart(project))

    with pytest.raises(fleet_service.AlreadyBack) as refused:
        _restart(project)

    back = _one_copy(tmux, project, dead)
    assert back.id == came[0].started.id == refused.value.live.id
    assert len(tmux.spawned) == (2 if when == EARLY else 3), "seen early, it opens no window"
    said = str(refused.value)
    assert said.startswith(f"{LABEL} is already back ({back.id}, started "), said
    assert " s ago)" in said and "no second copy" in said


def test_the_loser_closes_its_window_and_leaves_no_record_of_it(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dead = _killed(tmux, project, _agent(project, tmp_path))
    _meanwhile(monkeypatch, AT_THE_WRITE, lambda: _restart(project))
    since = datetime.now(tz=UTC) - timedelta(minutes=1)

    with pytest.raises(fleet_service.AlreadyBack):
        _restart(project)

    back = _one_copy(tmux, project, dead)
    # The loser's window opened first: the winner restarted while it was on its way to its row.
    _, loser, winner = _starts(tmux)
    assert winner == back.id
    pane = str(tmux.spawned[1]["pane_id"])
    assert pane in tmux.killed and pane not in tmux.facts
    with store_session() as store:
        assert store.get_fleet_agent(loser) is None
    # No start of it reads as under way (rlx's quit waits those out), and its first message,
    # which no launch will read now, is not left on disk.
    assert not launch_seal.recorded(loser) and not launch_seal.window_recorded(loser)
    assert not fleet_service.starts_under_way(since)
    assert loser not in {each.row_id for each in launch_seal.project_windows(project.id)}
    command = tmux.spawned[1]["command"]
    assert isinstance(command, list)
    first = _flag(command, delivery.FIRST_PROMPT_FLAG)
    assert first is not None and not Path(first).exists()


@WHEN
def test_a_revive_beside_a_persons_restart_reads_it_as_already_back(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    """Not brought back by rlx, and no failure: no notice, and no refusal kept on the row."""
    dead = _killed(tmux, project, _agent(project, tmp_path))
    came = _meanwhile(monkeypatch, when, lambda: _restart(project))
    assert dead.ended_at is not None

    look = revive.look_for_killed(now=dead.ended_at + timedelta(seconds=20))

    assert _one_copy(tmux, project, dead).id == came[0].started.id
    assert [(one.row.id, one.outcome) for one in look.revived] == [(dead.id, "already")]
    assert "already back" in (look.revived[0].why or "")
    assert look.back == 0 and look.notice is None
    with store_session() as store:
        assert revive.revive_marks(store)[dead.id].state == "done"
        assert revive._revived(store) == {}, "not rlx's own once in ten minutes"
    assert all(needs.agent_need(one) is None for one in fleet_service.list_agents(project))


@WHEN
def test_a_persons_restart_beside_a_revive_is_told_it_is_back(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    dead = _killed(tmux, project, _agent(project, tmp_path))
    assert dead.ended_at is not None
    due = dead.ended_at + timedelta(seconds=20)
    came = _meanwhile(monkeypatch, when, lambda: revive.look_for_killed(now=due))

    with pytest.raises(fleet_service.AlreadyBack):
        _restart(project)

    assert came[0].back == 1
    assert _one_copy(tmux, project, dead).spawned_by == revive.ACTOR


@WHEN
@pytest.mark.parametrize("first", ["the revive", "the manager"])
def test_a_manager_that_restarts_the_agent_a_revive_is_starting(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    when: str,
    first: str,
) -> None:
    """The release check's live case: the exit wakes the manager, which runs ``fleet restart``
    as the revive starts the agent. ``first`` is whose start was under way when the other's
    ran whole; one agent is live at the end, and the one that lost says it is already back."""
    manager = fleet_service.spawn(project, "manager").agent
    dead = _killed(tmux, project, _agent(project, tmp_path))
    assert dead.ended_at is not None and manager.session_id is not None
    due = dead.ended_at + timedelta(seconds=20)
    command = ["--json", "fleet", "restart", LABEL, "--as", manager.session_id]
    monkeypatch.chdir(project.root)

    def by_the_manager() -> Any:
        return CliRunner().invoke(app, command)

    def by_rlx() -> revive.Look:
        return revive.look_for_killed(now=due)

    if first == "the revive":
        came = _meanwhile(monkeypatch, when, by_the_manager)
        look, told = by_rlx(), came[0]
        assert told.exit_code == 0, told.output
        assert [one.outcome for one in look.revived] == ["already"]
        said = look.revived[0].why or ""
    else:
        came = _meanwhile(monkeypatch, when, by_rlx)
        told, look = by_the_manager(), came[0]
        assert told.exit_code == 1 and look.back == 1
        said = json.loads(told.output.strip().splitlines()[-1])["detail"]

    back = _one_copy(tmux, project, dead)
    assert said.startswith(f"{LABEL} is already back ({back.id}, started "), said
    assert {row.label for row in _live(project)} == {LABEL, "manager"}


def test_a_revive_of_an_agent_restarted_since_the_look_is_already_back(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The restart ends before the revive's own begins: its pin to the dead row says so."""
    dead = _killed(tmux, project, _agent(project, tmp_path))
    assert dead.ended_at is not None

    def restart(*args: Any, **kwargs: Any) -> Any:
        _restart(project)
        return fleet_service.restart(*args, **kwargs)

    look = revive.look_for_killed(now=dead.ended_at + timedelta(seconds=20), restart=restart)

    assert [one.outcome for one in look.revived] == ["already"]
    _one_copy(tmux, project, dead)


@WHEN
def test_restart_all_beside_a_restart_reports_it_already_back(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    """Skipped, naming who is back; the run is no failure, and the manager it restarts after
    its team is not told to bring that agent back."""
    manager = fleet_service.spawn(project, "manager").agent
    _on_disk(manager, tmp_path)
    dead = _killed(tmux, project, _agent(project, tmp_path))
    came = _meanwhile(monkeypatch, when, lambda: _restart(project))

    report = fleet_service.bulk("restart")

    back = _one_copy(tmux, project, dead)
    assert back.id == came[0].started.id
    by_label = {receipt.agent.label: receipt for receipt in report.receipts}
    mine = by_label[LABEL]
    assert mine.outcome == "skipped" and mine.already_back
    assert f"{LABEL} is already back ({back.id}" in (mine.why or "")
    assert by_label["manager"].outcome == "done" and report.ok
    told = _first_lines(tmux, by_label["manager"].result.started.pane_id)  # type: ignore[union-attr]
    assert told and LABEL not in told[0], told


@pytest.mark.parametrize("other", ["restarts too", "has restarted"])
def test_an_agent_whose_tmux_session_closes_as_it_restarts_comes_back(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    other: str,
) -> None:
    """All of a project's agents restarted at once: each ends its own window first, and the last
    one takes the session with it that another's new window was to go into."""
    tmux.spawn_window("another-project", name="x", cwd=tmp_path, command=["x"])  # tmux runs on
    one = _agent(project, tmp_path)
    two = _agent(project, tmp_path, label="coder-2")
    opens, asked = tmux.spawn_window, []

    def closing(session: str, **window: Any) -> WindowInfo:
        asked.append(session)
        if len(asked) == 1:
            tmux.kill_window(two.pane_id)
            if other == "has restarted":
                fleet_service.restart(project, two.label)
        return opens(session, **window)

    monkeypatch.setattr(tmux, "spawn_window", closing)
    back = fleet_service.restart(project, one.label).started
    assert back.ended_at is None and back.label == one.label
    assert asked[0].startswith("$"), "into the one it had"
    if other == "has restarted":
        assert len(tmux.sessions) == 2, "beside the other one again"


@pytest.mark.parametrize("says", [True, False])
def test_a_window_tmux_refuses_is_opened_nowhere_else_unless_its_session_is_gone(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    says: bool,
) -> None:
    """A tmux that does not say whether the session is there has not said that it is gone."""
    one = _agent(project, tmp_path)
    _agent(project, tmp_path, label="coder-2")
    asked: list[str] = []

    def refused(session: str, **window: Any) -> WindowInfo:
        asked.append(session)
        if not says:
            monkeypatch.setattr(tmux, "has_session", lambda name: False)
            monkeypatch.setattr(tmux, "has_session_or_raise", silent)
        raise TmuxError("no space for a new pane")

    def silent(name: str) -> bool:
        raise TmuxError("no answer")

    monkeypatch.setattr(tmux, "spawn_window", refused)
    with pytest.raises(fleet_service.FleetError, match="no space for a new pane"):
        fleet_service.restart(project, one.label)
    assert len(asked) == 1


@WHEN
def test_a_second_restart_in_the_gap_of_a_running_agents_restart(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    nudges: list[str],
    when: str,
) -> None:
    """The first stopped the agent to hand it over; the second, finding it down, brings it back
    first. The task it held is still its own, no exit is announced and no manager woken."""
    agent = _agent(project, tmp_path)
    task = _add_task(project, "merge the queue")
    team_service.claim_task(task.id, session_ref=agent.session_id or "")
    came = _meanwhile(monkeypatch, when, lambda: _restart(project))

    with pytest.raises(fleet_service.AlreadyBack):
        _restart(project)

    back = _one_copy(tmux, project, agent)
    assert back.id == came[0].started.id
    with store_session() as store:
        held = store.get_task(task.id)
    assert held is not None and (held.status, held.claimed_by) == ("doing", agent.session_id)
    assert _events(project, "agent_exited") == [] and nudges == []


@pytest.mark.parametrize("how", ["restart", "move", "limit"])
def test_two_starts_that_make_the_projects_session_at_once_leave_the_task_with_the_first(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    nudges: list[str],
    how: str,
) -> None:
    """The project's only agent, stopped, takes its tmux session with it: two starts then make
    the next one at the same moment, and tmux refuses the second its name. It gave the task
    back and called the agent that runs an exit, and a second agent could take the task."""
    _two_slots_with_usage(monkeypatch, work=95, personal=10)
    agent = _agent(project, tmp_path, account="2")
    task = _add_task(project, "merge the queue")
    team_service.claim_task(task.id, session_ref=agent.session_id or "")
    came = _meanwhile(monkeypatch, "open_window", lambda: _restart(project))

    if how == "limit":
        hooks.hand_over(agent.session_id or "", reason="session limit")
        assert _events(project, "handover_failed") == []
    else:
        with pytest.raises(fleet_service.AlreadyBack):
            _restart(project) if how == "restart" else fleet_service.switch(project, LABEL, to="3")

    back = _one_copy(tmux, project, agent)
    assert back.id == came[0].started.id
    with store_session() as store:
        held = store.get_task(task.id)
    assert held is not None and (held.status, held.claimed_by) == ("doing", agent.session_id)
    assert _events(project, "agent_exited") == [] and nudges == []
    lost = [start for start in _starts(tmux) if start not in (agent.id, back.id)]
    assert len(lost) == 1 and not launch_seal.recorded(lost[0])
    assert list(tmux.sessions) == [_session_of(tmux, back)], "the session it made is gone again"


def test_a_start_that_fails_with_nobody_back_still_gives_the_task_back(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = _agent(project, tmp_path)
    task = _add_task(project, "merge the queue")
    team_service.claim_task(task.id, session_ref=agent.session_id or "")

    def no_room(*args: Any, **kwargs: Any) -> Any:
        raise TmuxError("no space for a new window (fake)")

    monkeypatch.setattr(fleet_service, "open_window", no_room)

    with pytest.raises(fleet_service.FleetError, match="no space for a new window"):
        _restart(project)

    with store_session() as store:
        held = store.get_task(task.id)
    assert held is not None and (held.status, held.claimed_by) == ("todo", None)
    assert _live(project) == [] and len(_events(project, "agent_exited")) == 1


def test_two_new_agents_that_make_the_projects_session_at_once_are_both_found(
    tmux: FakeTmux, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two agents of one project, not two copies: both run, the second in a session of its own,
    and what reads, types into, joins and ends the project's agents finds both."""
    came = _meanwhile(
        monkeypatch,
        "open_window",
        lambda: fleet_service.spawn(project, "coder", label="one", worktree=False),
    )

    two = fleet_service.spawn(project, "coder", label="two", worktree=False).agent
    one = came[0].agent

    made = {_session_of(tmux, one), _session_of(tmux, two)}
    assert len(made) == 2 and set(tmux.sessions) == made
    listed = {status.agent.id: status.state for status in fleet_service.list_agents(project)}
    assert set(listed) == {one.id, two.id} and not {"exited", "lost"} & set(listed.values())
    for row in (one, two):
        place = fleet_service.resolve_place(row)
        assert isinstance(place, fleet_service.Placed) and place.pane.pane_id == row.pane_id
    three = fleet_service.spawn(project, "coder", label="three", worktree=False).agent
    assert _session_of(tmux, three) in made, "the next one joins"

    fleet_service.stop(project, "two", force=True)
    assert {row.label for row in _live(project)} == {"one", "three"}
    fleet_service.shutdown(project, force=True)
    assert _live(project) == [] and tmux.sessions == {}


def test_the_task_of_a_running_agent_goes_back_when_the_one_in_the_gap_started_fresh(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one that is back has a conversation of its own and took no claim: parked on the old
    one, the task would have been nobody's until its lease ran out."""
    agent = _agent(project, tmp_path)
    task = _add_task(project, "merge the queue")
    team_service.claim_task(task.id, session_ref=agent.session_id or "")
    came = _meanwhile(monkeypatch, EARLY, lambda: _restart(project, fresh=True))

    with pytest.raises(fleet_service.AlreadyBack):
        _restart(project)

    [back] = _live(project)
    assert back.id == came[0].started.id and back.label == LABEL
    assert back.session_id != agent.session_id
    with store_session() as store:
        held = store.get_task(task.id)
    assert held is not None and (held.status, held.claimed_by) == ("todo", None)


@WHEN
def test_an_agent_with_its_own_worktree_comes_back_once_and_its_tree_stays(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    if when == AT_THE_WRITE:
        # The first holds the repository's branch lock from its tree to its row.
        monkeypatch.setattr(
            fleet_service, "_branches_locked", lambda common, **_: contextlib.nullcontext()
        )
    dead = _killed(tmux, project, _agent(project, tmp_path, worktree=True))
    _meanwhile(monkeypatch, when, lambda: _restart(project))

    with pytest.raises(fleet_service.AlreadyBack):
        _restart(project)

    back = _one_copy(tmux, project, dead)
    assert back.cwd == dead.cwd and (back.cwd / ".git").exists()


@WHEN
def test_a_manager_comes_back_once(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    manager = fleet_service.spawn(project, "manager").agent
    _on_disk(manager, tmp_path)
    dead = _killed(tmux, project, manager)
    _meanwhile(monkeypatch, when, lambda: _restart(project, "manager"))

    with pytest.raises(fleet_service.AlreadyBack, match="manager is already back"):
        _restart(project, "manager")

    _one_copy(tmux, project, dead)


@pytest.mark.parametrize(
    "role", ["manager", pytest.param("captain", marks=pytest.mark.needs_captain)]
)
def test_the_one_manager_or_captain_another_restart_brought_back_is_already_back(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
) -> None:
    """The other restart lands after this one's early look: the guard that keeps one manager a
    project, and one captain a home, met it, and called an agent that is back a refusal."""
    if role == "captain":
        brain.start()
        where = captain_state.home_project()
        [one] = _live(where)
    else:
        where, one = project, fleet_service.spawn(project, role).agent
    _on_disk(one, tmp_path)
    dead = _killed(tmux, where, one)
    look = fleet_service._refuse_a_second_copy
    other = [lambda: _restart(where, one.label)]

    def then_the_other(*args: Any, **kwargs: Any) -> None:
        look(*args, **kwargs)
        if other and "but" not in kwargs:  # spawn's own look, not the restart's before it
            other.pop()()

    monkeypatch.setattr(fleet_service, "_refuse_a_second_copy", then_the_other)

    with pytest.raises(fleet_service.AlreadyBack, match=f"{one.label} is already back"):
        _restart(where, one.label)

    assert other == []
    _one_copy(tmux, where, dead)


@pytest.mark.parametrize("fresh", [False, True])
def test_a_fresh_start_and_a_resume_at_once_bring_back_one(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fresh: bool,
) -> None:
    """Two conversations by then, and still one agent: they share the label."""
    _killed(tmux, project, _agent(project, tmp_path))
    came = _meanwhile(monkeypatch, AT_THE_WRITE, lambda: _restart(project, fresh=not fresh))

    with pytest.raises(fleet_service.AlreadyBack):
        _restart(project, fresh=fresh)

    assert [(row.id, row.label) for row in _live(project)] == [(came[0].started.id, LABEL)]


def test_the_command_says_it_is_already_back_and_exits_1(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dead = _killed(tmux, project, _agent(project, tmp_path))
    came = _meanwhile(monkeypatch, AT_THE_WRITE, lambda: _restart(project))
    monkeypatch.chdir(project.root)

    result = CliRunner().invoke(app, ["--json", "fleet", "restart", LABEL])

    assert result.exit_code == 1
    said = json.loads(result.output.strip().splitlines()[-1])
    assert said["error"] == "fleet_error"
    assert f"{LABEL} is already back ({came[0].started.id}" in said["detail"]
    _one_copy(tmux, project, dead)


# --- under another label -------------------------------------------------------------------------


def _copy_of(project: ProjectInfo, agent: FleetAgent, label: str, **kwargs: Any) -> FleetAgent:
    """A second live agent on ``agent``'s conversation under ``label``: what #1014 left behind,
    or a ``/resume`` typed in another agent's window."""
    twin = _coder(project, label=label, **kwargs)
    with store_session() as store:
        store.upsert_fleet_agent(twin.model_copy(update={"session_id": agent.session_id}))
        session = store.get_session(agent.session_id or "")
    twin = _row(twin.id)
    assert session is not None and session.transcript_path is not None
    _with_transcript(twin, Path(session.transcript_path))
    return twin


def test_a_conversation_open_under_another_label_is_not_started_again(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    agent = _agent(project, tmp_path)
    twin = _copy_of(project, agent, "merge-2")
    _killed(tmux, project, agent)
    opened = len(tmux.spawned)

    with pytest.raises(fleet_service.AlreadyBack) as refused:
        _restart(project)

    said = str(refused.value)
    assert refused.value.live.id == twin.id
    assert said.startswith(f"{LABEL}'s conversation is open in merge-2 ({twin.id}, started ")
    assert "fleet stop" in said and said.rstrip().endswith("ends that one")
    assert len(tmux.spawned) == opened and [row.id for row in _live(project)] == [twin.id]


@pytest.mark.parametrize("how", ["restart", "restart --fresh", "switch"])
def test_a_running_agent_is_not_stopped_for_a_start_that_would_be_refused(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    _two_slots_with_usage(monkeypatch, work=95, personal=10)
    agent = _agent(project, tmp_path, account="2")
    twin = _copy_of(project, agent, "merge-2")

    with pytest.raises(fleet_service.AlreadyBack, match="open in merge-2"):
        if how == "switch":
            fleet_service.switch(project, LABEL, to="3")
        else:
            _restart(project, fresh=how == "restart --fresh")

    assert {row.id for row in _live(project)} == {agent.id, twin.id}
    assert tmux.typed == [] and tmux.killed == []


def test_a_dead_agent_may_start_fresh_beside_its_conversation(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """``--fresh`` begins a conversation of its own: the way out that stops nobody."""
    agent = _agent(project, tmp_path)
    twin = _copy_of(project, agent, "merge-2")
    _killed(tmux, project, agent)

    back = _restart(project, fresh=True).started

    assert back.label == LABEL and back.session_id not in (None, twin.session_id)
    assert {row.id for row in _live(project)} == {back.id, twin.id}


# --- a row left live by an agent that is gone stops nothing --------------------------------------


def _gone(tmux: FakeTmux, how: str, monkeypatch: pytest.MonkeyPatch, *agents: FleetAgent) -> None:
    """Each agent's process is gone and nothing recorded it: its row reads live still."""
    if how == "its window was closed":
        for agent in agents:
            tmux.vanish(agent.pane_id)
    elif how == "it exited in its window":
        for agent in agents:
            tmux.die(agent.pane_id, 1)
    else:
        tmux.kill_server()
        if how == "the machine restarted":
            monkeypatch.setattr(tmux_core, "boot_id", lambda: "b00t-2")
    assert all(_row(agent.id).ended_at is None for agent in agents), "the premise"


GONE = pytest.mark.parametrize(
    "how",
    [
        "its window was closed",
        "it exited in its window",
        "the tmux server ended",
        "the machine restarted",
    ],
)


@pytest.fixture
def _first_boot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tmux_core, "boot_id", lambda: "b00t-1")


@GONE
@pytest.mark.usefixtures("_first_boot")
def test_an_agent_whose_row_is_wrongly_live_comes_back(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    agent = _agent(project, tmp_path)
    _gone(tmux, how, monkeypatch, agent)

    receipt = _restart(project)

    assert receipt.resumed and not receipt.was_running
    assert _one_copy(tmux, project, agent).id == receipt.started.id
    assert _row(agent.id).ended_by == "died"


@GONE
@pytest.mark.usefixtures("_first_boot")
def test_a_copy_that_is_gone_too_does_not_keep_an_agent_down(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    """Both copies the bug left are gone, and both rows read live: the first restart brings the
    agent back, and only then does the other have a live copy to be refused for."""
    agent = _agent(project, tmp_path)
    twin = _copy_of(project, agent, "merge-2")
    _gone(tmux, how, monkeypatch, agent, twin)

    receipt = _restart(project)

    assert receipt.resumed and receipt.started.label == LABEL
    assert [row.id for row in _live(project)] == [receipt.started.id]
    assert _row(twin.id).ended_by == "died"
    with pytest.raises(fleet_service.AlreadyBack, match=f"open in {LABEL} "):
        _restart(project, "merge-2")


@pytest.mark.parametrize("how", ["its window was closed", "it exited in its window"])
def test_the_other_restarts_agent_that_died_at_once_leaves_the_label_to_this_one(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    dead = _killed(tmux, project, _agent(project, tmp_path))

    def other() -> FleetAgent:
        started: FleetAgent = _restart(project).started
        _gone(tmux, how, monkeypatch, started)
        return started

    came = _meanwhile(monkeypatch, AT_THE_WRITE, other)

    receipt = _restart(project)

    assert receipt.started.label == LABEL and receipt.started.id != came[0].id
    assert [row.id for row in _live(project)] == [receipt.started.id]
    assert receipt.started.session_id == dead.session_id
    assert _row(came[0].id).ended_by == "died"


@pytest.mark.parametrize("how", ["does not answer", "lost its socket file"])
def test_a_copy_that_may_still_run_is_never_taken_for_gone(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    """A tmux that does not answer, or a server no client reaches, is no evidence that the
    agent is gone: its row is left as it is, nothing is killed, and nothing is started."""
    agent = _agent(project, tmp_path)
    twin = _copy_of(project, agent, "merge-2")
    _killed(tmux, project, agent)
    opened = len(tmux.spawned)
    if how == "does not answer":
        tmux.answers_raises = "timed out after 30 s (fake)"
    else:
        tmux.running = tmux.socket_file = False

    with pytest.raises(fleet_service.FleetError) as refused:
        fleet_service._refuse_a_second_copy(project, LABEL, agent.session_id)

    assert isinstance(refused.value, fleet_service.AlreadyBack)
    assert _row(twin.id).ended_at is None
    assert len(tmux.spawned) == opened and tmux.killed == []


def test_an_agent_a_hand_over_is_stopping_is_never_taken_for_gone(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """Its window is gone between the stop and its replacement: its row is the hand-over's to
    end, and its claims wait for the one that is coming."""
    agent = _agent(project, tmp_path)
    assert agent.session_id is not None
    with store_session() as store:
        store.touch_session(agent.session_id, state=team_service.HANDOVER_STATE)
    tmux.vanish(agent.pane_id)

    with pytest.raises(fleet_service.AlreadyBack):
        fleet_service._refuse_a_second_copy(project, "merge-2", agent.session_id)

    assert _row(agent.id).ended_at is None


def test_ending_a_copy_that_is_gone_keeps_the_task_of_the_agent_that_moves(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The two shared the session, and with it the claims: they are the running agent's."""
    _two_slots_with_usage(monkeypatch, work=95, personal=10)
    agent = _agent(project, tmp_path, account="2")
    twin = _copy_of(project, agent, "merge-2")
    task = _add_task(project, "merge the queue")
    team_service.claim_task(task.id, session_ref=agent.session_id or "")
    tmux.vanish(twin.pane_id)

    moved = fleet_service.switch(project, LABEL, to="3")

    assert moved.resumed and moved.started.account_slot == 3
    assert _one_copy(tmux, project, agent).id == moved.started.id
    with store_session() as store:
        held = store.get_task(task.id)
    assert held is not None and (held.status, held.claimed_by) == ("doing", agent.session_id)


def test_a_row_ended_while_its_agent_still_runs_is_a_copy_too(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """Running is what the window says, never the row: an older agent of the label the store
    calls ended, in a window that runs, keeps the label from the one brought back."""
    first = _agent(project, tmp_path)
    with store_session() as store:
        store.end_fleet_agent(first.id, ended_by="died")
    second = _agent(project, tmp_path, "merge-b")
    with store_session() as store:
        store._conn.execute("UPDATE fleet_agent SET label = ? WHERE id = ?", (LABEL, second.id))  # type: ignore[attr-defined]
        store._conn.commit()  # type: ignore[attr-defined]
    launch_seal.relabel(second.id, LABEL)
    _killed(tmux, project, second)

    with pytest.raises(fleet_service.AlreadyBack) as refused:
        _restart(project)

    assert refused.value.live.id == first.id and _live(project) == []


# --- what must go on working ---------------------------------------------------------------------


def test_a_new_agent_still_gets_the_next_label(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = _agent(project, tmp_path)

    second = fleet_service.spawn(project, "coder", label=LABEL, worktree=False)
    came = _meanwhile(
        monkeypatch,
        AT_THE_WRITE,
        lambda: fleet_service.spawn(project, "coder", label="review", worktree=False),
    )
    raced = fleet_service.spawn(project, "coder", label="review", worktree=False)

    assert second.agent.label == "merge-2" and any("using 'merge-2'" in n for n in second.notes)
    assert (came[0].agent.label, raced.agent.label) == ("review", "review-2")
    assert len({row.session_id for row in _live(project)}) == 4 == len(_live(project))
    assert agent.id in {row.id for row in _live(project)}


def test_a_restart_beside_a_new_agent_that_took_the_label_is_refused_naming_it(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _killed(tmux, project, _agent(project, tmp_path))
    came = _meanwhile(
        monkeypatch,
        AT_THE_WRITE,
        lambda: fleet_service.spawn(project, "coder", label=LABEL, worktree=False),
    )

    with pytest.raises(fleet_service.AlreadyBack) as refused:
        _restart(project)

    assert refused.value.live.id == came[0].agent.id
    assert [row.id for row in _live(project)] == [came[0].agent.id]


@pytest.mark.parametrize("fresh", [False, True])
def test_a_hand_over_to_another_account_still_moves_the_agent_and_its_task(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fresh: bool,
) -> None:
    _two_slots_with_usage(monkeypatch, work=95, personal=10)
    agent = _agent(project, tmp_path, account="2")
    task = _add_task(project, "merge the queue")
    team_service.claim_task(task.id, session_ref=agent.session_id or "")

    moved = fleet_service.switch(project, LABEL, fresh=fresh, automatic=True)

    assert moved.started.label == LABEL and moved.started.account_slot == 3
    assert moved.resumed is not fresh
    assert (moved.started.session_id == agent.session_id) is not fresh
    assert [row.id for row in _live(project)] == [moved.started.id]
    with store_session() as store:
        held = store.get_task(task.id)
    assert held is not None
    assert (held.status, held.claimed_by) == ("doing", moved.started.session_id)


@WHEN
def test_a_hand_over_a_restart_beat_leaves_one_agent_with_its_task(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    nudges: list[str],
    when: str,
) -> None:
    """The hand-over's worker at a usage limit: a note on the board, and no manager woken."""
    _two_slots_with_usage(monkeypatch, work=95, personal=10)
    agent = _agent(project, tmp_path, account="2")
    task = _add_task(project, "merge the queue")
    team_service.claim_task(task.id, session_ref=agent.session_id or "")
    _meanwhile(monkeypatch, when, lambda: _restart(project))

    hooks.hand_over(agent.session_id or "", reason="session limit")

    back = _one_copy(tmux, project, agent)
    assert back.spawned_by == "user"
    with store_session() as store:
        held = store.get_task(task.id)
    assert held is not None and (held.status, held.claimed_by) == ("doing", agent.session_id)
    assert _events(project, "handover_failed") == [] and nudges == []
    assert any(f"{LABEL} is already back" in text for text in _events(project, "note"))


def test_a_hand_over_refused_for_a_copy_that_runs_is_the_managers_to_see(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _two_slots_with_usage(monkeypatch, work=95, personal=10)
    agent = _agent(project, tmp_path, account="2")
    twin = _copy_of(project, agent, "merge-2", account="2")

    # The session names one of its two rows (``fleet_agent_for_session``: the newer).
    hooks.hand_over(agent.session_id or "", reason="session limit")

    assert {row.id for row in _live(project)} == {agent.id, twin.id} and tmux.killed == []
    [said] = _events(project, "handover_failed")
    assert f"merge-2's conversation is open in {LABEL} (" in said


@WHEN
def test_two_resumes_of_a_paused_agent_bring_back_one_with_its_task(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    agent = _agent(project, tmp_path)
    task = _add_task(project, "merge the queue")
    team_service.claim_task(task.id, session_ref=agent.session_id or "")
    fleet_service.bulk("pause", projects=[project])
    assert _live(project) == [] and _row(agent.id).paused_at is not None, "the premise"
    came = _meanwhile(monkeypatch, when, lambda: _restart(project, verb="resume"))

    report = fleet_service.bulk("resume", projects=[project])

    [receipt] = report.receipts
    assert receipt.outcome == "skipped" and receipt.already_back and report.ok
    assert _one_copy(tmux, project, agent).id == came[0].started.id
    with store_session() as store:
        held = store.get_task(task.id)
    assert held is not None and (held.status, held.claimed_by) == ("doing", agent.session_id)
    assert not fleet_service.is_paused(project)


def test_pause_and_resume_still_bring_the_agent_back(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    agent = _agent(project, tmp_path)
    fleet_service.bulk("pause", projects=[project])

    report = fleet_service.bulk("resume", projects=[project])

    assert [receipt.outcome for receipt in report.receipts] == ["done"]
    _one_copy(tmux, project, agent)


def _two_paused_copies(project: ProjectInfo, tmp_path: Path) -> tuple[FleetAgent, FleetAgent]:
    """``merge`` and ``merge-2`` on one conversation, as #1014 left them, after Pause all."""
    agent = _agent(project, tmp_path)
    twin = _copy_of(project, agent, "merge-2")
    fleet_service.bulk("pause", projects=[project])
    rows = _row(agent.id), _row(twin.id)
    assert all(row.paused_at is not None for row in rows), "the premise"
    assert fleet_service.is_paused(project), "the premise"
    return rows


def test_resume_all_of_two_copies_brings_one_back_and_ends_the_projects_pause(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """The copy refused as already back stays paused, and no resume will ever bring it back: it
    paused the project again after each one, whose manager then spawned nothing and whose
    killed agents rlx left down."""
    agent, twin = _two_paused_copies(project, tmp_path)

    for _ in range(2):  # and the next Resume all is no different
        report = fleet_service.bulk("resume", projects=[project])

        assert report.ok and report.kept == ()
        assert not fleet_service.is_paused(project)
        [back] = _live(project)
        assert (back.label, back.session_id) == (LABEL, agent.session_id)
        assert _row(twin.id).paused_at is not None
        said = {receipt.agent.label: receipt.why for receipt in report.of("skipped")}
        assert f"open in {LABEL} ({back.id}" in (said["merge-2"] or "")


def test_a_resume_that_failed_still_keeps_the_project_paused_beside_a_copy(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the copy is not counted: an agent that did not come back is, as before."""
    fleet_service.spawn(project, "coder", label="other", worktree=False)
    _two_paused_copies(project, tmp_path)
    real = fleet_service.restart

    def one_fails(project: ProjectInfo, label: str, **kwargs: Any) -> Any:
        if label == "other":
            raise fleet_service.FleetError("tmux refused the window (fake)")
        return real(project, label, **kwargs)

    monkeypatch.setattr(fleet_service, "restart", one_fails)

    report = fleet_service.bulk("resume", projects=[project])

    assert [(kept.id, left) for kept, left in report.kept] == [(project.id, 1)]
    assert fleet_service.is_paused(project)


def test_resume_all_says_how_to_clear_the_copy_and_that_leaves_the_running_agent_alone(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The closing line, at a shell and in the app; and what it says to do, done: the copy is
    gone for good, and the agent that runs keeps its session and the task it holds."""
    agent, twin = _two_paused_copies(project, tmp_path)
    task = _add_task(project, "merge the queue")
    monkeypatch.chdir(project.root)

    result = CliRunner().invoke(app, ["fleet", "resume"])

    said = " ".join(result.output.split())
    with store_session() as store:
        named = store.get_project(project.id)  # by the codename its fleet has
    assert named is not None and named.codename is not None
    stop = project_service.fleet_command("stop", named, "merge-2")
    assert result.exit_code == 0, result.output
    assert f"merge-2 stays paused: {LABEL} runs its conversation — `{stop}` clears it" in said
    assert "stays fleet-paused" not in said and "brings them back" not in said
    report = fleet_service.bulk("resume", projects=[project])
    assert "merge-2 stays paused" in fleet_bulk.summary_text(report)
    assert "projects still paused" not in fleet_bulk.summary_text(report)

    with store_session() as store:  # the start hook of the one that is back
        store.touch_session(agent.session_id or "", state="working")
    team_service.claim_task(task.id, session_ref=agent.session_id or "")
    fleet_service.stop(project, "merge-2")

    assert (_row(twin.id).ended_by, _row(twin.id).paused_at) == ("stopped", None)
    with store_session() as store:
        held = store.get_task(task.id)
        session = store.get_session(agent.session_id or "")
    assert held is not None and (held.status, held.claimed_by) == ("doing", agent.session_id)
    assert session is not None and session.ended_at is None
    report = fleet_service.bulk("resume", projects=[project])
    assert [receipt.agent.label for receipt in report.receipts] == [LABEL] and report.copies == []


def test_power_saver_says_it_leaves_a_copy_paused(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """Turned off, it forgets the agent: said, or nothing would tell of it again."""
    agent = _agent(project, tmp_path)
    twin = _copy_of(project, agent, "merge-2")
    fleet_service.pause_agent(project, "merge-2", agent_id=twin.id)

    with pytest.raises(power_saver.StaysPaused, match=f"conversation is open in {LABEL} "):
        power_saver._resume(power_saver.Paused(twin.id, project.id, "merge-2", _utcnow()))

    assert [row.id for row in _live(project)] == [agent.id]


def test_a_stop_of_the_dead_row_as_it_restarts_still_wins(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dead = _killed(tmux, project, _agent(project, tmp_path))
    _meanwhile(
        monkeypatch, AT_THE_WRITE, lambda: fleet_service.stop(project, LABEL, agent_id=dead.id)
    )

    with pytest.raises(fleet_service.NoSuchAgent, match="was stopped meanwhile"):
        _restart(project)

    assert _live(project) == [] and _windows(tmux, dead.session_id or "") == []


# --- the callers that bring many back ------------------------------------------------------------


def _paused(tmux: FakeTmux, project: ProjectInfo, tmp_path: Path) -> FleetAgent:
    agent = _agent(project, tmp_path)
    fleet_service.pause_agent(project, LABEL, agent_id=agent.id)
    row = _row(agent.id)
    assert row.paused_at is not None, "the premise"
    return row


def test_rlxs_return_after_a_quit_counts_an_agent_resumed_by_hand_as_running(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits = _paused(tmux, project, tmp_path)
    want = come_back.Kept(
        agent_id=waits.id,
        project_id=project.id,
        label=LABEL,
        role=waits.role,
        at=datetime.now(tz=UTC) - timedelta(minutes=1),
        paused=True,
    )
    came = _meanwhile(monkeypatch, AT_THE_WRITE, lambda: _restart(project, verb="resume"))
    result = quit_choices.BroughtBack()

    stays = quit_choices._bring_one_back(want, result)

    assert not stays and result.failed == [] and result.left == []
    assert len(result.running) == 1 and LABEL in result.running[0]
    assert _one_copy(tmux, project, waits).id == came[0].started.id


def test_rlxs_return_after_a_quit_leaves_a_copy_of_an_agent_that_runs(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """Its conversation is open under another label: left, saying where, and no failure that
    the next start of rlx tries again."""
    agent = _agent(project, tmp_path)
    twin = _copy_of(project, agent, "merge-2")
    fleet_service.pause_agent(project, "merge-2", agent_id=twin.id)
    want = come_back.Kept(
        agent_id=twin.id,
        project_id=project.id,
        label="merge-2",
        role=twin.role,
        at=_utcnow() - timedelta(minutes=1),
    )
    result = quit_choices.BroughtBack()

    stays = quit_choices._bring_one_back(want, result)

    assert not stays and result.failed == [] and result.running == []
    [(who, why)] = result.left
    assert "merge-2" in who and f"open in {LABEL} ({agent.id}" in why


def test_the_other_callers_take_the_agent_that_is_back(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The home's move and power saver resume what they paused, and Welcome restarts what it
    finds down: each finds the agent another hand brought back, and none reports a failure."""
    waits = _paused(tmux, project, tmp_path)
    live = _coder(project, label="merge-b")
    as_back = live.model_copy(update={"label": LABEL})

    def already(*args: Any, **kwargs: Any) -> Any:
        raise fleet_service.AlreadyBack(f"{LABEL} is already back", as_back)

    monkeypatch.setattr(fleet_service, "restart", already)
    agent = home_migration.PausedAgent(
        project_id=project.id, project="repo", agent_id=waits.id, label=LABEL, role=waits.role
    )
    assert home_migration._resume_agent(agent, "go on") == live.id
    ps = power_saver.Paused(waits.id, project.id, LABEL, datetime.now(tz=UTC))
    assert power_saver._resume(ps) is False
    step = first_run._restart(already, project, waits)
    assert (step.outcome, step.agent) == ("running", as_back)


def test_a_message_that_wakes_an_agent_already_woken_is_filed_for_it(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = _agent(project, tmp_path)
    fleet_service.pause_agent(project, LABEL, agent_id=agent.id, finished="finished")
    came = _meanwhile(monkeypatch, AT_THE_WRITE, lambda: fleet_service.wake_parked(project, LABEL))

    told = fleet_service.tell(project, LABEL, "the queue has a new entry")

    assert _one_copy(tmux, project, agent).id == came[0].started.id
    assert told.typed == "no" and f"{LABEL} is already back" in told.how
    assert any("the queue has a new entry" in text for text in _events(project, "note"))


# --- the store's one statement -------------------------------------------------------------------


@pytest.fixture
def rows(project: ProjectInfo, tmp_path: Path) -> Iterator[Callable[..., FleetAgent]]:
    made = iter(range(1, 100))

    def row(label: str, session_id: str | None, **changes: Any) -> FleetAgent:
        n = next(made)
        return FleetAgent(
            id=f"agt_{n:026d}",
            project_id=project.id,
            label=label,
            role="coder",
            binary="claude",
            tmux_socket="asq-test",
            pane_id=f"%{n}",
            session_id=session_id,
            cwd=tmp_path,
            created_at=datetime.now(tz=UTC),
        ).model_copy(update=changes)

    yield row


def test_the_write_asks_the_label_and_the_session(rows: Callable[..., FleetAgent]) -> None:
    held = rows(LABEL, "s-1")
    with store_session() as store:
        store.upsert_fleet_agent(held)

        assert store.bring_back_fleet_agent(rows(LABEL, "s-2")) is None, "its label"
        assert store.bring_back_fleet_agent(rows("merge-2", "s-1")) is None, "its session"
        away = rows("merge-2", "s-1", project_id="prj_other")
        assert store.bring_back_fleet_agent(away) is None, "its session, in any project"
        assert store.bring_back_fleet_agent(rows(LABEL, None, project_id="prj_other")) is not None
        assert store.bring_back_fleet_agent(rows("other", None)) is not None

        found = store.fleet_copy_running_as(held.project_id, "merge-2", "s-1")
        assert found is not None and found.id == held.id
        assert store.fleet_copy_running_as(held.project_id, LABEL, "s-1", but=held.id) is None
        store.end_fleet_agent(held.id, ended_by="died")
        assert store.fleet_copy_running_as(held.project_id, LABEL, "s-1") is None
        assert store.bring_back_fleet_agent(rows(LABEL, "s-1")) is not None, "once it ended"


def test_the_write_reads_a_session_its_launch_bound(rows: Callable[..., FleetAgent]) -> None:
    """A Codex row's own column is empty until its first hook: its session is the bound one."""
    held = rows("codex-1", None)
    with store_session() as store:
        store.upsert_fleet_agent(held)
        store.set_meta(f"fleet-session:{held.id}", "s-codex")

        assert store.bring_back_fleet_agent(rows("codex-2", "s-codex")) is None
        found = store.fleet_copy_running_as(held.project_id, "codex-2", "s-codex")

    assert found is not None and (found.id, found.session_id) == (held.id, "s-codex")


def test_of_many_writes_at_once_one_is_made(rows: Callable[..., FleetAgent]) -> None:
    """Eight connections, one agent to bring back, half of them under a second label."""
    tries = [rows(LABEL if n % 2 else "merge-2", "s-1") for n in range(8)]
    with store_session():
        pass  # migrated before they all open it
    together = threading.Barrier(len(tries))
    written: list[str] = []
    failed: list[BaseException] = []

    def write(row: FleetAgent) -> None:
        try:
            with store_session() as store:
                together.wait(timeout=30)
                if store.bring_back_fleet_agent(row) is not None:
                    written.append(row.id)
        except BaseException as exc:
            failed.append(exc)

    threads = [threading.Thread(target=write, args=(row,)) for row in tries]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert failed == [] and len(written) == 1


# --- the window the refusal could not close ------------------------------------------------------


def test_a_window_tmux_would_not_close_begins_no_second_copy(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Its ``launch`` waits for a row that never comes, and began the agent all the same at the
    timeout: it reads whose conversation it was given, and ends."""
    dead = _killed(tmux, project, _agent(project, tmp_path))

    def other() -> Any:
        receipt = _restart(project)
        tmux.refuse_kills = True
        return receipt

    came = _meanwhile(monkeypatch, AT_THE_WRITE, other)
    with pytest.raises(fleet_service.AlreadyBack):
        _restart(project)
    loser = _starts(tmux)[1]
    assert launch_seal.recorded(loser) and dead.session_id is not None, "the premise"

    ticks = iter(range(0, 1000, 5))
    monkeypatch.setattr(launch_module, "_monotonic", lambda: float(next(ticks)))
    monkeypatch.setattr(launch_module, "_sleep", lambda seconds: None)
    monkeypatch.setenv(orchestrator.FLEET_AGENT_ENV_VAR, loser)
    with pytest.raises(typer.Exit) as ended:
        launch_module._await_fleet_row()

    assert ended.value.exit_code == 1
    said = " ".join(capsys.readouterr().err.split())
    assert f"{LABEL} ({came[0].started.id}) already runs this conversation" in said


def test_a_launch_whose_row_is_only_late_still_begins(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The timeout's fail-open stays: nobody else runs the conversation."""
    agent = _agent(project, tmp_path)
    with store_session() as store:
        store._conn.execute("DELETE FROM fleet_agent WHERE id = ?", (agent.id,))  # type: ignore[attr-defined]
        store._conn.commit()  # type: ignore[attr-defined]
    ticks = iter(range(0, 1000, 5))
    monkeypatch.setattr(launch_module, "_monotonic", lambda: float(next(ticks)))
    monkeypatch.setattr(launch_module, "_sleep", lambda seconds: None)
    monkeypatch.setenv(orchestrator.FLEET_AGENT_ENV_VAR, agent.id)

    launch_module._await_fleet_row()

    assert "starting anyway" in " ".join(capsys.readouterr().err.split())
