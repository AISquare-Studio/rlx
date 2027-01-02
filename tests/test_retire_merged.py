"""AR1: once a task's work is merged, its finished agents leave the list by themselves.

The owner asked three times for the list to be cleared: after a merge the task's coder, reviewer
and tester stayed as *done* rows until somebody stopped each. A manager's or a person's
``task done --merged`` is the one signal (``services.retire``): a merged pull request is not, as a
task can have two, nor a tester's ``task done``, which comes before the merge. Most of these say
who stays.

Driven as ``test_fleet_autostop_done`` drives a park: the fleet's in-memory tmux, a process table
written by hand, the idle window crossed by moving auto-stop's clock.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import harness, home_mark, orchestrator, paths
from aisquare.core.config import WatchSettings, load_config, save_config
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo, TeamEvent, TeamTask
from aisquare.services import autostop, home_change, managers, retire
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services import watch as watch_service
from tests import test_fleet_autostop_done as done_suite
from tests.test_fleet_autostop_done import (
    _coder_in_review,
    _park,
    _parked,
    _read_up,
    _row,
    _task,
    _worker,
)
from tests.test_fleet_service import FakeTmux, _git
from tests.test_managers_fleet import Pair

tmux = done_suite.tmux
clock = done_suite.clock
claude_on_path = done_suite.claude_on_path
repo = done_suite.repo
project = done_suite.project
later = done_suite.later
tree = done_suite.tree
nudges = done_suite.nudges

pytestmark = pytest.mark.usefixtures("tree", "later", "claude_on_path")


def _judged(agent: FleetAgent, task: TeamTask, words: str = "PASS") -> None:
    """``agent``'s verdict on ``task``, the board read up to it."""
    team_service.add_note(words, kind="result", task_ref=task.id, session_ref=agent.session_id)
    _read_up(agent)


def _checker(
    project: ProjectInfo, tmux: FakeTmux, role: str, task: TeamTask, *, assigned: bool
) -> FleetAgent:
    agent = _worker(project, tmux, role=role, task_id=task.id if assigned else None)
    _judged(agent, task)
    return agent


def _park_all(project: ProjectInfo, *agents: FleetAgent) -> list[FleetAgent]:
    """One pass of auto-stop's, which parks each of ``agents``."""
    stopped = {f.verdict.agent.id for f in autostop.reap_finished([project]) if f.stopped}
    assert {agent.id for agent in agents} <= stopped
    return [_row(agent) for agent in agents]


def _three(project: ProjectInfo, tmux: FakeTmux) -> tuple[TeamTask, list[FleetAgent]]:
    """A task in review with its coder, its tester and its reviewer, all parked."""
    coder, task = _coder_in_review(project, tmux)
    tester = _checker(project, tmux, "tester", task, assigned=True)
    reviewer = _checker(project, tmux, "reviewer", task, assigned=True)
    _read_up(coder)
    return task, _park_all(project, coder, tester, reviewer)


def _runs_tests(tmux: FakeTmux, agent: FleetAgent, tree: list[tuple[int, int, str]]) -> None:
    pid = tmux.pids[agent.pane_id]
    tree += [(pid + 100, pid, "/bin/zsh"), (pid + 101, pid + 100, "Python")]


def _listed(project: ProjectInfo) -> dict[str, str | None]:
    return {s.agent.label: s.detail for s in fleet_service.list_agents(project)}


def _done(task: TeamTask, *args: str, json_output: bool = False) -> str:
    lead = ["--json"] if json_output else []
    ran = CliRunner().invoke(app, [*lead, "task", "done", task.id, *args])
    assert ran.exit_code == 0, ran.output
    return ran.output


def _lines(project: ProjectInfo, kind: str = "watch") -> list[TeamEvent]:
    with store_session() as store:
        return [e for e in store.recent_events(project.id, limit=100) if e.kind == kind]


def _tick() -> None:
    watch_service.Watcher(WatchSettings(), stale=False).tick()


def _marks() -> dict[str, str]:
    with store_session() as store:
        return dict(store.list_meta(retire.MERGED))


# --- who leaves --------------------------------------------------------------------------------


def test_a_merged_tasks_three_agents_leave_the_list_and_one_line_says_so(
    tmux: FakeTmux, project: ProjectInfo, nudges: list[str]
) -> None:
    task, agents = _three(project, tmux)
    labels = [agent.label for agent in agents]
    assert set(_listed(project)) == set(labels)
    nudges.clear()

    out = _done(task, "--merged")

    assert _listed(project) == {}
    assert all((_row(a).ended_by, _row(a).paused_at) == ("stopped", None) for a in agents)
    assert f"retired {', '.join(labels)}: #{task.number} is merged" in " ".join(out.split())
    [line] = _lines(project)
    assert line.text == (f"#{task.number} is merged: retired its 3 agents, {', '.join(labels)}")
    assert (line.to_role, line.task_id) == (None, task.id), "news: it wakes nobody"
    assert _marks() == {}, "nothing is left to look for"
    _tick()
    assert len(_lines(project)) == 1, "said once"


def test_one_that_runs_in_a_window_from_before_stays_until_its_person_ends_it(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """The person went on from older files of rlx (HM1): these have the coder as parked on the
    merged task, and it was woken for another since, in a window that they do not know."""
    task, agents = _three(project, tmux)
    coder, *others = agents
    line = ["rlx", "launch", "coder", "--agent", "claude-code", "--", "--resume"]
    runs = tmux.spawn_window(
        "asq-of-the-newer-files",
        name=coder.label,
        cwd=tmp_path,
        command=[*line, coder.session_id or ""],
    )
    home_change._is_the_home_again(
        paths.aisquare_home(), home_mark.Mark(id="this-home", left="2027-01-01"), None
    )

    _done(task, "--merged")
    _tick()

    assert runs.pane_id not in tmux.killed and not tmux.facts[runs.pane_id].dead
    assert set(_listed(project)) == {coder.label}
    [said] = _lines(project)
    assert f"retired its 2 agents, {', '.join(each.label for each in others)}" in said.text
    assert f"{coder.label} stays: it still runs in a window from before" in said.text

    fleet_service.stop(project, coder.label, actor="user")  # the person's own stop ends it
    assert runs.pane_id in tmux.killed
    _tick()
    assert _marks() == {}, "nothing is left to look for"


@pytest.mark.parametrize("looks", ["before the command does", "while the command does"])
def test_the_command_says_who_left_whenever_the_watcher_looks(
    looks: str, tmux: FakeTmux, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watcher took them first, and the command said *done* and no more."""
    task, agents = _three(project, tmux)
    ticks: list[str] = []

    def look() -> None:
        if not ticks:
            ticks.append(looks)
            _tick()

    finish, stop = team_service.finish_task, fleet_service.stop

    def finished(*args: Any, **how: Any) -> TeamTask:
        closed = finish(*args, **how)
        look()
        return closed

    def stopped(*args: Any, **how: Any) -> Any:
        look()
        return stop(*args, **how)

    if looks == "before the command does":
        monkeypatch.setattr(team_service, "finish_task", finished)
    else:
        monkeypatch.setattr(fleet_service, "stop", stopped)
    out = " ".join(_done(task, "--merged").split())
    labels = ", ".join(agent.label for agent in agents)
    assert ticks == [looks] and _listed(project) == {}
    assert f"retired {labels}: #{task.number} is merged" in out
    assert [line.text for line in _lines(project)] == [
        f"#{task.number} is merged: retired its 3 agents, {labels}"
    ]
    assert _marks() == {}


def test_a_close_whose_command_never_looked_is_the_watchers_after_a_minute(
    tmux: FakeTmux, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, agents = _three(project, tmux)
    team_service.finish_task(task.id, merged=True)  # and the command was killed
    _tick()
    assert len(_listed(project)) == len(agents) and _lines(project) == []
    monkeypatch.setattr(retire, "_now", lambda: datetime.now(UTC) + timedelta(seconds=61))
    _tick()
    assert _listed(project) == {} and _marks() == {}
    assert len(_lines(project)) == 1


def test_a_manager_may_say_it_and_no_other_agent(
    tmux: FakeTmux, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, agents = _three(project, tmux)
    manager = _worker(project, tmux, role="manager")
    tester = agents[1]
    for who in (tester, agents[0]):
        ran = CliRunner().invoke(
            app, ["--json", "task", "done", task.id, "--merged", "--as", str(who.session_id)]
        )
        assert ran.exit_code == 1 and "managers_word" in ran.output, ran.output
    monkeypatch.setenv(orchestrator.FLEET_AGENT_ENV_VAR, tester.id)  # its own shell, no --as
    with pytest.raises(managers.ManagersWord, match="only a manager or a person"):
        team_service.finish_task(task.id, merged=True)
    monkeypatch.delenv(orchestrator.FLEET_AGENT_ENV_VAR)
    assert _task(task).status == "review" and len(_listed(project)) == 4, "nothing changed"

    _judged(manager, task)  # as it does for a task no reviewer took
    out = _done(task, "--merged", "--as", str(manager.session_id))
    assert set(_listed(project)) == {manager.label}, "and it never retires itself"
    assert "still running" not in out and _marks() == {}, "nor waits to"


def test_a_testers_done_retires_nothing(tmux: FakeTmux, project: ProjectInfo) -> None:
    task, agents = _three(project, tmux)
    out = _done(task, "--as", str(agents[1].session_id))
    _tick()
    assert set(_listed(project)) == {agent.label for agent in agents}
    assert "--merged" not in out, "nor is it told of a word that is not its own"
    assert _lines(project) == [] and _marks() == {}


# --- who stays ---------------------------------------------------------------------------------


def _holds(project: ProjectInfo, coder: FleetAgent) -> TeamTask:
    other, _ = team_service.add_task("the second pull request", role="coder", cwd=project.root)
    team_service.claim_task(other.id, session_ref=coder.session_id)
    team_service.review_task(other.id, note="PR #2 is up", session_ref=coder.session_id)
    return other


def _checks(project: ProjectInfo, checker: FleetAgent) -> TeamTask:
    other, _ = team_service.add_task("another pull request", role="coder", cwd=project.root)
    _judged(checker, other, "FAIL")
    return other


@pytest.mark.parametrize(("role", "also"), [("coder", _holds), ("reviewer", _checks)])
def test_one_that_another_open_task_needs_stays_until_that_is_merged(
    role: str,
    also: Callable[[ProjectInfo, FleetAgent], TeamTask],
    tmux: FakeTmux,
    project: ProjectInfo,
) -> None:
    if role == "coder":
        agent, task = _coder_in_review(project, tmux)
    else:
        task, _ = team_service.add_task("wire the auth flow", role="coder", cwd=project.root)
        agent = _checker(project, tmux, role, task, assigned=False)
    other = also(project, agent)
    _read_up(agent)
    _park(project, agent)

    out = _done(task, "--merged")
    assert f"kept {agent.label}: #{other.number} is still open" in " ".join(out.split())
    _tick()
    assert set(_listed(project)) == {agent.label}
    [why] = _lines(project)
    assert (
        why.text == f"#{task.number} is merged. {agent.label} stays: #{other.number} is still open"
    )

    _done(other, "--merged")
    assert _listed(project) == {} and len(_lines(project)) == 2
    _tick()
    assert _marks() == {} and len(_lines(project)) == 2


def test_one_with_a_line_it_has_not_read_stays(tmux: FakeTmux, project: ProjectInfo) -> None:
    task, agents = _three(project, tmux)
    coder = agents[0]
    team_service.add_note("one more thing", to_role=coder.label, cwd=project.root)
    out = _done(task, "--merged", json_output=True)
    retired = json.loads(out)["retired"]
    assert retired["agents"] == [agent.label for agent in agents[1:]]
    [kept] = retired["kept"]
    assert kept["label"] == coder.label and "#" in kept["why"]
    assert set(_listed(project)) == {coder.label}


def test_one_that_still_runs_leaves_once_it_has_finished(
    tmux: FakeTmux, project: ProjectInfo, tree: list[tuple[int, int, str]]
) -> None:
    coder, task = _coder_in_review(project, tmux)
    _runs_tests(tmux, coder, tree)
    out = _done(task, "--merged")
    assert f"still running, retired once finished: {coder.label}" in " ".join(out.split())
    _tick()
    assert _row(coder).ended_at is None and _marks() != {}, "what it runs is not cut off"

    tree.clear()
    _tick()
    assert _row(coder).ended_by == "stopped" and _listed(project) == {} and _marks() == {}
    assert len(_lines(project)) == 1


def test_a_look_that_finds_nothing_new_writes_nothing(
    tmux: FakeTmux, project: ProjectInfo, tree: list[tuple[int, int, str]]
) -> None:
    """The watcher looks once a minute for as long as an agent of the task stays, which may be for
    days: here one that another open task needs, and one that still runs."""
    coder, task = _coder_in_review(project, tmux)
    _holds(project, coder)
    _read_up(coder)
    tester = _checker(project, tmux, "tester", task, assigned=True)
    _runs_tests(tmux, tester, tree)
    _park(project, coder)
    out = " ".join(_done(task, "--merged").split())
    assert f"kept {coder.label}" in out and f"once finished: {tester.label}" in out

    with contextlib.closing(sqlite3.connect(paths.db_path())) as beside:

        def written() -> int:  # moves with each change that another connection commits
            return int(beside.execute("PRAGMA data_version").fetchone()[0])

        before = written()
        for _ in range(3):
            # A minute later: SQLite passes over a write that changes nothing, its date included.
            beside.execute("UPDATE team_meta SET updated_at = updated_at - 60")
            beside.commit()
            [looked] = retire.retire_waiting_agents()
            assert (looked.running, [label for label, _ in looked.kept]) == (
                (tester.label,),
                [coder.label],
            )
        assert written() == before
        tree.clear()
        _tick()
        assert written() > before, "the control"
    assert _row(tester).ended_by == "stopped" and set(_listed(project)) == {coder.label}


def test_a_reviewer_with_no_task_of_its_own_leaves_at_the_next_tick(
    tmux: FakeTmux, project: ProjectInfo
) -> None:
    """Auto-stop keeps it while any task is in review, as it may take that one next: so it runs
    until its last one closes."""
    coder, task = _coder_in_review(project, tmux)
    reviewer = _checker(project, tmux, "reviewer", task, assigned=False)
    _read_up(coder)
    _park(project, coder)
    out = " ".join(_done(task, "--merged").split())
    assert f"retired {coder.label}" in out and f"once finished: {reviewer.label}" in out
    _tick()
    assert _listed(project) == {} and _marks() == {}
    assert [reviewer.label in line.text for line in _lines(project)] == [False, True]


def test_one_that_had_not_begun_on_it_leaves_too(tmux: FakeTmux, project: ProjectInfo) -> None:
    """The close takes the task off its row, and it wrote nothing there: only the close's own
    record says that it was spawned for it."""
    coder, task = _coder_in_review(project, tmux)
    tester = _worker(project, tmux, role="tester", task_id=task.id)
    _read_up(coder)
    _park(project, coder)
    out = " ".join(_done(task, "--merged").split())
    assert f"retired once finished: {tester.label}" in out
    _tick()
    assert _listed(project) == {} and _marks() == {}


def test_a_task_reopened_after_all_keeps_its_agents(
    tmux: FakeTmux, project: ProjectInfo, tree: list[tuple[int, int, str]]
) -> None:
    coder, task = _coder_in_review(project, tmux)
    _runs_tests(tmux, coder, tree)
    _done(task, "--merged")
    team_service.reopen_task(task.id, reason="CI is red on main")
    _tick()
    assert _marks() == {} and _row(coder).ended_at is None


def test_another_tasks_agents_are_not_looked_at(tmux: FakeTmux, project: ProjectInfo) -> None:
    coder, task = _coder_in_review(project, tmux)
    other = _coder_in_review_of(project, tmux, "something else")
    _park_all(project, coder, other)
    # Talk about a task is not work on it, though nothing else keeps this one: its own is dropped.
    for kind in ("note", "question"):
        team_service.add_note(
            "looks fine?", kind=kind, task_ref=task.id, session_ref=other.session_id
        )
    with store_session() as store:
        for each in store.team_tasks(project.id):
            if each.id != task.id:
                store.set_task_status(each.id, "dropped")
    _done(task, "--merged")
    assert set(_listed(project)) == {other.label}


def test_of_several_managers_one_ends_its_own_agents_alone(
    tmux: FakeTmux, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As ``fleet reap`` and every stop of a manager's: another's agent that judged the task is
    the other manager's to end, or a person's."""
    pair = Pair(project, tmux, monkeypatch)
    task, _ = team_service.add_task(
        "wire the auth flow", role="coder", session_ref=pair.manager.session_id, cwd=project.root
    )
    team_service.claim_task(task.id, session_ref=pair.coder.session_id)
    team_service.review_task(task.id, note="up", session_ref=pair.coder.session_id)
    with store_session() as store:
        team_service._emit(
            store,
            project.id,
            "result",
            "PASS",
            session_id=pair.writer.session_id,
            task_id=task.id,
            manager="docs",
        )
    pair.read_all()
    _park_all(project, pair.coder, pair.writer)

    _done(task, "--merged", "--as", str(pair.manager.session_id))
    _tick()
    assert _row(pair.coder).ended_by == "stopped" and _parked(_row(pair.writer))

    _done(task, "--merged")
    assert not _parked(_row(pair.writer)), "a person's word ends any of them"


def _coder_in_review_of(project: ProjectInfo, tmux: FakeTmux, title: str) -> FleetAgent:
    task, _ = team_service.add_task(title, role="coder", cwd=project.root)
    coder = _worker(project, tmux, role="coder", task_id=task.id)
    team_service.claim_task(task.id, session_ref=coder.session_id)
    team_service.review_task(task.id, note="up", session_ref=coder.session_id)
    _read_up(coder)
    return coder


def test_with_auto_stop_off_nothing_is_retired(tmux: FakeTmux, project: ProjectInfo) -> None:
    task, agents = _three(project, tmux)
    config = load_config()
    config.fleet.auto_stop_finished = False
    save_config(config)
    out = _done(task, "--merged")
    _tick()
    assert set(_listed(project)) == {agent.label for agent in agents} and _marks() == {}
    assert "auto-stop is off: its agents stay until you stop them" in " ".join(out.split())


# --- what is said ------------------------------------------------------------------------------


def test_done_without_merged_says_who_is_still_parked(tmux: FakeTmux, project: ProjectInfo) -> None:
    task, agents = _three(project, tmux)
    out = " ".join(_done(task).split())
    assert "3 agents of it are still parked; --merged retires them" in out
    assert len(_listed(project)) == 3
    told = json.loads(_done(task, json_output=True))["still_parked"]
    assert told == [agent.label for agent in agents]
    again = " ".join(_done(task, "--merged").split())  # said after all: the close is no bar
    assert f"retired {agents[0].label}" in again and _listed(project) == {}

    coder, lone = _coder_in_review(project, tmux)
    _park(project, coder)
    assert "1 agent of it is still parked; --merged retires it" in " ".join(_done(lone).split())
    nobody, _ = team_service.add_task("nobody's", role="coder", cwd=project.root)
    assert "parked" not in _done(nobody)


@pytest.mark.parametrize("work", ["uncommitted", "unpushed", "none"])
def test_work_found_nowhere_else_is_named_and_its_worktree_stays_through_a_reap(
    work: str, tmux: FakeTmux, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = fleet_service.spawn
    with monkeypatch.context() as own_tree:
        own_tree.setattr(
            fleet_service, "spawn", lambda *a, **how: made(*a, **{**how, "worktree": True})
        )
        coder, task = _coder_in_review(project, tmux)
    assert coder.worktree and coder.cwd != project.root
    if work != "none":
        (coder.cwd / "half.txt").write_text("half done\n", encoding="utf-8")
    if work == "unpushed":
        _git("add", "half.txt", cwd=coder.cwd)
        _git("commit", "-qm", "half", cwd=coder.cwd)
    _park(project, coder)

    out = " ".join(_done(task, "--merged").split())

    assert _listed(project) == {}, "retired like any other"
    [line] = _lines(project)
    why = {"uncommitted": "uncommitted changes", "unpushed": "commits on no remote branch yet"}
    if work == "none":
        assert "left work" not in line.text and "left work" not in out
    else:
        said = f"{coder.label} left work in its worktree, which stays: {why[work]}"
        assert said in line.text and str(coder.cwd) in line.text and said in out
    fleet_service.reap(project)
    assert coder.cwd.is_dir() is (work != "none")


# --- the list, and the manager's cycle ---------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "words"),
    [
        ("review", "in review"),
        ("todo", "open"),
        ("doing", "open"),
        ("blocked", "blocked"),
        ("done", "closed"),
        ("dropped", "closed"),
    ],
)
def test_the_list_says_what_a_finished_agent_waits_for(
    status: str, words: str, tmux: FakeTmux, project: ProjectInfo
) -> None:
    task, agents = _three(project, tmux)
    with store_session() as store:
        store.set_task_status(task.id, status)  # type: ignore[arg-type]
    said = f"done · #{task.number} {words}"
    assert _listed(project) == dict.fromkeys((agent.label for agent in agents), said)


def test_of_two_tasks_the_list_names_the_open_one_and_of_none_that_it_wakes(
    tmux: FakeTmux, project: ProjectInfo
) -> None:
    coder, task = _coder_in_review(project, tmux)
    other = _holds(project, coder)
    _read_up(coder)
    loose = _worker(project, tmux, role="coder")
    team_service.add_note("looked around", kind="result", session_ref=loose.session_id)
    _read_up(loose)
    _read_up(coder)
    _park_all(project, coder, loose)
    with store_session() as store:
        store.set_task_status(task.id, "done")
    assert _listed(project) == {
        coder.label: f"done · #{other.number} in review",
        loose.label: "done · wakes when told",
    }


def test_the_list_names_the_task_a_reviewer_with_none_of_its_own_judged(
    tmux: FakeTmux, project: ProjectInfo
) -> None:
    _, task = _coder_in_review(project, tmux)
    reviewer = _checker(project, tmux, "reviewer", task, assigned=False)
    with store_session() as store:
        store.set_task_status(task.id, "done")
    _read_up(reviewer)
    _park_all(project, reviewer)
    assert _listed(project)[reviewer.label] == f"done · #{task.number} closed"


def test_the_managers_start_pack_names_the_step(tmux: FakeTmux, project: ProjectInfo) -> None:
    def once_merged() -> str:
        return next(
            line
            for line in harness.role_cycle("manager", "ses-1", fleet=lambda verb: f"fleet {verb}")
            or []
            if "--merged" in line
        )

    rule = once_merged()
    assert "task done <id> --merged --as ses-1`" in rule and "leave the task open" in rule
    assert "fleet stop" not in rule
    config = load_config()
    config.fleet.auto_stop_finished = False
    save_config(config)
    assert "fleet stop" in once_merged(), "nothing is parked then: it stops them itself"


def test_a_mark_that_cannot_be_read_costs_the_tick_nothing(
    tmux: FakeTmux, project: ProjectInfo
) -> None:
    task, agents = _three(project, tmux)
    _done(task)
    with store_session() as store:
        store.set_meta(f"{retire.MERGED}{task.id}", "[")
        store.set_meta(f"{retire.MERGED}tsk_gone", "{}")
    assert retire.retire_waiting_agents() == [], "the one is not merged, the other not there"
    assert len(_listed(project)) == len(agents) and _marks() == {}
    assert autostop.never_stopped(agents[0]) is False
