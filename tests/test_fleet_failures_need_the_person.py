"""A fleet that failed needs the person (RA4, RA5): one rule, the needs model's, says so.

0.10.3's bell core made the needs model (``services.needs``) the one rule the board's lane, its
bell and the sidebar's 🔔 read. Until now it knew a pane waiting on a prompt and a failed
hand-over: an agent whose pane was gone, one that crashed, a project whose manager died with
none to replace it, and a tmux that answered nobody, needed the person and nothing said so.

The relax principle (#6683, #7005) holds for each: the bell and the lane flag only when rlx
itself failed and a person must act. So what the person or rlx did on purpose is never a need:
an agent stopped, a worker that finished with exit 0, an agent paused, a manager on standby or
at its limit, a manager being replaced. RA10's false stale goes with it: a manager on standby
went quiet for longer than 30 minutes and read as absent, and a coder's question to it fell to
the person; a manager truly down is the fleet's to say, once.

These pin the rule over plain fleet rows, then through the fleet's own read over a fake tmux
server (each failure as tmux reports it), then what asq and ``board -w`` show and ring.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot

from aisquare.cli.ui.board import BoardPanel
from aisquare.cli.ui.sidebar import CardChips, bells_of
from aisquare.core import tmux as tmux_core
from aisquare.models import FleetAgent, FleetAgentStatus, ProjectInfo, TeamEvent, TeamSession
from aisquare.services import fleet as fleet_service
from aisquare.services import needs
from aisquare.services import team as team_service
from tests.test_board_needs_you import (  # noqa: F401 - the fixture, by name
    MANAGER,
    Standalone,
    _session,
    board,
    lane_rows,
)
from tests.test_board_needs_you import _row as _board_row
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    _coder,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)
from tests.test_the_bell_says_what_needs_you import _alpha_board, _alphas_board, _lane
from tests.test_ui_shell import Script, card_for, drive, fleet_app, refreshed, seed, settle, shown
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script
from tests.test_ui_shell import status as _scripted
from tests.ui_workers import settle_page

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

NOW = datetime.now(UTC).replace(microsecond=0)
PROJECT = ProjectInfo(id="prj_fails", root=Path("/tmp/fails-project"))
OTHER = "prj_other"


def _row(
    label: str,
    state: str,
    *,
    role: str | None = None,
    minute: int = 0,
    exit_status: int | None = None,
    ended_by: str | None = None,
    paused: bool = False,
    held: bool = False,
    unheard: bool = False,
    detail: str | None = None,
    session: TeamSession | None = None,
    project_id: str = PROJECT.id,
) -> FleetAgentStatus:
    """``label``'s fleet row as the fleet DERIVED it: ``state``, created ``minute`` minutes
    into the last hour (a newer row of a label is a restart's or a respawn's), ended a minute
    later when it has an exit status, an ``ended_by`` or a pause."""
    created = NOW - timedelta(minutes=60 - minute)
    ended = exit_status is not None or ended_by is not None or paused
    agent = FleetAgent(
        id=f"agt_{project_id}_{label}_{minute}",
        project_id=project_id,
        label=label,
        role=role or ("manager" if label.startswith("manager") else "coder"),
        pane_id=f"%{label}",
        session_id=session.id if session is not None else None,
        cwd=PROJECT.root,
        created_at=created,
        ended_at=created + timedelta(minutes=1) if ended else None,
        exit_status=exit_status,
        ended_by=ended_by,
        paused_at=created + timedelta(minutes=1) if paused else None,
    )
    return FleetAgentStatus(
        agent=agent, state=state, detail=detail, session=session, held=held, unheard=unheard
    )


def _said(rows: list[FleetAgentStatus]) -> list[tuple[str, str]]:
    return [(need.kind, need.subject) for need in needs.agent_needs(rows, now=NOW)]


def _rings_once(before: list[FleetAgentStatus], after: list[FleetAgentStatus]) -> None:
    """``after`` rings the bell over ``before``, and not again over itself: one bell per flip."""
    first, then = needs.frame(before, now=NOW), needs.frame(after, now=NOW)
    assert needs.rings(first, then), (first, then)
    assert not needs.rings(then, needs.frame(after, now=NOW)), "it stays: no second bell"


MANAGER_ROW = _row("manager", "working")


# --- the rule ---------------------------------------------------------------------------


def test_a_lost_pane_is_one_need_and_rings_once() -> None:
    """RA4: a live row whose pane is gone (the fleet derives ``lost``, "pane gone"), or held as
    another server's (out of reach), is one ``lost`` need, and the bell rings for it once."""
    working = [MANAGER_ROW, _row("coder-1", "working"), _row("coder-2", "working")]
    lost = [
        MANAGER_ROW,
        _row("coder-1", "lost", detail="pane gone"),
        _row("coder-2", "unknown", held=True),
    ]

    assert _said(working) == []
    assert _said(lost) == [(needs.LOST, "coder-1"), (needs.LOST, "coder-2")]
    assert bells_of(lost) == 2, "the sidebar's 🔔 counts the model's needs"
    _rings_once(working, lost)


def test_a_non_zero_exit_is_one_need_and_rings_once() -> None:
    """RA4: an agent whose process exited with a failing status, its window still standing
    (the 💤 row), nobody having asked it to stop: ``crashed``, once. A row ended before
    ``ended_by`` existed is read by its exit status alone."""
    working = [MANAGER_ROW, _row("coder-1", "working"), _row("coder-2", "working")]
    crashed = [
        MANAGER_ROW,
        _row("coder-1", "exited", exit_status=1, ended_by="died"),
        _row("coder-2", "exited", exit_status=137),
    ]

    assert _said(crashed) == [(needs.CRASHED, "coder-1"), (needs.CRASHED, "coder-2")]
    _rings_once(working, crashed)


@pytest.mark.parametrize(
    "down",
    [
        _row("manager", "exited", exit_status=1, ended_by="died"),
        _row("manager", "lost", detail="pane gone"),
        _row("manager", "unknown", held=True),
    ],
    ids=["crashed", "lost", "held"],
)
def test_a_manager_down_with_none_to_replace_it_is_one_row_for_the_project(
    down: FleetAgentStatus,
) -> None:
    """RA5: the manager crashed or lost, with no manager running, paused or at its limit to
    take the seat and no hand-over moving it: ONE need for the project, ``manager_down``, in
    place of the manager's own ``crashed`` or ``lost`` (never both), keyed by the project in
    the bell's frame, and the bell rings for it once."""
    coder = _row("coder-1", "working")
    up = [MANAGER_ROW, coder]

    found = needs.agent_needs([down, coder], now=NOW)
    seen = needs.frame([down, coder], now=NOW)

    assert [(n.kind, n.subject, n.agent_id) for n in found] == [
        (needs.MANAGER_DOWN, "manager", down.agent.id)
    ]
    assert seen == {
        down.agent.id: None,
        coder.agent.id: None,
        needs.PROJECT_KEY + PROJECT.id: needs.MANAGER_DOWN,
    }
    assert bells_of([down, coder]) == 1
    _rings_once(up, [down, coder])


@pytest.mark.parametrize("variant", ["no server", "wedged"])
def test_tmux_not_answering_is_one_row_for_the_project(variant: str) -> None:
    """RA5: no tmux server of any of a project's live rows could be asked on this read
    (``unheard``; the fleet's read of tmux failed): ONE ``fleet_down`` need for the project,
    said on the read it happens (a row whose board is fresh still reads its board's state),
    and the bell rings for it once. Another project, heard, raises none; a project with one
    row heard is not silent, and a row ended before it stays out of the count."""
    detail = "tmux unavailable" if variant == "no server" else "tmux did not answer"
    heard = [MANAGER_ROW, _row("coder-1", "working"), _row("coder-2", "exited", exit_status=0)]
    other = _row("manager", "working", project_id=OTHER)
    silent = [
        _row("manager", "working", unheard=True),  # its board is fresh: it says working
        _row("coder-1", "unknown", unheard=True, detail=detail),
        heard[2],
        other,
    ]
    half = [silent[0], _row("coder-1", "working"), other]

    found = needs.agent_needs(silent, now=NOW)
    seen = needs.frame(silent, now=NOW)

    assert [(n.kind, n.subject, n.agent_id) for n in found] == [
        (needs.FLEET_DOWN, needs.FLEET_SUBJECT, None)
    ]
    assert seen[needs.PROJECT_KEY + PROJECT.id] == needs.FLEET_DOWN
    assert seen[needs.PROJECT_KEY + OTHER] is None
    assert _said(half) == [], "one live row heard: tmux answers for the project"
    _rings_once([*heard, other], silent)


ON_PURPOSE: dict[str, list[FleetAgentStatus]] = {
    "stopped, any status": [_row("coder-1", "exited", exit_status=1, ended_by="stopped")],
    "a worker that finished": [_row("coder-1", "exited", exit_status=0, ended_by="died")],
    "paused": [_row("coder-1", "paused", exit_status=0, ended_by="stopped", paused=True)],
    "a manager's own exit": [_row("manager", "exited", exit_status=0, ended_by="died")],
    "a manager stopped": [_row("manager", "exited", exit_status=143, ended_by="stopped")],
    "a manager paused": [_row("manager", "paused", exit_status=0, ended_by="stopped", paused=True)],
    "a manager on standby": [_row("manager", "waiting")],
    "a manager at its limit": [_row("manager", "limited")],
    "a crash a restart took on": [
        _row("coder-1", "exited", exit_status=1, ended_by="died"),
        _row("coder-1", "working", minute=10),
    ],
    "a manager crash a new manager took on": [
        _row("manager", "exited", exit_status=1, ended_by="died"),
        _row("manager", "working", minute=10),
    ],
    "a manager lost while another holds the seat": [
        _row("manager", "lost", detail="pane gone"),
        _row("manager-2", "paused", exit_status=0, ended_by="stopped", paused=True),
    ],
}
"""What the person or rlx did on purpose, and what waits: never a need."""


@pytest.mark.parametrize("why", list(ON_PURPOSE))
def test_what_the_person_or_rlx_did_on_purpose_is_no_need(why: str) -> None:
    """Never a need (the relax principle): what the person or rlx did on purpose, and what
    waits. Each beside a working coder, so a manager's case is read for its project."""
    rows = [*ON_PURPOSE[why], _row("coder-9", "working")]
    assert _said(rows) == [], why
    assert needs.frame(rows, now=NOW)[needs.PROJECT_KEY + PROJECT.id] is None, why
    assert bells_of(rows) == 0, why


def test_a_row_a_hand_over_is_moving_is_no_need() -> None:
    """A switch or a restart marks the session (``team.HANDOVER_STATE``) before its ``/exit``,
    and the old row may read dead or gone for the seconds the move takes: rlx at work, not
    rlx failing (``fleet._handed_over``). A manager being replaced is no ``manager_down``.
    Past the hand-over's grace the mark is no cover: a row still gone then is lost."""
    moving = TeamSession(
        id="ses_manager", project_id=PROJECT.id, role="manager", label="manager",
        state=team_service.HANDOVER_STATE, started_at=NOW - timedelta(hours=1),
        last_seen_at=NOW - timedelta(minutes=1),
    )  # fmt: skip
    rows = [
        _row("manager", "lost", detail="pane gone", session=moving),
        _row("coder-1", "exited", exit_status=1, ended_by="died", session=moving),
    ]
    late = NOW + fleet_service.HANDOVER_GRACE

    assert _said(rows) == []
    assert [n.kind for n in needs.agent_needs(rows, now=late)] == [
        needs.MANAGER_DOWN,
        needs.CRASHED,
    ], "the grace is over: nothing is moving them"


def test_a_recovered_state_clears_its_row_and_rings_nothing() -> None:
    """A pane back, a manager replaced, tmux answering again: the need goes, and the bell,
    which rings for a need arriving, says nothing of one going."""
    lost = [MANAGER_ROW, _row("coder-1", "lost", detail="pane gone")]
    back = [MANAGER_ROW, _row("coder-1", "working")]
    down = [_row("manager", "exited", exit_status=1, ended_by="died"), _row("coder-1", "working")]
    replaced = [*down, _row("manager", "working", minute=10)]
    silent = [_row("manager", "working", unheard=True), _row("coder-1", "unknown", unheard=True)]
    answering = [MANAGER_ROW, _row("coder-1", "working")]

    for failed, recovered in ((lost, back), (down, replaced), (silent, answering)):
        assert _said(failed) != [] and _said(recovered) == [], (failed, recovered)
        before, after = needs.frame(failed, now=NOW), needs.frame(recovered, now=NOW)
        assert not needs.rings(before, after), after


def test_a_question_to_a_manager_on_standby_is_the_manager_s() -> None:
    """RA10's false stale: a manager on standby (its fleet row waiting) or at its limit fires
    no hook for longer than 30 minutes, and the queue read it as absent, so a coder's question
    to it fell to the person. It is the manager's: a manager truly down is ``manager_down``'s,
    one row for the project, never a row per question."""
    stale = TeamSession(
        id="ses_manager", project_id=PROJECT.id, role="manager", label="manager",
        state="waiting", started_at=NOW - timedelta(hours=3),
        last_seen_at=NOW - timedelta(hours=2),
    )  # fmt: skip
    coder = TeamSession(
        id="ses_coder", project_id=PROJECT.id, role="coder", label="coder-1",
        started_at=NOW - timedelta(hours=1), last_seen_at=NOW - timedelta(minutes=5),
    )  # fmt: skip
    asked = TeamEvent(
        seq=1, id="evt_1", project_id=PROJECT.id, session_id=coder.id, kind="question",
        text="which branch?", to_role="manager", created_at=NOW - timedelta(minutes=5),
    )  # fmt: skip
    seen = needs.BoardSeen(PROJECT, [stale, coder], [], [asked], 1)
    to_the_person = asked.model_copy(update={"to_role": None})

    for state in ("waiting", "limited"):
        rows = [_row("manager", state, session=stale), _row("coder-1", "working", session=coder)]
        assert needs.project_needs(rows, seen, now=NOW) == [], state
    asking = needs.BoardSeen(PROJECT, [stale, coder], [], [to_the_person], 1)
    assert [n.kind for n in needs.project_needs([], asking, now=NOW)] == [needs.QUESTION]


def test_the_rule_asks_no_tmux_and_no_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """The board tick's cost: the rule reads the rows the fleet already derived for the
    sidebar, and asks tmux and the store nothing of its own, whatever the rows hold."""

    def refused(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the needs model asked for a read")

    monkeypatch.setattr(fleet_service, "server", refused)
    monkeypatch.setattr(fleet_service, "store_session", refused)
    monkeypatch.setattr(team_service, "store_session", refused)
    monkeypatch.setattr(tmux_core, "_tmux", refused)
    rows = [
        _row("manager", "exited", exit_status=1, ended_by="died"),
        _row("coder-1", "lost", detail="pane gone"),
        _row("coder-2", "exited", exit_status=2),
        _row("coder-3", "unknown", held=True),
        _row("manager", "working", unheard=True, project_id=OTHER),
    ]

    assert [n.kind for n in needs.project_needs(rows, now=NOW)] == [
        needs.FLEET_DOWN,
        needs.MANAGER_DOWN,
        needs.LOST,
        needs.LOST,
        needs.CRASHED,
    ]
    assert needs.frame(rows, now=NOW)[needs.PROJECT_KEY + OTHER] == needs.FLEET_DOWN


# --- through the fleet's own read (a fake tmux server) ----------------------------------


def _needs_of(listed_project: ProjectInfo) -> list[tuple[str, str]]:
    listed = fleet_service.list_agents(listed_project)
    return [(need.kind, need.subject) for need in needs.project_needs(listed)]


def test_the_fleet_s_read_says_a_lost_pane_and_a_crash_and_not_a_finished_worker(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """Each failure as tmux reports it: a window killed from under its agent (its pane gone),
    a process that died with status 1 (``remain-on-exit`` keeps its window: 💤), and one that
    finished with 0. The first two need the person; the last does not, nor does an agent
    ``fleet stop`` ended."""
    fleet_service.spawn(project, "manager")
    lost, crashed, finished, stopped = (_coder(project) for _ in range(4))
    assert _needs_of(project) == []

    tmux.vanish(lost.pane_id)
    tmux.die(crashed.pane_id, 1)
    tmux.die(finished.pane_id, 0)
    fleet_service.stop(project, stopped.label)

    assert _needs_of(project) == [(needs.LOST, lost.label), (needs.CRASHED, crashed.label)]
    assert _needs_of(project) == [(needs.LOST, lost.label), (needs.CRASHED, crashed.label)], (
        "the next read says the same: the crash's row was ended on the first, kept for its window"
    )


def test_the_fleet_s_read_says_a_manager_down_until_a_new_manager_runs(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    """RA5: the manager's process dies with status 1: one ``manager_down`` for the project,
    not a ``crashed`` row as well; a new manager spawned in its place clears it, its old 💤
    window still standing."""
    manager = fleet_service.spawn(project, "manager").agent
    _coder(project)
    tmux.die(manager.pane_id, 1)

    assert _needs_of(project) == [(needs.MANAGER_DOWN, manager.label)]
    fleet_service.spawn(project, "manager")
    assert _needs_of(project) == []


@pytest.mark.parametrize("variant", ["no server", "wedged", "not runnable"])
def test_the_fleet_s_read_says_tmux_silent_while_no_server_answers(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    variant: str,
) -> None:
    """RA5: the fleet's read of tmux fails: no server at its socket (``tmux kill-server``'s
    shape), one that never answers (a timeout), or a tmux that cannot run (its interpreter
    gone). Every live row is unheard: one ``fleet_down`` for the project, on the read it
    happens. The listing never raises for it (a read that raises is the host's quiet notice,
    the bell core's rule). Answering again clears it."""
    fleet_service.spawn(project, "manager")
    _coder(project)
    if variant == "no server":
        tmux.running = False
    elif variant == "wedged":
        tmux.answers_raises = "timed out after 30 s (fake)"
    else:
        tmux.exec_unavailable = True

    listed = fleet_service.list_agents(project)
    assert listed and all(status.unheard for status in listed), listed
    assert _needs_of(project) == [(needs.FLEET_DOWN, needs.FLEET_SUBJECT)]

    tmux.running, tmux.answers_raises, tmux.exec_unavailable = True, None, False
    assert not any(status.unheard for status in fleet_service.list_agents(project))
    assert _needs_of(project) == []


# --- what asq shows and rings -------------------------------------------------------------


def _alpha(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: Script) -> None:
    """Alpha and beta in the sidebar, alpha's board read with nobody asking anything, and
    alpha's manager and two coders working."""
    seed(tmp_path, ("prj_alpha", "alpha", None), ("prj_beta", "beta", None))
    _alpha_board(monkeypatch, [], [], [])
    script["prj_alpha"] = _alpha_rows()
    script["prj_beta"] = [_scripted("prj_beta", "manager", "manager", "working")]


def _alpha_rows(**states: str) -> list[FleetAgentStatus]:
    """Alpha's manager, ``coder-1`` and ``coder-2``, each ``working`` unless ``states`` says."""
    return [
        _scripted(
            "prj_alpha", label, role, states.get(label.replace("-", "_"), "working"), minute=n
        )
        for n, (label, role) in enumerate(
            (("manager", "manager"), ("coder-1", "coder"), ("coder-2", "coder"))
        )
    ]


def _crashed(row: FleetAgentStatus, code: int = 1) -> FleetAgentStatus:
    """``row`` as the fleet reads it once its process died with ``code``: ended, by a death
    nobody asked for, its window kept (💤)."""
    ended = row.agent.model_copy(
        update={
            "ended_at": row.agent.created_at + timedelta(minutes=1),
            "exit_status": code,
            "ended_by": "died",
        }
    )
    return row.model_copy(update={"agent": ended, "state": "exited", "detail": f"exit {code}"})


async def _flip(app: Any, panel: BoardPanel) -> None:
    """The next frame: the sidebar's read, then the board's tick."""
    await refreshed(app)
    panel.refresh_data()
    await settle(app)


def test_a_lost_and_a_crashed_agent_ring_once_and_their_rows_select_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: Script
) -> None:
    """RA4 in asq: ``coder-1``'s pane goes and ``coder-2`` crashes on the same frame. The lane
    has a row each, in the model's order, with what failed; the card's 🔔 counts both; the
    sidebar rings once for the frame (the board in asq leaves the bell to it, RA14). ``2``
    selects ``coder-2``'s ended row, where its 💤 window and Restart are."""
    _alpha(tmp_path, monkeypatch, script)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        bells: list[str] = []
        app.bell = lambda: bells.append("rung")  # type: ignore[method-assign]
        panel = await _alphas_board(pilot)
        seen: dict[str, Any] = {"before": _lane(panel)}
        rows = _alpha_rows(coder_1="lost")
        rows[1] = rows[1].model_copy(update={"detail": "pane gone"})
        rows[2] = _crashed(rows[2])
        script["prj_alpha"] = rows
        await _flip(app, panel)
        seen["lane"] = _lane(panel)
        seen["chips"] = shown(card_for(app, "prj_alpha").query_one(CardChips))
        seen["rung"] = list(bells)
        await _flip(app, panel)
        seen["still"] = list(bells)
        await pilot.press("2")
        await settle(app)
        seen["opened"] = app.content.current
        return seen

    seen = drive(go)
    assert seen["before"] == [], seen["before"]
    assert seen["lane"] == [
        "1  ✗ coder-1 is lost: pane gone   selects it",
        "2  💤 coder-2 exited unexpectedly (exit 1)   selects it",
    ], seen["lane"]
    assert "🔔2" in seen["chips"], seen["chips"]
    assert seen["rung"] == ["rung"] and seen["still"] == ["rung"], "one bell for the one flip"
    assert seen["opened"] == "agent-agt_alpha_coder-2"


def test_a_manager_down_is_one_row_and_a_new_manager_clears_it_without_a_bell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: Script
) -> None:
    """RA5 in asq: the manager crashes with no manager to replace it: one row for the
    project, not a crash row as well; ``1`` selects the manager's ended row. A new manager
    spawned in its place clears the row and the 🔔, ringing nothing."""
    _alpha(tmp_path, monkeypatch, script)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        bells: list[str] = []
        app.bell = lambda: bells.append("rung")  # type: ignore[method-assign]
        panel = await _alphas_board(pilot)
        rows = _alpha_rows()
        rows[0] = _crashed(rows[0])
        script["prj_alpha"] = rows
        await _flip(app, panel)
        seen: dict[str, Any] = {
            "lane": _lane(panel),
            "chips": shown(card_for(app, "prj_alpha").query_one(CardChips)),
            "rung": list(bells),
        }
        await pilot.press("1")
        await settle(app)
        seen["opened"] = app.content.current
        fresh = _scripted("prj_alpha", "manager", "manager", "working", minute=10)
        fresh = fresh.model_copy(
            update={"agent": fresh.agent.model_copy(update={"id": "agt_alpha_manager_2"})}
        )
        script["prj_alpha"] = [*rows, fresh]
        await _flip(app, panel)
        seen["replaced"] = _lane(panel)
        seen["replaced chips"] = shown(card_for(app, "prj_alpha").query_one(CardChips))
        seen["after"] = list(bells)
        return seen

    seen = drive(go)
    assert seen["lane"] == [
        "1  ✗ the manager exited unexpectedly (exit 1), and no manager has replaced it   selects it"
    ], seen["lane"]
    assert "🔔1" in seen["chips"], seen["chips"]
    assert seen["rung"] == ["rung"]
    assert seen["opened"] == "agent-agt_alpha_manager"
    assert seen["replaced"] == [] and "🔔" not in seen["replaced chips"], seen["replaced"]
    assert seen["after"] == ["rung"], "a need going rings nothing"


def test_tmux_silent_is_one_row_that_shows_why_and_selects_nobody(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: Script
) -> None:
    """RA5 in asq: no tmux server answers for alpha's live rows. One row for the project, the
    bell once; ``1`` shows why (no agent can be seen to select) and leaves the view where it
    is. tmux answering again clears it, ringing nothing."""
    _alpha(tmp_path, monkeypatch, script)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        bells: list[str] = []
        app.bell = lambda: bells.append("rung")  # type: ignore[method-assign]
        panel = await _alphas_board(pilot)
        where = app.content.current
        script["prj_alpha"] = [
            row.model_copy(update={"unheard": True, "state": "unknown"}) for row in _alpha_rows()
        ]
        await _flip(app, panel)
        seen: dict[str, Any] = {
            "lane": _lane(panel),
            "chips": shown(card_for(app, "prj_alpha").query_one(CardChips)),
            "rung": list(bells),
        }
        await pilot.press("1")
        await settle(app)
        seen["detail"] = panel.detail_text
        seen["stayed"] = app.content.current == where
        script["prj_alpha"] = _alpha_rows()
        await _flip(app, panel)
        seen["back"] = _lane(panel)
        seen["after"] = list(bells)
        return seen

    seen = drive(go)
    assert seen["lane"] == [
        "1  ✗ tmux is not answering: rlx can't see this project's agents   shows why"
    ], seen["lane"]
    assert "🔔1" in seen["chips"], seen["chips"]
    assert seen["rung"] == ["rung"]
    assert seen["detail"].startswith("✗ tmux is not answering"), seen["detail"]
    assert seen["stayed"], "no agent to select"
    assert seen["back"] == [] and seen["after"] == ["rung"], seen


@pytest.mark.parametrize("state", ["waiting", "limited"])
def test_a_question_to_a_manager_on_standby_takes_no_lane_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: Script, state: str
) -> None:
    """RA10 in asq: the manager on standby (or at its limit) last fired a hook two hours ago;
    ``coder-1`` asked it a question. Nothing needs the person: the question is the
    manager's, and the manager is not down (its fleet row says it runs)."""
    seed(tmp_path, ("prj_alpha", "alpha", None), ("prj_beta", "beta", None))
    quiet = {"started_at": NOW - timedelta(hours=3), "last_seen_at": NOW - timedelta(hours=2)}
    manager = TeamSession(
        id="ses_manager", project_id="prj_alpha", role="manager", label="manager",
        state=state, **quiet,
    )  # fmt: skip
    coder = TeamSession(
        id="ses_coder", project_id="prj_alpha", role="coder", label="coder-1",
        started_at=NOW - timedelta(hours=1), last_seen_at=NOW - timedelta(minutes=5),
    )  # fmt: skip
    asked = TeamEvent(
        seq=1, id="evt_alpha1", project_id="prj_alpha", session_id=coder.id, kind="question",
        text="which branch?", to_role="manager", created_at=NOW - timedelta(minutes=5),
    )  # fmt: skip
    _alpha_board(monkeypatch, [manager, coder], [], [asked])
    script["prj_alpha"] = _alpha_rows(manager=state)[:2]

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        return {
            "lane": _lane(panel),
            "chips": shown(card_for(app, "prj_alpha").query_one(CardChips)),
        }

    seen = drive(go)
    assert seen["lane"] == [], seen["lane"]
    assert "🔔" not in seen["chips"], seen["chips"]


# --- board -w: the same rows, and its own bell ------------------------------------------

CODER_2 = _session("ses_coder_2", "coder", "coder-2")


def test_board_w_rings_once_for_a_crash_and_its_pick_shows_it(
    board: dict[str, Any],  # noqa: F811
) -> None:
    """``board -w`` reads its own fleet rows and rings its own bell (no sidebar there): a
    crash rings once and has its row, and ``1`` shows what failed (it has no left pane to
    select the agent in). A second read of the same rows rings nothing more."""
    working = [_board_row(MANAGER, "working"), _board_row(CODER_2, "working")]
    board["sessions"] = [MANAGER, CODER_2]
    board["agents"] = working

    async def run() -> dict[str, Any]:
        app = Standalone()
        bells: list[int] = []
        app.bell = lambda: bells.append(1)
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            board["agents"] = [working[0], _crashed(working[1], 2)]
            for _ in range(2):
                panel.refresh_data()
                await settle_page(app)
            seen: dict[str, Any] = {"lane": lane_rows(panel)[1:], "bells": len(bells)}
            panel.query_one("#tasks").focus()
            await pilot.press("1")
            await settle_page(app)
            seen["detail"] = panel.detail_text
            seen["wanted"] = list(app.wanted)
            return seen

    seen = asyncio.run(run())
    assert seen["lane"] == ["1  💤 coder-2 exited unexpectedly (exit 2)   shows it"], seen["lane"]
    assert seen["bells"] == 1, "one bell for the one flip, over two reads"
    assert seen["detail"].splitlines()[0] == "💤 coder-2 exited unexpectedly (exit 2)"
    assert seen["wanted"] == [], "board -w has no left pane to select it in"


def test_board_w_says_tmux_silent_once_and_clears_it_without_a_bell(
    board: dict[str, Any],  # noqa: F811
) -> None:
    """``board -w``'s fleet read finds no tmux server answering (the read itself succeeds,
    every live row unheard): one row, one bell; answering again clears it, ringing nothing.
    A read that RAISES stays the quiet notice it was (``test_board_needs_you``)."""
    working = [_board_row(MANAGER, "working"), _board_row(CODER_2, "working")]
    board["sessions"] = [MANAGER, CODER_2]
    board["agents"] = working

    async def run() -> dict[str, Any]:
        app = Standalone()
        bells: list[int] = []
        app.bell = lambda: bells.append(1)
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            board["agents"] = [row.model_copy(update={"unheard": True}) for row in working]
            panel.refresh_data()
            await settle_page(app)
            seen: dict[str, Any] = {"silent": lane_rows(panel)[1:], "rung": len(bells)}
            board["agents"] = working
            panel.refresh_data()
            await settle_page(app)
            seen["back"] = lane_rows(panel)[1:]
            seen["after"] = len(bells)
            return seen

    seen = asyncio.run(run())
    assert seen["silent"] == [
        "1  ✗ tmux is not answering: rlx can't see this project's agents   shows why"
    ], seen["silent"]
    assert seen["rung"] == 1
    assert seen["back"] == [] and seen["after"] == 1, seen
