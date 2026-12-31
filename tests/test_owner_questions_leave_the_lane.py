"""A question to the owner takes no row in the needs-you lane; the Stream's ❓ line stays (RA7).

The owner's relax principle (#6683, #7005): the lane and the bell flag only when rlx itself failed
and a person must act. A question an agent or the manager asks the owner on the board is no rlx
failure. It is read where the board's lines are read: its ❓ line on the Stream, which the
Stream's filter finds (``/❓``). Until RA7 it also took a lane row (``❓ manager asks: …``) and a
count on the strip (``❓ 1 question``). The bell never rang for it, and the card's and the
group's mark never counted it (``sidebar.bells_of`` reads the fleet's rows alone); those are
pinned here all the same, so they cannot start.

Pinned where the person sees it, with one question on the board:
- asq, headless at 160x40: the board's lane and strip, alpha's card and its group's header, the
  bell, and the Stream's line and filter.
- ``board -w`` (its own panel, its own bell), which also asks the captain's queue nothing on its
  tick now.
- A control over every kind of need (``needs.KINDS``): each kind's lane row is the row it was,
  whether or not a question is on the board.
"""

from __future__ import annotations

import asyncio
import os
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from textual.app import App
from textual.pilot import Pilot
from textual.widgets import Input, OptionList

from aisquare.cli.ui import board as board_mod
from aisquare.cli.ui.board import BoardPanel
from aisquare.cli.ui.sidebar import CardChips, GroupHeader
from aisquare.core.store import store_session
from aisquare.models import FleetAgentStatus, TeamEvent
from aisquare.services import needs as needs_model
from aisquare.services import project_groups as groups_service
from aisquare.services import team as team_service
from aisquare.services.captain import queue
from tests.test_board_needs_you import CODER as BOARD_CODER
from tests.test_board_needs_you import MANAGER as BOARD_MANAGER
from tests.test_board_needs_you import NOW as BOARD_NOW
from tests.test_board_needs_you import PROJECT as BOARD_PROJECT
from tests.test_board_needs_you import Host, Standalone, _event, _row, lane_rows
from tests.test_board_needs_you import board as _board
from tests.test_board_needs_you import drive as drive_panel
from tests.test_captain_queue import FakeSources
from tests.test_the_bell_says_what_needs_you import _alphas_board
from tests.test_the_bell_says_what_needs_you import alpha_needs_you as _alpha_needs_you
from tests.test_the_bell_says_what_needs_you import now as _now
from tests.test_ui_shell import (
    Script,
    card_for,
    composited_text,
    drive,
    fleet_app,
    refreshed,
    settle,
)
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script
from tests.ui_workers import settle_page

#: Re-exported so pytest collects them here (the guards are autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script
alpha_needs_you = _alpha_needs_you
now = _now
board = _board

ASKED = "staging or prod first?"
"""What alpha's manager asks the owner (``alpha_needs_you``'s question)."""
SIZE = (160, 40)


@pytest.fixture(autouse=True)
def scratch_home(tmp_path: Path) -> None:
    """Every app here runs on the test's own homes, never the developer's (the SCRATCH-HOME
    ASSERT): rlx's home and the user's home are this test's scratch folders."""
    real = Path(os.environ.get("RLX_TESTS_REAL_HOME") or Path("~").expanduser())
    for name in ("AISQUARE_HOME", "HOME"):
        value = os.environ.get(name)
        if value is None:
            continue
        home = Path(value).resolve()
        assert home != real.resolve() and real.resolve() not in home.parents, (name, home)
    assert Path(os.environ["AISQUARE_HOME"]).resolve().is_relative_to(tmp_path.resolve())
    assert "RLX_HOME" not in os.environ, "RLX_HOME would win over the test's AISQUARE_HOME"


@pytest.fixture
def rung(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every terminal bell an app sounds, by the app's class: Textual's own ``App.bell``, under
    asq's and ``board -w``'s gates, where a bell leaves for the terminal."""
    bells: list[str] = []

    def spy(self: App[Any]) -> None:
        bells.append(type(self).__name__)

    monkeypatch.setattr(App, "bell", spy)
    return bells


@pytest.fixture
def asked_later(
    alpha_needs_you: None, script: Script, monkeypatch: pytest.MonkeyPatch
) -> dict[str, bool]:
    """``alpha_needs_you`` with nothing else needing the person (``coder-1`` at work), alpha in
    the group ``team``, and the manager's question kept off the board until ``["asked"]`` is
    set: the question arrives on a later tick, as a flip the bell could ring for."""
    with store_session() as store:
        groups_service.create_group(store, "team", ["prj_alpha"])
    coder = script["prj_alpha"][1]
    script["prj_alpha"][1] = coder.model_copy(update={"state": "working"})
    shown = {"asked": False}
    read = team_service.board_read

    def later(**kwargs: Any) -> team_service.BoardRead:
        held = read(**kwargs)
        if shown["asked"]:
            return held
        return held._replace(events=[e for e in held.events if e.kind != "question"])

    monkeypatch.setattr(team_service, "board_read", later)
    return shown


def _stream(panel: BoardPanel) -> list[tuple[str, str]]:
    """The Stream's lines as shown: each line's event id and its words."""
    feed = panel.query_one("#feed", OptionList)
    options = [feed.get_option_at_index(i) for i in range(feed.option_count)]
    return [(str(option.id), str(option.prompt)) for option in options]


def _asked_lines(lines: list[tuple[str, str]]) -> list[str]:
    return [words for _id, words in lines if "❓" in words and ASKED in words]


async def _filter_on_the_question_mark(pilot: Pilot[None], panel: BoardPanel) -> None:
    """``/❓`` and Enter: the Stream's search, ❓ put in as a paste or an emoji picker puts it
    (the test's keys name no emoji)."""
    await pilot.press("slash")
    await settle_page(pilot.app)
    panel.query_one("#stream-search", Input).insert_text_at_cursor("❓")
    await pilot.press("enter")
    await settle_page(pilot.app)
    assert panel.stream_filter == "❓"


# --- asq --------------------------------------------------------------------------------------


def test_in_asq_a_question_takes_no_lane_row_no_mark_and_no_bell_and_its_line_stays(
    asked_later: dict[str, bool], rung: list[str]
) -> None:
    """Alpha's manager asks the owner a question on a later tick. The lane says nothing needs
    you and the strip counts nothing; alpha's card and its group's header draw no mark, in
    their words or their tooltips; nothing rings. The question's ❓ line is on the Stream, and
    ``/❓`` keeps it."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        panel = await _alphas_board(pilot)
        seen: dict[str, Any] = {"before": lane_rows(panel), "stream before": _stream(panel)}
        asked_later["asked"] = True
        panel.refresh_data()
        await refreshed(app)
        await settle(app)
        chips = card_for(app, "prj_alpha").query_one(CardChips)
        header = next(h for h in app.sidebar.query(GroupHeader) if h.group.name == "team")
        seen.update(
            lane=lane_rows(panel),
            kinds=list(panel.lane),
            strip=panel.needs.line(),
            card=composited_text(app, chips) + str(chips.tooltip or ""),
            group=composited_text(app, header) + str(header.tooltip or ""),
            rung=list(rung),
            stream=_stream(panel),
        )
        await _filter_on_the_question_mark(pilot, panel)
        seen["filtered"] = _stream(panel)
        return seen

    seen = drive(go, size=SIZE)
    assert _asked_lines(seen["stream before"]) == [], "the premise: not asked yet"
    assert seen["before"] == seen["lane"] == [board_mod.NOTHING_NEEDS_YOU], seen["lane"]
    assert seen["kinds"] == [] and seen["strip"] == board_mod.NOTHING_NEEDS_YOU, seen
    assert needs_model.MARK not in seen["card"], seen["card"]
    assert needs_model.MARK not in seen["group"], seen["group"]
    assert seen["rung"] == [], "a question rings nothing"
    assert len(_asked_lines(seen["stream"])) == 1, seen["stream"]
    assert _asked_lines(seen["filtered"]) == _asked_lines(seen["stream"]), seen["filtered"]
    assert all("❓" in words for _id, words in seen["filtered"]), seen["filtered"]


# --- board -w ---------------------------------------------------------------------------------


def test_board_w_lists_no_question_rings_nothing_and_asks_the_queue_nothing(
    board: dict[str, Any], rung: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``board -w`` reads its own fleet rows and rings its own bell. The manager asks the owner
    a question on its second tick: no lane row, no count, no bell; its ❓ line is on the Stream
    and ``/❓`` keeps it. The tick no longer runs the captain's queue over the board to find
    questions for the lane."""
    observed: list[str] = []
    observe = queue.observe

    def counted(*args: Any, **kwargs: Any) -> Any:
        observed.append("observe")
        return observe(*args, **kwargs)

    monkeypatch.setattr(queue, "observe", counted)
    board["agents"] = [_row(BOARD_MANAGER, "working"), _row(BOARD_CODER, "working")]
    question = _event(2, BOARD_MANAGER.id, "question", ASKED)

    async def run() -> dict[str, Any]:
        app = Standalone()
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            board["events"] = [_event(1, BOARD_MANAGER.id, "note", "starting"), question]
            panel.refresh_data()
            await settle_page(app)
            seen: dict[str, Any] = {
                "lane": lane_rows(panel),
                "strip": panel.needs.line(),
                "rung": list(rung),
                "stream": _stream(panel),
            }
            await _filter_on_the_question_mark(pilot, panel)
            seen["filtered"] = _stream(panel)
            return seen

    seen = asyncio.run(run())
    assert seen["lane"] == [board_mod.NOTHING_NEEDS_YOU_ALONE], seen["lane"]
    assert seen["strip"] == board_mod.NOTHING_NEEDS_YOU, seen["strip"]
    assert seen["rung"] == [], "a question rings nothing"
    assert [i for i, words in seen["stream"] if "❓" in words] == [question.id], seen["stream"]
    assert [i for i, _words in seen["filtered"]] == [question.id], seen["filtered"]
    assert observed == [], "the lane's tick asks the captain's queue nothing"


# --- every other kind: its row as it was ------------------------------------------------------


def _ended(row: FleetAgentStatus, **agent: Any) -> FleetAgentStatus:
    ended_at = BOARD_NOW - timedelta(minutes=1)
    return row.model_copy(
        update={
            "state": "exited",
            "agent": row.agent.model_copy(update={"ended_at": ended_at, **agent}),
        }
    )


def _rows_for(kind: str) -> list[FleetAgentStatus]:
    """Fleet rows that raise ``kind`` and nothing else: the manager and ``coder-auth``."""
    manager, coder = _row(BOARD_MANAGER, "working"), _row(BOARD_CODER, "working")
    failed = {"state": "waiting", "turn_failed": "server_error: Overloaded"}
    unheard = {"unheard": True, "state": "unknown"}
    by_kind = {
        needs_model.FLEET_DOWN: [row.model_copy(update=unheard) for row in (manager, coder)],
        needs_model.MANAGER_DOWN: [_ended(manager, exit_status=1, ended_by="died"), coder],
        needs_model.WAITING: [manager, coder.model_copy(update={"state": "attention"})],
        needs_model.ANSWER: [manager.model_copy(update={"wrapping": "your answer"}), coder],
        needs_model.FAILED: [manager, coder.model_copy(update=failed)],
        needs_model.LOST: [manager, coder.model_copy(update={"state": "lost", "detail": "gone"})],
        needs_model.CRASHED: [manager, _ended(coder, exit_status=2)],
        needs_model.HANDOVER: [
            manager,
            coder.model_copy(update={"state": "limited", "handover_failed": True}),
        ],
        needs_model.NOT_RESTARTED: [
            manager,
            _ended(coder, exit_status=0, ended_by="handover").model_copy(
                update={"not_restarted": True}
            ),
        ],
        needs_model.KILLED_AGAIN: [  # PK1: killed from outside again, soon after rlx's revive
            manager,
            _ended(coder, exit_status=143, ended_by="died").model_copy(
                update={"killed_again": True}
            ),
        ],
    }
    assert set(by_kind) == set(needs_model.KINDS), "a kind with no rows here: add its rows"
    return by_kind[kind]


@pytest.mark.parametrize("kind", needs_model.KINDS)
def test_every_kind_keeps_its_lane_row_with_a_question_on_the_board(
    board: dict[str, Any], kind: str
) -> None:
    """The control: each kind of need on its own, read before and after the manager asks the
    owner a question. The lane has the kind's one row, the same row either way, and the strip
    counts that kind alone."""
    board["events"] = [_event(1, BOARD_MANAGER.id, "note", "starting")]

    async def go(app: Host, panel: BoardPanel) -> dict[str, Any]:
        seen: dict[str, Any] = {"quiet": lane_rows(panel), "quiet kinds": list(panel.lane)}
        board["events"] = [*board["events"], _event(2, BOARD_MANAGER.id, "question", ASKED)]
        panel.refresh_data()
        await settle_page(app)
        seen.update(asked=lane_rows(panel), kinds=list(panel.lane), strip=panel.needs.line())
        seen["stream"] = _asked_lines(_stream(panel))
        return seen

    seen = drive_panel(go, agents=_rows_for(kind))
    assert [k for k, _target in seen["quiet kinds"]] == [kind], seen["quiet"]
    assert seen["asked"] == seen["quiet"], "the question changes no row"
    assert seen["kinds"] == seen["quiet kinds"], seen["kinds"]
    assert seen["strip"].count(" 1 ") == 1 and "❓" not in seen["strip"], seen["strip"]
    assert len(seen["stream"]) == 1, "the question is on the Stream"


def test_with_the_manager_gone_a_coder_s_question_is_the_owner_s_and_the_lane_says_manager_down(
    board: dict[str, Any],
) -> None:
    """The guard on taking the captain's queue off the lane's tick (manager, #8149): the queue
    itself is untouched. ``coder-auth`` asks the manager a question; the manager crashed (its
    fleet row exited 1, nobody asked it to stop) and its session ended. The captain's queue
    (``queue.observe``) still raises the question as the owner's, since no manager is live to
    read it (RA5, RA10), and the lane says ``manager_down`` (one row for the project), not the
    question."""
    gone = BOARD_MANAGER.model_copy(update={"ended_at": BOARD_NOW - timedelta(minutes=1)})
    asked = _event(1, BOARD_CODER.id, "question", "which branch?", to_role="manager")
    board["sessions"] = [gone, BOARD_CODER]
    board["events"] = [asked]
    sources = FakeSources(
        _projects=[BOARD_PROJECT],
        _sessions={BOARD_PROJECT.id: [gone, BOARD_CODER]},
        _events={BOARD_PROJECT.id: [asked]},
    )
    crashed = _ended(_row(BOARD_MANAGER, "working"), exit_status=1, ended_by="died")

    async def go(app: Host, panel: BoardPanel) -> dict[str, Any]:
        return {"lane": lane_rows(panel), "kinds": list(panel.lane)}

    seen = drive_panel(go, agents=[crashed, _row(BOARD_CODER, "working")])
    owners = queue.observe(sources, cursors={}, now=BOARD_NOW).observations

    assert [(o.kind, o.agent, o.text) for o in owners] == [
        ("question", "coder-auth", "which branch?")
    ], owners
    assert seen["kinds"] == [(needs_model.MANAGER_DOWN, BOARD_MANAGER.label)], seen
    assert seen["lane"][1].startswith("1  ✗ the manager is down: open it to restart it"), seen


def test_the_help_says_where_a_question_is_read() -> None:
    """The board's help (asq's and ``board -w``'s): ● needs you, and ❓ asks you on the Stream,
    which ``/❓`` finds. No line says a question needs you."""
    for standalone in (False, True):
        lines = board_mod.board_help(standalone=standalone).plain.splitlines()
        (asks,) = [line for line in lines if line.strip().startswith("❓")]
        assert "Stream" in asks and "/❓" in asks, asks
        (needs_you,) = [line for line in lines if needs_model.WORDS in line]
        assert needs_you.strip().startswith(needs_model.MARK) and "❓" not in needs_you, needs_you


def test_a_question_s_event_on_the_board_is_still_a_question_on_the_stream() -> None:
    """The Stream's ❓ line is the feed's own kind (``watch.KINDS``): RA7 leaves it as it is."""
    event = TeamEvent(
        seq=1, id="evt_1", project_id="prj_x", session_id="ses_m", kind="question", text=ASKED,
        created_at=BOARD_NOW,
    )  # fmt: skip
    line = board_mod.stream_line(event, {"ses_m": "manager"}).plain
    assert "❓" in line and ASKED in line, line
