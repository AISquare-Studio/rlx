"""A fleet that failed needs the person (RA4, RA5): one rule, the needs model's, says so.

0.10.3's bell core made the needs model (``services.needs``) the one rule the board's lane, its
bell and the sidebar's needs-you mark read. Until now it knew a pane waiting on a prompt and a
failed hand-over: an agent whose pane was gone, one that crashed, a project whose manager died
with none to replace it, and a tmux that answered nobody, needed the person and nothing said so.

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
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from rich.cells import cell_len
from textual.pilot import Pilot

from aisquare.cli.ui import app as app_mod
from aisquare.cli.ui import icons
from aisquare.cli.ui.board import NEEDS_YOU, BoardPanel
from aisquare.cli.ui.board_parts import LABEL_MIN, LaneRow
from aisquare.cli.ui.sidebar import (
    GROUP_NEEDS_YOU_TIP,
    GROUP_TIP,
    NEEDS_YOU_TIP,
    CardChips,
    GroupHeader,
    bells_of,
    group_header_text,
)
from aisquare.core.config import SILENCE_ALL, SILENCE_CRITICAL, Silence
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, FleetAgentStatus, ProjectInfo, TeamEvent, TeamSession
from aisquare.services import autostop, needs
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.project_groups import arrange, create_group
from tests import windows_timers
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
    _events,
    _recorded_nudges,
    _spawned,
    _task,
    _task_now,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)
from tests.test_the_bell_says_what_needs_you import (  # noqa: F401 - the fixture, by name
    FAILED_ROW,
    _alpha_board,
    _alphas_board,
    _board_w,
    _lane,
    limited_fleet,
)
from tests.test_ui_shell import (
    Script,
    card_for,
    composited_text,
    drive,
    fleet_app,
    refreshed,
    seed,
    settle,
    shown,
)
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script
from tests.test_ui_shell import status as _scripted
from tests.test_ui_tick_budget import (
    AGENTS_EACH,
    fleet,  # noqa: F401 - the fixture, by name
)
from tests.test_ui_tick_budget import Panes as TickPanes
from tests.ui_workers import settle_page

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

PROJECT = ProjectInfo(id="prj_fails", root=Path("/tmp/fails-project"))
OTHER = "prj_other"


@pytest.fixture
def now() -> datetime:
    """This test's time, read as it starts, never this file's import (#761, #7523 NIT 6): a
    suite can reach a test long after it collected the file, and the hand-over's grace and the
    board's windows read the real clock."""
    return datetime.now(UTC).replace(microsecond=0)


@pytest.fixture
def a_fleet_tmux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """This host runs the fleet's tmux, as Linux, macOS and WSL2 do, so tmux's own answer alone
    says whether a row no server could be asked about is silent. A process with no uid (CI's
    windows-py3.12: Windows outside WSL) runs none by the fleet's own rule
    (``fleet._runs_the_fleet_s_tmux``: its fleet runs in WSL2), and every row there read the
    board's word, so these tests failed on that runner (integration-3, run 47238193926). There,
    a test of tmux falling silent stands for its fleet's WSL2 side, a host with a uid. With a
    uid the real rule runs. Windows' own answer is :func:`on_windows`'s tests and
    ``test_a_host_that_runs_no_tmux_of_the_fleet_s_says_no_tmux_need``."""
    if getattr(os, "getuid", None) is None:
        monkeypatch.setattr(fleet_service, "_runs_the_fleet_s_tmux", lambda srv: srv.available())


def test_this_file_keeps_no_time_of_its_own_import() -> None:
    """Every case takes its time from :func:`now`: a time held from the import goes stale as a
    long suite runs."""
    held = [
        name for name, value in vars(sys.modules[__name__]).items() if isinstance(value, datetime)
    ]
    assert held == []


def _row(
    now: datetime,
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
    created = now - timedelta(minutes=60 - minute)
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


def _said(rows: list[FleetAgentStatus], now: datetime) -> list[tuple[str, str]]:
    return [(need.kind, need.subject) for need in needs.agent_needs(rows, now=now)]


def _rings_once(
    before: list[FleetAgentStatus], after: list[FleetAgentStatus], now: datetime
) -> None:
    """``after`` rings the bell over ``before``, and not again over itself: one bell per flip."""
    first, then = needs.frame(before, now=now), needs.frame(after, now=now)
    assert needs.rings(first, then), (first, then)
    assert not needs.rings(then, needs.frame(after, now=now)), "it stays: no second bell"


# --- the rule ---------------------------------------------------------------------------


def test_a_lost_pane_is_one_need_and_rings_once(now: datetime) -> None:
    """RA4: a live row whose pane is gone (the fleet derives ``lost``, "pane gone"), or held as
    another server's (out of reach), is one ``lost`` need, and the bell rings for it once."""
    working = [
        _row(now, "manager", "working"),
        _row(now, "coder-1", "working"),
        _row(now, "coder-2", "working"),
    ]
    lost = [
        _row(now, "manager", "working"),
        _row(now, "coder-1", "lost", detail="pane gone"),
        _row(now, "coder-2", "unknown", held=True),
    ]

    assert _said(working, now) == []
    assert _said(lost, now) == [(needs.LOST, "coder-1"), (needs.LOST, "coder-2")]
    assert bells_of(lost) == 2, "the sidebar's needs-you mark reads the model's needs"
    _rings_once(working, lost, now)


def test_a_non_zero_exit_is_one_need_and_rings_once(now: datetime) -> None:
    """RA4: an agent whose process exited with a failing status, its window still standing
    (the 💤 row), nobody having asked it to stop: ``crashed``, once. A row ended before
    ``ended_by`` existed is read by its exit status alone."""
    working = [
        _row(now, "manager", "working"),
        _row(now, "coder-1", "working"),
        _row(now, "coder-2", "working"),
    ]
    crashed = [
        _row(now, "manager", "working"),
        _row(now, "coder-1", "exited", exit_status=1, ended_by="died"),
        _row(now, "coder-2", "exited", exit_status=137),
    ]

    assert _said(crashed, now) == [(needs.CRASHED, "coder-1"), (needs.CRASHED, "coder-2")]
    _rings_once(working, crashed, now)


@pytest.mark.parametrize("how", ["crashed", "lost", "held"])
def test_a_manager_down_with_none_to_replace_it_is_one_row_for_the_project(
    how: str, now: datetime
) -> None:
    """RA5: the manager crashed or lost, with no manager running, paused or at its limit to
    take the seat and no hand-over moving it: ONE need for the project, ``manager_down``, in
    place of the manager's own ``crashed`` or ``lost`` (never both), keyed by the project in
    the bell's frame, and the bell rings for it once."""
    down = {
        "crashed": _row(now, "manager", "exited", exit_status=1, ended_by="died"),
        "lost": _row(now, "manager", "lost", detail="pane gone"),
        "held": _row(now, "manager", "unknown", held=True),
    }[how]
    coder = _row(now, "coder-1", "working")
    up = [_row(now, "manager", "working"), coder]

    found = needs.agent_needs([down, coder], now=now)
    seen = needs.frame([down, coder], now=now)

    assert [(n.kind, n.subject, n.agent_id) for n in found] == [
        (needs.MANAGER_DOWN, "manager", down.agent.id)
    ]
    assert seen == {
        down.agent.id: None,
        coder.agent.id: None,
        needs.PROJECT_KEY + PROJECT.id: needs.MANAGER_DOWN,
    }
    assert bells_of([down, coder]) == 1
    _rings_once(up, [down, coder], now)


@pytest.mark.parametrize("variant", ["no server", "wedged"])
def test_tmux_not_answering_is_one_row_for_the_project(variant: str, now: datetime) -> None:
    """RA5: no tmux server of any of a project's live rows could be asked on this read
    (``unheard``; the fleet's read of tmux failed): ONE ``fleet_down`` need for the project,
    said on the read it happens (a row whose board is fresh still reads its board's state),
    and the bell rings for it once. Another project, heard, raises none; a project with one
    row heard is not silent, and a row ended before it stays out of the count."""
    detail = "tmux unavailable" if variant == "no server" else "tmux did not answer"
    heard = [
        _row(now, "manager", "working"),
        _row(now, "coder-1", "working"),
        _row(now, "coder-2", "exited", exit_status=0),
    ]
    other = _row(now, "manager", "working", project_id=OTHER)
    silent = [
        _row(now, "manager", "working", unheard=True),  # its board is fresh: it says working
        _row(now, "coder-1", "unknown", unheard=True, detail=detail),
        heard[2],
        other,
    ]
    half = [silent[0], _row(now, "coder-1", "working"), other]

    found = needs.agent_needs(silent, now=now)
    seen = needs.frame(silent, now=now)

    assert [(n.kind, n.subject, n.agent_id) for n in found] == [
        (needs.FLEET_DOWN, needs.FLEET_SUBJECT, None)
    ]
    assert seen[needs.PROJECT_KEY + PROJECT.id] == needs.FLEET_DOWN
    assert seen[needs.PROJECT_KEY + OTHER] is None
    assert _said(half, now) == [], "one live row heard: tmux answers for the project"
    _rings_once([*heard, other], silent, now)


def _on_purpose(now: datetime) -> dict[str, list[FleetAgentStatus]]:
    """What the person or rlx did on purpose, and what waits: never a need."""
    return {
        "stopped, any status": [_row(now, "coder-1", "exited", exit_status=1, ended_by="stopped")],
        "a worker that finished": [_row(now, "coder-1", "exited", exit_status=0, ended_by="died")],
        "paused": [_row(now, "coder-1", "paused", exit_status=0, ended_by="stopped", paused=True)],
        "a manager's own exit": [_row(now, "manager", "exited", exit_status=0, ended_by="died")],
        "a manager stopped": [_row(now, "manager", "exited", exit_status=143, ended_by="stopped")],
        "a manager paused": [
            _row(now, "manager", "paused", exit_status=0, ended_by="stopped", paused=True)
        ],
        "a manager on standby": [_row(now, "manager", "waiting")],
        "a manager at its limit": [_row(now, "manager", "limited")],
        "a crash a restart took on": [
            _row(now, "coder-1", "exited", exit_status=1, ended_by="died"),
            _row(now, "coder-1", "working", minute=10),
        ],
        "a manager crash a new manager took on": [
            _row(now, "manager", "exited", exit_status=1, ended_by="died"),
            _row(now, "manager", "working", minute=10),
        ],
        "a manager lost while another holds the seat": [
            _row(now, "manager", "lost", detail="pane gone"),
            _row(now, "manager-2", "paused", exit_status=0, ended_by="stopped", paused=True),
        ],
    }


ON_PURPOSE = list(_on_purpose(datetime(2026, 1, 1, tzinfo=UTC)))
"""The cases' names, for their ids: each test builds its rows at its own time."""


@pytest.mark.parametrize("why", list(ON_PURPOSE))
def test_what_the_person_or_rlx_did_on_purpose_is_no_need(why: str, now: datetime) -> None:
    """Never a need (the relax principle): what the person or rlx did on purpose, and what
    waits. Each beside a working coder, so a manager's case is read for its project."""
    rows = [*_on_purpose(now)[why], _row(now, "coder-9", "working")]
    assert _said(rows, now) == [], why
    assert needs.frame(rows, now=now)[needs.PROJECT_KEY + PROJECT.id] is None, why
    assert bells_of(rows) == 0, why


def test_a_row_a_hand_over_is_moving_is_no_need(now: datetime) -> None:
    """A switch or a restart marks the session (``team.HANDOVER_STATE``) before its ``/exit``,
    and the old row may read dead or gone for the seconds the move takes: rlx at work, not
    rlx failing (``fleet._handed_over``). A manager being replaced is no ``manager_down``.
    Past the hand-over's grace the mark is no cover: a row still gone then is lost."""
    moving = TeamSession(
        id="ses_manager", project_id=PROJECT.id, role="manager", label="manager",
        state=team_service.HANDOVER_STATE, started_at=now - timedelta(hours=1),
        last_seen_at=now - timedelta(minutes=1),
    )  # fmt: skip
    rows = [
        _row(now, "manager", "lost", detail="pane gone", session=moving),
        _row(now, "coder-1", "exited", exit_status=1, ended_by="died", session=moving),
    ]
    late = now + fleet_service.HANDOVER_GRACE

    assert _said(rows, now) == []
    assert [n.kind for n in needs.agent_needs(rows, now=late)] == [
        needs.MANAGER_DOWN,
        needs.CRASHED,
    ], "the grace is over: nothing is moving them"


def test_a_recovered_state_clears_its_row_and_rings_nothing(now: datetime) -> None:
    """A pane back, a manager replaced, tmux answering again: the need goes, and the bell,
    which rings for a need arriving, says nothing of one going."""
    lost = [_row(now, "manager", "working"), _row(now, "coder-1", "lost", detail="pane gone")]
    back = [_row(now, "manager", "working"), _row(now, "coder-1", "working")]
    down = [
        _row(now, "manager", "exited", exit_status=1, ended_by="died"),
        _row(now, "coder-1", "working"),
    ]
    replaced = [*down, _row(now, "manager", "working", minute=10)]
    silent = [
        _row(now, "manager", "working", unheard=True),
        _row(now, "coder-1", "unknown", unheard=True),
    ]
    answering = [_row(now, "manager", "working"), _row(now, "coder-1", "working")]

    for failed, recovered in ((lost, back), (down, replaced), (silent, answering)):
        assert _said(failed, now) != [] and _said(recovered, now) == [], (failed, recovered)
        before, after = needs.frame(failed, now=now), needs.frame(recovered, now=now)
        assert not needs.rings(before, after), after


def test_a_manager_on_standby_is_no_need(now: datetime) -> None:
    """RA10's false stale: a manager on standby (its fleet row waiting) or at its limit fires
    no hook for longer than 30 minutes, and the queue read it as absent. It is no need: a
    manager truly down is ``manager_down``'s, one row for the project. (A coder's question to
    it raises none either way since RA7: its ❓ line on the Stream says it.)"""
    stale = _manager_session(now)
    coder, _asked = _coder_asks_the_manager(now)

    for state in ("waiting", "limited"):
        rows = [
            _row(now, "manager", state, session=stale),
            _row(now, "coder-1", "working", session=coder),
        ]
        assert needs.project_needs(rows, now=now) == [], state


def _manager_session(now: datetime, **changes: Any) -> TeamSession:
    """The manager's session on the board: quiet for two hours (on standby, RA10)."""
    return TeamSession(
        id="ses_manager", project_id=PROJECT.id, role="manager", label="manager",
        state="waiting", started_at=now - timedelta(hours=3),
        last_seen_at=now - timedelta(hours=2),
    ).model_copy(update=changes)  # fmt: skip


def _coder_asks_the_manager(now: datetime) -> tuple[TeamSession, TeamEvent]:
    """``coder-1``, live, and its last word: a question to the manager five minutes ago."""
    coder = TeamSession(
        id="ses_coder", project_id=PROJECT.id, role="coder", label="coder-1",
        started_at=now - timedelta(hours=1), last_seen_at=now - timedelta(minutes=5),
    )  # fmt: skip
    asked = TeamEvent(
        seq=1, id="evt_1", project_id=PROJECT.id, session_id=coder.id, kind="question",
        text="which branch?", to_role="manager", created_at=now - timedelta(minutes=5),
    )  # fmt: skip
    return coder, asked


NO_MANAGER_READS = {
    "the manager stopped on purpose": [],
    "never a manager": [],
    "a manager started by hand": [],
    "the manager down": [needs.MANAGER_DOWN],
    "the manager being restarted": [],
}
"""What the fleet's rows raise, by what they say of the manager, while a coder's question to it
is open: ``manager_down``'s one row for a manager down, else nothing. Before RA7 the question
itself was the person's row in the first two (review of #769, MINOR 2); it is its ❓ line on
the Stream now, whoever reads it."""


@pytest.mark.parametrize("case", list(NO_MANAGER_READS))
def test_only_a_manager_down_raises_a_need_while_a_question_to_it_is_open(
    case: str, now: datetime
) -> None:
    """A manager down is ``manager_down``'s one row for the project. A manager stopped on
    purpose (its row and session ended), a project that never had one, a manager started by
    hand (no fleet row) and one a restart is moving raise nothing, and the coder's open
    question to it raises nothing in any of them (RA7)."""
    coder, _asked = _coder_asks_the_manager(now)
    rows = [_row(now, "coder-1", "working", session=coder)]
    if case == "the manager stopped on purpose":
        ended = _manager_session(now, ended_at=now - timedelta(minutes=30))
        rows.append(
            _row(now, "manager", "exited", exit_status=0, ended_by="stopped", session=ended)
        )
    elif case == "a manager started by hand":
        pass  # its live session is on the board, which raises nothing; it has no fleet row
    elif case == "the manager down":
        live = _manager_session(now)
        rows.append(_row(now, "manager", "exited", exit_status=1, ended_by="died", session=live))
    elif case == "the manager being restarted":
        moving = _manager_session(
            now, state=team_service.HANDOVER_STATE, last_seen_at=now - timedelta(minutes=1)
        )
        rows.append(_row(now, "manager", "lost", detail="pane gone", session=moving))

    found = needs.project_needs(rows, now=now)

    assert [need.kind for need in found] == NO_MANAGER_READS[case], case
    assert needs.project_needs(None, now=now) == [], "no frame yet: the fleet says nothing"


def test_each_row_says_what_failed_and_the_one_thing_to_do(now: datetime) -> None:
    """The words are the model's (``Need.said``, as #766's rows are) and end in the one thing
    to do (review of #769, MINOR 3), plain words naming no command (R13). An agent's start with
    its name whole, which the lane cuts in its middle when the row is too narrow, never the
    rest (``board_parts.fit_need``); a project's name no agent. At a 10-character name each is
    at most 48 cells, as #766's are: whole at 100 columns."""
    name = "coder-1234"
    rows = [
        _row(now, name, "lost", detail="pane gone"),
        _row(now, "coder-5678", "unknown", held=True),
        _row(now, "coder-9012", "exited", exit_status=137, ended_by="died"),
    ]
    agents = needs.agent_needs(rows, now=now)
    down = needs.agent_needs(
        [_row(now, "manager", "exited", exit_status=1, ended_by="died"), rows[0]], now=now
    )[0]
    away = needs.agent_needs([_row(now, "manager", "unknown", held=True)], now=now)[0]
    silent = needs.agent_needs([_row(now, name, "unknown", unheard=True)], now=now)[0]

    assert [need.said for need in [*agents, down, away, silent]] == [
        "coder-1234 is lost: open it to restart it",
        "coder-5678 is out of reach: open it to see why",
        "coder-9012 crashed: open it to restart it",
        "the manager is down: open it to restart it",
        "the manager is out of reach: open it to see why",
        "tmux isn't answering: open it to see what to do",
    ]
    for need in [*agents, down, away, silent]:
        assert cell_len(need.said) <= 48, need.said
        assert ": open it to " in need.said, need.said
        for command in ("`", "/", "--", "rlx ", "aisquare ", "fleet ", "claude "):
            assert command not in need.said, (command, need.said)
    assert all(need.said.startswith(need.subject) for need in agents), "the lane cuts the name"


def test_the_rule_asks_no_tmux_and_no_store(monkeypatch: pytest.MonkeyPatch, now: datetime) -> None:
    """The board tick's cost: the rule reads the rows the fleet already derived for the sidebar,
    and asks tmux and the store nothing of its own, whatever the rows hold. Refused where any
    read would have to go, not by the names a read goes through today (review of #769, MINOR 4):
    no database is opened (``sqlite3.connect``) and no process started (``subprocess.Popen``,
    ``os.posix_spawn``)."""

    def refused(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the needs model asked for a read")

    monkeypatch.setattr(sqlite3, "connect", refused)
    monkeypatch.setattr(subprocess, "Popen", refused)
    monkeypatch.setattr(os, "posix_spawn", refused, raising=False)
    monkeypatch.setattr(os, "system", refused)
    coder, _asked = _coder_asks_the_manager(now)
    rows = [
        _row(now, "manager", "exited", exit_status=1, ended_by="died"),
        _row(now, "coder-1", "lost", detail="pane gone", session=coder),
        _row(now, "coder-2", "exited", exit_status=2),
        _row(now, "coder-3", "unknown", held=True),
        _row(now, "manager", "working", unheard=True, project_id=OTHER),
    ]
    assert [n.kind for n in needs.project_needs(rows, now=now)] == [
        needs.FLEET_DOWN,
        needs.MANAGER_DOWN,
        needs.LOST,
        needs.LOST,
        needs.CRASHED,
    ]
    assert needs.frame(rows, now=now)[needs.PROJECT_KEY + OTHER] == needs.FLEET_DOWN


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
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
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
    a_fleet_tmux_host: None,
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


@pytest.mark.parametrize("host", ["windows", "no tmux on PATH"])
def test_a_host_that_runs_no_tmux_of_the_fleet_s_says_no_tmux_need(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    host: str,
) -> None:
    """RA5 under the relax principle: tmux is silent only on a host that runs the fleet's tmux.
    Windows outside WSL has no uid, so no tmux socket of the fleet's (``TmuxServer.socket_path``
    refuses there; its fleet runs in WSL2), and a host with no tmux on PATH runs no server
    either. A live row no server could be asked about there is no ``fleet_down``, and nothing
    rings: it reads the board's word, as before RA5 (CI's windows-py3.12, run 47182580166).
    Windows is emulated as no ``os.getuid`` and a read that tmux refuses as unavailable. On a
    POSIX host that same refusal is ``not runnable`` above, which is a need."""
    fleet_service.spawn(project, "manager")
    _coder(project)
    before = needs.frame(fleet_service.list_agents(project))
    if host == "windows":
        monkeypatch.delattr(os, "getuid", raising=False)
        tmux.exec_unavailable = True
    else:
        tmux.installed = False

    listed = fleet_service.list_agents(project)
    assert listed and not any(status.unheard for status in listed), listed
    assert [(need.kind, need.subject) for need in needs.project_needs(listed)] == []
    assert not needs.rings(before, needs.frame(listed))


def test_after_tmux_closed_each_agent_s_restart_brings_it_back(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    a_fleet_tmux_host: None,
) -> None:
    """What ``fleet_down``'s pick says to do (``board.FLEET_DOWN_WHAT_TO_DO``, #7523 NIT 5)
    does it: tmux closed with every window, an agent's Restart starts it again on a new
    server, the manager left behind then reads down (its row says to restart it too), and its
    Restart clears the last need."""
    manager = fleet_service.spawn(project, "manager").agent
    coder = _coder(project)
    tmux.running = False
    tmux.sessions.clear()
    assert _needs_of(project) == [(needs.FLEET_DOWN, needs.FLEET_SUBJECT)]

    fleet_service.restart(project, coder.label)
    assert _needs_of(project) == [(needs.MANAGER_DOWN, manager.label)]
    fleet_service.restart(project, manager.label)
    assert _needs_of(project) == []


def _on_the_board(board_of: ProjectInfo, agent: FleetAgent, now: datetime) -> None:
    """``agent``'s session on the board, as its start hook writes it."""
    with store_session() as store:
        store.upsert_session(
            TeamSession(
                id=agent.session_id or "", project_id=board_of.id, role=agent.role,
                label=agent.label, state="working", started_at=now - timedelta(minutes=5),
                last_seen_at=now,
            )
        )  # fmt: skip


def _state_of(agent: FleetAgent) -> str | None:
    with store_session() as store:
        session = store.get_session(agent.session_id or "")
    return session.state if session is not None else None


GAP_CASES = ["a coder", "the manager", "auto-stop", "the last agent on its server"]


@pytest.mark.parametrize("stopped", GAP_CASES)
def test_a_listing_between_a_stop_s_kill_and_its_end_is_no_need(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    a_fleet_tmux_host: None,
    monkeypatch: pytest.MonkeyPatch,
    now: datetime,
    stopped: str,
) -> None:
    """A stop kills the window, then ends the row in the store. A listing between the two (the
    UI's tick, in another process) read the row live with no pane: ``lost`` for a coder,
    ``manager_down`` for the manager, and, the last window gone with its server
    (``exit-empty``), every row unheard: ``fleet_down``. Each rang, and went with no second
    bell (review of #769, MAJOR 1). The stop marks the session first, as a pause and a
    restart do, so the listing leaves the row to it; the mark is taken back once the row is
    ended. ``fleet stop`` by hand, auto-stop's, and the one that empties a server."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    if stopped != "the last agent on its server":
        manager = fleet_service.spawn(project, "manager").agent
        _on_the_board(project, manager, now)
    coder = _coder(project)
    _on_the_board(project, coder, now)
    target = manager if stopped == "the manager" else coder
    before = needs.frame(fleet_service.list_agents(project))
    assert needs.project_needs(fleet_service.list_agents(project)) == []
    gap: list[tuple[list[tuple[str, str]], bool, bool]] = []
    record = fleet_service._record_the_branch

    def listed_in_the_gap(store: Any, place: Any) -> None:
        if not gap:
            rows = fleet_service.list_agents(project)
            found = [(need.kind, need.subject) for need in needs.project_needs(rows)]
            gap.append(
                (found, needs.rings(before, needs.frame(rows)), target.pane_id in tmux.killed)
            )
        record(store, place)

    monkeypatch.setattr(fleet_service, "_record_the_branch", listed_in_the_gap)
    if stopped == "auto-stop":
        assert autostop._stop(project, autostop.Verdict(target, "its card is done", None))
    else:
        fleet_service.stop(project, target.label)

    assert gap, "the stop reached its row's end"
    found, rang, gone = gap[0]
    assert gone, "the listing came after the kill"
    assert (found, rang) == ([], False), stopped
    assert _state_of(target) == "working", "the mark is taken back once the row is ended"
    assert needs.project_needs(fleet_service.list_agents(project)) == []


@pytest.mark.parametrize("stopped", GAP_CASES)
def test_a_stop_marks_before_its_exit_so_a_non_zero_exit_is_no_need(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    now: datetime,
    stopped: str,
) -> None:
    """The order: a stop marks the session BEFORE it types its ``/exit``, as ``switch`` and
    ``restart`` do. Marked only at the kill, the ``/exit``'s own gap stayed open: a pane that
    exited non-zero there (a hook's error, another binary) read to a listing in that gap as
    ``crashed`` (``manager_down`` for the manager) and rang once (re-checks of #769, MINOR).
    Here the ``/exit`` takes the pane down with status 1 and a listing comes at once: the
    session already holds the mark, and nothing is a need or rings. The stop ends the row
    itself, and the mark goes."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    if stopped != "the last agent on its server":
        manager = fleet_service.spawn(project, "manager").agent
        _on_the_board(project, manager, now)
    coder = _coder(project)
    _on_the_board(project, coder, now)
    target = manager if stopped == "the manager" else coder
    before = needs.frame(fleet_service.list_agents(project))
    seen: list[tuple[str | None, list[tuple[str, str]], bool]] = []
    tmux.honours_exit = False
    typed = tmux.send_literal

    def exits_non_zero(pane_id: str, text: str) -> None:
        typed(pane_id, text)
        if pane_id == target.pane_id and text == "/exit":
            tmux.die(pane_id, 1)
            rows = fleet_service.list_agents(project)
            found = [(need.kind, need.subject) for need in needs.project_needs(rows)]
            seen.append((_state_of(target), found, needs.rings(before, needs.frame(rows))))

    monkeypatch.setattr(tmux, "send_literal", exits_non_zero)
    if stopped == "auto-stop":
        assert autostop._stop(project, autostop.Verdict(target, "its card is done", None))
    else:
        fleet_service.stop(project, target.label)

    assert seen == [(team_service.HANDOVER_STATE, [], False)], stopped
    assert target.pane_id in tmux.killed
    with store_session() as store:
        ended = store.get_fleet_agent(target.id)
    assert ended is not None and ended.ended_at is not None
    assert (ended.exit_status, ended.ended_by) == (1, "stopped"), "the stop's end, not a crash"
    assert _state_of(target) == "working", "the mark is taken back once the row is ended"
    assert needs.project_needs(fleet_service.list_agents(project)) == []


@pytest.mark.parametrize("fails", ["its kill", "its exit"])
def test_a_stop_that_fails_takes_its_mark_back(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    now: datetime,
    fails: str,
) -> None:
    """A kill tmux refuses, or an ``/exit`` it would not type, fails the stop, the row live:
    the mark goes with it, or the row would read as one a stop is ending for the hand-over's
    grace (no ``lost`` said for it, and a restart refused). The mark is set before the
    ``/exit``, so a stop that fails there holds one too."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    coder = _coder(project)
    _on_the_board(project, coder, now)
    if fails == "its kill":
        tmux.refuse_kills = True
    else:
        tmux.fail_input = True

    with pytest.raises(fleet_service.FleetError):
        fleet_service.stop(project, coder.label, force=fails == "its kill")

    assert _state_of(coder) == "working"
    tmux.refuse_kills = tmux.fail_input = False
    tmux.vanish(coder.pane_id)
    assert _needs_of(project) == [(needs.LOST, coder.label)]


def test_a_graceful_stop_s_own_session_end_parks_its_claim_for_the_stop_to_release(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What the order moves (review of the fold, #7850, ruled (a)): the agent's own
    ``SessionEnd``, fired as its ``/exit`` ends it (the real ``team.hook_session_end`` here),
    now finds the stop's mark and parks the claim, as for a hand-over. The stop releases it
    with the row: once, said as ``agent stopped``, and counted on its receipt. Before, the hook
    released it as ``session ended`` and the receipt counted none. So a coder stopped by hand
    in the middle of its task now wakes the manager (``team.exit_wakes``: it released a claim),
    as ``--force`` already did."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    mine = _task(project, "the task this coder is for")
    agent, first = _spawned(project, "coder", mine.id, tmux, monkeypatch)
    team_service.hook_session_start(first, project.root, "startup")
    team_service.claim_task(mine.id, session_ref=first)
    nudges = _recorded_nudges(monkeypatch)
    at_exit: list[tuple[str | None, str | None, list[str]]] = []
    tmux.honours_exit = False
    typed = tmux.send_literal

    def exits_gracefully(pane_id: str, text: str) -> None:
        typed(pane_id, text)
        if pane_id == agent.pane_id and text == "/exit":
            team_service.hook_session_end(first, project.root, reason="prompt_input_exit")
            claimed = _task_now(mine.id).claimed_by
            at_exit.append((_state_of(agent), claimed, _events(project, "task_released")))
            tmux.die(pane_id, 0)

    monkeypatch.setattr(tmux, "send_literal", exits_gracefully)
    receipt = fleet_service.stop(project, agent.label)

    assert at_exit == [(team_service.HANDOVER_STATE, first, [])], "parked under the stop's mark"
    assert [task.id for task in receipt.released] == [mine.id], "counted on the receipt"
    assert receipt.release_failed is None
    released = _task_now(mine.id)
    assert (released.status, released.claimed_by) == ("todo", None)
    assert _events(project, "task_released") == ["the task this coder is for (agent stopped)"]
    assert len(_events(project, "agent_exited")) == 1
    assert nudges == [f"{agent.label} exited"], "a claim released wakes the manager"
    with store_session() as store:
        session = store.get_session(first)
    assert session is not None and session.ended_at is not None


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
    has a row each, in the model's order, with what failed; the card's needs-you mark is one
    dot for both, with no count (OA3); the sidebar rings once for the frame (the board in asq
    leaves the bell to it, RA14). ``2`` selects ``coder-2``'s ended row, where its 💤 window and
    Restart are."""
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
        seen["tip"] = card_for(app, "prj_alpha").query_one(CardChips).tooltip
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
        "1  ✗ coder-1 is lost: open it to restart it",
        f"2  {icons.EXITED_ICON} coder-2 crashed: open it to restart it",
    ], seen["lane"]
    assert seen["chips"].split()[-1] == "●", seen["chips"]
    assert seen["tip"] == NEEDS_YOU_TIP, seen["tip"]
    assert seen["rung"] == ["rung"] and seen["still"] == ["rung"], "one bell for the one flip"
    assert seen["opened"] == "agent-agt_alpha_coder-2"


def test_a_manager_down_is_one_row_and_a_new_manager_clears_it_without_a_bell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: Script
) -> None:
    """RA5 in asq: the manager crashes with no manager to replace it: one row for the
    project, not a crash row as well; ``1`` selects the manager's ended row. A new manager
    spawned in its place clears the row and the needs-you mark, ringing nothing."""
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
            "tip": card_for(app, "prj_alpha").query_one(CardChips).tooltip,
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
        seen["replaced tip"] = card_for(app, "prj_alpha").query_one(CardChips).tooltip
        seen["after"] = list(bells)
        return seen

    seen = drive(go)
    assert seen["lane"] == ["1  ✗ the manager is down: open it to restart it"], seen["lane"]
    assert seen["chips"].split()[-1] == "●", seen["chips"]
    assert seen["tip"] == NEEDS_YOU_TIP and "agent" not in seen["tip"], "the project's need (OA3b)"
    assert seen["rung"] == ["rung"]
    assert seen["opened"] == "agent-agt_alpha_manager"
    assert seen["replaced"] == [] and "●" not in seen["replaced chips"], seen["replaced"]
    assert seen["replaced tip"] is None, "no need, no words"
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
            "tip": card_for(app, "prj_alpha").query_one(CardChips).tooltip,
            "rung": list(bells),
        }
        await pilot.press("1")
        await settle(app)
        seen["detail"] = panel.detail_text
        seen["stayed"] = app.content.current == where
        script["prj_alpha"] = _alpha_rows()
        await _flip(app, panel)
        seen["back"] = _lane(panel)
        seen["tip back"] = card_for(app, "prj_alpha").query_one(CardChips).tooltip
        seen["after"] = list(bells)
        return seen

    seen = drive(go)
    assert seen["lane"] == ["1  ✗ tmux isn't answering: open it to see what to do"], seen["lane"]
    assert seen["chips"].split()[-1] == "●", seen["chips"]
    assert seen["tip"] == NEEDS_YOU_TIP and "agent" not in seen["tip"], "the project's need (OA3b)"
    assert seen["tip back"] is None, "no need, no words"
    assert seen["rung"] == ["rung"]
    assert seen["detail"].startswith("✗ tmux isn't answering"), seen["detail"]
    assert "Doctor says what is missing" in seen["detail"], "what to do (#7523, NIT 5)"
    assert seen["stayed"], "no agent to select"
    assert seen["back"] == [] and seen["after"] == ["rung"], seen


def _no_agent_in_need(rows: list[FleetAgentStatus], case: str) -> list[FleetAgentStatus]:
    """Alpha's rows as ``case`` fails the project with no agent the one in need: tmux not
    answering (``fleet_down``), or the manager crashed with none to replace it
    (``manager_down``)."""
    if case == "tmux silent":
        return [row.model_copy(update={"unheard": True, "state": "unknown"}) for row in rows]
    return [_crashed(rows[0]), *rows[1:]]


def _need_cleared(failing: list[FleetAgentStatus], case: str) -> list[FleetAgentStatus]:
    """Alpha's rows once ``case``'s need clears: tmux answering again, or a new manager spawned
    in the crashed one's place, its ended row still listed (as in
    :func:`test_a_manager_down_is_one_row_and_a_new_manager_clears_it_without_a_bell`)."""
    if case == "tmux silent":
        return _alpha_rows()
    fresh = _scripted("prj_alpha", "manager", "manager", "working", minute=10)
    fresh = fresh.model_copy(
        update={"agent": fresh.agent.model_copy(update={"id": "agt_alpha_manager_2"})}
    )
    return [*failing, fresh]


@pytest.mark.parametrize("case", ["tmux silent", "the manager down"])
def test_a_folded_group_s_mark_says_a_project_needs_you_while_it_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: Script, case: str
) -> None:
    """Review of #768, m1 and n1 (OA3b): alpha in a folded group, its fleet failing with no
    agent in need. The group's line shows the dot and its tooltip says so in words true of it,
    a project here, not an agent; once the need clears, the line's tooltip is its own again.
    OA3's rule (an agent's own need, ``rings_the_bell``) found nothing here for tmux silent,
    and with a new manager in the crashed one's place it still read a need: the crashed
    manager's row, still listed, has one of its own (review of #836, NIT 1)."""
    _alpha(tmp_path, monkeypatch, script)
    with store_session() as store:
        group, _undo = create_group(store, "folded", ["prj_alpha"])
        store.update_project_group(group.id, collapsed=True)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        app.bell = lambda: None  # type: ignore[method-assign]
        panel = await _alphas_board(pilot)  # alpha in a view: the folded group reads its rows

        def line() -> tuple[str, object]:
            header = next(h for h in app.sidebar.query(GroupHeader) if h.group.name == "folded")
            return shown(header), header.tooltip

        seen: dict[str, Any] = {"before": line()}
        failing = _no_agent_in_need(_alpha_rows(), case)
        script["prj_alpha"] = failing
        await _flip(app, panel)
        seen["failing"] = line()
        script["prj_alpha"] = _need_cleared(failing, case)
        await _flip(app, panel)
        seen["back"] = line()
        return seen

    seen = drive(go)
    assert seen["before"][1] == GROUP_TIP and "●" not in seen["before"][0], seen["before"]
    drawn, tip = seen["failing"]
    assert drawn.rstrip().endswith("●"), drawn
    assert tip == f"{GROUP_NEEDS_YOU_TIP} · {GROUP_TIP}", tip
    assert "agent" not in GROUP_NEEDS_YOU_TIP, "a project here needs the person, no agent"
    assert seen["back"][1] == GROUP_TIP and "●" not in seen["back"][0], seen["back"]


@pytest.fixture
def on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows outside WSL, as far as the fleet and asq's timers go, as on CI's windows-py3.12:
    Textual's timers as they sleep there (``windows_timers.emulate``), no uid (so the real
    ``TmuxServer.socket_path`` refuses) and no tmux on PATH (so every tmux call the read makes
    refuses, ``TmuxServer.binary``). Set before the fleet is seeded, as it is there."""
    windows_timers.emulate(monkeypatch, asq=True)
    monkeypatch.delattr(os, "getuid", raising=False)
    which = shutil.which
    monkeypatch.setattr(
        shutil, "which", lambda name, *a, **k: None if name == "tmux" else which(name, *a, **k)
    )


def test_on_windows_asq_and_board_w_say_no_tmux_need_and_ring_nothing(
    on_windows: None,
    limited_fleet: ProjectInfo,  # noqa: F811
) -> None:
    """The run that found it (CI's windows-py3.12, run 47182580166), emulated on this host
    (:func:`on_windows`): ``board -w`` drew a first lane row ``tmux isn't answering`` over the
    five limited coders. They read the board's word now: the card's needs-you mark is for
    ``coder-1``'s failed hand-over alone and its ⏳ for the four others (``coder-1``'s row draws
    🚫, RA11), the lane has its one row, nothing rings over a second frame, and ``board -w``
    draws that same one row."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        bells: list[str] = []
        app.bell = lambda: bells.append("rung")  # type: ignore[method-assign]
        chips = shown(card_for(app, "prj_alpha").query_one(CardChips)).split()
        panel = await _alphas_board(pilot)
        await refreshed(app)
        return {"chips": chips, "lane": _lane(panel), "rung": list(bells)}

    seen = drive(go)
    assert seen["chips"] == ["5", "·", "●", "·", f"{icons.LIMITED_ICON}4"], seen["chips"]
    assert seen["lane"] == [FAILED_ROW], seen["lane"]
    assert seen["rung"] == []
    lane, _detail = _board_w(limited_fleet)
    assert lane == [FAILED_ROW], "the same row: what its key does is the heading's (BF8)"


def test_on_windows_a_folded_group_counts_its_agents_and_no_tmux_need(
    on_windows: None,
    fleet: tuple[list[ProjectInfo], TickPanes],  # noqa: F811
    now: datetime,
) -> None:
    """The folded group's header on CI's windows-py3.12 (run 47182580166) ended ``12 · 🔔2``
    (a count, before OA3's one dot): the two members it reads (one pinned, one open in a view)
    each counted a ``fleet_down``, their live rows asked of no server. On Windows (emulated,
    :func:`on_windows`) it counts its agents alone, as ``test_ui_tick_budget`` pins on a POSIX
    host."""
    projects, _panes = fleet
    with store_session() as store:
        group = store.create_project_group("folded")
        store.update_project_group(group.id, collapsed=True)
        for member in projects[:4]:
            store.update_project_layout(member.id, group_id=group.id)
        store.update_project_layout(projects[0].id, pinned_at=now)

    read = app_mod._read_fleet(False, viewed=[projects[1].id])

    entry = next(e for e in arrange(read.projects, read.groups).groups if e.group.id == group.id)
    header = group_header_text(entry, read.agents, read.live).plain
    assert header.endswith(f"  {4 * AGENTS_EACH}"), header


LONG = ("tester-bell-core-delta-1", "tester-bell-core-delta-2")
"""Two of spawn's longest labels (24 characters), as #7491 and #7523 measured the lane with."""

FIT_CASES = ["lost and crashed", "out of reach", "the manager down", "tmux silent"]
SIZES = [(60, 24), (70, 24), (80, 24), (100, 30)]


def _failed(rows: list[FleetAgentStatus], case: str) -> list[FleetAgentStatus]:
    """``rows`` (the manager, then two agents) as ``case`` fails them."""
    if case == "lost and crashed":
        lost = rows[1].model_copy(update={"state": "lost", "detail": "pane gone"})
        return [rows[0], lost, _crashed(rows[2], 137)]
    if case == "out of reach":
        held = {"state": "unknown", "held": True, "detail": "another tmux server on its socket"}
        return [rows[0], rows[1].model_copy(update=held), rows[2]]
    if case == "the manager down":
        return [_crashed(rows[0], 137), *rows[1:]]
    return [row.model_copy(update={"unheard": True, "state": "unknown"}) for row in rows]


GLYPHS = {kind: glyph for kind, glyph, _one, _many in NEEDS_YOU}


def _rows_on_screen(app: Any, panel: BoardPanel) -> list[tuple[str, int]]:
    """Each lane row as the screen draws it, read off the compositor by cells, and the row's
    width: the cut a row takes."""
    rows = [row for row in panel.query(LaneRow) if row.display]
    return [(composited_text(app, row), row.region.width) for row in rows]


def _cut(app: Any, panel: BoardPanel) -> dict[str, list[str]]:
    """The lane's rows on the screen, and each row's words (the model's ``said``) that the screen
    does not draw as #766's fit says: the part after its name whole, or, where even a name of
    ``LABEL_MIN`` cells leaves no room for that (asq at 70 and 80 columns), its short form
    (``needs.short_said``), which ends at the action; its name whole or cut in its middle; the
    row within its width."""
    on_screen = _rows_on_screen(app, panel)
    cut = []
    for (kind, name), said in panel.needs.said.items():
        subject = needs.named(kind, name)
        rest = said.removeprefix(subject)
        short = needs.short_said(said).removeprefix(subject)
        found = [(line, width) for line, width in on_screen if short in line]
        if len(found) != 1:
            cut.append(said)
            continue
        ((line, width),) = found
        head = f"{line.split()[0]}  {GLYPHS[kind]} "
        fewest = cell_len(head) + min(cell_len(subject), LABEL_MIN)
        words = short if fewest + cell_len(rest) > width else rest
        at = line.find(words)
        named = subject in line or (at >= 0 and "…" in line[:at])
        after = line[at + len(words) :].rstrip().removesuffix("…") if at >= 0 else ""
        ends = not after  # the words end the row: no key words after them (BF8)
        if at < 0 or not named or not ends or cell_len(line.rstrip()) > width:
            cut.append(said)
    return {"rows": [line for line, _width in on_screen], "cut": cut}


@pytest.mark.parametrize("size", SIZES, ids=lambda size: f"{size[0]}x{size[1]}")
@pytest.mark.parametrize("case", FIT_CASES)
def test_asq_draws_each_row_s_action_whole_at_60_70_80_and_100_columns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    script: Script,
    case: str,
    size: tuple[int, int],
) -> None:
    """asq's lane at 60, 70, 80 and 100 columns (58, 38, 47 and 67 cells: the sidebar shows
    from 70), two agents with 24-character labels: each row's one thing to do is on the screen
    whole (review of #769, MINOR 3; #7547), its name whole or cut in its middle (#766's
    ``fit_need``). Where even a 5-cell name leaves no room for the whole sentence, at 70 and
    80, the row says its short form, which ends at the action (``is lost: open it``). Only the
    name may give; no row draws what its key does after the sentence (BF8)."""
    seed(tmp_path, ("prj_alpha", "alpha", None), ("prj_beta", "beta", None))
    _alpha_board(monkeypatch, [], [], [])
    working = [
        _scripted("prj_alpha", "manager", "manager", "working"),
        *(
            _scripted("prj_alpha", label, "tester", "working", minute=n + 1)
            for n, label in enumerate(LONG)
        ),
    ]
    script["prj_alpha"] = working
    script["prj_beta"] = [_scripted("prj_beta", "manager", "manager", "working")]

    async def go(pilot: Pilot[None]) -> dict[str, list[str]]:
        app = fleet_app(pilot)
        app.bell = lambda: None  # type: ignore[method-assign]
        panel = await _alphas_board(pilot)
        script["prj_alpha"] = _failed(working, case)
        await _flip(app, panel)
        return _cut(app, panel)

    seen = drive(go, size=size)
    assert len(seen["rows"]) == (2 if case == "lost and crashed" else 1), seen
    assert seen["cut"] == [], seen


@pytest.mark.parametrize("state", ["waiting", "limited"])
def test_a_question_to_a_manager_on_standby_takes_no_lane_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: Script, state: str, now: datetime
) -> None:
    """RA10 in asq: the manager on standby (or at its limit) last fired a hook two hours ago;
    ``coder-1`` asked it a question. Nothing needs the person: the question is the
    manager's, and the manager is not down (its fleet row says it runs)."""
    seed(tmp_path, ("prj_alpha", "alpha", None), ("prj_beta", "beta", None))
    quiet = {"started_at": now - timedelta(hours=3), "last_seen_at": now - timedelta(hours=2)}
    manager = TeamSession(
        id="ses_manager", project_id="prj_alpha", role="manager", label="manager",
        state=state, **quiet,
    )  # fmt: skip
    coder = TeamSession(
        id="ses_coder", project_id="prj_alpha", role="coder", label="coder-1",
        started_at=now - timedelta(hours=1), last_seen_at=now - timedelta(minutes=5),
    )  # fmt: skip
    asked = TeamEvent(
        seq=1, id="evt_alpha1", project_id="prj_alpha", session_id=coder.id, kind="question",
        text="which branch?", to_role="manager", created_at=now - timedelta(minutes=5),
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
    assert "●" not in seen["chips"], seen["chips"]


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
    assert seen["lane"] == [f"1  {icons.EXITED_ICON} coder-2 crashed: open it to restart it"], seen[
        "lane"
    ]
    assert seen["bells"] == 1, "one bell for the one flip, over two reads"
    assert seen["detail"].splitlines()[:2] == [
        f"{icons.EXITED_ICON} coder-2 crashed: open it to restart it",
        "coder-2 exited with status 2, and nobody asked it to stop.",
    ], seen["detail"]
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
    assert seen["silent"] == ["1  ✗ tmux isn't answering: open it to see what to do"], seen[
        "silent"
    ]
    assert seen["rung"] == 1
    assert seen["back"] == [] and seen["after"] == 1, seen


@pytest.mark.parametrize("size", SIZES, ids=lambda size: f"{size[0]}x{size[1]}")
@pytest.mark.parametrize("case", FIT_CASES)
def test_board_w_draws_each_row_s_action_whole_at_60_70_80_and_100_columns(
    board: dict[str, Any],  # noqa: F811
    case: str,
    size: tuple[int, int],
) -> None:
    """``board -w``'s lane at 60, 70, 80 and 100 columns, two agents with 24-character labels:
    each row's one thing to do is on the screen whole, its name whole or cut in its middle
    (``board -w`` has no sidebar, so its lane is wide enough for the whole sentence at each)."""
    sessions = [
        MANAGER,
        *(_session(f"ses_long_{n}", "tester", label) for n, label in enumerate(LONG)),
    ]
    working = [_board_row(session, "working") for session in sessions]
    board["sessions"] = sessions
    board["agents"] = working

    async def run() -> dict[str, list[str]]:
        app = Standalone()
        app.bell = lambda: None
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            board["agents"] = _failed(working, case)
            panel.refresh_data()
            await settle_page(app)
            return _cut(app, panel)

    seen = asyncio.run(run())
    assert len(seen["rows"]) == (2 if case == "lost and crashed" else 1), seen
    assert seen["cut"] == [], seen


NARROW = {"crashed": 46, "held": 50}
"""``board -w``'s columns where the manager's whole sentence is a few cells too long for its
lane row, and its name cut in its middle is short enough: 44 and 48 cells of row."""


@pytest.mark.parametrize("how", NARROW)
def test_a_narrow_lane_cuts_the_manager_down_row_s_subject_never_its_action(
    board: dict[str, Any],  # noqa: F811
    how: str,
) -> None:
    """``manager_down``'s row is fitted as an agent's is (review of #769, MINOR 3): in a lane
    too narrow for its whole sentence, ``the manager`` is cut in its middle; what to do stays
    whole."""
    sessions = [MANAGER, CODER_2]
    working = [_board_row(session, "working") for session in sessions]
    board["sessions"] = sessions
    board["agents"] = working
    if how == "crashed":
        manager = _crashed(working[0], 137)
        action = " is down: open it to restart it"
    else:
        held = {"state": "unknown", "held": True, "detail": "another tmux server on its socket"}
        manager = working[0].model_copy(update=held)
        action = " is out of reach: open it to see why"

    async def run() -> list[str]:
        app = Standalone()
        app.bell = lambda: None
        async with app.run_test(size=(NARROW[how], 24)) as pilot:
            await pilot.pause()
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            board["agents"] = [manager, working[1]]
            panel.refresh_data()
            await settle_page(app)
            return [line for line, _width in _rows_on_screen(app, panel)]

    rows = asyncio.run(run())
    assert len(rows) == 1, rows
    (row,) = rows
    assert action in row, rows
    assert "the manager" not in row and "…" in row[: row.find(action)], rows


# --- silence's critical-only choice (SM1) ---------------------------------------------------


@pytest.mark.parametrize("case", ["lost", "manager down", "tmux silent"])
@pytest.mark.parametrize("silence", [SILENCE_CRITICAL, SILENCE_ALL], ids=["critical-only", "all"])
def test_a_fleet_failure_rings_and_dots_through_critical_only_silence(
    case: str, silence: Silence
) -> None:
    """SM1: an agent lost, a manager down with none to replace it, and tmux answering for none
    of a project's rows are rlx failing, so critical (``needs.CRITICAL``): silence's
    critical-only choice still hears each, one bell for the flip and the project's dot
    (``sidebar.bells_of``). Silence hears none of them."""
    heard = needs.heard_kinds(silence)
    manager = _scripted("prj_alpha", "manager", "manager", "working")
    coder = _scripted("prj_alpha", "coder-1", "coder", "working", minute=1)
    if case == "lost":
        failed = [manager, coder.model_copy(update={"state": "lost", "detail": "pane gone"})]
    elif case == "manager down":
        failed = [manager.model_copy(update={"state": "lost", "detail": "pane gone"}), coder]
    else:
        failed = [
            row.model_copy(update={"unheard": True, "state": "unknown"}) for row in (manager, coder)
        ]
    start = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    bell = needs.Bell()
    bell.ring(needs.frame([manager, coder], now=start), start, heard=heard)
    later = start + timedelta(seconds=1)
    rang = bell.ring(needs.frame(failed, now=later), later, heard=heard)
    critical = silence == SILENCE_CRITICAL
    assert rang is critical, (case, silence)
    assert (bells_of(failed, heard) == 1) is critical, (case, silence)
