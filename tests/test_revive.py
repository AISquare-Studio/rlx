"""rlx brings back the agents a signal it did not send ended (PK1).

One agent's pattern kill once ended every agent on the machine with SIGTERM (exit 143). Their
panes stayed, so each could be resumed, but nothing did until the person noticed. Now rlx
does (``services.revive``): after 15 s, once per agent per 10 minutes, as ``fleet restart``
resumes it, with spawn admission (the burst guard) for the whole batch; never for an agent rlx
or the person stopped, paused or quit, never during a shutdown, never for a done task; and
one notice for the batch.
"""

from __future__ import annotations

import os
import signal
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.cli import watch as watch_ui
from aisquare.cli.ui import board as board_ui
from aisquare.core import event_time, paths, program
from aisquare.core import store as store_module
from aisquare.core import tmux as tmux_module
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, FleetAgentStatus, ProjectInfo
from aisquare.services import agent_tmp, needs, remote_needs, revive, service_host, tray
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests import test_fleet_auto_admission as admission_suite
from tests import test_fleet_service as fleet_suite
from tests.test_fleet_auto_admission import NOW, Machine
from tests.test_fleet_service import (
    PANE_PID,
    FakeTmux,
    _add_task,
    _become,
    _board_events,
    _coder,
    _command,
    _events,
    _first_lines,
    _flag,
    _settings,
    _with_transcript,
)

tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project
machine = admission_suite.machine
nudges = admission_suite.nudges  # autouse: no manager is woken for real


@pytest.fixture
def now(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    """The fleet's clock and the store's, moved by a test (``now[0]``): a death is stamped by
    the store (``end_fleet_agent_if_live``), a spawn's admission by the fleet."""
    at = [NOW]
    monkeypatch.setattr(fleet_service, "_now", lambda: at[0])
    monkeypatch.setattr(store_module, "_now_iso", lambda: at[0].isoformat())
    return at


SIGTERM, SIGKILL, SIGHUP = 143, 137, 129


def _transcribed(project: ProjectInfo, tmp_path: Path, **kwargs: Any) -> FleetAgent:
    """A coder whose session has a transcript on disk: a restart resumes it."""
    agent = _coder(project, **kwargs)
    transcript = tmp_path / f"{agent.session_id}.jsonl"
    transcript.write_text('{"type":"user"}\n', encoding="utf-8")
    _with_transcript(agent, transcript)
    return agent


def _kill(tmux: FakeTmux, project: ProjectInfo, *agents: FleetAgent, status: int = SIGTERM) -> None:
    """``agents`` ended by a signal from outside rlx, and the next listing records it."""
    for agent in agents:
        tmux.die(agent.pane_id, status)
    fleet_service.list_agents(project)


def _at(now: list[datetime], moment: datetime) -> revive.Look:
    """A look at ``moment``, with the fleet's clock there too."""
    now[0] = moment
    return revive.look_for_killed(now=moment)


def _statuses(project: ProjectInfo) -> dict[str, FleetAgentStatus]:
    return {status.agent.id: status for status in fleet_service.list_agents(project)}


def _live_labels(project: ProjectInfo) -> list[str]:
    with store_session() as store:
        return sorted(a.label for a in store.fleet_agents(project.id, live_only=True))


def _clock(moment: datetime) -> str:
    return event_time.stamp(moment, now=moment)


# --- which deaths --------------------------------------------------------------------------------


def test_three_agents_killed_by_sigterm_come_back_once_resuming_their_sessions(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    agents = [_transcribed(project, tmp_path) for _ in range(3)]
    started = len(tmux.spawned)
    killed_at = NOW + timedelta(minutes=1)
    now[0] = killed_at
    _kill(tmux, project, *agents)

    # Not before 15 s, and the rows ask nothing of the person meanwhile: rlx acts.
    early = _at(now, killed_at + timedelta(seconds=5))
    assert early.revived == [] and len(tmux.spawned) == started
    for status in _statuses(project).values():
        assert status.state == "exited" and status.reviving, status.agent.label
        assert needs.agent_need(status) is None, status.agent.label

    look = _at(now, killed_at + timedelta(seconds=20))

    assert look.back == 3
    assert len(tmux.spawned) == started + 3
    for index in range(started, started + 3):
        command = _command(tmux, index)
        assert _flag(command, "--resume") is not None, "the session resumes"
        assert "--session-id" not in command
    assert _live_labels(project) == ["coder-1", "coder-2", "coder-3"]
    with store_session() as store:
        live = store.fleet_agents(project.id, live_only=True)
    assert {row.spawned_by for row in live} == {revive.ACTOR}
    said = f"3 agents were killed at {_clock(killed_at)}; rlx brought them back."
    lines = _events(project, "restarted")
    assert said in lines
    own = [line for line in lines if line != said]
    assert len(own) == 3 and all(
        "brought back by rlx (a signal from outside rlx ended it)" in line for line in own
    ), own
    # Its author is rlx, never the owner, the agents' `cli` or asq's "you": nobody wrote it.
    (batch,) = [event for event in _board_events(project, "restarted") if event.text == said]
    assert team_service.event_line(batch, {}, names={}).startswith("rlx restarted: "), batch
    assert team_service.event_line(batch, {}).startswith("rlx restarted: "), batch
    assert watch_ui._who(batch, {}, {})[1] == "rlx"
    assert revive.ACTOR in team_service.RLX_ACTORS
    notice = revive.current_notice(killed_at + timedelta(seconds=21))
    assert notice is not None and notice.in_words(now=killed_at) == said

    # Once: a later look finds nothing to do.
    assert _at(now, killed_at + timedelta(minutes=1)).revived == []
    assert len(tmux.spawned) == started + 3


@pytest.mark.parametrize(("ours", "word"), [(True, "rlx"), (False, "aisquare")])
def test_a_brought_back_agent_is_told_to_run_the_word_hints_print(
    ours: bool,
    word: str,
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its first line names the board command as every other line an agent reads does
    (``program.word``, RX1): ``rlx``, and ``aisquare`` only while another program's ``rlx``
    comes first on PATH, or none is there."""
    monkeypatch.setattr(program, "ours_on_path", lambda name: ours)
    program.word.cache_clear()
    agent = _transcribed(project, tmp_path)
    started = len(tmux.spawned)
    killed_at = NOW + timedelta(minutes=1)
    now[0] = killed_at
    _kill(tmux, project, agent)

    assert _at(now, killed_at + timedelta(seconds=20)).back == 1
    panes = [str(spawned["pane_id"]) for spawned in tmux.spawned[started:]]
    [said] = [line for pane in panes for line in _first_lines(tmux, pane)]
    assert "a signal from outside rlx ended you" in said, said
    assert f"Re-read `{word} board` and `git status`" in said, said


def test_a_fleet_killed_whole_is_listed_for_the_needs_scan_and_pushes_nothing(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The incident's case: every agent killed at once leaves no live row, and the needs scan
    lists only projects with one. Its rows still read ``reviving`` there (``revive.flagged_in``),
    so the person's phone gets no crash for each while rlx brings them back."""
    agents = [_transcribed(project, tmp_path) for _ in range(2)]
    _kill(tmux, project, *agents)
    sources = remote_needs.live_needs_sources()
    with store_session() as store:
        assert not store.fleet_agents(project.id, live_only=True)
        assert revive.flagged_in(store, project.id, NOW + timedelta(seconds=5))
        assert not revive.flagged_in(store, project.id, NOW + revive.PENDING_FOR * 2)
    monkeypatch.setattr(remote_needs, "datetime", _Frozen)
    _Frozen.at = NOW + timedelta(seconds=5)
    assert sources.has_live_agents(project.id)
    kinds = [
        item.kind for item in remote_needs.scan_needs_you(sources, now=_Frozen.at, dismissed=())
    ]
    assert "crashed" not in kinds and "fleet_down" not in kinds, kinds

    _Frozen.at = NOW + revive.PENDING_FOR * 2  # rlx did not act in time: the person's again
    assert not sources.has_live_agents(project.id)


class _Frozen(datetime):
    """``datetime`` with ``now`` held at :attr:`at`: the needs source's clock."""

    at: datetime = NOW

    @classmethod
    def now(cls, tz: Any = None) -> _Frozen:
        return cls.fromisoformat(cls.at.isoformat())


@pytest.mark.parametrize("status", [SIGKILL, SIGHUP])
def test_every_signal_one_process_ends_another_with_is_a_kill(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
    status: int,
) -> None:
    agent = _transcribed(project, tmp_path)
    _kill(tmux, project, agent, status=status)
    assert _at(now, NOW + timedelta(seconds=20)).back == 1


@pytest.mark.parametrize("status", [130, 131])
def test_a_signal_a_terminal_key_sends_may_be_the_persons_quit_and_stays_down(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
    status: int,
) -> None:
    """SIGINT and SIGQUIT are what a terminal sends for Ctrl-C and Ctrl-\\ before Claude
    Code's prompt takes the keyboard: a person's quit, which rlx never undoes."""
    agent = _transcribed(project, tmp_path)
    started = len(tmux.spawned)
    _kill(tmux, project, agent, status=status)
    assert _at(now, NOW + timedelta(seconds=20)).revived == []
    assert len(tmux.spawned) == started
    assert not revive.killed_by_signal(status)


def test_a_sigkilled_pane_reads_137_from_tmux(monkeypatch: pytest.MonkeyPatch) -> None:
    """tmux leaves ``pane_dead_status`` empty for a process a signal ended, and says the signal
    in ``pane_dead_signal``: read as 128 plus it, as a shell says it."""
    assert tmux_module._dead_status("143:") == 143
    assert tmux_module._dead_status(":term") == 143, "tmux 3.8 on macOS says the name"
    assert tmux_module._dead_status(":kill") == 137
    assert tmux_module._dead_status(":HUP") == 129
    assert tmux_module._dead_status(":SIGINT") == 130
    # Windows' Python has no SIGKILL in `signal`: the POSIX names are read from rlx's own table.
    monkeypatch.delattr(signal, "SIGKILL", raising=False)
    monkeypatch.delattr(signal, "SIGHUP", raising=False)
    assert tmux_module._dead_status(":kill") == 137
    assert tmux_module._dead_status(":SIGHUP") == 129
    assert tmux_module._dead_status(":9") == 137, "a tmux that knows no name says the number"
    assert tmux_module._dead_status(":15") == 143
    assert tmux_module._dead_status(":nonsense") is None
    assert tmux_module._dead_status("0:") == 0
    assert tmux_module._dead_status(":") is None
    assert tmux_module._dead_status("") is None
    assert tmux_module._dead_status("3") == 3, "a bare number is the exit status"


def test_an_agent_rlx_or_the_person_ended_never_comes_back(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    """``fleet stop``, a clean exit, a crash of its own, and the one a signal ended: only the
    last comes back."""
    stopped, clean, crashed, killed = (_transcribed(project, tmp_path) for _ in range(4))
    tmux.honours_exit = True
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there (GS1)
    fleet_service.stop(project, stopped.label)
    _kill(tmux, project, clean, status=0)
    _kill(tmux, project, crashed, status=1)
    _kill(tmux, project, killed)
    started = len(tmux.spawned)

    look = _at(now, NOW + timedelta(seconds=20))

    assert [one.row.label for one in look.revived if one.outcome == "back"] == [killed.label]
    assert len(tmux.spawned) == started + 1
    statuses = _statuses(project)
    assert needs.agent_need(statuses[crashed.id]) == needs.CRASHED, "a crash is the person's"


def test_a_stop_that_ends_its_agent_with_sigterm_is_still_a_stop(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    """``fleet stop`` of an agent that ignores ``/exit``: rlx's own SIGTERM, recorded as the
    stop it is."""
    agent = _transcribed(project, tmp_path)
    tmux.honours_exit = False
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there (GS1)
    fleet_service.stop(project, agent.label, grace=0.0)
    with store_session() as store:
        row = store.get_fleet_agent(agent.id)
    assert row is not None and row.ended_by == "stopped"
    assert _at(now, NOW + timedelta(seconds=20)).revived == []


def test_a_paused_project_or_a_done_task_keeps_its_agent_down(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    task = _add_task(project, "Ship auth")
    finished = _transcribed(project, tmp_path, task_id=task.id)
    with store_session() as store:
        store.set_task_status(task.id, "done")
    _kill(tmux, project, finished)
    assert _at(now, NOW + timedelta(seconds=20)).revived == [], "its work is done"


def test_a_paused_project_keeps_its_killed_agent_down_until_it_resumes(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    """The owner's pause holds every start, rlx's own as well: nothing comes back while it is
    on, and nothing is marked, so a resume inside the window brings the agent back."""
    agent = _transcribed(project, tmp_path)
    fleet_service.pause(project)
    assert fleet_service.is_paused(project)
    started = len(tmux.spawned)
    _kill(tmux, project, agent)

    assert _at(now, NOW + timedelta(seconds=20)).revived == []
    assert _at(now, NOW + timedelta(seconds=40)).revived == []
    assert len(tmux.spawned) == started and _live_labels(project) == []
    # Its row says what is true: rlx is not bringing it back while the pause holds.
    status = _statuses(project)[agent.id]
    assert not status.reviving and needs.agent_need(status) is not None, status
    with store_session() as store:
        assert agent.id not in revive.revive_marks(store), "unmarked: the pause's, no refusal"

    fleet_service.resume(project)
    assert _statuses(project)[agent.id].reviving, "resumed: rlx brings it back"
    assert _at(now, NOW + timedelta(seconds=60)).back == 1
    assert _live_labels(project) == [agent.label]


def _on_the_board(
    agent: FleetAgent, tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch, project: ProjectInfo
) -> str:
    """``agent``'s session started on the board, as its pane's start hook does: its id."""
    assert agent.session_id is not None
    _become(agent, tmux, monkeypatch, pid=PANE_PID, role="coder")
    team_service.hook_session_start(agent.session_id, project.root, "startup")
    return agent.session_id


@pytest.mark.parametrize("given", ["spawned for it", "claimed on the board"])
@pytest.mark.parametrize("closed", ["done", "dropped"])
def test_an_agent_whose_task_the_board_closed_stays_down(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    given: str,
    closed: str,
) -> None:
    """Tester-pk1 on round 1: ``task done`` on the board takes the task off the live rows
    spawned for it (``retire_fleet_assignments``), so the killed row named no task and came
    back. The retirement keeps a record now, and an agent spawned with no task is tied to the
    one its session claimed. Closed by the board's own path, not by a status write."""
    task = _add_task(project, "Ship auth")
    agent = _transcribed(project, tmp_path, task_id=task.id if given == "spawned for it" else None)
    session = _on_the_board(agent, tmux, monkeypatch, project)
    if given == "claimed on the board":
        team_service.claim_task(task.id, session_ref=session)
    now[0] = NOW + timedelta(seconds=1)
    if closed == "done":
        team_service.finish_task(task.id, session_ref=session)
    else:
        team_service.drop_task(task.id)
    started = len(tmux.spawned)
    now[0] = NOW + timedelta(seconds=2)
    _kill(tmux, project, agent)
    (row,) = (status.agent for status in _statuses(project).values())
    assert row.task_id is None, "the board took the task off the row"

    assert _at(now, NOW + timedelta(seconds=30)).revived == [], "its work is done"
    assert len(tmux.spawned) == started
    with store_session() as store:
        mark = revive.revive_marks(store)[agent.id]
    assert (mark.state, mark.why) == ("refused", f"task is {closed}")
    (status,) = _statuses(project).values()
    assert not status.reviving, "it says what it always did once its agent ended"
    assert not revive.worth_a_look(NOW + timedelta(seconds=40)), "no look reads it again"


def test_an_agent_that_went_on_to_a_next_task_comes_back(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The newer of the two says which task an agent is on: spawned for one it finished, it
    claimed the next on the board, and was killed at that one."""
    first = _add_task(project, "Ship auth")
    second = _add_task(project, "Ship billing")
    agent = _transcribed(project, tmp_path, task_id=first.id)
    session = _on_the_board(agent, tmux, monkeypatch, project)
    now[0] = NOW + timedelta(seconds=1)
    team_service.finish_task(first.id, session_ref=session)
    now[0] = NOW + timedelta(seconds=2)
    team_service.claim_task(second.id, session_ref=session)
    now[0] = NOW + timedelta(seconds=3)
    _kill(tmux, project, agent)
    assert _at(now, NOW + timedelta(seconds=30)).back == 1


@pytest.mark.parametrize("other", ["still its own", "taken by another since"])
def test_an_agent_that_holds_an_open_task_is_not_done_when_its_newest_one_closes(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    other: str,
) -> None:
    """Reviewer-pk1 on round 2: an agent at one task claims and finishes a small one, and is
    killed back at the first. Its newest claim is closed, and its work is not over. Its death
    gives the open task back to the pool, so what it held is read from its claims; one another
    session took since is not its any more."""
    long = _add_task(project, "Ship auth")
    short = _add_task(project, "Fix a typo")
    agent = _transcribed(project, tmp_path)
    neighbour = _transcribed(project, tmp_path)
    session = _on_the_board(agent, tmux, monkeypatch, project)
    now[0] = NOW + timedelta(seconds=1)
    team_service.claim_task(long.id, session_ref=session)
    now[0] = NOW + timedelta(seconds=2)
    team_service.claim_task(short.id, session_ref=session)
    now[0] = NOW + timedelta(seconds=3)
    team_service.finish_task(short.id, session_ref=session)
    now[0] = NOW + timedelta(seconds=5)
    _kill(tmux, project, agent)
    if other != "still its own":
        taker = _on_the_board(neighbour, tmux, monkeypatch, project)
        team_service.claim_task(long.id, session_ref=taker)
    look = _at(now, NOW + timedelta(seconds=30))
    assert look.back == (1 if other == "still its own" else 0), look


def test_a_manager_that_finished_a_task_of_its_own_comes_back(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reviewer-pk1 on round 2: a manager's work is its team's, never the one small task it
    once claimed and finished."""
    task = _add_task(project, "Tidy the board")
    now[0] = NOW - timedelta(days=2)
    receipt = fleet_service.spawn(project, "manager", worktree=False)
    manager = receipt.agent
    transcript = tmp_path / f"{manager.session_id}.jsonl"
    transcript.write_text('{"type":"user"}\n', encoding="utf-8")
    _with_transcript(manager, transcript)
    assert manager.session_id is not None
    _become(manager, tmux, monkeypatch, pid=PANE_PID, role="manager")
    team_service.hook_session_start(manager.session_id, project.root, "startup")
    team_service.claim_task(task.id, session_ref=manager.session_id)
    team_service.finish_task(task.id, session_ref=manager.session_id)
    now[0] = NOW
    _kill(tmux, project, manager)
    assert _at(now, NOW + timedelta(seconds=30)).back == 1
    assert _live_labels(project) == ["manager"]


def test_a_retired_assignment_is_kept_while_its_row_may_come_back(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    """One record per live row the closing took the task off, written with it; ended rows
    keep their task and get none. A look forgets one a day after its row ended."""
    task = _add_task(project, "Ship auth")
    live = _transcribed(project, tmp_path, task_id=task.id)
    ended = _transcribed(project, tmp_path, task_id=task.id)
    _kill(tmux, project, ended)
    with store_session() as store:
        assert store.retire_fleet_assignments(task.id) == 1
        records = store.list_meta(store_module.FLEET_RETIRED_META)
    key = f"{store_module.FLEET_RETIRED_META}{live.id}"
    assert list(records) == [key]
    assert records[key] == f'{{"task": "{task.id}", "at": "{NOW.isoformat()}"}}'

    assert _at(now, NOW + timedelta(days=3)).revived == []
    with store_session() as store:
        assert key in store.list_meta(store_module.FLEET_RETIRED_META), "its row is live"
    _kill(tmux, project, live)
    _at(now, NOW + timedelta(days=3, hours=23))
    with store_session() as store:
        assert key in store.list_meta(store_module.FLEET_RETIRED_META), "ended a day ago at most"
    _at(now, NOW + timedelta(days=4, minutes=1))
    with store_session() as store:
        assert key not in store.list_meta(store_module.FLEET_RETIRED_META)


def test_a_death_seen_after_ten_minutes_is_the_persons(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    agent = _transcribed(project, tmp_path)
    _kill(tmux, project, agent)
    assert _at(now, NOW + revive.WINDOW + timedelta(seconds=1)).revived == []
    (status,) = _statuses(project).values()
    assert not status.reviving and needs.agent_need(status) == needs.CRASHED


# --- at most once per agent per 10 minutes -------------------------------------------------------


def test_an_agent_killed_again_within_ten_minutes_is_left_for_the_person_with_a_need(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    agent = _transcribed(project, tmp_path)
    _kill(tmux, project, agent)
    assert _at(now, NOW + timedelta(seconds=20)).back == 1
    (again,) = [s.agent for s in fleet_service.list_agents(project) if s.agent.ended_at is None]
    killed_again_at = NOW + timedelta(minutes=1)  # within the first batch's span: news alone
    now[0] = killed_again_at
    _kill(tmux, project, again)
    started = len(tmux.spawned)

    look = _at(now, killed_again_at + timedelta(seconds=20))

    assert [(one.row.id, one.outcome) for one in look.revived] == [(again.id, "left")]
    assert len(tmux.spawned) == started, "nothing started"
    status = _statuses(project)[again.id]
    assert status.killed_again and not status.reviving
    assert needs.agent_need(status) == needs.KILLED_AGAIN
    assert needs.agent_said(status, needs.KILLED_AGAIN) == (
        f"{again.label} was killed again: open it to resume it"
    )
    assert needs.KILLED_AGAIN in needs.RINGS and needs.KILLED_AGAIN in board_ui.SELECTS
    notice = revive.current_notice(killed_again_at + timedelta(seconds=21))
    assert notice is not None
    assert notice.in_words(now=killed_again_at) == (
        f"1 agent was killed again at {_clock(killed_again_at)}, soon after rlx brought it "
        "back; it waits for you."
    )
    assert _at(now, killed_again_at + timedelta(minutes=1)).revived == [], "left: left"
    # The person's Restart brings it back, as any exited row's does.
    receipt = fleet_service.restart(project, again.label, agent_id=again.id)
    assert receipt.resumed is True


def test_killed_again_after_ten_minutes_comes_back_again(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    agent = _transcribed(project, tmp_path)
    _kill(tmux, project, agent)
    assert _at(now, NOW + timedelta(seconds=20)).back == 1
    (again,) = [s.agent for s in fleet_service.list_agents(project) if s.agent.ended_at is None]
    later = NOW + timedelta(minutes=11)
    now[0] = later
    _kill(tmux, project, again)
    assert _at(now, later + timedelta(seconds=20)).back == 1


# --- the batch and spawn admission ---------------------------------------------------------------


def test_a_batch_waits_for_the_burst_guard_and_comes_back_whole(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With ``busy_floor = 1`` and ``busy_burst = 1``, three killed agents: two come back at
    once (the floor's one, the burst's one), the third once the burst has passed, and meanwhile
    its row stays quiet. One notice for the batch, widened, never a second."""
    _settings(monkeypatch, busy_floor=1, busy_burst=1, busy_hold_minutes=5.0)
    agents = []
    for minutes in (60, 50, 40):  # spawned an hour ago, each past the last one's hold
        now[0] = NOW - timedelta(minutes=minutes)
        agents.append(_transcribed(project, tmp_path))
    now[0] = NOW
    _kill(tmux, project, *agents)
    started = len(tmux.spawned)

    first = _at(now, NOW + timedelta(seconds=20))

    assert sorted(one.outcome for one in first.revived) == ["back", "back", "held"]
    assert len(tmux.spawned) == started + 2
    (held,) = [one for one in first.revived if one.outcome == "held"]
    assert held.until == NOW + timedelta(seconds=20) + fleet_service.HELD_SPAWN_WAIT
    status = _statuses(project)[held.row.id]
    assert status.reviving and needs.agent_need(status) is None, "rlx still acts on it"
    assert first.notice is not None
    assert first.notice.in_words(now=NOW) == (
        f"3 agents were killed at {_clock(NOW)}; rlx brought 2 back, and brings the other 1 "
        "back as the machine has room."
    )

    assert _at(now, NOW + timedelta(seconds=30)).revived == [], "its hold has not passed"
    again = _at(now, NOW + timedelta(minutes=2))
    assert [one.outcome for one in again.revived] == ["held"], "asked again, in the same burst"
    assert len(tmux.spawned) == started + 2

    last = _at(now, NOW + timedelta(minutes=5, seconds=30))

    assert [(one.row.id, one.outcome) for one in last.revived] == [(held.row.id, "back")]
    assert len(tmux.spawned) == started + 3
    assert last.notice is not None and last.notice.id == first.notice.id, "one batch"
    assert (
        last.notice.in_words(now=NOW)
        == f"3 agents were killed at {_clock(NOW)}; rlx brought them back."
    )
    # Its comeback is news: a line of its own, dated by its death, and a toast of its own.
    comeback = f"1 agent was killed at {_clock(NOW)}; rlx brought it back."
    assert comeback in _events(project, "restarted")
    assert last.notice.said_as != first.notice.said_as


def test_a_retry_still_held_is_no_news_and_its_comeback_is(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    """A killed agent held for room is tried again each time its hold passes: a retry still
    held writes no line and changes nothing asq says; the look that brings it back does."""
    agent = _transcribed(project, tmp_path)
    _kill(tmux, project, agent)
    refusals = [0]

    def busy(*args: Any, **kwargs: Any) -> Any:
        refusals[0] += 1
        raise fleet_service.CapacityRefused("capacity_busy", "the machine is busy")

    def said() -> list[str]:
        return sorted(line for line in _events(project, "restarted") if " killed " in line)

    now[0] = NOW + timedelta(seconds=20)
    held = revive.look_for_killed(now=now[0], restart=busy)
    assert held.notice is not None and [one.outcome for one in held.revived] == ["held"]
    lines = said()
    assert lines == [f"1 agent was killed at {_clock(NOW)}; rlx brings it back as the machine "
                     "has room."]  # fmt: skip

    now[0] += revive.HELD_RETRY + timedelta(seconds=5)
    again = revive.look_for_killed(now=now[0], restart=busy)
    assert refusals == [2] and [one.outcome for one in again.revived] == ["held"]
    assert said() == lines, "still held: no news"
    assert again.notice is not None and again.notice.said_as == held.notice.said_as

    now[0] += revive.HELD_RETRY + timedelta(seconds=5)
    back = revive.look_for_killed(now=now[0])
    assert back.back == 1 and back.notice is not None
    assert said() == sorted([*lines, f"1 agent was killed at {_clock(NOW)}; rlx brought it back."])
    assert back.notice.said_as != held.notice.said_as


def test_a_kill_folded_into_an_earlier_batch_reads_its_own_time(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    early = [_transcribed(project, tmp_path) for _ in range(2)]
    late = _transcribed(project, tmp_path)
    _kill(tmux, project, *early)
    first = _at(now, NOW + timedelta(seconds=20))
    assert first.back == 2 and first.notice is not None

    later = NOW + timedelta(seconds=90)
    now[0] = later
    _kill(tmux, project, late)
    folded = _at(now, later + timedelta(seconds=20))
    assert folded.back == 1 and folded.notice is not None
    assert folded.notice.id == first.notice.id, "one batch"
    assert folded.notice.in_words(now=later) == (
        f"3 agents were killed between {_clock(NOW)} and {_clock(later)}; rlx brought them back."
    )
    assert f"1 agent was killed at {_clock(later)}; rlx brought it back." in _events(
        project, "restarted"
    )


# --- never during a shutdown or a quit -----------------------------------------------------------


def test_no_agent_comes_back_while_a_hold_is_in_force(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = _transcribed(project, tmp_path)
    monkeypatch.setattr(revive, "_now", lambda: NOW)
    revive.hold_revives(revive.SHUTDOWN_HOLD_WHY, seconds=60)
    _kill(tmux, project, agent)
    started = len(tmux.spawned)

    look = _at(now, NOW + timedelta(seconds=20))

    assert look.held == revive.SHUTDOWN_HOLD_WHY and look.revived == []
    assert len(tmux.spawned) == started
    (status,) = _statuses(project).values()
    assert not status.reviving, "a hold quiets nothing: its row says what it is"
    assert _at(now, NOW + timedelta(seconds=61)).back == 1, "the hold over, it comes back"


def _no_start_under_way() -> bool:
    return not fleet_service.starts_under_way(datetime.now(UTC) - timedelta(minutes=5))


def test_a_hold_taken_as_a_revive_starts_stops_it_before_its_window_opens(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A shutdown or rlx's quit that begins after the look last read the hold, while the
    restart is on its way (its last check, ``before_stop``): the start is refused as its window
    is about to open. Nothing starts, its launch record goes, so a quit waits on no start under
    way, and the row is given back untried: the look once the hold has passed brings it
    back."""
    agent = _transcribed(project, tmp_path)
    monkeypatch.setattr(revive, "_now", lambda: NOW)
    _kill(tmux, project, agent)
    started = len(tmux.spawned)
    still_to_restart = fleet_service._still_to_restart

    def a_stop_begins(row: fleet_service.BulkRow) -> None:
        still_to_restart(row)
        revive.hold_revives(revive.SHUTDOWN_HOLD_WHY, seconds=60)

    monkeypatch.setattr(fleet_service, "_still_to_restart", a_stop_begins)
    look = _at(now, NOW + timedelta(seconds=20))

    assert look.held == revive.SHUTDOWN_HOLD_WHY and look.revived == []
    assert len(tmux.spawned) == started and _no_start_under_way()
    with store_session() as store:
        assert agent.id not in revive.revive_marks(store), "given back untried"
    monkeypatch.setattr(fleet_service, "_still_to_restart", still_to_restart)
    assert _at(now, NOW + timedelta(seconds=61)).back == 1, "the hold over, it comes back"


def test_a_hold_taken_during_a_batch_leaves_the_rest_of_it_untried(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The look reads the hold again before each restart of its batch, whatever restarts it: a
    hold taken once the first is back leaves the second untried, given back for the look after
    the hold, which brings it back."""
    agents = [_transcribed(project, tmp_path), _transcribed(project, tmp_path)]
    monkeypatch.setattr(revive, "_now", lambda: NOW)
    _kill(tmux, project, *agents)
    asked: list[str] = []

    def restart(*args: Any, agent_id: str, **kwargs: Any) -> Any:
        asked.append(agent_id)
        revive.hold_revives(revive.SHUTDOWN_HOLD_WHY, seconds=60)

    now[0] = NOW + timedelta(seconds=20)
    look = revive.look_for_killed(now=now[0], restart=restart)

    assert len(asked) == 1 and look.back == 1 and look.held == revive.SHUTDOWN_HOLD_WHY
    (untried,) = (agent.id for agent in agents if agent.id != asked[0])
    with store_session() as store:
        assert untried not in revive.revive_marks(store), "given back untried"
    now[0] = NOW + timedelta(seconds=61)
    assert revive.look_for_killed(now=now[0], restart=restart).back == 1
    assert asked[1:] == [untried]


def test_fleet_restart_refuses_a_revive_while_a_hold_stands_and_never_the_person_s(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = _transcribed(project, tmp_path)
    monkeypatch.setattr(revive, "_now", lambda: NOW)
    _kill(tmux, project, agent)
    revive.hold_revives(revive.SHUTDOWN_HOLD_WHY, seconds=60)
    now[0] = NOW + timedelta(seconds=20)
    started = len(tmux.spawned)

    with pytest.raises(fleet_service.RevivesHeld, match=revive.SHUTDOWN_HOLD_WHY):
        fleet_service.restart(project, agent.label, agent_id=agent.id, spawned_by=revive.ACTOR)
    assert len(tmux.spawned) == started and _no_start_under_way()

    fleet_service.restart(project, agent.label, agent_id=agent.id)
    assert len(tmux.spawned) == started + 1, "the person's restart is no revive"


def test_no_agent_comes_back_while_rlx_s_quit_holds_its_turn(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    """rlx's quit, restart or return of every agent holds its turn (``quit_choices``) from
    before it holds revives to after: in this process or another, no agent is brought back
    meanwhile, and once it is over it is."""
    from aisquare.services import quit_choices

    agent = _transcribed(project, tmp_path)
    _kill(tmux, project, agent)

    with quit_choices._one_at_a_time():
        assert _at(now, NOW + timedelta(seconds=20)).held == revive.QUIT_WHY
        assert revive.held_now(now[0]) == revive.QUIT_WHY
        with store_session() as store:
            assert agent.id not in revive.revive_marks(store), "given back untried"
    assert _at(now, NOW + timedelta(seconds=21)).back == 1


def test_a_shutdown_holds_revives_while_it_runs_and_a_minute_after(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _coder(project)
    holds: list[tuple[str, float]] = []
    real = revive.hold_revives

    def record(why: str, *, seconds: float) -> None:
        holds.append((why, seconds))
        real(why, seconds=seconds)

    monkeypatch.setattr(revive, "hold_revives", record)
    fleet_service.shutdown(project, grace=0.0)
    assert holds == [
        (revive.SHUTDOWN_HOLD_WHY, revive.SHUTDOWN_HOLD.total_seconds()),
        (revive.SHUTDOWN_HOLD_WHY, revive.SHUTDOWN_TAIL.total_seconds()),
    ]
    with store_session() as store:
        assert revive.revive_held(store, datetime.now(UTC)) == revive.SHUTDOWN_HOLD_WHY


# --- two lookers, one revive ---------------------------------------------------------------------


def test_two_lookers_never_restart_one_agent_twice(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    """The service and an asq that thought no service ran: the store's claim decides."""
    agent = _transcribed(project, tmp_path)
    _kill(tmux, project, agent)
    calls: list[str] = []

    def restart(*args: Any, **kwargs: Any) -> Any:
        calls.append(kwargs["agent_id"])
        # The other looker, inside this one's restart: it finds the row taken.
        assert revive.look_for_killed(now=NOW + timedelta(seconds=21)).revived == []
        return fleet_service.restart(*args, **kwargs)

    now[0] = NOW + timedelta(seconds=20)
    look = revive.look_for_killed(now=now[0], restart=restart)
    assert look.back == 1 and calls == [agent.id]


def test_two_lookers_that_both_found_the_row_due_restart_it_once(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both read the row due before either took it: the whole of the second look runs after the
    first has judged the row, just before its claim. Only the claim can tell them apart."""
    agent = _transcribed(project, tmp_path)
    _kill(tmux, project, agent)
    now[0] = NOW + timedelta(seconds=20)
    calls: list[str] = []
    others: list[revive.Look] = []
    paused = fleet_service.is_paused

    def restart(*args: Any, **kwargs: Any) -> Any:
        calls.append("the other" if not others else "the first")
        return fleet_service.restart(*args, **kwargs)

    def is_paused(each: ProjectInfo) -> bool:  # read for a due row, before its claim
        monkeypatch.setattr(fleet_service, "is_paused", paused)
        others.append(revive.look_for_killed(now=now[0], restart=restart))
        return paused(each)

    monkeypatch.setattr(fleet_service, "is_paused", is_paused)
    first = revive.look_for_killed(now=now[0], restart=restart)
    assert [look.back for look in others] == [1]
    assert first.revived == [] and calls == ["the other"], "the row was taken: nothing to do"


def test_a_held_row_another_looker_takes_first_is_not_taken_twice(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A row held for room, its hold passed: the other looker takes it between this one's read
    of the mark and its write. The store's compare-and-set loses, and so does the claim."""
    agent = _transcribed(project, tmp_path)
    assert revive._claim_revive(agent, NOW)
    revive._mark_revive(agent, "held", NOW, "busy", until=NOW + timedelta(seconds=10))
    at = NOW + timedelta(seconds=20)
    real = revive._retakable
    others: list[bool] = []

    def retakable(mark: revive.Mark, moment: datetime) -> bool:  # between the read and the write
        monkeypatch.setattr(revive, "_retakable", real)
        others.append(revive._claim_revive(agent, moment))
        return real(mark, moment)

    monkeypatch.setattr(revive, "_retakable", retakable)
    assert not revive._claim_revive(agent, at)
    assert others == [True], "the other looker has it"


def test_a_revive_held_for_room_is_given_up_after_an_hour(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    """A machine busy for an hour is the person's to see: no look tries the agent again, and its
    row stops saying rlx is bringing it back."""
    agent = _transcribed(project, tmp_path)
    _kill(tmux, project, agent)
    tries: list[datetime] = []

    def busy(*args: Any, **kwargs: Any) -> Any:
        tries.append(now[0])
        raise fleet_service.CapacityRefused("capacity_busy", "the machine is busy")

    def look(after: timedelta) -> list[str]:
        now[0] = NOW + after
        return [one.outcome for one in revive.look_for_killed(now=now[0], restart=busy).revived]

    assert look(timedelta(seconds=20)) == ["held"]
    assert look(timedelta(minutes=59)) == ["held"], "still within the hour"
    assert _statuses(project)[agent.id].reviving
    assert look(timedelta(minutes=61)) == [] and len(tries) == 2
    assert not revive.worth_a_look(now[0])
    status = _statuses(project)[agent.id]
    assert not status.reviving and needs.agent_need(status) is not None, status


def test_a_batch_brings_its_manager_back_last(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    """A manager comes back to a team already there, whatever order they were started in."""
    manager = fleet_service.spawn(project, "manager", worktree=False).agent
    transcript = tmp_path / f"{manager.session_id}.jsonl"
    transcript.write_text('{"type":"user"}\n', encoding="utf-8")
    _with_transcript(manager, transcript)
    coders = [_transcribed(project, tmp_path) for _ in range(2)]
    _kill(tmux, project, manager, *coders)
    order: list[str] = []

    def restart(each: ProjectInfo, label: str, **kwargs: Any) -> Any:
        order.append(label)
        return fleet_service.restart(each, label, **kwargs)

    now[0] = NOW + timedelta(seconds=20)
    assert revive.look_for_killed(now=now[0], restart=restart).back == 3
    assert order[-1] == "manager" and sorted(order) == ["coder-1", "coder-2", "manager"]


def test_the_rest_of_a_held_batch_waits_with_its_first_held_agent(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    """One refusal for room speaks for the project: the others of its batch are held with the
    first, until the same moment, and none asks admission again in that look."""
    agents = [_transcribed(project, tmp_path) for _ in range(3)]
    _kill(tmux, project, *agents)
    until = NOW + timedelta(minutes=5)
    asked: list[str] = []

    def busy(each: ProjectInfo, label: str, **kwargs: Any) -> Any:
        asked.append(label)
        raise fleet_service.CapacityRefused("capacity_busy", "the machine is busy", retry_at=until)

    now[0] = NOW + timedelta(seconds=20)
    look = revive.look_for_killed(now=now[0], restart=busy)
    assert len(asked) == 1, asked
    assert [(one.outcome, one.until) for one in look.revived] == [("held", until)] * 3
    assert {one.row.id for one in look.revived} == {agent.id for agent in agents}
    assert _at(now, until - timedelta(seconds=5)).revived == [], "all wait it out"
    assert _at(now, until + timedelta(seconds=5)).back == 3


def test_a_restart_that_refuses_is_kept_and_never_tried_again(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    agent = _transcribed(project, tmp_path)
    _kill(tmux, project, agent)
    tries: list[str] = []

    def refuses(*args: Any, **kwargs: Any) -> Any:
        tries.append(kwargs["agent_id"])
        raise fleet_service.FleetError("no account has room")

    now[0] = NOW + timedelta(seconds=20)
    look = revive.look_for_killed(now=now[0], restart=refuses)
    assert [(one.outcome, one.why) for one in look.revived] == [("refused", "no account has room")]
    assert revive.look_for_killed(now=NOW + timedelta(seconds=40), restart=refuses).revived == []
    assert tries == [agent.id]
    (status,) = _statuses(project).values()
    assert needs.agent_need(status) == needs.CRASHED, "the person's now"


# --- the notice: the service's status, the menu bar, asq ---------------------------------------


def test_the_notice_says_the_batch_in_plain_words() -> None:
    at = datetime(2026, 12, 15, 11, 1, tzinfo=UTC)
    local = event_time.stamp(at, now=at)

    def notice(**kwargs: Any) -> revive.Notice:
        return revive.Notice(id="rvv_x", at=at, killed_at=at, **kwargs)

    assert notice(killed=9, back=9).in_words(now=at) == (
        f"9 agents were killed at {local}; rlx brought them back."
    )
    assert notice(killed=1, back=1).in_words(now=at) == (
        f"1 agent was killed at {local}; rlx brought it back."
    )
    assert notice(killed=9, back=4, held_rows=tuple("abcde")).in_words(now=at) == (
        f"9 agents were killed at {local}; rlx brought 4 back, and brings the other 5 back as "
        "the machine has room."
    )
    assert notice(killed=3, back=1, left=2).in_words(now=at) == (
        f"3 agents were killed at {local}; rlx brought 1 back; 2 were killed again soon after "
        "and wait for you."
    )


def test_the_service_part_runs_the_look_and_says_the_notice_for_the_tooltip() -> None:
    looks: list[str] = []

    class Looker:
        failed: str | None = None
        last: revive.Look | None = None

        def begin(self) -> bool:
            looks.append("look")
            return True

        def wait(self, timeout: float | None = None) -> None:
            return None

    line = "9 agents were killed at 11:01; rlx brought them back."
    part = service_host.RevivePart(looker=Looker(), notice=lambda: line)
    health = part.tick_part()
    assert looks == ["look"] and health.state == "ok"
    assert health.extra == {"notice": line}
    assert any(isinstance(one, service_host.RevivePart) for one in service_host.default_parts())

    summary = tray.summary_of({"parts": {"revive": {"notice": line}}})
    assert summary.revived == line
    assert line in tray.status_lines(summary)
    assert tray.tooltip_text(summary) == f"rlx\n{line}"
    assert tray.tooltip_text(tray.summary_of({"parts": {}})) == "rlx"


def test_the_service_part_reads_the_notice_when_a_look_wrote_one_and_once_a_minute() -> None:
    """The part ticks every 5 s for as long as the service runs, and each read of the notice
    opens the store: an idle service reads it once a minute, and says a new one at once."""

    class Looker:
        failed: str | None = None
        last: revive.Look | None = None
        wrote: revive.Look | None = None

        def begin(self) -> bool:
            self.last = self.wrote or revive.Look()  # done before the next tick
            self.wrote = None
            return True

    looker, at, news, reads = Looker(), [0.0], ["none yet"], [0]

    def notice() -> str:
        reads[0] += 1
        return news[0]

    part = service_host.RevivePart(looker=looker, notice=notice, clock=lambda: at[0])

    def tick(seconds: float) -> object:
        at[0] = seconds
        return part.tick_part().extra["notice"]

    assert [tick(5.0 * n) for n in range(4)] == ["none yet"] * 4 and reads == [1]
    news[0] = "2 agents were killed"
    looker.wrote = revive.Look(notice=revive.Notice("rvv_1", NOW, NOW, killed=2, back=2))
    assert tick(20) == "none yet", "the look this tick starts writes it"
    assert tick(25) == "2 agents were killed" and reads == [2], "the next tick says it"
    news[0] = "no news now"
    assert tick(80) == "2 agents were killed" and reads == [2]
    assert tick(85) == "no news now" and reads == [3], "a minute after the last read"


def test_a_look_that_fails_is_the_next_ones_to_try() -> None:
    def broken() -> revive.Look:
        raise RuntimeError("store busy")

    looker = revive.Looker(broken)
    assert looker.begin()
    looker.wait(5)
    assert looker.failed == "store busy" and not looker.looking


def test_a_look_reads_only_what_has_a_killed_agent_and_the_service_s_the_live_ones_too(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An asq's frame reads only what it shows (#83): its look reads no project, and starts no
    worker, until the store holds a killed agent to act on. The service, with no frame to
    record a death for it, reads the projects with a live agent as well."""
    agent = _transcribed(project, tmp_path)
    read: list[list[str]] = []
    real = fleet_service.read_listings

    def noted(store: Any, projects: Any, **kwargs: Any) -> Any:
        read.append([one.id for one in projects])
        return real(store, projects, **kwargs)

    monkeypatch.setattr(fleet_service, "read_listings", noted)
    later = NOW + timedelta(seconds=20)
    assert revive.look_for_killed(now=later).revived == [] and read == []
    assert not revive.worth_a_look(later)
    assert revive.look_for_killed(now=later, with_live=True).revived == []
    assert read == [[project.id]], "the service's look: the live project"
    read.clear()
    now[0] = NOW
    tmux.die(agent.pane_id, SIGTERM)
    fleet_service.list_agents(project)  # an asq frame records the death
    assert not revive.worth_a_look(NOW + timedelta(seconds=5)), "not before 15 s"
    assert revive.worth_a_look(later)
    assert _at(now, later).back == 1 and read == [[project.id]]


def _ended_temp_folder(key: str, *, repository: bool) -> Path:
    """The temp folder of an agent that ended days ago, with no owner record; one that holds
    a repository is kept, and so read again by every sweep."""
    folder = paths.agent_tmp_dir(key)
    (folder / "clone").mkdir(parents=True)
    (folder / "notes.txt").write_text("left by a tool", encoding="utf-8")
    if repository:
        (folder / "clone" / ".git").mkdir()
    ended = (datetime.now(UTC) - timedelta(days=2)).timestamp()
    os.utime(folder, (ended, ended))
    return folder


def test_a_look_reads_no_kept_temp_folder_and_leaves_the_sweep_to_the_next_listing(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rlx service looks every 5 s for as long as it runs. A sweep reads each ended temp
    folder it keeps in full, every file, so a look that swept was one such read a minute, all
    day; and a restart that swept held the agent back for as long as the read took."""
    agent, _living = (_transcribed(project, tmp_path) for _ in range(2))
    killed_at = NOW + timedelta(minutes=1)
    now[0] = killed_at
    _kill(tmux, project, agent)
    kept = _ended_temp_folder("keptaa", repository=True)
    plain = _ended_temp_folder("plainb", repository=False)
    monkeypatch.setattr(agent_tmp, "_last_sweep", 0.0)  # the service just started
    read: list[str] = []
    scandir, opened = os.scandir, os.open

    def noted(path: Any) -> None:
        if isinstance(path, str | os.PathLike) and os.fspath(path).startswith(str(kept)):
            read.append(os.path.relpath(path, kept))

    def scandir_noted(path: Any = ".") -> Any:
        noted(path)
        return scandir(path)

    def open_noted(path: Any, *args: Any, **kwargs: Any) -> int:
        noted(path)
        return opened(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", scandir_noted)
    monkeypatch.setattr(os, "open", open_noted)

    def look(after: float) -> revive.Look:
        now[0] = killed_at + timedelta(seconds=after)
        return revive.look_for_killed(now=now[0], with_live=True)  # the service's

    assert look(5).revived == [] and read == [], "nothing due yet: it lists the live agent"
    assert look(20).back == 1 and read == [], "and it restarts the agent"
    assert kept.exists() and plain.exists()

    # No look used up a listing's turn: the next one sweeps, as it always did.
    fleet_service.list_agents(project)
    assert {".", "notes.txt", "clone"} <= set(read), read
    assert kept.exists() and not plain.exists()
