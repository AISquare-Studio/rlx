"""A pause keeps the agent's task claims when its process's ``SessionEnd`` lands late (HM3).

The owner's 0.10.2.1 move (2026-12-03, 11:25-11:27): every agent was told "paused — its
claims, worktree and session are kept", and three ``doing`` claims went back to the board as
"(session ended)" seconds after their ``agent_paused``. A pause marks the session handing
over, stops the agent, takes the mark back and ends the row. A window killed outright, or a
``SessionEnd`` hook slower than the exit, ran the hook after all that: it found no mark and
no live row, and released. A ``restart`` takes its mark back before it starts the
replacement, so a late end in that gap released too. And a resume that keeps the session id
runs it in a new process: the old one's late end released what the resumed session held.

Each survival test lets the agent ignore its ``/exit`` (the kill decides, so no hook runs
inside the mark) and then runs the old process's ``SessionEnd`` itself, late, as the owner's
hooks ran. Each fails on rc/0.10.3. The real ends still release: the agent's own end while
its row is live, ``fleet stop``, and the stop of a paused agent. Over the fleet's fake tmux
(tests/test_fleet_service.py); the move on its own scratch home
(tests/test_home_move_pauses_and_resumes.py); Codex with its hooks as 0.162.1 sends them
(tests/test_codex_fleet_parity.py).
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import paths
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo, TeamTask
from aisquare.services import fleet as fleet_service
from aisquare.services import home_migration
from aisquare.services import team as team_service
from aisquare.services.home_migration import PausedAgent
from tests import test_codex_account_switch as switch_suite
from tests import test_codex_fleet_parity as codex_suite
from tests import test_fleet_service as fleet_suite
from tests.installer_seams import no_real_installer  # noqa: F401 — autouse, applied by import
from tests.test_codex_fleet_parity import THREAD_ONE, Codex, _rollout
from tests.test_fleet_pause_resume import (  # noqa: F401 — fixtures pytest finds by name
    Fleet,
    _coder_label,
    _row,
    _task,
    fleet,
    tmux,
)
from tests.test_fleet_service import PANE_PID, FakeTmux, _events, _with_transcript
from tests.test_home_migration import keychain, old_home, user_home  # noqa: F401
from tests.test_home_move_pauses_and_resumes import Home, _rows, home  # noqa: F401

# The Codex suites' fixtures, bound here so pytest finds them for this module's tests.
codex_on_path = switch_suite.codex_on_path
codex_agent = codex_suite.codex_agent
repo = fleet_suite.repo
project = fleet_suite.project

OLD_PID = 31337
"""The pid of the process the pause, the restart or the resume stopped: never the pane's."""


def _late_end(
    agent: FleetAgent,
    monkeypatch: pytest.MonkeyPatch,
    *,
    pid: int | None = OLD_PID,
    window: bool = True,
) -> None:
    """``agent``'s process's own ``SessionEnd``, run now, after whatever stopped it returned,
    as a window killed outright or a hook slower than the exit runs it. ``pid`` is the
    ``CLAUDE_PID`` it hands its hooks; ``window``, whether its window's
    ``AISQUARE_FLEET_AGENT`` (``agent``'s row) reaches them."""
    assert agent.session_id is not None
    with monkeypatch.context() as env:
        env.delenv("CLAUDE_PID", raising=False)
        env.delenv("AISQUARE_FLEET_AGENT", raising=False)
        if pid is not None:
            env.setenv("CLAUDE_PID", str(pid))
        if window:
            env.setenv("AISQUARE_FLEET_AGENT", agent.id)
        team_service.hook_session_end(agent.session_id, agent.cwd, reason="other")


def _resumable(agent: FleetAgent, tmp_path: Path) -> None:
    """Its transcript on disk, named on its board row: a resume keeps its session id."""
    transcript = tmp_path / f"{agent.session_id}.jsonl"
    transcript.write_text('{"type":"user"}\n', encoding="utf-8")
    _with_transcript(agent, transcript)


def _held(task: TeamTask, session_id: str | None) -> None:
    """``task`` is still being worked, by ``session_id``."""
    found = _task(task)
    assert (found.status, found.claimed_by) == ("doing", session_id)


def _released(task: TeamTask) -> None:
    found = _task(task)
    assert (found.status, found.claimed_by) == ("todo", None)


def _released_why(where: ProjectInfo) -> list[str]:
    return _events(where, "task_released")


# --- the pause by hand: `fleet pause`, or the agent's window killed outright ------------------


@pytest.mark.parametrize("how", ["fleet-pause", "forced"])
def test_a_late_end_after_a_pause_by_hand_keeps_the_claim_and_the_resume_finds_it(
    fleet: Fleet,  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    coder = fleet.agents[_coder_label(fleet, "alpha")]
    _resumable(coder, tmp_path)
    tmux.honours_exit = False  # the agent ignores /exit: the kill decides

    if how == "fleet-pause":
        report = fleet_service.bulk("pause", projects=[fleet.alpha])
        assert report.ok, report.summary()
    else:
        fleet_service.pause_agent(fleet.alpha, coder.label, agent_id=coder.id, force=True)
    assert coder.pane_id in tmux.killed
    _late_end(coder, monkeypatch)

    _held(fleet.tasks["alpha"], coder.session_id)
    assert _released_why(fleet.alpha) == []
    report = fleet_service.bulk("resume", projects=[fleet.alpha])
    assert report.ok, report.summary()
    started = _row_now(fleet.alpha, coder.label)
    assert started.id != coder.id and started.session_id == coder.session_id, "resumed"
    _held(fleet.tasks["alpha"], coder.session_id)


def _row_now(where: ProjectInfo, label: str) -> FleetAgent:
    with store_session() as store:
        [row] = [a for a in store.fleet_agents(where.id, live_only=True) if a.label == label]
    return row


# --- the home's move: its pause, its steps, its resume ----------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="the move's fake `security` is a POSIX script")
def test_a_late_end_after_the_move_s_pause_keeps_the_claim_and_its_resume_finds_it(
    home: Home,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owner's move, as it ran: each agent's end landing after the move paused it."""
    assert paths.home_of()[0] == home.old and home.old.is_relative_to(home.user), "scratch"
    home.tmux.honours_exit = False
    pause_agent = home_migration._pause_agent
    late: list[str] = []

    def paused_then_its_late_end(agent: PausedAgent, *, force: bool) -> None:
        pause_agent(agent, force=force)
        late.append(agent.label)
        _late_end(_row(agent.agent_id), monkeypatch)

    monkeypatch.setattr(home_migration, "_pause_agent", paused_then_its_late_end)

    result = CliRunner().invoke(app, ["move-home", "--yes"])

    assert result.exit_code == 0, result.output
    assert paths.home_of() == (home.new, paths.NEW), "moved"
    assert sorted(late) == ["coder-1", "manager", "manager"]
    coder = home.agents["beta/coder-1"]
    resumed = _rows(home.beta)["coder-1"]
    assert resumed.ended_at is None and resumed.session_id == coder.session_id
    _held(home.tasks["beta"], coder.session_id)
    assert _released_why(home.beta) == []
    # The coder paused before the move stays paused, its claim with it.
    _held(home.tasks["alpha"], home.agents["alpha/coder-1"].session_id)


# --- restart: the gap between its stop and its replacement, and the resumed session -----------


@pytest.mark.parametrize("resumed", [True, False], ids=["same-session", "fresh"])
def test_a_late_end_in_a_restart_s_gap_keeps_the_claim_for_its_replacement(
    fleet: Fleet,  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    resumed: bool,
) -> None:
    """``restart`` takes the hand-over's mark back once its stop returns, then starts the
    replacement: the same session resumed, or a fresh one that takes the claims over."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    coder = fleet.agents[_coder_label(fleet, "alpha")]
    if resumed:
        _resumable(coder, tmp_path)
    tmux.honours_exit = False
    respawn = fleet_service._respawn

    def late_end_then_respawn(*args: object, **kwargs: object) -> object:
        _late_end(coder, monkeypatch)
        return respawn(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(fleet_service, "_respawn", late_end_then_respawn)

    receipt = fleet_service.restart(fleet.alpha, coder.label)

    started = receipt.started
    assert receipt.resumed is resumed
    assert (started.session_id == coder.session_id) is resumed
    _held(fleet.tasks["alpha"], started.session_id)
    assert _released_why(fleet.alpha) == []


@pytest.mark.parametrize("told_by", ["its-pid", "its-window"])
def test_the_old_process_s_late_end_after_a_resume_leaves_the_resumed_session_its_claim(
    fleet: Fleet,  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    told_by: str,
) -> None:
    """The same session runs on in a new process; the end is the old process's. Told by the
    pid Claude Code hands its hooks, or by the window the old process ran in (the one proof
    an agent that hands no pid has)."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    coder = fleet.agents[_coder_label(fleet, "alpha")]
    _resumable(coder, tmp_path)
    tmux.honours_exit = False
    receipt = fleet_service.restart(fleet.alpha, coder.label)
    started = receipt.started
    assert receipt.resumed and started.session_id == coder.session_id
    tmux.pids[started.pane_id] = PANE_PID  # the resumed process

    if told_by == "its-pid":
        _late_end(coder, monkeypatch, pid=OLD_PID, window=False)
    else:
        _late_end(coder, monkeypatch, pid=None, window=True)

    _held(fleet.tasks["alpha"], coder.session_id)
    assert _released_why(fleet.alpha) == []
    assert _row(started.id).ended_at is None


def test_the_first_process_s_late_end_after_its_resumed_row_was_paused_keeps_the_claim(
    fleet: Fleet,  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A restart that resumes the session gives the agent a new row, and the process it
    stopped still names the first in its window. Its end, landing once the new row is
    paused, is still one the fleet caused: any row of the session counts, not only its
    newest, or a pause's claims went with it."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    coder = fleet.agents[_coder_label(fleet, "alpha")]
    _resumable(coder, tmp_path)
    tmux.honours_exit = False
    receipt = fleet_service.restart(fleet.alpha, coder.label)
    started = receipt.started
    assert receipt.resumed and started.id != coder.id and started.session_id == coder.session_id
    fleet_service.pause_agent(fleet.alpha, coder.label, agent_id=started.id)

    _late_end(coder, monkeypatch)  # the first process: its window names the first row
    _late_end(started, monkeypatch)  # the resumed one's, as its pause left it

    _held(fleet.tasks["alpha"], coder.session_id)
    assert _released_why(fleet.alpha) == []
    report = fleet_service.bulk("resume", projects=[fleet.alpha])
    assert report.ok, report.summary()
    _held(fleet.tasks["alpha"], coder.session_id)


# --- Codex: its pause, and its resume, with its hooks as 0.162.1 sends them -------------------


def test_a_codex_agent_s_late_end_after_its_pause_and_after_its_resume_keeps_its_claim(
    codex_agent: tuple[Codex, TeamTask],
    tmux: FakeTmux,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Codex hands its hooks no pid, so only its window tells the old process from the new.
    Then the resumed process's own end is a real one, and releases."""
    codex, task = codex_agent
    _rollout(codex, THREAD_ONE)
    codex.start(THREAD_ONE)
    first = codex.board_id(THREAD_ONE)
    team_service.claim_task(task.id, session_ref=first)
    tmux.honours_exit = False

    fleet_service.pause_agent(codex.project, codex.agent.label, agent_id=codex.agent.id)
    codex.become()
    codex.hook("SessionEnd", THREAD_ONE, reason="other")  # the paused process's, late

    _held(task, first)
    monkeypatch.delenv("AISQUARE_FLEET_AGENT")  # the owner resumes it, from their own shell
    receipt = fleet_service.restart(codex.project, codex.agent.label, verb="resume")
    assert receipt.resumed and receipt.started.session_id == first
    _held(task, first)
    codex.become()
    codex.hook("SessionEnd", THREAD_ONE, reason="other")  # the same, later still
    _held(task, first)
    assert _released_why(codex.project) == []

    resumed = Codex(receipt.started, codex.project, codex.home, tmux, monkeypatch, launch="b")
    resumed.hook("SessionEnd", THREAD_ONE, reason="other")  # the resumed process's own end
    _released(task)


# --- the real ends still release --------------------------------------------------------------


@pytest.mark.parametrize("told_by", ["its-own-pid", "nothing-to-tell-it-by"])
def test_an_agent_s_own_end_while_its_row_runs_releases_its_claim(
    fleet: Fleet,  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    told_by: str,
) -> None:
    """The person ends the agent in its window: its row is live and the end is its own."""
    coder = fleet.agents[_coder_label(fleet, "alpha")]
    tmux.pids[coder.pane_id] = PANE_PID

    if told_by == "its-own-pid":
        _late_end(coder, monkeypatch, pid=PANE_PID, window=True)
    else:
        _late_end(coder, monkeypatch, pid=None, window=False)

    _released(fleet.tasks["alpha"])
    assert any("session ended" in text for text in _released_why(fleet.alpha))


def test_a_stop_releases_and_its_late_end_holds_nothing_back(
    fleet: Fleet,  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    coder = fleet.agents[_coder_label(fleet, "alpha")]
    tmux.honours_exit = False

    fleet_service.stop(fleet.alpha, coder.label, agent_id=coder.id)
    _late_end(coder, monkeypatch)

    _released(fleet.tasks["alpha"])
    assert any("agent stopped" in text for text in _released_why(fleet.alpha))


def test_a_paused_agent_its_owner_stops_gives_its_claim_back(
    fleet: Fleet,  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The late end parks the claim for a resume; the owner's stop of the paused agent says
    none is coming."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    coder = fleet.agents[_coder_label(fleet, "alpha")]
    tmux.honours_exit = False
    fleet_service.pause_agent(fleet.alpha, coder.label, agent_id=coder.id)
    _late_end(coder, monkeypatch)
    _held(fleet.tasks["alpha"], coder.session_id)

    fleet_service.stop(fleet.alpha, coder.label, agent_id=coder.id)

    _released(fleet.tasks["alpha"])
    assert _row(coder.id).paused_at is None


# --- a session the fleet ended, then resumed by hand: its end is the person's ----------------

HAND_PID = 27182
"""A process the person started: ``claude --resume <id>`` in a terminal of their own."""


@contextmanager
def _by_hand(monkeypatch: pytest.MonkeyPatch, window: str | None) -> Iterator[None]:
    """Run as a process the person started: its own pid, and no fleet window, or the one
    of another agent (a shell in its pane)."""
    with monkeypatch.context() as env:
        env.delenv("AISQUARE_FLEET_AGENT", raising=False)
        env.setenv("CLAUDE_PID", str(HAND_PID))
        if window is not None:
            env.setenv("AISQUARE_FLEET_AGENT", window)
        yield


@pytest.mark.parametrize("ended", ["stopped", "paused"])
@pytest.mark.parametrize("where", ["a-terminal", "another-agent-s-window"])
def test_a_session_the_fleet_ended_then_resumed_by_hand_releases_its_claim_at_its_end(
    fleet: Fleet,  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    ended: str,
    where: str,
) -> None:
    """Review of #792, MAJOR 1: the person runs the session again outside the fleet
    (``claude --resume <id>``, ``claude -c``), it works a task, and they end it. Its end
    found the row the fleet had ended and parked the claim: ``doing``, on an ended session
    that prune skips and nothing shows. It is a real end, and releases, as it did before."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    coder = fleet.agents[_coder_label(fleet, "alpha")]
    session = coder.session_id
    assert session is not None
    task = fleet.tasks["alpha"]
    tmux.honours_exit = False
    if ended == "stopped":
        fleet_service.stop(fleet.alpha, coder.label, agent_id=coder.id)
        _released(task)
    else:
        fleet_service.pause_agent(fleet.alpha, coder.label, agent_id=coder.id)
        _held(task, session)
    window = None if where == "a-terminal" else fleet.agents["alpha/manager"].id

    with _by_hand(monkeypatch, window):
        team_service.hook_session_start(session, coder.cwd, "resume")
        if ended == "stopped":
            team_service.claim_task(task.id, session_ref=session)
        _held(task, session)
        team_service.hook_session_end(session, coder.cwd, reason="prompt_input_exit")

    _released(task)
    assert any("session ended" in text for text in _released_why(fleet.alpha))
