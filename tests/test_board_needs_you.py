"""What needs you, over the board (#286): the strip, the empty state, and what they read.

The lane reads the needs model (``services.needs``): an agent's need off its fleet row as the
fleet derived it, handed in by the shell (``BoardPanel.show_agents``). These pin what it shows
for a board, and that in asq showing it asks nothing of tmux or the store beyond the tick. A
card in review or blocked is no need (RA1), a stored ``attention`` the fleet's derived state has
moved past is none either (RA2), and a question to the owner is its ❓ line on the Stream, not a
lane row (RA7, ``test_owner_questions_leave_the_lane``).
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Button, DataTable

from aisquare.cli import watch
from aisquare.cli.ui import board as board_mod
from aisquare.cli.ui import board_parts, icons
from aisquare.cli.ui.board import EMPTY_ROW, NOTHING_NEEDS_YOU, BoardPanel, NeedsYou, needs_you
from aisquare.core import event_time
from aisquare.core import tmux as tmux_core
from aisquare.models import (
    FleetAgent,
    FleetAgentStatus,
    ProjectInfo,
    TaskStatus,
    TeamEvent,
    TeamSession,
    TeamTask,
)
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.captain import queue
from tests.fleet_fakes import list_agents_as
from tests.ui_workers import settle_page

CODER_ICON = icons.ROLE_ICON["coder"]
MANAGER_ICON = icons.ROLE_ICON["manager"]

T = TypeVar("T")
#: The panel reads its board with the real clock: a fixed date here aged the board's lines past
#: the captain's horizons (``queue.QUESTION_HORIZON``, a day) a day after it was written.
NOW = datetime.now(UTC).replace(microsecond=0)
PROJECT = ProjectInfo(id="prj_board", root=Path("/tmp/board-project"))


def _session(sid: str, role: str, label: str, state: str = "working") -> TeamSession:
    return TeamSession(
        id=sid,
        project_id=PROJECT.id,
        role=role,
        label=label,
        started_at=NOW - timedelta(minutes=20),
        last_seen_at=NOW - timedelta(minutes=1),
        state=state,
    )


def _task(number: int, title: str, status: TaskStatus) -> TeamTask:
    return TeamTask(
        id=f"tsk_{number:04d}",
        project_id=PROJECT.id,
        number=number,
        key=f"task-{number}",
        title=title,
        status=status,
        created_at=NOW - timedelta(minutes=30),
        updated_at=NOW - timedelta(minutes=5),
    )


def _event(seq: int, session_id: str, kind: str, text: str, **extra: Any) -> TeamEvent:
    return TeamEvent(
        seq=seq,
        id=f"evt_{seq}",
        project_id=PROJECT.id,
        session_id=session_id,
        kind=kind,
        text=text,
        created_at=NOW - timedelta(minutes=10) + timedelta(seconds=seq),
        **extra,
    )


def _row(session: TeamSession, state: str, *, handover_failed: bool = False) -> FleetAgentStatus:
    """``session``'s fleet row in the state the fleet derived for it (``fleet._derive``)."""
    agent = FleetAgent(
        id=f"agt_{session.label}",
        project_id=PROJECT.id,
        label=session.label or session.role,
        role=session.role,
        pane_id=f"%{session.label}",
        session_id=session.id,
        cwd=PROJECT.root,
        created_at=session.started_at,
    )
    return FleetAgentStatus(
        agent=agent, state=state, session=session, handover_failed=handover_failed
    )


MANAGER = _session("ses_manager", "manager", "manager")
CODER = _session("ses_coder", "coder", "coder-auth", state="attention")
FLEET = [_row(MANAGER, "working"), _row(CODER, "attention")]
"""The fleet's frame: ``coder-auth`` on a permission prompt (its derived state ``attention``)."""
LIMITED = _session("ses_limited", "coder", "coder-limit", state="limited")
BOARD_TASKS = [
    _task(1, "wire auth", "doing"),
    _task(2, "fix the login race", "blocked"),
    _task(3, "add the retry", "review"),
    _task(4, "write the docs", "todo"),
]


def test_a_board_counts_what_waits_on_you_and_nothing_else() -> None:
    """1 blocked, 1 in review and 1 pane on a permission prompt: the pane alone (RA1). The
    cards wait on another agent (a reviewer, the manager who routes blocks) and Work lists
    them, and the lane reads no card at all: only the fleet's rows. A working manager is no
    need either."""
    found = needs_you(FLEET, now=NOW)

    assert found.agents == {"waiting": ["coder-auth"]}
    assert found.line() == "needs you: ● 1 waiting — click one to go to it"


def test_a_stored_attention_is_a_need_only_while_the_fleet_derives_it() -> None:
    """RA2: the lane reads the fleet's DERIVED state, as the sidebar does. A row stored
    ``attention`` whose pane printed after the notice (a permission granted: Claude Code fires
    no hook until Stop) derives ``working``: no need. Before a frame came, a stored row alone
    is none either; a fresh prompt (derived ``attention``) is one."""
    granted = needs_you([_row(CODER, "working")], now=NOW)
    no_frame = needs_you(None, now=NOW)
    asking = needs_you(FLEET, now=NOW)

    assert granted == NeedsYou() and granted.line() == NOTHING_NEEDS_YOU
    assert no_frame == NeedsYou()
    assert asking.agents == {"waiting": ["coder-auth"]}


def test_a_card_a_reviewer_gated_and_a_quiet_board_need_nothing() -> None:
    entered = {"created_at": NOW - timedelta(hours=2), "updated_at": NOW - timedelta(hours=1)}
    tasks = [_task(3, "add the retry", "review").model_copy(update=entered)]
    gated = [_event(1, "ses_reviewer", "result", "PASS", task_id="tsk_0003")]

    assert tasks and gated, "the board holds them; the lane reads neither"
    found = needs_you(FLEET[:1], now=NOW)

    assert found == NeedsYou() and found.line() == NOTHING_NEEDS_YOU


# --- the panel ------------------------------------------------------------------------


class Host(App[None]):
    """asq's board: the shell hands it the fleet's frame (``ProjectView.refresh_status``)."""

    def __init__(self, agents: list[FleetAgentStatus] | None = None) -> None:
        super().__init__()
        self.wanted: list[tuple[str, str]] = []
        self.agents = FLEET if agents is None else agents

    def compose(self) -> ComposeResult:
        yield BoardPanel(PROJECT, interval=3600, id="board")

    def on_mount(self) -> None:
        panel = self.query_one(BoardPanel)
        if not panel.standalone:  # board -w's reads its own (Textual runs each class's on_mount)
            panel.show_agents(self.agents)

    def on_board_panel_agent_wanted(self, event: BoardPanel.AgentWanted) -> None:
        self.wanted.append((event.project_id, event.label))


@pytest.fixture
def board(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """The board's one read scripted, and the fleet's agents (which ask tmux), recorded: only
    ``board -w``'s panel reads them (asq's is handed the shell's frame). Any other read is
    recorded and refused: a store session opened by ``services.team`` or the captain's queue,
    or tmux itself. The lane may ask for nothing beyond the tick."""
    frame: dict[str, Any] = {
        "sessions": [MANAGER, CODER],
        "tasks": BOARD_TASKS,
        "events": [],
        "agents": FLEET,
    }
    reads: list[str] = []

    def board_read(**_kwargs: Any) -> team_service.BoardRead:
        reads.append("board_read")
        return team_service.BoardRead(
            PROJECT, frame["sessions"], frame["tasks"], frame["events"], {}
        )

    def refused(name: str) -> Callable[..., Any]:
        def read(*_a: Any, **_k: Any) -> Any:
            reads.append(name)
            raise AssertionError(f"the board read {name}")

        return read

    monkeypatch.setattr(team_service, "board_read", board_read)
    # One clock for the whole test (#823): a card's age and "N new since HH:MM" read NOW, not
    # the wall clock, which moved on between the module's import and the frame.
    monkeypatch.setattr(board_mod, "_now", lambda: NOW)
    monkeypatch.setattr(event_time, "_now", lambda: NOW)
    monkeypatch.setattr(team_service, "store_session", refused("team.store_session"))
    monkeypatch.setattr(queue, "store_session", refused("queue.store_session"))

    def list_agents(project: ProjectInfo, *, live_only: bool = True) -> list[FleetAgentStatus]:
        reads.append("fleet.list_agents")
        return list(frame["agents"]) if project.id == PROJECT.id else []

    monkeypatch.setattr(fleet_service, "list_agents", list_agents)
    monkeypatch.setattr(tmux_core, "_tmux", refused("tmux"))
    frame["reads"] = reads
    yield frame


def drive(
    fn: Callable[[Host, BoardPanel], Awaitable[T]], agents: list[FleetAgentStatus] | None = None
) -> T:
    async def run() -> T:
        app = Host(agents)
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await settle_page(app)
            return await fn(app, app.query_one(BoardPanel))

    return asyncio.run(run())


class StripHost(App[None]):
    """``NeedsYouStrip`` alone, shown :func:`needs_you`'s counts for the scripted board. Inside
    the board, the lane lists each thing instead (B2)."""

    def __init__(self, needs: NeedsYou) -> None:
        super().__init__()
        self.needs = needs
        self.picked: list[str] = []

    def compose(self) -> ComposeResult:
        yield board_mod.NeedsYouStrip(id="needs-you")

    def on_mount(self) -> None:
        self.query_one(board_mod.NeedsYouStrip).show(self.needs)

    def on_needs_you_strip_picked(self, event: board_mod.NeedsYouStrip.Picked) -> None:
        self.picked.append(event.kind)


def strip_line(strip: board_mod.NeedsYouStrip) -> str:
    """The strip as it shows: its lead, each button shown, its tail."""
    parts: list[str] = []
    for widget in strip.children:
        if not widget.display:
            continue
        if isinstance(widget, Button):
            parts.append(str(widget.label))
        else:
            text = getattr(getattr(widget, "visual", None), "plain", "")
            if text.strip():
                parts.append(text.strip())
    return " ".join(parts)


def drive_strip(
    width: int, needs: NeedsYou, fn: Callable[[StripHost, board_mod.NeedsYouStrip], Awaitable[T]]
) -> T:
    async def run() -> T:
        app = StripHost(needs)
        async with app.run_test(size=(width, 30)) as pilot:
            await pilot.pause()
            await settle_page(app)
            await pilot.pause()
            return await fn(app, app.query_one(board_mod.NeedsYouStrip))

    return asyncio.run(run())


def _needs(frame: dict[str, Any]) -> NeedsYou:
    return needs_you(frame["agents"])


def lane_rows(panel: BoardPanel) -> list[str]:
    """The lane as it shows: its lead, then each row shown."""
    lead = str(panel.query_one("#lane-lead").render())
    rows = [str(row.render()) for row in panel.query(board_parts.LaneRow) if row.display]
    return [lead, *rows]


def test_the_lane_lists_what_needs_you_and_reads_nothing_beyond_the_tick(
    board: dict[str, Any],
) -> None:
    async def go(app: Host, panel: BoardPanel) -> tuple[list[str], list[str]]:
        before = len(board["reads"])
        panel.refresh_data()
        await settle_page(app)
        return lane_rows(panel), board["reads"][before:]

    rows, reads = drive(go)
    assert [row.split("   ")[0] for row in rows[1:]] == [
        "1  ● coder-auth waits for you in its pane",
    ], "the card in review and the blocked one wait on another agent: no row (RA1)"
    assert reads == ["board_read"], "one tick, one read: the lane asked for nothing more"


@pytest.mark.parametrize("status", ["review", "blocked"])
def test_a_card_in_review_or_blocked_has_no_lane_row_and_work_still_lists_it(
    board: dict[str, Any], status: TaskStatus
) -> None:
    """RA1: a card in review waits on a reviewer agent, a blocked one on the manager who
    routes blocks: neither is a need. The lane says nothing needs you, and Work lists the card
    in its group, as before."""
    card = _task(7, "the card", status)
    board["tasks"] = [card]
    board["agents"] = FLEET[:1]

    async def go(app: Host, panel: BoardPanel) -> tuple[list[str], list[str]]:
        table = panel.query_one("#tasks", DataTable)
        return lane_rows(panel), [str(key.value) for key in table.rows]

    lane, rows = drive(go, agents=FLEET[:1])
    assert lane == [NOTHING_NEEDS_YOU], lane
    assert f"{board_mod.GROUP_ROW}{status}" in rows and card.id in rows, rows


def test_a_granted_permission_leaves_the_lane_and_rings_no_bell(board: dict[str, Any]) -> None:
    """RA2: ``coder-auth`` stored ``attention`` (no hook fires after a grant until the turn's
    Stop), and the fleet derives ``working``: its pane printed after the notice. No lane row,
    and its team row no longer says it needs you. A fresh prompt on ``coder-2`` then rings
    the bell (in ``board -w``, which has no sidebar to ring it) and takes a row."""
    second = _session("ses_coder_2", "coder", "coder-2")
    board["sessions"] = [MANAGER, CODER, second]
    board["agents"] = [_row(MANAGER, "working"), _row(CODER, "working"), _row(second, "working")]

    async def run() -> dict[str, Any]:
        app = Standalone()
        bells: list[int] = []
        app.bell = lambda: bells.append(1)
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            seen: dict[str, Any] = {"lane": lane_rows(panel), "team": _team(panel)}
            board["agents"] = [*board["agents"][:2], _row(second, "attention")]
            panel.refresh_data()
            await settle_page(app)
            seen["asked"] = lane_rows(panel)
            seen["bells"] = len(bells)
            return seen

    seen = asyncio.run(run())
    assert seen["lane"] == [board_mod.NOTHING_NEEDS_YOU_ALONE], seen["lane"]
    assert "coder-auth  ▶ working" in seen["team"] and "NEEDS YOU" not in seen["team"]
    assert [row.split("   ")[0] for row in seen["asked"][1:]] == [
        "1  ● coder-2 waits for you in its pane"
    ]
    assert seen["bells"] == 1, "the fresh prompt rang once"


def test_board_w_reads_its_fleet_rows_once_a_tick_off_the_ui_thread(
    board: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``board -w`` has no shell to hand it the fleet's frame: each tick it reads the board, and
    its project's fleet rows once, as ``fleet ls`` does, in a thread worker, never on the event
    loop. asq's board reads only the board (the lane test above)."""
    import threading

    threads: list[str] = []
    listed = fleet_service.list_agents

    def watched(project: ProjectInfo, *, live_only: bool = True) -> list[FleetAgentStatus]:
        threads.append(threading.current_thread().name)
        return listed(project, live_only=live_only)

    monkeypatch.setattr(fleet_service, "list_agents", watched)

    async def run() -> tuple[list[str], list[str]]:
        app = Standalone()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            before = len(board["reads"])
            panel.refresh_data()
            await settle_page(app)
            return board["reads"][before:], lane_rows(panel)

    reads, lane = asyncio.run(run())
    assert reads == ["board_read", "fleet.list_agents"], reads
    assert threads and threading.main_thread().name not in threads, threads
    assert lane[1].startswith("1  ● coder-auth waits for you in its pane"), lane


CODER_2 = _session("ses_coder_2", "coder", "coder-2")
BY_HAND = _session("ses_by_hand", "coder", "by-hand", state="attention")
"""A session started by hand in a terminal: its hooks wrote ``attention``, and no fleet row
joins it, so the needs model reads no need in it."""


def _waiting_rows(lane: list[str]) -> list[str]:
    """The lane's ● rows, each to its words (the key's dim words after them dropped)."""
    return [row.split("   ")[0] for row in lane[1:] if "●" in row]


def _team_row(team: str, label: str) -> str:
    [row] = [line for line in team.splitlines() if f" {label}  " in line]
    return row


def test_the_team_block_shows_no_stored_bell_for_a_session_with_no_fleet_row(
    board: dict[str, Any],
) -> None:
    """Review of #752, finding 2: one model for every reader. ``by-hand`` is stored
    ``attention`` with no fleet row: the lane and ``board -w``'s bell leave it out, and so
    does the team block now (◦ waiting, as stored rows read with no need), where it still
    showed ● NEEDS YOU. ``coder-auth``, which the fleet derives ``attention``, keeps its ●
    in both."""
    board["sessions"] = [MANAGER, CODER, BY_HAND]

    async def go(app: Host, panel: BoardPanel) -> tuple[list[str], str]:
        return lane_rows(panel), _team(panel)

    lane, team = drive(go, agents=FLEET)
    assert _waiting_rows(lane) == ["1  ● coder-auth waits for you in its pane"], lane
    assert "● NEEDS YOU" in _team_row(team, "coder-auth"), team
    by_hand = _team_row(team, "by-hand")
    assert "◦ waiting for input" in by_hand and "●" not in by_hand, team


def test_board_w_s_plain_frame_takes_its_bells_from_the_needs_model(
    board: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #752, finding 5: ``board -w`` without Textual (``watch.board_frame``) reads
    its project's fleet rows, as the Textual board does, and its sessions' ● is the model's:
    a granted permission (stored ``attention``, derived ``working``) and a session with no
    fleet row show none. A fleet read that fails leaves every ● out and says so, dimly."""
    granted = CODER_2.model_copy(update={"state": "attention"})
    board["sessions"] = [MANAGER, CODER, granted, BY_HAND]
    board["agents"] = [_row(MANAGER, "working"), _row(CODER, "attention"), _row(granted, "working")]

    frame = watch.board_frame(40, 160, PROJECT).plain
    assert board["reads"] == ["board_read", "fleet.list_agents"], board["reads"]
    assert "● NEEDS YOU" in _team_row(frame, "coder-auth"), frame
    assert "▶ working" in _team_row(frame, "coder-2"), frame
    assert "◦ waiting for input" in _team_row(frame, "by-hand"), frame
    assert frame.count("●") == 1, frame
    assert watch.FLEET_UNREAD_PLAIN not in frame

    def unreadable(project: ProjectInfo, *, live_only: bool = True) -> list[FleetAgentStatus]:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(fleet_service, "list_agents", unreadable)
    unread = watch.board_frame(40, 160, PROJECT).plain
    assert "◦ waiting for input" in _team_row(unread, "coder-auth"), unread
    assert "●" not in unread.replace(watch.FLEET_UNREAD_PLAIN, ""), unread
    assert f"  {watch.FLEET_UNREAD_PLAIN}\n" in unread, unread


def test_board_w_says_a_failed_fleet_read_once_and_its_lane_does_not_freeze(
    board: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #752, finding 3. A fleet read that fails is said once, quietly (a notice: no
    bell, no lane row of its own), and the lane drops the agents it can no longer vouch for
    instead of holding the last read's. Each tick reads again: the read that comes back shows
    the agents, and a need that started while the fleet could not be read rings once. A
    failure after a good read is said again."""
    board["sessions"] = [MANAGER, CODER, CODER_2]
    read = [_row(MANAGER, "working"), _row(CODER, "attention"), _row(CODER_2, "working")]
    board["agents"] = read
    failing = {"on": False}
    listed = fleet_service.list_agents  # the fixture's, which records each read

    def list_agents(project: ProjectInfo, *, live_only: bool = True) -> list[FleetAgentStatus]:
        if failing["on"]:
            board["reads"].append("fleet.list_agents (failed)")
            raise sqlite3.OperationalError("database is locked")
        return listed(project, live_only=live_only)

    monkeypatch.setattr(fleet_service, "list_agents", list_agents)

    async def run() -> dict[str, Any]:
        app = Standalone()
        bells: list[int] = []
        said: list[str] = []
        app.bell = lambda: bells.append(1)
        app.notify = lambda message, **_kw: said.append(str(message))
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            seen: dict[str, Any] = {"read": (lane_rows(panel), _team(panel))}
            failing["on"] = True
            before = len(board["reads"])
            for _ in range(2):
                panel.refresh_data()
                await settle_page(app)
            seen["failed"] = (lane_rows(panel), _team(panel), list(said), len(bells))
            seen["reads"] = board["reads"][before:]
            failing["on"] = False
            board["agents"] = [*read[:2], _row(CODER_2, "attention")]
            panel.refresh_data()
            await settle_page(app)
            seen["back"] = (lane_rows(panel), list(said), len(bells))
            failing["on"] = True
            panel.refresh_data()
            await settle_page(app)
            seen["again"] = list(said)
        return seen

    seen = asyncio.run(run())
    lane, team = seen["read"]
    assert _waiting_rows(lane) == ["1  ● coder-auth waits for you in its pane"], lane
    assert "●" in _team_row(team, "coder-auth"), team

    lane, team, said, bells = seen["failed"]
    assert seen["reads"] == ["board_read", "fleet.list_agents (failed)"] * 2, seen["reads"]
    assert _waiting_rows(lane) == [], "the last read's rows are not held as current"
    assert "●" not in team, team
    assert said == [watch.FLEET_UNREAD], "said once over two failed reads, and nothing else"
    assert bells == 0, "a failed read rings nothing"

    lane, said, bells = seen["back"]
    assert _waiting_rows(lane) == [
        "1  ● coder-auth waits for you in its pane",
        "2  ● coder-2 waits for you in its pane",
    ], lane
    assert bells == 1, "coder-2's need, new since the last read that worked, rang once"
    assert said == [watch.FLEET_UNREAD], "nothing more said while it reads"
    assert seen["again"] == [watch.FLEET_UNREAD] * 2, "a new failure is said again"


def test_board_w_reads_its_fleet_one_read_at_a_time_and_the_next_tick_reads_again(
    board: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``board -w``'s fleet read is one at a time (``BoardApp._read_fleet``): ticks while the
    last read is still out ask nothing more, and the lane shows what that read brings when it
    ends. The tick after it reads again, so the lane follows the fleet rather than freeze. The
    first read is held on an event the test sets (bounded, so a failing test still ends)."""
    import threading

    release = threading.Event()
    calls: list[str] = []
    listed = fleet_service.list_agents

    def held(project: ProjectInfo, *, live_only: bool = True) -> list[FleetAgentStatus]:
        calls.append(threading.current_thread().name)
        if len(calls) == 1:
            release.wait(timeout=60)
        return listed(project, live_only=live_only)

    monkeypatch.setattr(fleet_service, "list_agents", held)
    board["sessions"] = [MANAGER, CODER, CODER_2]
    board["agents"] = [_row(MANAGER, "working"), _row(CODER, "attention"), _row(CODER_2, "working")]
    not_the_fleet_read = "a group no worker has"  # settle the page around the held read

    async def run() -> dict[str, Any]:
        app = Standalone()
        try:
            async with app.run_test(size=(140, 40)) as pilot:
                await pilot.pause()
                await settle_page(app, group=not_the_fleet_read)
                panel = app.query_one(BoardPanel)
                for _ in range(2):  # two ticks while the first read is out
                    panel.refresh_data()
                    await settle_page(app, group=not_the_fleet_read)
                seen: dict[str, Any] = {"held": (len(calls), lane_rows(panel))}
                release.set()
                await settle_page(app)
                seen["ended"] = (len(calls), lane_rows(panel))
                board["agents"] = [*board["agents"][:2], _row(CODER_2, "attention")]
                panel.refresh_data()
                await settle_page(app)
                seen["next"] = (len(calls), lane_rows(panel))
                return seen
        finally:
            release.set()

    seen = asyncio.run(run())
    calls_held, lane = seen["held"]
    assert calls_held == 1, "the ticks while the read was out asked nothing"
    assert _waiting_rows(lane) == [], "no fleet row read yet"
    calls_ended, lane = seen["ended"]
    assert calls_ended == 1
    assert _waiting_rows(lane) == ["1  ● coder-auth waits for you in its pane"], lane
    calls_next, lane = seen["next"]
    assert calls_next == 2, "the tick after the read ended read again"
    assert _waiting_rows(lane) == [
        "1  ● coder-auth waits for you in its pane",
        "2  ● coder-2 waits for you in its pane",
    ], lane


AFTER_QUIT = ("its board removed", "quit begun", "run_test's end")
"""When BW1's held fleet read lands: on an app whose board is gone from its screen; on one
that has begun to quit (``q``: ``App.exit``), its board still there; and in ``run_test``'s
end, which prunes the app's screens while the app still handles what is queued (integration-8's
Windows run, where the read that landed there raised ``NoMatches``)."""


@pytest.mark.parametrize("outcome", ["rows", "failure"])
@pytest.mark.parametrize("when", AFTER_QUIT)
def test_board_w_drops_a_fleet_read_that_lands_after_quit_quietly(
    when: str,
    outcome: str,
    board: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """BW1: ``board -w``'s fleet read is a thread, and it can end after the app has begun to
    quit. Integration-8's Windows run ended a board test, which never named the fleet, with
    ``NoMatches: No nodes match 'BoardPanel'``: the read landed while ``run_test`` was pruning
    the screen, and ``on_worker_state_changed`` asked for the board that was gone.

    Here the read is held on an event the test sets, and the app is held too (a callback it
    awaits), so the read's state change waits in the app's queue while the test brings the app
    to each moment of :data:`AFTER_QUIT`; then the app goes on. The read, its rows or its
    failure, is dropped quietly: no traceback, nothing shown or said on the board, no notice,
    no warning in the log."""
    import threading

    release = threading.Event()
    listed = fleet_service.list_agents

    def held(project: ProjectInfo, *, live_only: bool = True) -> list[FleetAgentStatus]:
        release.wait(timeout=60)
        if outcome == "failure":
            raise sqlite3.OperationalError("database is locked")
        return listed(project, live_only=live_only)

    monkeypatch.setattr(fleet_service, "list_agents", held)
    board["sessions"] = [MANAGER, CODER]
    board["agents"] = [_row(MANAGER, "working"), _row(CODER, "attention")]
    shown: list[str] = []

    def told(name: str) -> Callable[..., Any]:
        real = getattr(BoardPanel, name)

        def tell(panel: BoardPanel, *args: Any, **kwargs: Any) -> Any:
            shown.append(name)
            return real(panel, *args, **kwargs)

        return tell

    for name in ("show_agents", "show_silence", "fleet_unread"):
        monkeypatch.setattr(BoardPanel, name, told(name))
    said: list[str] = []

    async def run() -> None:
        app = Standalone()
        app.notify = lambda message, **_kw: said.append(str(message))
        holding, going_on, handled = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def hold() -> None:  # the app handles nothing else while it waits here
            holding.set()
            await going_on.wait()

        async def go_on_once_its_end_begins() -> bool:
            for _ in range(2000):  # run_test's end: the app stops running, then its screens go
                if not app.is_running:
                    break
                await asyncio.sleep(0.005)
            going_on.set()
            return not app.is_running

        ending: asyncio.Task[bool] | None = None
        try:
            async with app.run_test(size=(140, 40)) as pilot:
                await pilot.pause()
                await settle_page(app, group="a group no worker has")
                (read,) = [w for w in app.workers if w.group == watch.FLEET_WORKER]
                assert not read.is_finished and not shown, "the premise: the read is out"
                if when == "its board removed":
                    await app.query_one(BoardPanel).remove()
                app.call_later(hold)
                await asyncio.wait_for(holding.wait(), 10)
                release.set()
                for _ in range(500):  # landed: its state change waits in the app's queue
                    if read.is_finished:
                        break
                    await asyncio.sleep(0.02)
                assert read.is_finished, "the read landed"
                if when == "run_test's end":
                    ending = asyncio.ensure_future(go_on_once_its_end_begins())
                else:
                    if when == "quit begun":
                        app.exit()  # what q does
                    app.call_later(handled.set)  # queued after the read's state change
                    going_on.set()
                    for _ in range(500):  # handled, or the app failed on it (run_test raises it)
                        if handled.is_set() or app.return_code == 1:
                            break
                        await asyncio.sleep(0.02)
                    assert handled.is_set() or app.return_code == 1, "the read was handled"
        finally:
            release.set()
            going_on.set()
        if ending is not None:
            assert ending.done() and ending.result(), "held until run_test's end began"

    asyncio.run(run())
    assert shown == [], "nothing shown on the board after quit"
    assert said == [], "nothing said"
    assert [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] == []


def test_the_lane_draws_each_kind_of_the_needs_model_in_its_order() -> None:
    """The lane's glyphs and words are drawn per kind of the one model, in its order."""
    from aisquare.services import needs as needs_model

    assert [kind for kind, *_rest in board_mod.NEEDS_YOU] == list(needs_model.KINDS)


def _team(panel: BoardPanel) -> str:
    from textual.widgets import Static

    return str(getattr(panel.query_one("#sessions", Static).visual, "plain", ""))


def test_the_strip_shows_the_counts(board: dict[str, Any]) -> None:
    async def go(app: StripHost, strip: board_mod.NeedsYouStrip) -> str:
        return strip_line(strip)

    line = drive_strip(140, _needs(board), go)
    assert line == "needs you: ● 1 waiting — click one to go to it"


def test_nothing_needs_you_and_no_open_tasks_say_so(board: dict[str, Any]) -> None:
    board["sessions"] = [MANAGER]
    board["tasks"] = [_task(1, "shipped", "done")]

    async def go(app: Host, panel: BoardPanel) -> tuple[list[str], list[Any], str]:
        table = panel.query_one("#tasks", DataTable)
        rows = [key.value for key in table.rows]
        body = table.get_row(EMPTY_ROW)[2].plain
        return lane_rows(panel), rows, body

    lane, rows, body = drive(go, agents=FLEET[:1])
    assert lane == [NOTHING_NEEDS_YOU]
    assert rows == [EMPTY_ROW, f"{board_mod.GROUP_ROW}done"], "the empty state, over Done (B2)"
    assert " ".join(body.split()) == board_mod.EMPTY_TASKS


def test_a_lane_row_goes_to_what_it_names(board: dict[str, Any]) -> None:
    board["sessions"] = [MANAGER, CODER, LIMITED]

    async def go(app: Host, panel: BoardPanel) -> list[tuple[str, str]]:
        panel.query_one("#tasks").focus()
        panel.action_lane_item(1)  # 🚫 the limited coder's failed hand-over
        await settle_page(app)
        panel.action_lane_item(0)  # ● the waiting agent
        await settle_page(app)
        return app.wanted

    wanted = drive(go, agents=[*FLEET, _row(LIMITED, "limited", handover_failed=True)])
    assert wanted == [(PROJECT.id, "coder-limit"), (PROJECT.id, "coder-auth")], (
        "each row's agent, for the shell to select"
    )


def test_a_count_on_the_strip_says_which_kind_it_goes_to(board: dict[str, Any]) -> None:
    async def go(app: StripHost, strip: board_mod.NeedsYouStrip) -> list[str]:
        strip.query_one("#needs-you-waiting", Button).press()
        await settle_page(app)
        return app.picked

    assert drive_strip(140, _needs(board), go) == ["waiting"]


WORDED = f"needs you: ● 1 waiting ❗ 1 turn failed {icons.NOT_MOVED_ICON} 1 could not be moved"


@pytest.mark.parametrize(
    ("width", "line"),
    [
        (140, f"{WORDED} — click one to go to it"),
        (80, WORDED),
        (50, f"needs you: ● 1 ❗ 1 {icons.NOT_MOVED_ICON} 1"),
    ],
)
def test_the_strip_fits_the_width_it_has(board: dict[str, Any], width: int, line: str) -> None:
    """Inside `asq` at 80 columns the board is about 50 wide: the whole line ran off it,
    two counts with it. It drops its tail, then its words, before anything is cut."""
    failing = _session("ses_failing", "coder", "coder-fail")
    failed = _row(failing, "waiting").model_copy(update={"turn_failed": "server_error: Overloaded"})
    board["sessions"] = [MANAGER, CODER, failing, LIMITED]
    board["agents"] = [*FLEET, failed, _row(LIMITED, "limited", handover_failed=True)]

    async def go(app: StripHost, strip: board_mod.NeedsYouStrip) -> tuple[str, list[str]]:
        cut = [
            str(child.id)
            for child in strip.children
            if child.display and child.region.right > strip.region.right
        ]
        return strip_line(strip), cut

    shown, cut = drive_strip(width, _needs(board), go)
    assert shown == line
    assert cut == [], f"run past the strip at {width} columns: {cut}"


def test_nothing_needs_you_shortens_rather_than_runs_off(board: dict[str, Any]) -> None:
    async def go(app: StripHost, strip: board_mod.NeedsYouStrip) -> str:
        return strip_line(strip)

    assert drive_strip(50, NeedsYou(), go) == board_mod.NOTHING_SHORT
    assert drive_strip(140, NeedsYou(), go) == NOTHING_NEEDS_YOU


def test_in_the_shell_every_lane_row_ends_inside_the_board_at_80_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #324, round 2 (the tmux walk), for the lane (B2): the real shell, its Board tab
    shown, the terminal shrunk to 80 columns: every row the lane shows ends inside it."""
    from textual.widgets import TabbedContent

    from aisquare.cli.ui.app import FleetApp
    from aisquare.cli.ui.sidebar import ProjectSelected
    from tests.test_ui_spawn import register

    project = register(tmp_path / "alpha", project_id="prj_alpha")
    events: list[TeamEvent] = []
    sessions = [MANAGER, CODER, LIMITED]
    monkeypatch.setattr(
        team_service,
        "board_read",
        lambda **_k: team_service.BoardRead(project, sessions, BOARD_TASKS, events, {}),
    )
    rows = [
        row.model_copy(update={"agent": row.agent.model_copy(update={"project_id": project.id})})
        for row in [*FLEET, _row(LIMITED, "limited", handover_failed=True)]
    ]
    list_agents_as(
        monkeypatch, lambda listed, live_only=True: rows if listed.id == project.id else []
    )

    async def run() -> tuple[int, list[tuple[str, int]]]:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [], accounts=None)
        async with app.run_test(size=(160, 40)) as pilot:
            await pilot.pause()
            await settle_page(app)
            app.post_message(ProjectSelected(project.id))
            await settle_page(app)
            app.query_one(f"#project-{project.id}", TabbedContent).active = "tab-board"
            await settle_page(app)
            await pilot.resize_terminal(80, 40)
            await settle_page(app)
            await pilot.pause()
            lane = app.query_one(board_parts.NeedsYouLane)
            shown = [
                (str(row.id), row.region.right)
                for row in lane.query(board_parts.LaneRow)
                if row.display
            ]
            return lane.region.right, shown

    right, shown = asyncio.run(run())
    assert [name for name, _ in shown] == ["lane-0", "lane-1"]
    assert all(end <= right for _, end in shown), f"past the lane's edge {right}: {shown}"


def test_a_restart_tells_the_earlier_session_s_feed_lines_apart(board: dict[str, Any]) -> None:
    """#140: the feed names a line's author as the left pane names its agent. A restart gives
    the label to a new session; the earlier one's lines, drawn when the name was its own, are
    redrawn with the time it started, and the new one's keep the plain name."""
    from textual.widgets import OptionList

    earlier = CODER.model_copy(update={"id": "ses_earlier", "state": "working"})
    board["sessions"] = [MANAGER, earlier]
    board["events"] = [_event(1, earlier.id, "note", "first try")]
    restarted = CODER.model_copy(
        update={"id": "ses_restarted", "state": "working", "started_at": NOW}
    )

    async def go(app: Host, panel: BoardPanel) -> tuple[str, str, str]:
        feed = panel.query_one("#feed", OptionList)
        before = str(feed.get_option("evt_1").prompt)
        board["sessions"] = [
            MANAGER,
            earlier.model_copy(update={"ended_at": NOW}),
            restarted,
        ]
        board["events"] = [_event(2, restarted.id, "note", "second try")]
        panel.refresh_data()
        await settle_page(app)
        return before, str(feed.get_option("evt_1").prompt), str(feed.get_option("evt_2").prompt)

    before, redrawn, new = drive(go)
    stamp = f"{earlier.started_at.astimezone():%H:%M}"
    # A Stream line's chips (B2): the agent's name, then the kind's, then the text.
    assert " coder-auth   💬 noted  first try" in before
    assert f" coder-auth ({stamp})   💬 noted  first try" in redrawn
    assert " coder-auth   💬 noted  second try" in new


def test_a_long_name_never_wraps_the_sessions_block(board: dict[str, Any]) -> None:
    """#140: names are longer than ``role·<id>``. The sessions block is one row a session, its
    end cut with ``…`` at the border, so it never grows and pushes the task table down."""
    from textual.widgets import Static

    long = CODER.model_copy(
        update={"label": "reviewer-board-audit-of-the-whole-release", "state": "waiting"}
    )
    board["sessions"] = [MANAGER, long]

    async def go(app: Host, panel: BoardPanel) -> int:
        panel.refresh_data()
        await settle_page(app)
        return panel.query_one("#sessions", Static).region.height

    # Two sessions, a row each, the block's closing newline, and the border's two.
    assert drive(go) == 2 + 1 + 2, "a long name wrapped the sessions block"


# --- B1: the board audit's quick bundle and its "Next" list ------------------------------------


class Standalone(watch._build_app_class(3600.0, PROJECT)):  # type: ignore[misc]
    """``board -w``'s own app: its panel standalone, no shell around it to select an agent in.
    The app reads the project's fleet rows after each tick (``fleet.list_agents``, the
    fixture's) and hands them to the panel. It records any agent the panel asks a shell for."""

    def __init__(self) -> None:
        super().__init__()
        self.wanted: list[tuple[str, str]] = []

    def on_board_panel_agent_wanted(self, event: BoardPanel.AgentWanted) -> None:
        self.wanted.append((event.project_id, event.label))


def test_in_board_w_the_waiting_row_shows_where_the_agent_waits(board: dict[str, Any]) -> None:
    """B1 #10: in ``board -w`` a count asked for an agent nobody could select, and nothing
    happened. ● says where the agent waits now, and asks nothing of a shell. (A question to the
    owner, B1 #10's other count, is no lane row since RA7: its ❓ line on the Stream says it.)"""
    board["events"] = [_event(1, "ses_manager", "note", "starting")]

    async def run() -> tuple[str, list[tuple[str, str]]]:
        app = Standalone()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            await pilot.click("#lane-0")  # ● the waiting agent
            await settle_page(app)
            return panel.detail_text, app.wanted

    waiting, wanted = asyncio.run(run())
    assert "coder-auth waits for you in its pane" in waiting
    assert wanted == [], "nothing asked of a shell that is not there"


@pytest.mark.parametrize("spawned", [True, False], ids=["spawned-since", "held-all-along"])
def test_board_w_rings_once_for_an_agent_first_seen_held_and_not_for_its_first_read(
    board: dict[str, Any], spawned: bool
) -> None:
    """RA9b (the tester of #774, NIT 5; ruled: it rings once, as any new need does). Its first
    read finds coder-auth held: its row, and no bell (the person just opened the board). A later
    read finds coder-2, spawned since the board opened, already held (at its folder trust): one
    bell, and none for the reads after it while it stays held. A coder-2 held since before the
    board opened, which its first read missed, rings nothing: nothing new arrived (the tester
    of #805, MINOR 2)."""
    board["sessions"] = [MANAGER, CODER, CODER_2]
    first = [_row(MANAGER, "working"), _row(CODER, "attention")]
    board["agents"] = first

    async def run() -> dict[str, Any]:
        app = Standalone()
        bells: list[int] = []
        app.bell = lambda: bells.append(1)
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            seen: dict[str, Any] = {"first": (lane_rows(panel), len(bells))}
            later = _row(CODER_2, "attention")
            if spawned:
                born = later.agent.model_copy(update={"created_at": datetime.now(UTC)})
                later = later.model_copy(update={"agent": born})
            board["agents"] = [*first, later]
            panel.refresh_data()
            await settle_page(app)
            seen["later"] = (lane_rows(panel), len(bells))
            for _ in range(2):
                panel.refresh_data()
                await settle_page(app)
            seen["still"] = len(bells)
        return seen

    seen = asyncio.run(run())
    lane, bells = seen["first"]
    assert _waiting_rows(lane) == ["1  ● coder-auth waits for you in its pane"], lane
    assert bells == 0, "its first read rings nothing"
    lane, bells = seen["later"]
    assert "2  ● coder-2 waits for you in its pane" in _waiting_rows(lane), lane
    rung = 1 if spawned else 0
    assert bells == rung, "coder-2, first seen held: one bell for a spawn, none otherwise"
    assert seen["still"] == rung, "once, not per read"


def test_scrolled_up_the_feed_stays_put_and_counts_what_came_in(board: dict[str, Any]) -> None:
    """B1 #11: every new line scrolled the feed to its end, under the person reading further
    up. Scrolled up, the view stays and the feed's foot counts ``↓ N new``; back at the end
    (End, or scrolling down), the count goes and the feed follows again."""
    from textual.widgets import OptionList

    board["events"] = [_event(seq, "ses_coder", "note", f"line {seq}") for seq in range(1, 61)]

    async def go(app: Host, panel: BoardPanel) -> dict[str, Any]:
        feed = panel.query_one("#feed", OptionList)
        seen: dict[str, Any] = {"followed": feed.scroll_y == feed.max_scroll_y > 0}
        feed.scroll_to(y=3, animate=False)
        await settle_page(app)
        board["events"] = [_event(seq, "ses_coder", "note", f"line {seq}") for seq in (61, 62, 63)]
        panel.refresh_data()
        await settle_page(app)
        seen["stayed"] = feed.scroll_y
        seen["marker"] = (panel.unseen, str(feed.border_subtitle))
        feed.focus()
        feed.action_last()  # End
        await settle_page(app)
        seen["cleared"] = (panel.unseen, str(feed.border_subtitle))
        board["events"] = [_event(64, "ses_coder", "note", "line 64")]
        panel.refresh_data()
        await settle_page(app)
        seen["follows"] = feed.scroll_y == feed.max_scroll_y
        return seen

    seen = drive(go)
    since = watch.clock(_event(61, "ses_coder", "note", "").created_at)
    assert seen["followed"], "the premise: at the end, the feed followed"
    assert seen["stayed"] == 3
    assert seen["marker"] == (3, f"↓ 3 new since {since} — End shows them")
    assert seen["cleared"] == (0, "")
    assert seen["follows"], "back at the end, it follows again"


def test_the_team_block_is_one_row_per_agent(board: dict[str, Any]) -> None:
    """B1 #12: a focus took a second row under its agent; it ends the agent's row now."""
    from textual.widgets import Static

    focused = CODER.model_copy(update={"focus": "wire the login\nthen the tests"})
    board["sessions"] = [MANAGER.model_copy(update={"focus": "plan the release"}), focused]

    async def go(app: Host, panel: BoardPanel) -> tuple[int, list[str]]:
        panel.refresh_data()
        await settle_page(app)
        block = panel.query_one("#sessions", Static)
        plain = getattr(block.visual, "plain", "")
        return block.region.height, [line for line in plain.splitlines() if line]

    height, rows = drive(go)
    assert height == 2 + 1 + 2, "two agents, a row each, the closing newline, the border"
    assert rows[0].startswith(f"{MANAGER_ICON} manager") and rows[0].endswith("🎯 plan the release")
    assert (
        rows[1].startswith(f"{CODER_ICON} coder-auth")
        and "🎯 wire the login ⏎ then the tests" in rows[1]
    )


def test_in_the_shell_at_90_columns_the_board_tab_answers_at_once_and_its_footer_fits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B1 #1, #2 and #9 in asq itself, at the screen the tester walks (90x30): a click on the
    Board tab gives the board the keys, so ``d`` answers with no click inside it; at that width
    Work and the Stream take turns under the switch (B2), and ``d`` unfolds Done in Work; and
    with the board focused, every key in the footer ends inside 90 columns."""
    from textual.widgets import Footer, TabbedContent

    from aisquare.cli.ui.app import FleetApp
    from aisquare.cli.ui.sidebar import ProjectSelected
    from tests.test_ui_spawn import register

    project = register(tmp_path / "alpha", project_id="prj_alpha")
    monkeypatch.setattr(
        team_service,
        "board_read",
        lambda **_k: team_service.BoardRead(project, [MANAGER, CODER], BOARD_TASKS, [], {}),
    )
    monkeypatch.setattr(fleet_service, "list_agents", lambda project, live_only=True: [])

    async def run() -> dict[str, Any]:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [], accounts=None)
        async with app.run_test(size=(90, 30)) as pilot:
            await pilot.pause()
            await settle_page(app)
            app.post_message(ProjectSelected(project.id))
            await settle_page(app)
            tabs = app.query_one(f"#project-{project.id}", TabbedContent)
            await pilot.click(tabs.query_one("#--content-tab-tab-board"))
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            seen: dict[str, Any] = {"active": tabs.active}
            seen["focus"] = app.focused is not None and panel in app.focused.ancestors_with_self
            seen["switch"] = panel.query_one("#board-switch").display
            footer = app.screen.query_one(Footer)
            seen["keys"] = [
                (str(getattr(key, "key_display", "")), key.region.right)
                for key in footer.query("FooterKey")
            ]
            await pilot.press("b")  # the Stream: Work goes out of sight
            await settle_page(app)
            seen["hidden"] = not panel.query_one("#board-side").display
            await pilot.press("d")
            await settle_page(app)
            seen["shown"] = panel.query_one("#board-side").display
            seen["done"] = "done" in panel.folds
            return seen

    seen = asyncio.run(run())
    assert seen["active"] == "tab-board"
    assert seen["focus"], "the tab's click left the keys outside the board"
    assert seen["switch"], "at 90 columns Work and the Stream take turns, under the switch (B2)"
    keys = {key for key, _ in seen["keys"]}
    assert {"b", "d", "a", "o", "/", "?"} <= keys, seen["keys"]
    assert all(right <= 90 for _, right in seen["keys"]), seen["keys"]
    assert seen["hidden"], "the premise: b put the Stream in Work's place"
    assert seen["shown"] and not seen["done"], "d brought Work back, Done unfolded"


def test_no_new_lines_marker_while_the_feed_shows_its_last_line(board: dict[str, Any]) -> None:
    """Review of #554: with autoscroll off, a feed short enough to show every line counted the
    lines that came in as unseen, and only a scroll cleared the count, which a feed that does
    not overflow never has."""
    from textual.widgets import OptionList

    board["events"] = [_event(1, "ses_coder", "note", "line 1")]

    async def go(app: Host, panel: BoardPanel) -> tuple[float, int, str]:
        panel.action_toggle_autoscroll()  # off
        board["events"] = [_event(seq, "ses_coder", "note", f"line {seq}") for seq in (2, 3, 4)]
        panel.refresh_data()
        await settle_page(app)
        feed = panel.query_one("#feed", OptionList)
        return feed.max_scroll_y, panel.unseen, str(feed.border_subtitle)

    overflow, unseen, marker = drive(go)
    assert overflow == 0, "the premise: four lines fit the feed"
    assert (unseen, marker) == (0, "")


def test_a_refresh_that_pushes_a_short_feed_past_its_foot_counts_only_the_lines_below(
    board: dict[str, Any],
) -> None:
    """The validator's F10 (the tester's, on #4): with autoscroll off, one refresh took a feed
    that fit past its foot, and ``↓ N new`` counted every line it brought, those the view still
    showed among them. It counts the lines below the view, since the first of those, and
    paints only that: never the uncapped count for a frame first (review of #678)."""
    from textual.widgets import OptionList

    def line(seq: int) -> TeamEvent:
        event = _event(seq, "ses_coder", "note", f"line {seq}")
        return event.model_copy(update={"created_at": NOW - timedelta(hours=2, minutes=-seq)})

    board["events"] = [line(1)]

    async def go(app: Host, panel: BoardPanel) -> dict[str, Any]:
        panel.action_toggle_autoscroll()  # off
        feed = panel.query_one("#feed", OptionList)
        await settle_page(app)
        seen: dict[str, Any] = {"fit": feed.max_scroll_y == 0}
        board["events"] = [line(seq) for seq in range(2, 61)]
        panel.refresh_data()
        seen["next frame"] = str(feed.border_subtitle or "")  # what the next refresh paints
        await settle_page(app)
        seen["top"] = feed.scroll_y == 0
        seen["rows"] = feed.scrollable_content_region.height
        seen["lines"] = feed.option_count
        seen["marker"] = (panel.unseen, str(feed.border_subtitle))
        return seen

    seen = drive(go)
    assert seen["fit"] and seen["top"], "the premise: a feed that fit, and a view that stayed"
    assert seen["next frame"] == "", "review of #678: no frame paints the 59 before the cap"
    assert seen["lines"] == 60 and 1 < seen["rows"] < 59, seen
    below = seen["lines"] - seen["rows"]
    since = watch.clock(line(60 - below + 1).created_at)
    assert seen["marker"] == (below, f"↓ {below} new since {since} — End shows them"), (
        f"{seen['rows']} rows in view; 59 lines came"
    )
