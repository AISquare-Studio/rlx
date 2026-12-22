"""Quit rlx with or without its agents, and restart the agents (QR1): the service and the menu
bar.

The owner: there was no way to quit rlx AND its tmux server so both came back at the next
start, short of a reboot. ``services.quit_choices``
is that way: *Quit rlx and stop agents* pauses every running agent (its ``/exit`` as ``fleet
stop`` types it, its claims, worktree and session kept), shuts the fleet down for what is left
and sees rlx's tmux server end, each agent on the list of who comes back until it is back; the
next start brings each back, resumed. *Restart agents* does both at once, on a NEW tmux server.

Over the fleet's fake tmux (``tests/test_fleet_pause_resume.py``'s two projects, with a reviewer
added): each choice's end state, the confirm's counts, and the reviewer a ``fleet stop`` would
have lost to reap. On a real tmux on the test's own scratch sockets (``-S``): the fresh
environment after *Restart agents*, and another server and a session rlx did not make, left
untouched. The menu bar: its three rows, their questions, and its yeses, which run the
functions the app runs in the tray's own process.

For people only: from an agent's environment (each mark rlx or an agent puts on an agent's
processes) both refuse with nothing stopped, in the app's menu and the menu bar too; and a scan
of the CLI, the board's words and the source finds no path an agent could take to them.
"""

from __future__ import annotations

import ast
import errno
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import pytest
import typer
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import launch_seal, locking, login_session, orchestrator, paths, spawn
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxServer
from aisquare.core.workspace import project_id_for
from aisquare.models import FleetAgent, ProjectInfo, TeamTask
from aisquare.services import (
    agent_marks,
    app_entry,
    board_words,
    come_back,
    quit_choices,
    quit_words,
    service_tray,
    tray,
)
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.tray import (
    QUIT,
    QUIT_AND_STOP,
    QUIT_AND_STOP_NOW,
    QUIT_NOW,
    RESTART_AGENTS,
    RESTART_AGENTS_NOW,
    menu_items,
    summary_of,
)
from tests import live_tmux
from tests.test_fleet_pause_resume import (  # noqa: F401 — fixtures pytest finds by name
    Fleet,
    _claim,
    _row,
    _task,
    fleet,
    tmux,
)
from tests.test_fleet_service import (
    FakeTmux,
    _add_task,
    _board_session,
    _events,
    _settings,
    _with_transcript,
    claude_on_path,  # noqa: F401 — a fixture pytest finds by name
    project,  # noqa: F401
    repo,  # noqa: F401
)


@dataclass(frozen=True)
class Crew:
    """:class:`Fleet`'s four agents and alpha's reviewer, every one with its transcript on disk."""

    fleet: Fleet
    reviewer: FleetAgent
    review: TeamTask
    agents: dict[str, FleetAgent]
    """By ``<project>/<label>``: both managers, both coders and alpha's reviewer."""


@pytest.fixture
def crew(
    fleet: Fleet,  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Crew:
    review = _add_task(fleet.alpha, "review alpha's work")
    reviewer = fleet_service.spawn(fleet.alpha, "reviewer", worktree=True, task_id=review.id).agent
    _board_session(reviewer, "working")
    _claim(reviewer, review)
    agents = {**fleet.agents, f"alpha/{reviewer.label}": reviewer}
    for agent in agents.values():
        transcript = tmp_path / "transcripts" / f"{agent.session_id}.jsonl"
        transcript.parent.mkdir(exist_ok=True)
        transcript.write_text('{"type":"user"}\n', encoding="utf-8")
        _with_transcript(agent, transcript)
    # The fake runs no command: what its server's environment held is asked in the live tests.
    monkeypatch.setattr(tmux, "whole_environment", dict)
    return Crew(fleet, reviewer, review, agents)


def _newest(where: ProjectInfo, label: str) -> FleetAgent:
    with store_session() as store:
        rows = [row for row in store.fleet_agents(where.id) if row.label == label]
    return rows[-1]


# --- Quit rlx and stop agents --------------------------------------------------------------------


def test_the_confirm_counts_the_agents_and_their_projects(crew: Crew) -> None:
    """The one line asked before anything stops: how many agents in how many projects."""
    plan = quit_choices.plan()

    assert (plan.agents, plan.projects) == (5, 2)
    assert plan.stop_question() == "Stop 5 agents in 2 projects and quit rlx?"
    assert plan.restart_question() == "Restart 5 agents in 2 projects?"
    assert plan.no_tmux is None and plan.unread == () and plan.waiting == ()


def test_quit_and_stop_pauses_every_agent_ends_the_server_and_writes_each_down(
    crew: Crew,
    tmux: FakeTmux,  # noqa: F811
) -> None:
    stopped = quit_choices.stop_agents()

    ids = {agent.id for agent in crew.agents.values()}
    assert {agent.id for agent in stopped.paused} == ids and stopped.failed == []
    for agent in crew.agents.values():
        row = _row(agent.id)
        assert row.ended_at is not None and row.paused_at is not None, agent.label
        assert (agent.pane_id, "literal", "/exit") in tmux.typed, "stopped as fleet stop types it"
    # Claims kept, as a pause keeps them: no other session takes the work meanwhile.
    assert _task(crew.fleet.tasks["alpha"]).status == "doing"
    assert _task(crew.review).claimed_by == crew.reviewer.session_id
    # The server: its sessions down, then itself.
    assert stopped.server.state == "ended" and not tmux.running
    assert {kept.agent_id for kept in quit_choices.waiting()} == ids
    assert stopped.lines()[0] == "stopped 5 agents in 2 projects"
    # A second plan counts nobody running, and the five waiting to come back.
    again = quit_choices.plan()
    assert again.agents == 0 and again.to_restart == (5, 2)
    assert again.stop_question().startswith("No agent is running")


def test_the_next_start_brings_every_agent_back_resumed_its_reviewer_included(
    crew: Crew,
    tmux: FakeTmux,  # noqa: F811
) -> None:
    """The reviewer a ``fleet stop`` would have lost: reap (and ``rlx tidy`` by its rule) takes
    a stopped agent's clean worktree and branch, after which it never restarts. A paused one's
    tree is kept, and it comes back with its session."""
    quit_choices.stop_agents()
    reviewer_tree = Path(crew.reviewer.cwd)
    assert reviewer_tree.is_dir()

    fleet_service.reap(crew.fleet.alpha)  # what tidy's pass would do while rlx is closed
    assert reviewer_tree.is_dir(), "a paused reviewer's tree is never reap's"

    brought = quit_choices.bring_back_waiting()

    assert brought is not None and brought.failed == [] and brought.fresh == []
    assert len(brought.resumed) == 5
    for key, agent in crew.agents.items():
        where = crew.fleet.alpha if key.startswith("alpha/") else crew.fleet.beta
        now = _newest(where, agent.label)
        assert now.id != agent.id and now.ended_at is None, key
        assert now.session_id == agent.session_id, f"{key} resumed its session"
    assert _newest(crew.fleet.alpha, crew.reviewer.label).cwd == crew.reviewer.cwd
    assert tmux.running, "the first agent back started a server"
    # Each project's team before its manager: the manager is told of no teammate coming back.
    order = [str(spawned["name"]) for spawned in tmux.spawned[-5:]]
    assert order.index("manager") > order.index(crew.reviewer.label)
    assert order[-1] == "manager"
    assert quit_choices.waiting() == (), "each is off the list once it is back"
    assert quit_choices.bring_back_waiting() is None


def test_a_quit_of_weeks_ago_still_brings_every_agent_back(crew: Crew) -> None:
    """It said they come back the next time rlx opens, and that is how long it holds: past a
    week they were left paused, and nothing said so."""
    quit_choices.stop_agents()
    with store_session() as store:
        for name, mark in store.list_meta(come_back.PREFIX).items():
            then = datetime.now(UTC) - timedelta(days=60)
            store.set_meta(name, json.dumps({**json.loads(mark), "at": then.isoformat()}))

    brought = quit_choices.bring_back_waiting()

    assert brought is not None and len(brought.resumed) == 5


def test_an_agent_whose_pause_was_ended_since_is_left(crew: Crew) -> None:
    """A person who stopped a paused agent meant it: the bring-back leaves it."""
    quit_choices.stop_agents()
    key = next(k for k in crew.agents if k.startswith("beta/") and k != "beta/manager")
    coder = crew.agents[key]
    with store_session() as store:
        store.mark_fleet_agent_stopped(coder.id)  # `fleet stop` of the paused row

    brought = quit_choices.bring_back_waiting()

    assert brought is not None
    assert [who for who, _ in brought.left] == [f"{coder.label} (beta)"]
    assert len(brought.resumed) == 4


def test_a_waiting_agent_the_person_stops_for_good_never_comes_back(crew: Crew) -> None:
    quit_choices.stop_agents()

    fleet_service.stop(crew.fleet.alpha, crew.reviewer.label, actor="user")

    assert crew.reviewer.id not in {kept.agent_id for kept in quit_choices.waiting()}
    brought = quit_choices.bring_back_waiting()
    assert brought is not None and len(brought.resumed) == 4 and brought.left == []
    assert _newest(crew.fleet.alpha, crew.reviewer.label).id == crew.reviewer.id


# --- each agent is on the list until it is back ---------------------------------------------------


def _close(task: TeamTask, status: Literal["done", "dropped"]) -> None:
    with store_session() as store:
        store.set_task_status(task.id, status)


@pytest.mark.parametrize("way", ["the next start", "Restart agents", "Resume agents"])
def test_an_agent_whose_task_closed_is_counted_and_comes_back_for_none(
    crew: Crew, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """A reviewer waiting after its task was done, and a coder whose task was dropped: each ran
    until the quit, so the question counts it and it comes back, its session resumed, with no
    task. A restart of a closed task was refused, and a resume ended its pause, after which a
    reap may take its tree."""
    monkeypatch.setattr(quit_choices, "server_pid", lambda srv=None: None)
    _close(crew.review, "done")
    _close(crew.fleet.tasks["beta"], "dropped")
    assert quit_choices.plan().restart_question() == "Restart 5 agents in 2 projects?"

    if way == "Restart agents":
        restarted = quit_choices.restart_agents()
        assert restarted.brought.failed == [] and len(restarted.brought.resumed) == 5
    else:
        stopped = quit_choices.stop_agents()
        assert stopped.count == 5
    if way == "the next start":
        brought = quit_choices.bring_back_waiting()
        assert brought is not None and brought.failed == [] and len(brought.resumed) == 5
    elif way == "Resume agents":
        rows = fleet_service.bulk_plan("resume").targets
        assert len(rows) == 5 and [row.closes for row in rows] == [None] * 5
        report = fleet_service.bulk("resume")
        assert [receipt.outcome for receipt in report.receipts] == ["done"] * 5

    back = _newest(crew.fleet.alpha, crew.reviewer.label)
    assert back.id != crew.reviewer.id and back.ended_at is None
    assert back.session_id == crew.reviewer.session_id and back.cwd == crew.reviewer.cwd
    assert back.task_id is None, "its task is done: it waits for what is addressed to it"
    coder = next(a for k, a in crew.agents.items() if k.startswith("beta/") and "manager" not in k)
    assert _newest(crew.fleet.beta, coder.label).task_id is None
    kept = next(a for k, a in crew.agents.items() if k.startswith("alpha/coder"))
    assert _newest(crew.fleet.alpha, kept.label).task_id == kept.task_id, "an open task is kept"
    assert quit_choices.waiting() == ()


def test_an_agent_the_agent_limit_refuses_stays_on_the_list_and_resume_agents_brings_it_back(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real refusal of ``max_agents_total``: three of the five start. The two others are
    named, stay paused and on the list, and come back with a *Resume agents*, one of them a
    reviewer whose task is done."""
    _close(crew.review, "done")
    quit_choices.stop_agents()
    with monkeypatch.context() as full:
        _settings(full, max_agents_total=3)
        brought = quit_choices.bring_back_waiting()
    assert brought is not None and brought.back == 3 and len(brought.failed) == 2
    names = {crew.fleet.alpha.id: "alpha", crew.fleet.beta.id: "beta"}
    assert {who for who, _ in brought.failed} == {
        f"{kept.label} ({names[kept.project_id]})" for kept in quit_choices.waiting()
    }
    assert all(_row(kept.agent_id).paused_at is not None for kept in quit_choices.waiting())
    said = brought.lines()
    assert len([line for line in said if line.startswith("not brought back: ")]) == 1, said
    assert all(who in " ".join(said) for who, _ in brought.failed)
    assert said[-1] == (
        "They stay paused: Resume agents starts them again, and so does rlx's next start."
    )
    assert quit_choices.plan().to_restart == (5, 2), "the question counts them with the rest"

    report = fleet_service.bulk("resume")

    assert [r.outcome for r in report.receipts if r.outcome != "skipped"] == ["done", "done"]
    assert quit_choices.waiting() == () and quit_choices.plan().agents == 5


class _CutOff(BaseException):
    """rlx killed, or its window closed, at this point: nothing after it runs."""


def test_a_stop_cut_off_halfway_leaves_each_agent_it_stopped_on_the_list(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    pause = fleet_service.pause_agent
    stopped: list[str] = []

    def cut_off_at_the_third(*args: Any, **kwargs: Any) -> Any:
        if len(stopped) == 2:
            raise _CutOff
        receipt = pause(*args, **kwargs)
        stopped.append(receipt.agent.id)
        return receipt

    with monkeypatch.context() as cut:
        cut.setattr(fleet_service, "pause_agent", cut_off_at_the_third)
        with pytest.raises(_CutOff):
            quit_choices.stop_agents()
    assert set(stopped) <= {kept.agent_id for kept in quit_choices.waiting()}

    brought = quit_choices.bring_back_waiting()

    assert brought is not None and len(brought.resumed) == 2 and brought.failed == []
    assert len(brought.running) == 1, "the one it was about to stop runs on"
    assert quit_choices.waiting() == () and quit_choices.plan().agents == 5


@pytest.mark.parametrize("way", ["the next start", "Resume agents"])
def test_a_restart_cut_off_halfway_leaves_the_agents_not_yet_back_on_the_list(
    crew: Crew, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    monkeypatch.setattr(quit_choices, "server_pid", lambda srv=None: None)
    restart = fleet_service.restart
    back: list[str] = []

    def cut_off_at_the_third(*args: Any, **kwargs: Any) -> Any:
        if len(back) == 2:
            raise _CutOff
        receipt = restart(*args, **kwargs)
        back.append(kwargs["agent_id"])
        return receipt

    with monkeypatch.context() as cut:
        cut.setattr(fleet_service, "restart", cut_off_at_the_third)
        with pytest.raises(_CutOff):
            quit_choices.restart_agents()
    ids = {agent.id for agent in crew.agents.values()}
    assert {kept.agent_id for kept in quit_choices.waiting()} == ids - set(back)

    if way == "the next start":
        brought = quit_choices.bring_back_waiting()
        assert brought is not None and len(brought.resumed) == 3
    else:
        fleet_service.bulk("resume")
    assert quit_choices.waiting() == () and quit_choices.plan().agents == 5


def test_one_the_pause_fails_on_is_stopped_by_the_shutdown_and_resume_agents_finds_it(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent the shutdown stopped, not the pause, read stopped on purpose: no *Resume
    agents* or *Restart all* took it. It waits as a paused one does."""
    pause = fleet_service.pause_agent

    def refuses_the_reviewer(project: ProjectInfo, label: str, **kwargs: Any) -> Any:  # noqa: F811
        if label == crew.reviewer.label:
            raise fleet_service.FleetError("tmux did not answer")
        return pause(project, label, **kwargs)

    monkeypatch.setattr(fleet_service, "pause_agent", refuses_the_reviewer)

    stopped = quit_choices.stop_agents()

    assert [agent.id for agent in stopped.stopped] == [crew.reviewer.id]
    assert stopped.count == 5 and stopped.failed == [] and len(stopped.recorded) == 5
    assert _row(crew.reviewer.id).paused_at is not None
    assert _is_on(crew.review, crew.reviewer, for_days=1000), "held for it however long it waits"
    assert _events(crew.fleet.alpha, "agent_exited") == [], "nothing finished: no manager is woken"
    said = [
        line for line in _events(crew.fleet.alpha, "agent_paused") if crew.reviewer.label in line
    ]
    assert len(said) == 1, "the board says it is paused, as a pause does"
    fleet_service.reap(crew.fleet.alpha)
    assert Path(crew.reviewer.cwd).is_dir(), "kept, as a paused one's tree is"
    report = fleet_service.bulk("resume")
    assert [receipt.outcome for receipt in report.receipts] == ["done"] * 5
    back = _newest(crew.fleet.alpha, crew.reviewer.label)
    assert back.session_id == crew.reviewer.session_id and quit_choices.waiting() == ()
    assert _is_on(crew.review, back), "it comes back, so the board never offered its task"


def _is_on(task: TeamTask, agent: FleetAgent, *, for_days: int = 0) -> bool:
    """Whether ``task`` is in progress, on ``agent``'s session, its claim good ``for_days`` more:
    a paused agent's outlives any wait."""
    now, until = _task(task), datetime.now(tz=UTC) + timedelta(days=for_days)
    held = now.status == "doing" and now.claimed_by == agent.session_id
    return held and now.claim_expires_at is not None and now.claim_expires_at > until


@pytest.mark.parametrize("choice", ["stop", "restart"])
@pytest.mark.parametrize(
    "when",
    [
        "during the pauses",
        "before its session is closed",
        "as its session is closed",
        "and its own exit lets its task go",
        "after it",
        "every time",
    ],
)
def test_an_agent_resumed_during_a_stop_keeps_its_task_and_counts_once(
    crew: Crew, monkeypatch: pytest.MonkeyPatch, when: str, choice: str
) -> None:
    """*Resume* on a reviewer's own page, partway through: it is stopped again and comes back to
    its session. The stop's later looks released its claim, so the board offered its task to
    others while it worked on it, and it read as two agents (board 13296, 13341).

    As its session is closed: its window goes before its row is written, so there is nothing to
    pause, and the shutdown's own last scan records it (``ShutdownReport.recorded``). The server
    is still up then for an agent that would not pause, beta's manager.

    And its own exit lets its task go: resumed a moment earlier, its row is live and its session
    under no mark as its window closes, so its ``SessionEnd`` hook releases its task before the
    shutdown can end the row (tester-qr1 forced it, 5 of 5: board 13546)."""
    pause, close = fleet_service.pause_agent, fleet_service._kill_fleet_sessions
    write, shutdown = fleet_service._write_row, fleet_service.shutdown
    resumed: list[str] = []
    closing: list[Any] = []
    recorded: list[str] = []
    let_go: list[str] = []
    needs_the_server = ("as its session is closed", "and its own exit lets its task go")

    def resume(at: str) -> None:
        waits = _newest(crew.fleet.alpha, crew.reviewer.label)
        if waits.paused_at is None or at in resumed or when not in (at, "every time"):
            return
        resumed.append(at)
        fleet_service.restart(
            crew.fleet.alpha, waits.label, agent_id=waits.id, spawned_by="user", verb="resume"
        )

    def paused(where: ProjectInfo, label: str, **kwargs: Any) -> Any:
        if when in needs_the_server and (where.id, label) == (
            crew.fleet.beta.id,
            fleet_service.MANAGER_LABEL,
        ):
            raise fleet_service.FleetError("a dialog is open")
        receipt = pause(where, label, **kwargs)
        resume("during the pauses")
        return receipt

    def closed(*args: Any, **kwargs: Any) -> None:
        resume("before its session is closed")
        closing.append(lambda: close(*args, **kwargs))
        resume("as its session is closed")
        if when != "every time":  # one more than the stop looks again for
            resume("and its own exit lets its task go")
        while closing:
            closing.pop()()
        if when == "and its own exit lets its task go" and not let_go:
            assert crew.reviewer.session_id is not None
            team_service.hook_session_end(crew.reviewer.session_id, crew.reviewer.cwd)
            let_go.append(_task(crew.review).status)
        resume("after it")

    def written(*args: Any, **kwargs: Any) -> Any:
        while closing:
            closing.pop()()
        return write(*args, **kwargs)

    def shut(*args: Any, **kwargs: Any) -> Any:
        report = shutdown(*args, **kwargs)
        recorded.extend(row.agent.label for row in report.recorded)
        return report

    monkeypatch.setattr(fleet_service, "pause_agent", paused)
    monkeypatch.setattr(fleet_service, "_kill_fleet_sessions", closed)
    monkeypatch.setattr(fleet_service, "_write_row", written)
    monkeypatch.setattr(fleet_service, "shutdown", shut)
    monkeypatch.setattr(quit_choices, "server_pid", lambda srv=None: None)

    if choice == "stop":
        stopped = quit_choices.stop_agents()
        waits = _newest(crew.fleet.alpha, crew.reviewer.label)
        assert waits.paused_at is not None and _is_on(crew.review, waits, for_days=1000)
        assert len(stopped.recorded) == 5
        quit_choices.bring_back_waiting()
    else:
        stopped = quit_choices.restart_agents().stopped

    assert len(resumed) == (4 if when == "every time" else 1), "the premise"
    if when == "and its own exit lets its task go":
        assert let_go == ["todo"], "the premise: its hook gave the task to the board"
    if when in needs_the_server:
        assert recorded == [crew.reviewer.label], "the premise: the shutdown recorded it itself"
    exits = _events(crew.fleet.alpha, "agent_exited")
    assert exits == [], "nothing finished: no manager is woken for it"
    assert stopped.count == 5 and stopped.failed == [] and stopped.left == []
    assert stopped.lines()[0] == "stopped 5 agents in 2 projects"
    back = _newest(crew.fleet.alpha, crew.reviewer.label)
    assert back.ended_at is None and back.session_id == crew.reviewer.session_id
    assert _is_on(crew.review, back)


def test_an_agent_resumed_that_then_would_not_stop_is_left_running_alone(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Paused, resumed on its own page, and then stuck: it read as one of the agents stopped and
    as left running, at once (board 13464)."""
    pause, stop = fleet_service.pause_agent, fleet_service._stop_row
    again: list[str] = []

    def paused(where: ProjectInfo, label: str, **kwargs: Any) -> Any:
        if kwargs["agent_id"] in again:
            raise fleet_service.FleetError("tmux refused")
        receipt = pause(where, label, **kwargs)
        if kwargs["agent_id"] == crew.reviewer.id:
            back = fleet_service.restart(
                where, label, agent_id=crew.reviewer.id, spawned_by="user", verb="resume"
            )
            again.append(back.started.id)
        return receipt

    def stopped_row(where: ProjectInfo, agent: FleetAgent, **kwargs: Any) -> Any:
        if agent.id in again:
            raise fleet_service.FleetError("tmux refused")
        return stop(where, agent, **kwargs)

    monkeypatch.setattr(fleet_service, "pause_agent", paused)
    monkeypatch.setattr(fleet_service, "_stop_row", stopped_row)

    stopped = quit_choices.stop_agents()

    who = f"{crew.reviewer.label} (alpha)"
    assert stopped.left == [(who, "tmux refused")] and stopped.count == 4
    assert stopped.lines()[:2] == [
        "stopped 4 agents in 2 projects",
        f"left running: {who}: tmux refused",
    ]


@pytest.mark.parametrize("paused_by", ["the stop", "a person, before it"])
@pytest.mark.parametrize("choice", ["stop", "restart"])
def test_an_agent_on_a_hub_s_board_gets_its_task_back_too(
    crew: Crew, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, choice: str, paused_by: str
) -> None:
    """An agent of alpha spawned under a hub claims its tasks on the hub's board, beta's here.
    What it held was read off alpha's, which has none of them, so a task its own exit let go was
    not given back (board 13629). One a person had paused before the stop, and resumed during
    it, is never paused by the stop: what it held is read as the stop begins."""
    task = _add_task(crew.fleet.beta, "the hub's work, done in alpha")
    with monkeypatch.context() as under:
        under.setenv("AISQUARE_TEAM_HUB", str(crew.fleet.beta.root))
        agent = fleet_service.spawn(crew.fleet.alpha, "tester", worktree=False).agent
    assert (agent.project_id, agent.board) == (crew.fleet.alpha.id, crew.fleet.beta.id)
    _board_session(agent.model_copy(update={"project_id": agent.board}), "working")
    transcript = tmp_path / "transcripts" / f"{agent.session_id}.jsonl"
    transcript.write_text('{"type":"user"}\n', encoding="utf-8")
    _with_transcript(agent, transcript)
    _claim(agent, task)
    if paused_by != "the stop":
        fleet_service.pause_agent(crew.fleet.alpha, agent.label, agent_id=agent.id, actor="user")
    pause, close = fleet_service.pause_agent, fleet_service._kill_fleet_sessions
    let_go: list[str] = []

    def paused(where: ProjectInfo, label: str, **kwargs: Any) -> Any:
        if kwargs["agent_id"] == crew.agents["beta/manager"].id:
            raise fleet_service.FleetError("a dialog is open")  # so the server is still up
        return pause(where, label, **kwargs)

    def closed(*args: Any, **kwargs: Any) -> None:
        if let_go:
            return close(*args, **kwargs)
        fleet_service.restart(
            crew.fleet.alpha, agent.label, agent_id=agent.id, spawned_by="user", verb="resume"
        )
        close(*args, **kwargs)
        team_service.hook_session_end(str(agent.session_id), agent.cwd)
        let_go.append(_task(task).status)

    monkeypatch.setattr(fleet_service, "pause_agent", paused)
    monkeypatch.setattr(fleet_service, "_kill_fleet_sessions", closed)
    monkeypatch.setattr(quit_choices, "server_pid", lambda srv=None: None)

    if choice == "stop":
        quit_choices.stop_agents()
        waits = _newest(crew.fleet.alpha, agent.label)
        assert waits.paused_at is not None and _is_on(task, waits, for_days=1000)
        quit_choices.bring_back_waiting()
    else:
        quit_choices.restart_agents()

    assert let_go == ["todo"], "the premise: its hook gave the task to the hub's board"
    back = _newest(crew.fleet.alpha, agent.label)
    assert back.ended_at is None and _is_on(task, back)


def test_a_task_another_took_meanwhile_stays_theirs(crew: Crew) -> None:
    """Let go by the agent's own exit, and claimed by a looper before the stop had recorded it."""
    held = {crew.review.id}
    with store_session() as store:
        store.end_fleet_agent(crew.reviewer.id, ended_by="stopped")
        assert crew.reviewer.session_id is not None
        store.release_claims(crew.reviewer.session_id)
    other = crew.agents["alpha/manager"]
    _claim(other, crew.review)

    paused = fleet_service.pause_over_a_stop(crew.reviewer, held=held)

    assert paused is not None and paused.paused_at is not None
    assert _task(crew.review).claimed_by == other.session_id
    with store_session() as store:
        store.set_task_status(crew.review.id, "blocked")
    fleet_service.pause_over_a_stop(crew.reviewer, held=held)
    assert _task(crew.review).status == "blocked", "nor is one somebody blocked since"
    _close(crew.review, "done")
    fleet_service.pause_over_a_stop(crew.reviewer, held=held)
    assert _task(crew.review).status == "done", "nor is one that is finished taken up again"


def test_a_plain_shutdown_still_hands_the_tasks_back(crew: Crew) -> None:
    """``rlx fleet shutdown`` is no quit of rlx's: nobody comes back, and the tasks are free."""
    fleet_service.shutdown(None)

    assert _task(crew.review).status == "todo" and _task(crew.review).claimed_by is None


def test_a_shutdown_that_fails_every_time_is_said_once(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stop looks again for agents started meanwhile, and here finds them each time."""
    looks: list[int] = []

    def fails(*args: Any, **kwargs: Any) -> Any:
        looks.append(1)
        raise RuntimeError("no disk")

    monkeypatch.setattr(fleet_service, "pause_agent", fails)
    monkeypatch.setattr(fleet_service, "shutdown", fails)

    stopped = quit_choices.stop_agents()

    assert len(looks) > 5 + 1, "the premise: the shutdown ran more than once"
    assert stopped.failed.count(("the shutdown", "no disk")) == 1
    assert sum("the shutdown" in line for line in stopped.lines()) == 1


@pytest.mark.parametrize("refusal", [fleet_service.NoSuchAgent, fleet_service.FleetError])
@pytest.mark.parametrize("row", ["written", "a moment away"])
def test_an_agent_another_start_brought_back_is_said_to_run(
    crew: Crew, monkeypatch: pytest.MonkeyPatch, refusal: type[Exception], row: str
) -> None:
    """Two starts of one agent collide, a person's *Resume* and the return: one wins, and the
    return is refused. It said of an agent that ran that its window was killed, or that it
    stayed paused (board 13341)."""
    quit_choices.stop_agents()
    restart = fleet_service.restart
    late: list[Any] = []

    def beaten(project: ProjectInfo, label: str, **kwargs: Any) -> Any:  # noqa: F811
        if kwargs["agent_id"] != crew.reviewer.id:
            return restart(project, label, **kwargs)
        theirs = {**kwargs, "spawned_by": "user"}
        if row == "written":
            restart(project, label, **theirs)
        else:
            late.append(lambda: restart(project, label, **theirs))
        raise refusal(f"{label} was stopped meanwhile — its replacement's window was killed")

    def under_way(since: datetime, **kwargs: Any) -> bool:
        if not late:
            return False
        late.pop()()  # its row lands while the return waits for it
        return True

    monkeypatch.setattr(fleet_service, "restart", beaten)
    monkeypatch.setattr(fleet_service, "starts_under_way", under_way)

    brought = quit_choices.bring_back_waiting()

    assert brought is not None
    assert brought.running == [f"{crew.reviewer.label} (alpha)"]
    assert (
        brought.left == []
        and brought.failed == []
        and brought.lines()
        == [
            "brought back 4 agents",
            f"1 agent was running already: {crew.reviewer.label} (alpha)",
        ]
    )
    assert quit_choices.waiting() == ()


def test_an_agent_no_start_brought_back_is_still_said_not_to_be(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    quit_choices.stop_agents()

    def refused(*args: Any, **kwargs: Any) -> Any:
        raise fleet_service.FleetError("the Mac is low on memory")

    monkeypatch.setattr(fleet_service, "restart", refused)

    brought = quit_choices.bring_back_waiting()

    assert brought is not None and len(brought.failed) == 5 and brought.running == []
    assert len(quit_choices.waiting()) == 5


def test_a_start_of_this_process_is_not_waited_for_as_another_s(crew: Crew) -> None:
    """The return's own refused start leaves a record with no row, and this process runs on."""
    began = datetime.now(tz=UTC) - timedelta(minutes=1)
    record = launch_seal.read(crew.reviewer.id)
    assert isinstance(record, launch_seal.LaunchRecord)
    mine = record.model_copy(update={"id": "agt_refused", "starter": launch_seal.this_process()})
    assert launch_seal.write(mine) is None

    assert fleet_service.starts_under_way(began)
    assert not fleet_service.starts_under_way(began, by_others=True)


@contextmanager
def another_rlx_s_turn() -> Iterator[None]:
    """Another process's stop, restart or return of every agent: it holds their lock."""
    held = locking.open_lock_file(paths.quit_choices_lock_path(), mode=0o600)
    try:
        locking.acquire(held, wait_s=0)
        yield
    finally:
        os.close(held)


def test_another_process_s_stop_is_seen_and_nothing_is_kept(crew: Crew) -> None:
    """For an open app to say why a pane went (``TerminalPane``). Never this app's own: its
    return at the start was blamed on the menu bar (board 13464)."""
    assert not quit_choices.another_works()
    with another_rlx_s_turn():
        assert quit_choices.another_works()
        with pytest.raises(quit_choices.AlreadyWorking):
            quit_choices.stop_agents()
        assert quit_choices.another_works(), "refused here, and still the other's"
    with quit_choices._one_at_a_time():
        assert not quit_choices.another_works()
    assert not quit_choices.another_works()
    with another_rlx_s_turn():
        assert quit_choices.another_works(), "this app's own turn is over: the other's again"
    assert quit_choices.stop_agents().count == 5, "the question holds no lock"


def test_the_turn_holds_the_revive_whoever_takes_it_this_app_included(crew: Crew) -> None:
    """PK1's revive brings no agent back while a stop, restart or return of every agent runs:
    another process's, and this one's, from any of its threads (``another_works`` leaves this
    app's own out). The asking keeps nothing: the turn is there to take after it."""
    from aisquare.services import revive

    assert not fleet_service.quit_under_way()
    with another_rlx_s_turn():
        assert fleet_service.quit_under_way()
        assert revive.held_now() == revive.QUIT_WHY
    with quit_choices._one_at_a_time():
        assert fleet_service.quit_under_way() and not quit_choices.another_works()
        seen: list[bool] = []
        beside = threading.Thread(target=lambda: seen.append(fleet_service.quit_under_way()))
        beside.start()
        beside.join(timeout=30)
        assert seen == [True], "from another thread of this app"
    assert not fleet_service.quit_under_way()
    assert revive.held_now() is None
    with quit_choices._one_at_a_time():
        pass


def test_the_captain_waits_and_comes_back_as_the_rest_do(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``fleet pause`` leaves the captain, so the shutdown stopped it: paused as the others
    are, its refused return is a *Resume agents*' to mend. (The reviewer's row stands in for
    the captain's, which only the experimental captain makes.)"""
    captain = crew.reviewer
    monkeypatch.setattr(fleet_service, "is_the_captains_row", lambda agent: agent.id == captain.id)
    assert captain.id not in {r.agent.id for r in fleet_service.bulk_plan("pause").targets}

    stopped = quit_choices.stop_agents()

    assert captain.id in {agent.id for agent in stopped.paused} and stopped.stopped == []
    assert captain.id in {kept.agent_id for kept in quit_choices.waiting()}
    report = fleet_service.bulk("resume")
    assert [receipt.outcome for receipt in report.receipts] == ["done"] * 5


def test_why_an_agent_would_not_stop_is_said_once_when_one_reason_holds_the_other() -> None:
    alive = "could not stop 'coder-1' (no) — its pane is still alive"
    assert quit_choices._both(alive, alive) == alive
    assert quit_choices._both("its pane is still alive", alive) == alive
    assert quit_choices._both(alive, "its pane is still alive") == alive
    assert quit_choices._both("no answer", "no row") == "no answer; no row"


def test_an_agent_rlx_could_not_stop_runs_on_and_is_named_and_off_the_list(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuses(*args: Any, **kwargs: Any) -> Any:
        raise fleet_service.FleetError("tmux did not answer")

    monkeypatch.setattr(fleet_service, "pause_agent", refuses)
    monkeypatch.setattr(fleet_service, "_stop_row", refuses)

    stopped = quit_choices.stop_agents()

    assert stopped.count == 0 and len(stopped.left) == 5
    assert [why.count("tmux did not answer") for _, why in stopped.left] == [1] * 5, "said once"
    named = {who for who, _ in stopped.left}
    assert {f"{crew.reviewer.label} (alpha)", "manager (alpha)", "manager (beta)"} <= named
    assert quit_choices.waiting() == () and quit_choices.plan().agents == 5


@pytest.mark.parametrize("choice", ["stop", "restart"])
def test_a_project_the_owner_paused_is_paused_still_and_the_other_is_not(
    crew: Crew, monkeypatch: pytest.MonkeyPatch, choice: str
) -> None:
    """The shutdown behind the stop cleared every project's ``fleet pause`` and said nothing:
    the agents it stopped for good need none, but these come back."""
    monkeypatch.setattr(quit_choices, "server_pid", lambda srv=None: None)
    fleet_service.bulk("pause", projects=[crew.fleet.beta])
    assert fleet_service.is_paused(crew.fleet.beta), "the premise"

    if choice == "stop":
        assert quit_choices.stop_agents().count == 3
        assert fleet_service.is_paused(crew.fleet.beta)
        quit_choices.bring_back_waiting()
    else:
        assert quit_choices.restart_agents().stopped.count == 3

    assert fleet_service.is_paused(crew.fleet.beta)
    assert not fleet_service.is_paused(crew.fleet.alpha)
    plan = quit_choices.plan()
    assert {agent.project_id for agent in plan.running} == {crew.fleet.alpha.id}
    assert plan.agents == 3 and plan.waiting == (), "beta's two stay paused, the owner's own"


def test_from_a_window_of_rlx_s_own_server_the_agents_stop_and_it_says_the_server_runs_on(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It said "stopped 5 agents" and then "Nothing was touched"."""

    def inside(*args: Any, **kwargs: Any) -> None:
        raise fleet_service.InsideTheFleet("… Nothing was touched: detach …")

    monkeypatch.setattr(fleet_service, "_refuse_from_inside", inside)

    stopped = quit_choices.stop_agents()

    assert stopped.count == 5 and stopped.failed == [] and len(stopped.recorded) == 5
    assert stopped.lines() == [
        "stopped 5 agents in 2 projects",
        "rlx's tmux server keeps running: this rlx runs in it",
    ]


def test_the_captain_s_home_is_no_project_of_the_person_s(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The captain runs in rlx's own home: "5 agents in 3 projects" with two projects."""
    from aisquare.services import lifecycle

    home = paths.aisquare_home().resolve()
    alpha, beta = crew.fleet.alpha.id, crew.fleet.beta.id
    assert quit_choices.projects_of([alpha, beta, alpha, project_id_for(home)]) == 2
    tally = (("captain (.rlx)", "coder-1 (x)"), (str(home), "/code/x"))
    monkeypatch.setattr(lifecycle, "running_fleet_tally", lambda: tally)
    assert service_tray.running_agents()[1:] == (1, (2, 1))


# --- one at a time, whichever process asked ------------------------------------------------------


@pytest.mark.parametrize("choice", ["stop", "restart"])
def test_a_second_stop_or_restart_is_refused_while_one_runs(
    crew: Crew,
    tmux: FakeTmux,  # noqa: F811
    choice: str,
) -> None:
    """The turn is a lock in the home, so the app and the menu bar, two processes, share it."""
    typed = list(tmux.typed)
    run = quit_choices.stop_agents if choice == "stop" else quit_choices.restart_agents

    with (
        quit_choices._one_at_a_time(),
        pytest.raises(quit_choices.AlreadyWorking, match="already stopping or restarting"),
    ):
        run()

    assert tmux.typed == typed and quit_choices.waiting() == ()
    assert quit_choices.plan().agents == 5


@pytest.mark.parametrize("action", ["restart", "stop", "pause", "resume"])
def test_no_action_on_many_runs_beside_the_stop_of_every_agent(
    crew: Crew,
    tmux: FakeTmux,  # noqa: F811
    action: Any,
) -> None:
    """``fleet resume`` in a terminal, or the app's *Resume agents* while the menu bar restarts
    them: refused, whichever process runs the stop, with nothing done. And the stop is refused
    while one of them runs; two of them run beside each other, as they always did."""
    with store_session() as store:
        before = [row.model_dump() for row in store.live_fleet_agents()]
    typed = list(tmux.typed)

    with (
        quit_choices._one_at_a_time(),
        pytest.raises(fleet_service.BesideAQuit, match="already stopping or restarting"),
    ):
        fleet_service.bulk(action)

    with store_session() as store:
        assert [row.model_dump() for row in store.live_fleet_agents()] == before
    assert tmux.typed == typed
    with fleet_service._beside_no_quit():
        if sys.platform != "win32":  # no shared lock there, nor any agent to stop
            with pytest.raises(quit_choices.AlreadyWorking):
                quit_choices.stop_agents()
        assert fleet_service.bulk(action).ok, "another of them goes on"


def test_fleet_resume_in_a_terminal_says_why_it_waits(crew: Crew) -> None:
    quit_choices.stop_agents()

    with quit_choices._one_at_a_time():
        result = CliRunner().invoke(app, ["fleet", "resume", "--all"])

    assert result.exit_code == 1
    assert quit_words.ALREADY_WORKING in " ".join(result.output.split())
    assert len(quit_choices.waiting()) == 5, "nobody started"


def test_a_home_that_takes_no_lock_refuses_no_action(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A filesystem without locks, or an agent's sandbox: as it was before there was one."""

    def none(*args: Any, **kwargs: Any) -> None:
        raise OSError(errno.ENOTSUP, "no locks here")

    monkeypatch.setattr(fleet_service, "acquire", none)

    assert fleet_service.bulk("pause").ok and len(fleet_service.bulk_plan("resume").targets) == 5


def test_an_rlx_opened_during_a_stop_brings_the_agents_back_once_it_has_ended(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each agent is on the list as it stops, so an rlx opened halfway through the menu bar's
    stop would start them again under it: it waits its turn."""
    quit_choices.stop_agents()
    another = quit_choices._one_at_a_time()
    another.__enter__()
    waited: list[int] = []

    def sleep(_seconds: float) -> None:
        waited.append(quit_choices.plan().agents)
        another.__exit__(None, None, None)

    monkeypatch.setattr(quit_choices, "_sleep", sleep)

    brought = quit_choices.bring_back_waiting()

    assert waited == [0], "nobody started while the other still ran"
    assert brought is not None and len(brought.resumed) == 5


# --- over SSH on a Mac ---------------------------------------------------------------------------


def test_over_ssh_restart_agents_is_refused_before_anything_stops(
    crew: Crew,
    tmux: FakeTmux,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The old server would end and none may start from there (#20): every agent stopped and no
    Claude Code one back."""
    monkeypatch.setattr(login_session, "remote_session", lambda: True)
    typed = list(tmux.typed)

    with pytest.raises(quit_choices.NotOverSsh) as refused:
        quit_choices.restart_agents()

    assert str(refused.value) == quit_choices.plan().no_restart == quit_words.RESTART_OVER_SSH
    assert tmux.typed == typed and tmux.running and quit_choices.waiting() == ()
    assert all(_row(agent.id).ended_at is None for agent in crew.agents.values())


def test_what_a_quit_over_ssh_stopped_waits_for_an_rlx_at_the_mac(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The quit itself works there. The next start over SSH starts nobody, says so once and
    keeps them all; the one at the Mac brings them back."""
    with monkeypatch.context() as ssh:
        ssh.setattr(login_session, "remote_session", lambda: True)
        assert quit_choices.stop_agents().count == 5
        brought = quit_choices.bring_back_waiting()
        assert brought is not None and brought.back == 0 and len(brought.failed) == 5
        assert {"manager (alpha)", "manager (beta)"} <= {who for who, _ in brought.failed}
        assert len([line for line in brought.lines() if "SSH login" in line]) == 1
        assert len(quit_choices.waiting()) == 5

    brought = quit_choices.bring_back_waiting()

    assert brought is not None and len(brought.resumed) == 5


# --- how far it is -------------------------------------------------------------------------------


def test_a_stop_and_a_return_say_how_far_they_are(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(quit_choices, "server_pid", lambda srv=None: None)
    heard: list[str] = []

    quit_choices.restart_agents(on_step=lambda step: heard.append(step.line()))

    stops = [line for line in heard if line.endswith("stopped")]
    assert list(dict.fromkeys(stops)) == [f"{n} of 5 agents stopped" for n in range(6)]
    assert heard[len(stops) :] == [f"{n} of 5 agents back" for n in range(6)]


def test_a_view_that_fails_never_stops_the_stop(crew: Crew) -> None:
    def broken(step: quit_choices.Progress) -> None:
        raise RuntimeError("the screen is gone")

    assert quit_choices.stop_agents(on_step=broken).count == 5


# --- no revive meanwhile -------------------------------------------------------------------------


@pytest.mark.parametrize("choice", ["stop", "restart"])
def test_no_killed_agent_is_revived_while_the_agents_stop(
    crew: Crew,
    tmux: FakeTmux,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    choice: str,
) -> None:
    """rlx's revive of an agent killed from outside (PK1's ``services.revive``, a stand-in
    here) is held before the first agent is told to exit, again once the shutdown it runs has
    left its own minute's hold, and for its minute's tail once all have stopped. An agent that
    is refused the stop holds nothing."""
    exits = len(tmux.typed)
    held: list[tuple[str, float, bool]] = []

    def hold(why: str, *, seconds: float) -> None:
        held.append((why, seconds, (crew.reviewer.pane_id, "literal", "/exit") in tmux.typed))

    revive = SimpleNamespace(
        hold_revives=hold,
        SHUTDOWN_HOLD_WHY="shutting down",
        SHUTDOWN_HOLD=timedelta(minutes=10),
        SHUTDOWN_TAIL=timedelta(minutes=1),
    )
    monkeypatch.setitem(sys.modules, "aisquare.services.revive", revive)
    monkeypatch.setattr(quit_choices, "server_pid", lambda srv=None: None)
    run = quit_choices.stop_agents if choice == "stop" else quit_choices.restart_agents

    with monkeypatch.context() as agent:
        agent.setenv(orchestrator.FLEET_AGENT_ENV_VAR, "agt_of_another_project")
        with pytest.raises(quit_choices.PeopleOnly):
            run()
    assert held == [] and len(tmux.typed) == exits

    run()

    assert held == [
        ("shutting down", 600.0, False),
        ("shutting down", 600.0, True),
        ("shutting down", 60.0, True),
    ]


def test_the_revive_of_this_rlx_is_held_once_the_agents_have_stopped(crew: Crew) -> None:
    """The same against ``services.revive`` itself, so its names cannot drift from these."""
    revive = pytest.importorskip("aisquare.services.revive", reason="PK1's revive is not in yet")

    quit_choices.stop_agents()

    with store_session() as store:
        now = datetime.now(UTC)
        assert revive.revive_held(store, now) == revive.SHUTDOWN_HOLD_WHY
        assert revive.revive_held(store, now + revive.SHUTDOWN_TAIL * 2) is None


@pytest.mark.parametrize("by", ["outside rlx", "the stop", "the restart"])
def test_no_agent_the_quit_stopped_is_revived_once_its_hold_has_passed(
    crew: Crew,
    tmux: FakeTmux,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    by: str,
) -> None:
    """A quit's stop or restart is rlx's own, as ``fleet shutdown`` is, and PK1's revive brings
    back only an agent a signal from outside rlx ended. The hold is not all that keeps the
    quit's agents down: the look here comes after it has passed, with rlx's server and every
    window left running (this rlx runs in one of them), and each agent the quit ended ends as
    SIGTERM would end it, status 143. Nothing is brought back, and after a restart nobody
    twice. The same deaths with no quit (``outside rlx``) are brought back, so the look could
    have."""
    from aisquare.services import revive

    sigterm = 128 + 15

    def inside(*args: Any, **kwargs: Any) -> None:
        raise fleet_service.InsideTheFleet("… Nothing was touched: detach …")

    def typed(pane_id: str, text: str) -> None:  # the quit's /exit ends it as SIGTERM does
        tmux._input(pane_id, "literal", text)
        if text == "/exit":
            tmux.die(pane_id, sigterm)

    asked: list[str] = []

    def restart(where: ProjectInfo, label: str, *, agent_id: str, **kwargs: Any) -> Any:
        asked.append(agent_id)
        raise fleet_service.FleetError("recorded, not started")

    monkeypatch.setattr(fleet_service, "_refuse_from_inside", inside)
    monkeypatch.setattr(quit_choices, "server_pid", lambda srv=None: None)
    monkeypatch.setattr(tmux, "send_literal", typed)
    if by == "the stop":
        assert quit_choices.stop_agents().count == 5
    elif by == "the restart":
        assert len(quit_choices.restart_agents().brought.resumed) == 5
    else:
        for agent in crew.agents.values():
            tmux.die(agent.pane_id, sigterm)
    for where in (crew.fleet.alpha, crew.fleet.beta):
        fleet_service.list_agents(where)
    with store_session() as store:
        rows = [store.get_fleet_agent(agent.id) for agent in crew.agents.values()]
    assert {row.exit_status for row in rows if row is not None} == {sigterm}, "the premise"

    later = datetime.now(UTC) + revive.SHUTDOWN_TAIL + revive.AFTER * 2
    look = revive.look_for_killed(now=later, restart=restart, with_live=True)

    assert look.held is None, "the quit's hold has passed"
    if by == "outside rlx":
        assert sorted(asked) == sorted(agent.id for agent in crew.agents.values())
    else:
        assert asked == [] and look.revived == []
        with store_session() as store:
            live = [(row.project_id, row.label) for row in store.live_fleet_agents()]
        assert len(live) == (5 if by == "the restart" else 0) == len(set(live))


def _killed_from_outside(crew: Crew, tmux: FakeTmux, *roles: str) -> int:  # noqa: F811
    """The agents in ``roles`` ended by SIGTERM from outside rlx, and the listings record it:
    how many."""
    killed = [agent for agent in crew.agents.values() if agent.role in roles]
    for agent in killed:
        tmux.die(agent.pane_id, 128 + 15)
    for where in (crew.fleet.alpha, crew.fleet.beta):
        fleet_service.list_agents(where)
    return len(killed)


def _server_ends_or_runs_on(monkeypatch: pytest.MonkeyPatch, server: str) -> None:
    """``runs on``: this rlx runs in a window of its own server, which the stop leaves."""
    monkeypatch.setattr(quit_choices, "server_pid", lambda srv=None: None)
    if server == "runs on":

        def inside(*args: Any, **kwargs: Any) -> None:
            raise fleet_service.InsideTheFleet("… Nothing was touched: detach …")

        monkeypatch.setattr(fleet_service, "_refuse_from_inside", inside)


def _live() -> list[str]:
    with store_session() as store:
        return sorted(row.label for row in store.live_fleet_agents())


@pytest.mark.parametrize("server", ["ends", "runs on"])
@pytest.mark.parametrize("when", ["before its first restart", "between two restarts"])
def test_a_revive_under_way_as_the_stop_begins_starts_nothing_after_it(
    crew: Crew,
    tmux: FakeTmux,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    when: str,
    server: str,
) -> None:
    """Both coders were killed from outside rlx, and the revive's look is bringing them back
    when the person's *Quit rlx and stop agents* runs: before the look's first restart, or
    between its two. The look read the hold before the stop began. It reads it again before
    each restart, so nothing starts after the stop, whether rlx's server ends or runs on, and
    nothing runs once the stop is over."""
    from aisquare.services import revive

    assert _killed_from_outside(crew, tmux, "coder") == 2
    _server_ends_or_runs_on(monkeypatch, server)
    stops: list[quit_choices.Stopped] = []

    def stop() -> None:
        if not stops:
            stops.append(quit_choices.stop_agents())

    work_over = revive._work_over

    def stop_first(statuses: Any) -> Any:  # once the look has found them due
        if when == "before its first restart":
            stop()
        return work_over(statuses)

    def restart(*args: Any, **kwargs: Any) -> Any:
        receipt = fleet_service.restart(*args, **kwargs)
        if when == "between two restarts":
            stop()
        return receipt

    monkeypatch.setattr(revive, "_work_over", stop_first)
    look = revive.look_for_killed(
        now=datetime.now(UTC) + revive.AFTER * 2, restart=restart, with_live=True
    )

    assert stops and not stops[0].left, "the stop ran, and stopped everything it found"
    assert _live() == [], "nothing runs after the stop"
    assert look.back == (1 if when == "between two restarts" else 0)
    assert look.held == revive.SHUTDOWN_HOLD_WHY, "the stop's hold, read again"


@pytest.mark.parametrize("server", ["ends", "runs on"])
@pytest.mark.parametrize("met", ["its turn", "its end"])
def test_the_menu_bar_s_stop_beside_the_service_s_revive_leaves_nothing_running(
    crew: Crew,
    tmux: FakeTmux,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    met: str,
    server: str,
) -> None:
    """Two threads, as the service's revive and the person's menu bar run them: every agent but
    the managers was killed from outside rlx, and the stop begins once the look has brought the
    first back. The look's next restart meets the stop either as it has taken rlx's turn with
    no hold yet (``its turn``), or once it is over (``its end``). Either way nothing more
    starts, and nothing runs after the stop."""
    from aisquare.services import revive

    wait = 30.0
    assert _killed_from_outside(crew, tmux, "coder", "reviewer") == 3
    _server_ends_or_runs_on(monkeypatch, server)
    first_back, stop_met, look_over = threading.Event(), threading.Event(), threading.Event()
    hold = quit_choices._hold_the_revives

    def at_its_turn(*, ending: bool = False) -> None:
        if met == "its turn" and not stop_met.is_set():
            stop_met.set()
            look_over.wait(wait)  # the look's next restart, before this stop holds revives
        hold(ending=ending)

    def restart(*args: Any, **kwargs: Any) -> Any:
        receipt = fleet_service.restart(*args, **kwargs)
        if not first_back.is_set():
            first_back.set()
            stop_met.wait(wait)
        return receipt

    looks: list[Any] = []
    stops: list[quit_choices.Stopped] = []

    def service() -> None:
        try:
            moment = datetime.now(UTC) + revive.AFTER * 2
            looks.append(revive.look_for_killed(now=moment, restart=restart, with_live=True))
        finally:
            look_over.set()

    def menu_bar() -> None:
        try:
            if first_back.wait(wait):
                stops.append(quit_choices.stop_agents())
        finally:
            stop_met.set()

    monkeypatch.setattr(quit_choices, "_hold_the_revives", at_its_turn)
    threads = [threading.Thread(target=service), threading.Thread(target=menu_bar)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(wait * 4)
    assert not any(thread.is_alive() for thread in threads)

    assert stops and looks, "both ran"
    assert _live() == [], "nothing runs after the stop"
    assert looks[0].back == 1, "the first, before the stop: no more"
    turn = met == "its turn"
    assert looks[0].held == (revive.QUIT_WHY if turn else revive.SHUTDOWN_HOLD_WHY)


@pytest.mark.parametrize("server", ["ends", "runs on"])
def test_the_stop_s_own_hold_outlasts_the_minute_its_shutdown_leaves(
    crew: Crew,
    monkeypatch: pytest.MonkeyPatch,
    server: str,
) -> None:
    """The stop holds revives for longer than any stop takes, and ``fleet.shutdown``, which it
    runs, ends with its own minute's hold. That minute is not the stop's: once the shutdown and
    the server's end are behind it the hold still has more than a minute to go, and only the
    stop's own end leaves its minute's tail."""
    from aisquare.services import revive

    _server_ends_or_runs_on(monkeypatch, server)
    past_a_minute: list[bool] = []
    waiting_or_none = quit_choices._waiting_or_none

    def read_then(result: quit_choices.Stopped) -> Any:  # as the stop begins, and before its end
        with store_session() as store:
            later = datetime.now(UTC) + revive.SHUTDOWN_TAIL * 2
            past_a_minute.append(revive.revive_held(store, later) is not None)
        return waiting_or_none(result)

    monkeypatch.setattr(quit_choices, "_waiting_or_none", read_then)
    quit_choices.stop_agents()

    assert past_a_minute == [True, True]
    with store_session() as store:
        now = datetime.now(UTC)
        assert revive.revive_held(store, now) == revive.SHUTDOWN_HOLD_WHY
        assert revive.revive_held(store, now + revive.SHUTDOWN_TAIL * 2) is None, "its tail"


# --- Restart agents ------------------------------------------------------------------------------


def test_restart_agents_stops_every_agent_and_brings_each_back_on_a_new_server(
    crew: Crew,
    tmux: FakeTmux,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pids = iter([4101, 4202])
    monkeypatch.setattr(quit_choices, "server_pid", lambda srv=None: next(pids))
    assert tmux.started is None, "the premise: the fake's first server never says its start"

    restarted = quit_choices.restart_agents()

    assert restarted.stopped.count == 5 and len(restarted.brought.resumed) == 5
    assert restarted.stopped.server.state == "ended"
    assert tmux.running and tmux.started is not None, "ended, then a new one started"
    assert restarted.new_server and (restarted.old_pid, restarted.new_pid) == (4101, 4202)
    assert quit_choices.waiting() == (), "nobody left for the next start"
    for agent in crew.agents.values():
        where = crew.fleet.alpha if agent.project_id == crew.fleet.alpha.id else crew.fleet.beta
        assert _newest(where, agent.label).session_id == agent.session_id


def test_restart_agents_brings_back_those_a_quit_left_too(
    crew: Crew,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An app that stayed open while the menu bar's *Quit rlx and stop agents* ran: its
    *Restart agents* brings back the agents that quit stopped, not only the ones running."""
    monkeypatch.setattr(quit_choices, "server_pid", lambda srv=None: None)
    quit_choices.stop_agents()

    restarted = quit_choices.restart_agents()

    assert restarted.stopped.count == 0
    assert len(restarted.brought.resumed) == 5


# --- the server: rlx's alone ---------------------------------------------------------------------

_NEEDS_TMUX = pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed")

_BOXED_CLAUDE = """#!/bin/sh
echo "fake claude: $*"
printf '%s\\n' '{top}' '\u276f ' '{bottom}'
printf '  ? for shortcuts\\033[2A\\r\\033[2C'
read line
""".format(top=f"{'─' * 40} stand-in ─", bottom="─" * 50)
"""``claude_on_path``'s stand-in, at Claude Code's empty input box, the cursor on its prompt
row: a stop types its ``/exit`` only into a box it can read (GS1)."""


@pytest.fixture
def fence(no_real_fleet: Any) -> Iterator[live_tmux.Fence]:
    """A real tmux for this test alone: its own sockets, by path, whose servers end with it."""
    yield from live_tmux.fence_for(no_real_fleet.private).up()


def _server(name: str) -> TmuxServer:
    """A server beside rlx's, the person's say, on a socket of the test's own."""
    return TmuxServer(name, conf=Path(os.devnull))


@_NEEDS_TMUX
@pytest.mark.usefixtures("keychain_fake_for_children")
@pytest.mark.parametrize("door", ["the app", "the menu bar"])
def test_restart_agents_starts_a_new_tmux_server_with_the_right_environment(
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    fence: live_tmux.Fence,
    monkeypatch: pytest.MonkeyPatch,
    door: str,
) -> None:
    """From the app, the caller's now, never the old server's: a variable the old one held and
    the caller no longer has is gone. From the menu bar, whose own is the service's and bare,
    the one the agents had: behind a proxy every agent came back offline. An agent's marks and
    another home are never carried. The person's own server is untouched."""
    claude_on_path.write_text(_BOXED_CLAUDE, encoding="utf-8")
    real = fleet_service.server()
    mine = _server("mine")
    # The replacement's first line goes on its command line: nothing waits for its hooks.
    monkeypatch.setattr(fleet_service, "_started_since", lambda session_id, launched: True)
    mine.run("new-session", "-d", "-s", "work", "--", "sleep", "600")
    mine_pid = mine.run("display-message", "-p", "#{pid}").strip()
    token = 'line "one"\nQR1_BOTH=$no `trick` \\ two'
    monkeypatch.setenv("QR1_ONLY_THEIRS", token)
    monkeypatch.setenv("QR1_BOTH", "old")
    # Two agents, as a fleet has: one restarted in place keeps the server up for the other,
    # so only a stop of every agent and its server gives the new one a fresh environment.
    coders = [fleet_service.spawn(project, "coder", worktree=False).agent for _ in range(2)]
    for coder in coders:
        _until(
            lambda pane=coder.pane_id: "fake claude:" in "".join(real.capture(pane).lines),
            f"{coder.label}'s start",
        )
    assert real.whole_environment()["QR1_ONLY_THEIRS"] == token, "the premise"
    for name, value in (
        (orchestrator.FLEET_AGENT_ENV_VAR, "agt_old"),
        ("AISQUARE_LAUNCH_PID", "1"),
        ("AISQUARE_HOME", "/another/home"),
        ("TMUX_TMPDIR", "/another/place"),
    ):
        real.run("set-environment", "-g", name, value)
    monkeypatch.delenv("QR1_ONLY_THEIRS")
    monkeypatch.setenv("QR1_BOTH", "now")

    if door == "the app":
        restarted = quit_choices.restart_agents()
    else:
        restarted = quit_choices.restart_agents(carry_environment=True)

    assert restarted.stopped.server.state == "ended", restarted.lines()
    assert {agent.id for agent in restarted.stopped.paused} == {c.id for c in coders}
    assert restarted.brought.back == 2 and restarted.brought.failed == []
    assert restarted.new_server and restarted.new_pid != restarted.old_pid
    held = real.whole_environment()
    if door == "the app":
        assert "QR1_ONLY_THEIRS" not in held, "a fresh environment"
        assert held["QR1_BOTH"] == "now"
    else:
        assert held["QR1_ONLY_THEIRS"] == token, "carried over, every line of it"
        assert held["QR1_BOTH"] == "old"
    assert agent_marks.agent_marks_in(held) == ()
    assert held["AISQUARE_HOME"] == os.environ["AISQUARE_HOME"]
    assert held["TMUX_TMPDIR"] == os.environ["TMUX_TMPDIR"]
    for coder in coders:
        back = _newest(project, coder.label)
        assert back.id != coder.id and real.pane_facts(back.pane_id) is not None
    # The person's own server: the same process, its session still there.
    assert mine.run("display-message", "-p", "#{pid}").strip() == mine_pid
    assert mine.list_sessions() == ["work"]


@_NEEDS_TMUX
def test_a_session_rlx_did_not_make_keeps_its_server_and_is_named(
    fence: live_tmux.Fence,
) -> None:
    """On rlx's own socket, a session rlx did not make (a person's, opened by hand): the stop
    takes down the fleet's ``asq-`` session and leaves that one, and with it the server,
    saying so."""
    real = fleet_service.server()
    real.run("new-session", "-d", "-s", "asq-old", "--", "sleep", "600")
    real.run("new-session", "-d", "-s", "notes", "--", "sleep", "600")
    pid = quit_choices.server_pid()

    stopped = quit_choices.stop_agents()

    assert stopped.server.state == "left" and stopped.server.sessions == ("notes",)
    assert "notes" in stopped.server.said()
    assert real.list_sessions() == ["notes"] and quit_choices.server_pid() == pid


@_NEEDS_TMUX
def test_with_nothing_left_on_it_rlx_s_server_ends_and_another_runs_on(
    fence: live_tmux.Fence,
) -> None:
    real = fleet_service.server()
    other = _server("other")
    real.run("new-session", "-d", "-s", "asq-gone", "--", "sleep", "600")
    other.run("new-session", "-d", "-s", "asq-not-rlx-s", "--", "sleep", "600")

    stopped = quit_choices.stop_agents()

    assert stopped.server.state == "ended" and not real.answers()
    assert other.list_sessions() == ["asq-not-rlx-s"], "another server is never rlx's"
    none = quit_choices.stop_agents()
    assert none.server.state == "none" and none.lines() == [
        "no agent was running",
        "rlx's tmux server was not running",
    ]


def test_with_no_tmux_nothing_is_stopped_and_the_menu_says_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windows, or a machine with no tmux: rlx runs no agents, and the choices say so."""
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(shutil, "which", lambda name, *args, **kwargs: None)

    plan = quit_choices.plan()
    stopped = quit_choices.stop_agents()

    assert plan.no_tmux is not None and plan.agents == 0
    assert stopped.server.state == "no-tmux" and stopped.count == 0


def _until(condition: Any, what: str, seconds: float = 60.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() >= deadline:
            raise AssertionError(f"{what}: not within {seconds} s")
        time.sleep(0.1)


# --- the menu bar --------------------------------------------------------------------------------


def _status(
    agents: list[str], projects: int | None = None, to_restart: tuple[int, int] | None = None
) -> dict[str, Any]:
    part: dict[str, Any] = {"agents": agents, "agents_running": len(agents)}
    if projects is not None:
        part["projects_running"] = projects
    if to_restart is not None:
        part["agents_to_restart"], part["projects_to_restart"] = to_restart
    return {"parts": {"tray": part}}


def test_the_menu_bar_has_the_three_choices_in_order() -> None:
    rows = menu_items(summary_of(_status(["coder-1 (a)", "manager (b)"], 2)), ask_in_menu=False)

    assert [(row.label, row.action) for row in rows[:5]] == [
        ("Open rlx", tray.OPEN),
        ("Restart rlx", tray.RESTART),
        ("Quit rlx…", QUIT),
        ("Quit rlx and stop agents…", QUIT_AND_STOP),
        ("Restart agents…", RESTART_AGENTS),
    ]


def test_the_menu_bar_asks_the_app_s_question_with_its_counts() -> None:
    summary = summary_of(_status(["coder-1 (a)", "reviewer (a)", "manager (b)"], 2))

    stop = tray.question_for(QUIT_AND_STOP, summary)
    restart = tray.question_for(RESTART_AGENTS, summary)

    assert stop.title == "Stop 3 agents in 2 projects and quit rlx?"
    assert stop.title == quit_words.stop_question(3, 2), "the app's own line"
    assert stop.button == "Stop agents and quit rlx"
    assert restart.title == "Restart 3 agents in 2 projects?" and restart.button == "Restart agents"
    assert tray.question_for(QUIT, summary).title == "Quit rlx?"
    # The service stays off after it, as after Quit rlx, which says so too.
    assert stop.detail.endswith(quit_words.SERVICE_STAYS_OFF)
    assert "service stays off until you start it" in stop.detail
    assert "service" not in restart.detail, "a restart leaves it running"
    # From here the old server's environment is carried over: no promise of a fresh one.
    assert "with the environment it had. For a fresh one, restart them in rlx" in restart.detail
    assert "with a fresh environment" in quit_words.RESTART_DETAIL, "the app's own"


def test_on_linux_each_asks_in_a_submenu_with_its_count() -> None:
    rows = menu_items(summary_of(_status(["coder-1 (a)"], 1)), ask_in_menu=True)

    stop, restart = rows[3], rows[4]
    assert stop.action is None and [(c.label, c.action) for c in stop.children] == [
        ("Stop 1 agent in 1 project and quit rlx?", None),
        (quit_words.SERVICE_STAYS_OFF, None),
        ("Stop agents and quit rlx now", QUIT_AND_STOP_NOW),
    ]
    assert [(c.label, c.action) for c in restart.children] == [
        ("Restart 1 agent in 1 project?", None),
        ("Restart agents now", RESTART_AGENTS_NOW),
    ]


@pytest.fixture
def handed(tray_seams: None, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """What the menu bar hands a detached rlx, recorded."""
    seen: list[list[str]] = []
    monkeypatch.setattr(tray, "_spawn_rlx", lambda args: seen.append(list(args)))
    return seen


def _tray(agents: list[str], projects: int) -> tray.Tray:
    """The menu bar's own half, its stop or restart of every agent run in place."""
    return tray.Tray(read_status=lambda: _status(agents, projects), quit_worker=lambda run: run())


@dataclass
class Called:
    stop: int = 0
    restart: int = 0


@pytest.fixture
def called(monkeypatch: pytest.MonkeyPatch) -> Called:
    """``quit_choices.stop_agents`` and ``restart_agents``, recorded: the very functions the
    app's *Quit…* menu calls (``tests/test_ui_quit_menu.py``), never stand-ins of their own."""
    seen = Called()

    def stop(**kwargs: Any) -> quit_choices.Stopped:
        seen.stop += 1
        return quit_choices.Stopped()

    def restart(**kwargs: Any) -> quit_choices.Restarted:
        seen.restart += 1
        return quit_choices.Restarted(quit_choices.Stopped(), quit_choices.BroughtBack())

    monkeypatch.setattr(quit_choices, "stop_agents", stop)
    monkeypatch.setattr(quit_choices, "restart_agents", restart)
    return seen


def test_the_menu_bar_runs_the_app_s_own_functions_in_its_own_process(
    handed: list[list[str]], called: Called
) -> None:
    """Each yes runs what the app runs, in the tray's process: no command of rlx's CLI is
    handed either. *Quit rlx and stop agents* then stops the service as *Quit rlx* does."""
    shown = _tray(["coder-1 (a)"], 1)

    for action in (QUIT_AND_STOP, RESTART_AGENTS):  # the backend asks first: nothing here
        shown.act(action)
    assert (called.stop, called.restart, handed) == (0, 0, [])
    shown.act(QUIT_AND_STOP_NOW)
    assert (called.stop, called.restart) == (1, 0)
    assert handed == [["service", "stop"]], "then the service, as Quit rlx stops it"
    shown.act(RESTART_AGENTS_NOW)
    assert (called.stop, called.restart) == (1, 1)
    assert handed == [["service", "stop"]], "a restart leaves the service running"
    shown.act(QUIT_NOW)
    assert handed == [["service", "stop"], ["service", "stop"]]
    assert shown.error is None


class _Held:
    """The tray's work in a thread of its own, held halfway until the test lets it go."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, handed: list[list[str]]) -> None:
        self.halfway, self.go_on, self.done = (threading.Event() for _ in range(3))
        self.runs: list[str] = []
        self.handed = handed
        monkeypatch.setattr(quit_choices, "stop_agents", self._stop)
        monkeypatch.setattr(quit_choices, "restart_agents", self._restart)

    def _work(self, what: str, on_step: Any) -> None:
        self.runs.append(what)
        on_step(quit_choices.Progress(3, 8))
        self.halfway.set()
        assert self.go_on.wait(10)

    def _stop(self, *, on_step: Any) -> quit_choices.Stopped:
        self._work("stop", on_step)
        return quit_choices.Stopped()

    def _restart(self, *, on_step: Any, carry_environment: bool) -> quit_choices.Restarted:
        assert carry_environment, "the service's own environment is bare: the agents keep theirs"
        self._work("restart", on_step)
        return quit_choices.Restarted(quit_choices.Stopped(), quit_choices.BroughtBack())

    def tray(self, platform: str) -> tray.Tray:
        def in_a_thread(work: Any) -> None:
            def then_done() -> None:
                work()
                self.done.set()

            threading.Thread(target=then_done, daemon=True).start()

        return tray.Tray(
            platform=platform,
            read_status=lambda: _status(["coder-1 (a)"], 1),
            quit_worker=in_a_thread,
        )


@pytest.mark.parametrize("platform", ["darwin", "linux"])
@pytest.mark.parametrize("first", [QUIT_AND_STOP_NOW, RESTART_AGENTS_NOW], ids=["stop", "restart"])
def test_the_menu_bar_runs_one_at_a_time_shows_how_far_and_is_not_cut_short(
    handed: list[list[str]], monkeypatch: pytest.MonkeyPatch, first: str, platform: str
) -> None:
    """While a stop or restart runs, the menu says how far it is and greys what would start a
    second or end this process under it (*Restart rlx*, *Quit rlx*: the service takes the tray
    with it). A click the menu had not greyed yet is refused, saying so."""
    held = _Held(monkeypatch, handed)
    shown = held.tray(platform)
    before = shown.items()

    shown.act(first)
    assert held.halfway.wait(10)
    rows = shown.items()

    assert [row.label for row in rows[:5]] == [row.label for row in before[:5]]
    assert [(row.action, row.children) for row in rows[1:5]] == [(None, ())] * 4
    assert rows[0].action == tray.OPEN, "Open rlx is always there"
    assert rows[5].label == "3 of 8 agents stopped", "under the rows it greys"
    for second in (RESTART_AGENTS_NOW, QUIT_AND_STOP_NOW, QUIT_NOW, tray.RESTART):
        shown.act(second)
        assert shown.error == (
            "rlx is already stopping or restarting the agents: wait until it's done "
            "(3 of 8 agents stopped)."
        ), second
    assert len(held.runs) == 1 and handed == [], "nothing else began, the service runs on"

    held.go_on.set()
    assert held.done.wait(10)
    assert shown.working is None
    assert handed == ([["service", "stop"]] if first == QUIT_AND_STOP_NOW else [])
    after = shown.items()
    assert [(row.action, row.children) for row in after[:5]] == [
        (row.action, row.children) for row in before[:5]
    ]


def test_the_menu_bar_s_question_counts_now_not_as_the_service_last_did() -> None:
    """The service's count is up to half a minute old: right after it started, the question
    said no agent was running, and its yes stopped six."""
    stale = _status([], 0, (0, 0))
    now = service_tray.Counted(["coder-1 (a)", "manager (b)"], 2, (3, 2))
    mac = tray.Tray(platform="darwin", read_status=lambda: stale, count_now=lambda: now)

    assert mac.question_for(QUIT_AND_STOP).title == "Stop 2 agents in 2 projects and quit rlx?"
    assert mac.question_for(RESTART_AGENTS).title == "Restart 3 agents in 2 projects?"
    assert "coder-1 (a) and manager (b) keep running" in mac.question_for(QUIT).detail

    linux = tray.Tray(platform="linux", read_status=lambda: stale, count_now=lambda: now)
    rows = linux.items()
    assert rows[3].children[0].label == "Stop 2 agents in 2 projects and quit rlx?"
    assert rows[4].children[0].label == "Restart 3 agents in 2 projects?"

    def broken() -> Any:
        raise OSError("the store is locked")

    linux.count_now = broken
    assert linux.items()[4].children[0].label.startswith("No agent is running"), "the last count"


def test_the_menu_bar_s_process_counts_the_fleet_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    shown: list[tray.Tray] = []

    class Backend:
        def run(self, item: tray.Tray) -> int:
            shown.append(item)
            return 0

    assert tray.run_tray(backend=Backend()) == 0
    assert shown[0].count_now is service_tray.running_agents


def test_the_menu_bar_takes_a_second_job_once_a_failed_one_has_ended(
    handed: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(**kwargs: Any) -> Any:
        raise RuntimeError("the store is locked")

    monkeypatch.setattr(quit_choices, "restart_agents", broken)
    shown = _tray(["coder-1 (a)"], 1)

    shown.act(RESTART_AGENTS_NOW)
    assert shown.error == "Could not restart the agents: the store is locked"
    assert shown.working is None
    shown.quit_worker = lambda work: (_ for _ in ()).throw(RuntimeError("no thread"))
    with pytest.raises(RuntimeError, match="no thread"):
        shown.act(RESTART_AGENTS_NOW)
    assert shown.working is None


def test_the_menu_bar_names_an_agent_it_could_not_stop_and_rlx_does_not_quit(
    handed: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Quitting would leave that agent running with nobody told, and no menu to say so."""

    def stop(**kwargs: Any) -> quit_choices.Stopped:
        return quit_choices.Stopped(
            failed=[("coder-1 (a)", "tmux did not answer")],
            left=[("reviewer", "its pane is still alive")],
        )

    monkeypatch.setattr(quit_choices, "stop_agents", stop)
    shown = _tray(["coder-1 (a)"], 1)

    shown.act(QUIT_AND_STOP_NOW)

    assert handed == [], "the service runs on"
    assert shown.error == (
        "Not stopped, so rlx did not quit: coder-1 (a): tmux did not answer; "
        "reviewer: its pane is still alive"
    )
    assert shown.items()[-1].label == shown.error


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_over_ssh_the_menu_bar_greys_restart_agents_with_the_reason(
    monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    monkeypatch.setattr(login_session, "remote_session", lambda: True)
    shown = tray.Tray(platform=platform, read_status=lambda: _status(["coder-1 (a)"], 1))

    rows = shown.items()

    assert (rows[4].label, rows[4].action, rows[4].children) == ("Restart agents…", None, ())
    assert rows[5].label == quit_words.RESTART_OVER_SSH, "under the row it greys"
    assert rows[3].action or rows[3].children, "the quit works there"


def test_the_menu_bar_runs_them_off_its_menu_s_thread() -> None:
    """Each agent takes seconds to stop and come back: the menu never waits on them."""
    ran = threading.Event()
    where: list[str] = []

    def work() -> None:
        where.append(threading.current_thread().name)
        ran.set()

    tray.Tray().quit_worker(work)

    assert ran.wait(10) and where == ["tray-quit-choices"]


def test_the_menu_bar_s_quit_and_stop_stops_every_agent_then_the_service(
    crew: Crew, handed: list[list[str]]
) -> None:
    """The real stop, run by the tray: every agent paused and on the list for the next start,
    rlx's tmux server ended, then the service stopped."""
    shown = _tray(["coder-1 (a)"], 2)

    shown.act(QUIT_AND_STOP_NOW)

    assert shown.error is None
    ids = {agent.id for agent in crew.agents.values()}
    assert {kept.agent_id for kept in quit_choices.waiting()} == ids
    assert all(_row(agent_id).paused_at is not None for agent_id in ids)
    assert handed == [["service", "stop"]]


@pytest.mark.parametrize(
    ("state", "said"),
    [
        ("left", "rlx's tmux server keeps running: it holds sessions rlx did not stop (mine)."),
        ("unknown", "rlx's tmux server could not be asked (no answer)."),
        ("ended", None),
    ],
)
def test_the_menu_bar_says_the_old_server_runs_on(
    handed: list[list[str]], monkeypatch: pytest.MonkeyPatch, state: Any, said: str | None
) -> None:
    """As the app does. After a restart, on its menu: nothing of that server is new. After a
    quit, on the desktop: this menu goes with the service, which a session of the person's is
    no reason to keep."""
    server = quit_choices.ServerEnd(
        state,
        sessions=("mine",) if state == "left" else (),
        detail="no answer" if state == "unknown" else None,
    )
    stopped = quit_choices.Stopped(server=server)
    restarted = quit_choices.Restarted(stopped, quit_choices.BroughtBack())
    monkeypatch.setattr(quit_choices, "stop_agents", lambda **_: stopped)
    monkeypatch.setattr(quit_choices, "restart_agents", lambda **_: restarted)
    shown: list[tuple[str, str, int]] = []

    def on_the_desktop(text: str, *, title: str) -> bool:
        shown.append((title, text, len(handed)))
        return True

    monkeypatch.setattr(app_entry, "say_on_the_desktop", on_the_desktop)
    menu = _tray(["coder-1 (a)"], 1)

    menu.act(RESTART_AGENTS_NOW)
    assert menu.error == (None if said is None else f"Restart agents: {said}")
    assert shown == [] and handed == []

    menu.act(QUIT_AND_STOP_NOW)
    assert handed == [["service", "stop"]] and menu.error is None
    assert shown == ([] if said is None else [("The agents stopped, and rlx quit", said, 1)])


def test_the_menu_bar_says_an_agent_the_restart_could_not_bring_back(
    handed: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def restart(**kwargs: Any) -> quit_choices.Restarted:
        brought = quit_choices.BroughtBack(
            resumed=["manager (a)"], failed=[("coder-1 (a)", "the Mac is low on memory")]
        )
        return quit_choices.Restarted(quit_choices.Stopped(), brought)

    monkeypatch.setattr(quit_choices, "restart_agents", restart)
    shown = _tray(["coder-1 (a)"], 1)

    shown.act(RESTART_AGENTS_NOW)

    assert handed == [] and shown.error == (
        "Restart agents: coder-1 (a): the Mac is low on memory. "
        "It stays paused: Resume agents starts it again, and so does rlx's next start."
    )


def test_the_service_counts_the_projects_for_the_menu_bar() -> None:
    from tests.test_tray import Spawner, _part

    counted = service_tray.Counted(["coder-1 (a)", "manager (b)"], 2, (5, 3))
    health = _part(Spawner(), agents=lambda: counted).tick_part()

    assert health.extra is not None and health.extra["projects_running"] == 2
    summary = summary_of({"parts": {"tray": health.extra}})
    assert summary.projects == 2 and summary.to_restart == (5, 3)
    assert tray.question_for(QUIT_AND_STOP, summary).title.startswith("Stop 2 agents in 2 projects")
    assert tray.question_for(RESTART_AGENTS, summary).title == "Restart 5 agents in 3 projects?", (
        "those a quit stopped come back with the running ones"
    )


def test_after_the_app_s_quit_the_menu_bar_s_restart_counts_who_waits(
    crew: Crew, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It said "No agent is running: nothing to restart.", and its yes then brought back all
    five. The service's own lister, over the real store: one agent started since, and the four
    others still waiting, one in the same project."""
    from aisquare.services import lifecycle

    monkeypatch.setattr(lifecycle, "_may_run", lambda row, reads=None: "answers")
    assert service_tray.running_agents()[1:] == (2, (5, 2))
    quit_choices.stop_agents()

    counted = service_tray.running_agents()

    assert tuple(counted) == ([], 0, (5, 2))
    summary = summary_of(_status(counted.agents, counted.projects, counted.to_restart))
    title = tray.question_for(RESTART_AGENTS, summary).title
    assert title == "Restart 5 agents in 2 projects?" == quit_choices.plan().restart_question()
    fleet_service.restart(crew.fleet.alpha, crew.reviewer.label, agent_id=crew.reviewer.id)
    assert service_tray.running_agents()[1:] == (1, (5, 2))


# --- for people only -----------------------------------------------------------------------------


def test_the_guard_reads_every_mark_rlx_puts_on_an_agent(
    crew: Crew,
    tmux: FakeTmux,  # noqa: F811
) -> None:
    """Every fleet window the crew runs in is an agent's to the guard (its ``-e`` pairs), and
    each mark an ``aisquare launch`` sets, and each agent's own, is one it reads. A blank one,
    as a window's ``AISQUARE_LAUNCH_ID`` is until its launch sets it, is no mark."""
    windows = [entry["env"] for entry in tmux.spawned]
    assert len(windows) == len(crew.agents), "the premise: a window per agent"
    for env in windows:
        assert isinstance(env, dict)
        assert orchestrator.FLEET_AGENT_ENV_VAR in agent_marks.agent_marks_in(env), env
    launch = {
        "AISQUARE_LAUNCH_ID",
        spawn.LAUNCH_AGENT_ENV,
        spawn.LAUNCH_PID_ENV,
        spawn.AGENT_TREE_ENV,
        spawn.MANAGER_DIR_ENV,
        spawn.OUTER_TMPDIR_ENV,
        spawn.TMP_KEY_ENV,
    }
    assert launch | set(spawn.agent_identity_env_vars()) <= set(agent_marks.every_mark())
    assert {"CLAUDECODE", "CODEX_THREAD_ID"} <= set(agent_marks.every_mark())
    assert agent_marks.agent_marks_in({orchestrator.FLEET_AGENT_ENV_VAR: " "}) == ()
    assert agent_marks.agent_marks_in({}) == () and quit_choices.people_only_line({}) is None


@pytest.mark.parametrize("choice", ["stop", "restart"])
def test_an_agent_is_refused_both_with_nothing_stopped(
    crew: Crew,
    tmux: FakeTmux,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    choice: str,
) -> None:
    """From an agent's environment, each of its marks alone: refused in plain words before
    anything is read or stopped. The plan says so for the app's menu, and still counts."""
    run = quit_choices.stop_agents if choice == "stop" else quit_choices.restart_agents
    monkeypatch.setattr(quit_choices, "server_pid", lambda srv=None: None)
    typed = list(tmux.typed)
    for mark in agent_marks.every_mark():
        monkeypatch.setenv(mark, "set-by-an-agent")
        with pytest.raises(quit_choices.PeopleOnly) as refused:
            run()
        assert refused.value.marks == (mark,), mark
        assert str(refused.value) == quit_words.PEOPLE_ONLY
        monkeypatch.delenv(mark)
    assert quit_words.PEOPLE_ONLY == (
        "Quit rlx and stop agents and Restart agents are for people: "
        "rlx doesn't let an agent stop every agent."
    )
    monkeypatch.setenv(orchestrator.FLEET_AGENT_ENV_VAR, "agt_of_another_project")
    plan = quit_choices.plan()
    assert plan.refused == quit_words.PEOPLE_ONLY and plan.agents == 5
    # Nothing stopped: no /exit typed, every row live, the server up, nobody written down.
    assert tmux.typed == typed and tmux.running
    for agent in crew.agents.values():
        row = _row(agent.id)
        assert row.ended_at is None and row.paused_at is None, agent.label
    assert quit_choices.waiting() == ()
    assert _task(crew.review).claimed_by == crew.reviewer.session_id


def test_the_menu_bar_refuses_an_agent_with_nothing_stopped(
    crew: Crew,
    tmux: FakeTmux,  # noqa: F811
    handed: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tray's own yes from an agent's environment (a process Claude Code started): the
    plain line is the menu's next, nothing stops, and the service is not stopped."""
    monkeypatch.setenv("CLAUDECODE", "1")
    shown = _tray(["coder-1 (a)"], 2)
    typed = list(tmux.typed)

    shown.act(QUIT_AND_STOP_NOW)
    assert shown.error == quit_words.PEOPLE_ONLY
    shown.act(RESTART_AGENTS_NOW)
    assert shown.error == quit_words.PEOPLE_ONLY

    assert handed == [], "the service runs on"
    assert tmux.typed == typed and tmux.running and quit_choices.waiting() == ()
    assert all(_row(agent.id).ended_at is None for agent in crew.agents.values())


def _agent_s_shell() -> dict[str, str]:
    shell = {mark: "set-by-an-agent" for mark in agent_marks.every_mark()}
    return {
        **shell,
        "PATH": "/usr/bin:/bin",
        "AISQUARE_HOME": "/a/home",
        "TMPDIR": "/the/agent/s/own",
        spawn.OUTER_TMPDIR_ENV: "/the/person/s",
    }


def test_the_login_item_s_service_carries_no_agent_mark() -> None:
    """The tray is the service's child, and the service runs with what its login item gives it
    (``service_login.service_env``): installed from an agent's own shell, that is none of the
    agent's marks, so the menu bar is never refused."""
    from aisquare.services import service_login

    env = service_login.service_env(_agent_s_shell())

    assert env.get("PATH") == "/usr/bin:/bin", "the premise: it carries what it should"
    assert agent_marks.agent_marks_in(env) == ()


@pytest.mark.usefixtures("real_service")
def test_a_service_an_agent_s_shell_starts_is_a_person_s(monkeypatch: pytest.MonkeyPatch) -> None:
    """``rlx service start`` from an agent's pane, with no login item: the service kept the
    agent's marks, and so did its menu bar, where a person's click was refused as an agent's.
    Nothing is started here: the process it would start is recorded."""
    from aisquare.services import service_host

    started: list[dict[str, str]] = []

    def recorded(argv: Any, **kwargs: Any) -> Any:
        started.append(kwargs["env"])
        return SimpleNamespace(poll=lambda: 0)

    monkeypatch.setattr(subprocess, "Popen", recorded)
    for name, value in _agent_s_shell().items():
        monkeypatch.setenv(name, value)
    assert agent_marks.agent_marks_in() == agent_marks.every_mark(), "the premise"

    with open(os.devnull, "ab") as out:
        service_host._spawn_service(["rlx", "service", "run"], out)

    (env,) = started
    assert agent_marks.agent_marks_in(env) == ()
    assert (env["PATH"], env["AISQUARE_HOME"]) == ("/usr/bin:/bin", "/a/home")
    assert env["TMPDIR"] == "/the/person/s", "the agent's own goes when the agent ends"


def test_the_menu_bar_s_process_is_a_person_s_whoever_ran_the_service() -> None:
    """``rlx service run`` by hand in an agent's shell: the marks stop at its tray."""
    from tests.test_tray import Spawner, _part

    spawner = Spawner()
    _part(spawner, session=_agent_s_shell).tick_part()

    (env,) = spawner.env
    assert agent_marks.agent_marks_in(env) == () and env["AISQUARE_HOME"] == "/a/home"
    persons = {"PATH": "/usr/bin", "AISQUARE_ROLE": "coder", "ANYTHING": "theirs"}
    assert agent_marks.persons_env(persons) == persons, "a person's shell is handed on as it is"


def test_the_service_is_in_no_pane_whoever_s_shell_started_it() -> None:
    """``TMUX`` outlives the pane it was set in: kept, it told the shutdown that the menu bar
    ran inside the very server it was to end (review of #985)."""
    from aisquare.services import service_login

    pane = {"TMUX": "/private/tmp/tmux-501/asq,12,0", "TMUX_PANE": "%3"}

    for shell in (_agent_s_shell(), {"PATH": "/usr/bin"}):
        assert {"TMUX", "TMUX_PANE"}.isdisjoint(agent_marks.persons_env({**shell, **pane}))
        assert {"TMUX", "TMUX_PANE"}.isdisjoint(service_login.service_env({**shell, **pane}))


def _every_command(command: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[Any, Any]]:
    """Every command under ``command`` (typer's own click), with its path of names."""
    yield path, command
    for name, sub in (getattr(command, "commands", None) or {}).items():
        yield from _every_command(sub, (*path, name))


def _imports_quit_choices(node: ast.AST) -> bool:
    """Whether ``node`` imports ``services.quit_choices``, in any of the forms Python has."""
    if isinstance(node, ast.ImportFrom):
        return node.module == "aisquare.services.quit_choices" or (
            node.module == "aisquare.services"
            and any(alias.name == "quit_choices" for alias in node.names)
        )
    if isinstance(node, ast.Import):
        return any(alias.name == "aisquare.services.quit_choices" for alias in node.names)
    return False


SRC = Path(quit_choices.__file__).resolve().parents[1]
"""``src/aisquare``."""
STOPPERS = {"stop_agents", "restart_agents"}


def test_no_agent_path_reaches_the_stop_or_restart_of_every_agent() -> None:
    """No command of the CLI (``rlx``, ``aisquare``: one app, the board's ``task`` and ``note``
    and ``fleet tell`` among it) is one or takes an option for one, nor says one in its help;
    no board word names one; no environment variable asks for one; and the only places in the
    source that call them are the app's *Quit…* menu and the menu bar's own process."""
    root = typer.main.get_command(app)
    commands = list(_every_command(root))
    reached = {path for path, _ in commands}
    assert {("fleet", "tell"), ("task", "claim"), ("note",), ("service", "stop")} <= reached, (
        "the scan reaches the agents' commands"
    )
    said = (quit_words.QUIT_AND_STOP.lower(), quit_words.RESTART_AGENTS.lower())
    for path, command in commands:
        assert not {"stop-agents", "restart-agents"} & set(path), path
        helped = " ".join(
            [command.help or "", *((getattr(p, "help", "") or "") for p in command.params)]
        ).lower()
        assert not [words for words in said if words in helped], (path, helped)
        for param in command.params:
            named = " ".join([param.name or "", *getattr(param, "opts", ())]).lower()
            assert "stop-agents" not in named and "restart-agents" not in named, (path, named)
    words = (*board_words.COMMAND_PAIRS, *board_words.HYPHENATED_COMMANDS)
    assert not [word for word in words if "stop-agents" in word or "restart-agents" in word]
    importers: set[str] = set()
    callers: set[str] = set()
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        where = path.relative_to(SRC).as_posix()
        assert not re.search(
            r"(environ|getenv)[^\n]*(STOP_AGENTS|RESTART_AGENTS|QUIT_AND_STOP)", text
        ), where
        for node in ast.walk(ast.parse(text)):
            if _imports_quit_choices(node):
                importers.add(where)
            elif (
                isinstance(node, ast.Attribute)
                and node.attr in STOPPERS
                and isinstance(node.value, ast.Name)
                and node.value.id == "quit_choices"
            ):
                callers.add(where)
    assert importers == {"cli/ui/app.py", "cli/ui/quit_menu.py", "services/tray.py"}, importers
    assert callers == {"cli/ui/quit_menu.py", "services/tray.py"}, callers
    # And there they are the menu's two workers and the tray's two yeses.
    menu = (SRC / "cli" / "ui" / "quit_menu.py").read_text(encoding="utf-8")
    assert "quit_choices.stop_agents, on_step=shown.heard),\n        name=STOP_WORKER" in menu
    restarts = "quit_choices.restart_agents, on_step=shown.heard),\n        name=RESTART_WORKER"
    assert restarts in menu
