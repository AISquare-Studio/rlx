"""Quit rlx with or without its agents, and restart the agents (QR1): the service and the menu
bar.

The owner: there was no way to quit rlx AND its tmux server so both came back at the next
start, short of a reboot. ``services.quit_choices``
is that way: *Quit rlx and stop agents* pauses every running agent (its ``/exit`` as ``fleet
stop`` types it, its claims, worktree and session kept), shuts the fleet down for what is left,
sees rlx's tmux server end and writes every agent down; the next start brings each back,
resumed. *Restart agents* does both at once, on a NEW tmux server.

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
import os
import re
import shutil
import sys
import time
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import typer

from aisquare.cli.app import app
from aisquare.core import orchestrator, spawn
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxError, TmuxServer
from aisquare.models import FleetAgent, ProjectInfo, TeamTask
from aisquare.services import board_words, quit_choices, quit_words, service_tray, tray
from aisquare.services import fleet as fleet_service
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
def crew(fleet: Fleet, tmux: FakeTmux, tmp_path: Path) -> Crew:  # noqa: F811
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

    brought = quit_choices.take_and_bring_back()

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
    assert quit_choices.take() == (), "one start takes the record"
    assert quit_choices.take_and_bring_back() is None


def test_a_record_older_than_a_restart_all_reaches_brings_nothing_back(crew: Crew) -> None:
    long_ago = datetime.now(UTC) - quit_choices.BRING_BACK_KEEPS - quit_choices.BRING_BACK_KEEPS
    quit_choices.stop_agents(now=long_ago)

    assert quit_choices.waiting() == ()
    assert quit_choices.take_and_bring_back() is None


def test_an_agent_whose_pause_was_ended_since_is_left(crew: Crew) -> None:
    """A person who stopped a paused agent meant it: the bring-back leaves it."""
    quit_choices.stop_agents()
    key = next(k for k in crew.agents if k.startswith("beta/") and k != "beta/manager")
    coder = crew.agents[key]
    with store_session() as store:
        store.mark_fleet_agent_stopped(coder.id)  # `fleet stop` of the paused row

    brought = quit_choices.take_and_bring_back()

    assert brought is not None
    assert [who for who, _ in brought.left] == [f"{coder.label} (beta)"]
    assert len(brought.resumed) == 4


# --- no revive meanwhile -------------------------------------------------------------------------


@pytest.mark.parametrize("choice", ["stop", "restart"])
def test_no_killed_agent_is_revived_while_the_agents_stop(
    crew: Crew,
    tmux: FakeTmux,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    choice: str,
) -> None:
    """rlx's revive of an agent killed from outside (PK1's ``services.revive``, a stand-in
    here) is held before the first agent is told to exit, and for its minute's tail once all
    have stopped. An agent that is refused the stop holds nothing."""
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

    assert held == [("shutting down", 600.0, False), ("shutting down", 60.0, True)]


def test_the_revive_of_this_rlx_is_held_once_the_agents_have_stopped(crew: Crew) -> None:
    """The same against ``services.revive`` itself, so its names cannot drift from these."""
    revive = pytest.importorskip("aisquare.services.revive", reason="PK1's revive is not in yet")

    quit_choices.stop_agents()

    with store_session() as store:
        now = datetime.now(UTC)
        assert revive.revive_held(store, now) == revive.SHUTDOWN_HOLD_WHY
        assert revive.revive_held(store, now + revive.SHUTDOWN_TAIL * 2) is None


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


@pytest.fixture
def scratch_sockets() -> Iterator[Path]:
    """A folder for this test's own tmux sockets (``-S``), under the private ``TMUX_TMPDIR``
    ``no_real_fleet`` gives the test: short, and never the owner's."""
    base = Path(os.environ["TMUX_TMPDIR"]) / "qr1"
    base.mkdir()
    yield base


def _server(path: Path) -> TmuxServer:
    return TmuxServer(path.name, conf=Path(os.devnull)).at(path)


def _kill(*servers: TmuxServer) -> None:
    for srv in servers:
        with suppress(TmuxError):
            srv.run("kill-server")


@_NEEDS_TMUX
@pytest.mark.usefixtures("keychain_fake_for_children")
def test_restart_agents_starts_a_new_tmux_server_with_a_fresh_environment(
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    scratch_sockets: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The agents' new server takes its environment from the caller now, never from the old
    server. A variable the old server held and the caller no longer has is gone;
    the person's own server, and its session, are untouched."""
    real = TmuxServer("asq").at(scratch_sockets / "rlx")
    mine = _server(scratch_sockets / "mine")
    monkeypatch.setattr(fleet_service, "server", lambda config=None: real)
    # The replacement's first line goes on its command line: nothing waits for its hooks.
    monkeypatch.setattr(fleet_service, "_started_since", lambda session_id, launched: True)
    try:
        mine.run("new-session", "-d", "-s", "work", "--", "sleep", "600")
        mine_pid = mine.run("display-message", "-p", "#{pid}").strip()
        monkeypatch.setenv("QR1_STALE", "from-the-old-server")
        # Two agents, as a fleet has: one restarted in place keeps the server up for the other,
        # so only a stop of every agent and its server gives the new one a fresh environment.
        coders = [fleet_service.spawn(project, "coder", worktree=False).agent for _ in range(2)]
        for coder in coders:
            _until(
                lambda pane=coder.pane_id: "fake claude:" in "".join(real.capture(pane).lines),
                f"{coder.label}'s start",
            )
        assert real.global_environment("QR1_STALE") == "from-the-old-server", "the premise"
        monkeypatch.delenv("QR1_STALE")

        restarted = quit_choices.restart_agents()

        assert restarted.stopped.server.state == "ended", restarted.lines()
        assert {agent.id for agent in restarted.stopped.paused} == {c.id for c in coders}
        assert restarted.brought.back == 2 and restarted.brought.failed == []
        assert restarted.new_server and restarted.new_pid != restarted.old_pid
        assert real.global_environment("QR1_STALE") is None, "a fresh environment"
        for coder in coders:
            back = _newest(project, coder.label)
            assert back.id != coder.id and real.pane_facts(back.pane_id) is not None
        # The person's own server: the same process, its session still there.
        assert mine.run("display-message", "-p", "#{pid}").strip() == mine_pid
        assert mine.list_sessions() == ["work"]
    finally:
        _kill(real, mine)


@_NEEDS_TMUX
def test_a_session_rlx_did_not_make_keeps_its_server_and_is_named(
    scratch_sockets: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """On rlx's own socket, a session rlx did not make (a person's, opened by hand): the stop
    takes down the fleet's ``asq-`` session and leaves that one, and with it the server,
    saying so."""
    real = TmuxServer("asq").at(scratch_sockets / "rlx")
    monkeypatch.setattr(fleet_service, "server", lambda config=None: real)
    try:
        real.run("new-session", "-d", "-s", "asq-old", "--", "sleep", "600")
        real.run("new-session", "-d", "-s", "notes", "--", "sleep", "600")
        pid = quit_choices.server_pid()

        stopped = quit_choices.stop_agents()

        assert stopped.server.state == "left" and stopped.server.sessions == ("notes",)
        assert "notes" in stopped.server.said()
        assert real.list_sessions() == ["notes"] and quit_choices.server_pid() == pid
    finally:
        _kill(real)


@_NEEDS_TMUX
def test_with_nothing_left_on_it_rlx_s_server_ends_and_another_runs_on(
    scratch_sockets: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = TmuxServer("asq").at(scratch_sockets / "rlx")
    other = _server(scratch_sockets / "other")
    monkeypatch.setattr(fleet_service, "server", lambda config=None: real)
    try:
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
    finally:
        _kill(real, other)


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


def _status(agents: list[str], projects: int | None = None) -> dict[str, Any]:
    part: dict[str, Any] = {"agents": agents, "agents_running": len(agents)}
    if projects is not None:
        part["projects_running"] = projects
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


def test_on_linux_each_asks_in_a_submenu_with_its_count() -> None:
    rows = menu_items(summary_of(_status(["coder-1 (a)"], 1)), ask_in_menu=True)

    stop, restart = rows[3], rows[4]
    assert stop.action is None and [(c.label, c.action) for c in stop.children] == [
        ("Stop 1 agent in 1 project and quit rlx?", None),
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


def test_the_menu_bar_runs_them_off_its_menu_s_thread() -> None:
    """Each agent takes seconds to stop and come back: the menu never waits on them."""
    import threading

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
    """The real stop, run by the tray: every agent paused and written down for the next start,
    rlx's tmux server ended, then the service stopped."""
    shown = _tray(["coder-1 (a)"], 2)

    shown.act(QUIT_AND_STOP_NOW)

    assert shown.error is None
    ids = {agent.id for agent in crew.agents.values()}
    assert {kept.agent_id for kept in quit_choices.waiting()} == ids
    assert all(_row(agent_id).paused_at is not None for agent_id in ids)
    assert handed == [["service", "stop"]]


def test_the_menu_bar_says_an_agent_the_restart_could_not_bring_back(
    handed: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def restart(**kwargs: Any) -> quit_choices.Restarted:
        brought = quit_choices.BroughtBack(resumed=["manager (a)"], failed=[("coder-1", "gone")])
        return quit_choices.Restarted(quit_choices.Stopped(), brought)

    monkeypatch.setattr(quit_choices, "restart_agents", restart)
    shown = _tray(["coder-1 (a)"], 1)

    shown.act(RESTART_AGENTS_NOW)

    assert shown.error == "Restart agents: coder-1: gone" and handed == []


def test_the_service_counts_the_projects_for_the_menu_bar() -> None:
    from tests.test_tray import Spawner, _part

    health = _part(Spawner(), agents=lambda: (["coder-1 (a)", "manager (b)"], 2)).tick_part()

    assert health.extra is not None and health.extra["projects_running"] == 2
    assert summary_of({"parts": {"tray": health.extra}}).projects == 2


def test_the_service_lister_counts_projects_off_the_running_fleet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aisquare.services import lifecycle

    monkeypatch.setattr(lifecycle, "running_fleet_tally", lambda: (("a (x)", "b (y)"), 2))

    assert service_tray._running_agents() == (["a (x)", "b (y)"], 2)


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
        assert orchestrator.FLEET_AGENT_ENV_VAR in quit_choices.agent_marks_in(env), env
    launch = {
        "AISQUARE_LAUNCH_ID",
        spawn.LAUNCH_AGENT_ENV,
        spawn.LAUNCH_PID_ENV,
        spawn.AGENT_TREE_ENV,
        spawn.MANAGER_DIR_ENV,
        spawn.OUTER_TMPDIR_ENV,
        spawn.TMP_KEY_ENV,
    }
    assert launch | set(spawn.agent_identity_env_vars()) <= set(quit_choices.AGENT_MARKS)
    assert {"CLAUDECODE", "CODEX_THREAD_ID"} <= set(quit_choices.AGENT_MARKS)
    assert quit_choices.agent_marks_in({orchestrator.FLEET_AGENT_ENV_VAR: " "}) == ()
    assert quit_choices.agent_marks_in({}) == () and quit_choices.people_only_line({}) is None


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
    for mark in quit_choices.AGENT_MARKS:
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


def test_the_menu_bar_is_a_person_s_its_service_carries_no_agent_mark() -> None:
    """The tray is the service's child, and the service runs with what its login item gives it
    (``service_login.service_env``): installed from an agent's own shell, that is none of the
    agent's marks, so the menu bar is never refused."""
    from aisquare.services import service_login

    agent_shell = {mark: "set-by-an-agent" for mark in quit_choices.AGENT_MARKS}
    agent_shell["PATH"] = "/usr/bin:/bin"

    env = service_login.service_env(agent_shell)

    assert env.get("PATH") == "/usr/bin:/bin", "the premise: it carries what it should"
    assert quit_choices.agent_marks_in(env) == ()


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
    assert "quit_choices.stop_agents,\n        name=STOP_WORKER" in menu
    assert "quit_choices.restart_agents,\n        name=RESTART_WORKER" in menu
