"""Quit rlx with or without its agents, and restart the agents (QR1): the service, the menu bar's
commands and the menu bar's menu.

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
untouched. The menu bar: its three rows, their questions, and the commands they hand to rlx,
which run the functions the app runs.
"""

from __future__ import annotations

import os
import shutil
import time
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxError, TmuxServer
from aisquare.models import FleetAgent, ProjectInfo, TeamTask
from aisquare.services import fleet as fleet_service
from aisquare.services import quit_choices, quit_words, service_tray, tray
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
    from datetime import UTC, datetime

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
    seen: list[list[str]] = []
    monkeypatch.setattr(tray, "_spawn_rlx", lambda args: seen.append(list(args)))
    return seen


def test_the_menu_bar_hands_each_yes_to_a_detached_rlx(handed: list[list[str]]) -> None:
    shown = tray.Tray(read_status=lambda: _status(["coder-1 (a)"], 1))

    for action in (QUIT_AND_STOP, RESTART_AGENTS):  # the backend asks first: nothing here
        shown.act(action)
    shown.act(QUIT_AND_STOP_NOW)
    shown.act(RESTART_AGENTS_NOW)
    shown.act(QUIT_NOW)

    assert handed == [
        ["service", "stop-agents", "--quit"],
        ["service", "restart-agents"],
        ["service", "stop"],
    ]
    assert shown.error is None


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


# --- the commands the menu bar hands over run the app's functions ---------------------------------


@dataclass
class Called:
    stop: int = 0
    restart: int = 0
    service_stops: int = 0


@pytest.fixture
def called(monkeypatch: pytest.MonkeyPatch) -> Called:
    """``quit_choices.stop_agents`` and ``restart_agents``, recorded: the very functions the
    app's *Quit…* menu calls (``tests/test_ui_quit_menu.py``), never stand-ins of their own."""
    from aisquare.services import service_host

    seen = Called()

    def stop(**kwargs: Any) -> quit_choices.Stopped:
        seen.stop += 1
        return quit_choices.Stopped()

    def restart(**kwargs: Any) -> quit_choices.Restarted:
        seen.restart += 1
        return quit_choices.Restarted(quit_choices.Stopped(), quit_choices.BroughtBack())

    def service_stop() -> bool:
        seen.service_stops += 1
        return True

    monkeypatch.setattr(quit_choices, "stop_agents", stop)
    monkeypatch.setattr(quit_choices, "restart_agents", restart)
    monkeypatch.setattr(service_host, "stop_service", service_stop)
    monkeypatch.setattr(service_host, "mark_stopped_by_you", lambda: None)
    return seen


def test_the_menu_bar_s_quit_and_stop_runs_the_app_s_stop_then_stops_the_service(
    called: Called,
) -> None:
    result = CliRunner().invoke(app, ["service", "stop-agents", "--quit"])

    assert result.exit_code == 0, result.output
    assert (called.stop, called.restart, called.service_stops) == (1, 0, 1)
    assert "no agent was running" in result.output and "stopped the rlx service" in result.output


def test_the_menu_bar_s_restart_agents_runs_the_app_s_restart(called: Called) -> None:
    result = CliRunner().invoke(app, ["service", "restart-agents"])

    assert result.exit_code == 0, result.output
    assert (called.stop, called.restart, called.service_stops) == (0, 1, 0)
