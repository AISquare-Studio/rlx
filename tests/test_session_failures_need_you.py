"""A turn that failed on an API error, and a hand-over that could not start its replacement,
need the person: each takes one row on the board's needs-you lane, puts the ● on its card and rings
the bell once when it starts (0.10.3's RA3 and RA6, the needs-you audit's M1 and M2).

The owner's relax principle (#6683, #7005): the bell and the lane flag only when rlx itself
failed and a person has to act; waiting is never a need. A turn that ended on an API error (a
login that expired, credit run out, the API overloaded past Claude Code's retries) leaves its
agent at its prompt, its claim held, with nothing that retries it: the phone already flags it
(``remote_needs`` rule 10). A hand-over that stopped its agent and could not start the
replacement ends the agent's row, and the phone flags it too (``crashed``). These pin the
same in asq, read for real: the store as the hooks and the fleet write it, the fleet's own
listing over a fake tmux server, and the app's sidebar and board on top.

And what is not a need: a usage limit with a known reset (⏳ only), a hand-over that waits
for the reset by itself, an agent the person or the manager stopped, and a hand-over a live
manager was woken for.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from rich.cells import cell_len
from rich.text import Text
from textual.pilot import Pilot
from textual.widgets import Static

from aisquare.cli import fleet as fleet_cli
from aisquare.cli.ui import icons
from aisquare.cli.ui import spawn as spawn_ui
from aisquare.cli.ui.board import NEEDS_YOU, BoardPanel
from aisquare.cli.ui.board_parts import LABEL_MIN, LaneRow, NeedRow, fit_label, fit_need
from aisquare.cli.ui.sidebar import CardChips, bells_of
from aisquare.core import tmux as tmux_core
from aisquare.core.config import SILENCE_ALL, SILENCE_CRITICAL, Silence
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, FleetAgentStatus, ProjectInfo, TeamSession
from aisquare.services import fleet as fleet_service
from aisquare.services import needs
from aisquare.services import team as team_service
from tests.test_the_bell_says_what_needs_you import LATER, _alpha_board, _alphas_board
from tests.test_the_bell_says_what_needs_you import now as _now
from tests.test_ui_shell import (
    Script,
    card_for,
    composited_text,
    drive,
    fleet_app,
    on_screen,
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

#: Re-exported so pytest collects them here: the guard (autouse there, and here), and each
#: test's own time (``now``: read as the test starts, never at this file's import; with
#: :data:`LATER`, again 3 hours on with every module's clock moved, task #21).
no_real_tmux = _no_real_tmux
now = _now
script = _script

CODER = "agt_coder_1"
CODER_SESSION = "ses_coder_1"
MANAGER_SESSION = "ses_manager"


def _server() -> FakeServer:
    server = tmux_core._tmux
    assert isinstance(server, FakeServer)
    return server


def test_this_file_keeps_no_time_of_its_own_import() -> None:
    """Every case takes its time from ``now``: a time held from the import goes stale as a long
    suite runs, and the fleet's windows then read the store's rows otherwise."""
    held = [
        name for name, value in vars(sys.modules[__name__]).items() if isinstance(value, datetime)
    ]
    assert held == []


@pytest.fixture
def alpha(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, now: datetime) -> ProjectInfo:
    """Alpha (codename ``amber-otter``) beside beta, in the store and on a fake tmux server.
    ``coder-1`` is mid-turn: its session ``working``, its pane printing now. ``coder-2`` ended
    a turn as any turn ends (``waiting``): it needs nobody. No manager runs."""
    monkeypatch.setattr(tmux_core, "_tmux", FakeServer())
    server = _server()
    project, _beta = seed(
        tmp_path, ("prj_alpha", "alpha", "amber-otter"), ("prj_beta", "beta", None)
    )
    project.root.mkdir(parents=True, exist_ok=True)
    with store_session() as store:
        for n, state in ((1, "working"), (2, "waiting")):
            store.upsert_session(
                TeamSession(
                    id=f"ses_coder_{n}", project_id=project.id, role="coder",
                    label=f"coder-{n}", started_at=now - timedelta(minutes=40),
                    last_seen_at=now - timedelta(minutes=1), state=state,
                )
            )  # fmt: skip
            store.upsert_fleet_agent(
                FleetAgent(
                    id=f"agt_coder_{n}", project_id=project.id, label=f"coder-{n}",
                    role="coder", pane_id=f"%{n}", session_id=f"ses_coder_{n}",
                    cwd=project.root, created_at=now - timedelta(minutes=40),
                )
            )  # fmt: skip
            server.add(fleet_service.session_name("amber-otter"), f"%{n}")
    # coder-1's pane prints as its turn runs: read `working`, no screen captured.
    server.panes[0]["window_activity"] = str(int(now.timestamp()))
    fleet_service.take_census()  # each row's launch record, as a machine's first read makes it
    return project


def _lane(panel: BoardPanel) -> list[str]:
    return [shown(row) for row in panel.query(LaneRow) if row.display]


def _listed(pilot: Pilot[None]) -> list[str]:
    """Alpha's agents in the sidebar's last frame, by row id."""
    frame = fleet_app(pilot).sidebar.last_frame
    assert frame is not None
    return [status.agent.id for status in frame[1].get("prj_alpha", [])]


def _chips(pilot: Pilot[None]) -> str:
    return shown(card_for(fleet_app(pilot), "prj_alpha").query_one(CardChips))


async def _again(pilot: Pilot[None], panel: BoardPanel) -> None:
    """One more frame, as the two-second timer reads it, and the board's tick after it."""
    app = fleet_app(pilot)
    await refreshed(app)
    panel.refresh_data()
    await settle(app)


def _failed_turn(error: str, message: str) -> None:
    """``coder-1``'s turn ends on an API error, as Claude Code's ``StopFailure`` hook records it."""
    team_service.hook_stop_failure(CODER_SESSION, error=error, message=message, details=None)


def _row(agent_id: str = CODER) -> FleetAgent:
    with store_session() as store:
        row = store.get_fleet_agent(agent_id)
    assert row is not None
    return row


def _stopped(*, gone: bool = True) -> FleetAgent:
    """``coder-1`` stopped as a stop ends it: its ``/exit`` (status 0), its row recorded
    ``stopped`` and its window killed. ``gone``: the window is off the server."""
    with store_session() as store:
        ended = store.end_fleet_agent_if_live(CODER, exit_status=0, ended_by="stopped")
    assert ended is not None
    if gone:
        server = _server()
        server.panes[:] = [pane for pane in server.panes if pane["pane_id"] != "%1"]
    return ended


def _abandoned(ended: FleetAgent) -> None:
    """The hand-over's replacement did not start: the fleet's own way out of it (its parked
    claims released, the exit announced as :data:`fleet.HANDOVER_FAILED`, the manager nudged)."""
    fleet_service._abandon_handover(ended)


# --- RA3: a turn that ended on an API error ----------------------------------------------------

FAILURES = [
    pytest.param(
        "authentication_failed",
        "OAuth token has expired. Please obtain a new token.",
        "coder-1's login expired: open it to sign in",
        id="login-expired",
    ),
    pytest.param(
        "billing_error",
        "Credit balance is too low",
        "coder-1 is out of credit: open it to move it",
        id="credits-out",
    ),
    pytest.param(
        "server_error",
        "Overloaded",
        "coder-1's turn failed: open it to retry",
        id="overloaded",
    ),
]


@TMUX_ONLY
@pytest.mark.parametrize(("error", "message", "said"), FAILURES)
@LATER
def test_a_turn_that_failed_on_an_api_error_takes_one_lane_row_and_rings_once(
    alpha: ProjectInfo, error: str, message: str, said: str
) -> None:
    """``coder-1``'s turn ends on an API error: the next frame gives it one lane row, saying
    what happened and the one thing to do, a ● on alpha's card, and one bell. The frames after
    it, the failure standing, ring no more. The row's key opens ``coder-1``'s view, where its
    pane is."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        bells: list[str] = []
        app.bell = lambda: bells.append("rung")  # type: ignore[method-assign]
        panel = await _alphas_board(pilot)
        seen: dict[str, Any] = {"before": (_lane(panel), _chips(pilot), list(bells))}
        _failed_turn(error, message)
        await _again(pilot, panel)
        seen["after"] = (_lane(panel), _chips(pilot), list(bells))
        await _again(pilot, panel)
        await _again(pilot, panel)
        seen["later"] = (_lane(panel), _chips(pilot), list(bells))
        await pilot.press("1")
        await settle(app)
        seen["opened"] = app.content.current
        return seen

    seen = drive(go)
    lane, chips, bells = seen["before"]
    assert lane == [] and "●" not in chips and bells == [], seen["before"]
    lane, chips, bells = seen["after"]
    assert lane == [f"1  ❗ {said}"], lane
    assert "●" in chips.split(), chips  # one dot, no count (OA3)
    assert bells == ["rung"], "one bell for the one flip"
    assert seen["later"] == seen["after"], "the failure stands: no second bell, no second row"
    assert seen["opened"] == f"agent-{CODER}"


def _next_turn() -> None:
    """The person tells ``coder-1`` to go on: the prompt's hook marks the session working."""
    with store_session() as store:
        store.touch_session(CODER_SESSION, state="working")


def _agent_gone() -> None:
    """``coder-1``'s process ends: its pane dies, which the next listing records."""
    pane = next(pane for pane in _server().panes if pane["pane_id"] == "%1")
    pane["pane_dead"], pane["pane_dead_status"] = "1", "0"


@TMUX_ONLY
@pytest.mark.parametrize("then", [_next_turn, _agent_gone], ids=["next-turn", "agent-gone"])
@LATER
def test_a_failed_turn_clears_when_the_next_turn_starts_or_the_agent_ends(
    alpha: ProjectInfo, then: Any
) -> None:
    """The failure's row and ● stand until a hook moves the session past it (the next turn's
    prompt) or the agent ends: then the lane says nothing needs you, the card has no ●, and
    nothing rings again."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        bells: list[str] = []
        app.bell = lambda: bells.append("rung")  # type: ignore[method-assign]
        panel = await _alphas_board(pilot)
        _failed_turn("server_error", "Overloaded")
        await _again(pilot, panel)
        seen: dict[str, Any] = {"failed": (_lane(panel), _chips(pilot))}
        then()
        await _again(pilot, panel)
        seen["cleared"] = (_lane(panel), _chips(pilot))
        seen["lead"] = shown(panel.query_one("#lane-lead", Static))
        seen["bells"] = list(bells)
        return seen

    seen = drive(go)
    lane, chips = seen["failed"]
    assert lane == ["1  ❗ coder-1's turn failed: open it to retry"], lane
    assert "●" in chips.split(), chips  # one dot, no count (OA3)
    lane, chips = seen["cleared"]
    assert lane == [] and "●" not in chips, seen["cleared"]
    assert seen["lead"].startswith("nothing needs you"), seen["lead"]
    assert seen["bells"] == ["rung"], "the flip into the need rang once; its end rings nothing"


@TMUX_ONLY
@LATER
def test_the_listing_flags_a_failed_turn_by_the_phone_s_rule_and_fleet_json_keeps_its_keys(
    alpha: ProjectInfo,
) -> None:
    """The listing flags ``coder-1`` with its ``turn_failed`` line, the phone's rule 10: its
    session ``waiting`` and the line no older than its last hook. ``coder-2``, which ended a
    turn as any turn ends, is not flagged; neither is a line older than the session's last hook
    (a failure an earlier turn moved past). ``fleet ls --json``, which Remote serves verbatim,
    has the keys it had."""
    _failed_turn("authentication_failed", "OAuth token has expired.")
    statuses = {status.agent.label: status for status in fleet_service.list_agents(alpha)}
    assert statuses["coder-1"].state == "waiting"
    assert {label: needs.agent_need(s) for label, s in statuses.items()} == {
        "coder-1": "failed",
        "coder-2": None,
    }
    assert statuses["coder-1"].turn_failed == "authentication_failed: OAuth token has expired."
    payload = fleet_cli.agents_json(alpha, list(statuses.values()))
    rows = payload["agents"]
    assert isinstance(rows, list) and rows
    assert all("turn_failed" not in row and "not_restarted" not in row for row in rows), rows

    with store_session() as store:  # a hook since, the session still waiting: an old failure
        store.touch_session(CODER_SESSION, state="waiting")
    statuses = {status.agent.label: status for status in fleet_service.list_agents(alpha)}
    assert needs.agent_need(statuses["coder-1"]) is None


# --- RA6: a hand-over that stopped its agent and could not start the replacement -------------

NOT_RESTARTED_ROW = f"1  {icons.EXITED_ICON} coder-1 didn't restart: open it to restart it"


@TMUX_ONLY
@LATER
def test_a_hand_over_whose_replacement_did_not_start_takes_one_lane_row_and_rings_once(
    alpha: ProjectInfo,
) -> None:
    """A hand-over stops ``coder-1`` (its ``/exit``, its window killed) and starts the
    replacement: meanwhile the row is out of the listing, and nothing needs the person. The
    replacement does not start: the next frame shows ``coder-1``'s ended row again (💤, where
    Restart is), with one lane row, a ● on the card and one bell. The frames after ring no
    more. The row's key opens ``coder-1``'s view."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        bells: list[str] = []
        app.bell = lambda: bells.append("rung")  # type: ignore[method-assign]
        panel = await _alphas_board(pilot)
        ended = _stopped()
        await _again(pilot, panel)
        seen: dict[str, Any] = {
            "moving": (_lane(panel), _chips(pilot), list(bells)),
            "listed while moving": _listed(pilot),
        }
        _abandoned(ended)
        await _again(pilot, panel)
        seen["abandoned"] = (_lane(panel), _chips(pilot), list(bells))
        seen["row"] = on_screen(row_for(app, CODER))  # its padding is the row's own (SB1)
        await _again(pilot, panel)
        await _again(pilot, panel)
        seen["later"] = (_lane(panel), _chips(pilot), list(bells))
        await pilot.press("1")
        await settle(app)
        seen["opened"] = app.content.current
        return seen

    seen = drive(go)
    lane, chips, bells = seen["moving"]
    assert lane == [] and "●" not in chips and bells == [], seen["moving"]
    assert seen["listed while moving"] == ["agt_coder_2"], seen["listed while moving"]
    lane, chips, bells = seen["abandoned"]
    assert lane == [NOT_RESTARTED_ROW], lane
    assert "●" in chips.split(), chips  # one dot, no count (OA3)
    assert bells == ["rung"], "one bell for the one flip"
    assert "coder-1" in seen["row"] and f"{icons.EXITED_ICON} exited" in seen["row"], seen["row"]
    assert seen["later"] == seen["abandoned"], "it stands: no second bell, no second row"
    assert seen["opened"] == f"agent-{CODER}"


def _replacement_started(now: datetime) -> None:
    """A row of ``coder-1``'s label starts after all (the person's Restart, a manager's)."""
    with store_session() as store:
        store.upsert_fleet_agent(
            FleetAgent(
                id="agt_coder_1b", project_id="prj_alpha", label="coder-1", role="coder",
                pane_id="%9", session_id=CODER_SESSION, cwd=_row().cwd,
                created_at=now,
            )
        )  # fmt: skip
    _server().add(fleet_service.session_name("amber-otter"), "%9")
    fleet_service.take_census()


def _an_hour_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """The row's end falls out of the window the phone keeps a crash for (an hour)."""
    monkeypatch.setattr(fleet_service, "NOT_RESTARTED_WINDOW", timedelta(0), raising=False)


@TMUX_ONLY
@pytest.mark.parametrize("then", ["replacement", "hour"], ids=["replacement-started", "an-hour-on"])
@LATER
def test_a_hand_over_s_row_clears_once_a_replacement_starts_or_its_hour_passes(
    alpha: ProjectInfo, monkeypatch: pytest.MonkeyPatch, then: str, now: datetime
) -> None:
    """The ended row's need stands until a row of its label starts (the replacement after all,
    or a Restart) or its hour passes: then it leaves the lane and the ●, and the ended row
    leaves the listing as any killed window's does."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        panel = await _alphas_board(pilot)
        _abandoned(_stopped())
        await _again(pilot, panel)
        seen: dict[str, Any] = {"abandoned": (_lane(panel), _chips(pilot))}
        if then == "replacement":
            _replacement_started(now)
        else:
            _an_hour_on(monkeypatch)
        await _again(pilot, panel)
        seen["cleared"] = (_lane(panel), _chips(pilot))
        seen["rows"] = _listed(pilot)
        return seen

    seen = drive(go)
    lane, chips = seen["abandoned"]
    assert lane == [NOT_RESTARTED_ROW] and "●" in chips.split(), seen["abandoned"]
    lane, chips = seen["cleared"]
    assert lane == [] and "●" not in chips, seen["cleared"]
    assert CODER not in seen["rows"], seen["rows"]


# --- what is not a need --------------------------------------------------------------------------


def _limited_with_a_reset() -> None:
    """``coder-1``'s turn ends on its usage limit, the message naming the reset."""
    _failed_turn("rate_limit", "You've hit your session limit · resets 12:30am")


def _waits_for_the_reset() -> None:
    """``coder-1`` at its limit, a reset known, and its hand-over found no account with room:
    it stays parked and resumes by itself at the reset (``fleet.switch``'s own words)."""
    _limited_with_a_reset()
    team_service.hook_handover_failed(
        "prj_alpha",
        "coder-1: not switched — no account under the line for 'coder-1' (it is on slot 1) — "
        "every other account is turned off, over switch_at or unreadable; "
        "it stays parked until a reset",
        session_id=CODER_SESSION,
        label="coder-1",
    )


def _stopped_by(actor: str) -> Any:
    def stop() -> None:
        ended = _stopped()
        with store_session() as store:
            fleet_service._emit_exit(store, ended, actor=actor)

    stop.__name__ = f"_stopped_by_{actor}"
    return stop


@TMUX_ONLY
@pytest.mark.parametrize(
    "then",
    [_limited_with_a_reset, _waits_for_the_reset, _stopped_by("user"), _stopped_by(CODER_SESSION)],
    ids=[
        "limit-with-a-reset",
        "hand-over-waits-for-the-reset",
        "stopped-by-the-person",
        "stopped-by-an-agent",
    ],
)
@LATER
def test_waiting_and_a_stop_someone_asked_for_take_no_row_and_ring_no_bell(
    alpha: ProjectInfo, then: Any
) -> None:
    """Not needs (the relax principle): a usage limit with a known reset is ⏳, waiting; a
    hand-over that found no room waits for that reset and resumes by itself; an agent the
    person or another agent (the manager) stopped exited cleanly, as asked. None takes a lane
    row, a ● or a bell, and no row is flagged."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        bells: list[str] = []
        app.bell = lambda: bells.append("rung")  # type: ignore[method-assign]
        panel = await _alphas_board(pilot)
        then()
        await _again(pilot, panel)
        await _again(pilot, panel)
        return {
            "lane": _lane(panel),
            "chips": _chips(pilot),
            "bells": list(bells),
            "needs": {s.agent.label: needs.agent_need(s) for s in fleet_service.list_agents(alpha)},
        }

    seen = drive(go)
    assert seen["lane"] == [] and "●" not in seen["chips"], seen
    assert seen["bells"] == [], seen["bells"]
    assert not any(seen["needs"].values()), seen["needs"]
    if then in (_limited_with_a_reset, _waits_for_the_reset):
        assert f"{icons.LIMITED_ICON}1" in seen["chips"].split(), seen["chips"]


def _manager(state: str, now: datetime) -> None:
    """A live manager on alpha's board, as ``fleet spawn manager`` records it."""
    with store_session() as store:
        store.upsert_session(
            TeamSession(
                id=MANAGER_SESSION, project_id="prj_alpha", role="manager", label="manager",
                started_at=now - timedelta(minutes=40), last_seen_at=now, state=state,
            )
        )  # fmt: skip
        store.upsert_fleet_agent(
            FleetAgent(
                id="agt_manager", project_id="prj_alpha", label="manager", role="manager",
                pane_id="%7", session_id=MANAGER_SESSION, cwd=_row().cwd,
                created_at=now - timedelta(minutes=40),
            )
        )  # fmt: skip
    _server().add(fleet_service.session_name("amber-otter"), "%7")
    fleet_service.take_census()


@TMUX_ONLY
@pytest.mark.parametrize(("state", "flagged"), [("working", False), ("limited", True)])
@LATER
def test_a_hand_over_a_live_manager_takes_is_its_and_no_need(
    alpha: ProjectInfo, state: str, flagged: bool, now: datetime
) -> None:
    """The fleet wakes the manager for an agent whose replacement did not start
    (``_abandon_handover``): a live manager that takes what it is told (``working``) has it,
    and the row leaves the listing as before. One that cannot take it (at its own limit) leaves
    it to the person: the row stays, flagged. The phone's rule (``_needs_nudged``)."""
    _manager(state, now)
    _abandoned(_stopped())
    statuses = {status.agent.label: status for status in fleet_service.list_agents(alpha)}
    if flagged:
        found = needs.agent_need(statuses["coder-1"]) if "coder-1" in statuses else None
        assert found == "not_restarted", sorted(statuses)
        assert statuses["coder-1"].state == "exited"
    else:
        assert "coder-1" not in statuses, sorted(statuses)
    everything = fleet_service.list_agents(alpha, live_only=False)
    assert CODER in {status.agent.id for status in everything}, "fleet ls --all keeps every row"


# --- the words, at 60 and 100 columns ------------------------------------------------------------


@TMUX_ONLY
@pytest.mark.parametrize("size", [(100, 30), (60, 24)], ids=["100x30", "60x24"])
def test_the_rows_say_the_one_thing_to_do_and_fit_the_lane(
    alpha: ProjectInfo, size: tuple[int, int]
) -> None:
    """Both rows on the lane at once (``coder-2``'s turn failed, ``coder-1``'s hand-over did
    not restart it), in the lane's order, as drawn: at 100 columns (67 cells) and at 60 (58
    cells) each row whole, what happened and the one thing to do. Each sentence is at most 48
    cells for a label of 10 characters (``test_needs_model``), so this holds for any label up
    to that. No row says what its key does: the heading says it once (BF8)."""
    with store_session() as store:
        store.touch_session("ses_coder_2", state="working")
    team_service.hook_stop_failure(
        "ses_coder_2", error="server_error", message="Overloaded", details=None
    )
    _abandoned(_stopped())

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        rows = [row for row in panel.query(LaneRow) if row.display]
        return {
            "drawn": [composited_text(app, row).rstrip() for row in rows],
            "cells": [row.region.width for row in rows],
        }

    seen = drive(go, size=size)
    failed = "1  ❗ coder-2's turn failed: open it to retry"
    restart = f"2  {icons.EXITED_ICON} coder-1 didn't restart: open it to restart it"
    assert seen["cells"][0] == {100: 67, 60: 58}[size[0]], "the lane, as measured"
    assert seen["drawn"] == [failed, restart], seen


def test_board_w_draws_the_rows_and_its_pick_says_what_to_do(alpha: ProjectInfo) -> None:
    """``board -w`` hosts the same panel (``standalone``), its fleet rows read by its app: the
    same rows, and the pick shows the row's words where asq selects the agent."""
    from tests.test_the_bell_says_what_needs_you import _board_w

    _failed_turn("billing_error", "Credit balance is too low")
    lane, detail = _board_w(alpha)
    assert lane == ["1  ❗ coder-1 is out of credit: open it to move it"], lane
    assert detail.splitlines()[0] == "❗ coder-1 is out of credit: open it to move it", detail


# --- a long name is cut, never the one thing to do (#7491, MINOR 1) ----------------------------

LONG_LABELS = (
    "coder-plucky-ibex-mended",
    "coder-sturdy-lynx-folded",
    "coder-placid-wren-tested",
    "coder-gentle-mole-merged",
)
"""Four names as long as spawn lets one be (``LABEL_MAX``), the dice words' shape."""


def _long_rows() -> list[FleetAgentStatus]:
    """One row of each agent need, in the lane's order, each agent a :data:`LONG_LABELS` name:
    at a prompt, a failed turn, a failed hand-over (#104), a hand-over that didn't restart."""
    flags: list[dict[str, Any]] = [
        {"state": "attention"},
        {"state": "waiting", "turn_failed": "authentication_failed: OAuth token has expired."},
        {"state": "limited", "handover_failed": True},
        {"state": "exited", "not_restarted": True},
    ]
    return [
        status("prj_alpha", label, "coder", "working", minute=n).model_copy(update=flagged)
        for n, (label, flagged) in enumerate(zip(LONG_LABELS, flags, strict=True), start=1)
    ]


LANES = {"100x30": 67, "80x24": 47, "70x24": 38, "60x24": 58}
"""The lane's width in cells at each terminal size: asq shows its sidebar from 70 columns, so
the lane is narrower at 70-80 than at 60 (#7544)."""
SHORTENED = {
    100: [],
    80: [needs.HANDOVER, needs.NOT_RESTARTED],
    70: [needs.FAILED, needs.HANDOVER, needs.NOT_RESTARTED],
    60: [],
}
"""The kinds whose row says its short form at each width, for the four long-named rows."""


@pytest.mark.parametrize("size", [(100, 30), (80, 24), (70, 24), (60, 24)], ids=list(LANES))
def test_a_long_name_is_cut_in_its_middle_never_the_one_thing_to_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: Script, size: tuple[int, int]
) -> None:
    """Every agent row on the lane, its agent named as long as spawn allows (24 characters), as
    drawn: what happened and the one thing to do always whole. Where the row does not fit, the
    name is cut in its middle (``coder-p…mended``): at 60 columns (58 cells) three of the four,
    at 100 (67) the two longest sentences'. At 70 and 80
    columns (38 and 47 cells, #7544), where even a name of ``LABEL_MIN`` cells leaves no room
    for the whole sentence, the row says its short form, which ends at the action
    (``didn't restart: open it``). The row's content is still the whole sentence."""
    assert {len(label) for label in LONG_LABELS} == {spawn_ui.LABEL_MAX}
    seed(tmp_path, ("prj_alpha", "alpha", None), ("prj_beta", "beta", None))
    _alpha_board(monkeypatch, [], [], [])
    rows = _long_rows()
    script["prj_alpha"] = rows

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        lane = [row for row in panel.query(LaneRow) if row.display]
        return {
            "drawn": [composited_text(app, row).rstrip() for row in lane],
            "said": [shown(row) for row in lane],
            "cells": {row.region.width for row in lane},
        }

    seen = drive(go, size=size)
    (width,) = seen["cells"]
    assert width == LANES[f"{size[0]}x{size[1]}"], "the lane's width, as measured"
    glyphs = {kind: glyph for kind, glyph, _one, _many in NEEDS_YOU}
    assert len(seen["drawn"]) == len(rows), seen
    names: list[str] = []
    shortened: list[str] = []
    for n, (row, drawn, whole) in enumerate(
        zip(rows, seen["drawn"], seen["said"], strict=True), start=1
    ):
        kind = needs.agent_need(row)
        assert kind is not None
        label = row.agent.label
        said = needs.agent_said(row, kind)
        lead = f"{n}  {glyphs[kind]} "
        assert whole.startswith(f"{lead}{said}"), whole
        words = said
        if cell_len(lead) + LABEL_MIN + cell_len(said.removeprefix(label)) > width:
            words = needs.short_said(said)
            shortened.append(kind)
        rest = words.removeprefix(label)
        assert cell_len(drawn) <= width, (drawn, width)
        assert drawn.startswith(lead) and rest in drawn, f"the one thing to do, whole: {drawn}"
        assert (needs.ACTION in said and needs.ACTION in drawn) or kind == needs.WAITING, drawn
        name = drawn.removeprefix(lead).split(rest)[0]
        names.append(name)
        if cell_len(lead) + cell_len(words) <= width:
            assert name == label, drawn
            continue
        head, _, tail = name.partition("…")
        assert tail and label.startswith(head) and label.endswith(tail), name
        assert cell_len(lead) + cell_len(words) - cell_len(label) + cell_len(name) == width, (
            "the name is cut by just what the row needs"
        )
    whole_names = [name for name in names if name in LONG_LABELS]
    # At 100 columns two more names are whole since IC1: each row's mark is one cell, where
    # the crashed and not-restarted rows' emoji were two.
    assert len(whole_names) == {100: 4, 80: 0, 70: 0, 60: 1}[size[0]], names
    assert shortened == SHORTENED[size[0]], "the short form only where the whole cannot fit"


@pytest.mark.parametrize("size", [(100, 30), (80, 24), (70, 24)], ids=["100x30", "80x24", "70x24"])
def test_no_row_says_what_its_key_does_the_heading_says_it_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: Script, size: tuple[int, int]
) -> None:
    """BF8, the B3 audit's item 7: the lane's heading says what a row's key or a click does,
    once ("a number or a click acts on its row"), and no row says it again (rc ended each with
    "selects it", ``board -w``'s with "shows it"). Every agent row, its agent named as long as
    spawn allows (24 characters), at 100, 80 and 70 columns: its content is its need's words
    alone, and as drawn it ends at its action, whole or in its short form, never cut there."""
    seed(tmp_path, ("prj_alpha", "alpha", None), ("prj_beta", "beta", None))
    _alpha_board(monkeypatch, [], [], [])
    rows = _long_rows()
    script["prj_alpha"] = rows

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        lane = [row for row in panel.query(LaneRow) if row.display]
        return {
            "heading": shown(panel.query_one("#lane-lead", Static)),
            "said": [shown(row) for row in lane],
            "drawn": [composited_text(app, row).rstrip() for row in lane],
        }

    seen = drive(go, size=size)
    assert seen["heading"] == "needs you — a number or a click acts on its row", seen
    glyphs = {kind: glyph for kind, glyph, _one, _many in NEEDS_YOU}
    assert len(seen["said"]) == len(rows), seen
    for n, (row, said, drawn) in enumerate(
        zip(rows, seen["said"], seen["drawn"], strict=True), start=1
    ):
        kind = needs.agent_need(row)
        assert kind is not None
        words = needs.agent_said(row, kind)
        assert said == f"{n}  {glyphs[kind]} {words}", said
        label = row.agent.label
        ends = {words.removeprefix(label), needs.short_said(words).removeprefix(label)}
        assert any(drawn.endswith(end) for end in ends), f"ends at its action: {drawn}"
        assert "selects it" not in drawn and "shows it" not in drawn, drawn


def test_the_fit_cuts_the_name_in_its_middle_never_the_action() -> None:
    """``board_parts.fit_need``, the one place every agent row is drawn to its width: whole
    where it fits, else its name cut in its middle. It says nothing of what its key does (BF8:
    the lane's heading says that, once)."""
    lead = Text("1  ")
    w = 2 - cell_len(icons.EXITED_ICON)  # IC1: the mark is one cell where the emoji was two
    need = NeedRow(
        f"{icons.EXITED_ICON}", "coder-plucky-ibex-mended", " didn't restart: open it to restart it"
    )
    sentence = (
        f"1  {icons.EXITED_ICON} coder-plucky-ibex-mended didn't restart: open it to restart it"
    )
    assert fit_need(lead, need, 200).plain == sentence
    assert fit_need(lead, need, cell_len(sentence)).plain == sentence
    cut = fit_need(lead, need, 58 - w).plain
    assert cut == f"1  {icons.EXITED_ICON} coder-p…mended didn't restart: open it to restart it", (
        cut
    )
    assert cell_len(cut) == 58 - w
    assert fit_label("coder-1", 7) == "coder-1"
    assert fit_label("coder-plucky-ibex-mended", 12) == "coder-…ended"
    assert fit_label("coder-plucky-ibex-mended", 1) == "co…ed", "never under LABEL_MIN"
    assert cell_len(fit_label("coder-plucky-ibex-mended", 1)) == LABEL_MIN


def test_under_49_cells_the_row_says_its_short_form_and_a_short_name_stays_whole() -> None:
    """#7544: the whole sentence while a name of ``LABEL_MIN`` cells leaves room for it (49
    cells for this one with a two-cell mark, 48 with IC1's one-cell mark: ``w``), else the
    short form, ending at the action, its name cut to fit that.
    Only a row too narrow for even that is cut at its end (by the row). And a name of
    ``LABEL_MIN`` cells or fewer is never cut: no ellipsis that cuts nothing (NIT 1)."""
    lead = Text("1  ")
    label = "coder-plucky-ibex-mended"
    said = f"{label} didn't restart: open it to restart it"
    short = needs.short_said(said)
    w = 2 - cell_len(icons.EXITED_ICON)  # IC1: the mark is one cell where the emoji was two
    need = NeedRow(
        f"{icons.EXITED_ICON}", label, said.removeprefix(label), short.removeprefix(label)
    )
    assert (
        fit_need(lead, need, 49 - w).plain
        == f"1  {icons.EXITED_ICON} co…ed didn't restart: open it to restart it"
    )
    assert (
        fit_need(lead, need, 48 - w).plain
        == f"1  {icons.EXITED_ICON} coder-plu…x-mended didn't restart: open it"
    )
    assert (
        fit_need(lead, need, 38 - w).plain
        == f"1  {icons.EXITED_ICON} code…ded didn't restart: open it"
    )
    assert cell_len(fit_need(lead, need, 30 - w).plain) == 35 - w, "cut at its end by the row"
    unshortened = NeedRow(f"{icons.EXITED_ICON}", label, need.rest)
    assert fit_need(lead, unshortened, 38 - w).plain == fit_need(lead, unshortened, 49 - w).plain, (
        "a row with no short form keeps its sentence"
    )
    assert [fit_label(name, cells) for name, cells in [("mgr", 1), ("cod3", 3), ("c", 0)]] == [
        "mgr",
        "cod3",
        "c",
    ]
    assert fit_label("coder", 2) == "coder" and fit_label("coder-", 2) == "co…r-"


def test_every_kind_has_a_short_form_ending_at_its_action_that_fits_70_columns() -> None:
    """``needs.short_said``: each agent need's words without what the action is for. With the
    name at ``LABEL_MIN`` cells each fits the lane at 70 columns (38 cells), the narrowest."""
    shorts = [
        needs.short_said(said)
        for said in (
            needs.failed_turn_said("coder-1", "authentication_failed: OAuth token has expired."),
            needs.failed_turn_said("coder-1", "billing_error: credit balance is too low"),
            needs.failed_turn_said("coder-1", "overloaded_error: Overloaded"),
            team_service.handover_failed_said("coder-1"),
            needs.not_restarted_said("coder-1"),
            "coder-1 waits for you in its pane",
        )
    ]
    assert shorts == [
        "coder-1's login expired: open it",
        "coder-1 is out of credit: open it",
        "coder-1's turn failed: open it",
        "coder-1 couldn't be moved: open it",
        "coder-1 didn't restart: open it",
        "coder-1 waits for you in its pane",
    ]
    for short in shorts:
        assert (
            cell_len(f"1  {icons.EXITED_ICON} ")
            + LABEL_MIN
            + cell_len(short.removeprefix("coder-1"))
            <= 38
        )


# --- silence's critical-only choice (SM1) ---------------------------------------------------


@pytest.mark.parametrize(
    "failure",
    [
        {"state": "waiting", "turn_failed": "authentication_failed: OAuth token has expired."},
        {"state": "exited", "not_restarted": True},
    ],
    ids=["failed turn", "not restarted"],
)
@pytest.mark.parametrize("silence", [SILENCE_CRITICAL, SILENCE_ALL], ids=["critical-only", "all"])
def test_a_failed_turn_and_a_hand_over_that_did_not_restart_ring_through_critical_only(
    failure: dict[str, Any], silence: Silence
) -> None:
    """SM1: both are rlx failing with a person to act, so critical (``needs.CRITICAL``):
    silence's critical-only choice still hears them, a bell for the flip and the card's dot
    (``sidebar.bells_of``). Silence hears neither."""
    heard = needs.heard_kinds(silence)
    working = status("prj_alpha", "coder-1", "coder", "working", minute=1)
    failed = working.model_copy(update=failure)
    bell = needs.Bell()
    start = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    bell.ring(needs.frame([working]), start, heard=heard)
    rang = bell.ring(needs.frame([failed]), start + timedelta(seconds=1), heard=heard)
    critical = silence == SILENCE_CRITICAL
    assert rang is critical, (failure, silence)
    assert (bells_of([failed], heard) == 1) is critical, (failure, silence)
