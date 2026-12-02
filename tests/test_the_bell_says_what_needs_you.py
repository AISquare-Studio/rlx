"""What needs the person is said by the bell and the board's lane, and by nothing over the app.

The owner's second sandbox feedback (2C, #102): the one-line strip over every view that named
what needed the person in any project (UX audit M7) was noisy; the bell is enough. It is gone,
with its F6. These pin what stays, in the real shell and the suite's scratch home: the sidebar's
🔔 count on the project and on the agent's row, the board's needs-you lane, and a lane row's
key opening what it names. And they pin what went: the panes start on the app's first row, and
F6 opens nothing.

Two projects in the store; each board's read is scripted (``team.board_read``) and the fleet's
agents are scripted rows on the tests' private socket.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import TabbedContent

from aisquare.cli.ui.app import Panes, PaneSwitch
from aisquare.cli.ui.board import BoardPanel
from aisquare.cli.ui.board_parts import LaneRow
from aisquare.cli.ui.sidebar import CardChips, ProjectSelected
from aisquare.models import ProjectInfo, TeamEvent, TeamSession, TeamTask
from aisquare.services import team as team_service
from tests.test_ui_shell import (
    Script,
    card_for,
    composited,
    drive,
    fleet_app,
    row_for,
    seed,
    settle,
    shown,
    status,
)
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

NOW = datetime.now(UTC).replace(microsecond=0)
"""A question counts for a day (``queue.QUESTION_HORIZON``): the board reads the real clock."""
CODER = "agt_alpha_coder-1"
BLOCKED = "tsk_alpha0001"


@pytest.fixture
def alpha_needs_you(tmp_path: Path, script: Script, monkeypatch: pytest.MonkeyPatch) -> None:
    """Alpha and beta in the sidebar. On alpha's board, ``coder-1`` waits in its pane (its
    fleet row ``attention``), the manager asks a question, and card #1 is blocked; beta has
    nothing that needs the person."""
    alpha, _beta = seed(tmp_path, ("prj_alpha", "alpha", None), ("prj_beta", "beta", None))
    seen = {"started_at": NOW - timedelta(minutes=20), "last_seen_at": NOW - timedelta(minutes=1)}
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
        status="blocked", created_at=NOW - timedelta(hours=1), updated_at=NOW,
    )  # fmt: skip
    asked = TeamEvent(
        seq=1, id="evt_alpha1", project_id=alpha.id, session_id=manager.id, kind="question",
        text="staging or prod first?", created_at=NOW - timedelta(minutes=3),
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
    """The sidebar's 🔔 count is on alpha's card and on ``coder-1``'s row, none on beta's;
    alpha's lane lists the waiting agent, the question and the blocked card in its order; ``1``
    selects the waiting agent (its view opens, where its pane is answered), and ``3`` opens the
    blocked card in the board's reader."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        seen: dict[str, Any] = {
            "alpha": shown(card_for(app, "prj_alpha").query_one(CardChips)).split(),
            "beta": shown(card_for(app, "prj_beta").query_one(CardChips)).split(),
            "coder row": composited(row_for(app, CODER)),
        }
        panel = await _alphas_board(pilot)
        seen["lane"] = [shown(row) for row in panel.query(LaneRow) if row.display]
        await pilot.press("1")
        await settle(app)
        seen["after 1"] = app.content.current
        panel = await _alphas_board(pilot)
        await pilot.press("3")
        await settle(app)
        seen["after 3"] = (app.content.current, panel._reading)
        return seen

    seen = drive(go)
    assert "🔔1" in seen["alpha"], seen["alpha"]
    assert not any("🔔" in chip for chip in seen["beta"]), seen["beta"]
    assert "🔔" in seen["coder row"], seen["coder row"]
    assert [line.split("   ")[0] for line in seen["lane"]] == [
        "1  🔔 coder-1 waits for you in its pane",
        "2  ❓ manager asks: staging or prod first?",
        "3  ⛔ #1 wire the auth — blocked",
    ], seen["lane"]
    assert seen["after 1"] == f"agent-{CODER}"
    assert seen["after 3"] == ("project-prj_alpha", BLOCKED)
