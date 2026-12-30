"""The board's layout (B2, the board revamp): what needs you, the work, and the stream.

Each spec line is driven at the two sizes the contract names, 140x40 (Work and the Stream side
by side) and 100x30 (one at a time, under the switch), on a scripted board: the tick's one read
and a task's history are handed in, so nothing here reads the store or tmux.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar, TypeVar

import pytest
from rich.cells import cell_len
from textual.app import App, ComposeResult
from textual.containers import VerticalScroll
from textual.widget import Widget
from textual.widgets import Button, DataTable, Input, OptionList, Static

from aisquare.cli import watch
from aisquare.cli.ui import board as board_mod
from aisquare.cli.ui import icons
from aisquare.cli.ui.board import (
    BOARD_KEYS,
    GROUP_ROW,
    TASK_COLUMNS,
    BoardPanel,
    TeamBlock,
    click_key,
)
from aisquare.cli.ui.board_parts import LaneRow
from aisquare.cli.ui.divider import Divider
from aisquare.core import event_time
from aisquare.models import (
    FleetAgent,
    FleetAgentStatus,
    ProjectInfo,
    TaskStatus,
    TeamEvent,
    TeamSession,
    TeamTask,
)
from aisquare.services import team as team_service
from tests.ui_workers import settle_page, settle_until

CODER_ICON = icons.ROLE_ICON["coder"]
MANAGER_ICON = icons.ROLE_ICON["manager"]

T = TypeVar("T")
NOW = datetime.now(UTC).replace(microsecond=0)
PROJECT = ProjectInfo(id="prj_layout", root=Path("/tmp/layout-project"))
SIZES = pytest.mark.parametrize("size", [(140, 40), (100, 30)], ids=["140x40", "100x30"])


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


def _task(number: int, title: str, status: TaskStatus, holder: str | None = None) -> TeamTask:
    return TeamTask(
        id=f"tsk_{number:04d}",
        project_id=PROJECT.id,
        number=number,
        key=f"task-{number}",
        title=title,
        status=status,
        claimed_by=holder,
        created_at=NOW - timedelta(hours=1),
        updated_at=NOW - timedelta(minutes=number),
    )


def _event(seq: int, session_id: str | None, kind: str, text: str, **extra: Any) -> TeamEvent:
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


def _row(session: TeamSession, state: str) -> FleetAgentStatus:
    """``session``'s fleet row in the state the fleet derived for it: what the lane reads."""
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
    return FleetAgentStatus(agent=agent, state=state, session=session)


MANAGER = _session("ses_manager", "manager", "manager")
CODER = _session("ses_coder", "coder", "coder-auth", state="attention")
TASKS = [
    _task(1, "wire auth", "doing", CODER.id),
    _task(2, "fix the login race", "blocked", CODER.id),
    _task(3, "add the retry", "review"),
    _task(4, "write the docs", "todo"),
    _task(5, "ship the hotfix", "done"),
]
EVENTS = [
    _event(1, MANAGER.id, "task_added", "fix the login race", task_id="tsk_0002"),
    _event(2, CODER.id, "task_claimed", "fix the login race", task_id="tsk_0002"),
    _event(3, CODER.id, "task_blocked", "fix the login race — no API key", task_id="tsk_0002"),
    _event(4, MANAGER.id, "question", "staging or prod first?"),
]


@pytest.fixture
def board(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """The tick's read and a task's history, scripted; ``agents``, the fleet's frame the shell
    hands the board (``coder-auth`` on a permission prompt)."""
    frame: dict[str, Any] = {
        "sessions": [MANAGER, CODER],
        "tasks": TASKS,
        "events": EVENTS,
        "agents": [_row(MANAGER, "working"), _row(CODER, "attention")],
    }

    def board_read(**_kwargs: Any) -> team_service.BoardRead:
        return team_service.BoardRead(
            PROJECT, frame["sessions"], frame["tasks"], frame["events"], {}
        )

    def history(task: TeamTask, **_kwargs: Any) -> list[TeamEvent]:
        return [event for event in frame["events"] if event.task_id == task.id]

    monkeypatch.setattr(team_service, "board_read", board_read)
    # One clock for the whole test (#823): a card's age and "N new since HH:MM" read NOW, not
    # the wall clock, which moved on between the module's import and the frame.
    monkeypatch.setattr(board_mod, "_now", lambda: NOW)
    monkeypatch.setattr(event_time, "_now", lambda: NOW)
    monkeypatch.setattr(team_service, "task_history", history)
    monkeypatch.setattr(team_service, "stopped_because", lambda task: None)
    Host.frame = frame
    yield frame
    Host.frame = {}


class Host(App[None]):
    frame: ClassVar[dict[str, Any]] = {}
    """The ``board`` fixture's frame: its ``agents`` are handed to the board, as asq's shell
    hands it the fleet's frame (``ProjectView.refresh_status``)."""

    def __init__(self, *, standalone: bool = False) -> None:
        super().__init__()
        self.wanted: list[str] = []
        self._standalone = standalone

    def compose(self) -> ComposeResult:
        yield BoardPanel(PROJECT, interval=3600, id="board", standalone=self._standalone)

    def on_mount(self) -> None:
        self.query_one(BoardPanel).show_agents(self.frame.get("agents", []))

    def on_board_panel_agent_wanted(self, event: BoardPanel.AgentWanted) -> None:
        self.wanted.append(event.label)


def drive(size: tuple[int, int], fn: Callable[[Any, Host, BoardPanel], Awaitable[T]]) -> T:
    async def run() -> T:
        app = Host()
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            panel.query_one("#tasks").focus()
            await pilot.pause()
            return await fn(pilot, app, panel)

    return asyncio.run(run())


async def _stream_in_view(pilot: Any, app: Host, panel: BoardPanel) -> None:
    """Below 120 columns the board opens on Work: ``b`` brings the Stream into view."""
    if not panel.query_one("#feedpane").display:
        await pilot.press("b")
        await settle_page(app)


def _row_keys(panel: BoardPanel) -> list[str]:
    table = panel.query_one("#tasks", DataTable)
    return [str(key.value) for key in table.rows]


# --- the needs-you lane -------------------------------------------------------------------------


@SIZES
def test_the_lane_lists_each_thing_that_needs_you_with_its_text_and_its_action(
    board: dict[str, Any], size: tuple[int, int]
) -> None:
    async def go(pilot: Any, app: Host, panel: BoardPanel) -> tuple[list[str], list[str]]:
        rows = [str(row.render()) for row in panel.query(LaneRow) if row.display]
        await pilot.click("#lane-0")  # the waiting agent: selected in asq's left pane
        await settle_page(app)
        await pilot.press("2")  # no second row: the manager's question is on the Stream (RA7)
        await settle_page(app)
        return rows, app.wanted

    rows, wanted = drive(size, go)
    assert len(rows) == 1, "the card in review, the blocked one (RA1) and a question (RA7)"
    assert rows[0] == "1  ● coder-auth waits for you in its pane", (
        "what its key does: the heading's"
    )
    assert wanted == ["coder-auth"]


# --- Work ---------------------------------------------------------------------------------------


@SIZES
def test_work_groups_doing_blocked_review_to_do_and_folds_done(
    board: dict[str, Any], size: tuple[int, int]
) -> None:
    async def go(pilot: Any, app: Host, panel: BoardPanel) -> dict[str, Any]:
        table = panel.query_one("#tasks", DataTable)
        seen: dict[str, Any] = {
            "columns": [column.label.plain for column in table.columns.values()],
            "rows": _row_keys(panel),
            "doing": [cell.plain for cell in table.get_row("tsk_0001")],
        }
        await pilot.press("d")
        await settle_page(app)
        seen["unfolded"] = _row_keys(panel)
        return seen

    seen = drive(size, go)
    assert seen["columns"] == list(TASK_COLUMNS) == ["#", "st", "title", "owner", "age"]
    assert seen["rows"] == [
        f"{GROUP_ROW}doing",
        "tsk_0001",
        f"{GROUP_ROW}blocked",
        "tsk_0002",
        f"{GROUP_ROW}review",
        "tsk_0003",
        f"{GROUP_ROW}todo",
        "tsk_0004",
        f"{GROUP_ROW}done",
    ], "Done is folded at first"
    number, _icon, title, owner, age = seen["doing"]
    assert (number, title, owner, age) == ("1", "wire auth", "coder-auth", "1m")
    assert seen["unfolded"][-2:] == [f"{GROUP_ROW}done", "tsk_0005"]


# --- the Stream ---------------------------------------------------------------------------------


@SIZES
def test_the_stream_is_one_row_a_line_with_chips_for_agent_kind_and_status(
    board: dict[str, Any], size: tuple[int, int]
) -> None:
    async def go(pilot: Any, app: Host, panel: BoardPanel) -> tuple[int, int, str, str]:
        await pilot.press("b") if size[0] < board_mod.WIDE_FROM else None
        await settle_page(app)
        feed = panel.query_one("#feed", OptionList)
        claimed, blocked = (str(feed.get_option(f"evt_{n}").prompt) for n in (2, 3))
        return feed.option_count, feed.virtual_size.height, claimed, blocked

    options, rows, claimed, blocked = drive(size, go)
    assert rows == options == len(EVENTS)
    # The coder's chip on its run's first line; its second line leaves it out (B2's runs).
    assert f" {CODER_ICON} coder-auth " in claimed and " 🤝 claimed " in claimed
    assert "coder-auth" not in blocked and " 🧱 hit a wall on " in blocked
    # The task's later moves say its #2 in the title's place, its note kept (BF4).
    assert " ⛔ blocked " in blocked and blocked.endswith(
        " 🧱 hit a wall on   ⛔ blocked   #2  — no API key"
    )
    assert "fix the login race" not in claimed + blocked, (claimed, blocked)


@SIZES
def test_slash_filters_the_stream_to_the_lines_that_match(
    board: dict[str, Any], size: tuple[int, int]
) -> None:
    async def go(pilot: Any, app: Host, panel: BoardPanel) -> tuple[list[str], str, int]:
        await pilot.press("slash", *"LOGIN")
        await settle_page(app)
        feed = panel.query_one("#feed", OptionList)
        shown = [str(feed.get_option_at_index(i).id) for i in range(feed.option_count)]
        title = str(feed.border_title)
        await pilot.press("escape")
        await settle_page(app)
        return shown, title, feed.option_count

    shown, title, after = drive(size, go)
    assert shown == ["evt_1", "evt_2", "evt_3"], "case-insensitive, over the line as shown"
    assert "filter “LOGIN”: 3 of 4" in title
    assert after == len(EVENTS), "Esc clears the filter"


@SIZES
def test_scrolled_up_the_stream_says_how_many_came_in_and_since_when(
    board: dict[str, Any], size: tuple[int, int]
) -> None:
    board["events"] = [_event(seq, CODER.id, "note", f"line {seq}") for seq in range(1, 61)]

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> str:
        await _stream_in_view(pilot, app, panel)
        feed = panel.query_one("#feed", OptionList)
        feed.scroll_to(y=0, animate=False)
        await settle_page(app)
        board["events"] = [_event(61, CODER.id, "note", "line 61")]
        panel.refresh_data()
        await settle_page(app)
        return str(feed.border_subtitle)

    since = watch.clock(_event(61, None, "note", "").created_at)
    assert drive(size, go) == f"↓ 1 new since {since} — End shows them"


# --- the Stream's runs: each author named once per run (the owner's feedback 2, B2) -------------


def chips() -> dict[str | None, str]:
    """Each author's chip as a Stream line draws it: the manager, the coder, and the person.
    Read as a test draws, in the set of marks drawn then: a table built at this module's import
    read the marks then (IC1: that once read the person's setting from the config, at the
    suite's collection)."""
    return {
        MANAGER.id: f" {watch.role_icon('manager')} manager ",
        CODER.id: f" {watch.role_icon('coder')} coder-auth ",
        None: f" ⌨️ {team_service.PERSON} ",
    }


def _author_in(line: str) -> str | None:
    """Which author ``line`` names: ``manager``, ``coder-auth``, ``you`` or none. A line naming
    one by its name or its icon anywhere, without its whole chip, fails here: a follower must
    not repeat any of it. An icon names its author only where no other author draws it: the
    Colour bar set draws one ``▎`` for every role, in each role's ink (IC1)."""
    drawn = {"manager": watch.role_icon("manager"), "coder-auth": watch.role_icon("coder")}
    own = {who: (icon,) for who, icon in drawn.items() if [*drawn.values()].count(icon) == 1}
    named = [
        name
        for name, marks in (
            ("manager", ("manager", *own.get("manager", ()))),
            ("coder-auth", ("coder-auth", *own.get("coder-auth", ()))),
            ("you", ("⌨️",)),
        )
        if any(mark in line for mark in marks)
    ]
    assert len(named) <= 1, f"two authors on one line: {line!r}"
    if not named:
        return None
    chip_of = chips()
    chip = {"manager": chip_of[MANAGER.id], "coder-auth": chip_of[CODER.id], "you": chip_of[None]}
    assert chip[named[0]] in line, f"named outside its chip: {line!r}"
    return named[0]


def _stream(panel: BoardPanel) -> dict[str, str]:
    """The Stream's lines as shown, by event id, in order."""
    feed = panel.query_one("#feed", OptionList)
    options = [feed.get_option_at_index(i) for i in range(feed.option_count)]
    return {str(option.id): str(option.prompt) for option in options}


def _authors(lines: dict[str, str]) -> list[tuple[str, str | None]]:
    return [(event_id, _author_in(line)) for event_id, line in lines.items()]


def _text_at(line: str) -> int:
    """The cell a line's kind chip starts at: where its author column ends."""
    return cell_len(line[: line.index(" 💬 noted ")])


def _at(event: TeamEvent, when: datetime) -> TeamEvent:
    return event.model_copy(update={"created_at": when})


@SIZES
def test_a_run_of_lines_by_one_author_names_it_on_its_first_line_only(
    board: dict[str, Any], size: tuple[int, int]
) -> None:
    """Three of the manager's, two of the coder's, two of the person's, the manager again: each
    run's first line names its author; the rest leave the column blank at its width. A line
    added later continues the last line's run, or starts its own."""
    board["events"] = [
        _event(1, MANAGER.id, "note", "the plan is up"),
        _event(2, MANAGER.id, "note", "staging first"),
        _event(3, MANAGER.id, "note", "then prod"),
        _event(4, CODER.id, "note", "on it"),
        _event(5, CODER.id, "note", "tests pass"),
        _event(6, None, "note", "looks good"),
        _event(7, None, "note", "ship it"),
        _event(8, MANAGER.id, "note", "shipping"),
    ]

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> tuple[dict[str, str], ...]:
        await _stream_in_view(pilot, app, panel)
        first = _stream(panel)
        board["events"] = [
            _event(9, MANAGER.id, "note", "shipped"),
            _event(10, CODER.id, "note", "thanks"),
        ]
        panel.refresh_data()
        await settle_page(app)
        return first, _stream(panel)

    first, later = drive(size, go)
    assert _authors(first) == [
        ("evt_1", "manager"),
        ("evt_2", None),
        ("evt_3", None),
        ("evt_4", "coder-auth"),
        ("evt_5", None),
        ("evt_6", "you"),
        ("evt_7", None),
        ("evt_8", "manager"),
    ]
    for run in (("evt_1", "evt_2", "evt_3"), ("evt_4", "evt_5"), ("evt_6", "evt_7")):
        columns = {_text_at(first[event_id]) for event_id in run}
        assert len(columns) == 1, f"the text column moved within the run {run}: {columns}"
    assert _text_at(first["evt_1"]) != _text_at(first["evt_4"]), "the premise: names differ"
    assert later["evt_7"] == first["evt_7"], "a line already drawn stays as it was"
    assert _authors(later)[-3:] == [("evt_8", "manager"), ("evt_9", None), ("evt_10", "coder-auth")]


@pytest.fixture
def kolkata() -> Iterator[None]:
    """Local time five and a half hours off UTC, with no daylight saving, so a local day and a
    UTC day part (``test_doctor_disk``'s ``india``); put back, and the zone read again, after."""
    if not hasattr(time, "tzset"):
        pytest.skip("time.tzset is POSIX's")
    before = os.environ.get("TZ")
    os.environ["TZ"] = "Asia/Kolkata"
    time.tzset()
    try:
        yield
    finally:
        if before is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = before
        time.tzset()


LOCAL_MIDNIGHT = datetime(2026, 12, 1, 18, 30, tzinfo=UTC)
"""Midnight starting Wed 2 Dec in Asia/Kolkata (``kolkata``): 18:30 UTC on Tue 1 Dec."""


@SIZES
def test_a_new_day_names_the_author_again(
    board: dict[str, Any], size: tuple[int, int], kolkata: None
) -> None:
    """Two of the coder's lines before local midnight and two after: its time is dated across
    the day, and its author named again on the first line of the new day. The times are UTC's,
    as the store keeps them, all four on one UTC day: the day that breaks the run is local."""
    times = [LOCAL_MIDNIGHT + timedelta(minutes=minutes) for minutes in (-2, -1, 1, 2)]
    board["events"] = [
        _at(_event(seq, CODER.id, "note", f"step {seq}"), when)
        for seq, when in enumerate(times, start=1)
    ]

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> dict[str, str]:
        await _stream_in_view(pilot, app, panel)
        return _stream(panel)

    lines = drive(size, go)
    days = [when.astimezone().date() for when in times]
    assert days[0] == days[1] != days[2] == days[3], "the premise: the run straddles midnight"
    assert len({when.date() for when in times}) == 1, "the premise: one UTC day for all four"
    assert watch.clock(times[0]) in lines["evt_1"], "the premise: yesterday's first line is dated"
    # Its later line keeps its time, the date's width left blank (BF2).
    assert watch.clock(times[1]) not in lines["evt_2"]
    assert watch.clock(times[1], now=times[1]) in lines["evt_2"]
    assert _authors(lines) == [
        ("evt_1", "coder-auth"),
        ("evt_2", None),
        ("evt_3", "coder-auth"),
        ("evt_4", None),
    ]


@SIZES
def test_a_filter_that_hides_a_runs_first_line_names_the_author_on_the_next(
    board: dict[str, Any], size: tuple[int, int]
) -> None:
    """A run is what the Stream shows: a filter that hides the coder's first line names it on
    the first it lets through, and Esc gives the runs back as they were. The filter still reads
    the author a follower leaves out: "coder" finds all three of the coder's lines."""
    board["events"] = [
        _event(1, CODER.id, "note", "staging is up"),
        _event(2, CODER.id, "note", "login race fixed"),
        _event(3, CODER.id, "note", "login retry added"),
        _event(4, MANAGER.id, "note", "the login work is in"),
    ]

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> list[dict[str, str]]:
        seen = []
        for typed in ("login", "coder"):
            await pilot.press("slash", *typed)
            await settle_page(app)
            seen.append(_stream(panel))
            await pilot.press("escape")
            await settle_page(app)
            seen.append(_stream(panel))
        return seen

    login, cleared, by_name, cleared_again = drive(size, go)
    assert _authors(login) == [("evt_2", "coder-auth"), ("evt_3", None), ("evt_4", "manager")]
    unfiltered = [("evt_1", "coder-auth"), ("evt_2", None), ("evt_3", None), ("evt_4", "manager")]
    assert _authors(cleared) == _authors(cleared_again) == unfiltered
    assert _authors(by_name) == [("evt_1", "coder-auth"), ("evt_2", None), ("evt_3", None)]


@SIZES
def test_lines_that_come_in_under_a_filter_continue_the_run_it_shows(
    board: dict[str, Any], size: tuple[int, int]
) -> None:
    """A line the filter hides is not shown, so it breaks no run: the manager's next line it
    lets through continues the manager's, though the coder wrote in between."""
    board["events"] = [_event(1, MANAGER.id, "note", "login first")]

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> dict[str, str]:
        await pilot.press("slash", *"login")
        await pilot.press("enter")  # the filter kept, its field closed
        await settle_page(app)
        board["events"] = [
            _event(2, CODER.id, "note", "staging is up"),
            _event(3, MANAGER.id, "note", "login next"),
            _event(4, CODER.id, "note", "login fixed"),
        ]
        panel.refresh_data()
        await settle_page(app)
        return _stream(panel)

    assert _authors(drive(size, go)) == [
        ("evt_1", "manager"),
        ("evt_3", None),
        ("evt_4", "coder-auth"),
    ]


@SIZES
def test_an_authors_lines_that_come_in_under_its_name_filter_count_as_new(
    board: dict[str, Any], size: tuple[int, int]
) -> None:
    """The filter reads a line's author though the Stream leaves it out: filtered to the coder,
    scrolled up, the coder's two new lines continue its run, drawn without its name, and
    ``↓ N new`` counts both."""
    board["events"] = [
        _event(seq, MANAGER.id if seq == 30 else CODER.id, "note", f"line {seq}")
        for seq in range(1, 61)
    ]

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> tuple[dict[str, str], str]:
        await pilot.press("slash", *"coder")
        await pilot.press("enter")  # the filter kept, its field closed
        await settle_page(app)
        feed = panel.query_one("#feed", OptionList)
        feed.scroll_to(y=0, animate=False)
        await settle_page(app)
        board["events"] = [_event(seq, CODER.id, "note", f"line {seq}") for seq in (61, 62)]
        panel.refresh_data()
        await settle_page(app)
        return _stream(panel), str(feed.border_subtitle)

    lines, marker = drive(size, go)
    assert "evt_30" not in lines and len(lines) == 61, "the premise: the manager's line hidden"
    assert _authors(lines)[0] == ("evt_1", "coder-auth")
    assert [_author_in(lines[f"evt_{seq}"]) for seq in (61, 62)] == [None, None]
    since = watch.clock(_event(61, None, "note", "").created_at)
    assert marker == f"↓ 2 new since {since} — End shows them"


@SIZES
def test_the_feeds_oldest_line_left_names_its_author_when_its_run_lost_its_first(
    board: dict[str, Any], size: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Stream keeps its last :attr:`BoardPanel.FEED_LIMIT` lines: the first one it still
    holds names its author, whose run began on a line it let go."""
    monkeypatch.setattr(BoardPanel, "FEED_LIMIT", 3)
    board["events"] = [_event(seq, CODER.id, "note", f"step {seq}") for seq in range(1, 6)]

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> tuple[dict[str, str], ...]:
        await _stream_in_view(pilot, app, panel)
        first = _stream(panel)
        board["events"] = [_event(6, CODER.id, "note", "step 6")]
        panel.refresh_data()
        await settle_page(app)
        return first, _stream(panel)

    first, later = drive(size, go)
    assert _authors(first) == [("evt_3", "coder-auth"), ("evt_4", None), ("evt_5", None)]
    assert _authors(later) == [("evt_4", "coder-auth"), ("evt_5", None), ("evt_6", None)]


@SIZES
def test_a_follower_lines_detail_and_the_frozen_copy_name_its_author_in_full(
    board: dict[str, Any], size: tuple[int, int]
) -> None:
    """The column a follower leaves blank is the Stream's only: Enter on it names its author in
    the detail pane, and ``v``'s frozen text, the one ``c`` copies, names it on every line."""

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> tuple[str, str, str]:
        await _stream_in_view(pilot, app, panel)
        feed = panel.query_one("#feed", OptionList)
        feed.focus()
        feed.highlighted = feed.get_option_index("evt_3")
        await pilot.press("enter")
        await settle_page(app)
        await pilot.press("v")
        await settle_page(app)
        frozen = str(panel.query_one("#feedstatic", Static).content)
        return str(feed.get_option("evt_3").prompt), panel.detail_text, frozen

    shown, detail, frozen = drive(size, go)
    assert _author_in(shown) is None, "the premise: the coder's second line in a row"
    assert detail.startswith("task_blocked by coder-auth (")
    assert [line.count("coder-auth") for line in frozen.splitlines()[1:3]] == [1, 1]


@pytest.mark.parametrize(
    "order", ["as-it-comes", "laid-out-after-the-screen-looked"], ids=lambda order: order
)
def test_select_mode_opens_its_copy_at_its_newest_line_and_lets_the_person_scroll(
    board: dict[str, Any], order: str
) -> None:
    """``v``'s frozen copy of a long Stream opens at its newest line, however late its layout
    comes. It was scrolled once, after the next refresh, and that read the box as it was before
    the copy was laid out whenever the screen ran it first (a batch update open, or a slow
    runner's order): the copy stayed at its oldest line. A batch held across ``v`` keeps the
    copy unlaid while the screen runs what was queued after a refresh; a marker queued after
    ``v``'s own says when that has run. Scrolled up by the person, it stays where they put it
    through a relayout."""
    board["events"] = [_event(seq, CODER.id, "note", f"line {seq}") for seq in range(1, 61)]

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> dict[str, float]:
        await _stream_in_view(pilot, app, panel)
        wrap = panel.query_one("#feedtext", VerticalScroll)
        seen: dict[str, float] = {}
        if order == "as-it-comes":
            panel.action_toggle_select()
        else:
            with app.batch_update():
                panel.action_toggle_select()
                looked = asyncio.Event()
                wrap.call_after_refresh(looked.set)  # after v's own, in the order queued
                await looked.wait()
                seen["max while unlaid"] = wrap.max_scroll_y
        await settle_until(app, lambda: wrap.max_scroll_y > 0 and wrap.scroll_y > 0)
        seen["scroll"], seen["max"] = wrap.scroll_y, wrap.max_scroll_y
        wrap.scroll_to(y=0, animate=False)  # the person scrolls up to read the oldest
        await settle_page(app)
        await pilot.resize_terminal(140, 36)
        await settle_page(app)
        seen["after the person's scroll"] = wrap.scroll_y
        return seen

    seen = drive((140, 40), go)
    if order != "as-it-comes":
        assert seen["max while unlaid"] == 0, "the premise: the screen looked before the layout"
    assert seen["max"] > 0, "the copy is longer than its box"
    assert seen["scroll"] == seen["max"], "it opens at its newest line"
    assert seen["after the person's scroll"] == 0, "where the person put it, through a relayout"


def test_a_short_frozen_copy_starts_at_the_top_of_its_box(board: dict[str, Any]) -> None:
    """Kept to its end, a copy shorter than its box would sit at the box's foot under empty
    rows: it fills the box (``#feedstatic``) and starts at the top."""

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> tuple[float, int, int]:
        await _stream_in_view(pilot, app, panel)
        panel.action_toggle_select()
        wrap = panel.query_one("#feedtext", VerticalScroll)
        await settle_until(app, lambda: wrap.region.area > 0)
        copy = panel.query_one("#feedstatic", Static)
        return wrap.scroll_y, copy.region.y, wrap.content_region.y

    scroll, top, box_top = drive((140, 40), go)
    assert scroll == 0
    assert top == box_top, "its first line on the box's first row"


def test_the_text_board_names_each_runs_author_once_from_its_first_line(
    board: dict[str, Any],
) -> None:
    """``board -w`` without Textual (``watch.board_frame``) draws the same runs, each in line
    with its first; the frame's first update names its author though its run began above the
    frame's rows."""
    board["events"] = [
        *(_event(seq, CODER.id, "note", f"step {seq}") for seq in range(1, 4)),
        _event(4, MANAGER.id, "note", "go on"),
        _event(5, MANAGER.id, "note", "and ship"),
        _event(6, None, "note", "agreed"),
    ]
    tall = watch.board_frame(40, 200, PROJECT).plain.split("updates (newest last)\n", 1)[1]
    short = watch.board_frame(16, 200, PROJECT).plain.split("updates (newest last)\n", 1)[1]
    rows = tall.splitlines()
    assert [_author_in(row) for row in rows] == ["coder-auth", None, None, "manager", None, "you"]
    at = [cell_len(row[: row.index("💬")]) for row in rows]
    assert at[0] == at[1] == at[2] and at[3] == at[4], "a follower keeps its run's column"
    cut = short.splitlines()
    assert len(cut) == 4 and "step 3" in cut[0], "the premise: the frame starts inside the run"
    assert [_author_in(row) for row in cut] == ["coder-auth", "manager", None, "you"]


# --- the reader ---------------------------------------------------------------------------------


@SIZES
def test_enter_on_a_task_opens_the_reader_full_height_with_its_history(
    board: dict[str, Any], size: tuple[int, int]
) -> None:
    async def go(pilot: Any, app: Host, panel: BoardPanel) -> dict[str, Any]:
        table = panel.query_one("#tasks", DataTable)
        table.move_cursor(row=table.get_row_index("tsk_0002"))
        await pilot.press("enter")
        await settle_page(app)
        seen = {
            "text": panel.reader_text,
            "height": panel.query_one("#reader").outer_size.height,
            "main": panel.query_one("#board-main").display,
        }
        await pilot.press("escape")
        await settle_page(app)
        seen["back"] = (panel.query_one("#board-main").display, app.focused and app.focused.id)
        return seen

    seen = drive(size, go)
    history = seen["text"].split("\nhistory\n", 1)[1].splitlines()
    assert seen["text"].startswith("fix the login race\n#2 · blocked")
    assert [line.split("  ", 1)[1] for line in history] == [
        f"{MANAGER_ICON} manager 📌 added",
        f"{CODER_ICON} coder-auth 🤝 claimed",
        f"{CODER_ICON} coder-auth 🧱 hit a wall — no API key",
    ], "a move without the title the heading says (BF4)"
    assert seen["main"] is False and seen["height"] >= size[1] - 10, "it takes the board's height"
    assert seen["back"] == (True, "tasks")


# --- below 120 columns --------------------------------------------------------------------------


def test_below_120_columns_work_and_the_stream_take_turns_and_b_switches_them(
    board: dict[str, Any],
) -> None:
    async def go(pilot: Any, app: Host, panel: BoardPanel) -> list[tuple[bool, bool, bool]]:
        def shown() -> tuple[bool, bool, bool]:
            return (
                panel.query_one("#board-side").display,
                panel.query_one("#feedpane").display,
                panel.query_one("#board-switch").display,
            )

        seen = [shown()]
        await pilot.press("b")
        await settle_page(app)
        seen.append(shown())
        await pilot.resize_terminal(140, 40)
        await settle_page(app)
        seen.append(shown())
        return seen

    narrow, flipped, wide = drive((100, 30), go)
    assert narrow == (True, False, True), "Work first, under the switch"
    assert flipped == (False, True, True), "b: the Stream"
    assert wide == (True, True, False), "from 120 columns, side by side, no switch"


# --- every click has a key ----------------------------------------------------------------------


def _clickable(widget: Widget) -> bool:
    """A part a click acts on: a button, a row table, a list, a field, a line, a lane row."""
    return isinstance(
        widget, Button | DataTable | OptionList | Input | Divider | LaneRow | TeamBlock
    )


def _bound(panel: BoardPanel, widget: Widget, key: str) -> bool:
    """Whether ``key`` reaches an action from ``widget``: its own bindings, or the panel's."""
    return any(key in node._bindings.key_to_bindings for node in (widget, panel))


@SIZES
def test_every_part_of_the_board_a_click_acts_on_has_a_key(
    board: dict[str, Any], size: tuple[int, int]
) -> None:
    async def go(pilot: Any, app: Host, panel: BoardPanel) -> list[tuple[str, str | None, bool]]:
        found = []
        for widget in panel.walk_children(Widget):
            if _clickable(widget):
                key = click_key(widget)
                bound = key is not None and _bound(panel, widget, key)
                found.append((f"{type(widget).__name__}#{widget.id}", key, bound))
        return found

    found = drive(size, go)
    assert {name.split("#")[0] for name, _key, _bound in found} >= {
        "PickableTable",
        "StreamList",
        "SearchField",
        "Divider",
        "LaneRow",
        "SwitchButton",
    }
    assert [entry for entry in found if not entry[2]] == [], "a click with no key"


# --- remembered per project ---------------------------------------------------------------------


@SIZES
def test_a_fold_and_a_filter_survive_a_restart_and_stay_with_their_project(
    tmp_path: Path, size: tuple[int, int]
) -> None:
    from aisquare.cli import watch as watch_mod

    first_dir, other_dir = tmp_path / "first", tmp_path / "other"
    first_dir.mkdir()
    other_dir.mkdir()
    first = team_service.activate(first_dir)
    other = team_service.activate(other_dir)

    async def session(project: ProjectInfo, act: bool) -> tuple[list[str], str]:
        app = watch_mod._build_app_class(interval=3600.0, project=project)()
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            if act:
                app.board.query_one("#tasks").focus()
                await pilot.press("d", "slash", *"auth", "enter")
                await pilot.pause()
            return sorted(app.board.folds), app.board.stream_filter

    changed = asyncio.run(session(first, True))
    again = asyncio.run(session(first, False))
    elsewhere = asyncio.run(session(other, False))

    assert changed == ([], "auth"), "the premise: Done unfolded, the Stream filtered"
    assert again == ([], "auth"), "the same project after a restart"
    assert elsewhere == (["done"], ""), "another project keeps its own (here, the defaults)"


def test_the_readers_keys_are_its_own_while_it_is_open(board: dict[str, Any]) -> None:
    """The reader covers Work and the Stream: their keys are off (and out of the footer) while
    it is open, so ``d`` does not fold a table nobody can see; Esc brings them back."""

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> tuple[bool, bool, bool, bool]:
        panel.open_reader("tsk_0002")
        await settle_page(app)
        offered = bool(panel.check_action("toggle_done", ()))
        await pilot.press("d")
        await settle_page(app)
        folded_while_reading = "done" in panel.folds
        await pilot.press("escape")
        await settle_page(app)
        await pilot.press("d")
        await settle_page(app)
        return (
            offered,
            folded_while_reading,
            bool(panel.check_action("toggle_done", ())),
            ("done" in panel.folds),
        )

    offered, still_folded, back, folded_after = drive((140, 40), go)
    assert (offered, still_folded) == (False, True), "d is off while the reader is open"
    assert (back, folded_after) == (True, False), "back on the board, d unfolds Done"


# --- review of #573 -----------------------------------------------------------------------------


@SIZES
def test_only_the_lanes_drawn_rows_act_and_more_opens_the_rest(
    board: dict[str, Any], size: tuple[int, int]
) -> None:
    """Major (1): with more items than rows, the keys past the drawn rows and a click on
    ``+ N more`` opened what was not on screen. Now only a drawn row acts, and ``+ N more``
    (its key or a click) opens the lane to its nine rows."""
    waiting = [_session(f"ses_{n}", "coder", f"coder-{n}", state="attention") for n in range(1, 7)]
    board["agents"] = [*board["agents"], *(_row(session, "attention") for session in waiting)]

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> dict[str, Any]:
        def drawn() -> list[str]:
            return [str(row.render()) for row in panel.query(LaneRow) if row.display]

        seen: dict[str, Any] = {"collapsed": drawn()}
        await pilot.press("6")  # past the drawn rows
        await settle_page(app)
        seen["after_6"] = list(app.wanted)
        await pilot.click("#lane-4")  # "+ N more"
        await settle_page(app)
        seen["expanded"] = drawn()
        seen["after_more"] = list(app.wanted)
        await pilot.press("6")
        await settle_page(app)
        seen["opened"] = list(app.wanted)
        return seen

    seen = drive(size, go)
    assert len(seen["collapsed"]) == 5 and seen["collapsed"][4].startswith("5     + 3 more")
    assert seen["after_6"] == [], "a key past the drawn rows selects nothing"
    assert seen["after_more"] == [], "+ N more opens the lane, not an agent"
    assert len(seen["expanded"]) == 7, "the seven waiting agents (the question is no row, RA7)"
    assert seen["opened"] == ["coder-5"], "6: the sixth item, drawn now (the fifth coder)"


def test_a_remembered_column_width_leaves_the_narrow_column_whole(board: dict[str, Any]) -> None:
    """Major (2): Work's remembered width (70) was restored a refresh after the single column
    took the whole width, so Work was 70 of 100 beside a blank band; and widening showed the
    stylesheet's 58, the remembered 70 lost. Now it fills the column, and comes back wide."""
    from aisquare.core.state_file import update_state

    update_state(board_mod.COLUMN_WIDTH_KEY, 70)

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> tuple[int, int, int]:
        await settle_page(app)
        await pilot.pause()
        narrow = (panel.query_one("#board-side").outer_size.width, panel.size.width)
        await pilot.resize_terminal(140, 40)
        await settle_page(app)
        await pilot.pause()
        return *narrow, panel.query_one("#board-side").outer_size.width

    side, room, wide = drive((100, 30), go)
    assert side == room == 100, "Work has the whole column"
    assert wide == 70, "the remembered width, beside the Stream again"


def test_a_click_on_the_heading_under_the_cursor_folds_it_once(board: dict[str, Any]) -> None:
    """Minor (3): DataTable selects a click on the cell under its cursor itself; the table's own
    pick on top folded the heading twice, so not at all."""

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> tuple[str, bool]:
        table = panel.query_one("#tasks", DataTable)
        table.move_cursor(row=0, column=0)
        await settle_page(app)
        under = str(table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value)
        await pilot.click("#tasks", offset=(2, 2))  # row 0, the # column
        await settle_page(app)
        return under, "doing" in panel.folds

    under, folded = drive((140, 40), go)
    assert under == f"{GROUP_ROW}doing", "the premise: the cursor is on Doing's heading"
    assert folded, "one click, one fold"


def test_the_help_says_what_a_click_on_a_task_does_and_a_click_does_it(
    board: dict[str, Any],
) -> None:
    """Finding 17 of the 0.10.2 gate (#4295): the help said a click on a task shows "its full
    content below", and the detail's title "click a task or feed line", while a click on a
    task opens its reader (B2). Both say what a click does now, and a click does it."""

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> tuple[str, str]:
        table = panel.query_one("#tasks", DataTable)
        row = table.get_row_index("tsk_0002")
        table.move_cursor(row=0, column=0)  # the cursor elsewhere: the click picks the task
        await settle_page(app)
        await pilot.click("#tasks", offset=(2, 2 + row))  # under the border and the header
        await settle_page(app)
        return panel.reader_text, str(panel.query_one("#detailwrap").border_title)

    reader, detail_title = drive((140, 40), go)
    assert reader.startswith("fix the login race\n#2 · blocked"), "a click opens its reader"
    said = dict(BOARD_KEYS)["click"]
    assert said == "a task: its reader · a stream line: in full below", said
    assert detail_title == "detail — click a stream line", "a task's click is the reader's"


@SIZES
def test_the_new_lines_marker_counts_only_what_the_filter_shows(
    board: dict[str, Any], size: tuple[int, int]
) -> None:
    """Minor (6): scrolled up under a filter, lines the filter hides were counted as new."""
    board["events"] = [_event(seq, CODER.id, "note", f"keep {seq}") for seq in range(1, 61)]

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> int:
        await pilot.press("slash", *"keep", "enter")
        await settle_page(app)
        feed = panel.query_one("#feed", OptionList)
        feed.scroll_to(y=0, animate=False)
        await settle_page(app)
        board["events"] = [
            _event(61, CODER.id, "note", "drop this"),
            _event(62, CODER.id, "note", "keep 62"),
            _event(63, CODER.id, "note", "drop that"),
        ]
        panel.refresh_data()
        await settle_page(app)
        return panel.unseen

    assert drive(size, go) == 1, "one line the filter shows came in below"


# --- review of #573, round 2 (the tester's #695) -------------------------------------------------


async def _hide_stream(pilot: Any, app: Host, panel: BoardPanel) -> None:
    """The Stream out of sight: below 120 columns, Work takes the column (``b``); wide, the
    reader covers it."""
    if panel._wide():
        panel.open_reader("tsk_0002")
    else:
        await pilot.press("b")
    await settle_page(app)


async def _show_stream(pilot: Any, app: Host, panel: BoardPanel) -> None:
    await pilot.press("escape" if panel._reading is not None else "b")
    await settle_page(app)
    await pilot.pause()


@SIZES
@pytest.mark.parametrize("scrolled_up", [False, True], ids=["following", "scrolled-up"])
def test_lines_that_come_in_while_the_stream_is_out_of_sight_are_shown_or_counted(
    board: dict[str, Any], size: tuple[int, int], scrolled_up: bool
) -> None:
    """(1): lines that came in while Work had the column were below the view when the Stream
    came back, with no "N new" — scroll_end on a hidden list does nothing. Following, the
    Stream catches up as it shows; scrolled up, the marker counts them."""
    board["events"] = [_event(seq, CODER.id, "note", f"line {seq}") for seq in range(1, 61)]

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> tuple[bool, int, str]:
        await _stream_in_view(pilot, app, panel)
        feed = panel.query_one("#feed", OptionList)
        if scrolled_up:
            feed.scroll_to(y=0, animate=False)
            await settle_page(app)
        await _hide_stream(pilot, app, panel)
        board["events"] = [_event(seq, CODER.id, "note", f"line {seq}") for seq in range(61, 66)]
        panel.refresh_data()
        await settle_page(app)
        await _show_stream(pilot, app, panel)
        return feed.scroll_y == feed.max_scroll_y, panel.unseen, str(feed.border_subtitle or "")

    at_end, unseen, marker = drive(size, go)
    if scrolled_up:
        assert not at_end and unseen == 5 and marker.startswith("↓ 5 new since ")
    else:
        assert at_end and unseen == 0 and not marker, "it caught up as it showed"


@SIZES
def test_the_new_count_waits_while_the_stream_is_out_of_sight_and_counts_as_it_shows(
    board: dict[str, Any], size: tuple[int, int]
) -> None:
    """The tester's #4510 (nits b, c) on F10's cap: it reads the feed's sizes, and out of sight
    they are the last laid out, not what it will show. So the count waits while Work has the
    column or the reader covers it, through a resize meanwhile too, and counts as the Stream
    shows again: the lines below the view, not every line that came."""
    board["events"] = [_event(1, CODER.id, "note", "line 1")]

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> dict[str, Any]:
        await _stream_in_view(pilot, app, panel)
        panel.action_toggle_autoscroll()  # off: the view stays where it is
        await settle_page(app)
        feed = panel.query_one("#feed", OptionList)
        seen: dict[str, Any] = {"fit": feed.max_scroll_y == 0}
        await _hide_stream(pilot, app, panel)
        board["events"] = [_event(seq, CODER.id, "note", f"line {seq}") for seq in range(2, 61)]
        panel.refresh_data()
        await settle_page(app)
        await pilot.resize_terminal(size[0], size[1] - 1)  # its recount waits too
        await settle_page(app)
        seen["out of sight"] = panel.unseen
        await _show_stream(pilot, app, panel)
        rows = feed.scrollable_content_region.height
        seen["shown"] = (feed.scroll_y, feed.option_count, rows, panel.unseen)
        seen["marker"] = str(feed.border_subtitle or "")
        return seen

    seen = drive(size, go)
    top, lines, rows, unseen = seen["shown"]
    assert seen["fit"], "the premise: a feed that fit"
    assert seen["out of sight"] == 59, "out of sight: every line that came, uncounted yet"
    assert top == 0 and lines == 60 and 1 < rows < 59, seen
    assert unseen == lines - rows, f"shown: the lines below the view ({rows} rows in view)"
    assert seen["marker"].startswith(f"↓ {lines - rows} new since "), seen["marker"]


@pytest.mark.parametrize("how", ["after-a-resize", "after-a-restart"])
def test_work_alone_fills_the_column_however_the_stream_was_left(
    board: dict[str, Any], how: str
) -> None:
    """(2): with the Stream showing, a resize wrote the side-by-side width cap (67 of 100), and
    ``b`` back to Work left it there; a restart on the Stream (remembered) was the same."""
    if how == "after-a-restart":
        from aisquare.core.state_file import update_state

        update_state(
            board_mod.VIEW_KEY + PROJECT.id, {"folds": ["done"], "filter": "", "pane": "stream"}
        )

    async def go(pilot: Any, app: Host, panel: BoardPanel) -> tuple[bool, int, int]:
        if how == "after-a-resize":
            await pilot.press("b")  # the Stream
            await settle_page(app)
            await pilot.resize_terminal(101, 30)
            await settle_page(app)
        on_stream = panel.query_one("#feedpane").display
        await pilot.press("b")  # back to Work
        await settle_page(app)
        await pilot.pause()
        return on_stream, panel.query_one("#board-side").outer_size.width, panel.size.width

    on_stream, side, room = drive((100, 30), go)
    assert on_stream, "the premise: the Stream had the column"
    assert side == room, f"Work {side} of {room}"
