"""AS1: an agent that is done is closed by rlx itself, never while work of its own runs, and
comes back when told.

The owner saw a sidebar of agents "waiting" for hours, each holding memory and a seat: a
coder whose pull request was in review (coders were never auto-stopped), a tester that had
posted its verdict while the coder made a delta (kept while "the task it was spawned for is
still open"), and no check at all of a background ``pytest`` under ``fleet gate`` that a
stop would kill. ``services.autostop`` now stops every worker role once its work is handed
off and nothing of its own runs, and parks it (``fleet.pause_agent``'s ``finished``): its
claims leased, its label, worktree, account and session kept. A ``fleet tell``, a note to it
or its task reopened wakes it with its session resumed (``fleet.wake_parked``); one a person
stopped on purpose stays stopped. The sidebar and ``fleet ls`` show it ``✓ done · wakes when
told``.

Driven as ``tests/test_fleet_autostop.py`` drives auto-stop (its ``_worker``, the fleet's
in-memory ``FakeTmux``, a process table written by hand, the idle window crossed by moving
``autostop``'s clock). Every test here fails on rc/0.10.4 before AS1.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.text import Text
from typer.testing import CliRunner

from aisquare.cli import fleet as fleet_cli
from aisquare.cli.app import app
from aisquare.cli.ui import sidebar
from aisquare.cli.ui.views import agent as agent_view
from aisquare.core import claude_screen, paths, process_table
from aisquare.core.config import WatchSettings, load_config, save_config
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo, TeamEvent, TeamTask
from aisquare.services import autostop, delivery, fleet_top
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services import watch as watch_service
from tests import test_fleet_autostop as autostop_suite
from tests import test_fleet_service as fleet_suite
from tests.captain_screens import MARK, REAL_RULE, REAL_TOP_RULE
from tests.test_first_prompt_delivery import _box, _first_file
from tests.test_fleet_auto_admission import _no_needs
from tests.test_fleet_service import FakeTmux, _command, _flag, _hooked

tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project
later = autostop_suite.later
tree = autostop_suite.tree
nudges = autostop_suite.nudges
_worker = autostop_suite._worker
_result = autostop_suite._result
_verdict = autostop_suite._verdict
_live = autostop_suite._live

pytestmark = pytest.mark.usefixtures("tree", "later")

TOLD = "PR #1 failed its tests: fix the flaky wait in test_gate, then send it back"


# --- helpers ---------------------------------------------------------------------------------


def _read_up(agent: FleetAgent, *, state: str = "waiting") -> None:
    """The agent read the board up to now and sits ``state``."""
    assert agent.session_id is not None
    with store_session() as store:
        store.touch_session(
            agent.session_id, state=state, cursor=store.latest_seq(agent.project_id)
        )


def _resumable(agent: FleetAgent, tmp_path: Path) -> Path:
    """Its transcript on disk, named on its board row and in its launch record: a restart
    resumes it (``--resume``)."""
    transcript = tmp_path / f"{agent.session_id}.jsonl"
    if not transcript.exists():  # what is in it stays: it is the talk it goes on in
        transcript.write_text('{"type":"user"}\n', encoding="utf-8")
    assert agent.session_id is not None
    with store_session() as store:
        store.set_transcript_path(agent.session_id, str(transcript))
    _hooked(agent, transcript)
    return transcript


def _coder_in_review(project: ProjectInfo, tmux: FakeTmux) -> tuple[FleetAgent, TeamTask]:
    """A coder spawned for a task, which it claimed and sent to review (``task review``), and
    which has read the board since: idle at its empty prompt."""
    task, _ = team_service.add_task("wire the auth flow", role="coder", cwd=project.root)
    coder = _worker(project, tmux, role="coder", task_id=task.id)
    team_service.claim_task(task.id, session_ref=coder.session_id)
    team_service.review_task(task.id, note="PR #1 is up", session_ref=coder.session_id)
    _read_up(coder)
    return coder, task


def _task(task: TeamTask) -> TeamTask:
    with store_session() as store:
        found = store.get_task(task.id)
    assert found is not None
    return found


def _row(agent: FleetAgent) -> FleetAgent:
    with store_session() as store:
        row = store.get_fleet_agent(agent.id)
    assert row is not None
    return row


def _head(project: ProjectInfo, label: str) -> FleetAgent:
    with store_session() as store:
        row = store.fleet_agent_by_label(project.id, label, live_only=False)
    assert row is not None
    return row


def _park(project: ProjectInfo, agent: FleetAgent) -> FleetAgent:
    """Auto-stop's pass (``fleet reap --finished``), which must stop ``agent``; its row."""
    looked = {item.verdict.agent.id: item for item in autostop.reap_finished([project])}
    assert looked[agent.id].stopped, looked[agent.id].verdict
    return _row(agent)


def _parked(row: FleetAgent) -> bool:
    with store_session() as store:
        return fleet_service.auto_parked(store, row) is not None


def _written_before(event: TeamEvent, agent: FleetAgent) -> None:
    """``event`` written before ``agent``'s row started, as a verdict its session wrote under
    an earlier row is: changed in the store itself, as nothing rewrites a line's time."""
    when = agent.created_at - timedelta(seconds=5)
    connection = sqlite3.connect(str(paths.db_path()))
    try:
        connection.execute(
            "UPDATE team_event SET created_at = ? WHERE id = ?", (when.isoformat(), event.id)
        )
        connection.commit()
    finally:
        connection.close()


def _with_footer(footer: str) -> list[str]:
    """Claude Code's idle screen with ``footer`` as its mode line."""
    return [*_box()[:-1], footer]


# --- who, and when ---------------------------------------------------------------------------


def test_a_coder_whose_task_is_in_review_is_stopped_and_its_claim_is_parked(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, nudges: list[str]
) -> None:
    coder, task = _coder_in_review(project, tmux)
    assert _verdict(coder).reason == f"its task #{task.number} is in review, handed off by it"
    nudges.clear()

    row = _park(project, coder)

    assert row.ended_at is not None and row.paused_at is not None and _parked(row)
    held = _task(task)
    assert (held.status, held.claimed_by) == ("review", coder.session_id), "its claim is kept"
    with store_session() as store:
        [exited] = [
            e for e in store.recent_events(project.id, limit=20) if e.kind == "agent_exited"
        ]
        released = [e for e in store.recent_events(project.id, limit=20) if "released" in e.kind]
    assert exited.actor == autostop.ACTOR and exited.meta is not None
    assert exited.meta["parked"] is True and exited.meta["released"] == 0
    assert "wakes when told" in exited.text and released == [] and nudges == []


@pytest.mark.parametrize(
    ("running", "kept"),
    [
        ("screen", "its screen shows 1 shell running"),
        ("pytest", "Python (pid 41101) and 1 more runs in its pane"),
        ("gate", "aisquare (pid 41101) and 2 more runs in its pane"),
    ],
)
def test_a_coder_with_work_of_its_own_running_is_kept(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    tree: list[tuple[int, int, str]],
    running: str,
    kept: str,
) -> None:
    """Claude Code's footer counting a background shell, or a ``pytest`` (straight, or under
    ``fleet gate``) in a shell under the agent: a stop would kill it."""
    coder, _ = _coder_in_review(project, tmux)
    pid = fleet_suite_pid(tmux, coder)
    if running == "screen":
        tmux.screens[coder.pane_id] = _with_footer(
            "  ⏵⏵ auto mode on (shift+tab to cycle) · 1 shell · ↓ to manage"
        )
    elif running == "pytest":
        tree += [(pid + 100, pid, "/bin/zsh"), (pid + 101, pid + 100, "Python")]
    else:
        tree += [
            (pid + 100, pid, "/bin/zsh"),
            (pid + 101, pid + 100, "aisquare"),
            (pid + 102, pid + 101, "/bin/zsh"),
        ]

    verdict = _verdict(coder)

    assert not verdict.finished
    assert verdict.blocked == f"work of its own may be running: {kept}", verdict.blocked
    assert _live(coder)


def fleet_suite_pid(tmux: FakeTmux, agent: FleetAgent) -> int:
    pid = tmux.pids[agent.pane_id]
    assert pid == autostop_suite.AGENT_PID, "the pids the parametrized reasons name"
    return pid


@pytest.mark.parametrize(
    "child", ["node", "/opt/homebrew/bin/uvx", "/usr/bin/caffeinate", "/opt/homebrew/bin/npm"]
)
def test_its_mcp_servers_and_helpers_are_not_work(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    tree: list[tuple[int, int, str]],
    child: str,
) -> None:
    """The agent's own children that are no shell (its MCP servers, with whatever they start,
    an ``npm exec`` with its ``sh -c``; Claude Code's ``caffeinate``) keep nothing."""
    coder, _ = _coder_in_review(project, tmux)
    pid = tmux.pids[coder.pane_id]
    tree += [(pid + 1, pid, child), (pid + 2, pid + 1, "sh"), (pid + 3, pid + 2, "node")]

    assert _verdict(coder).finished, _verdict(coder).blocked


def test_a_reviewer_with_a_background_shell_is_kept(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """The new clause holds for every role: a reviewer whose result is in, and a monitor left
    running on its footer."""
    reviewer = _worker(project, tmux)
    _result(reviewer)
    assert _verdict(reviewer).finished, "the control"
    tmux.screens[reviewer.pane_id] = _with_footer("  ? for shortcuts · 2 monitors")

    assert _verdict(reviewer).blocked == (
        "work of its own may be running: its screen shows 2 monitors running"
    )


def _verdict_note(tester: FleetAgent, task: TeamTask, words: str) -> None:
    team_service.add_note(words, kind="result", task_ref=task.id, session_ref=tester.session_id)


@pytest.mark.parametrize("verdict", ["PASS", "FAIL"])
def test_a_tester_whose_newest_post_is_its_verdict_is_stopped(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, verdict: str
) -> None:
    """A tester spawned for a task in review, which the coder holds: its PASS, or its FAIL and
    the reopen that sends the task back, is its hand-off, while the task is still open."""
    _, task = _coder_in_review(project, tmux)
    tester = _worker(project, tmux, role="tester", task_id=task.id)
    assert _verdict(tester).blocked == "the task it was spawned for is still open"

    _verdict_note(tester, task, f"TESTER #1: {verdict}")
    if verdict == "FAIL":
        team_service.reopen_task(task.id, reason="flaky wait", session_ref=tester.session_id)
    _read_up(tester)

    assert _verdict(tester).reason == f"it posted its verdict on #{task.number}"
    assert _park(project, tester).paused_at is not None


@pytest.mark.parametrize("post", ["note", "before"])
def test_a_tester_whose_newest_post_is_no_verdict_of_this_row_is_kept(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, post: str
) -> None:
    """A plain note on its task is no verdict, and nor is one its session wrote before this
    row started (a woken tester's old PASS): the task it was spawned for is still open."""
    _, task = _coder_in_review(project, tmux)
    tester = _worker(project, tmux, role="tester", task_id=task.id)
    kind = "note" if post == "note" else "result"
    words = "looking at the gate log" if post == "note" else "TESTER #1: PASS"
    line = team_service.add_note(words, kind=kind, task_ref=task.id, session_ref=tester.session_id)
    if post == "before":
        _written_before(line, tester)
    _read_up(tester)

    assert _verdict(tester).blocked == "the task it was spawned for is still open"


def test_a_coder_holding_its_task_in_review_is_done_whatever_is_queued(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Spawned for no task, it claimed one and sent it to review: that is its hand-off, and
    a task queued for its role is the manager's to hand out, not a reason to keep it."""
    task, _ = team_service.add_task("wire the auth flow", role="coder", cwd=project.root)
    coder = _worker(project, tmux, role="coder")
    team_service.claim_task(task.id, session_ref=coder.session_id)
    team_service.review_task(task.id, note="PR #1 is up", session_ref=coder.session_id)
    team_service.add_task("and the settings page", role="coder", cwd=project.root)
    _read_up(coder)

    verdict = _verdict(coder)
    assert verdict.reason == f"its task #{_task(task).number} is in review, handed off by it"


def test_a_note_addressed_to_a_tester_after_its_verdict_keeps_it(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    _coder, task = _coder_in_review(project, tmux)
    tester = _worker(project, tmux, role="tester", task_id=task.id)
    _verdict_note(tester, task, "TESTER #1: PASS")
    _read_up(tester)
    assert _verdict(tester).finished, "the control"

    team_service.add_note("also run the Windows leg", to_role=tester.label, cwd=project.root)

    blocked = _verdict(tester).blocked
    assert blocked is not None and blocked.startswith("a note addressed to it is unread"), blocked


def test_a_claim_on_work_not_handed_off_keeps_a_coder(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    coder, _ = _coder_in_review(project, tmux)
    other, _ = team_service.add_task("and the logout", role="coder", cwd=project.root)
    team_service.claim_task(other.id, session_ref=coder.session_id)

    assert _verdict(coder).blocked == f"it holds a claim on #{other.number} (doing)"


def test_a_draft_in_the_box_keeps_a_coder_in_review(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    coder, _ = _coder_in_review(project, tmux)
    tmux.screens[coder.pane_id] = _box("one more thing about the retry")

    assert _verdict(coder).blocked == "a draft is in its input box"


@pytest.mark.parametrize("unread", ["ps", "pid", "footer"])
def test_what_cannot_be_read_keeps_it(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
    unread: str,
) -> None:
    """Fail closed: no process table, no pane pid, or a screen whose footer cannot be read."""
    coder, _ = _coder_in_review(project, tmux)
    assert _verdict(coder).finished, "the control"
    if unread == "ps":
        monkeypatch.setattr(autostop, "_read_ps", lambda: None)
        expected = "the process table could not be read"
    elif unread == "pid":
        del tmux.pids[coder.pane_id]
        expected = "its pane's process could not be found"
    else:
        expected = "its footer could not be read (no input box drawn)"

    if unread == "footer":
        why = autostop.running_refusal(coder, ["✻ Cooked for 2s · done", "a dialog"])
    else:
        verdict = _verdict(coder)
        assert not verdict.finished
        why = verdict.blocked
    assert why == f"work of its own may be running: {expected}"
    assert autostop.running_refusal(coder, None) == (
        "work of its own may be running: its screen could not be read"
    )


# --- woken when told -------------------------------------------------------------------------


def test_a_tell_wakes_a_done_agent_with_its_session_and_delivers_the_text_once(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    coder, task = _coder_in_review(project, tmux)
    transcript = _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)
    spawned = len(tmux.spawned)

    told = fleet_service.tell(project, coder.label, TOLD)

    assert (
        told.how
        == f"{coder.label} had finished and was stopped; restarted with its session and told"
    )
    assert told.typed == "yes"
    assert len(tmux.spawned) == spawned + 1
    command = _command(tmux)
    assert _flag(command, "--resume") == str(transcript)
    assert _first_file(command).read_text(encoding="utf-8") == TOLD, "its first message"
    assert not any(TOLD in text for _pane, _kind, text in tmux.typed), "and only that once"
    assert fleet_suite._events(project, "note") == [], "nothing filed beside it"
    woken = _head(project, coder.label)
    assert woken.id != coder.id and woken.ended_at is None
    assert woken.session_id == coder.session_id and woken.cwd == coder.cwd
    assert _task(task).claimed_by == coder.session_id, "its claim is its own still"
    assert not _parked(_row(coder))


def test_a_refused_wake_keeps_the_message_and_says_why(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    coder, _ = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)
    _worker(project, tmux)  # a reviewer at work, no result: nothing to make room with
    config = load_config()
    config.fleet.max_agents_total = 1
    config.fleet.min_free_mb = 0
    save_config(config)
    spawned = len(tmux.spawned)

    told = fleet_service.tell(project, coder.label, TOLD)

    assert told.typed == "no"
    assert told.how.startswith(
        f"{coder.label} had finished and was stopped; restarting it was refused ("
    ), told.how
    assert "max_agents_total" in told.how and "board note" in told.how, told.how
    assert len(tmux.spawned) == spawned, "nothing started"
    with store_session() as store:
        notes = [e for e in store.recent_events(project.id, limit=20) if e.kind == "note"]
    assert [(n.text, n.to_role) for n in notes] == [(TOLD, coder.label)], "kept on the board"
    assert _parked(_head(project, coder.label)), "still done, and woken by the next tick"


def test_a_stopped_agent_is_not_woken_by_a_tell(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    """A stop on purpose stands, a manager's too: the park ends as a stop ends any agent (its
    review claim stays the coder's, as after any stop), and a tell refuses as it refuses any
    stopped agent."""
    coder, task = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)
    manager = _worker(project, tmux, role="manager")
    spawned = len(tmux.spawned)

    fleet_service.stop(project, coder.label, actor=manager.session_id)

    assert not _parked(_row(coder)) and _row(coder).paused_at is None
    assert (_task(task).status, _task(task).claimed_by) == ("review", coder.session_id)
    with pytest.raises(fleet_service.NoSuchAgent):
        fleet_service.tell(project, coder.label, TOLD)
    assert len(tmux.spawned) == spawned


def test_a_pause_the_owner_asked_for_is_not_woken_by_a_tell(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    coder, _ = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    assert _verdict(coder).finished, "the control: it would be auto-stopped"
    fleet_service.pause_agent(project, coder.label, agent_id=coder.id)
    spawned = len(tmux.spawned)

    with pytest.raises(fleet_service.NoSuchAgent):
        fleet_service.tell(project, coder.label, TOLD)
    assert autostop.wake_waiting() == [] and len(tmux.spawned) == spawned


def test_a_note_or_a_reopen_wakes_it_on_the_watchers_tick(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    coder, task = _coder_in_review(project, tmux)
    transcript = _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)
    assert autostop.wake_waiting() == [], "nothing addressed to it yet"

    team_service.reopen_task(task.id, reason="FAIL: the flaky wait")
    [woken] = autostop.wake_waiting()

    assert woken.agent.id == coder.id and woken.refused is None, woken
    assert woken.why.startswith("its task was reopened"), woken.why
    assert _flag(_command(tmux), "--resume") == str(transcript)
    first = _first_file(_command(tmux)).read_text(encoding="utf-8")
    assert first == fleet_service.wake_prompt(coder)
    assert autostop.wake_waiting() == [], "once"


def test_a_reopen_wakes_the_coder_that_held_the_task_and_not_its_tester(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    """A tester spawned for the task, parked after its PASS, is not the one a later FAIL's
    reopen is for: the coder is."""
    coder, task = _coder_in_review(project, tmux)
    tester = _worker(project, tmux, role="tester", task_id=task.id)
    for agent in (coder, tester):
        _resumable(agent, tmp_path)
    _verdict_note(tester, task, "TESTER #1: PASS")
    for agent in (coder, tester):
        _read_up(agent)
    looked = {item.verdict.agent.id: item.stopped for item in autostop.reap_finished([project])}
    assert looked == {coder.id: True, tester.id: True}, looked

    team_service.reopen_task(task.id, reason="REVIEW: FAIL, the retry loops forever")
    woken = autostop.wake_waiting()

    assert [w.agent.label for w in woken] == [coder.label], woken
    assert _parked(_head(project, tester.label)), "the tester sleeps on"


def test_a_note_to_its_label_wakes_it(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    coder, _ = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)

    team_service.add_task("and the settings page", role="coder", cwd=project.root)
    assert autostop.wake_waiting() == [], "a task added for its role is no word to it"
    team_service.add_note("rebase on rc, please", to_role=coder.label, cwd=project.root)
    [woken] = autostop.wake_waiting()

    assert woken.started is not None and woken.started.label == coder.label
    assert woken.why.startswith("a note addressed to it")
    assert autostop.woken_said(woken).endswith(": restarted with its session")


def test_a_note_to_its_role_wakes_it(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    coder, _ = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)

    team_service.add_note("coders: rc moved, merge it in", to_role="coder", cwd=project.root)

    assert [w.agent.label for w in autostop.wake_waiting()] == [coder.label]


def test_a_paused_fleet_holds_the_wake_and_keeps_the_message(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    """The owner's ``fleet pause`` holds every wake in its project: a tell files its text
    and says so, a note waits, and once the fleet resumes the watcher's pass wakes it."""
    coder, _ = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)
    paused = fleet_service.bulk("pause", projects=[project])
    assert paused.ok and [p.id for p in paused.signals] == [project.id], paused.summary()
    spawned = len(tmux.spawned)

    told = fleet_service.tell(project, coder.label, TOLD)

    assert told.typed == "no" and fleet_service.FLEET_PAUSED_WAIT in told.how, told.how
    assert "board note" in told.how and len(tmux.spawned) == spawned
    assert autostop.wake_waiting() == [], "nothing restarted while the fleet is paused"
    resumed = fleet_service.bulk("resume", projects=[project])
    assert [p.id for p in resumed.signals] == [project.id], resumed.summary()
    [woken] = autostop.wake_waiting()
    assert woken.agent.id == coder.id and woken.started is not None, woken


def test_the_owners_fleet_pause_holds_a_restart_an_agent_asks_for(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    """``fleet restart <label>`` from an agent's session is a wake too (review of #916, blocker
    2): held while the owner's ``fleet pause`` holds the project. The owner's own restart is
    their word over their pause, and goes."""
    coder, _ = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)
    manager = _worker(project, tmux, role="manager")
    paused = fleet_service.bulk("pause", projects=[project])
    assert [p.id for p in paused.signals] == [project.id], paused.summary()
    spawned = len(tmux.spawned)

    with pytest.raises(fleet_service.FleetError, match=re.escape(fleet_service.FLEET_PAUSED_WAIT)):
        fleet_service.restart(project, coder.label, spawned_by=manager.session_id or "")

    assert len(tmux.spawned) == spawned and _parked(_head(project, coder.label))
    receipt = fleet_service.restart(project, coder.label)
    assert receipt.started.label == coder.label and len(tmux.spawned) == spawned + 1


def test_the_owners_resume_brings_back_one_whose_task_closed(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    """Nothing wakes a done agent whose task has closed by itself, and no agent's restart
    does; the owner's own Resume (the agent view's, ``fleet.restart`` as the owner) does
    (manager, review of #916, nit 2)."""
    coder, task = _coder_in_review(project, tmux)
    transcript = _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)
    manager = _worker(project, tmux, role="manager")
    with store_session() as store:
        store.set_task_status(task.id, "done")
    spawned = len(tmux.spawned)

    with pytest.raises(fleet_service.FleetError, match=f"its task #{task.number} is done"):
        fleet_service.restart(project, coder.label, spawned_by=manager.session_id or "")
    assert autostop.wake_waiting() == [] and len(tmux.spawned) == spawned

    receipt = fleet_service.restart(project, coder.label, agent_id=coder.id)

    assert receipt.resumed and _flag(_command(tmux), "--resume") == str(transcript)
    assert receipt.started.label == coder.label and not _parked(_row(coder))
    assert receipt.started.task_id is None, "back with its session, its closed task no assignment"


def test_a_wake_is_found_however_many_lines_land_after_the_park(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A parked agent's cursor never moves, so the board past it only grows (review of #916,
    blocker 1): 520 lines to no one, then lines for it that wake nothing (a task added for its
    role) across several pages, and the note to its label behind them all still wakes it."""
    coder, _ = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)
    monkeypatch.setattr(autostop, "_WAKE_PAGE", 2, raising=False)  # one page at a time
    for n in range(520):
        team_service.add_note(f"progress {n}", project_id=project.id)
    for n in range(5):
        team_service.add_task(f"pool work {n}", role="coder", cwd=project.root)
    assert autostop.wake_waiting() == [], "nothing for it yet"

    note = team_service.add_note("rebase on rc", to_role=coder.label, project_id=project.id)
    [woken] = autostop.wake_waiting()

    assert woken.agent.id == coder.id and woken.started is not None, woken
    assert woken.why == f"a note addressed to it (#{note.seq})"


@pytest.mark.parametrize("ends", ["maybe", "unsent", "error"])
def test_a_wake_whose_message_may_not_have_arrived_files_it_too(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ends: str,
) -> None:
    """The told text is never lost (review of #916, nit 1): a wake whose first message may not
    have arrived, or waits unsent, files it as a note to the agent as a plain tell does, and so
    does a wake that failed with any error, not only a refusal (a store locked past its busy
    timeout)."""
    coder, _ = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)

    def wake(*_args: object, **_kwargs: object) -> object:
        if ends == "error":
            raise sqlite3.OperationalError("database is locked")
        return SimpleNamespace(resumed=True, prompt_typed=ends, started=_row(coder))

    monkeypatch.setattr(fleet_service, "wake_parked", wake)

    told = fleet_service.tell(project, coder.label, TOLD)

    said = {
        "maybe": "restarted, but tmux did not answer as the message was typed",
        "unsent": "restarted, and the message waits at its prompt, unsent",
        "error": "restarting it was refused (database is locked)",
    }
    assert told.typed == ("no" if ends == "error" else ends), told
    assert told.how.startswith(f"{coder.label} had finished and was stopped; {said[ends]}")
    assert "board note" in told.how, told.how
    with store_session() as store:
        notes = [e for e in store.recent_events(project.id, limit=20) if e.kind == "note"]
    assert [(n.text, n.to_role) for n in notes] == [(TOLD, coder.label)]


def test_a_fleet_pause_that_cannot_be_read_holds_the_wake(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail closed: a fleet pause signal that cannot be read holds every wake as a pause
    does, and the tell's text is filed."""
    coder, _ = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)
    team_service.add_note("rebase on rc", to_role=coder.label, project_id=project.id)

    def unreadable(*_args: object, **_kwargs: object) -> bool:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(team_service, "fleet_paused", unreadable)
    spawned = len(tmux.spawned)

    with store_session() as store:
        assert fleet_service.wake_held(store, coder) == fleet_service.FLEET_PAUSED_WAIT
    assert autostop.wake_waiting() == []
    told = fleet_service.tell(project, coder.label, TOLD)
    assert told.typed == "no" and fleet_service.FLEET_PAUSED_WAIT in told.how, told.how
    assert len(tmux.spawned) == spawned and _parked(_head(project, coder.label))


def test_the_watchers_tick_wakes_it_and_wakes_nothing_with_auto_stop_off(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    """The watcher's own tick, not ``wake_waiting`` called by hand: with ``[watch] auto_stop``
    off it wakes nothing (said in ``WatchSettings``), and on it wakes the agent a note waits
    for."""
    coder, _ = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)
    team_service.add_note("rebase on rc", to_role=coder.label, project_id=project.id)
    spawned = len(tmux.spawned)

    def watcher(auto_stop: bool) -> watch_service.Watcher:
        settings = WatchSettings(auto_stop=auto_stop)
        return watch_service.Watcher(settings, needs_sources=_no_needs, stale=False, tidy=False)

    off = watcher(False).tick()
    assert off.woken == [] and len(tmux.spawned) == spawned and _parked(_head(project, coder.label))

    on = watcher(True).tick()

    assert len(on.woken) == 1 and on.woken[0].startswith(coder.label), on.woken
    assert len(tmux.spawned) == spawned + 1 and not _parked(_row(coder))


@pytest.mark.parametrize("command", ["note", "reopen"])
def test_the_note_and_reopen_commands_wake_it_at_once(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    """``aisquare note --to <label>`` and ``aisquare task reopen`` wake the agent themselves,
    before any watcher's tick, and say so on stderr."""
    coder, task = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)
    spawned = len(tmux.spawned)
    monkeypatch.chdir(project.root)
    argv = (
        ["note", "rebase on rc, please", "--to", coder.label]
        if command == "note"
        else ["task", "reopen", task.id, "--reason", "FAIL: the flaky wait"]
    )

    ran = CliRunner().invoke(app, argv)

    assert ran.exit_code == 0, ran.output
    assert len(tmux.spawned) == spawned + 1, "woken by the command itself"
    assert not _parked(_row(coder)) and _head(project, coder.label).id != coder.id
    assert f"{coder.label}" in ran.stderr and "restarted with its session" in ran.stderr


def test_a_park_mark_a_crash_left_is_dropped_by_the_owners_pause(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    """An auto-stop that died between its mark and its stop left the mark on a live row
    (tester-b's E2). The owner's later pause is theirs: not done, and a tell refuses it."""
    coder, _ = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    with store_session() as store:
        park = {"at": datetime.now(tz=UTC).isoformat(), "reason": "x", "tasks": []}
        store.set_meta(fleet_service.auto_parked_key(coder.id), json.dumps(park))
    assert _row(coder).ended_at is None, "the stop never ran"

    fleet_service.pause_agent(project, coder.label, agent_id=coder.id)

    assert not _parked(_row(coder)) and _row(coder).paused_at is not None
    [status] = [s for s in fleet_service.list_agents(project) if s.agent.label == coder.label]
    assert not status.done, status
    spawned = len(tmux.spawned)
    with pytest.raises(fleet_service.NoSuchAgent):
        fleet_service.tell(project, coder.label, TOLD)
    assert len(tmux.spawned) == spawned


def test_one_whose_task_closed_is_never_woken(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    coder, task = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)
    with store_session() as store:
        store.set_task_status(task.id, "done")
    team_service.add_note("thanks", to_role=coder.label, cwd=project.root)
    spawned = len(tmux.spawned)

    assert autostop.wake_waiting() == []
    with pytest.raises(fleet_service.NoSuchAgent, match=f"its task #{task.number} is done"):
        fleet_service.tell(project, coder.label, TOLD)
    assert len(tmux.spawned) == spawned
    [status] = [s for s in fleet_service.list_agents(project) if s.agent.label == coder.label]
    assert status.done and status.done_closed
    assert status.detail == f"done · #{task.number} closed"
    assert agent_view.pane_words(status) == agent_view.DONE_CLOSED_WORDS


def test_fleet_resume_and_a_reap_by_itself_leave_a_done_agent_and_fleet_reap_removes_it(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, tmp_path: Path
) -> None:
    """Only the person's ``fleet reap`` ends a park: a reap that runs by itself (the captain's
    recovery of its own row reaps its home, review of #916, nit 3) leaves it wakeable."""
    coder, task = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    _read_up(coder)
    _park(project, coder)

    report = fleet_service.bulk("resume", projects=[project])
    [left] = [r for r in report.receipts if r.agent.id == coder.id]
    assert (left.outcome, left.why) == ("skipped", fleet_service.DONE_LEFT)
    assert report.kept == (), "no pause of the owner's is left behind"
    by_itself = fleet_service.reap(project)
    assert by_itself.release_failures == [] and by_itself.claims_released == []
    assert _parked(_row(coder)) and _row(coder).paused_at is not None, "still done"
    assert (_task(task).status, _task(task).claimed_by) == ("review", coder.session_id)

    reaped = CliRunner().invoke(app, ["fleet", "reap", "--project", project.id])

    assert reaped.exit_code == 0, reaped.output
    assert _row(coder).ended_by == "stopped"
    assert not _parked(_row(coder)) and _row(coder).paused_at is None, "a stopped row now"
    assert [s.agent.label for s in fleet_service.list_agents(project)] == [], "gone"


# --- shown as done ---------------------------------------------------------------------------


def test_the_sidebar_and_fleet_ls_show_the_done_row(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    coder, task = _coder_in_review(project, tmux)
    _park(project, coder)
    waits = f"#{task.number} in review"

    [status] = [s for s in fleet_service.list_agents(project) if s.agent.label == coder.label]
    assert status.state == "paused" and status.done and status.detail == f"done · {waits}"

    row: Text = sidebar.agent_row_text(status)
    assert row.plain.endswith(f"✓ done · {waits}"), row.plain
    narrow = sidebar.agent_row_text(status, width=24)
    assert narrow.plain.rstrip().endswith("✓ done"), "the words give way, the label stays"
    assert coder.label in narrow.plain
    line = fleet_cli._agent_line(status)
    assert "✓ done" in line and waits in line and "paused" not in line, line
    header = agent_view.info_line(status).plain
    assert "✓ done" in header and "paused" not in header, header
    assert agent_view.pane_words(status) == agent_view.DONE_WORDS
    assert "wakes it with its session" in agent_view.DONE_WORDS
    assert sidebar.DONE_TIP.startswith("done · wakes when told")
    listed = fleet_cli.agents_json(project, [status])["agents"]
    assert isinstance(listed, list) and "done" not in listed[0], "a display flag, not data"


# --- the readers -----------------------------------------------------------------------------


def test_claude_codes_footer_counts_its_background_work_and_nothing_above_it() -> None:
    def footer(text: str) -> list[str]:
        return ["● Ran 1 shell command", REAL_TOP_RULE, f"\x1b[39m{MARK}\xa0", REAL_RULE, text]

    assert claude_screen.background_tasks(footer("  ? for shortcuts")) == []
    assert claude_screen.background_tasks(
        footer("  ⏵⏵ auto mode on · 2 shells · 1 background agent · ↓ to manage")
    ) == ["2 shells", "1 background agent"]
    assert claude_screen.background_tasks(footer("  1 MCP task · 1 cloud dynamic workflow")) == [
        "1 MCP task",
        "1 cloud dynamic workflow",
    ]
    assert claude_screen.background_tasks(["● Ran 1 shell command", "no box"]) is None


def test_own_work_is_the_shells_under_the_agent_and_what_they_run() -> None:
    table = process_table.parse(
        "  500     1 12.5 512000 1:02:03 Ss+ claude\n"
        "  501   500  1.0  80000   05:09 S   /opt/homebrew/bin/node\n"
        "  505   501  0.0   2000   05:09 S   sh\n"
        "  502   500  0.0   4000   04:00 S   /bin/zsh\n"
        "  503   502 85.0 300000   00:40 R   /Library/Frameworks/Python Framework/Python\n"
        "  504   500  0.0   1000   01:00 S   caffeinate\n"
        "  700     1  1.0  80000   05:09 S   node\n"
        "  701   700  1.0  80000   05:00 S   codex\n"
        "  702   701  0.0   4000   00:10 Ss  -zsh\n"
    )

    work = table.own_work(500)
    assert work is not None and [proc.pid for proc in work] == [502, 503]
    assert work[1].name == "Python", "a command with a space in its path"
    assert table.own_work(700) == [], "a node wrapper's native child is no shell"
    codex = table.own_work(700, agent_names={"codex"})
    assert codex is not None and [proc.pid for proc in codex] == [702]
    assert table.own_work(999) is None
    blind = process_table.parse("  500 1 0.0 100 00:10 S claude\n  501 500 0.0 100 00:10 S\n")
    assert blind.own_work(500) is None, "a child read with no name cannot be told apart"


def test_the_one_predicate_power_saver_shares(tmux: FakeTmux, project: ProjectInfo) -> None:
    """``fleet_top.own_work_running``: the screen first, then the tree, failing closed."""
    agent = FleetAgent(
        id="row-1",
        project_id=project.id,
        label="coder-1",
        role="coder",
        pane_id="%1",
        cwd=project.root,
        created_at=datetime.now(tz=UTC),
    )
    quiet = _box()
    table = process_table.parse("  500 1 0.0 100 00:10 S claude\n")
    assert fleet_top.own_work_running(agent, root=500, table=table, lines=quiet) is None
    assert fleet_top.own_work_running(agent, root=500, table=None, lines=quiet) == (
        "the process table could not be read"
    )
    codex = agent.model_copy(update={"agent": "codex", "binary": "codex"})
    assert fleet_top.own_work_running(codex, root=500, table=table, lines=None) is None, (
        "another agent's screen is not read here"
    )
    blind = process_table.parse("  500 1 0.0 100 00:10 S claude\n  501 500 0.0 100 00:10 S\n")
    apart = "its pane's processes could not be told apart"
    assert fleet_top.own_work_running(agent, root=500, table=blind, lines=quiet) == apart
    assert fleet_top.own_work_running(agent, root=777, table=table, lines=quiet) == apart, (
        "a root the read does not hold"
    )
    assert fleet_top.own_work_running(agent, root=None, table=table, lines=quiet) == (
        "its pane's process could not be found"
    )
    assert delivery  # the module the first message goes through, imported for its flag


# --- two that stop it at once ------------------------------------------------------------------


@pytest.mark.parametrize("second", ["its task is in review", None], ids=["auto-stop", "a pause"])
@pytest.mark.parametrize("when", ["before it ends", "once it has ended"])
def test_a_second_stop_at_the_same_moment_leaves_the_park_alone(
    when: str,
    second: str | None,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The look after its turn's end and the watcher's both found it finished, and the second,
    refused, took the first one's word away: it read as paused, and nothing woke it."""
    coder, task = _coder_in_review(project, tmux)
    _resumable(coder, tmp_path)
    real, refused = fleet_service.stop, []

    def again() -> None:
        with pytest.raises(fleet_service.FleetError) as said:
            fleet_service.pause_agent(project, coder.label, agent_id=coder.id, finished=second)
        refused.append(str(said.value))

    def stop(*args: object, **kwargs: object) -> object:
        monkeypatch.setattr(fleet_service, "stop", real)
        if when == "before it ends":
            again()
        receipt = real(*args, **kwargs)  # type: ignore[arg-type]
        if when == "once it has ended":
            # It had read the row before that ended.
            with monkeypatch.context() as late:
                late.setattr(fleet_service, "_live_agent", lambda *_a, **_k: coder)
                late.setattr(fleet_service, "stop", lambda *_a, **_k: _gone())
                again()
        return receipt

    def _gone() -> None:
        raise fleet_service.NoSuchAgent("it has ended")

    monkeypatch.setattr(fleet_service, "stop", stop)
    row = _park(project, coder)
    assert len(refused) == 1
    assert row.paused_at is not None and _parked(row)
    (status,) = (
        one for one in fleet_service.list_agents(project, live_only=False) if one.agent.id == row.id
    )
    assert f"#{task.number} in review" in str(status.detail)
    fleet_service.tell(project, coder.label, TOLD)
    assert _head(project, coder.label).id != coder.id, "a tell wakes it"
