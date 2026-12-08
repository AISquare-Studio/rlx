"""RA10 (#41): a manager on standby is present to every reader of presence.

A manager waiting on its person (``team standby``, or watch's look at a turn that ended on a
question to its person) fires no hook, so its session's ``last_seen_at`` stops. At 30 minutes
every reader of presence read it as gone: the captain's queue sent its coders' questions to the
owner, the watcher filed it as a stale agent for the manager itself, the board and asq's team
block marked it ``(stale)`` in red, and ``team prune`` ended it.

Standby is known by its mark while ``team.standby_of`` says it holds, and read through one
rule (``team.standing_by``, ``team.present``). A manager really gone still reads gone at once,
whatever mark outlived it: its session ended, its fleet row ended (stopped, paused, reaped, a
crash a listing recorded), or its row reads lost, exited or out of reach in a listing. One no
fleet row holds (started by hand) is bound by the agent process its ``team standby`` ran under:
gone once that process is, and where no process could be told, after a day of quiet.

Each test fails on rc b545777b, where nothing reads standby: its first assertion is the live
standby manager. What a gone one reads, and a quiet agent NOT on standby, follow in the same
test, so neither can be lost to a rule that reads every quiet manager as present.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Static
from typer.testing import CliRunner

from aisquare.cli import watch
from aisquare.cli.app import app
from aisquare.cli.ui.board import BoardPanel
from aisquare.core import procs
from aisquare.core.config import WatchSettings
from aisquare.core.orchestrator import team_project
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxError
from aisquare.models import (
    EndedBy,
    FleetAgent,
    FleetAgentState,
    FleetAgentStatus,
    ProjectInfo,
    TeamEvent,
    TeamSession,
)
from aisquare.services import fleet as fleet_service
from aisquare.services import mcp_host
from aisquare.services import team as team_service
from aisquare.services import watch as watch_service
from aisquare.services.captain import queue
from tests.fleet_fakes import list_agents_as
from tests.projects import add_project
from tests.ui_workers import settle_page

MANAGER = "mgr-ra10-0000-0000-0000-000000000001"
CODER = "cdr-ra10-0000-0000-0000-000000000002"
GATE = "gte-ra10-0000-0000-0000-000000000003"
"""A coder mid-task, quiet past the window: a long gate, which stays stale news."""
OLD_MANAGER = "mgr-ra10-0000-0000-0000-000000000004"
QUIET = timedelta(minutes=45)


@pytest.fixture(autouse=True)
def work_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    work = tmp_path / "repo"
    work.mkdir()
    monkeypatch.chdir(work)
    add_project(work)
    return work


@pytest.fixture(autouse=True)
def no_nudge(monkeypatch: pytest.MonkeyPatch) -> None:
    """No tmux: the readers under test read the store and the listing a test scripts."""
    monkeypatch.setattr(fleet_service, "nudge_manager", lambda *_, **__: False)


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def _start(runner: CliRunner, monkeypatch: pytest.MonkeyPatch, sid: str, role: str) -> str:
    """``sid``'s session start as a ``role``; what its hook printed."""
    monkeypatch.setenv("AISQUARE_ROLE", role)
    payload = json.dumps({"cwd": str(Path.cwd()), "session_id": sid, "source": "startup"})
    result = runner.invoke(app, ["hook", "session-start"], input=payload)
    monkeypatch.delenv("AISQUARE_ROLE")
    assert result.exit_code == 0, result.output
    return result.output


def _session(sid: str) -> TeamSession:
    with store_session() as store:
        found = store.get_session(sid)
    assert found is not None
    return found


def _quiet(sid: str, by: timedelta = QUIET) -> None:
    """``sid`` last seen ``by`` ago: what every reader of presence judges on."""
    with store_session() as store:
        store.upsert_session(
            _session(sid).model_copy(update={"last_seen_at": datetime.now(tz=UTC) - by})
        )


def _standby(sid: str, why: str = "explicit") -> None:
    with store_session() as store:
        team_service.begin_standby(store, _session(sid), why=why)


def _row(board: str, label: str, sid: str) -> FleetAgent:
    with store_session() as store:
        return store.upsert_fleet_agent(
            FleetAgent(
                id=f"agt_{label}",
                project_id=board,
                label=label,
                role=label.split("-")[0],
                pane_id="%9",
                tmux_socket="ra10-nobody",
                session_id=sid,
                cwd=Path("/w"),
                created_at=datetime.now(tz=UTC) - timedelta(hours=2),
            )
        )


def _end_row(row: FleetAgent, how: EndedBy = "died") -> None:
    with store_session() as store:
        store.end_fleet_agent(row.id, exit_status=1 if how == "died" else None, ended_by=how)


def _status(row: FleetAgent, state: FleetAgentState, *, held: bool = False) -> FleetAgentStatus:
    with store_session() as store:
        agent = store.get_fleet_agent(row.id) or row
        session = store.get_session(row.session_id or "")
    return FleetAgentStatus(agent=agent, state=state, session=session, held=held)


def _say(board: str, kind: str, *, by: str, to: str | None = None, text: str = "") -> TeamEvent:
    with store_session() as store:
        return team_service._emit(
            store, board, kind, text or f"{kind} by {by[:3]}", session_id=by, to_role=to
        )


@pytest.fixture
def board(runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> str:
    """A manager and a coder on the board, the manager on standby and quiet past the window,
    the coder fresh; the board's id."""
    _start(runner, monkeypatch, MANAGER, "manager")
    _start(runner, monkeypatch, CODER, "coder")
    _standby(MANAGER)
    _quiet(MANAGER)
    return team_project(Path.cwd()).id


@pytest.fixture
def listing(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[FleetAgentStatus]]:
    """What ``fleet_service.list_agents`` answers: the list a test fills. No pane is read: a
    waiting agent's screen is empty."""
    rows: list[FleetAgentStatus] = []
    list_agents_as(monkeypatch, lambda project: list(rows))
    monkeypatch.setattr(queue.StoreSources, "pane_tail", lambda self, status: [])
    yield rows


def _project() -> ProjectInfo:
    return team_project(Path.cwd())


def _standing(**kwargs: Any) -> frozenset[str]:
    with store_session() as store:
        return team_service.standing_by(store, store.team_sessions(_project().id), **kwargs)


# --- the one rule ------------------------------------------------------------------------------


@pytest.mark.parametrize("why", ["explicit", "asked"])
def test_standby_is_known_by_its_mark_while_it_holds(
    why: str, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mark of either kind makes a quiet manager present; ``asked`` holds only while nothing
    is in flight, as ``standby_of`` says, and ``explicit`` holds with work in flight."""
    _start(runner, monkeypatch, MANAGER, "manager")
    _start(runner, monkeypatch, CODER, "coder")
    _quiet(MANAGER)
    assert _standing() == frozenset(), "quiet with no mark: no standby"
    _standby(MANAGER, why)
    assert _standing() == {MANAGER}
    assert team_service.present(_session(MANAGER), datetime.now(tz=UTC), _standing())
    added = runner.invoke(app, ["--json", "task", "add", "the work", "--as", MANAGER[:8]])
    task_id = json.loads(added.output)["id"]
    claimed = runner.invoke(app, ["task", "claim", task_id, "--as", CODER[:8]])
    assert claimed.exit_code == 0, claimed.output
    _quiet(MANAGER)  # its own command was a sign of life
    assert _standing() == ({MANAGER} if why == "explicit" else frozenset())
    with store_session() as store:
        assert store.get_meta(team_service.STANDBY_META + MANAGER) is not None, "read, not tidied"


def test_a_fresh_session_needs_no_standby_and_a_reader_writes_nothing(board: str) -> None:
    """Fresh, a session is present by its hooks; ``standing_by`` names only the quiet ones it
    makes present, so a fresh manager reads as it always did."""
    _quiet(MANAGER, timedelta(minutes=5))
    assert _standing() == frozenset()
    assert team_service.present(_session(MANAGER), datetime.now(tz=UTC))


@pytest.mark.parametrize("how", ["died", "stopped", "session"])
def test_a_standby_manager_whose_session_or_fleet_row_ended_is_gone(how: str, board: str) -> None:
    """Live on standby while it runs; gone once its fleet row ends (a crash a listing recorded,
    a stop, a pause, a reap), or once its session ends (``SessionEnd``, a prune) where no fleet
    row ever held it, whatever mark outlived it."""
    row = _row(board, "manager", MANAGER) if how != "session" else None
    assert _standing(ask=False) == {MANAGER}
    with store_session() as store:
        if row is not None:
            store.end_fleet_agent(row.id, exit_status=1, ended_by=how)  # type: ignore[arg-type]
        else:
            store.end_session(MANAGER, release_claims=False)
    assert _standing(ask=False) == frozenset()
    with store_session() as store:
        assert store.get_meta(team_service.STANDBY_META + MANAGER) is not None, "the mark outlived"
    if row is None:
        # Its end stamps it seen; ended and quiet as a reader may hold it, it still never stands.
        ended = _session(MANAGER)
        assert ended.ended_at is not None
        aged = ended.model_copy(update={"last_seen_at": datetime.now(tz=UTC) - QUIET})
        with store_session() as store:
            assert team_service.standing_by(store, [aged], ask=False) == frozenset()


@pytest.mark.parametrize(
    ("state", "held", "gone"),
    [
        ("waiting", False, False),
        ("unknown", False, False),  # tmux could not say: not gone
        ("lost", False, True),
        ("exited", False, True),
        ("paused", False, True),
        ("unknown", True, True),  # held by another tmux server: out of reach
    ],
)
def test_a_standby_manager_whose_row_reads_gone_in_a_listing_is_gone(
    state: FleetAgentState, held: bool, gone: bool, board: str
) -> None:
    row = _row(board, "manager", MANAGER)
    assert _standing(rows=[_status(row, "waiting")]) == {MANAGER}
    expected = frozenset() if gone else {MANAGER}
    assert _standing(rows=[_status(row, state, held=held)]) == expected


def test_without_a_listing_the_row_itself_is_asked(
    board: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reader with no listing (the text board, prune) asks the candidate's own live row, once;
    a row tmux cannot be asked about stands by as its store says."""
    row = _row(board, "manager", MANAGER)
    asked: list[str] = []

    def status_of(agent: FleetAgent, **_: Any) -> FleetAgentStatus:
        asked.append(agent.id)
        return _status(agent, "lost")

    monkeypatch.setattr(fleet_service, "status_of", status_of)
    assert _standing() == frozenset(), "its pane gone"
    assert asked == [row.id]

    def unanswered(agent: FleetAgent, **_: Any) -> FleetAgentStatus:
        raise TmuxError("no server")

    monkeypatch.setattr(fleet_service, "status_of", unanswered)
    assert _standing() == {MANAGER}


def test_a_session_with_one_running_row_is_there() -> None:
    """A resume that kept its session id beside the row it ended: the running row says it is."""
    now = datetime.now(tz=UTC)

    def status(n: int, state: FleetAgentState) -> FleetAgentStatus:
        agent = FleetAgent(
            id=f"agt_{n}",
            project_id="prj",
            label="manager",
            role="manager",
            pane_id=f"%{n}",
            session_id=MANAGER,
            cwd=Path("/w"),
            created_at=now,
        )
        return FleetAgentStatus(agent=agent, state=state)

    assert team_service.gone_in([status(1, "exited")]) == {MANAGER}
    assert team_service.gone_in([status(1, "exited"), status(2, "waiting")]) == frozenset()


# --- the captain's queue: who a question to the manager is for, and stale agents ---------------


def test_a_standby_managers_questions_stay_its_own_and_it_is_no_stale_agent(
    board: str, listing: list[FleetAgentStatus]
) -> None:
    """R1 and R2: a coder's question to a manager on standby is the manager's, and the manager
    waiting quietly is no stale agent. Its row lost, the question is the owner's again and the
    row says so."""
    row = _row(board, "manager", MANAGER)
    listing.append(_status(row, "waiting"))
    _say(board, "question", by=CODER, to="manager", text="which branch?")
    now = datetime.now(tz=UTC)

    seen = queue.observe(queue.StoreSources(), cursors={}, now=now)
    kinds = [(o.kind, o.text) for o in seen.observations]
    assert kinds == [], kinds

    listing[:] = [_status(row, "lost")]
    seen = queue.observe(queue.StoreSources(), cursors={}, now=now)
    kinds = sorted((o.kind, o.text) for o in seen.observations)
    assert kinds == [("question", "which branch?"), ("stale", "manager is lost")], kinds


def test_a_manager_quiet_with_no_standby_is_stale_as_before(
    board: str, listing: list[FleetAgentStatus]
) -> None:
    """The control: the same manager, its standby ended by its person's prompt, reads as rc did."""
    row = _row(board, "manager", MANAGER)
    listing.append(_status(row, "waiting"))
    _say(board, "question", by=CODER, to="manager", text="which branch?")
    now = datetime.now(tz=UTC)
    assert queue.observe(queue.StoreSources(), cursors={}, now=now).observations == []
    with store_session() as store:
        team_service.standby_turn_began(store, MANAGER, by_person=True)
    _quiet(MANAGER)  # the prompt's turn is over, and it is quiet again
    seen = queue.observe(queue.StoreSources(), cursors={}, now=now)
    kinds = sorted(o.kind for o in seen.observations)
    assert kinds == ["question", "stale"], kinds


def test_the_watcher_files_no_standby_manager_but_still_a_long_gate(
    board: str, listing: list[FleetAgentStatus], runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2 as the watcher reads it (``Watcher.stale``): the manager on standby is no item, and a
    coder quiet past its window mid-task (a long gate) still is, as today."""
    _start(runner, monkeypatch, GATE, "coder")
    added = runner.invoke(app, ["--json", "task", "add", "the gate", "--as", MANAGER[:8]])
    claimed = runner.invoke(
        app, ["task", "claim", json.loads(added.output)["id"], "--as", GATE[:8]]
    )
    assert claimed.exit_code == 0, claimed.output
    _quiet(GATE)
    _quiet(MANAGER)
    manager, gate = _row(board, "manager", MANAGER), _row(board, "coder-gate", GATE)
    listing[:] = [_status(manager, "waiting"), _status(gate, "waiting")]
    watcher = watch_service.Watcher(
        WatchSettings(auto_stop=False), needs_sources=lambda: [], stale=True
    )
    summaries = [item.summary for item in watcher.stale(datetime.now(tz=UTC))]
    assert summaries == [f"coder-gate {queue.QUIET} for 45 min"], summaries


# --- the boards ---------------------------------------------------------------------------------


def _line(text: str, name: str) -> str:
    """The one line of ``text`` that names ``name`` with a presence mark."""
    marks = (team_service.STALE_MARK, team_service.STANDBY_MARK)
    found = [line for line in text.splitlines() if name in line and any(m in line for m in marks)]
    assert len(found) == 1, (name, text)
    return found[0]


def _markup(static: Static) -> str:
    visual = static.visual
    return str(getattr(visual, "markup", visual))


@pytest.mark.parametrize("person", [False, True])
def test_the_board_says_a_standby_manager_is_on_standby(
    person: bool, board: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R3: ``aisquare board`` (a person's and an agent's) and the MCP board mark it
    ``(on standby)`` where a quiet one is ``(stale)``. Its row ended, it is stale again."""
    monkeypatch.setattr(team_service, "read_by_an_agent", lambda: not person)
    project, sessions, tasks, events = team_service.board_data()
    names = {MANAGER: "manager", CODER: "coder"} if person else None
    shown = team_service.render_board(project, sessions, tasks, events, names=names)
    line = _line(shown, "manager")
    assert team_service.STANDBY_MARK in line and team_service.STALE_MARK not in line, line
    _end_row(_row(board, "manager", MANAGER))
    shown = team_service.render_board(project, sessions, tasks, events, names=names)
    line = _line(shown, "manager")
    assert team_service.STALE_MARK in line and team_service.STANDBY_MARK not in line, line


def test_an_agent_starting_reads_the_standby_manager_on_its_board(
    board: str, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R3 at a session start: the board the hook gives a new agent."""
    said = _start(runner, monkeypatch, GATE, "coder")
    line = _line(said, f"{MANAGER[:8]} manager")
    assert team_service.STANDBY_MARK in line and team_service.STALE_MARK not in line, line


def test_board_w_and_the_team_block_mark_standby_not_stale(
    board: str, listing: list[FleetAgentStatus]
) -> None:
    """R4: ``board -w``'s frame and asq's team block (``cli.watch._session_lines``), from the
    board read's standby (``BoardRead.standing``, read with no tmux) less the rows the listing
    says are gone. ``(stale)`` is red; standby is not."""
    row = _row(board, "manager", MANAGER)
    listing.append(_status(row, "waiting"))
    assert team_service.board_read(project=_project()).standing == {MANAGER}, "a whole read"
    read = team_service.board_read(project=_project(), closed=False, sessions=())
    assert read.standing == {MANAGER}, "a paged read"
    frame = watch.board_frame(40, 200, _project()).plain
    line = _line(frame, "manager")
    assert team_service.STANDBY_MARK in line and team_service.STALE_MARK not in line, line

    lines = watch._session_lines(read.sessions, {}, fleet=listing, standing=read.standing)
    marks = [(span.style, lines.plain[span.start : span.end]) for span in lines.spans]
    assert ("dim", f"  {team_service.STANDBY_MARK}") in marks

    listing[:] = [_status(row, "lost")]
    frame = watch.board_frame(40, 200, _project()).plain
    assert team_service.STALE_MARK in _line(frame, "manager")
    lines = watch._session_lines(read.sessions, {}, fleet=listing, standing=read.standing)
    marks = [(span.style, lines.plain[span.start : span.end]) for span in lines.spans]
    assert ("red dim", f"  {team_service.STALE_MARK}") in marks


class _OneBoard(App[None]):
    def __init__(self, project: ProjectInfo) -> None:
        super().__init__()
        self.project = project

    def compose(self) -> ComposeResult:
        yield BoardPanel(self.project, interval=3600, id="board")


def test_asqs_board_panel_shows_the_standby_and_takes_it_off_a_lost_row(board: str) -> None:
    """R4 in asq: the panel's read hands its standby to the team block; the fleet rows the host
    hands in say which are gone, with no read of the panel's own."""
    row = _row(board, "manager", MANAGER)

    async def go() -> tuple[str, str, str]:
        app = _OneBoard(_project())
        async with app.run_test(size=(200, 50)):
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            team = panel.query_one("#sessions", Static)
            first = _markup(team)
            panel.show_agents([_status(row, "waiting")])
            await settle_page(app)
            waiting = _markup(team)
            panel.show_agents([_status(row, "lost")])
            await settle_page(app)
            return first, waiting, _markup(team)

    first, waiting, lost = asyncio.run(go())
    for shown in (first, waiting):
        line = _line(shown, "manager")
        assert team_service.STANDBY_MARK in line and team_service.STALE_MARK not in line, line
    assert team_service.STALE_MARK in _line(lost, "manager")


# --- prune --------------------------------------------------------------------------------------


def test_prune_spares_a_standby_manager_and_still_ends_a_true_ghost(
    board: str, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R5: ``team prune`` ends sessions quiet past its window. A manager on standby is present
    and stays; a ghost goes, a quiet coder and a manager whose mark outlived its ended row."""
    _start(runner, monkeypatch, OLD_MANAGER, "manager")
    _start(runner, monkeypatch, GATE, "coder")
    _standby(OLD_MANAGER)
    _end_row(_row(board, "manager-old", OLD_MANAGER), "stopped")
    _quiet(OLD_MANAGER)
    _quiet(GATE)
    _quiet(MANAGER)
    report = team_service.prune_sessions()
    assert sorted(p.id for p in report.pruned) == sorted([OLD_MANAGER, GATE])
    assert _session(MANAGER).ended_at is None
    assert _session(OLD_MANAGER).ended_at is not None
    assert team_service.prune_sessions(older_than_minutes=10).pruned == []


# --- a manager started by hand: bound by its process (MINOR 1 of #8076) ---------------------------


@pytest.fixture
def sleeper() -> Iterator[subprocess.Popen[bytes]]:
    """A real process, in place of the agent of a manager started by hand (its ``CLAUDE_PID``)."""
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    yield process
    process.kill()
    process.wait()


def _standby_under(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, pid: int | None, *, its_own: bool = True
) -> dict[str, Any]:
    """``team standby --as`` the manager, run in a shell of the agent process ``pid`` (its
    ``CLAUDE_PID``, which Claude Code exports to its tools), this command its child when
    ``its_own``; the mark it wrote."""
    with monkeypatch.context() as scoped:
        if pid is not None:
            scoped.setenv("CLAUDE_PID", str(pid))
            if its_own:
                scoped.setattr(mcp_host, "parent_pid", lambda: pid)
        result = runner.invoke(app, ["team", "standby", "--as", MANAGER[:8]])
    assert result.exit_code == 0, result.output
    with store_session() as store:
        mark: dict[str, Any] = json.loads(store.get_meta(team_service.STANDBY_META + MANAGER) or "")
    return mark


def _pruned(**kwargs: Any) -> list[str]:
    return sorted(p.id for p in team_service.prune_sessions(**kwargs).pruned)


def test_a_hand_standby_holds_while_its_process_runs_and_is_gone_once_it_is_killed(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    listing: list[FleetAgentStatus],
    sleeper: subprocess.Popen[bytes],
) -> None:
    """A manager no fleet row holds stands by while the process its ``team standby`` ran under
    runs. Killed with no ``SessionEnd`` (its terminal closed), it reads gone at once: its
    coders' questions are the owner's again, and a prune ends it."""
    _start(runner, monkeypatch, MANAGER, "manager")
    _start(runner, monkeypatch, CODER, "coder")
    mark = _standby_under(runner, monkeypatch, sleeper.pid)
    told = procs.inspect(sleeper.pid)
    assert told is not None
    assert (mark["pid"], mark["started"]) == (sleeper.pid, told.started), mark
    _quiet(MANAGER)
    _say(_project().id, "question", by=CODER, to="manager", text="which branch?")
    now = datetime.now(tz=UTC)
    assert _standing() == _standing(ask=False) == {MANAGER}, "its process runs"
    assert queue.observe(queue.StoreSources(), cursors={}, now=now).observations == []
    assert _pruned(dry_run=True) == []

    sleeper.kill()
    sleeper.wait()
    assert _standing() == _standing(ask=False) == frozenset()
    seen = queue.observe(queue.StoreSources(), cursors={}, now=now)
    assert ("question", "which branch?") in [(o.kind, o.text) for o in seen.observations]
    assert _pruned() == [MANAGER]
    assert _session(MANAGER).ended_at is not None


def test_a_hand_standby_whose_pid_went_to_another_process_is_gone(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, sleeper: subprocess.Popen[bytes]
) -> None:
    """The process the mark names ended and its pid went to a newer one, which started at
    another time: not the manager's. A painter (``ask=False``) asks only whether the pid runs."""
    _start(runner, monkeypatch, MANAGER, "manager")
    mark = _standby_under(runner, monkeypatch, sleeper.pid)
    earlier = {**mark, "started": "Thu Jan 1 00:00:00 2026"}
    with store_session() as store:
        store.set_meta(team_service.STANDBY_META + MANAGER, json.dumps(earlier))
    _quiet(MANAGER)
    assert _standing() == frozenset()
    assert _standing(ask=False) == {MANAGER}, "no process asked: the pid runs"
    assert _pruned() == [MANAGER]


@pytest.mark.parametrize("how", ["no pid", "codex", "not its own"])
def test_a_hand_standby_with_no_process_told_stands_by_for_a_day_of_quiet(
    how: str,
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    sleeper: subprocess.Popen[bytes],
) -> None:
    """No process to bound it: no ``CLAUDE_PID``; a Codex manager, whose adapter exports no pid
    (the ``CLAUDE_PID`` its shell holds is another agent's, here one it runs under); or a
    ``CLAUDE_PID`` naming a process this command does not run under. It stands by for 24 hours
    of quiet, then reads gone, and a prune ends it."""
    _start(runner, monkeypatch, MANAGER, "manager")
    if how == "codex":
        with store_session() as store:
            store.upsert_session(_session(MANAGER).model_copy(update={"agent": "codex"}))
    pid = None if how == "no pid" else sleeper.pid
    mark = _standby_under(runner, monkeypatch, pid, its_own=how != "not its own")
    assert "pid" not in mark, mark
    _quiet(MANAGER, timedelta(hours=23))
    assert _standing() == {MANAGER}
    assert _pruned(dry_run=True) == []
    _quiet(MANAGER, timedelta(hours=25))
    assert _standing() == _standing(ask=False) == frozenset()
    assert _pruned() == [MANAGER]


@pytest.mark.parametrize("role", ["coder", "reviewer"])
def test_a_mark_on_a_session_that_is_no_manager_stands_by_nothing(
    role: str, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Standby is a manager's (``team standby`` refuses anyone else): a mark that reached
    another session holds it nowhere, and a prune ends it as any quiet session."""
    _start(runner, monkeypatch, MANAGER, "manager")
    _start(runner, monkeypatch, GATE, role)
    refused = runner.invoke(app, ["team", "standby", "--as", GATE[:8]])
    assert refused.exit_code != 0, refused.output
    _standby(GATE)
    _standby(MANAGER)
    _quiet(GATE)
    _quiet(MANAGER)
    assert _standing() == {MANAGER}
    assert _pruned() == [GATE]
