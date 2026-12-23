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

AS3, from AS2's review: a woken agent with no task kept its seat for good, and a task added for
a role kept its coders in review. The last section.

Driven as ``tests/test_fleet_autostop_done.py`` drives AS1 (the fleet's in-memory ``FakeTmux``,
a process table written by hand, ``autostop``'s clock past the idle window).
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core.orchestrator import team_project
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import autostop, mcp_server
from aisquare.services import fleet as fleet_service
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


# --- 6. AS3: a woken agent with no task, and what is addressed to one -----------------------


def _turn(row: FleetAgent, tmux: FakeTmux) -> None:
    """A prompt took ``row`` into a turn, which read the board and ended, longer ago than the
    idle window."""
    assert row.session_id is not None
    with store_session() as store:
        store.mark_prompted(row.session_id, datetime.now(tz=UTC))
    _at_rest(row, tmux)


def _woken_reviewers(project: ProjectInfo, tmux: FakeTmux, tmp_path: Path) -> list[FleetAgent]:
    """Two reviewers spawned for no task, parked on their results, and woken by one line to
    their role: the rows the wakes started, neither prompted yet but in its session's first
    run, whose prompt is no turn since the wake."""
    reviewers = [_worker(project, tmux), _worker(project, tmux)]
    for reviewer in reviewers:
        assert reviewer.session_id is not None
        with store_session() as store:
            store.mark_prompted(reviewer.session_id, datetime.now(tz=UTC))
        _resumable(reviewer, tmp_path)
        _result(reviewer)
    for reviewer in reviewers:
        _read_up(reviewer)
    assert [item.stopped for item in autostop.reap_finished([project])] == [True, True]
    note = team_service.add_note("fyi: rc moved", to_role="reviewer", project_id=project.id)
    started = [woken.started for woken in autostop.wake_for(note.seq)]
    assert len(started) == 2 and None not in started, "one line fills both seats"
    return [row for row in started if row is not None]


def test_a_woken_agent_with_no_task_frees_its_seat_once_it_has_had_its_turn(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    """It answered with a plain note, or with none: no task of it will ever close and no new
    result is due, so it kept its seat for good. Not before its turn, which is what it was
    woken for; and a later line wakes it again."""
    for row in _woken_reviewers(project, tmux, tmp_path):
        _at_rest(row, tmux)
        assert _verdict(row).blocked == "it has written no result since it was spawned"
        _turn(row, tmux)
        verdict = _verdict(row)
        assert verdict.reason == "it had finished before it was woken, and has had its turn since"
        assert _parked(_park(project, row))

    note = team_service.add_note("and the docs", to_role="reviewer", project_id=project.id)
    assert len([woken for woken in autostop.wake_for(note.seq) if woken.started]) == 2


def _told_more(row: FleetAgent, tmux: FakeTmux) -> None:
    team_service.add_note("look at #12 too", to_role=row.label, project_id=row.project_id)


def _busy(row: FleetAgent, tmux: FakeTmux) -> None:
    _read_up(row, state="working")
    tmux.output_at[row.pane_id] = datetime.now(tz=UTC)


def _claims(row: FleetAgent, tmux: FakeTmux) -> None:
    task, _ = team_service.add_task("verify #12", role="reviewer", cwd=row.cwd)
    team_service.claim_task(task.id, session_ref=row.session_id)


@pytest.mark.parametrize(
    ("setup", "blocked"),
    [
        (_told_more, "a note addressed to it is unread"),
        (_busy, "it reads working"),
        (_claims, "it holds a claim"),
    ],
    ids=["unread", "working", "claim"],
)
def test_a_woken_agent_with_something_left_keeps_its_seat(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    tmp_path: Path,
    setup: Callable[[FleetAgent, FakeTmux], None],
    blocked: str,
) -> None:
    row, _ = _woken_reviewers(project, tmux, tmp_path)
    _turn(row, tmux)
    assert _verdict(row).finished, "the control"
    setup(row, tmux)
    assert (_verdict(row).blocked or "").startswith(blocked), _verdict(row)


def test_a_restart_by_hand_is_no_wake(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    """Someone started it again for something: it is kept until it writes a result, as before."""
    reviewer = _worker(project, tmux)
    _resumable(reviewer, tmp_path)
    _result(reviewer)
    again = fleet_service.restart(project, reviewer.label).started
    _turn(again, tmux)

    assert _verdict(again).blocked == "it has written no result since it was spawned"


@pytest.mark.parametrize("by", ["restart", "restart --all", "switch"])
def test_the_bound_goes_on_to_what_replaces_a_woken_agent(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    by: str,
) -> None:
    """Replaced, as at a limit or by a restart of every agent, its result is from before the wake
    still, and it kept its seat for good again. Not before a turn of its own, as after the wake."""
    if by == "switch":
        fleet_suite._two_slots_with_usage(monkeypatch, work=10, personal=10)
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there (GS1)
    row, _ = _woken_reviewers(project, tmux, tmp_path)
    for slot in ("2", "3"):
        if by == "switch":
            row = fleet_service.switch(project, row.label, to=slot).started
        elif by == "restart":
            row = fleet_service.restart(project, row.label).started
        else:
            before = row
            assert fleet_service.bulk("restart").receipts, "the premise"
            with store_session() as store:
                live = store.fleet_agents(project.id, live_only=True)
            [row] = [agent for agent in live if agent.label == before.label]
            assert row.id != before.id
        _at_rest(row, tmux)
        assert _verdict(row).blocked == "it has written no result since it was spawned"
        _turn(row, tmux)
        assert _verdict(row).finished


def test_a_task_added_for_its_own_label_keeps_and_wakes_it(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    """Named by its label, the task is for it and no other, as one for its role is not."""
    coder, _ = _coder_in_review(project, tmux)
    coder = fleet_service.relabel(project, coder.label, "coder-fu6").agent
    _resumable(coder, tmp_path)
    assert _verdict(coder).finished, "the control"
    team_service.add_task("yours, coder-fu6", role="coder-fu6", cwd=project.root)
    assert (_verdict(coder).blocked or "").startswith("a task_added addressed to it is unread")

    _read_up(coder)
    _park(project, coder)
    team_service.add_task("and this one", role="coder-fu6", cwd=project.root)
    assert [woken.agent.id for woken in autostop.wake_waiting()] == [coder.id]


@pytest.mark.parametrize("label", [None, "coder"], ids=["its-own-label", "labelled-as-its-role"])
def test_a_task_added_for_its_role_neither_keeps_nor_wakes_a_coder_in_review(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path, label: str | None
) -> None:
    """The stop and the wake ask one rule (``autostop._is_to``). A board where the manager adds
    tasks often kept every coder in review at its seat."""
    coder, _ = _coder_in_review(project, tmux)
    if label is not None:
        coder = fleet_service.relabel(project, coder.label, label).agent
    _resumable(coder, tmp_path)
    team_service.add_task("the next one", role="coder", cwd=project.root)

    _park(project, coder)

    assert autostop.wake_waiting() == []
    team_service.add_note("coders: rc moved", to_role="coder", project_id=project.id)
    assert [woken.agent.id for woken in autostop.wake_waiting()] == [coder.id], "the control"


KINDS = ("note", "decision", "question", "result")
"""What ``note --to <role> --kind`` writes, spelled out: a kind dropped from the board's own set
(``team.NOTE_KINDS``) would drop its case here."""


@pytest.mark.parametrize("by", ["its writer", "the watcher's tick"])
@pytest.mark.parametrize("who", ["a coder in review", "a reviewer with no task"])
@pytest.mark.parametrize("kind", KINDS)
def test_a_note_of_any_kind_to_its_role_keeps_it_and_wakes_it(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    tmp_path: Path,
    kind: str,
    who: str,
    by: str,
) -> None:
    """reviewer-fu6 on FU6's first round: the rule the stop and the wake came to share took a
    plain note alone, so an agent was parked with a question to its role unread, and nothing
    woke it for that line."""
    assert set(KINDS) == team_service.NOTE_KINDS
    if who == "a coder in review":
        agent, _ = _coder_in_review(project, tmux)
    else:
        agent = _worker(project, tmux)
        _result(agent)
    _resumable(agent, tmp_path)
    assert _verdict(agent).finished, "the control"

    line = team_service.add_note("rc moved", kind=kind, to_role=agent.role, project_id=project.id)

    assert _verdict(agent).blocked == f"a {kind} addressed to it is unread (#{line.seq})"
    assert [item.stopped for item in autostop.reap_finished([project])] == [False]

    _read_up(agent)
    _park(project, agent)
    line = team_service.add_note("again", kind=kind, to_role=agent.role, project_id=project.id)
    woken = autostop.wake_for(line.seq) if by == "its writer" else autostop.wake_waiting()
    assert [(w.agent.id, w.why, w.refused) for w in woken] == [
        (agent.id, f"a {kind} addressed to it (#{line.seq})", None)
    ]


def test_a_line_to_its_name_with_a_space_after_it_is_its(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    coder, _ = _coder_in_review(project, tmux)
    assert _verdict(coder).finished, "the control"
    team_service.add_note("one more thing", to_role=f" {coder.label}\t ", project_id=project.id)

    assert (_verdict(coder).blocked or "").startswith("a note addressed to it is unread")
