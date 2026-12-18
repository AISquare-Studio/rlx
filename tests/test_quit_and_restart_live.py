"""*Quit rlx and stop agents* and *Restart agents* (QR1) on a real tmux, in real processes of
their own, as the app and the menu bar are: one killed between any two of its steps, and two at
once.

tester-qr1 saw both lose agents (board 13002): a window closed during a stop left an ``/exit``
typed with no Enter and a hand-over mark behind, so the next stop recorded that agent as
stopped on purpose; and two restarts a few seconds apart, from the app and the menu bar, lost
one or two agents and split a project's over two sessions. ``tests/test_quit_and_restart.py``
has the rest, on the fleet's fake tmux.

Every server is the test's own: the fleet's ``asq`` under the private ``TMUX_TMPDIR``
``no_real_fleet`` gives each test, which each child checks before it does anything.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import pytest

from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxError
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import agent_marks, come_back, quit_choices
from aisquare.services import fleet as fleet_service
from tests import fakebin
from tests.test_fleet_pause_resume import _project
from tests.test_fleet_service import _board_session, _with_transcript

pytestmark = [
    pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed"),
    pytest.mark.skipif(shutil.which("perl") is None, reason="the stand-in agent is perl's"),
    pytest.mark.usefixtures("keychain_fake_for_children"),
]

KILLED = -9
"""How a child ends that killed itself (SIGKILL, a name Windows' Python does not have)."""

PRELUDE = """
import os, signal, sys
place = sys.argv[1]
assert os.environ["TMUX_TMPDIR"] == place and "/tmux-" not in place, place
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


PROMPT = "\N{HEAVY RIGHT-POINTING ANGLE QUOTATION MARK ORNAMENT}"
CLAUDE = f"""#!/usr/bin/env perl
$| = 1;
while (1) {{
    print "{PROMPT} ";
    my $line = <STDIN>;
    exit 0 if !defined $line || $line eq "/exit\\n";
}}
"""
"""The stand-in. Not a shell's or python's: the fleet takes either in a pane for its own
launcher, and types nothing there."""


def _until(condition: Callable[[], object], what: str, seconds: float = 60.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, f"{what}: not within {seconds:.0f} s"
        time.sleep(0.05)


def _screen(agent: FleetAgent) -> list[str]:
    return [line.rstrip() for line in fleet_service.server().capture(agent.pane_id).lines]


def _at_its_prompt(agent: FleetAgent) -> bool:
    shown = [line for line in _screen(agent) if line.strip()]
    return bool(shown) and shown[-1].strip() == PROMPT


def _wait_for_its_prompt(agent: FleetAgent) -> None:
    _until(lambda: _at_its_prompt(agent), f"{agent.label}'s empty prompt")


@pytest.fixture
def team(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Team]:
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
    yield Team(projects, tuple(agents))
    with suppress(TmuxError):  # a test that ends with a stop leaves none
        fleet_service.server().kill_server()


def _child(code: str) -> subprocess.Popen[str]:
    """rlx in a process of its own, as a person's: the app's, or the menu bar's."""
    place = os.environ["TMUX_TMPDIR"]
    return subprocess.Popen(
        [sys.executable, "-c", PRELUDE + code, place],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=agent_marks.persons_env(),
    )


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
    child = _child(cut)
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
    child = _child(cut)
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
    first = _child("quit_choices.restart_agents(on_step=say)")
    assert first.stdout is not None
    assert first.stdout.readline().strip() == "0 of 4 agents stopped"

    second = _child(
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
