"""*Quit rlx and stop agents* and *Restart agents* (QR1) on a real tmux, in real processes of
their own, as the app and the menu bar are: one killed between any two of its steps, and two at
once.

tester-qr1 saw both lose agents (board 13002): a window closed during a stop left an ``/exit``
typed with no Enter and a hand-over mark behind, so the next stop recorded that agent as
stopped on purpose; and two restarts a few seconds apart, from the app and the menu bar, lost
one or two agents and split a project's over two sessions. ``tests/test_quit_and_restart.py``
has the rest, on the fleet's fake tmux.

Every server is the test's own, and everything here runs behind ``tests/live_tmux.py``: tmux is
addressed by the path of the test's own socket and through a gate that refuses any other, asked
before anything starts, and every process is ended with its test.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Button

from aisquare.cli.ui import quit_menu
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.views.fleet_bulk import BulkAsked, ConfirmBulk
from aisquare.core import launch_seal, login_session
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import agent_marks, come_back, quit_choices
from aisquare.services import fleet as fleet_service
from tests import fakebin, live_tmux, toast_log
from tests.test_fleet_pause_resume import _claim, _project, _task
from tests.test_fleet_service import _add_task, _board_session, _with_transcript
from tests.ui_workers import settle_page, settle_until

pytestmark = [
    pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed"),
    pytest.mark.skipif(shutil.which("perl") is None, reason="the stand-in agent is perl's"),
    pytest.mark.usefixtures("keychain_fake_for_children"),
]

KILLED = -9
"""How a child ends that killed itself (SIGKILL, a name Windows' Python does not have)."""

PRELUDE = """
import os, signal, sys
from aisquare.core import login_session
from aisquare.core.tmux import TmuxServer
from aisquare.services import fleet, quit_choices
login_session.remote_session = lambda: False
fleet._started_since = lambda session_id, launched: True  # the stand-in claude runs no hook

def die():
    os.kill(os.getpid(), signal.SIGKILL)

def say(step):
    print(step.line(), flush=True)

seen = []
"""

AT_THE_ENTER = """
send_keys = TmuxServer.send_keys
def cut(self, pane_id, *keys):
    if keys == ("Enter",):
        seen.append(pane_id)
        if len(seen) == 2:
            die()  # /exit is typed, its Enter never sent
    send_keys(self, pane_id, *keys)
TmuxServer.send_keys = cut
quit_choices.stop_agents(on_step=say)
"""

AFTER_THE_ENTER = """
send_keys = TmuxServer.send_keys
def cut(self, pane_id, *keys):
    send_keys(self, pane_id, *keys)
    if keys == ("Enter",):
        seen.append(pane_id)
        if len(seen) == 2:
            die()  # the agent exits; nothing of its stop is written
TmuxServer.send_keys = cut
quit_choices.stop_agents(on_step=say)
"""

AFTER_A_PAUSE = """
pause = fleet.pause_agent
def cut(*args, **kwargs):
    receipt = pause(*args, **kwargs)
    seen.append(receipt)
    if len(seen) == 2:
        die()
    return receipt
fleet.pause_agent = cut
quit_choices.stop_agents(on_step=say)
"""

DURING_THE_RETURN = """
restart = fleet.restart
def cut(*args, **kwargs):
    receipt = restart(*args, **kwargs)
    seen.append(receipt)
    if len(seen) == 2:
        die()
    return receipt
fleet.restart = cut
quit_choices.restart_agents(on_step=say)
"""


BEFORE_THE_ROW = """
from aisquare.core import launch_seal
placed = launch_seal.placed
def cut(agent_id, window):
    seen.append(agent_id)
    if len(seen) == 2:
        die()  # its window is open and its agent starts; no row says so
    return placed(agent_id, window)
launch_seal.placed = cut
quit_choices.restart_agents(on_step=say)
"""


BEFORE_THE_LIST = """
from aisquare.services import come_back
strike = come_back.strike
def cut(store, agent_ids):
    seen.append(agent_ids)
    if len(seen) == 4:
        die()  # the last agent is back, its row written; the list still says it waits
    strike(store, agent_ids)
fleet.come_back.strike = cut
come_back.sweep = lambda: None
quit_choices._strike = lambda agent_id: None
quit_choices.restart_agents(on_step=say)
"""


@dataclass(frozen=True)
class Team:
    """Two projects, two agents in each, every one running a stand-in ``claude`` that shows its
    prompt, takes what is typed there and leaves on ``/exit``."""

    projects: tuple[ProjectInfo, ...]
    agents: tuple[FleetAgent, ...]
    fence: live_tmux.Fence

    def child(
        self, code: str, *args: str, shell: Mapping[str, str] | None = None
    ) -> subprocess.Popen[str]:
        """rlx in a process of its own, as a person's: the app's, or the menu bar's, whose
        service a shell with ``shell``'s variables too started. Fenced, and ended with the test."""
        env = agent_marks.persons_env({**os.environ, **(shell or {})})
        return self.fence.start(PRELUDE + code, *args, env=env)


PROMPT = "\N{HEAVY RIGHT-POINTING ANGLE QUOTATION MARK ORNAMENT}"
IDLE_BOX = (f"{'─' * 40} stand-in ─", PROMPT, "─" * 50, "? for shortcuts")
"""Claude Code's input box at its prompt, empty, as the stand-in draws it: a stop types its
``/exit`` only into a box it can read (GS1), and the next start takes one left there back."""
CLAUDE = f"""#!/usr/bin/env perl
$| = 1;
while (1) {{
    print "\\e[H\\e[2J{IDLE_BOX[0]}\\n{PROMPT} \\n{IDLE_BOX[2]}\\n  {IDLE_BOX[3]}\\e[2;3H";
    my $line = <STDIN>;
    exit 0 if !defined $line || $line eq "/exit\\n";
}}
"""
"""The stand-in. Not a shell's or python's: the fleet takes either in a pane for its own
launcher, and types nothing there. It draws :data:`IDLE_BOX` and leaves the cursor on its
prompt row, so what is typed shows inside the box, as in Claude Code's."""


def _until(condition: Callable[[], object], what: str, seconds: float = 60.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, f"{what}: not within {seconds:.0f} s"
        time.sleep(0.05)


def _screen(agent: FleetAgent) -> list[str]:
    return [line.rstrip() for line in fleet_service.server().capture(agent.pane_id).lines]


def _at_its_prompt(agent: FleetAgent) -> bool:
    shown = [line.strip() for line in _screen(agent) if line.strip()]
    return shown[-len(IDLE_BOX) :] == list(IDLE_BOX)


def _wait_for_its_prompt(agent: FleetAgent) -> None:
    _until(lambda: _at_its_prompt(agent), f"{agent.label}'s empty prompt")


@pytest.fixture
def fence(no_real_fleet: Any) -> Iterator[live_tmux.Fence]:
    yield from live_tmux.fence_for(no_real_fleet.private).up()


@pytest.fixture
def team(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fence: live_tmux.Fence) -> Team:
    claude = tmp_path / "bin" / "claude"
    claude.parent.mkdir()
    claude.write_text(CLAUDE, encoding="utf-8")
    claude.chmod(0o755)
    fakebin.prepend_to_path(tmp_path / "bin", monkeypatch)
    monkeypatch.setattr(fleet_service, "_started_since", lambda session_id, launched: True)
    projects = _project(tmp_path, "alpha"), _project(tmp_path, "beta")
    agents: list[FleetAgent] = []
    for project in projects:
        for role in ("coder", "reviewer"):
            agent = fleet_service.spawn(project, role, worktree=False).agent
            _board_session(agent, "waiting")
            transcript = tmp_path / "transcripts" / f"{agent.session_id}.jsonl"
            transcript.parent.mkdir(exist_ok=True)
            transcript.write_text('{"type":"user"}\n', encoding="utf-8")
            _with_transcript(agent, transcript)
            agents.append(agent)
    for agent in agents:
        _wait_for_its_prompt(agent)
    return Team(projects, tuple(agents), fence)


def _the_next_start() -> quit_choices.BroughtBack:
    brought = quit_choices.bring_back_waiting()
    assert brought is not None
    assert brought.failed == [] and brought.left == [], brought.lines()
    return brought


def _everyone_is_up_once_and_at_home(team: Team) -> None:
    """Each agent runs, once, under its label and session, at an empty prompt, in its own
    project's one tmux session, with no window on the server but theirs; nobody waits, and no
    session reads as moving."""
    srv = fleet_service.server()
    assert quit_choices.waiting() == ()
    homes: dict[str, set[str]] = {}
    for project in team.projects:
        with store_session() as store:
            live = store.fleet_agents(project.id, live_only=True)
        was = [agent for agent in team.agents if agent.project_id == project.id]
        assert {a.label: a.session_id for a in live} == {a.label: a.session_id for a in was}
        assert len(live) == len(was)
        for agent in live:
            _wait_for_its_prompt(agent)
            session = srv.run("display-message", "-p", "-t", agent.pane_id, "#{session_name}")
            homes.setdefault(project.id, set()).add(session.strip())
            with store_session() as store:
                found = store.get_session(str(agent.session_id))
            assert found is not None and found.state != "switching", agent.label
    assert [len(names) for names in homes.values()] == [1, 1], homes
    assert homes[team.projects[0].id] != homes[team.projects[1].id]
    panes = srv.run("list-panes", "-a", "-F", "#{window_name}").split()
    assert sorted(panes) == sorted(agent.label for agent in team.agents), "no second copy runs"
    assert sorted(srv.list_sessions()) == sorted(name for names in homes.values() for name in names)


@pytest.mark.parametrize(
    ("cut", "running"),
    [(AT_THE_ENTER, 3), (AFTER_THE_ENTER, 2), (AFTER_A_PAUSE, 2)],
    ids=["its /exit typed, no Enter", "its /exit sent", "between two agents"],
)
def test_a_stop_killed_between_its_steps_loses_no_agent(team: Team, cut: str, running: int) -> None:
    """Killed for good (SIGKILL: no ``finally`` runs). The next stop pauses every agent all the
    same, and the next start brings every one back."""
    child = team.child(cut)
    out, err = child.communicate(timeout=120)
    assert child.returncode == KILLED, (out, err)
    assert "1 of 4 agents stopped" in out, (out, err)
    _until(lambda: quit_choices.plan().agents == running, "the agents left running")

    stopped = quit_choices.stop_agents()

    assert stopped.failed == [] and stopped.left == [] and stopped.server.gone
    with store_session() as store:
        rows = [store.get_fleet_agent(agent.id) for agent in team.agents]
    assert all(row is not None and row.paused_at is not None for row in rows), "none stopped"
    assert len(quit_choices.waiting()) == 4

    assert len(_the_next_start().resumed) == 4
    _everyone_is_up_once_and_at_home(team)


@pytest.mark.parametrize(
    "cut",
    [
        AT_THE_ENTER,
        AFTER_THE_ENTER,
        AFTER_A_PAUSE,
        DURING_THE_RETURN,
        BEFORE_THE_ROW,
        BEFORE_THE_LIST,
    ],
    ids=[
        "its /exit typed, no Enter",
        "its /exit sent",
        "between two agents",
        "between two returns",
        "its window open, no row",
        "back, still on the list",
    ],
)
def test_the_next_start_mends_whatever_was_cut_off(team: Team, cut: str) -> None:
    """The window closed partway, and rlx opened again: each agent stopped is back, each one
    still running is left at an empty prompt, its ``/exit`` gone, ready for the next stop. One
    whose start had opened its window and written no row ran on unlisted, and the next start
    put a second copy of it, and the rest of its project, in a second tmux session."""
    child = team.child(cut)
    out, err = child.communicate(timeout=120)
    assert child.returncode == KILLED, (out, err)

    if cut != BEFORE_THE_LIST:
        _the_next_start()
    else:
        assert quit_choices.bring_back_waiting() is None, "everyone is back"

    _everyone_is_up_once_and_at_home(team)
    with store_session() as store:
        assert come_back.listed_ids(store) == frozenset(), "no mark is left behind"
    assert quit_choices.stop_agents().count == 4


def test_two_restarts_from_two_processes_lose_nobody(team: Team) -> None:
    """The app's, then the menu bar's while it runs: the second is refused in plain words, with
    nothing stopped, and the first brings every agent back."""
    first = team.child("quit_choices.restart_agents(on_step=say)")
    assert first.stdout is not None
    assert first.stdout.readline().strip() == "0 of 4 agents stopped"

    second = team.child(
        "try:\n"
        "    quit_choices.restart_agents(on_step=say, carry_environment=True)\n"
        "except quit_choices.Refused as exc:\n"
        "    print('refused:', exc)\n"
    )
    said, err = second.communicate(timeout=120)
    out, first_err = first.communicate(timeout=120)

    assert said.strip() == (
        "refused: rlx is already stopping or restarting the agents: wait until it's done."
    ), (said, err)
    assert first.returncode == 0 and out.strip().endswith("4 of 4 agents back"), (out, first_err)
    _everyone_is_up_once_and_at_home(team)


A_RESUME_HELD_BEFORE_ITS_ROW = """
from aisquare.core import launch_seal
from aisquare.core.store import store_session
placed = launch_seal.placed
def held(agent_id, window):
    print(window.pane_id, flush=True)  # its window is open and its agent starts; no row yet
    live_tmux.line()
    return placed(agent_id, window)
launch_seal.placed = held
with store_session() as store:
    row = store.get_fleet_agent(sys.argv[1])
fleet.restart(fleet.project_of(row), row.label, agent_id=row.id, spawned_by="user", verb="resume")
"""
"""A person's *Resume* of one paused agent, from an rlx of their own: it waits for a line before
it records where its window is and writes its row."""


def _a_resume_under_way(team: Team, agent: FleetAgent) -> tuple[subprocess.Popen[str], str]:
    """A person's *Resume* of ``agent``, held between its window and its row, and the window."""
    child = team.child(A_RESUME_HELD_BEFORE_ITS_ROW, agent.id)
    assert child.stdout is not None
    pane = child.stdout.readline().strip()
    assert pane.startswith("%"), (pane, child.communicate(timeout=60))
    return child, pane


def _row(agent_id: str) -> FleetAgent:
    with store_session() as store:
        row = store.get_fleet_agent(agent_id)
    assert row is not None
    return row


def _runs(pane: str) -> bool:
    facts = fleet_service.server().pane_facts(pane)
    return facts is not None and not facts.dead


def test_a_start_under_way_keeps_its_window(team: Team) -> None:
    """A person's *Resume* of an agent the start is about to bring back. Until it writes its
    row it looks just like a start that was cut off, and its window was closed under it: the
    row then named a dead window, and the agent was on no list (review of #985, round 2)."""
    quit_choices.stop_agents()
    agent = _row(team.agents[0].id)
    since = next(k.at for k in quit_choices.waiting() if k.agent_id == agent.id)
    child, pane = _a_resume_under_way(team, agent)

    closed = fleet_service.end_cut_off_starts(agent, since)

    assert closed == 0 and _runs(pane), "its window survives"
    out, err = child.communicate("go on\n", timeout=120)
    assert child.returncode == 0, (out, err)
    assert _runs(pane) and agent.id not in {k.agent_id for k in quit_choices.waiting()}
    assert len(_the_next_start().resumed) == 3
    _everyone_is_up_once_and_at_home(team)


@pytest.mark.parametrize("which", [0, 1], ids=["a project's first", "its last"])
def test_a_resume_beside_the_next_start_loses_nobody(team: Team, which: int) -> None:
    """The same, through the whole return: one of the two starts wins, the other is refused and
    closes the window it opened itself, and each agent runs once."""
    quit_choices.stop_agents()
    child, pane = _a_resume_under_way(team, _row(team.agents[which].id))

    _the_next_start()

    assert _runs(pane), "the person's start is still under way"
    _out, err = child.communicate("go on\n", timeout=120)
    assert child.returncode == 1 and f"{team.agents[which].label} is already back (" in err, err
    assert not _runs(pane), "the refused start's window is closed"
    _everyone_is_up_once_and_at_home(team)


def test_a_start_that_ends_as_it_is_asked_about_keeps_its_window(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its process writes the row and is gone: gone with a row is a start that ended well, so
    the process is asked about before the row is looked for, never after."""
    quit_choices.stop_agents()
    agent = _row(team.agents[0].id)
    since = next(k.at for k in quit_choices.waiting() if k.agent_id == agent.id)
    child, pane = _a_resume_under_way(team, agent)
    gone = launch_seal.starter_gone

    def ends_now(record: launch_seal.LaunchRecord) -> bool:
        assert not gone(record), "the premise: it runs"
        child.communicate("go on\n", timeout=120)
        assert gone(record)
        return True

    monkeypatch.setattr(launch_seal, "starter_gone", ends_now)

    assert fleet_service.end_cut_off_starts(agent, since) == 0
    assert child.returncode == 0 and _runs(pane)


def test_only_the_window_a_cut_off_start_left_is_closed(team: Team) -> None:
    """On rlx's server beside it, each with the same session in its command: a live row's window
    of that very label, and two a person opened, one in a session of their own under the
    agent's name and one by hand in the project's. And one of the same label that another
    project's start has just opened, with no row yet. All four run on."""
    srv = fleet_service.server()
    quit_choices.stop_agents()
    agent = _row(team.agents[0].id)
    since = next(k.at for k in quit_choices.waiting() if k.agent_id == agent.id)
    child, left = _a_resume_under_way(team, agent)
    child.kill()
    child.communicate(timeout=60)
    assert _runs(left), "the premise: it runs on, on no list"
    back = fleet_service.restart(
        fleet_service.project_of(agent), agent.label, agent_id=agent.id, verb="resume"
    ).started
    theirs = ["--", "sh", "-c", f"sleep 600; : claude --resume {agent.session_id}"]
    srv.run("new-session", "-d", "-s", "mine", "-n", agent.label, *theirs)
    home = srv.run("display-message", "-p", "-t", back.pane_id, "#{session_name}").strip()
    srv.run("new-window", "-d", "-t", f"{home}:", "-n", "by-hand", *theirs)
    listed = srv.run("list-panes", "-a", "-F", "#{pane_id} #{pane_start_command}").splitlines()
    named = [line.split()[0] for line in listed if str(agent.session_id) in line]
    assert len(named) == 4 and {left, back.pane_id} <= set(named), "the premise: each names it"

    namesake = team.agents[2]
    assert (namesake.label, namesake.project_id) == (agent.label, team.projects[1].id)
    other, others = _a_resume_under_way(team, namesake)

    assert fleet_service.end_cut_off_starts(agent, since) == 1

    assert not _runs(left)
    assert all(_runs(pane) for pane in [*named, others] if pane != left)
    _out, err = other.communicate("go on\n", timeout=120)
    assert other.returncode == 0, err


@pytest.mark.parametrize("stays", [False, True], ids=["alone", "beside a person's session"])
def test_a_menu_bar_started_from_a_pane_of_rlx_s_own_gets_a_new_server(
    team: Team, stays: bool
) -> None:
    """``rlx service start`` typed in an agent's pane, or an agent's doing: the service kept
    ``TMUX``, so the shutdown read its menu bar as a window of the very server it was to end.
    Nothing was taken down, and *Restart agents* gave nobody a new server."""
    srv = fleet_service.server()
    if stays:
        srv.run("new-session", "-d", "-s", "mine", "--", "sleep", "600")
    old = quit_choices.server_pid()
    pane = {"TMUX": f"{srv.socket_path()},{old},0", "TMUX_PANE": team.agents[0].pane_id}

    child = team.child(
        "done = quit_choices.restart_agents(carry_environment=True)\n"
        "print(done.new_server, done.stopped.server.said())\n",
        shell=pane,
    )
    out, err = child.communicate(timeout=120)

    if stays:
        assert out.strip() == (
            "False rlx's tmux server keeps running: it holds sessions rlx did not stop (mine)"
        ), (out, err)
        assert quit_choices.server_pid() == old
    else:
        assert out.strip() == "True rlx's tmux server ended", (out, err)
        _everyone_is_up_once_and_at_home(team)


def _paused() -> list[FleetAgent]:
    return [row for row in (_row(k.agent_id) for k in quit_choices.waiting()) if row.paused_at]


RESTART_HELD_AFTER_ONE = """
pause = fleet.pause_agent
def held(*args, **kwargs):
    receipt = pause(*args, **kwargs)
    if not seen:
        seen.append(receipt)
        live_tmux.line()
    return receipt
fleet.pause_agent = held
quit_choices.restart_agents(on_step=say, carry_environment=True)
"""
"""The menu bar's restart, held once it has paused its first agent until it is sent a line."""


@pytest.mark.parametrize("restarted_by", ["the app", "the menu bar"])
def test_resume_agents_pressed_during_a_restart_loses_nobody(
    team: Team, monkeypatch: pytest.MonkeyPatch, restarted_by: str
) -> None:
    """tester-qr1's presses (board 13247), through the real app: *Restart agents*, Escape, then
    the Manager tab's *Resume agents* for a project whose agents have just been paused, with
    the button right there. It lost four to six agents of eight, in a restart of the app's own
    and in one the menu bar ran. Refused now, in plain words, and everybody is back.

    The restart is held while its first agent is down, so that the presses land in it however
    slow the machine: on a slow runner it had brought everyone back before the dialog had read
    who was paused, and there was nothing left to refuse."""
    monkeypatch.setattr(login_session, "remote_session", lambda: False)
    wanted = (
        "the restart of every agent is still running — wait for that first"
        if restarted_by == "the app"
        else "could not resume the agents: rlx is already stopping or restarting the agents: "
        "wait until it's done."
    )
    menu_bar: list[subprocess.Popen[str]] = []
    pressed = threading.Event()
    pause = fleet_service.pause_agent
    held: list[Any] = []

    def hold_after_one(*args: Any, **kwargs: Any) -> Any:
        receipt = pause(*args, **kwargs)
        if not held:
            held.append(receipt)
            team.fence.wait_for(pressed, 60)
        return receipt

    monkeypatch.setattr(fleet_service, "pause_agent", hold_after_one)

    async def go() -> list[str]:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [])
        async with app.run_test(size=(120, 40), notifications=True) as pilot:
            await settle_page(app)
            told = toast_log.record(app)
            if restarted_by == "the app":
                quit_menu.start_restart(app, quit_choices.plan())
                await pilot.pause()
                await pilot.press("escape")  # its progress, hidden
            else:
                menu_bar.append(team.child(RESTART_HELD_AFTER_ONE))
            await settle_until(app, _paused, group="nothing-runs-here", timeout=60)
            (first, *_) = _paused()
            app.post_message(BulkAsked("resume", first.project_id))
            if restarted_by == "the menu bar":  # another process's: refused as it starts

                def confirm() -> Button | None:
                    if not isinstance(app.screen, ConfirmBulk):
                        return None
                    button = app.screen.query_one("#bulk-confirm", Button)
                    return None if button.disabled else button

                await settle_until(app, confirm, group="nothing-runs-here", timeout=60)
                button = confirm()
                assert button is not None, "the dialog offers the paused agent"
                button.press()
            # Not the first said: the agent on the Manager tab (NM1) says why it stopped.
            await settle_until(app, lambda: wanted in told, group="nothing-runs-here", timeout=60)
            refused = list(told)
            pressed.set()
            for child in menu_bar:
                assert child.stdin is not None
                child.stdin.write("go on\n")
                child.stdin.flush()
            await settle_until(
                app,
                lambda: not quit_choices.waiting() and quit_choices.plan().agents == 4,
                timeout=90,
            )
            return refused

    async def then_let_go() -> list[str]:
        try:
            return await go()
        finally:
            if not pressed.is_set():  # failed: the held restart ends where it is
                team.fence.over.set()

    refused = asyncio.run(then_let_go())
    for child in menu_bar:
        out, err = child.communicate(timeout=120)
        assert child.returncode == 0, (out, err)

    assert wanted in refused, refused
    _everyone_is_up_once_and_at_home(team)


RESUME_EACH = """
from aisquare.core.store import store_session
while agent_id := live_tmux.line():
    with store_session() as store:
        row = store.get_fleet_agent(agent_id)
    try:
        fleet.restart(
            fleet.project_of(row), row.label, agent_id=row.id, spawned_by="user", verb="resume"
        )
        print("resumed", flush=True)
    except fleet.FleetError as exc:
        print("refused:", exc, flush=True)
"""
"""A person's *Resume* on one agent's page after another, each by the row id it is given."""

IN_THE_SHUTDOWN = """
close = fleet._kill_fleet_sessions
def wait():
    if not seen:
        seen.append(True)
        print("closing", flush=True)
        live_tmux.line()
def held(*args, **kwargs):
    if WHEN == "before":
        wait()
    close(*args, **kwargs)
    wait()
fleet._kill_fleet_sessions = held
"""
"""Holds a stop once it has read who runs, just before it closes the fleet's sessions or just
after."""


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("what", ["stop", "restart"])
def test_an_agent_started_as_the_sessions_are_closed_is_kept(
    team: Team, what: str, when: str
) -> None:
    """Resumed from its own page, where no lock keeps it off, after the stop has read who runs,
    just before the sessions are closed or just after. Either way it runs on, and the stop looks
    again and pauses it: on the list, and on the task it was on."""
    tasks = [_add_task(team.projects[i // 2], f"work {i}") for i in (1, 2)]
    for i, task in zip((1, 2), tasks, strict=True):
        _claim(team.agents[i], task)
    run = "quit_choices.stop_agents()" if what == "stop" else "quit_choices.restart_agents()"
    code = f"WHEN = {when!r}\n{IN_THE_SHUTDOWN}done = {run}\nprint('done', flush=True)\n"
    stop = team.child(code)
    assert stop.stdout is not None and stop.stdin is not None
    assert stop.stdout.readline().strip() == "closing", stop.communicate(timeout=60)
    early = [agent.id for agent in team.agents[1:3]]

    person = team.child(RESUME_EACH)
    said, err = person.communicate("\n".join([*early, ""]) + "\n", timeout=120)
    assert said.split() == ["resumed"] * 2, (said, err)
    out, err = stop.communicate("go on\n", timeout=120)
    assert stop.returncode == 0 and out.strip() == "done", (out, err)

    if what == "stop":
        assert len(_paused()) == 4 and quit_choices.server_pid() is None
        assert len(_the_next_start().resumed) == 4
    _everyone_is_up_once_and_at_home(team)
    held = [(_task(task).status, _task(task).claimed_by) for task in tasks]
    assert held == [("doing", agent.session_id) for agent in team.agents[1:3]]


def test_a_row_written_after_the_stop_has_looked_is_kept(team: Team) -> None:
    """A *Resume* whose window the stop closes before its row is written: the row then named a
    window that was gone, after the stop's last look. The stop waits for it, and looks again: it
    is paused with the rest, and on its task."""
    paused = team.agents[0]
    task = _add_task(team.projects[0], "its work")
    _claim(paused, task)
    fleet_service.pause_agent(team.projects[0], paused.label, agent_id=paused.id, actor="user")
    person, pane = _a_resume_under_way(team, paused)
    assert person.stdin is not None

    stop = team.child("quit_choices.stop_agents()")
    _until(lambda: quit_choices.server_pid() is None, "the stop closing the window")
    assert not _runs(pane)
    with suppress(subprocess.TimeoutExpired):
        stop.wait(timeout=2)  # long enough to end, for a stop that does not wait for the row
    person.stdin.write("go on\n")
    person.stdin.flush()
    out, err = stop.communicate(timeout=120)
    assert stop.returncode == 0, (out, err)
    person.communicate(timeout=60)

    assert len(_paused()) == 4 and quit_choices.server_pid() is None
    assert (_task(task).status, _task(task).claimed_by) == ("doing", paused.session_id)
    assert len(_the_next_start().resumed) == 4
    _everyone_is_up_once_and_at_home(team)
    assert (_task(task).status, _task(task).claimed_by) == ("doing", paused.session_id)
