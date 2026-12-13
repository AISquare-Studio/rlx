"""AS2: auto-stop's follow-ups from AS1's review.

- A note woke the parked agents of every project that anything waited for, and named the
  note's writer as each one's spawner (``spawned_by``). It wakes only the agents its own line
  addresses, on its own board, its writer their spawner; the watcher's tick wakes the rest as
  auto-stop (``autostop.wake_for``, ``autostop.wake_waiting``).
- ``task reopen --as <prefix>`` named the prefix as the woken coder's spawner, not the session.
- The MCP server's note and reopen, and Remote's note, woke a parked agent only at the
  watcher's next tick; they wake it at once, as the CLI does.
- A pass ran ``ps -A`` once per candidate; it reads one listing (``autostop.Listing``).
- ``finished`` read the oldest 200 lines past the cursor, and the newest 200 for a result: a
  line to the agent, or its result, behind them was missed.
- A tester woken by a note keeps its seat until it gives its verdict again (NIT 5): pinned.

Driven as ``tests/test_fleet_autostop_done.py`` drives AS1 (the fleet's in-memory ``FakeTmux``,
a process table written by hand, ``autostop``'s clock past the idle window).
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core.orchestrator import team_project
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import autostop, mcp_server
from aisquare.services import team as team_service
from aisquare.services.remote_server import live_writes
from tests import test_fleet_autostop as autostop_suite
from tests import test_fleet_autostop_done as done_suite
from tests import test_fleet_service as fleet_suite
from tests.test_first_prompt_delivery import _box
from tests.test_fleet_service import FakeTmux

tmux = fleet_suite.tmux
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project
later = autostop_suite.later
tree = autostop_suite.tree
nudges = autostop_suite.nudges
_worker = autostop_suite._worker
_result = autostop_suite._result
_verdict = autostop_suite._verdict
_coder_in_review = done_suite._coder_in_review
_resumable = done_suite._resumable
_read_up = done_suite._read_up
_park = done_suite._park
_parked = done_suite._parked
_head = done_suite._head
_row = done_suite._row
_verdict_note = done_suite._verdict_note

pytestmark = pytest.mark.usefixtures("tree", "later")


def _other_project(tmp_path: Path) -> ProjectInfo:
    """A second project on this machine, its own checkout, added as a fleet's project is."""
    root = tmp_path / "other"
    root.mkdir()
    fleet_suite._git("init", "-q", "-b", "main", cwd=root)
    fleet_suite._git("commit", "-q", "--allow-empty", "-m", "init", cwd=root)
    info = team_project(root)
    with store_session() as store:
        store.onboard_project(info)
    return info


def _parked_coder(project: ProjectInfo, tmux: FakeTmux, tmp_path: Path) -> FleetAgent:
    """A coder whose task is in review, resumable, parked by auto-stop's pass."""
    coder, _ = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)
    return coder


def _at_rest(row: FleetAgent, tmux: FakeTmux) -> None:
    """A row a wake started, as :func:`_worker` leaves a spawned one: claude in its pane at an
    empty prompt, quiet past the idle window, its session read up and ``waiting``."""
    tmux.pids[row.pane_id] = autostop_suite.AGENT_PID + 100 + len(tmux.pids)
    tmux.set_command(row.pane_id, "claude")
    tmux.screens[row.pane_id] = _box()
    tmux.output_at[row.pane_id] = datetime.now(tz=UTC) - autostop_suite.LATER
    _read_up(row)


# --- 1. a note wakes only its own project's agents, its writer their spawner ---------------


def test_a_note_wakes_only_the_parked_agents_of_its_own_project(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Project B's parked coder has a note waiting on B's board (one whose wake was refused).
    A note to the coders of project A woke B's coder too, with A's manager as its spawner. It
    wakes A's coder alone, A's manager its spawner; the watcher's pass wakes B's, as
    auto-stop."""
    other = _other_project(tmp_path)
    ours = _parked_coder(project, tmux, tmp_path)
    theirs = _parked_coder(other, tmux, tmp_path)
    team_service.add_note("rebase on rc", to_role=theirs.label, project_id=other.id)
    manager = _worker(project, tmux, role="manager")
    assert manager.session_id is not None
    spawned = len(tmux.spawned)
    monkeypatch.chdir(project.root)

    ran = CliRunner().invoke(
        app, ["note", "rc moved, merge it in", "--to", "coder", "--as", manager.session_id]
    )

    assert ran.exit_code == 0, ran.output
    assert len(tmux.spawned) == spawned + 1, "one agent woken, not one per project"
    woken = _head(project, ours.label)
    assert woken.id != ours.id and not _parked(_row(ours)), "its own project's coder is up"
    assert woken.spawned_by == manager.session_id, "woken by the note's writer"
    assert _parked(_head(other, theirs.label)), "another project's coder sleeps on"
    assert ours.label in ran.stderr and "restarted with its session" in ran.stderr

    [later_woken] = autostop.wake_waiting()

    assert later_woken.agent.id == theirs.id and later_woken.started is not None, later_woken
    assert later_woken.started.spawned_by == autostop.ACTOR, "the tick's wake is auto-stop's"


def test_a_line_on_another_board_is_never_heard(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    """``wake_for`` of a line on project B's board, to the role of project A's parked coder,
    wakes nothing in A."""
    other = _other_project(tmp_path)
    ours = _parked_coder(project, tmux, tmp_path)
    spawned = len(tmux.spawned)

    line = team_service.add_note("coders: merge rc", to_role="coder", project_id=other.id)

    assert autostop.wake_for(line.seq) == []
    assert len(tmux.spawned) == spawned and _parked(_head(project, ours.label))


def test_a_reopen_names_its_writers_session_not_the_prefix_it_was_given(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``task reopen --as <prefix>`` recorded the prefix as the woken coder's spawner."""
    coder, task = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)
    tester = _worker(project, tmux, role="tester", task_id=task.id)
    assert tester.session_id is not None
    prefix = tester.session_id[:8]
    assert prefix != tester.session_id, "a prefix, not the id"
    monkeypatch.chdir(project.root)

    ran = CliRunner().invoke(
        app, ["task", "reopen", task.id, "--reason", "FAIL: the flaky wait", "--as", prefix]
    )

    assert ran.exit_code == 0, ran.output
    woken = _head(project, coder.label)
    assert woken.id != coder.id, ran.stderr
    assert woken.spawned_by == tester.session_id


def test_a_note_through_the_mcp_server_wakes_it_at_once_and_says_so(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NIT 6: an MCP note to a parked agent woke it at the watcher's next tick."""
    coder = _parked_coder(project, tmux, tmp_path)
    spawned = len(tmux.spawned)
    monkeypatch.chdir(project.root)

    receipt = mcp_server.note_add("rebase on rc, please", to_role=coder.label)

    assert len(tmux.spawned) == spawned + 1, "woken by the tool itself"
    first, said = receipt.split("\n")
    assert first.startswith("shared (note) as event seq "), receipt
    assert said.startswith(f"{coder.label} had finished and was stopped; a note addressed to it")
    assert said.endswith(": restarted with its session"), said
    assert not _parked(_row(coder))


def test_a_reopen_through_the_mcp_server_wakes_its_coder_at_once(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coder, task = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)
    spawned = len(tmux.spawned)
    monkeypatch.chdir(project.root)

    receipt = mcp_server.task_update(task.id, "reopen", note="FAIL: the flaky wait")

    assert len(tmux.spawned) == spawned + 1, receipt
    assert receipt.split("\n")[1].startswith(f"{coder.label} had finished and was stopped; its ")
    assert not _parked(_row(coder))


def test_a_note_from_remote_wakes_it_at_once(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    """NIT 6: the phone's note to a parked agent woke it at the watcher's next tick. With no
    ``as``, no session wrote it: the owner's, ``user``."""
    coder = _parked_coder(project, tmux, tmp_path)
    spawned = len(tmux.spawned)

    live_writes().handlers["note"](
        {"text": "rebase first", "project": project.id, "to": coder.label}
    )

    assert len(tmux.spawned) == spawned + 1, "woken by the request itself"
    woken = _head(project, coder.label)
    assert woken.id != coder.id and woken.spawned_by == "user"


def test_a_note_to_no_one_wakes_no_one(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    """A line that addresses nobody wakes nothing at once, even with a note waiting for a
    parked agent on its board: that one is the watcher's tick's."""
    coder = _parked_coder(project, tmux, tmp_path)
    team_service.add_note("rebase on rc", to_role=coder.label, project_id=project.id)
    spawned = len(tmux.spawned)

    line = team_service.add_note("progress: halfway", project_id=project.id)

    assert autostop.wake_for(line.seq) == [] and autostop.wake_for(None) == []
    assert len(tmux.spawned) == spawned and _parked(_head(project, coder.label))


# --- 2. one process listing per pass -------------------------------------------------------


@pytest.mark.parametrize("stale", [False, True], ids=["one-pass", "older-than-its-bound"])
def test_a_pass_reads_the_process_table_once(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    tree: list[tuple[int, int, str]],
    monkeypatch: pytest.MonkeyPatch,
    stale: bool,
) -> None:
    """Three finished reviewers, one ``ps`` for the pass (it ran one per candidate). None
    when no candidate gets as far as the table; a listing older than ``LISTING_FOR`` is read
    again for the candidates after it."""
    reads: list[int] = []
    table = autostop._read_ps
    assert table is not None

    def counted() -> str | None:
        reads.append(1)
        return table()

    monkeypatch.setattr(autostop, "_read_ps", counted)
    steps = itertools.count(0.0, autostop.LISTING_FOR + 1 if stale else 0.0)
    monkeypatch.setattr(autostop, "_clock", lambda: next(steps), raising=False)
    reviewers = [_worker(project, tmux) for _ in range(3)]

    kept = autostop.reap_finished([project])
    assert [item.verdict.blocked for item in kept] == [
        "it has written no result since it was spawned"
    ] * 3
    assert reads == [], "no candidate got as far as the table"

    for reviewer in reviewers:
        _result(reviewer)
    stopped = autostop.reap_finished([project])

    assert [item.stopped for item in stopped] == [True] * 3, stopped
    assert len(reads) == (3 if stale else 1)


def test_a_table_that_cannot_be_read_keeps_every_candidate_of_the_pass(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fail closed, and ``ps`` is not run again for each candidate."""
    reads: list[int] = []

    def unreadable() -> str | None:
        reads.append(1)
        return None

    monkeypatch.setattr(autostop, "_read_ps", unreadable)
    monkeypatch.setattr(autostop, "_clock", lambda: 0.0, raising=False)
    for reviewer in [_worker(project, tmux) for _ in range(2)]:
        _result(reviewer)

    looked = autostop.reap_finished([project])

    assert [item.verdict.blocked for item in looked] == [
        "work of its own may be running: the process table could not be read"
    ] * 2
    assert len(reads) == 1


# --- 4. finished() reads to the end ---------------------------------------------------------


def test_a_line_to_it_behind_two_hundred_others_keeps_it_in_one_pass(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """The oldest 200 lines past its cursor were read: a note to it behind them was missed,
    and it was stopped with it unread."""
    coder, _ = _coder_in_review(project, tmux)
    for n in range(250):
        team_service.add_note(f"progress {n}", project_id=project.id)
    note = team_service.add_note("one more thing", to_role=coder.label, project_id=project.id)

    verdict = _verdict(coder)

    assert verdict.blocked == f"a note addressed to it is unread (#{note.seq})", verdict
    assert [item.stopped for item in autostop.reap_finished([project])] == [False]


def test_a_result_behind_two_hundred_lines_still_hands_a_taskless_worker_off(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """The newest 200 lines of the board were read for its result: one written before them
    was missed, and it was kept."""
    reviewer = _worker(project, tmux)
    _result(reviewer)
    for n in range(250):
        team_service.add_note(f"progress {n}", project_id=project.id)
    _read_up(reviewer)

    assert _verdict(reviewer).reason == "it posted its result"


def test_a_result_from_before_its_row_started_is_not_its_hand_off(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """The newest result its session wrote, read alone, still has to be this row's."""
    reviewer = _worker(project, tmux)
    _result(reviewer)
    with store_session() as store:
        assert reviewer.session_id is not None
        [mine] = store.filtered_events(
            project.id, session_id=reviewer.session_id, kind="result", limit=1
        )
    done_suite._written_before(mine, reviewer)

    assert _verdict(reviewer).blocked == "it has written no result since it was spawned"


# --- 5. NIT 5: a tester woken by a note keeps its seat -------------------------------------


def test_a_tester_woken_by_a_note_keeps_its_seat_until_it_gives_its_verdict_again(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    """Decided (``autostop._handed_off``): its verdict from before the wake is not its hand-off
    any more. What reached it after it (a delta to check, a question about what it found) is
    the work it was woken for, and a stop half-way through a second check would lose it."""
    coder, task = _coder_in_review(project, tmux)
    tester = _worker(project, tmux, role="tester", task_id=task.id)
    for agent in (coder, tester):
        _resumable(agent, tmp_path)
    _verdict_note(tester, task, "TESTER #1: PASS")
    for agent in (coder, tester):
        _read_up(agent)
    looked = {item.verdict.agent.id: item.stopped for item in autostop.reap_finished([project])}
    assert looked == {coder.id: True, tester.id: True}, looked

    note = team_service.add_note(
        "did the Windows view run too?", to_role=tester.label, project_id=project.id
    )
    [woken] = autostop.wake_for(note.seq)
    assert woken.agent.id == tester.id and woken.started is not None, woken
    again = woken.started
    _at_rest(again, tmux)

    assert _verdict(again).blocked == "the task it was spawned for is still open"

    _verdict_note(again, task, "TESTER #1: PASS, the Windows view too")
    _read_up(again)
    assert _verdict(again).reason == f"it posted its verdict on #{task.number}"
