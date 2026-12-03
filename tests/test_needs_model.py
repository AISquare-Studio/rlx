"""The needs model (``services.needs``): the one rule the board's lane, its bell and the
sidebar's 🔔 read (0.10.3's bell core, RA1 and RA2).

The UI tests (``test_the_bell_says_what_needs_you``, ``test_board_needs_you``) pin what each
place shows; these pin the rule itself: what one fleet row raises, read off its DERIVED state;
when the bell sounds; and the order the lane lists the needs in.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from aisquare.models import FleetAgent, FleetAgentStatus, ProjectInfo, TeamEvent, TeamSession
from aisquare.services import needs

NOW = datetime.now(UTC).replace(microsecond=0)
PROJECT = ProjectInfo(id="prj_needs", root=Path("/tmp/needs-project"))


def _session(label: str, role: str = "coder", state: str = "working") -> TeamSession:
    return TeamSession(
        id=f"ses_{label}",
        project_id=PROJECT.id,
        role=role,
        label=label,
        state=state,
        started_at=NOW - timedelta(minutes=20),
        last_seen_at=NOW - timedelta(minutes=1),
    )


def _row(
    label: str, state: str, *, stored: str = "working", failed: bool = False
) -> FleetAgentStatus:
    """``label``'s fleet row: ``state`` as the fleet derived it, ``stored`` as its session says."""
    session = _session(label, state=stored)
    agent = FleetAgent(
        id=f"agt_{label}",
        project_id=PROJECT.id,
        label=label,
        role="coder",
        pane_id=f"%{label}",
        session_id=session.id,
        cwd=PROJECT.root,
        created_at=NOW - timedelta(minutes=20),
    )
    return FleetAgentStatus(agent=agent, state=state, session=session, handover_failed=failed)


def test_a_row_s_need_is_read_off_its_derived_state_never_its_stored_one() -> None:
    """RA2: a row stored ``attention`` whose pane moved on after a grant derives ``working`` and
    raises nothing; a row the fleet derives ``attention`` waits. A failed hand-over with no reset
    is a need; a limit with a known reset (⏳) is waiting, never one. (A lost or crashed row is
    RA4's need: ``test_fleet_failures_need_the_person``.)"""
    assert needs.agent_need(_row("a", "attention", stored="attention")) == needs.WAITING
    assert needs.agent_need(_row("b", "working", stored="attention")) is None
    assert needs.agent_need(_row("c", "limited", stored="limited", failed=True)) == needs.HANDOVER
    assert needs.agent_need(_row("d", "limited", stored="limited")) is None
    for state in ("waiting", "exited", "paused", "unknown"):
        assert needs.agent_need(_row("e", state)) is None, state


def test_the_bell_sounds_once_for_an_agent_seen_before_that_newly_waits() -> None:
    """``rings``: never on the first frame, nor for an agent first seen; once when a seen agent
    starts to wait; not again while it waits. A failed hand-over counts in the 🔔 but has never
    sounded the bell, and a question is no agent's."""
    quiet = {"agt_a": None, "agt_b": None}
    waits = {"agt_a": needs.WAITING, "agt_b": None}

    assert not needs.rings({}, waits), "the first frame: the person just opened the app"
    assert not needs.rings({"agt_b": None}, waits), "agt_a first seen already waiting"
    assert needs.rings(quiet, waits)
    assert not needs.rings(waits, waits), "it still waits: no second bell"
    assert not needs.rings(quiet, {**quiet, "agt_a": needs.HANDOVER})
    assert needs.rings({**quiet, "agt_a": needs.HANDOVER}, waits), "the wait is new"
    assert needs.frame([_row("a", "attention"), _row("b", "working")]) == {
        "agt_a": needs.WAITING,
        "agt_b": None,
        needs.PROJECT_KEY + PROJECT.id: None,  # the project's own need (RA5): none here
    }


def test_the_needs_come_in_the_lane_s_order_and_no_frame_raises_no_agent_s() -> None:
    """Every agent's need before a question, waiting before a failed hand-over, whatever order
    the rows came in; before a frame came (``None``), a stored ``attention`` raises nothing."""
    manager = _session("manager", role="manager")
    asked = TeamEvent(
        seq=1, id="evt_1", project_id=PROJECT.id, session_id=manager.id, kind="question",
        text="staging or prod first?", created_at=NOW - timedelta(minutes=2),
    )  # fmt: skip
    board = needs.BoardSeen(PROJECT, [manager, _session("a", state="attention")], [], [asked], 1)
    rows = [_row("c", "limited", failed=True), _row("a", "attention", stored="attention")]

    found = needs.project_needs(rows, board, now=NOW)
    before_a_frame = needs.project_needs(None, board, now=NOW)

    assert [(need.kind, need.subject) for need in found] == [
        (needs.WAITING, "a"),
        (needs.HANDOVER, "c"),
        (needs.QUESTION, "manager"),
    ]
    assert [need.agent_id for need in found] == ["agt_a", "agt_c", None]
    assert [(need.kind, need.subject) for need in before_a_frame] == [(needs.QUESTION, "manager")]
    assert needs.KINDS == (
        needs.FLEET_DOWN,
        needs.MANAGER_DOWN,
        needs.WAITING,
        needs.LOST,
        needs.CRASHED,
        needs.HANDOVER,
        needs.QUESTION,
    )
    assert {needs.WAITING, needs.HANDOVER, needs.LOST, needs.CRASHED} == needs.AGENT_KINDS
