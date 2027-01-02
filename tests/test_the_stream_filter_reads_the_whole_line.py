"""BF1 and BF12: the Stream's ``/`` filter reads the whole line, never the line as drawn, and its
title's "filter: N of M" stays true.

The B3 audit's shared risk: each B3 item quiets the Stream by leaving something out of a line as
drawn (a past day's date, a status chip, the author on a run's later lines, a task move's
title), and a filter that read the drawn line would then miss the line. The Stream draws each
line through one seam (``board.StreamFold``, worked out per line by ``BoardPanel._fold_of``) and
filters on the unfolded line (``board.stream_filter_text``). Each search below draws a fold
through that seam and still finds every line the fold leaves the word out of.

Through the real shell (a headless ``FleetApp``) on a real store in the test's scratch home: a
project, its sessions, tasks and Stream lines written as the board reads them.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import OptionList, TabbedContent

from aisquare.cli.ui import board as board_mod
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.board import BoardPanel
from aisquare.cli.ui.sidebar import ProjectSelected
from aisquare.core import event_time
from aisquare.core.store import store_session
from aisquare.models import ProjectInfo, TaskStatus, TeamEvent, TeamSession, TeamTask
from tests.test_ui_shell import Script, seed, settle
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script
from tests.ui_workers import settle_page

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

NOW = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
"""Noon, local: today's lines (minutes before it) and a past day's (days before it) never
straddle a local midnight, wherever the tests run."""
PAST = NOW - timedelta(days=3)
PAST_DAY = f"{PAST:%b} {PAST.day}" if PAST.year == NOW.year else f"{PAST:%Y-%m-%d}"
"""A past day as the Stream writes it, before its line's time: ``Nov 27``, and with its year
(``2026-12-29``) in the first days of the next one."""
PROJECT_ID = "prj_stream"
SIZE = (160, 40)

MANAGER = "ses_manager"
CODER = "ses_coder"
BLOCKED = "tsk_blocked"
DOING = "tsk_doing"


def _session(sid: str, role: str, label: str) -> TeamSession:
    return TeamSession(
        id=sid,
        project_id=PROJECT_ID,
        role=role,
        label=label,
        started_at=PAST - timedelta(hours=1),
        last_seen_at=NOW - timedelta(minutes=1),
        state="working",
    )


def _task(task_id: str, number: int, title: str, status: TaskStatus) -> TeamTask:
    return TeamTask(
        id=task_id,
        project_id=PROJECT_ID,
        number=number,
        key=f"task-{number}",
        title=title,
        status=status,
        created_at=PAST - timedelta(hours=1),
        updated_at=NOW - timedelta(minutes=30),
    )


def _line(
    n: int, session: str | None, kind: str, text: str, when: datetime, **extra: Any
) -> TeamEvent:
    return TeamEvent(
        id=f"evt_{n:03d}",
        project_id=PROJECT_ID,
        session_id=session,
        kind=kind,
        text=text,
        created_at=when,
        **extra,
    )


MINUTE = timedelta(minutes=1)
LINES = [
    # A past day: the manager adds both tasks, the coder claims one and hits a wall on it.
    _line(1, MANAGER, "task_added", "fix the login race", PAST, task_id=BLOCKED),
    _line(2, MANAGER, "task_added", "wire the auth", PAST + MINUTE, task_id=DOING),
    _line(3, CODER, "task_claimed", "fix the login race", PAST + 2 * MINUTE, task_id=BLOCKED),
    _line(4, CODER, "task_blocked", "fix the login race — no API key", PAST + 3 * MINUTE,
          task_id=BLOCKED),
    # Today: a run of the coder's (its later lines leave its name out, B2), the manager between.
    _line(5, CODER, "task_claimed", "wire the auth", NOW - 9 * MINUTE, task_id=DOING),
    _line(6, CODER, "note", "tokens refresh now", NOW - 8 * MINUTE),
    _line(7, CODER, "note", "tests pass", NOW - 7 * MINUTE),
    _line(8, MANAGER, "question", "staging or prod first?", NOW - 6 * MINUTE),
    _line(9, None, "note", "prod, after lunch", NOW - 5 * MINUTE),
]  # fmt: skip
CODERS = ["evt_003", "evt_004", "evt_005", "evt_006", "evt_007"]


@pytest.fixture
def stream(
    tmp_path: Path, script: Script, monkeypatch: pytest.MonkeyPatch
) -> Iterator[ProjectInfo]:
    """The project and its board, written to the store as hooks and the CLI write them; one
    clock for the whole test (a line's date and a card's age read NOW)."""
    (project,) = seed(tmp_path, (PROJECT_ID, "stream", None))
    with store_session() as store:
        store.upsert_session(_session(MANAGER, "manager", "manager"))
        store.upsert_session(_session(CODER, "coder", "coder-auth"))
        store.upsert_task(_task(BLOCKED, 1, "fix the login race", "blocked"))
        store.upsert_task(_task(DOING, 2, "wire the auth", "doing"))
        for line in LINES:
            store.add_team_event(line)
    monkeypatch.setattr(board_mod, "_now", lambda: NOW)
    monkeypatch.setattr(event_time, "_now", lambda: NOW)
    yield project


def _post(*lines: TeamEvent) -> None:
    with store_session() as store:
        for line in lines:
            store.add_team_event(line)


async def _board(pilot: Pilot[None]) -> BoardPanel:
    """The project's Board tab open in the shell, its Stream focused (where ``/`` goes)."""
    app = pilot.app
    assert isinstance(app, FleetApp)
    app.post_message(ProjectSelected(PROJECT_ID))
    await settle(app)
    app.query_one(f"#project-{PROJECT_ID}", TabbedContent).active = "tab-board"
    await settle(app)
    panel = app.query_one(BoardPanel)
    panel.query_one("#feed", OptionList).focus()
    await settle_page(app)
    return panel


async def _filter(pilot: Pilot[None], panel: BoardPanel, wanted: str) -> None:
    await pilot.press("slash", *wanted, "enter")
    await settle_page(pilot.app)
    assert panel.stream_filter == wanted


def _drawn(panel: BoardPanel) -> dict[str, str]:
    """Each Stream line the panel shows, as drawn: ``{event id: its text}``, in order."""
    feed = panel.query_one("#feed", OptionList)
    options = (feed.get_option_at_index(index) for index in range(feed.option_count))
    return {str(option.id): str(option.prompt) for option in options}


def _drive(fn: Callable[[Pilot[None]], Any]) -> Any:
    async def run() -> Any:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [], accounts=None)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await settle(app)
            return await fn(pilot)

    return asyncio.run(run())


def _folding(monkeypatch: pytest.MonkeyPatch, **folded: Any) -> None:
    """Every Stream line drawn with ``folded`` left out, as a B3 fold would draw it, through
    the drawn-line seam (``BoardPanel._fold_of``); B2's author fold kept beside it. rc has no
    such seam, and there these tests fail here."""
    real = BoardPanel._fold_of

    def fold(self: BoardPanel, event: TeamEvent) -> Any:
        return board_mod.StreamFold(**{**real(self, event).__dict__, **folded})

    monkeypatch.setattr(BoardPanel, "_fold_of", fold)


# --- BF1: a fold never hides a line from the filter ---------------------------------------------


@pytest.mark.parametrize(
    ("folded", "wanted", "found", "left_out"),
    [
        ({"author": True}, "coder", CODERS, "coder-auth"),
        ({"date": True}, PAST_DAY, ["evt_001", "evt_002", "evt_003", "evt_004"], PAST_DAY),
        ({"status": True}, "blocked", ["evt_001", "evt_003", "evt_004"], "⛔ blocked"),
        (
            {"title": (1, "fix the login race")},
            "login race",
            ["evt_001", "evt_003", "evt_004"],
            "login race",
        ),
    ],
    ids=["its-author", "a-past-day-s-date", "its-status-chip", "a-task-move-s-title"],
)
def test_the_filter_finds_every_line_whose_word_a_fold_leaves_out_as_drawn(
    stream: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
    folded: dict[str, Any],
    wanted: str,
    found: list[str],
    left_out: str,
) -> None:
    """The B3 audit's shared risk (BF1): each line drawn with a part left out, the author, a past
    day's date, the task's status chip or a task move's title, and ``/`` that part's word
    still finds every line it is on, and only those. The fold is real: no line shows the word.
    The author's case is also B2's own fold, on a run's later lines, with no simulated fold."""
    _folding(monkeypatch, **folded)

    async def go(pilot: Pilot[None]) -> tuple[dict[str, str], dict[str, str], str]:
        panel = await _board(pilot)
        whole = _drawn(panel)
        await _filter(pilot, panel, wanted)
        title = str(panel.query_one("#feed", OptionList).border_title)
        return whole, _drawn(panel), title

    whole, kept, title = _drive(go)

    assert list(whole) == [line.id for line in LINES], "every line, drawn"
    assert not [line for line in whole.values() if left_out in line], "the fold is drawn"
    assert list(kept) == found, f"/{wanted} finds the lines the word is on, folded or not"
    assert f"filter “{wanted}”: {len(found)} of {len(LINES)}" in title


def test_b2_s_own_fold_never_hides_a_run_s_later_lines_from_an_author_search(
    stream: ProjectInfo,
) -> None:
    """B2 leaves the author out of a run's later lines (no simulated fold here): ``/coder``
    still finds them, each run drawn again from the lines the filter keeps."""

    async def go(pilot: Pilot[None]) -> tuple[dict[str, str], dict[str, str]]:
        panel = await _board(pilot)
        whole = _drawn(panel)
        await _filter(pilot, panel, "coder")
        return whole, _drawn(panel)

    whole, kept = _drive(go)

    followers = [key for key in CODERS if "coder-auth" not in whole[key]]
    assert followers == ["evt_004", "evt_006", "evt_007"], "B2 leaves the name out of these"
    assert list(kept) == CODERS


def test_scrolled_up_under_an_author_filter_a_run_s_later_line_that_comes_in_is_counted(
    stream: ProjectInfo,
) -> None:
    """The ``↓ N new`` count under an author filter (#6644, NIT 3; #6646, MINOR 1): scrolled up
    with ``/coder`` kept, two of the coder's lines come in, each continuing its run, its name
    left out as drawn. Both are new, and both are counted: a filter that read the drawn line
    showed such a line and left it out of the count."""
    more = [
        _line(100 + n, CODER, "note", f"keep going {n}", NOW - timedelta(minutes=60 - n))
        for n in range(60)
    ]
    _post(*more)

    async def go(pilot: Pilot[None]) -> tuple[int, str, dict[str, str]]:
        panel = await _board(pilot)
        await _filter(pilot, panel, "coder")
        feed = panel.query_one("#feed", OptionList)
        feed.scroll_to(y=0, animate=False)
        await settle_page(pilot.app)
        _post(
            _line(200, CODER, "note", "one more", NOW - timedelta(minutes=2)),
            _line(201, CODER, "note", "and another", NOW - timedelta(minutes=1)),
        )
        panel.refresh_data()
        await settle_page(pilot.app)
        return panel.unseen, str(feed.border_subtitle or ""), _drawn(panel)

    unseen, marker, kept = _drive(go)

    assert "coder-auth" not in kept["evt_201"], "the second continues the run, its name left out"
    assert unseen == 2 and marker.startswith("↓ 2 new since "), (unseen, marker)


def test_a_kept_line_is_drawn_as_it_is_with_no_filter(stream: ProjectInfo) -> None:
    """A filter changes which lines the Stream shows, and where a run starts among them (B2),
    never how a line is drawn: each kept line is the line drawn with no filter, with its
    author named where its run now starts, and its task's ``#n`` in its title's place where
    it now continues a run of that task's moves (BF4): the line between the add and the claim
    is filtered out."""

    async def go(pilot: Pilot[None]) -> tuple[dict[str, str], dict[str, str]]:
        panel = await _board(pilot)
        whole = _drawn(panel)
        await _filter(pilot, panel, "login race")
        return whole, _drawn(panel)

    whole, kept = _drive(go)

    assert list(kept) == ["evt_001", "evt_003", "evt_004"]
    assert kept["evt_001"] == whole["evt_001"]
    assert whole["evt_003"].endswith("🤝 claimed  fix the login race"), "a run's first line"
    assert kept["evt_003"] == whole["evt_003"].removesuffix("fix the login race") + " #1 ", (
        "the claim continues the add's run now, as the filter draws it"
    )
    assert kept["evt_004"] == whole["evt_004"], "it follows the coder's claim, as with no filter"


# --- BF12: the filter's count stays true --------------------------------------------------------


def test_the_filter_s_count_follows_every_line_that_comes_in_and_every_one_the_cap_lets_go(
    stream: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6644 and #6646 (BF12): with ``/coder`` kept, the title said the count of the frame the
    filter was set in ("5 of 9") while lines came in and the cap let the oldest go. Now N is
    the lines it shows and M the lines the Stream holds, after every frame."""
    monkeypatch.setattr(BoardPanel, "FEED_LIMIT", 12)

    async def go(pilot: Pilot[None]) -> list[tuple[str, int, int]]:
        panel = await _board(pilot)
        feed = panel.query_one("#feed", OptionList)
        await _filter(pilot, panel, "coder")
        seen = [(str(feed.border_title), feed.option_count, len(panel._feed_order))]
        frames = [
            # Two of the coder's and one of the manager's: 12 held, 7 of them the coder's.
            [
                _line(10, CODER, "note", "one", NOW - timedelta(minutes=4)),
                _line(11, MANAGER, "note", "two", NOW - timedelta(minutes=3)),
                _line(12, CODER, "note", "three", NOW - timedelta(minutes=2)),
            ],
            # Three of the manager's: the cap lets the three oldest go, the coder's claim last.
            [
                _line(13, MANAGER, "note", "four", NOW - timedelta(minutes=1)),
                _line(14, MANAGER, "note", "five", NOW - timedelta(seconds=40)),
                _line(15, MANAGER, "note", "six", NOW - timedelta(seconds=30)),
            ],
            # One of the coder's and one of the manager's: its wall and its claim of today go.
            [
                _line(16, CODER, "note", "seven", NOW - timedelta(seconds=20)),
                _line(17, MANAGER, "note", "eight", NOW - timedelta(seconds=10)),
            ],
        ]
        for lines in frames:
            _post(*lines)
            panel.refresh_data()
            await settle_page(pilot.app)
            seen.append((str(feed.border_title), feed.option_count, len(panel._feed_order)))
        return seen

    seen = _drive(go)

    assert [(shown, held) for _title, shown, held in seen] == [(5, 9), (7, 12), (6, 12), (5, 12)]
    for title, shown, held in seen:
        assert f"filter “coder”: {shown} of {held} · Esc clears" in title, (title, shown, held)


def test_a_board_started_fresh_under_a_kept_filter_counts_the_lines_it_holds_now(
    stream: ProjectInfo,
) -> None:
    """BF12, the Start fresh path: the board's lines cleared under ``/coder`` kept, the Stream
    starts over (``BoardPanel.start_over``) and holds none, and its title says so ("0 of 0"),
    not the count before the clear ("5 of 9")."""

    async def go(pilot: Pilot[None]) -> tuple[str, str]:
        panel = await _board(pilot)
        feed = panel.query_one("#feed", OptionList)
        await _filter(pilot, panel, "coder")
        before = str(feed.border_title)
        with store_session() as store:
            store.reset_project(PROJECT_ID, apply=True)
        panel.start_over()
        await settle_page(pilot.app)
        return before, str(feed.border_title)

    before, after = _drive(go)

    assert "filter “coder”: 5 of 9" in before
    assert "filter “coder”: 0 of 0 · Esc clears" in after, after


# --- acceptance 4: the whole line is built only while a filter is set --------------------------


def _whole_lines_built(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The id of each line whose WHOLE line is built from here on: ``stream_line`` called with
    no ``fold=``, as the filter's ``stream_filter_text`` builds it (with silence mode's
    ``quiet=``, OA2). The drawn line names what it folds (``fold=``,
    ``BoardPanel._stream_prompt``; rc's ``follows=``) and is not counted."""
    built: list[str] = []
    real = board_mod.stream_line

    def counting(event: TeamEvent, *args: Any, **kwargs: Any) -> Any:
        if "fold" not in kwargs:
            built.append(event.id)
        return real(event, *args, **kwargs)

    monkeypatch.setattr(board_mod, "stream_line", counting)
    return built


@pytest.mark.parametrize(
    ("wanted", "built"),
    [("", []), ("coder", ["evt_020", "evt_021"])],
    ids=["no-filter", "a-filter"],
)
def test_a_line_that_comes_in_builds_its_whole_line_only_while_a_filter_is_set(
    stream: ProjectInfo, monkeypatch: pytest.MonkeyPatch, wanted: str, built: list[str]
) -> None:
    """Acceptance 4 (#775's review, NIT 1): with no filter, a line that comes in is drawn and
    no whole line is built for it (``_shows`` returns before building one); with one set, each
    line that comes in builds its own once, kept or not. A ``_shows`` that built the line
    before its no-filter return (the review's mutant 4) fails the first."""

    async def go(pilot: Pilot[None]) -> tuple[list[str], dict[str, str]]:
        panel = await _board(pilot)
        if wanted:
            await _filter(pilot, panel, wanted)
        whole = _whole_lines_built(monkeypatch)
        _post(
            _line(20, CODER, "note", "one more", NOW - 2 * MINUTE),
            _line(21, MANAGER, "note", "and another", NOW - MINUTE),
        )
        panel.refresh_data()
        await settle_page(pilot.app)
        return whole, _drawn(panel)

    whole, drawn = _drive(go)

    assert whole == built
    assert "evt_020" in drawn and ("evt_021" in drawn) is not bool(wanted), "the lines came in"
