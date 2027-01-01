"""AR1, round 1 of TW8: an agent rlx starts again between ``task done --merged`` and its parking.

The first line of the replacement is rlx's own, and nobody's word: the agent still leaves the list
once it has finished. What a person or a manager says to it after the merge still keeps it.

Each restart here is the fleet's own, and its first line goes through the prompt hook, as the
agent's own window would send it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import prompt_origin
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.store import FLEET_RETIRED_META, SqliteStore, store_session
from aisquare.models import FleetAgent, ProjectInfo, TeamTask
from aisquare.services import delivery, one_model, retire, revive
from aisquare.services import fleet as fleet_service
from aisquare.services import hooks as hooks_service
from aisquare.services import team as team_service
from tests import test_hand_off_across_agents as across
from tests import test_retire_merged as merged_suite
from tests.test_adapter_contract import _moments, _written
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - fixture, by name
from tests.test_first_prompt_delivery import _box
from tests.test_fleet_autostop import AGENT_PID, LATER
from tests.test_fleet_autostop_done import (
    _coder_in_review,
    _head,
    _park,
    _parked,
    _read_up,
    _resumable,
    _row,
    _worker,
)
from tests.test_fleet_service import FakeTmux, _two_slots_with_usage
from tests.test_retire_merged import _checker, _done, _judged, _lines, _listed, _marks, _tick
from tests.test_retire_never_too_soon import _cleared

tmux = merged_suite.tmux
clock = merged_suite.clock
claude_on_path = merged_suite.claude_on_path
repo = merged_suite.repo
project = merged_suite.project
later = merged_suite.later
tree = merged_suite.tree
nudges = merged_suite.nudges

pytestmark = pytest.mark.usefixtures("tree", "later", "claude_on_path")

ROLES = ["coder", "tester", "reviewer"]


def _on_a_task(
    project: ProjectInfo, tmux: FakeTmux, role: str, tmp_path: Path
) -> tuple[FleetAgent, TeamTask]:
    """An agent whose work on a task is handed off and which is not parked yet: its coder, its
    tester with a verdict, or a reviewer with one that was spawned for no task."""
    if role == "coder":
        agent, task = _coder_in_review(project, tmux)
    else:
        task, _ = team_service.add_task("wire the auth flow", role="coder", cwd=project.root)
        agent = _checker(project, tmux, role, task, assigned=role == "tester")
    _resumable(agent, tmp_path)
    _read_up(agent)
    return agent, task


def _submitted(agent: FleetAgent, text: str) -> None:
    """``text`` begins a turn of ``agent``'s, through its prompt hook, and the turn ends."""
    hooks_service.prompt_submitted(text, agent.cwd, session_id=agent.session_id)
    _read_up(agent)


def _up_again(project: ProjectInfo, tmux: FakeTmux, label: str, before: str = "") -> FleetAgent:
    """The replacement of ``label``, its first line submitted (``before``: with these words in
    front of it) and that turn over, idle at its empty prompt."""
    row = _head(project, label)
    first = delivery.take_prompt_file(delivery.prompts_dir() / f"{row.id}.txt")
    assert first is not None and row.ended_at is None
    tmux.pids[row.pane_id] = AGENT_PID + 500 + len(tmux.pids)
    tmux.set_command(row.pane_id, "claude")
    tmux.screens[row.pane_id] = _box()
    tmux.output_at[row.pane_id] = datetime.now(tz=UTC) - LATER
    _submitted(row, before + first)
    return row


def _restarted(project: ProjectInfo, tmux: FakeTmux, agent: FleetAgent) -> None:
    receipt = fleet_service.restart(project, agent.label)
    assert receipt.resumed and receipt.was_running


def _paused_and_resumed(project: ProjectInfo, tmux: FakeTmux, agent: FleetAgent) -> None:
    """``fleet pause`` for the night, with the watcher at work the while, and ``fleet resume``."""
    fleet_service.bulk("pause", projects=[project])
    assert _row(agent).paused_at is not None and not _parked(_row(agent))
    _tick()
    report = fleet_service.bulk("resume", projects=[project])
    assert [r.outcome for r in report.receipts if r.agent.id == agent.id] == ["done"]


def _revived(project: ProjectInfo, tmux: FakeTmux, agent: FleetAgent) -> None:
    """Killed by a signal from outside rlx, and brought back with the line that says so."""
    tmux.die(agent.pane_id, 137)
    fleet_service.list_agents(project)  # which records the death
    _tick()
    row = _row(agent)
    assert (row.ended_by, row.exit_status) == ("died", 137)
    fleet_service.restart(
        project,
        row.label,
        agent_id=row.id,
        spawned_by=revive.ACTOR,
        first_line=revive.first_line(row),
    )


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("again", [_restarted, _paused_and_resumed, _revived])
def test_one_that_rlx_starts_again_after_the_merge_still_leaves(
    again: Callable[[ProjectInfo, FakeTmux, FleetAgent], None],
    role: str,
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
) -> None:
    agent, task = _on_a_task(project, tmux, role, tmp_path)
    out = " ".join(_done(task, "--merged").split())
    assert f"still running, retired once finished: {agent.label}" in out

    again(project, tmux, agent)
    replacement = _up_again(project, tmux, agent.label)
    assert replacement.id != agent.id and replacement.session_id == agent.session_id
    _tick()

    assert _listed(project) == {} and _marks() == {}
    assert [line.text for line in _lines(project)] == [
        f"#{task.number} is merged: retired its 1 agent, {agent.label}"
    ]


@pytest.mark.parametrize("automatic", [False, True], ids=["fleet switch", "at a usage limit"])
def test_one_that_moves_to_another_account_after_the_merge_still_leaves(
    automatic: bool,
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _two_slots_with_usage(monkeypatch, work=10, personal=10)
    agent, task = _on_a_task(project, tmux, "tester", tmp_path)
    _done(task, "--merged")
    other = 2 if agent.account_slot == 3 else 3
    moved = fleet_service.switch(
        project, agent.label, to=str(other), automatic=automatic, reason="session limit"
    )
    assert moved.resumed and moved.started.account_slot == other
    _up_again(project, tmux, agent.label)
    _tick()
    assert _listed(project) == {} and _marks() == {}


@pytest.mark.parametrize("role", ROLES)
def test_a_look_between_its_stop_and_its_start_does_not_forget_it(
    role: str,
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent, task = _on_a_task(project, tmux, role, tmp_path)
    _done(task, "--merged")
    start, looked = fleet_service.spawn, []

    def spawn(*args: Any, **kwargs: Any) -> fleet_service.SpawnReceipt:
        assert _row(agent).ended_by == "stopped"
        _tick()
        looked.append(agent.id)
        return start(*args, **kwargs)

    monkeypatch.setattr(fleet_service, "spawn", spawn)
    _restarted(project, tmux, agent)
    _up_again(project, tmux, agent.label)
    _tick()
    assert looked == [agent.id] and _listed(project) == {} and _marks() == {}


def test_one_that_was_restarted_twice_leaves_too(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    agent, task = _on_a_task(project, tmux, "tester", tmp_path)
    _done(task, "--merged")
    for _ in range(2):
        _restarted(project, tmux, _head(project, agent.label))
        _resumable(_up_again(project, tmux, agent.label), tmp_path)
    _tick()
    assert _listed(project) == {} and _marks() == {}


def _typed(project: ProjectInfo, agent: FleetAgent) -> None:
    _submitted(agent, "now look at the login page")


def _told_by_a_manager(project: ProjectInfo, agent: FleetAgent) -> None:
    text = "check the login page too"
    prompt_origin.mark_origin(text, prompt_origin.TELL, by=prompt_origin.AGENT)
    _submitted(agent, text)


def _noted(project: ProjectInfo, agent: FleetAgent) -> None:
    team_service.add_note("the login page too", to_role=agent.label, cwd=project.root)
    _read_up(agent)


# --- in a new conversation ---------------------------------------------------------------------


def _afresh(project: ProjectInfo, tmux: FakeTmux, agent: FleetAgent) -> FleetAgent:
    """Restarted with no conversation to go on with, as an agent is whose session cannot go
    along; its first line submitted."""
    receipt = fleet_service.restart(project, agent.label, fresh=True)
    assert receipt.was_running and not receipt.resumed
    row = _up_again(project, tmux, agent.label)
    assert row.session_id != agent.session_id
    return row


@pytest.mark.parametrize("times", [1, 2])
@pytest.mark.parametrize("role", ROLES)
def test_one_that_rlx_starts_in_a_new_conversation_leaves_too(
    role: str, times: int, tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    agent, task = _on_a_task(project, tmux, role, tmp_path)
    _done(task, "--merged")
    row = agent
    for _ in range(times):
        row = _afresh(project, tmux, row)
    _tick()  # finds it in its new session
    _tick()
    assert _listed(project) == {} and _marks() == {}
    assert [line.text for line in _lines(project)] == [
        f"#{task.number} is merged: retired its 1 agent, {agent.label}"
    ]


def test_one_that_goes_on_as_another_agent_leaves_too(
    tmux: FakeTmux,
    codex_on_path: Path,  # noqa: F811 - pytest resolves fixtures by NAME
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At its limit, with no account of its own that has room."""
    tmux.draws_box = tmux.box_at_once = True
    full, claude = across._codex_slot(100), across._claude_slot(monkeypatch, 20)
    task, _ = team_service.add_task("wire the auth flow", role="coder", cwd=project.root)
    tester = fleet_service.spawn(
        project, "tester", agent="codex", worktree=False, account=str(full.slot), task_id=task.id
    ).agent
    talk = _written(_moments(get_adapter("codex"))["asked"], tmp_path / "r")
    session = across._ran(tester, talk, native="0199a3b2-0000-7000-8000-000000000003")
    team_service.add_note("PASS", kind="result", task_ref=task.id, session_ref=session)
    _done(task, "--merged")
    across._ready_as(tmux, monkeypatch, "claude")
    moved = fleet_service.switch(project, tester.label, reason="5h limit", automatic=True)
    assert moved.started.agent == "claude-code" and moved.started.account_slot == claude.slot
    assert _up_again(project, tmux, tester.label).session_id != session
    _tick()
    _tick()
    assert _listed(project) == {} and _marks() == {}


def test_a_look_before_its_new_session_has_begun_does_not_forget_it(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """It may stand at a start dialog for minutes."""
    agent, task = _on_a_task(project, tmux, "tester", tmp_path)
    _done(task, "--merged")
    fleet_service.restart(project, agent.label, fresh=True)
    _tick()
    _tick()
    assert _marks() != {} and _lines(project) == []
    _up_again(project, tmux, agent.label)
    _tick()
    _tick()
    assert _listed(project) == {} and _marks() == {}


@pytest.mark.parametrize("looked", [False, True])
def test_what_it_was_told_in_the_conversation_it_left_keeps_it(
    looked: bool, tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    agent, task = _on_a_task(project, tmux, "tester", tmp_path)
    _done(task, "--merged")
    _submitted(agent, "now look at the login page")
    if looked:
        tmux.screens[agent.pane_id] = _box("a draft")  # not parked by it
        _tick()
        tmux.screens[agent.pane_id] = _box()
    _afresh(project, tmux, agent)
    _tick()
    _tick()
    assert set(_listed(project)) == {agent.label} and _marks() == {}
    assert "it was given something to do after the merge" in _lines(project)[-1].text


def test_what_it_was_told_before_a_fresh_start_and_a_pause_keeps_it(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """The first look finds it paused, in its second conversation; it was told in the first."""
    agent, task = _on_a_task(project, tmux, "tester", tmp_path)
    _done(task, "--merged")
    _submitted(agent, "now look at the login page")
    row = _afresh(project, tmux, agent)
    _resumable(row, tmp_path)
    _paused_and_resumed(project, tmux, row)
    _up_again(project, tmux, agent.label)
    _tick()
    _tick()
    assert set(_listed(project)) == {agent.label} and _marks() == {}
    assert "it was given something to do after the merge" in _lines(project)[-1].text


@pytest.mark.parametrize("told", [_typed, _told_by_a_manager, _noted])
def test_what_it_is_told_in_its_new_conversation_keeps_it(
    told: Callable[[ProjectInfo, FleetAgent], None],
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
) -> None:
    agent, task = _on_a_task(project, tmux, "tester", tmp_path)
    _done(task, "--merged")
    told(project, _afresh(project, tmux, agent))
    _tick()
    _tick()
    assert set(_listed(project)) == {agent.label} and _marks() == {}


@pytest.mark.parametrize("fresh", [False, True], ids=["resumed", "afresh"])
@pytest.mark.parametrize("looked", [False, True])
def test_a_clear_after_the_restart_is_a_new_conversation(
    looked: bool, fresh: bool, tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """That one is a person's."""
    agent, task = _on_a_task(project, tmux, "tester", tmp_path)
    _done(task, "--merged")
    if fresh:
        row = _afresh(project, tmux, agent)
    else:
        _restarted(project, tmux, agent)
        row = _up_again(project, tmux, agent.label)
    if looked:
        tmux.screens[row.pane_id] = _box("a draft")  # not parked by it
        _tick()
        assert _marks() != {}
        tmux.screens[row.pane_id] = _box()
    _cleared(row)
    _tick()
    _tick()
    assert set(_listed(project)) == {agent.label} and _marks() == {}
    assert "it began a new conversation after the merge" in _lines(project)[-1].text


# --- what somebody says ------------------------------------------------------------------------


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("said", [_typed, _told_by_a_manager, _noted])
def test_what_it_is_told_right_after_the_restart_still_keeps_it(
    said: Callable[[ProjectInfo, FleetAgent], None],
    role: str,
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
) -> None:
    agent, task = _on_a_task(project, tmux, role, tmp_path)
    _done(task, "--merged")
    _restarted(project, tmux, agent)
    said(project, _up_again(project, tmux, agent.label))
    _tick()
    _tick()
    assert set(_listed(project)) == {agent.label} and _marks() == {}
    [line] = _lines(project)
    assert f"{agent.label} stays: " in line.text and "after the merge" in line.text


@pytest.mark.parametrize("said", [_typed, _told_by_a_manager, _noted])
def test_what_it_was_told_between_the_merge_and_the_restart_still_keeps_it(
    said: Callable[[ProjectInfo, FleetAgent], None],
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
) -> None:
    agent, task = _on_a_task(project, tmux, "tester", tmp_path)
    _done(task, "--merged")
    said(project, agent)
    _restarted(project, tmux, agent)
    _up_again(project, tmux, agent.label)
    _tick()
    _tick()
    assert set(_listed(project)) == {agent.label} and _marks() == {}


def test_words_that_went_in_with_the_restarts_line_keep_it(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """A person was typing in its box as the line came."""
    agent, task = _on_a_task(project, tmux, "tester", tmp_path)
    _done(task, "--merged")
    _restarted(project, tmux, agent)
    _up_again(project, tmux, agent.label, before="and the login page: ")
    _tick()
    assert set(_listed(project)) == {agent.label}


@pytest.mark.parametrize("by", ["a restart", "a tell"])
def test_a_finished_agent_that_is_woken_is_wanted(
    by: str, tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """It sat parked for another task, and somebody woke it: that is no restart of rlx's own,
    though the first may be its line. Nothing but the wake keeps it here."""
    agent, task = _on_a_task(project, tmux, "coder", tmp_path)
    other, _ = team_service.add_task("the second pull request", role="coder", cwd=project.root)
    team_service.claim_task(other.id, session_ref=agent.session_id)
    team_service.review_task(other.id, note="PR #2 is up", session_ref=agent.session_id)
    _read_up(agent)
    _park(project, agent)
    _done(task, "--merged")
    assert _parked(_row(agent)), "the other is open"
    if by == "a restart":
        fleet_service.restart(project, agent.label, agent_id=agent.id)
    else:
        fleet_service.tell(project, agent.label, "look at the login page")
    _up_again(project, tmux, agent.label)
    team_service.drop_task(other.id)
    _tick()
    _tick()
    assert set(_listed(project)) == {agent.label} and _marks() == {}
    assert "it was given something to do after the merge" in _lines(project)[-1].text


@pytest.mark.parametrize("fresh", [False, True], ids=["resumed", "afresh"])
@pytest.mark.parametrize("dies", [False, True], ids=["running", "dead"])
def test_a_verdict_from_before_a_restart_still_ties_it_to_its_other_task(
    dies: bool, fresh: bool, tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """A dead one that began a new conversation was no more the agent that had judged the other."""
    agent, first = _on_a_task(project, tmux, "reviewer", tmp_path)
    second, _ = team_service.add_task("the second pull request", role="coder", cwd=project.root)
    if dies:
        tmux.die(agent.pane_id, 1)
        fleet_service.list_agents(project)
        assert _row(agent).ended_by == "died"
    fleet_service.restart(project, agent.label, fresh=fresh)
    row = _up_again(project, tmux, agent.label)
    assert (row.session_id != agent.session_id) is fresh
    _judged(row, second)
    _read_up(row)
    _done(second, "--merged")
    _tick()
    _tick()
    assert set(_listed(project)) == {agent.label}
    assert f"{agent.label} stays: #{first.number} is still open" in _lines(project)[-1].text
    with store_session() as store:
        ran = store.session_runs(agent.session_id).get(str(agent.session_id))
    assert ran is not None and len(ran.runs) == (1 if fresh else 2), "whose turns they are stays"


def test_one_taken_over_as_another_role_is_wanted(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """Somebody has other work for it, though its first line is rlx's; and the task that closed
    under the tester is not what the reviewer is there for."""
    agent, task = _on_a_task(project, tmux, "tester", tmp_path)
    _done(task, "--merged")
    fleet_service.restart(project, agent.label, role="reviewer", persona="")
    row = _up_again(project, tmux, agent.label)
    assert row.role == "reviewer"
    with store_session() as store:
        assert store.get_meta(f"{FLEET_RETIRED_META}{agent.id}") is not None
        assert store.get_meta(f"{FLEET_RETIRED_META}{row.id}") is None
    _tick()
    _tick()
    assert set(_listed(project)) == {agent.label} and _marks() == {}


def test_one_woken_for_another_check_is_brought_back_when_killed(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """The task that closed under it is not what it was woken for."""
    first, _ = team_service.add_task("wire the auth flow", role="coder", cwd=project.root)
    second, _ = team_service.add_task("the second pull request", role="coder", cwd=project.root)
    tester = _checker(project, tmux, "tester", first, assigned=True)
    _resumable(tester, tmp_path)
    _judged(tester, second)
    _judged(tester, first)
    _done(first, "--note", "verified")
    _read_up(tester)
    _park(project, tester)
    assert _parked(_row(tester))
    fleet_service.tell(project, tester.label, "the second has a new head, please check it again")
    row = _head(project, tester.label)
    assert row.id != tester.id
    tmux.die(row.pane_id, 137)
    statuses = [each for each in fleet_service.list_agents(project) if each.agent.id == row.id]
    assert [(each.agent.ended_by, each.agent.exit_status) for each in statuses] == [("died", 137)]
    assert row.id not in revive._work_over(statuses)


@pytest.mark.parametrize("again", [False, True], ids=["by the first word", "by a second"])
def test_a_tester_restarted_before_any_verdict_leaves_once_it_has_finished(
    again: bool, tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """All that says whose task it was is the row that the restart replaced."""
    task, _ = team_service.add_task("wire the auth flow", role="coder", cwd=project.root)
    tester = _worker(project, tmux, role="tester", task_id=task.id)
    _resumable(tester, tmp_path)
    _read_up(tester, state="working")
    _done(task, "--merged")
    _restarted(project, tmux, tester)
    row = _up_again(project, tmux, tester.label)
    with store_session() as store:
        assert store.get_meta(f"{FLEET_RETIRED_META}{row.id}") is not None
    if again:
        with store_session() as store:  # whatever became of the first mark
            store.delete_meta(f"{retire.MERGED}{task.id}")
        out = " ".join(_done(task, "--merged").split())
        assert f"once finished: {tester.label}" in out
    _tick()
    assert _listed(project) == {} and _marks() == {}


def test_a_reviewer_restarted_before_the_merge_keeps_its_seat(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """What reached it between its verdict and the restart is known to nobody, as before."""
    agent, task = _on_a_task(project, tmux, "reviewer", tmp_path)
    _restarted(project, tmux, agent)
    row = _up_again(project, tmux, agent.label)
    _done(task, "--merged")
    _tick()
    assert _row(row).ended_at is None and set(_listed(project)) == {agent.label}


@pytest.mark.parametrize("cut_off", [False, True], ids=["fleet stop", "a restart cut off"])
def test_one_that_is_stopped_and_not_started_again_is_not_waited_for(
    cut_off: bool,
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent, task = _on_a_task(project, tmux, "tester", tmp_path)
    _done(task, "--merged")
    fleet_service.stop(project, agent.label, handover=cut_off)
    _tick()
    if cut_off:
        assert _marks() != {}, "a restart is between its stop and its start"
        monkeypatch.setattr(retire, "_now", lambda: datetime.now(UTC) + timedelta(hours=1))
        _tick()
    assert _marks() == {} and _lines(project) == []


def test_one_whose_restart_is_refused_at_first_still_leaves_once_it_is_back(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, task = _on_a_task(project, tmux, "tester", tmp_path)
    _done(task, "--merged")

    def refused(*args: Any, **kwargs: Any) -> fleet_service.SpawnReceipt:
        raise fleet_service.CapacityRefused("capacity_memory", "no memory for it now")

    with monkeypatch.context() as full:
        full.setattr(fleet_service, "spawn", refused)
        with pytest.raises(fleet_service.CapacityRefused):
            fleet_service.restart(project, agent.label)
    _tick()
    assert _row(agent).ended_by == "stopped" and _marks() != {}
    fleet_service.restart(project, agent.label)
    _up_again(project, tmux, agent.label)
    _tick()
    assert _listed(project) == {} and _marks() == {}


def test_the_report_counts_a_restarts_line_as_the_start_it_is() -> None:
    line = "You are tq, restarted and resumed mid-session: carry on."
    for by in (prompt_origin.HUMAN, prompt_origin.AGENT):
        with prompt_origin.sent_by(by), prompt_origin.starts_again(line):
            prompt_origin.mark_origin("another text", prompt_origin.SPAWN)
            prompt_origin.mark_origin(line, prompt_origin.SPAWN)
        assert prompt_origin.take_origin("another text") == f"{by}:spawn"
        origin = prompt_origin.take_origin(line)
        assert origin == f"{by}:restart" and prompt_origin.authored(origin) == f"{by}:spawn"


def test_a_persons_words_in_a_first_line_are_not_rlxs() -> None:
    line = "You are tq.\n\nlook at the login page"
    with prompt_origin.persons_words("look at the login page"), prompt_origin.starts_again(line):
        prompt_origin.mark_origin(line, prompt_origin.SPAWN)
    began = prompt_origin.began_by(line)
    assert began.origin.endswith(":spawn") and began.theirs


# --- what the list says ------------------------------------------------------------------------


@pytest.mark.parametrize("merged_first", [True, False])
def test_the_list_names_the_closed_task_that_keeps_it_not_the_merged_one(
    merged_first: bool, tmux: FakeTmux, project: ProjectInfo
) -> None:
    coder, first = _coder_in_review(project, tmux)
    second, _ = team_service.add_task("the second pull request", role="coder", cwd=project.root)
    team_service.claim_task(second.id, session_ref=coder.session_id)
    team_service.review_task(second.id, note="PR #2 is up", session_ref=coder.session_id)
    _read_up(coder)
    _park(project, coder)
    merged, closed = (first, second) if merged_first else (second, first)
    _done(merged, "--merged")
    _done(closed, "--note", "verified: PASS")
    _tick()
    assert _listed(project) == {coder.label: f"done · #{closed.number} closed"}


def test_the_list_names_a_closed_task_that_the_park_does_not(
    tmux: FakeTmux, project: ProjectInfo
) -> None:
    """A tester with a verdict on a second task: the park holds the one it was spawned for."""
    first, _ = team_service.add_task("wire the auth flow", role="coder", cwd=project.root)
    second, _ = team_service.add_task("the second pull request", role="coder", cwd=project.root)
    tester = _checker(project, tmux, "tester", first, assigned=True)
    _judged(tester, second)
    _judged(tester, first)
    _park(project, tester)
    _done(first, "--merged")
    _done(second, "--note", "verified: PASS")
    assert _listed(project) == {tester.label: f"done · #{second.number} closed"}


# --- one that died before it had finished --------------------------------------------------------


def _said_of_the_merge(project: ProjectInfo) -> list[str]:
    """Without the watcher's own line on a crash."""
    return [line.text for line in _lines(project) if not line.text.startswith("watch: ")]


def _died_at_work(
    project: ProjectInfo, tmux: FakeTmux, agent: FleetAgent, task: TeamTask, status: int
) -> None:
    """``agent`` is in the middle of a turn when its task is closed as merged, and dies."""
    hooks_service.prompt_submitted("go on", agent.cwd, session_id=agent.session_id)
    _read_up(agent, state="working")
    said = " ".join(_done(task, "--merged").split())
    assert f"still running, retired once finished: {agent.label}" in said
    tmux.die(agent.pane_id, status)
    fleet_service.list_agents(project)
    assert (_row(agent).ended_by, _row(agent).exit_status) == ("died", status)


@pytest.mark.parametrize("looks", [True, False], ids=["rlx looked", "nobody looks"])
@pytest.mark.parametrize("role", ["coder", "tester"])
def test_one_that_was_killed_leaves_once_rlx_does_not_bring_it_back(
    role: str,
    looks: bool,
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``--merged`` had said so, and it stayed as ``exited(137)`` until somebody stopped it."""
    agent, task = _on_a_task(project, tmux, role, tmp_path)
    _died_at_work(project, tmux, agent, task, 137)
    _tick()
    assert set(_listed(project)) == {agent.label}, "a look may yet bring it back"
    if looks:
        moment = datetime.now(UTC) + revive.AFTER + timedelta(seconds=1)
        assert revive.look_for_killed(now=moment).revived == []
    else:
        late = datetime.now(UTC) + revive.WINDOW + timedelta(seconds=1)
        monkeypatch.setattr(retire, "_now", lambda: late)
    _tick()
    assert _listed(project) == {} and _marks() == {}
    assert _said_of_the_merge(project) == [
        f"#{task.number} is merged: retired its 1 agent, {agent.label} (it had died, exit 137)"
    ]
    assert _row(agent).ended_by == "stopped"


@pytest.mark.parametrize("role", ROLES)
def test_one_that_crashed_leaves_at_the_next_look(
    role: str, tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """rlx brings none of those back."""
    agent, task = _on_a_task(project, tmux, role, tmp_path)
    _died_at_work(project, tmux, agent, task, 1)
    _tick()
    assert _listed(project) == {} and _marks() == {}


@pytest.mark.parametrize("why", ["another task", "a note", "its window runs", "its label is taken"])
def test_one_that_died_stays_where_anything_is_left_for_it(
    why: str,
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent, task = _on_a_task(project, tmux, "coder", tmp_path)
    if why == "another task":
        other, _ = team_service.add_task("the second pull request", role="coder", cwd=project.root)
        team_service.claim_task(other.id, session_ref=agent.session_id)
    _died_at_work(project, tmux, agent, task, 1)
    if why == "a note":
        team_service.add_note("one thing more", to_role=agent.label, cwd=project.root)
    if why == "its window runs":
        monkeypatch.setattr(fleet_service, "_pane_alive", lambda _pane: True)
    if why == "its label is taken":
        newer = _row(agent).model_copy(update={"id": "agt_newer", "ended_at": None})
        monkeypatch.setattr(
            SqliteStore, "fleet_agent_by_label", lambda *_a, live_only=True, **_k: newer
        )
    before = _marks()
    _tick()
    assert _row(agent).ended_by == "died", "nothing was done to it"
    assert _marks() == before and _said_of_the_merge(project) == []


@pytest.mark.parametrize("how", ["an error before its first turn", "a reason, and no error"])
def test_one_that_died_as_it_was_started_keeps_its_row_and_its_reason(
    how: str,
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The row is where the reason stands, for the person who puts it right, and what the one-model
    switch reads before it moves another agent the same way."""
    agent, task = _on_a_task(project, tmux, "coder", tmp_path)
    _done(task, "--merged")
    _restarted(project, tmux, agent)
    row = _head(project, agent.label)
    tmux.die(row.pane_id, 1 if how.startswith("an error") else 0)
    if how.startswith("a reason"):
        delivery.note_failed_start(row.id, "its server did not answer")
    fleet_service.list_agents(project)
    late = datetime.now(UTC) + fleet_service.DEAD_RESTART_WITHIN + timedelta(seconds=1)
    for _ in range(2):
        _tick()
        assert _row(row).ended_by == "died" and set(_listed(project)) == {agent.label}
        with store_session() as store:
            assert one_model._never_came_up(store, _row(row)) is how.startswith("an error")
        monkeypatch.setattr(retire, "_now", lambda: late)
    assert _said_of_the_merge(project) == []


def test_one_that_died_as_it_was_started_leaves_once_a_restart_brings_it_up(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    agent, task = _on_a_task(project, tmux, "coder", tmp_path)
    _done(task, "--merged")
    _restarted(project, tmux, agent)
    tmux.die(_head(project, agent.label).pane_id, 1)
    fleet_service.list_agents(project)
    _tick()
    fleet_service.restart(project, agent.label)
    _up_again(project, tmux, agent.label)
    _tick()
    assert _listed(project) == {} and _marks() == {}


def _died_before_the_merge(
    project: ProjectInfo, tmux: FakeTmux, agent: FleetAgent, status: int
) -> None:
    """``agent`` is in the middle of a turn, its task in review, and dies."""
    hooks_service.prompt_submitted("go on", agent.cwd, session_id=agent.session_id)
    _read_up(agent, state="working")
    tmux.die(agent.pane_id, status)
    fleet_service.list_agents(project)
    assert (_row(agent).ended_by, _row(agent).exit_status) == ("died", status)
    assert set(_listed(project)) == {agent.label}


@pytest.mark.parametrize("status", [1, 139], ids=["an error", "a fault of its own"])
@pytest.mark.parametrize("role", ROLES)
def test_one_that_had_crashed_before_the_merge_leaves_with_it(
    role: str, status: int, tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """It stayed in the list, and in the red dot's count, until somebody stopped it: the merge
    looked for running and parked agents alone."""
    agent, task = _on_a_task(project, tmux, role, tmp_path)
    _died_before_the_merge(project, tmux, agent, status)
    said = " ".join(_done(task, "--merged").split())
    died = f"{agent.label} (it had died, exit {status})"
    assert f"retired {died}: #{task.number} is merged" in said
    assert _listed(project) == {} and _marks() == {}
    assert _said_of_the_merge(project) == [f"#{task.number} is merged: retired its 1 agent, {died}"]
    assert _row(agent).ended_by == "stopped"


@pytest.mark.parametrize("looks", [True, False], ids=["rlx looked", "nobody looks"])
def test_one_that_was_killed_before_the_merge_waits_for_rlxs_look(
    looks: bool,
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent, task = _on_a_task(project, tmux, "coder", tmp_path)
    _died_before_the_merge(project, tmux, agent, 137)
    _done(task, "--merged")
    _tick()
    assert set(_listed(project)) == {agent.label} and _said_of_the_merge(project) == []
    if looks:
        moment = datetime.now(UTC) + revive.AFTER + timedelta(seconds=1)
        assert revive.look_for_killed(now=moment).revived == []
    else:
        late = datetime.now(UTC) + revive.WINDOW + timedelta(seconds=1)
        monkeypatch.setattr(retire, "_now", lambda: late)
    _tick()
    assert _listed(project) == {} and _marks() == {}


@pytest.mark.parametrize("why", ["another task", "a note"])
def test_one_that_had_died_before_the_merge_stays_where_somebody_counts_on_it(
    why: str, tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    agent, task = _on_a_task(project, tmux, "coder", tmp_path)
    other, _ = team_service.add_task("the second pull request", role="coder", cwd=project.root)
    if why == "another task":
        team_service.claim_task(other.id, session_ref=agent.session_id)
    _died_before_the_merge(project, tmux, agent, 1)
    if why == "a note":
        team_service.add_note("one thing more", to_role=agent.label, cwd=project.root)
    _done(task, "--merged")
    _tick()
    assert _row(agent).ended_by == "died" and set(_listed(project)) == {agent.label}
    assert _said_of_the_merge(project) == []
    _done(other, "--merged")
    _tick()
    assert set(_listed(project)) == (set() if why == "another task" else {agent.label})


@pytest.mark.parametrize("how", ["an error before its first turn", "a reason, and no error"])
def test_one_that_died_as_it_was_started_before_the_merge_stays_with_its_reason(
    how: str, tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    agent, task = _on_a_task(project, tmux, "coder", tmp_path)
    _restarted(project, tmux, agent)
    row = _head(project, agent.label)
    tmux.die(row.pane_id, 1 if how.startswith("an error") else 0)
    if how.startswith("a reason"):
        delivery.note_failed_start(row.id, "its server did not answer")
    fleet_service.list_agents(project)
    _done(task, "--merged")
    _tick()
    assert _row(row).ended_by == "died" and set(_listed(project)) == {agent.label}
    assert _said_of_the_merge(project) == []


@pytest.mark.parametrize("gone", ["reaped", "a day ago"])
def test_one_that_had_gone_from_the_list_before_the_merge_is_not_said_to_be_retired(
    gone: str,
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent, task = _on_a_task(project, tmux, "coder", tmp_path)
    _died_before_the_merge(project, tmux, agent, 1)
    if gone == "reaped":
        tmux.vanish(agent.pane_id)
        assert _listed(project) == {}
    else:
        late = datetime.now(UTC) + fleet_service.RECENTLY_ENDED + timedelta(seconds=1)
        monkeypatch.setattr(retire, "_now", lambda: late)
    said = _done(task, "--merged")
    _tick()
    assert "retired" not in said and _said_of_the_merge(project) == [] and _marks() == {}


@pytest.mark.parametrize("when", ["after the merge", "before it", "before it, and reaped"])
def test_what_one_that_died_left_in_its_worktree_is_named(
    when: str,
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Also of one whose window was gone: it is not said to be retired, and its work is named."""
    made = fleet_service.spawn
    with monkeypatch.context() as own_tree:
        own_tree.setattr(
            fleet_service, "spawn", lambda *a, **how: made(*a, **{**how, "worktree": True})
        )
        agent, task = _on_a_task(project, tmux, "coder", tmp_path)
    (agent.cwd / "half.txt").write_text("half done\n", encoding="utf-8")
    told = ""
    if when == "after the merge":
        _died_at_work(project, tmux, agent, task, 1)
    else:
        _died_before_the_merge(project, tmux, agent, 1)
        if when.endswith("reaped"):
            tmux.vanish(agent.pane_id)
        told = " ".join(_done(task, "--merged").split())
    _tick()
    assert _listed(project) == {} and _marks() == {}
    left = f"{agent.label} left work in its worktree, which stays: uncommitted changes"
    [line] = _said_of_the_merge(project)
    assert left in line and ("retired" in line) is not when.endswith("reaped")
    assert when == "after the merge" or left in told
    fleet_service.reap(project)
    assert (agent.cwd / "half.txt").is_file()
