"""AR1, the review of #1082: a merged task never ends an agent that somebody still needs.

One rule over all of it: in doubt the agent stays parked, and the board's line says why. One too
many in the list is a small thing; one ended too soon loses the next round of its other task.

Driven as ``test_retire_merged`` drives a merge.
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import harness, prompt_origin
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo, TeamSession, TeamTask, TurnMetric
from aisquare.services import autostop, managers, retire
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests import test_retire_merged as merged_suite
from tests.test_fleet_autostop_done import (
    _coder_in_review,
    _park,
    _parked,
    _read_up,
    _resumable,
    _row,
    _worker,
)
from tests.test_fleet_service import FakeTmux
from tests.test_retire_merged import (
    _checker,
    _done,
    _judged,
    _lines,
    _listed,
    _marks,
    _runs_tests,
    _tick,
)

tmux = merged_suite.tmux
clock = merged_suite.clock
claude_on_path = merged_suite.claude_on_path
repo = merged_suite.repo
project = merged_suite.project
later = merged_suite.later
tree = merged_suite.tree
nudges = merged_suite.nudges

pytestmark = pytest.mark.usefixtures("tree", "later", "claude_on_path")


def _task_in_review(project: ProjectInfo, title: str, by: FleetAgent | None = None) -> TeamTask:
    """Another task, in review: ``by``'s own, or that of a coder no fleet runs."""
    task, _ = team_service.add_task(title, role="coder", cwd=project.root)
    if by is not None:
        team_service.claim_task(task.id, session_ref=by.session_id)
    team_service.review_task(
        task.id, note="PR #2 is up", session_ref=by.session_id if by is not None else None
    )
    return task


def _on_two(project: ProjectInfo, tmux: FakeTmux, role: str) -> tuple[FleetAgent, list[TeamTask]]:
    """A parked coder with two tasks in review, or a checker with a verdict on each."""
    if role == "coder":
        agent, first = _coder_in_review(project, tmux)
        second = _task_in_review(project, "the second pull request", by=agent)
    else:
        first = _task_in_review(project, "wire the auth flow")
        agent = _checker(project, tmux, role, first, assigned=True)
        second = _task_in_review(project, "the second pull request")
        _judged(agent, second)
    _read_up(agent)
    if role != "coder":
        with store_session() as store:  # nothing in the pool, so that auto-stop parks it
            for task in (first, second):
                store.set_task_status(task.id, "blocked")
    return _park(project, agent), [first, second]


def _said(project: ProjectInfo) -> str:
    return " / ".join(line.text for line in _lines(project))


def _prompted(agent: FleetAgent, origin: str = "human:typed") -> None:
    """A prompt begins a turn of ``agent``'s, as its ``UserPromptSubmit`` records it, and the
    turn ends."""
    assert agent.session_id is not None
    now = datetime.now(UTC)
    with store_session() as store:
        store.mark_prompted(agent.session_id, now)
        store.open_turn(
            TurnMetric(
                trace_id=uuid.uuid4().hex,
                project_id=agent.project_id,
                session_id=agent.session_id,
                started_at=now,
                origin=origin,
            )
        )
    _read_up(agent)


# --- its other task: closed is not merged ------------------------------------------------------


@pytest.mark.parametrize("role", ["coder", "tester", "reviewer"])
def test_another_task_closed_after_it_but_not_as_merged_keeps_its_agent(
    role: str, tmux: FakeTmux, project: ProjectInfo
) -> None:
    """Its tester says done before the merge: the pull request of that task is open."""
    agent, (first, second) = _on_two(project, tmux, role)
    _done(first, "--merged")
    assert _parked(_row(agent)), "the other is open"
    _done(second, "--note", "verified: PASS")
    _tick()
    _tick()
    assert _parked(_row(agent)) and set(_listed(project)) == {agent.label}
    why = f"{agent.label} stays: #{second.number} is closed, not said to be merged"
    assert _said(project).count(why) == 1, "the board's line says why, once"

    _done(second, "--merged")
    assert _listed(project) == {}
    _tick()
    assert _marks() == {}


@pytest.mark.parametrize("role", ["coder", "tester", "reviewer"])
def test_another_task_closed_before_it_but_not_as_merged_keeps_its_agent(
    role: str, tmux: FakeTmux, project: ProjectInfo
) -> None:
    agent, (first, second) = _on_two(project, tmux, role)
    _done(second, "--note", "verified: PASS")
    out = " ".join(_done(first, "--merged").split())
    assert _parked(_row(agent)), "not at once either"
    why = f"{agent.label}: #{second.number} is closed, not said to be merged"
    assert f"kept {why}" in out
    _tick()
    assert _parked(_row(agent)) and set(_listed(project)) == {agent.label}

    _done(second, "--merged")
    assert _listed(project) == {}
    _tick()
    assert _marks() == {}


def test_a_task_closed_while_its_coder_still_ran_keeps_it_too(
    tmux: FakeTmux, project: ProjectInfo, tree: list[tuple[int, int, str]]
) -> None:
    """The close cleared its claim before any park: only what it wrote there is left."""
    coder, first = _coder_in_review(project, tmux)
    second = _task_in_review(project, "the second pull request", by=coder)
    _read_up(coder)
    _runs_tests(tmux, coder, tree)
    _done(second, "--note", "verified: PASS")
    _done(first, "--merged")
    tree.clear()
    _tick()
    _tick()
    assert set(_listed(project)) == {coder.label}
    why = f"{coder.label} stays: #{second.number} is closed, not said to be merged"
    assert _said(project).count(why) == 1


def test_a_dropped_task_keeps_nobody(tmux: FakeTmux, project: ProjectInfo) -> None:
    _, (first, second) = _on_two(project, tmux, "coder")
    _done(first, "--merged")
    team_service.drop_task(second.id)
    _tick()
    assert _listed(project) == {} and _marks() == {}


@pytest.mark.parametrize("taken", [True, False], ids=["another took it", "nobody did"])
def test_a_task_it_gave_back_is_the_one_that_took_its_over(
    taken: bool, tmux: FakeTmux, project: ProjectInfo
) -> None:
    coder, task = _coder_in_review(project, tmux)
    other, _ = team_service.add_task("the second pull request", role="coder", cwd=project.root)
    team_service.claim_task(other.id, session_ref=coder.session_id)
    team_service.release_task(other.id, session_ref=coder.session_id)
    if taken:
        second = _worker(project, tmux, role="coder")
        team_service.claim_task(other.id, session_ref=second.session_id)
    _read_up(coder)
    _park(project, coder)
    _done(task, "--merged")
    assert _parked(_row(coder)) is not taken, "in doubt it stays"


def test_one_reopened_since_its_merge_and_closed_again_counts_as_not_merged(
    tmux: FakeTmux, project: ProjectInfo
) -> None:
    """What was merged is not what the second round made."""
    agent, (first, second) = _on_two(project, tmux, "coder")
    with store_session() as store:  # both closes before any tick, the coder parked all along
        store.set_task_status(first.id, "blocked")
    _done(second, "--merged")
    assert _parked(_row(agent))
    team_service.reopen_task(second.id, reason="CI is red on main")
    _done(second)
    _done(first, "--merged")
    _tick()
    assert _parked(_row(agent))
    assert f"#{second.number} is closed, not said to be merged" in _said(project)


# --- what it was given after the merge ---------------------------------------------------------


def _typed(project: ProjectInfo, coder: FleetAgent) -> None:
    _prompted(coder)


def _told(project: ProjectInfo, coder: FleetAgent) -> None:
    _prompted(coder, "agent:tell")


def _unrecorded(project: ProjectInfo, coder: FleetAgent) -> None:
    """After a notice of its own, a prompt whose turn could not be recorded."""
    _prompted(coder, prompt_origin.AGENT_NOTICE)
    with store_session() as store:
        store.mark_prompted(str(coder.session_id), datetime.now(UTC) + timedelta(minutes=2))


def _noted(project: ProjectInfo, coder: FleetAgent) -> None:
    """Read at the end of the turn it was in, which goes on with it: no prompt of its own."""
    team_service.add_note("one more thing", to_role=coder.label, cwd=project.root)
    _read_up(coder)


def _asked(project: ProjectInfo, coder: FleetAgent) -> None:
    team_service.add_note(
        "may I drop the old flag too?", kind="question", session_ref=coder.session_id
    )
    _read_up(coder)


@pytest.mark.parametrize("result", [False, True], ids=["no result", "with a result"])
@pytest.mark.parametrize("since", [_typed, _told, _unrecorded, _noted, _asked])
def test_one_with_something_to_do_since_the_merge_is_not_ended_after_it(
    since: Callable[[ProjectInfo, FleetAgent], None],
    result: bool,
    tmux: FakeTmux,
    project: ProjectInfo,
    tree: list[tuple[int, int, str]],
) -> None:
    coder, task = _coder_in_review(project, tmux)
    _runs_tests(tmux, coder, tree)
    _done(task, "--merged")
    since(project, coder)
    if result:
        team_service.add_note("done, it was small", kind="result", session_ref=coder.session_id)
        _read_up(coder)
    tree.clear()
    _tick()
    _tick()
    row = _row(coder)
    if result:
        assert _parked(row), "finished again: parked, and it wakes when told"
    else:
        assert row.ended_at is None, "it has shown nothing for it yet: it keeps its seat"
    assert set(_listed(project)) == {coder.label}
    with store_session() as store:
        assert fleet_service.wake_refusal(store, row) is None
    assert _said(project).count(f"{coder.label} stays: ") == 1 and _marks() == {}


def test_the_end_of_its_own_background_job_is_nothing_given_to_it(
    tmux: FakeTmux, project: ProjectInfo, tree: list[tuple[int, int, str]]
) -> None:
    """What still ran at the merge ends, and Claude Code starts a turn to say so."""
    coder, task = _coder_in_review(project, tmux)
    _runs_tests(tmux, coder, tree)
    _done(task, "--merged")
    _prompted(coder, prompt_origin.AGENT_NOTICE)
    tree.clear()
    _tick()
    assert _listed(project) == {} and _marks() == {}


def test_the_merge_itself_gives_its_agents_nothing_to_do(
    tmux: FakeTmux, project: ProjectInfo, tree: list[tuple[int, int, str]]
) -> None:
    coder, task = _coder_in_review(project, tmux)
    _runs_tests(tmux, coder, tree)
    with store_session() as store:
        before = store.get_session(str(coder.session_id))
    sent = [str(each) for each in tmux.typed]
    _done(task, "--merged")
    _tick()
    with store_session() as store:
        after = store.get_session(str(coder.session_id))
    assert [str(each) for each in tmux.typed] == sent, "nothing was typed to it"
    assert before is not None and after is not None and before.prompted_at == after.prompted_at


@pytest.mark.parametrize("handed", ["before the merge", "after it"])
def test_a_tester_handed_another_task_keeps_its_seat_until_that_is_merged(
    handed: str, tmux: FakeTmux, project: ProjectInfo
) -> None:
    """It asked about the second and waits: no verdict, and no claim, as a tester takes none."""
    first = _task_in_review(project, "wire the auth flow")
    tester = _checker(project, tmux, "tester", first, assigned=True)
    second = _task_in_review(project, "the second pull request")

    def hand() -> None:
        got = team_service.next_task(
            status="review", session_ref=tester.session_id, task_ref=second.id
        )
        assert got is not None and got.id == second.id
        team_service.add_note(
            "which browser?", kind="question", task_ref=second.id, session_ref=tester.session_id
        )
        _read_up(tester)

    if handed == "before the merge":
        hand()
    _done(first, "--merged")
    if handed == "after it":
        hand()
    _tick()
    _tick()
    assert _row(tester).ended_at is None, "it is at work on the second"

    with store_session() as store:  # sent back: not in the pool any more, and still open
        store.set_task_status(second.id, "doing")
    _tick()
    _tick()
    assert set(_listed(project)) == {tester.label}, "the second is open: it stays"
    _done(second, "--merged")
    _tick()
    assert _listed(project) == {}


# --- what it did before a /clear ---------------------------------------------------------------


def _cleared(agent: FleetAgent) -> FleetAgent:
    """``agent`` after a ``/clear``: the same row on a new session, as the hook moves it."""
    old, new, now = agent.session_id, str(uuid.uuid4()), datetime.now(UTC)
    with store_session() as store:
        store.upsert_session(
            TeamSession(
                id=new,
                project_id=agent.project_id,
                role=agent.role,
                started_at=now,
                last_seen_at=now,
                cursor=store.latest_seq(agent.project_id),
            )
        )
        store.touch_session(new, state="waiting")
        assert store.adopt_fleet_agent_session(agent.id, old, new, now + timedelta(hours=1))
    return _row(agent)


def test_a_verdict_from_before_a_clear_still_ties_it_to_its_other_task(
    tmux: FakeTmux, project: ProjectInfo
) -> None:
    other = _task_in_review(project, "the second pull request")
    reviewer = _worker(project, tmux, role="reviewer")
    _judged(reviewer, other, "FAIL")
    with store_session() as store:
        store.set_task_status(other.id, "doing")  # its coder is at it
    reviewer = _cleared(reviewer)
    task = _task_in_review(project, "wire the auth flow")
    _judged(reviewer, task)
    _done(task, "--merged")
    _tick()
    _tick()
    assert set(_listed(project)) == {reviewer.label}
    assert f"{reviewer.label} stays: #{other.number} is still open" in _said(project)


def test_a_clear_after_the_merge_is_a_new_conversation(
    tmux: FakeTmux, project: ProjectInfo, tree: list[tuple[int, int, str]]
) -> None:
    coder, task = _coder_in_review(project, tmux)
    _runs_tests(tmux, coder, tree)
    _done(task, "--merged")
    coder = _cleared(coder)
    tree.clear()
    _tick()
    assert set(_listed(project)) == {coder.label} and _marks() == {}
    assert f"{coder.label} stays: " in _said(project)


# --- who may say it, and what is said ----------------------------------------------------------


def test_an_agent_outside_the_fleet_is_no_person(
    tmux: FakeTmux, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A claude started by hand in a terminal, with no ``--as``."""
    _, task = _coder_in_review(project, tmux)
    monkeypatch.setenv("CLAUDECODE", "1")
    ran = CliRunner().invoke(app, ["--json", "task", "done", task.id, "--merged"])
    assert ran.exit_code == 1 and "managers_word" in ran.output, ran.output
    monkeypatch.delenv("CLAUDECODE")
    _done(task, "--merged")


def test_a_numbered_managers_seat_is_an_agent_like_any_other(
    tmux: FakeTmux, project: ProjectInfo
) -> None:
    now = datetime.now(UTC)
    _, task = _coder_in_review(project, tmux)
    for role, may in (("manager2", False), ("manager", True)):
        session = TeamSession(
            id=str(uuid.uuid4()), project_id=project.id, role=role, started_at=now, last_seen_at=now
        )
        with store_session() as store:
            store.upsert_session(session)
        if may:
            team_service.finish_task(task.id, merged=True, session_ref=session.id)
        else:
            with pytest.raises(managers.ManagersWord):
                team_service.finish_task(task.id, merged=True, session_ref=session.id)


def test_a_line_that_will_not_wake_it_is_said_to_be_one(
    tmux: FakeTmux, project: ProjectInfo
) -> None:
    """Its task is closed, so nothing wakes it: it would never be read, and it stays for it."""
    coder, task = _coder_in_review(project, tmux)
    _park(project, coder)
    team_service.add_note("one more thing", to_role=coder.label, cwd=project.root)
    out = " ".join(_done(task, "--merged").split())
    assert f"kept {coder.label}: a note addressed to it" in out
    assert f"is unread, and does not wake it, as its task #{task.number} is done" in out


def test_done_without_merged_names_the_other_tasks_that_hold_them(
    tmux: FakeTmux, project: ProjectInfo
) -> None:
    """The word on the last one alone would retire nobody."""
    _, (first, second) = _on_two(project, tmux, "coder")
    assert "parked" not in _done(first), "the other is open"
    out = " ".join(_done(second).split())
    assert (
        "1 agent of it is still parked; --merged retires it, "
        f"once #{first.number} is said to be merged too"
    ) in out


def test_a_manager_is_told_to_see_the_merge_for_itself(
    tmux: FakeTmux, project: ProjectInfo
) -> None:
    lines = harness.role_cycle("manager", "ses-1", fleet=lambda verb: f"fleet {verb}") or []
    [rule] = [line for line in lines if "--merged" in line]
    assert "once you have seen the pr merged" in rule.lower()


def test_a_mark_with_no_time_ends_nobody(
    tmux: FakeTmux, project: ProjectInfo, tree: list[tuple[int, int, str]]
) -> None:
    """What its agents were given since cannot be told."""
    coder, task = _coder_in_review(project, tmux)
    _runs_tests(tmux, coder, tree)
    _done(task, "--merged")
    with store_session() as store:
        store.set_meta(f"{retire.MERGED}{task.id}", f'{{"agents": ["{coder.session_id}"]}}')
    tree.clear()
    _tick()
    _tick()
    assert set(_listed(project)) == {coder.label} and _marks() == {}
    assert autostop.never_stopped(coder) is False


# --- the second look at #1082 ------------------------------------------------------------------


def _reviewed_again(task: TeamTask, coder: FleetAgent) -> None:
    team_service.review_task(task.id, note="PR #3 is up", session_ref=coder.session_id)


def _blocked_since(task: TeamTask, coder: FleetAgent) -> None:
    team_service.block_task(task.id, reason="CI is red on main", session_ref=coder.session_id)


def _claimed_since(task: TeamTask, coder: FleetAgent) -> None:
    """As an older rlx, or the phone, leaves it: the status moved, and only the claim wrote."""
    with store_session() as store:
        store.set_task_status(task.id, "todo")
    team_service.claim_task(task.id, session_ref=coder.session_id)


@pytest.mark.parametrize("again", [_reviewed_again, _blocked_since, _claimed_since])
def test_a_second_round_begun_without_a_reopen_is_not_merged_yet(
    again: Callable[[TeamTask, FleetAgent], None], tmux: FakeTmux, project: ProjectInfo
) -> None:
    """``task review`` is taken on a done task, and its tester closes it with a plain done."""
    coder, first = _coder_in_review(project, tmux)
    second = _task_in_review(project, "the second pull request", by=coder)
    _done(second, "--merged")
    again(second, coder)
    _done(second, "--note", "verified: PASS")
    _read_up(coder)
    _park(project, coder)
    _done(first, "--merged")
    _tick()
    assert _parked(_row(coder)), "the pull request of its second round is open"
    assert f"#{second.number} is closed, not said to be merged" in _said(project)
    _done(second, "--merged")
    assert _listed(project) == {}


def test_a_question_it_asked_on_another_open_task_waits_for_its_answer(
    tmux: FakeTmux, project: ProjectInfo
) -> None:
    """Told to look at the second, it asked, and has no verdict there: only the question ties it."""
    first = _task_in_review(project, "wire the auth flow")
    reviewer = _checker(project, tmux, "reviewer", first, assigned=True)
    second = _task_in_review(project, "the second pull request")
    team_service.add_note(
        "which browser?", kind="question", task_ref=second.id, session_ref=reviewer.session_id
    )
    _read_up(reviewer)
    _park(project, reviewer)
    _done(first, "--merged")
    _tick()
    assert _parked(_row(reviewer)), "the answer would have reached nobody"
    assert f"{reviewer.label} stays: #{second.number} is still open" in _said(project)
    _done(second)  # what it asked about is over, and it was never on it
    _tick()
    assert _listed(project) == {}


def test_one_that_an_open_task_still_needs_can_be_woken_for_it(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """Its own task is closed, which refused every wake: a seat kept, and of no use."""
    tester, (first, second) = _on_two(project, tmux, "tester")
    _resumable(tester, tmp_path)
    _done(first, "--merged")
    assert _listed(project) == {tester.label: f"done · #{second.number} blocked"}
    with store_session() as store:
        store.set_task_status(second.id, "done")
        assert fleet_service.wake_refusal(store, _row(tester)) is not None, "nothing is left"
        store.set_task_status(second.id, "review")
    assert _listed(project) == {tester.label: f"done · #{second.number} in review"}

    team_service.add_note("the second round is up", to_role=tester.label, cwd=project.root)
    [woken] = autostop.wake_waiting()
    assert woken.started is not None and woken.started.label == tester.label


def test_a_look_between_the_close_and_its_line_forgets_nobody(
    tmux: FakeTmux,
    project: ProjectInfo,
    tree: list[tuple[int, int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coder, task = _coder_in_review(project, tmux)
    _runs_tests(tmux, coder, tree)
    emit = team_service._emit

    def looked_first(*args: Any, **how: Any) -> Any:
        if args[2] == "task_done":
            retire.retire_waiting_agents()
        return emit(*args, **how)

    monkeypatch.setattr(team_service, "_emit", looked_first)
    _done(task, "--merged")
    tree.clear()
    _tick()
    assert _listed(project) == {}, "it was not forgotten"


def test_a_store_that_is_locked_after_the_close_costs_a_look_and_no_traceback(
    tmux: FakeTmux, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    coder, task = _coder_in_review(project, tmux)
    _park(project, coder)

    def locked() -> Any:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as busy:
        busy.setattr(retire, "store_session", locked)
        out = " ".join(_done(task, "--merged").split())
    assert "its agents could not be looked at: the watcher retires them in a minute or two" in out
    assert _parked(_row(coder))
    _tick()
    assert set(_listed(project)) == {coder.label}, "it is the command's for a minute"
    monkeypatch.setattr(retire, "_now", lambda: datetime.now(UTC) + timedelta(seconds=61))
    _tick()
    assert _listed(project) == {}
