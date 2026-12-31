"""What needs the person is said by the bell and the board's lane, and by nothing over the app.

The owner's second sandbox feedback (2C, #102): the one-line strip over every view that named
what needed the person in any project (UX audit M7) was noisy; the bell is enough. It is gone,
with its F6. These pin what stays, in the real shell and the suite's scratch home: the sidebar's
● on the project and on the agent's row (one dot, no count: OA3), the board's needs-you lane,
and a lane row's key opening what it names. And they pin what went: the panes start on the
app's first row, and F6 opens nothing.

Two projects in the store; each board's read is scripted (``team.board_read``) and the fleet's
agents are scripted rows on the tests' private socket.

And what the strip carried that the bell had not (#104, the hub's ruling on #736's test): a
usage-limited agent whose automatic hand-over failed, with no reset to resume at, puts the ● on
its card and has its row on the lane; one that has a reset is waiting, which is never a need (the
owner's rule, ruling (a)). Those tests read the store for real: the board's own read, and the
fleet's own listing over a fake tmux server.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any, Self

import pytest
from textual.pilot import Pilot
from textual.widgets import DataTable, Static, TabbedContent

from aisquare.cli import fleet as fleet_cli
from aisquare.cli.ui import icons
from aisquare.cli.ui.app import Panes, PaneSwitch
from aisquare.cli.ui.board import GROUP_ROW, BoardPanel
from aisquare.cli.ui.board_parts import LaneRow
from aisquare.cli.ui.sidebar import CardChips, ProjectSelected
from aisquare.core import tmux as tmux_core
from aisquare.core.config import SILENCE_ALL, SILENCE_CRITICAL, SILENCE_OFF
from aisquare.core.store import ContextStore, store_session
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
from aisquare.services import needs as needs_model
from aisquare.services import team as team_service
from tests.test_ui_shell import (
    Script,
    card_for,
    composited,
    composited_text,
    drive,
    fleet_app,
    refreshed,
    row_for,
    seed,
    settle,
    shown,
    status,
)
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script
from tests.test_ui_tick_budget import TMUX_ONLY
from tests.test_ui_tick_budget import Panes as FakeServer

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

CODER = "agt_alpha_coder-1"
BLOCKED = "tsk_alpha0001"


def _move_the_clock(monkeypatch: pytest.MonkeyPatch, by: timedelta) -> None:
    """Every reader of time in rlx and in the tests (each module's ``datetime``) sees the clock
    ``by`` past the real one, as a suite that runs that long after it collected this file."""

    class Later(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            return super().now(tz) + by

    moved = []
    for name, module in list(sys.modules.items()):
        if (
            name.startswith(("aisquare.", "tests."))
            and getattr(module, "datetime", None) is datetime
        ):
            monkeypatch.setattr(module, "datetime", Later)
            moved.append(name)
    # The board's windows are read there: a run 3 h on that moved neither would prove nothing.
    assert {"aisquare.services.team", "aisquare.services.fleet", __name__} <= set(moved), moved


@pytest.fixture
def now(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> datetime:
    """This test's time, read as it starts, never this file's import: a suite can run long after
    it collected the file, and the board reads the real clock (a question counts for a day,
    ``queue.QUESTION_HORIZON``; a limit with no reset for half an hour, ``team._STALE_AFTER``).
    A test parametrized with hours (:data:`LATER`) runs that many hours after the import."""
    hours = getattr(request, "param", 0)
    if hours:
        _move_the_clock(monkeypatch, timedelta(hours=hours))
    return datetime.now(UTC).replace(microsecond=0)


LATER = pytest.mark.parametrize(
    "now", [0, 3], indirect=True, ids=["at the import", "3 h after the import"]
)
"""Runs a test as at this file's import and again 3 hours on, past every window the board keeps.
A time taken once at the import read a limited coder as waiting about 20 minutes into a long
local run (task #21)."""


def test_this_file_keeps_no_time_of_its_own_import() -> None:
    """Every case takes its time from :func:`now`: a time held from the import goes stale as a
    long suite runs, and the board's windows then read the store's rows otherwise."""
    held = [
        name for name, value in vars(sys.modules[__name__]).items() if isinstance(value, datetime)
    ]
    assert held == []


@pytest.fixture
def alpha_needs_you(
    tmp_path: Path, script: Script, monkeypatch: pytest.MonkeyPatch, now: datetime
) -> None:
    """Alpha and beta in the sidebar. On alpha's board, ``coder-1`` waits in its pane (its
    fleet row ``attention``), the manager asks a question, and card #1 is blocked; beta has
    nothing that needs the person."""
    alpha, _beta = seed(tmp_path, ("prj_alpha", "alpha", None), ("prj_beta", "beta", None))
    seen = {"started_at": now - timedelta(minutes=20), "last_seen_at": now - timedelta(minutes=1)}
    manager = TeamSession(
        id="ses_manager", project_id=alpha.id, role="manager", label="manager", **seen
    )
    coder = TeamSession(
        id="ses_coder",
        project_id=alpha.id,
        role="coder",
        label="coder-1",
        state="attention",
        **seen,
    )
    blocked = TeamTask(
        id=BLOCKED, project_id=alpha.id, number=1, key="task-1", title="wire the auth",
        status="blocked", created_at=now - timedelta(hours=1), updated_at=now,
    )  # fmt: skip
    asked = TeamEvent(
        seq=1, id="evt_alpha1", project_id=alpha.id, session_id=manager.id, kind="question",
        text="staging or prod first?", created_at=now - timedelta(minutes=3),
    )  # fmt: skip
    frames = {alpha.id: ([manager, coder], [blocked], [asked])}

    def board_read(*, project: ProjectInfo | None = None, **_k: Any) -> team_service.BoardRead:
        assert project is not None, "a board reads the board it shows"
        sessions, tasks, events = frames.get(project.id, ([], [], []))
        return team_service.BoardRead(project, sessions, tasks, events, {})

    monkeypatch.setattr(team_service, "board_read", board_read)
    script["prj_alpha"] = [
        status("prj_alpha", "manager", "manager", "working"),
        status("prj_alpha", "coder-1", "coder", "attention", minute=1),
    ]
    script["prj_beta"] = [status("prj_beta", "manager", "manager", "working")]


async def _alphas_board(pilot: Pilot[None]) -> BoardPanel:
    """Alpha's Board tab on screen, the keyboard on its work list (the board's keys live)."""
    app = fleet_app(pilot)
    await app.on_project_selected(ProjectSelected("prj_alpha"))
    await settle(app)
    app.query_one("#project-prj_alpha", TabbedContent).active = "tab-board"
    await settle(app)
    panel = app.query_one("#project-prj_alpha").query_one(BoardPanel)
    panel.query_one("#tasks").focus()
    await settle(app)
    return panel


@pytest.mark.usefixtures("alpha_needs_you")
@pytest.mark.parametrize("size", [(100, 30), (60, 24)], ids=["100x30", "60x24"])
def test_nothing_sits_over_the_panes_and_f6_opens_nothing(size: tuple[int, int]) -> None:
    """With something needing the person, the app's first row is the panes' own (or, below
    70 columns, the side switch's), and F6 is no key: from beta's view it leaves the person
    where they are."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await app.on_project_selected(ProjectSelected("prj_beta"))
        await settle(app)
        before = (app.content.current, app.focused, len(app.screen_stack))
        await pilot.press("f6")
        await settle(app)
        rows = [strip.text for strip in app.screen._compositor.render_strips()]
        return {
            "f6 bound": "f6" in app.active_bindings,
            "moved": (app.content.current, app.focused, len(app.screen_stack)) != before,
            "on beta": app.content.current,
            "panes at": app.query_one(Panes).region.y,
            "switch at": app.query_one(PaneSwitch).region.y
            if app.query_one(PaneSwitch).display
            else None,
            "first row": rows[0],
        }

    seen = drive(go, size=size)
    assert seen["f6 bound"] is False
    assert seen["moved"] is False and seen["on beta"] == "project-prj_beta", seen
    if size[0] >= Panes.ONE_PANE_BELOW:
        assert seen["panes at"] == 0 and seen["switch at"] is None, seen
    else:
        assert seen["switch at"] == 0 and seen["panes at"] == 1, seen
    assert "needs you" not in seen["first row"], seen["first row"]


@pytest.mark.usefixtures("alpha_needs_you")
def test_the_bell_counts_what_needs_you_and_the_lane_opens_it() -> None:
    """The sidebar's ● is on alpha's card, with no count, and on ``coder-1``'s row, none on beta's;
    alpha's lane lists the waiting agent, and not the blocked card, which Work lists (RA1), nor
    the manager's question, which its ❓ line on the Stream says (RA7); ``1`` selects the
    waiting agent (its view opens, where its pane is answered)."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        seen: dict[str, Any] = {
            "alpha": shown(card_for(app, "prj_alpha").query_one(CardChips)).split(),
            "beta": shown(card_for(app, "prj_beta").query_one(CardChips)).split(),
            "coder row": composited(row_for(app, CODER)),
        }
        panel = await _alphas_board(pilot)
        seen["lane"] = [shown(row) for row in panel.query(LaneRow) if row.display]
        seen["work"] = [str(key.value) for key in panel.query_one("#tasks", DataTable).rows]
        await pilot.press("1")
        await settle(app)
        seen["after 1"] = app.content.current
        return seen

    seen = drive(go)
    assert "●" in seen["alpha"], seen["alpha"]  # a chip of its own: no count beside it
    assert not any("●" in chip for chip in seen["beta"]), seen["beta"]
    assert "●" in seen["coder row"], seen["coder row"]
    assert [line.split("   ")[0] for line in seen["lane"]] == [
        "1  ● coder-1 waits for you in its pane",
    ], seen["lane"]
    assert BLOCKED in seen["work"], seen["work"]
    assert seen["after 1"] == f"agent-{CODER}"


@pytest.mark.usefixtures("alpha_needs_you")
@LATER
def test_the_lane_and_the_sidebar_read_one_needs_model(script: Script, now: datetime) -> None:
    """Acceptance 1 of the bell core: one scenario, fed once, read by the lane and the sidebar.
    ``coder-1`` waits on a prompt; ``coder-2``'s row is stored ``attention`` but its pane moved
    on after the grant (the fleet derives ``working``, RA2); ``coder-3``'s hand-over failed with
    no reset; ``coder-4`` waits for a known reset (⏳, no need); a card is blocked and another in
    review (no need, RA1). The agents the lane names are the agents the sidebar rings for, and
    the card's ● shows them, one dot: neither can say what the other does not. Its ⏳ counts
    ``coder-4`` alone: ``coder-3``'s row draws 🚫 (RA11)."""
    from aisquare.cli.ui.sidebar import rings_the_bell
    from aisquare.services import needs as needs_model

    granted = TeamSession(
        id="ses_coder_2", project_id="prj_alpha", role="coder", label="coder-2",
        state="attention", started_at=now - timedelta(minutes=20), last_seen_at=now,
    )  # fmt: skip
    rows = [
        status("prj_alpha", "manager", "manager", "working"),
        status("prj_alpha", "coder-1", "coder", "attention", minute=1),
        status("prj_alpha", "coder-2", "coder", "working", minute=2).model_copy(
            update={"session": granted}
        ),
        status("prj_alpha", "coder-3", "coder", "limited", minute=3).model_copy(
            update={"handover_failed": True}
        ),
        status("prj_alpha", "coder-4", "coder", "limited", minute=4),
    ]
    script["prj_alpha"] = rows

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        return {
            "chips": shown(card_for(app, "prj_alpha").query_one(CardChips)).split(),
            "rows": {row.agent.label: composited(row_for(app, row.agent.id)) for row in rows[1:]},
            "lane": [shown(line) for line in panel.query(LaneRow) if line.display],
            "kinds": list(panel.lane),
        }

    seen = drive(go)
    rung = [row.agent.label for row in rows if rings_the_bell(row)]
    on_the_lane = [label for kind, label in seen["kinds"] if kind in needs_model.AGENT_KINDS]
    assert rung == on_the_lane == ["coder-1", "coder-3"], (rung, seen["kinds"])
    assert seen["chips"].count("●") == 1 and f"{icons.LIMITED_ICON}1" in seen["chips"], seen[
        "chips"
    ]
    assert "●" in seen["rows"]["coder-1"], seen["rows"]
    assert "●" not in seen["rows"]["coder-2"], "granted: the row moved on, as the lane did"
    assert [line.split("   ")[0] for line in seen["lane"]] == [
        "1  ● coder-1 waits for you in its pane",
        f"2  {icons.NOT_MOVED_ICON} coder-3 couldn't be moved: open it to move it",
    ], seen["lane"]


def _alpha_board(
    monkeypatch: pytest.MonkeyPatch,
    sessions: list[TeamSession],
    tasks: list[TeamTask],
    events: list[TeamEvent],
) -> None:
    """Alpha's board read as ``sessions``, ``tasks`` and ``events`` (beta's as empty)."""

    def board_read(*, project: ProjectInfo | None = None, **_k: Any) -> team_service.BoardRead:
        assert project is not None, "a board reads the board it shows"
        if project.id != "prj_alpha":
            return team_service.BoardRead(project, [], [], [], {})
        return team_service.BoardRead(project, sessions, tasks, events, {})

    monkeypatch.setattr(team_service, "board_read", board_read)


def _coder_1_row(state: str) -> FleetAgentStatus:
    """``coder-1``'s fleet row, joined to its session, in the state the fleet DERIVED."""
    row = status("prj_alpha", "coder-1", "coder", state, minute=1)
    joined = row.agent.model_copy(update={"session_id": "ses_coder"})
    return row.model_copy(update={"agent": joined})


def _coder_1(state: str, now: datetime) -> TeamSession:
    """``coder-1``'s session as the store holds it at the test's time ``now``: ``state`` is its
    STORED state."""
    return TeamSession(
        id="ses_coder", project_id="prj_alpha", role="coder", label="coder-1", state=state,
        started_at=now - timedelta(minutes=20), last_seen_at=now - timedelta(minutes=1),
    )  # fmt: skip


@pytest.mark.usefixtures("alpha_needs_you")
@pytest.mark.parametrize("status_", ["review", "blocked"])
@LATER
def test_a_card_in_review_or_blocked_takes_no_lane_row_and_work_lists_it(
    script: Script, monkeypatch: pytest.MonkeyPatch, status_: TaskStatus, now: datetime
) -> None:
    """RA1: a card in review waits on a reviewer agent and a blocked one on the manager who
    routes blocks: neither needs the person. With nothing else on alpha, its lane says nothing
    needs you and its card shows no ●; Work lists the card, in its group, as before."""
    card = TeamTask(
        id="tsk_alpha0007", project_id="prj_alpha", number=7, key="task-7", title="the card",
        status=status_, created_at=now - timedelta(hours=1), updated_at=now,
    )  # fmt: skip
    _alpha_board(monkeypatch, [_coder_1("working", now)], [card], [])
    script["prj_alpha"] = [_coder_1_row("working")]

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        return {
            "lead": shown(panel.query_one("#lane-lead", Static)),
            "lane": _lane(panel),
            "work": [str(key.value) for key in panel.query_one("#tasks", DataTable).rows],
            "chips": shown(card_for(app, "prj_alpha").query_one(CardChips)),
        }

    seen = drive(go)
    assert seen["lane"] == [], seen["lane"]
    assert seen["lead"].startswith("nothing needs you"), seen["lead"]
    assert "●" not in seen["chips"], seen["chips"]
    assert f"{GROUP_ROW}{status_}" in seen["work"] and "tsk_alpha0007" in seen["work"], seen["work"]


@pytest.mark.usefixtures("alpha_needs_you")
@LATER
def test_a_granted_permission_clears_the_lane_and_a_fresh_prompt_rings_once(
    script: Script, monkeypatch: pytest.MonkeyPatch, now: datetime
) -> None:
    """RA2: ``coder-1``'s row is STORED ``attention`` (rlx installs no PostToolUse hook for
    Claude Code, so a granted permission's row stays so until the turn's Stop), and its pane
    printed after the notice: the fleet derives ``working``. The lane has no row for it, the
    card and the row no ●, the team block does not say it needs you, and nothing rang. Then a
    fresh prompt (derived ``attention``): its row is back, and the bell rings once — the
    sidebar's; the board in asq leaves it to the sidebar (one bell per flip, RA14)."""
    _alpha_board(monkeypatch, [_coder_1("attention", now)], [], [])
    script["prj_alpha"] = [_coder_1_row("working")]

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        bells: list[str] = []
        app.bell = lambda: bells.append("rung")  # type: ignore[method-assign]
        panel = await _alphas_board(pilot)
        seen: dict[str, Any] = {
            "lane": _lane(panel),
            "chips": shown(card_for(app, "prj_alpha").query_one(CardChips)),
            "row": composited(row_for(app, CODER)),
            "team": shown(panel.query_one("#sessions", Static)),
            "bells": list(bells),
        }
        script["prj_alpha"] = [_coder_1_row("attention")]
        await refreshed(app)
        panel.refresh_data()
        await settle(app)
        seen["asked"] = _lane(panel)
        seen["asked chips"] = shown(card_for(app, "prj_alpha").query_one(CardChips))
        seen["rung"] = list(bells)
        return seen

    seen = drive(go)
    assert seen["lane"] == [], seen["lane"]
    assert "●" not in seen["chips"] and "●" not in seen["row"], (seen["chips"], seen["row"])
    assert "coder-1  ▶ working" in seen["team"] and "NEEDS YOU" not in seen["team"], seen["team"]
    assert seen["bells"] == [], "nothing newly needed the person"
    assert [line.split("   ")[0] for line in seen["asked"]] == [
        "1  ● coder-1 waits for you in its pane"
    ], seen["asked"]
    assert seen["asked chips"].split()[-1] == "●", seen["asked chips"]
    assert seen["rung"] == ["rung"], "one bell for the one flip"


# --- #104: a failed hand-over with no reset rings the bell and has its row; one that waits not

RESET_IN = timedelta(hours=2)
"""How long after a test's time a coder's limit resets, as its limit named it
(``limit_resets_at``)."""
ERRORED = (
    "coder-1: not switched — hand-over worker failed (OperationalError: database is locked); "
    "it moves by hand"
)
"""A ``handover_failed`` line of a hand-over that errored (``hooks.hand_over``'s own words)."""
NO_ROOM = (
    "coder-4: not switched — no account under the line for 'coder-4' (it is on slot 1) — "
    "every other account is turned off, over switch_at or unreadable; it stays parked until a reset"
)
"""A ``handover_failed`` line of one that found no account with room (``fleet.switch``'s)."""


def _line(
    store: ContextStore, session_id: str, kind: str, text: str, minutes_ago: int, now: datetime
) -> None:
    store.add_team_event(
        TeamEvent(
            id=f"evt_{session_id}_{kind}_{minutes_ago}", project_id="prj_alpha",
            session_id=session_id, kind=kind, text=text,
            created_at=now - timedelta(minutes=minutes_ago),
        )
    )  # fmt: skip


@pytest.fixture
def limited_fleet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, now: datetime) -> ProjectInfo:
    """Alpha's five coders at their usage limit, in the store and on a fake tmux server:
    ``coder-1``'s hand-over failed and its limit named NO reset (its last line), ``coder-2``'s is
    still on its way (its last line ``limited``), ``coder-3``'s failed with no reset and it said
    more after (moved on), and ``coder-4``'s errored and ``coder-5``'s found no account with
    room, each with a reset: waiting."""
    monkeypatch.setattr(tmux_core, "_tmux", FakeServer())
    server = tmux_core._tmux
    assert isinstance(server, FakeServer)
    alpha, _beta = seed(tmp_path, ("prj_alpha", "alpha", "amber-otter"), ("prj_beta", "beta", None))
    alpha.root.mkdir(parents=True, exist_ok=True)
    with store_session() as store:
        for n in (1, 2, 3, 4, 5):
            sid = f"ses_coder_{n}"
            store.upsert_session(
                TeamSession(
                    id=sid, project_id=alpha.id, role="coder", label=f"coder-{n}",
                    started_at=now - timedelta(minutes=40),
                    last_seen_at=now - timedelta(minutes=10), state="limited",
                    limit_resets_at=None if n in (1, 3) else now + RESET_IN,
                )
            )  # fmt: skip
            store.upsert_fleet_agent(
                FleetAgent(
                    id=f"agt_coder_{n}", project_id=alpha.id, label=f"coder-{n}", role="coder",
                    pane_id=f"%{n}", session_id=sid, cwd=alpha.root,
                    created_at=now - timedelta(minutes=40),
                )
            )  # fmt: skip
            server.add(fleet_service.session_name("amber-otter"), f"%{n}")
            _line(store, sid, "limited", f"coder-{n} hit its usage limit", 10, now)
        _line(store, "ses_coder_1", "handover_failed", ERRORED, 9, now)
        _line(
            store, "ses_coder_3", "handover_failed", ERRORED.replace("coder-1", "coder-3"), 9, now
        )
        _line(store, "ses_coder_3", "note", "coder-3 moved to another account", 8, now)
        _line(
            store, "ses_coder_4", "handover_failed", ERRORED.replace("coder-1", "coder-4"), 9, now
        )
        _line(
            store, "ses_coder_5", "handover_failed", NO_ROOM.replace("coder-4", "coder-5"), 9, now
        )
    fleet_service.take_census()  # each row's launch record, as a machine's first read makes it
    return alpha


FAILED_ROW = f"1  {icons.NOT_MOVED_ICON} coder-1 can't be moved: open it to see why"
"""``coder-1``'s lane row. The suite's home has no other account it could move to, and asq's
view of it offers no *Move*: its row promises none (RA16). What its key does is the lane's
heading's to say, once for every row (BF8)."""


def _lane(panel: BoardPanel) -> list[str]:
    return [shown(row) for row in panel.query(LaneRow) if row.display]


@TMUX_ONLY
@LATER
def test_a_failed_hand_over_rings_the_bell_once_and_its_lane_row_selects_the_agent(
    limited_fleet: ProjectInfo,
) -> None:
    """Five limited coders: the card's ● is ``coder-1``'s alone, one dot, and its ⏳ counts the
    four others, as their rows draw it (``coder-1``'s draws 🚫, RA11); the lane has one row,
    ``coder-1``'s, and ``1`` opens ``coder-1``'s view (where its pane is, and why it cannot be
    moved). ``coder-2``, still on its way, ``coder-3``, moved on, and
    ``coder-4`` (errored) and ``coder-5`` (no account with room), each waiting for its reset,
    have no row and no bell."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        seen: dict[str, Any] = {
            "chips": shown(card_for(app, "prj_alpha").query_one(CardChips)).split()
        }
        panel = await _alphas_board(pilot)
        seen["lane"] = _lane(panel)
        await pilot.press("1")
        await settle(app)
        seen["opened"] = app.content.current
        return seen

    seen = drive(go)
    assert seen["chips"] == ["5", "·", "●", "·", f"{icons.LIMITED_ICON}4"], seen["chips"]
    assert seen["lane"] == [FAILED_ROW], seen["lane"]
    assert seen["opened"] == "agent-agt_coder_1"


def _moved(store: ContextStore, now: datetime) -> None:
    _line(store, "ses_coder_1", "note", "coder-1 moved to another account", 1, now)


def _resumed(store: ContextStore, now: datetime) -> None:
    store.touch_session("ses_coder_1", state="working")


def _ended(store: ContextStore, now: datetime) -> None:
    store.end_session("ses_coder_1")


@TMUX_ONLY
@pytest.mark.parametrize("then", [_moved, _resumed, _ended], ids=["moved", "resumed", "ended"])
def test_the_bell_and_the_row_clear_once_the_agent_moves_resumes_or_ends(
    limited_fleet: ProjectInfo, then: Any, now: datetime
) -> None:
    """``coder-1``'s failed hand-over rings and has its row; then it says a later line of its
    own (moved), works again (resumed) or ends: the next reads ring no bell and draw no row."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        before = (shown(card_for(app, "prj_alpha").query_one(CardChips)), _lane(panel))
        with store_session() as store:
            then(store, now)
        await refreshed(app)
        panel.refresh_data()
        await settle(app)
        after = (shown(card_for(app, "prj_alpha").query_one(CardChips)), _lane(panel))
        return {
            "before": before,
            "after": after,
            "lead": shown(panel.query_one("#lane-lead", Static)),
        }

    seen = drive(go)
    assert "●" in seen["before"][0].split() and seen["before"][1] == [FAILED_ROW], seen["before"]
    assert "●" not in seen["after"][0] and seen["after"][1] == [], seen["after"]
    assert seen["lead"].startswith("nothing needs you"), seen["lead"]


def _board_w(project: ProjectInfo) -> tuple[list[str], str]:
    """``board -w``'s own app on ``project`` (its panel ``standalone``, the fleet's rows read by
    the app): its lane, and the detail ``1`` shows."""
    import asyncio

    from aisquare.cli import watch

    async def run() -> tuple[list[str], str]:
        app = watch._build_app_class(3600.0, project)()
        async with app.run_test(size=(140, 40)) as pilot:
            await settle(app)
            panel = app.query_one(BoardPanel)
            panel.query_one("#tasks").focus()
            await pilot.press("1")
            await settle(app)
            return _lane(panel), panel.detail_text

    return asyncio.run(run())


def test_board_w_draws_the_same_row_and_its_pick_says_what_it_is(
    limited_fleet: ProjectInfo,
) -> None:
    """``board -w`` hosts the same panel (``standalone``): the same one row, and its key shows
    what it counts there, as it has no left pane to select the agent in."""
    lane, detail = _board_w(limited_fleet)
    assert lane == [FAILED_ROW], lane
    assert detail.splitlines()[0] == FAILED_ROW.removeprefix("1  "), detail


def _manager_lines(project: ProjectInfo, count: int, now: datetime, *, first: int = 0) -> None:
    """``count`` lines from alpha's manager, each newer than every coder's."""
    with store_session() as store:
        store.upsert_session(
            TeamSession(
                id="ses_manager", project_id=project.id, role="manager", label="manager",
                started_at=now - timedelta(minutes=40), last_seen_at=now,
            )
        )  # fmt: skip
        for n in range(first, first + count):
            store.add_team_event(
                TeamEvent(
                    id=f"evt_manager_{n}", project_id=project.id, session_id="ses_manager",
                    kind="note", text=f"manager: round {n} noted",
                    created_at=now - timedelta(seconds=1000 - n),
                )
            )  # fmt: skip


@TMUX_ONLY
@LATER
def test_the_bell_and_the_lane_agree_when_450_later_lines_follow_the_failure(
    limited_fleet: ProjectInfo, now: datetime
) -> None:
    """The board's first read holds its newest 400 lines; a failed agent with no reset stays
    parked while the rest of the fleet writes. With 450 lines from the manager after
    ``coder-1``'s failure, the card's ● and the lane still name it, once, in asq and in
    ``board -w``: both read it from the store, not from the lines the feed holds."""
    _manager_lines(limited_fleet, 450, now)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        return {
            "chips": shown(card_for(app, "prj_alpha").query_one(CardChips)).split(),
            "lane": _lane(panel),
        }

    seen = drive(go)
    assert seen["chips"] == ["5", "·", "●", "·", f"{icons.LIMITED_ICON}4"], seen["chips"]
    assert seen["lane"] == [FAILED_ROW], seen["lane"]
    lane, _detail = _board_w(limited_fleet)
    assert lane == [FAILED_ROW], lane


@TMUX_ONLY
@LATER
def test_the_bell_and_the_lane_agree_once_an_open_board_drops_the_failure_from_its_feed(
    limited_fleet: ProjectInfo, monkeypatch: pytest.MonkeyPatch, now: datetime
) -> None:
    """The second way the line leaves a board: one left open keeps its last ``FEED_LIMIT``
    lines (2000; 20 here). ``coder-1``'s failure is on the feed at first; 30 manager lines
    later it has been dropped from it, and the ● and the lane still name ``coder-1``, once."""
    monkeypatch.setattr(BoardPanel, "FEED_LIMIT", 20)
    failure = "evt_ses_coder_1_handover_failed_9"  # `_line`'s id for coder-1's failure

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        seen: dict[str, Any] = {"on the feed at first": failure in panel._feed_order}
        seen["lane at first"] = _lane(panel)
        _manager_lines(limited_fleet, 30, now)
        await refreshed(app)
        panel.refresh_data()
        await settle(app)
        seen["on the feed after"] = failure in panel._feed_order
        seen["chips"] = shown(card_for(app, "prj_alpha").query_one(CardChips)).split()
        seen["lane"] = _lane(panel)
        return seen

    seen = drive(go)
    assert seen["on the feed at first"] and not seen["on the feed after"], seen
    assert seen["lane at first"] == [FAILED_ROW], seen["lane at first"]
    assert seen["chips"] == ["5", "·", "●", "·", f"{icons.LIMITED_ICON}4"], seen["chips"]
    assert seen["lane"] == [FAILED_ROW], seen["lane"]


@TMUX_ONLY
def test_the_row_shows_whole_at_100_columns(limited_fleet: ProjectInfo) -> None:
    """At 100 columns the lane is 67 cells wide: the row shows whole, as drawn, its sentence
    with nothing cut (no "…")."""

    async def go(pilot: Pilot[None]) -> str:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        (row,) = [row for row in panel.query(LaneRow) if row.display]
        # By cells: with the captain off, the sidebar card's wide glyphs share this line.
        return composited_text(app, row)

    drawn = drive(go, size=(100, 30))
    assert drawn.rstrip() == FAILED_ROW, drawn


@TMUX_ONLY
@LATER
def test_the_listing_flags_the_failed_one_and_fleet_json_says_what_it_said(
    limited_fleet: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fleet's listing flags ``coder-1`` alone, by the board's rule (``coder-4`` and
    ``coder-5`` wait); ``fleet ls --json``, which Remote serves verbatim, has the keys it had.
    And half an hour on, when the fleet no longer trusts a limit with no reset (its state falls
    back to its pane's), the flag stays with the lane's row: its ● does not go quiet."""
    statuses = fleet_service.list_agents(limited_fleet)
    payload = fleet_cli.agents_json(limited_fleet, statuses)

    assert {s.agent.label: (s.state, s.handover_failed) for s in statuses} == {
        "coder-1": ("limited", True),
        "coder-2": ("limited", False),
        "coder-3": ("limited", False),
        "coder-4": ("limited", False),
        "coder-5": ("limited", False),
    }
    rows = payload["agents"]
    assert isinstance(rows, list) and all("handover_failed" not in row for row in rows), rows

    # Its last word (ten minutes ago) past the window the fleet trusts a no-reset limit for.
    monkeypatch.setattr(team_service, "_STALE_AFTER", timedelta(minutes=5))
    from aisquare.cli.ui.sidebar import rings_the_bell  # here, so rc's code fails, not errors

    later = {s.agent.label: s for s in fleet_service.list_agents(limited_fleet)}
    assert later["coder-1"].state != "limited" and later["coder-1"].handover_failed
    assert rings_the_bell(later["coder-1"]) and not rings_the_bell(later["coder-5"])


@TMUX_ONLY
def test_a_failed_agent_whose_pane_died_with_no_session_end_rings_no_bell(
    limited_fleet: ProjectInfo,
) -> None:
    """``coder-1``'s pane goes with no SessionEnd: the very read that finds it dead flags
    nothing, so the card shows no ● for an agent that is no longer there (no ghost)."""
    from aisquare.cli.ui.sidebar import ALIVE_STATES, project_chips_text, rings_the_bell

    server = tmux_core._tmux
    assert isinstance(server, FakeServer)
    for pane in server.panes:
        if pane["pane_id"] == "%1":
            pane["pane_dead"], pane["pane_dead_status"] = "1", "0"

    statuses = fleet_service.list_agents(limited_fleet)
    gone = next(s for s in statuses if s.agent.label == "coder-1")
    assert gone.state not in ALIVE_STATES and not gone.handover_failed, gone.state
    assert not any(rings_the_bell(s) for s in statuses)
    assert "●" not in project_chips_text(limited_fleet, statuses).plain


def test_the_rule_needs_a_live_limited_agent_whose_failed_hand_over_has_no_reset(
    now: datetime,
) -> None:
    """With a reset to resume at, a failed hand-over is waiting, whatever stopped it (an error,
    no account with room, the cool-down): no need. With none known, each is a need, and its one
    thing to do is the same."""
    session = TeamSession(
        id="ses_x", project_id="prj_x", role="coder", label="coder-x", started_at=now,
        last_seen_at=now, state="limited", limit_resets_at=None,
    )  # fmt: skip
    errored = TeamEvent(
        seq=2, id="evt_x", project_id="prj_x", session_id="ses_x", kind="handover_failed",
        text=ERRORED.replace("coder-1", "coder-x"), created_at=now,
    )  # fmt: skip
    cooling = errored.model_copy(
        update={"text": "coder-x: not switched — moved 3 min ago; waiting for the reset instead"}
    )
    no_room = errored.model_copy(update={"text": NO_ROOM.replace("coder-4", "coder-x")})
    resets = session.model_copy(update={"limit_resets_at": now + RESET_IN})

    for failed in (errored, cooling, no_room):
        assert team_service.handover_failed(session, failed), failed.text
        assert not team_service.handover_failed(resets, failed), failed.text
    assert not team_service.handover_failed(session, None)
    assert not team_service.handover_failed(session, errored.model_copy(update={"kind": "limited"}))
    assert not team_service.handover_failed(session, errored.model_copy(update={"session_id": "y"}))
    for state in ("switching", "working", "attention"):
        assert not team_service.handover_failed(
            session.model_copy(update={"state": state}), errored
        )
    assert not team_service.handover_failed(session.model_copy(update={"ended_at": now}), errored)
    assert team_service.handover_failed_said("coder-x") == (
        "coder-x couldn't be moved: open it to move it"
    )


# --- silence's critical-only choice (SM1): what each silence hears -------------------------


def test_the_critical_needs_are_every_kind_but_an_agent_waiting_on_the_person() -> None:
    """SM1: what silence's critical-only choice still hears is rlx failing with a person to act,
    every kind but ``waiting`` (a permission, a dialog, a first message no turn took) and
    ``answer`` (MM2: what a manager that wraps up asks): nothing broke. Named in full here, so a
    kind joining or leaving it is a change to this test."""
    assert {
        needs_model.FAILED,
        needs_model.NOT_RESTARTED,
        needs_model.LOST,
        needs_model.CRASHED,
        needs_model.MANAGER_DOWN,
        needs_model.FLEET_DOWN,
        needs_model.HANDOVER,
        needs_model.KILLED_AGAIN,  # PK1: killed again soon after rlx brought it back
    } == needs_model.CRITICAL
    waits = {needs_model.WAITING, needs_model.ANSWER}
    assert needs_model.CRITICAL | waits == set(needs_model.KINDS)
    assert not needs_model.CRITICAL & waits


def test_each_silence_hears_its_kinds_and_rings_only_the_ones_that_ring() -> None:
    """Silence off hears every kind; its critical-only choice the critical ones; silence none
    (``needs.heard_kinds``). What rings stays :data:`needs.RINGS` within what is heard: a
    failed hand-over is heard (the project's dot) and never rings, with silence off too."""
    assert needs_model.heard_kinds(SILENCE_OFF) == set(needs_model.KINDS)
    assert needs_model.heard_kinds(SILENCE_CRITICAL) == needs_model.CRITICAL
    assert needs_model.heard_kinds(SILENCE_ALL) == frozenset()
    critical_rings = needs_model.RINGS & needs_model.heard_kinds(SILENCE_CRITICAL)
    assert critical_rings == needs_model.RINGS - {needs_model.WAITING}
    assert needs_model.HANDOVER in needs_model.CRITICAL - needs_model.RINGS


def test_the_bell_rings_for_a_kind_its_silence_hears_and_remembers_every_frame(
    now: datetime,
) -> None:
    """``needs.Bell`` given what silence hears: in its critical-only choice an agent coming to
    wait on the person rings nothing, a lost one rings once, and a spawn first seen held rings
    only for a critical need (RA9b). In silence nothing rings, and every frame is remembered
    whatever was heard, so a need that started unheard rings no later when silence goes."""
    critical = needs_model.heard_kinds(SILENCE_CRITICAL)
    every = needs_model.heard_kinds(SILENCE_OFF)
    coder_1 = status("prj_alpha", "coder-1", "coder", "working")
    coder_2 = status("prj_alpha", "coder-2", "coder", "working", minute=1)
    waits = coder_1.model_copy(update={"state": "attention"})
    lost = coder_2.model_copy(update={"state": "lost", "detail": "pane gone"})

    def at(seconds: int) -> datetime:
        return now + timedelta(seconds=seconds)

    def spawned(label: str, state: str, exit_status: int | None = None) -> FleetAgentStatus:
        row = status("prj_alpha", label, "coder", state, exit_status=exit_status)
        return row.model_copy(update={"agent": row.agent.model_copy(update={"created_at": at(30)})})

    bell = needs_model.Bell()
    assert not bell.ring(needs_model.frame([coder_1, coder_2]), at(0), heard=critical)
    assert not bell.ring(needs_model.frame([waits, coder_2]), at(1), heard=critical), "a wait"
    assert bell.ring(needs_model.frame([waits, lost]), at(2), heard=critical), "lost: once"
    assert not bell.ring(needs_model.frame([waits, lost]), at(3), heard=critical), "it stays"
    assert not bell.ring(needs_model.frame([waits, lost]), at(4), heard=every), "seen: no late"
    trusting, crashed = spawned("coder-3", "attention"), spawned("coder-4", "exited", 1)
    rows = [waits, lost, trusting]
    assert not bell.ring(
        needs_model.frame(rows), at(31), born=needs_model.born(rows), heard=critical
    ), "a spawn first seen waiting: unheard"
    rows = [waits, lost, trusting, crashed]
    assert bell.ring(
        needs_model.frame(rows), at(32), born=needs_model.born(rows), heard=critical
    ), "a spawn first seen crashed: heard, once"

    quiet = needs_model.Bell()
    assert not quiet.ring(needs_model.frame([coder_1, coder_2]), at(0), heard=frozenset())
    assert not quiet.ring(needs_model.frame([coder_1, lost]), at(1), heard=frozenset())
    assert not quiet.ring(needs_model.frame([coder_1, lost]), at(2), heard=every), "no late"
