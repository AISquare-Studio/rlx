"""An agent is never started a second time while it runs in a window these files know nothing of.

With the disk of rlx's files gone, a person may go on from the files as they were before a move.
Those have every agent paused, as the move had paused them, while the real ones run on. A resume
began each of them a second time, on one conversation (HM1, the walk of 89d323742).

The older files are made as a person gets them: the home copied while its agents are paused, the
agents resumed, and the copy put in the home's place.
"""

from __future__ import annotations

import re
import shlex
import shutil
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui import home_gone
from aisquare.cli.ui.views import fleet_bulk
from aisquare.core import home_mark, launch_seal, orchestrator, paths, procs, program
from aisquare.core import tmux as tmux_core
from aisquare.core.agent_adapters import _ADAPTERS
from aisquare.core.agent_adapters.types import AgentAdapter
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxTimedOut
from aisquare.models import FleetAgent, ProjectInfo, TeamTask
from aisquare.services import (
    diagnostics,
    home_change,
    home_forecast,
    home_migration,
    one_model,
    revive,
    team,
)
from aisquare.services import fleet as fleet_service
from tests import test_a_restart_never_makes_a_second_copy as copies
from tests.test_fleet_service import FakeTmux, _add_task, _coder, _events, _two_slots_with_usage

tmux = copies.tmux
clock = copies.clock
claude_on_path = copies.claude_on_path
repo = copies.repo
project = copies.project
machine = copies.machine
nudges = copies.nudges
_a_calm_fleet = copies._a_calm_fleet

LABELS = ("merge", "docs")


def _launched(*args: str, agent: str = "claude-code") -> list[str]:
    """A fleet window's command line, as tmux has it of an agent started with ``args``."""
    return ["python", "-P", "-m", "aisquare", "launch", "coder", "--agent", agent, "--", *args]


def _go_on_from_older_files(
    project: ProjectInfo, tmp_path: Path, meanwhile: Callable[[], None] = lambda: None
) -> None:
    """The home as it was while everything was paused, in place of the one its agents run on."""
    was = home_mark.Mark(id="this-home", left="2027-01-01")
    home, older = paths.aisquare_home(), tmp_path / "older"
    fleet_service.bulk("pause", projects=[project])
    shutil.copytree(home, older, symlinks=True)
    fleet_service.bulk("resume", projects=[project])
    meanwhile()
    shutil.rmtree(home)
    shutil.copytree(older, home, symlinks=True)
    home_change._is_the_home_again(home, was, None)


@pytest.fixture(params=["never moved", "put back"])
def files(request: pytest.FixtureRequest) -> Callable[[], None]:
    """What the person did with rlx's files before an agent of theirs is started again."""

    def put_back() -> None:
        home_change._is_the_home_again(
            paths.aisquare_home(), home_mark.Mark(id="this-home", left="2027-01-01"), None
        )

    return put_back if request.param == "put back" else lambda: None


@pytest.fixture
def left_running(tmux: FakeTmux, project: ProjectInfo, tmp_path: Path) -> list[FleetAgent]:
    """Two agents that run, and that the files in use have as paused."""
    agents = [copies._agent(project, tmp_path, label=label) for label in LABELS]
    _go_on_from_older_files(project, tmp_path)
    assert copies._live(project) == [], "the premise"
    for agent in agents:
        assert len(copies._windows(tmux, agent.session_id or "")) == 1, "the premise"
    return agents


def _each_runs_once(tmux: FakeTmux, agents: list[FleetAgent]) -> None:
    for agent in agents:
        assert len(copies._windows(tmux, agent.session_id or "")) == 1, agent.label


def _one_by_one(project: ProjectInfo) -> list[str]:
    said = []
    for label in LABELS:
        with pytest.raises(fleet_service.RunsUnlisted) as refused:
            copies._restart(project, label)
        said.append(str(refused.value))
    return said


def _started_fresh(project: ProjectInfo) -> list[str]:
    with pytest.raises(fleet_service.RunsUnlisted) as refused:
        copies._restart(project, LABELS[0], fresh=True)
    return [str(refused.value)]


def _fleet_resume(project: ProjectInfo) -> list[str]:
    report = fleet_service.bulk("resume", projects=[project])
    assert {receipt.outcome for receipt in report.receipts} == {"failed"}
    assert fleet_service.is_paused(project), "its agents are still down by these files"
    return [receipt.why or "" for receipt in report.receipts]


def _the_moves_own(project: ProjectInfo) -> list[str]:
    with store_session() as store:
        rows = store.fleet_label_heads(project.id)
    said = []
    for row in rows:
        paused = home_migration.PausedAgent(
            project_id=project.id, project="repo", agent_id=row.id, label=row.label, role=row.role
        )
        with pytest.raises(fleet_service.RunsUnlisted) as refused:
            home_migration._resume_agent(paused, "go on")
        said.append(str(refused.value))
    return said


def _by_command(project: ProjectInfo) -> list[str]:
    done = CliRunner().invoke(app, ["fleet", "restart", LABELS[0], "--project", project.id])
    assert done.exit_code == 1, done.output
    return [" ".join(done.output.split())]


EVERY_WAY = pytest.mark.parametrize(
    "way", [_one_by_one, _started_fresh, _fleet_resume, _the_moves_own, _by_command]
)


@EVERY_WAY
def test_no_way_starts_an_agent_that_still_runs_a_second_time(
    tmux: FakeTmux,
    project: ProjectInfo,
    left_running: list[FleetAgent],
    way: Callable[[ProjectInfo], list[str]],
) -> None:
    opened = len(tmux.spawned)
    said = way(project)
    _each_runs_once(tmux, left_running)
    assert len(tmux.spawned) == opened, "no window was opened"
    for text in said:
        label = next(one for one in LABELS if one in text)
        assert "still runs in a window from before these files were used" in text
        assert "puts its tasks back on the board" in text
        assert fleet_service.WHAT_WAS_SAID_SINCE in text, "it may be the only copy"
        for verb in ("stop", "restart"):
            ref = (re.escape(project.id), r"[a-z]+-[a-z]+")
            assert re.search(rf"fleet {verb} --project ({'|'.join(ref)}) {label}`", text), text


def test_the_app_says_it_with_its_own_buttons(
    project: ProjectInfo, left_running: list[FleetAgent], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(program, "in_app", lambda: True)
    for text in (*_one_by_one(project), *_fleet_resume(project)):
        assert "Press Restart on that agent: it ends there, and goes on here from its" in text
        assert text.endswith(fleet_service.WHAT_WAS_SAID_SINCE), "it may be the only copy"
        assert "`" not in text and "rlx fleet" not in text


def _claimed(project: ProjectInfo, agent: FleetAgent) -> str:
    task = _add_task(project, "merge the queue")
    with store_session() as store:
        until = datetime.now(UTC) + timedelta(hours=1)
        assert store.claim_task(task.id, agent.session_id or "", until)
    return task.id


@pytest.fixture
def with_a_task(tmux: FakeTmux, project: ProjectInfo, tmp_path: Path) -> tuple[FleetAgent, str]:
    agent = copies._agent(project, tmp_path, label=LABELS[0])
    task_id = _claimed(project, agent)
    _go_on_from_older_files(project, tmp_path)
    return agent, task_id


def test_the_app_s_restart_ends_it_there_and_it_goes_on_with_its_conversation_and_task(
    tmux: FakeTmux, project: ProjectInfo, with_a_task: tuple[FleetAgent, str]
) -> None:
    was, task_id = with_a_task
    [old] = copies._windows(tmux, was.session_id or "")
    yes = fleet_service.PersonsPress(ends_unlisted=True)
    fleet_service.restart(project, was.label, agent_id=was.id, press=yes)
    back = copies._one_copy(tmux, project, was)
    assert old in tmux.killed and back.pane_id != old and back.session_id == was.session_id
    with store_session() as store:
        task = store.get_task(task_id)
    assert task is not None and task.claimed_by == was.session_id, "its task stayed its own"


@pytest.fixture
def tells_its_end(
    tmux: FakeTmux, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> Callable[[FleetAgent], None]:
    """An agent's window tells these files of its end as it closes, as Claude Code does when its
    terminal goes: from a window whose row they do not have."""
    real = tmux.kill_window

    def as_its_window_closes(was: FleetAgent) -> None:
        its_own = copies._windows(tmux, was.session_id or "")

        def kill(pane_id: str) -> None:
            real(pane_id)
            if pane_id in its_own:
                with monkeypatch.context() as its_env:
                    its_env.setenv(orchestrator.FLEET_AGENT_ENV_VAR, "agt_of_the_other_files")
                    team.hook_session_end(was.session_id or "", project.root)

        monkeypatch.setattr(tmux, "kill_window", kill)

    return as_its_window_closes


def _task(task_id: str) -> TeamTask:
    with store_session() as store:
        task = store.get_task(task_id)
    assert task is not None
    return task


def test_its_task_is_never_up_for_grabs_while_it_is_restarted(
    tmux: FakeTmux,
    project: ProjectInfo,
    with_a_task: tuple[FleetAgent, str],
    tells_its_end: Callable[[FleetAgent], None],
) -> None:
    was, task_id = with_a_task
    tells_its_end(was)
    _restarted_in_the_app(project, was.label)
    copies._one_copy(tmux, project, was)
    task = _task(task_id)
    assert (task.status, task.claimed_by) == ("doing", was.session_id)
    assert _events(project, "task_released") == [], "not for a moment"


def test_an_end_that_no_restart_asked_for_puts_its_task_back_on_the_board(
    project: ProjectInfo, with_a_task: tuple[FleetAgent, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person types its exit in the old window: a real end."""
    was, task_id = with_a_task
    monkeypatch.setenv(orchestrator.FLEET_AGENT_ENV_VAR, "agt_of_the_other_files")
    team.hook_session_end(was.session_id or "", project.root)
    assert _task(task_id).status == "todo"


def _restarted_from_other_files(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, its_row: str
) -> FleetAgent:
    """An agent of these files that went on from others meanwhile: these have it as gone, and not
    as paused."""
    was = copies._agent(project, tmp_path, label=LABELS[0])
    tmux.kill_window(was.pane_id)
    if its_row == "exited":
        with store_session() as store:
            store.end_fleet_agent_if_live(was.id, exit_status=0, ended_by="died")
    tmux.spawn_window(
        "asq-of-the-older-files",
        name=was.label,
        cwd=tmp_path,
        command=_launched("--resume", was.session_id or ""),
    )
    if its_row == "unknown":  # it was the only one, so tmux ended with its window and began anew
        tmux.started = datetime.now(UTC) + timedelta(hours=1)
    home_change._is_the_home_again(
        paths.aisquare_home(), home_mark.Mark(id="this-home", left="2027-01-01"), None
    )
    return was


@pytest.mark.parametrize("its_row", ["lost", "exited"])
def test_back_on_the_disk_s_files_one_stop_ends_it_and_it_starts_well(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, its_row: str
) -> None:
    was = _restarted_from_other_files(tmux, project, tmp_path, its_row)
    fleet_service.stop(project, was.label)
    assert copies._windows(tmux, was.session_id or "") == [], "nothing of it runs on"
    fleet_service.restart(project, was.label)
    assert copies._one_copy(tmux, project, was).session_id == was.session_id


@pytest.mark.parametrize("its_row", ["lost", "exited", "unknown"])
def test_back_on_the_disk_s_files_it_is_restarted_there_and_runs_once(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    its_row: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tmux_core, "boot_id", lambda: "b00t-1")
    if its_row == "unknown":
        tmux.started = datetime.now(UTC)
    was = _restarted_from_other_files(tmux, project, tmp_path, its_row)
    [row] = fleet_service.list_agents(project, live_only=False)
    assert row.runs_unlisted and row.state == its_row
    with pytest.raises(fleet_service.RunsUnlisted):
        fleet_service.restart(project, was.label, press=fleet_service.PersonsPress())
    yes = fleet_service.PersonsPress(ends_unlisted=True)
    fleet_service.restart(project, was.label, press=yes)
    assert copies._one_copy(tmux, project, was).session_id == was.session_id


def test_back_on_the_disk_s_files_its_task_is_its_own_again(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    tells_its_end: Callable[[FleetAgent], None],
) -> None:
    was = _restarted_from_other_files(tmux, project, tmp_path, "lost")
    task_id = _claimed(project, was)
    tells_its_end(was)
    yes = fleet_service.PersonsPress(ends_unlisted=True)
    done = fleet_service.restart(project, was.label, press=yes)
    task = _task(task_id)
    assert (task.status, task.claimed_by) == ("doing", was.session_id)
    assert not [note for note in done.notes if "its task" in note]


def test_a_task_that_somebody_else_claimed_meanwhile_stays_theirs(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = copies._agent(project, tmp_path, label="other")
    was = _restarted_from_other_files(tmux, project, tmp_path, "lost")
    task_id = _claimed(project, was)

    def claims_it() -> None:
        with store_session() as store:
            until = datetime.now(UTC) + timedelta(hours=1)
            assert store.claim_task(task_id, other.session_id or "", until)

    copies._meanwhile(monkeypatch, "_respawn", claims_it)
    yes = fleet_service.PersonsPress(ends_unlisted=True)
    done = fleet_service.restart(project, was.label, press=yes)
    assert _task(task_id).claimed_by == other.session_id
    assert [note for note in done.notes if "claimed by another agent meanwhile" in note]


def test_a_plain_press_ends_no_window(
    tmux: FakeTmux, project: ProjectInfo, left_running: list[FleetAgent]
) -> None:
    with pytest.raises(fleet_service.RunsUnlisted):
        fleet_service.restart(project, LABELS[0], press=fleet_service.PersonsPress())
    _each_runs_once(tmux, left_running)


def test_the_listing_marks_them_and_only_them(
    tmux: FakeTmux, project: ProjectInfo, left_running: list[FleetAgent]
) -> None:
    _coder(project, label="new")
    marked = {
        row.agent.label: (row.runs_unlisted, row.detail)
        for row in fleet_service.list_agents(project)
    }
    assert {label: said[0] for label, said in marked.items()} == {
        LABELS[0]: True,
        LABELS[1]: True,
        "new": False,
    }
    assert marked[LABELS[0]][1] == "still runs in a window from before these files were used"
    fleet_service.stop(project, LABELS[0])
    assert [row.agent.label for row in fleet_service.list_agents(project) if row.runs_unlisted] == [
        LABELS[1]
    ]


def test_a_listing_of_any_other_home_looks_for_none(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copies._agent(project, tmp_path, label=LABELS[0])
    fleet_service.bulk("pause", projects=[project])

    def never() -> list[Any]:
        raise AssertionError("asked")

    monkeypatch.setattr(fleet_service, "_unlisted_windows", never)
    assert [row.state for row in fleet_service.list_agents(project)] == ["paused"]
    assert fleet_service.agents_running_unlisted() == []


def test_the_question_before_a_resume_says_who_is_left_and_the_answer_says_it_once(
    project: ProjectInfo, left_running: list[FleetAgent], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(program, "in_app", lambda: True)
    plan = fleet_service.bulk_plan("resume", projects=[project])
    asked = fleet_bulk.plan_text(plan).plain
    assert fleet_bulk.WILL_RESUME not in asked
    assert asked.count("still runs in a window from before") == len(LABELS)

    toasts: list[str] = []
    node = SimpleNamespace(notify=lambda text, **_: toasts.append(text))
    report = fleet_service.bulk(
        "resume",
        projects=[project],
        shown=plan,
        on_receipt=lambda receipt: fleet_bulk.agent_toast(cast(Any, node), receipt, "resume"),
    )
    assert toasts == [], "each is in the summary, which comes right after"
    for label in LABELS:
        assert fleet_bulk.summary_text(report).count(f"{label} (") == 1
    assert fleet_service.is_paused(project)


def test_stopped_and_started_again_it_is_an_agent_like_any_other(
    tmux: FakeTmux, project: ProjectInfo, left_running: list[FleetAgent]
) -> None:
    """The way on that is said: stop, restart, then a note, a restart and a stop of it."""
    was, other = left_running
    stopped = fleet_service.stop(project, was.label)
    assert stopped.agent.ended_by == "stopped"
    assert copies._windows(tmux, was.session_id or "") == []
    _each_runs_once(tmux, [other])

    copies._restart(project, was.label)
    back = copies._one_copy(tmux, project, was)
    tmux.set_command(back.pane_id, "claude")
    told = fleet_service.tell(project, was.label, "look at the queue")
    assert told.delivered, told.how
    copies._restart(project, was.label)
    again = copies._one_copy(tmux, project, was)
    assert again.id != back.id
    fleet_service.stop(project, was.label)
    assert copies._windows(tmux, was.session_id or "") == []


def test_stopped_by_the_command_and_restarted_by_the_command(
    tmux: FakeTmux, project: ProjectInfo, left_running: list[FleetAgent]
) -> None:
    for words in (("stop", LABELS[0]), ("restart", LABELS[0])):
        done = CliRunner().invoke(app, ["fleet", *words, "--project", project.id])
        assert done.exit_code == 0, done.output
    copies._one_copy(tmux, project, left_running[0])


def test_a_stop_by_an_agent_ends_no_window_that_is_on_no_record(
    tmux: FakeTmux, project: ProjectInfo, left_running: list[FleetAgent]
) -> None:
    with pytest.raises(fleet_service.FleetError):
        fleet_service.stop(project, LABELS[0], actor=left_running[1].session_id)
    _each_runs_once(tmux, left_running)


def test_a_window_that_will_not_close_leaves_the_agent_paused_and_says_so(
    tmux: FakeTmux, project: ProjectInfo, left_running: list[FleetAgent]
) -> None:
    tmux.refuse_kills = True
    with pytest.raises(fleet_service.FleetError, match="could not be closed"):
        fleet_service.stop(project, LABELS[0])
    tmux.refuse_kills = False
    _each_runs_once(tmux, left_running)
    with pytest.raises(fleet_service.RunsUnlisted):
        copies._restart(project, LABELS[0])


def test_a_stop_waits_for_the_program_to_end(
    tmux: FakeTmux,
    project: ProjectInfo,
    left_running: list[FleetAgent],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It writes the end of its conversation as its window goes, and a restart reads that."""
    [pane] = copies._windows(tmux, left_running[0].session_id or "")
    tmux.pids[pane] = 4242
    looks = [True, True, False]
    asked: list[int] = []

    def alive(pid: int) -> bool:
        asked.append(pid)
        return looks.pop(0) if looks else False

    monkeypatch.setattr(procs, "alive", alive)
    fleet_service.stop(project, LABELS[0])
    assert asked[:3] == [4242] * 3 and not looks


def test_a_program_that_outlives_its_window_leaves_the_agent_paused(
    tmux: FakeTmux,
    project: ProjectInfo,
    left_running: list[FleetAgent],
    clock: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    [pane] = copies._windows(tmux, left_running[0].session_id or "")
    tmux.pids[pane] = 4242
    monkeypatch.setattr(procs, "alive", lambda pid: pid == 4242)
    with pytest.raises(fleet_service.FleetError, match=r"still runs \(process 4242\)"):
        fleet_service.stop(project, LABELS[0])
    with store_session() as store:
        row = store.fleet_agent_by_label(project.id, LABELS[0], live_only=False)
    assert row is not None and row.paused_at is not None


def _stopped(project: ProjectInfo, label: str) -> None:
    fleet_service.stop(project, label)


def _restarted_in_the_app(project: ProjectInfo, label: str) -> None:
    yes = fleet_service.PersonsPress(ends_unlisted=True)
    fleet_service.restart(project, label, press=yes)


@pytest.mark.parametrize("press", [_stopped, _restarted_in_the_app])
def test_a_fork_s_window_is_never_its_source_s(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    press: Callable[[ProjectInfo, str], None],
) -> None:
    """A fork's command names the conversation it is of, and it is another agent at work."""
    was = copies._agent(project, tmp_path, label=LABELS[0])
    forks: list[FleetAgent] = []
    _go_on_from_older_files(
        project,
        tmp_path,
        lambda: forks.append(fleet_service.hand_off(project, was.label).started.agent),
    )
    [fork] = forks
    line = tmux.run("display-message", "-p", "-t", fork.pane_id, "#{pane_start_command}")
    assert was.session_id and was.session_id in line, "the premise"
    press(project, was.label)
    assert fork.pane_id not in tmux.killed and not tmux.facts[fork.pane_id].dead
    if press is _restarted_in_the_app:
        back = [row for row in copies._live(project) if row.label == was.label]
        assert [row.session_id for row in back] == [was.session_id]


def test_only_a_fork_of_it_runs_so_it_is_started_and_nothing_is_ended(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    was = copies._agent(project, tmp_path, label=LABELS[0])

    def forked_and_ended() -> None:
        fleet_service.hand_off(project, was.label)
        fleet_service.stop(project, was.label)

    _go_on_from_older_files(project, tmp_path, forked_and_ended)
    ended = list(tmux.killed)
    assert not any(row.runs_unlisted for row in fleet_service.list_agents(project))
    assert copies._restart(project, was.label).started.session_id == was.session_id
    assert tmux.killed == ended


@pytest.mark.parametrize("adapter", _ADAPTERS.values(), ids=lambda adapter: adapter.id)
def test_each_agent_s_own_launch_line_says_whose_window_it_is(
    adapter: AgentAdapter, tmp_path: Path
) -> None:
    # Every agent, opencode too, which is switched off here.
    its, new = "0199a213-81c0-7800-8aa1-bbab2a035a53", "0199a213-9999-7800-8aa1-bbab2a035a53"

    def runs(*args: str) -> str | None:
        line = shlex.join(_launched(*args, agent=adapter.id))
        return fleet_service._conversation_launched(line)

    for transcript in (None, tmp_path / "projects" / "p" / f"{its}.jsonl"):
        assert runs(*adapter.resume_args(its, transcript)) == its
        fork = adapter.fork_args(its, transcript)
        if fork is not None:
            assert runs(*fork.args) is None, "nobody's for certain"
            flags = adapter.capabilities.session_flags
            if fork.mints_id and flags is not None:
                assert runs(*fork.args, *flags.minted(new)) == new
                assert runs(*flags.minted(new), *fork.args) == new
    assert runs(f"go on with the work of {its}") is None, "a prompt that mentions it"
    assert runs() is None


def test_where_tmux_does_not_answer_nothing_is_started_and_nothing_ended(
    tmux: FakeTmux,
    project: ProjectInfo,
    left_running: list[FleetAgent],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def silent(*_: Any) -> Any:
        raise TmuxTimedOut("tmux did not answer in time")

    opened, ended = len(tmux.spawned), list(tmux.killed)
    for call in ("sessions_or_raise", "windows_or_raise"):
        with monkeypatch.context() as patched:
            patched.setattr(tmux, call, silent)
            for act in (copies._restart, _stopped, _restarted_in_the_app):
                with pytest.raises(fleet_service.TmuxSilent, match="try again"):
                    act(project, LABELS[0])
            assert not any(row.runs_unlisted for row in fleet_service.list_agents(project))
    assert (len(tmux.spawned), tmux.killed) == (opened, ended)
    _restarted_in_the_app(project, LABELS[0])
    _each_runs_once(tmux, left_running)


def test_one_that_began_another_conversation_since_is_neither_started_nor_ended(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its name in its project's fleet is all there is to go by, so rlx leaves it alone."""
    was = copies._agent(project, tmp_path, label=LABELS[0])
    _go_on_from_older_files(
        project, tmp_path, lambda: copies._restart(project, was.label, fresh=True)
    )
    runs = [pane for pane, facts in tmux.facts.items() if not facts.dead]
    with pytest.raises(fleet_service.RunsUnlisted, match="cannot tell what is in it") as refused:
        copies._restart(project, was.label)
    assert "attach" in str(refused.value)
    row = diagnostics._check_running_unlisted()
    assert row is not None and "cannot tell what is in it" in row.detail
    assert row.fix is not None and "attach" in row.fix and "fleet stop" not in row.fix
    session = fleet_service.session_name(fleet_service._stored_codename(project.id) or "")
    where = f"the window {was.label} of the tmux session {session}"
    assert row.ui_fix is not None and where in row.ui_fix and "`" not in row.ui_fix
    monkeypatch.setattr(program, "in_app", lambda: True)
    with pytest.raises(fleet_service.RunsUnlisted) as in_app:
        copies._restart(project, was.label)
    assert where in str(in_app.value) and "`" not in str(in_app.value)
    with pytest.raises(fleet_service.RunsUnlisted, match="was not stopped"):
        fleet_service.stop(project, was.label)
    said = CliRunner().invoke(app, ["fleet", "stop", was.label, "--project", project.id])
    assert said.exit_code != 0 and f"stopped {was.label} " not in said.output
    assert [pane for pane, facts in tmux.facts.items() if not facts.dead] == runs
    tmux.kill_window(runs[0])
    fleet_service.stop(project, was.label)


def test_an_agent_of_that_name_in_another_project_is_in_nobodys_way(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, files: Callable[[], None]
) -> None:
    was = copies._agent(project, tmp_path, label=LABELS[0])
    fleet_service.bulk("pause", projects=[project])
    tmux.spawn_window(
        "asq-somebody-else", name=was.label, cwd=tmp_path, command=["rlx", "launch", "coder"]
    )
    files()
    copies._restart(project, was.label)
    assert copies._one_copy(tmux, project, was).id != was.id


def test_doctor_names_each_and_its_way_on(
    project: ProjectInfo, left_running: list[FleetAgent]
) -> None:
    row = diagnostics._check_running_unlisted()
    assert row is not None and row.status == "warn"
    for label in LABELS:
        assert f"{label} on {project.root.name}" in row.detail
    assert row.fix is not None and "fleet stop" in row.fix and "fleet restart" in row.fix
    assert row.ui_fix is not None and "press Restart" in row.ui_fix and "`" not in row.ui_fix
    for label in LABELS:
        fleet_service.stop(project, label)
    assert diagnostics._check_running_unlisted() is None


def test_the_page_says_before_the_yes_that_agents_run_on(tmp_path: Path) -> None:
    from textual.app import App
    from textual.widgets import Static

    async def read() -> str:
        host: App[None] = App()
        async with host.run_test(size=(80, 24)) as pilot:
            older = home_forecast.Older(tmp_path / ".rlx-before-2027-01-01", "2027-01-01")
            await host.push_screen(home_gone.UseOlder(older))
            await pilot.pause()
            go = host.screen.query_one("#older-go")
            assert go.region.bottom <= 24 and go.region.height, "the buttons are on the screen"
            return " ".join(str(one.render()) for one in host.screen.query(Static))

    import asyncio

    said = asyncio.run(read())
    assert "Agents that run now keep running as they are" in said


# --- a healthy start is never refused, in files that were put back or in any other ----------------


def _the_restart(project: ProjectInfo, was: FleetAgent) -> None:
    copies._restart(project, was.label)


def _the_fresh_restart(project: ProjectInfo, was: FleetAgent) -> None:
    copies._restart(project, was.label, fresh=True)


def _the_switch(project: ProjectInfo, was: FleetAgent) -> None:
    fleet_service.switch(project, was.label, automatic=True)


def _the_restart_of_all(project: ProjectInfo, was: FleetAgent) -> None:
    report = fleet_service.bulk("restart", projects=[project])
    assert [receipt.outcome for receipt in report.receipts] == ["done"], report.receipts


def _the_pause_and_resume(project: ProjectInfo, was: FleetAgent) -> None:
    fleet_service.bulk("pause", projects=[project])
    report = fleet_service.bulk("resume", projects=[project])
    assert [receipt.outcome for receipt in report.receipts] == ["done"], report.receipts


def _the_switch_to_one_model(project: ProjectInfo, was: FleetAgent) -> None:
    fleet_service.restart(
        project, was.label, agent_id=was.id, spawned_by=one_model.SPAWNER, first_line="go on"
    )


def _the_moves_resume(project: ProjectInfo, was: FleetAgent) -> None:
    fleet_service.bulk("pause", projects=[project])
    paused = home_migration.PausedAgent(
        project_id=project.id, project="repo", agent_id=was.id, label=was.label, role=was.role
    )
    home_migration._resume_agent(paused, "go on")


STARTS = [
    _the_restart,
    _the_fresh_restart,
    _the_switch,
    _the_restart_of_all,
    _the_pause_and_resume,
    _the_switch_to_one_model,
    _the_moves_resume,
]


@pytest.fixture
def looked(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """What each look for an unlisted window found."""
    real = fleet_service._unlisted_of
    found: list[Any] = []

    def look(*args: Any, **kwargs: Any) -> Any:
        found.append(real(*args, **kwargs))
        return found[-1]

    monkeypatch.setattr(fleet_service, "_unlisted_of", look)
    return found


@pytest.mark.parametrize("closes", ["at once", "slowly", "never by itself"])
@pytest.mark.parametrize("start", STARTS)
def test_a_healthy_start_is_never_refused(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    looked: list[Any],
    files: Callable[[], None],
    request: pytest.FixtureRequest,
    start: Callable[[ProjectInfo, FleetAgent], None],
    closes: str,
) -> None:
    """Its old window may close slowly, or only when rlx closes it, and others run beside it."""
    _two_slots_with_usage(monkeypatch, work=95, personal=10)
    was = copies._agent(project, tmp_path, account="2")
    if start is not _the_restart_of_all and start is not _the_pause_and_resume:
        _coder(project, label="beside")
    task = _add_task(project, "merge the queue")
    assert task.id
    if closes == "slowly":
        tmux.status_lag = 3
    elif closes == "never by itself":
        tmux.honours_exit = False
    files()
    start(project, was)
    assert not any(looked), "nothing found"
    put_back = home_mark.put_back_at(paths.aisquare_home()) is not None
    assert bool(looked) == put_back, "asked only in files that were put back"
    looked.clear()
    copies._restart(project, was.label)
    assert not looked, "nor there any more, once it was started well"
    here = [row for row in copies._live(project) if row.label == was.label]
    assert len(here) == 1
    running = [pane for pane in copies._windows(tmux, was.session_id or "")]
    assert len(running) <= 1


def test_rlx_brings_a_killed_agent_back_as_before(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    looked: list[Any],
    files: Callable[[], None],
) -> None:
    dead = copies._killed(tmux, project, copies._agent(project, tmp_path))
    files()
    assert dead.ended_at is not None
    look = revive.look_for_killed(now=dead.ended_at + timedelta(seconds=20))
    assert look.back == 1 and not any(looked)
    copies._one_copy(tmux, project, dead)


def test_an_old_window_that_still_stands_is_known_by_its_record(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """Its row says it ended and its process is still going down."""
    was = copies._agent(project, tmp_path)
    with store_session() as store:
        store.end_fleet_agent_if_live(was.id, exit_status=0, ended_by="died")
    assert fleet_service._unlisted_windows() == []


def test_a_start_whose_window_is_open_and_not_yet_recorded_is_not_taken_for_one(
    tmux: FakeTmux,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    files: Callable[[], None],
) -> None:
    """Two hands at once, the second in that very moment: the write lets one through, and the
    other hears that the agent is back."""
    dead = copies._killed(tmux, project, copies._agent(project, tmp_path))
    files()
    real = launch_seal.placed
    came: list[Any] = []

    def placed(agent_id: str, window: launch_seal.WindowPlace) -> str | None:
        if not came:
            came.append(None)
            came[0] = copies._restart(project)
        return real(agent_id, window)

    monkeypatch.setattr(launch_seal, "placed", placed)
    with pytest.raises(fleet_service.AlreadyBack):
        copies._restart(project)
    assert copies._one_copy(tmux, project, dead).id == came[0].started.id


def test_a_window_that_a_start_cut_off_left_is_in_nobodys_way_in_any_other_home(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    """rlx's own quit and restart closes it (``fleet.end_cut_off_starts``), after the start."""
    was = copies._agent(project, tmp_path)
    fleet_service.bulk("pause", projects=[project])
    session = fleet_service.session_name(fleet_service._stored_codename(project.id) or "")
    command = _launched("--resume", was.session_id or "")
    left = tmux.spawn_window(session, name=was.label, cwd=tmp_path, command=command)
    started = copies._restart(project, was.label).started
    assert started.pane_id != left.pane_id and started.session_id == was.session_id


def test_an_agent_started_since_is_looked_for_in_no_other_window(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, looked: list[Any]
) -> None:
    _go_on_from_older_files(project, tmp_path)
    new = _coder(project, label="new")
    copies._restart(project, new.label)
    assert looked == [] and len(copies._live(project)) == 1


TREES = ".aisquare-worktrees"


def _one_these_files_do_not_know(
    tmux: FakeTmux, project: ProjectInfo, label: str, *, tree: str | None = None, of: str = ""
) -> str:
    """An agent's window that was opened from other files; its pane."""
    session = fleet_service.session_name(fleet_service._stored_codename(project.id) or "")
    folder = project.root / TREES / (tree or label)
    folder.mkdir(parents=True, exist_ok=True)
    window = tmux.spawn_window(session + of, name=label, cwd=folder, command=_launched())
    return window.pane_id


@pytest.fixture
def unknown_ones(tmux: FakeTmux, project: ProjectInfo, tmp_path: Path) -> list[str]:
    """Three that these files know nothing of: two by name, one also by the worktree it is in."""
    copies._agent(project, tmp_path, label="first")
    _go_on_from_older_files(project, tmp_path)
    return [
        _one_these_files_do_not_know(tmux, project, "coder-1"),
        _one_these_files_do_not_know(tmux, project, "coder-2", of="-2"),
        _one_these_files_do_not_know(tmux, project, "renamed", tree="coder-3"),
    ]


@pytest.mark.parametrize("worktree", [False, True])
def test_a_new_agent_takes_no_name_of_one_these_files_do_not_know(
    project: ProjectInfo, unknown_ones: list[str], worktree: bool
) -> None:
    new = _coder(project, worktree=worktree)
    assert new.label == "coder-4"
    if worktree:
        assert new.cwd == project.root / TREES / "coder-4"


def test_nor_does_a_fork(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, unknown_ones: list[str]
) -> None:
    source = copies._agent(project, tmp_path, label="source")
    shutil.rmtree(project.root / TREES)  # a fork passes over those folders anyway
    assert fleet_service.hand_off(project, source.label).started.agent.label == "coder-4"


@pytest.mark.parametrize(
    ("name", "why"),
    [
        ("coder-1", "a window with that name runs"),
        ("coder-2", "a window with that name runs"),
        ("coder-3", "an agent runs in the worktree of that name"),
    ],
)
def test_the_name_given_for_a_new_agent_is_refused_with_the_reason(
    tmux: FakeTmux, project: ProjectInfo, unknown_ones: list[str], name: str, why: str
) -> None:
    opened = len(tmux.spawned)
    with pytest.raises(fleet_service.RunsUnlisted, match=why) as refused:
        _coder(project, label=name)
    assert "or give the new agent another name" in str(refused.value)
    assert len(tmux.spawned) == opened and len(copies._live(project)) == 0


def test_no_second_manager_beside_one_these_files_do_not_know(
    tmux: FakeTmux, project: ProjectInfo, unknown_ones: list[str]
) -> None:
    _one_these_files_do_not_know(tmux, project, "manager")
    with pytest.raises(fleet_service.RunsUnlisted) as refused:
        fleet_service.spawn(project, "manager")
    assert "another name" not in str(refused.value), "it has no other"


def test_doctor_names_those_windows(project: ProjectInfo, unknown_ones: list[str]) -> None:
    row = diagnostics._check_running_unlisted()
    assert row is not None and row.status == "warn"
    for name in ("coder-1", "coder-2", "renamed"):
        assert f"{name} on {project.root.name} runs in the window {name} of" in row.detail
    fleet_service.stop(project, "first")
    row = diagnostics._check_running_unlisted()
    assert row is not None and row.fix is not None
    assert "attach" in row.fix and "fleet stop" not in row.fix, "nothing here stops those"
    assert row.ui_fix is not None and "`" not in row.ui_fix


def test_another_project_s_window_and_a_person_s_own_are_in_nobodys_way(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    copies._agent(project, tmp_path, label="first")
    _go_on_from_older_files(project, tmp_path)
    codename = fleet_service._stored_codename(project.id) or ""
    other = tmp_path / "other"
    other.mkdir()
    theirs = orchestrator.team_project(other)
    with store_session() as store:
        store.onboard_project(theirs)
        store.set_codename(theirs.id, f"{codename}-2")
    _one_these_files_do_not_know(tmux, project, "coder-1", of="-2")
    session = fleet_service.session_name(codename)
    tmux.spawn_window(session, name="coder-1", cwd=project.root, command=["zsh"])
    assert _coder(project).label == "coder-1"


def test_a_home_that_never_went_back_asks_tmux_nothing_for_a_new_agent(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copies._agent(project, tmp_path, label="first")
    _one_these_files_do_not_know(tmux, project, "coder-1")
    monkeypatch.setattr(fleet_service, "_unlisted_windows", lambda: pytest.fail("it asked"))
    assert _coder(project).label == "coder-1"


def test_an_agent_whose_record_cannot_be_read_is_listed_all_the_same(
    tmux: FakeTmux, project: ProjectInfo, tmp_path: Path
) -> None:
    was = copies._agent(project, tmp_path)
    shutil.rmtree(launch_seal.seals_dir())
    assert [row.id for row in copies._live(project)] == [was.id]
    assert fleet_service._unlisted_windows() == []
