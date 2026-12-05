"""BF4 (task #42, the B3 audit's item 3): a run of one task's moves says its title once.

A task's moves (added, claimed, sent to review, bounced back, finished...) each carried the
task's title as their text: one title on six Stream lines, and on six of the reader's twelve
history lines under a heading that already names it. Now, in the Stream, the first line of a
run of one task's moves says the title and each later line a ``#n`` chip IN ITS PLACE, never
beside it (the audit's relax principle: no token added to a line that keeps its title); the
reader's history says a move without the title (``🤝 claimed``, ``📤 sent to review — <note>``).

The audit's shared risk: ``/`` on a task's title still finds its later moves, which no longer
draw it (BF1: the filter reads the whole line).

Through the real shell (a headless ``FleetApp``) on a real store in the test's scratch home: the
tasks, sessions and lines written as the board reads them, one of the tasks closed, so the board
does not read it while Done is folded and learns its number from the lines' read (``heads``).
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
from aisquare.services import team as team_service
from tests.test_ui_shell import Script, seed, settle
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script
from tests.ui_workers import settle_page

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

NOW = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
"""Noon, local: every line is today's, minutes before it, and no run straddles a midnight."""
PROJECT_ID = "prj_runs"
SIZE = (160, 40)

CODER = "ses_coder"
REVIEWER = "ses_reviewer"
RETRY = "tsk_retry"
RETRY_TITLE = "Retry flaky provider calls"
LOCKFILE = "tsk_lockfile"
LOCKFILE_TITLE = "Bump the lockfile"
GONE = "tsk_gone"
"""A task a line names that the board no longer has."""


def _session(sid: str, role: str, label: str) -> TeamSession:
    return TeamSession(
        id=sid,
        project_id=PROJECT_ID,
        role=role,
        label=label,
        started_at=NOW - timedelta(hours=1),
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
        created_at=NOW - timedelta(hours=1),
        updated_at=NOW - timedelta(minutes=30),
    )


def _line(n: int, session: str, kind: str, text: str, task_id: str | None) -> TeamEvent:
    return TeamEvent(
        id=f"evt_{n:03d}",
        project_id=PROJECT_ID,
        session_id=session,
        kind=kind,
        text=text,
        task_id=task_id,
        created_at=NOW - timedelta(minutes=30 - n),
    )


LINES = [
    _line(1, CODER, "task_added", RETRY_TITLE, RETRY),
    _line(2, CODER, "task_claimed", RETRY_TITLE, RETRY),
    _line(3, CODER, "task_review", f"{RETRY_TITLE} — tests pass", RETRY),
    # Another author: the run is the task's, its author named again (B2).
    _line(4, REVIEWER, "task_reopened", f"{RETRY_TITLE} — flaky on CI", RETRY),
    # A note about the task is no move: it says its own text, and the run begins again after.
    _line(5, CODER, "note", "the retry cap is 3", RETRY),
    _line(6, CODER, "task_claimed", RETRY_TITLE, RETRY),
    _line(7, CODER, "task_added", LOCKFILE_TITLE, LOCKFILE),
    _line(8, CODER, "task_done", f"{LOCKFILE_TITLE} — merged", LOCKFILE),
    _line(9, CODER, "task_released", f"{RETRY_TITLE} (session pruned)", RETRY),
]
TITLED = {
    "evt_001": RETRY_TITLE,
    "evt_006": RETRY_TITLE,
    "evt_007": LOCKFILE_TITLE,
    "evt_009": f"{RETRY_TITLE} (session pruned)",
}
"""Each line that begins a run of its task's moves, and how its text ends: the title said."""
NUMBERED = {
    "evt_002": " #1 ",
    "evt_003": " #1  — tests pass",
    "evt_004": " #1  — flaky on CI",
    "evt_008": " #2  — merged",
}
"""Each line that continues a run, and how it ends: the task's number in the title's place."""


@pytest.fixture
def runs(tmp_path: Path, script: Script, monkeypatch: pytest.MonkeyPatch) -> Iterator[ProjectInfo]:
    """The project's board in the store as hooks and the CLI write it, the lockfile task done
    (unread while Done is folded); one clock for the whole test."""
    (project,) = seed(tmp_path, (PROJECT_ID, "runs", None))
    with store_session() as store:
        store.upsert_session(_session(CODER, "coder", "coder-auth"))
        store.upsert_session(_session(REVIEWER, "reviewer", "reviewer"))
        store.upsert_task(_task(RETRY, 1, RETRY_TITLE, "doing"))
        store.upsert_task(_task(LOCKFILE, 2, LOCKFILE_TITLE, "done"))
        for line in LINES:
            store.add_team_event(line)
    monkeypatch.setattr(board_mod, "_now", lambda: NOW)
    monkeypatch.setattr(event_time, "_now", lambda: NOW)
    yield project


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
    assert "done" in panel.folds, "Done folded: the lockfile task is not read"
    return panel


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


def _says_its_title(line: str, ends: str) -> None:
    assert line.endswith(ends), f"its title said: {line!r}"
    assert " #1 " not in line and " #2 " not in line, f"no number beside the title: {line!r}"


def _says_its_number(line: str, ends: str) -> None:
    assert line.endswith(ends), f"its number in the title's place: {line!r}"
    assert RETRY_TITLE not in line and LOCKFILE_TITLE not in line, f"no title: {line!r}"


# --- the Stream ----------------------------------------------------------------------------------


def test_a_run_s_first_move_says_the_title_and_its_later_moves_the_number_alone(
    runs: ProjectInfo,
) -> None:
    """The acceptance's first half: on a run's second and later task moves a ``#n`` chip
    REPLACES the title, never sits beside one; the run's first line keeps it. A run is one
    task's moves shown one after another on one day: another author's move continues it, a note
    about the task between moves ends it. The done task's number the board did not read with
    its tasks (Done folded) comes with the lines' read. A line that comes in later continues a
    run the same way."""

    async def go(pilot: Pilot[None]) -> tuple[dict[str, str], dict[str, str]]:
        panel = await _board(pilot)
        first = _drawn(panel)
        with store_session() as store:
            store.add_team_event(
                _line(10, CODER, "task_reopened", f"{LOCKFILE_TITLE} — CI red", LOCKFILE)
            )
            store.add_team_event(_line(11, CODER, "task_claimed", LOCKFILE_TITLE, LOCKFILE))
        panel.refresh_data()
        await settle_page(pilot.app)
        return first, _drawn(panel)

    first, later = _drive(go)

    assert list(first) == [line.id for line in LINES]
    for event_id, ends in TITLED.items():
        _says_its_title(first[event_id], ends)
    for event_id, ends in NUMBERED.items():
        _says_its_number(first[event_id], ends)
    assert first["evt_005"].endswith("the retry cap is 3"), first["evt_005"]
    assert "reviewer" in first["evt_004"], "another author's move names its author"
    _says_its_title(later["evt_010"], f"{LOCKFILE_TITLE} — CI red")
    _says_its_number(later["evt_011"], " #2 ")


def test_the_filter_finds_a_task_s_later_moves_by_its_title(runs: ProjectInfo) -> None:
    """The acceptance's second half (the audit's shared risk): ``/`` on words of a task's title
    finds every move of it, those that draw its number in the title's place among them, and
    only those. The lines it keeps run on the task: the claim after the note draws the number
    too, as the note is filtered out."""

    async def go(pilot: Pilot[None]) -> tuple[dict[str, str], dict[str, str], str]:
        panel = await _board(pilot)
        whole = _drawn(panel)
        await pilot.press("slash", *"provider calls", "enter")
        await settle_page(pilot.app)
        assert panel.stream_filter == "provider calls"
        title = str(panel.query_one("#feed", OptionList).border_title)
        return whole, _drawn(panel), title

    whole, kept, title = _drive(go)

    assert [event_id for event_id, line in whole.items() if RETRY_TITLE not in line] == [
        "evt_002",
        "evt_003",
        "evt_004",
        "evt_005",
        "evt_007",
        "evt_008",
    ], "the title not drawn on its later moves"
    assert list(kept) == ["evt_001", "evt_002", "evt_003", "evt_004", "evt_006", "evt_009"]
    assert "filter “provider calls”: 6 of 9" in title, title
    _says_its_title(kept["evt_001"], RETRY_TITLE)
    for event_id in ("evt_002", "evt_003", "evt_004"):
        _says_its_number(kept[event_id], NUMBERED[event_id])
    _says_its_number(kept["evt_006"], " #1 ")
    _says_its_number(kept["evt_009"], " #1  (session pruned)")


def test_the_line_the_cap_leaves_first_says_its_task_s_title(
    runs: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Stream keeps its newest ``FEED_LIMIT`` lines: when a run's first line goes, the line
    left first says the title, as it names its author (B2). Nothing above it says it."""
    monkeypatch.setattr(BoardPanel, "FEED_LIMIT", len(LINES) - 1)

    async def go(pilot: Pilot[None]) -> dict[str, str]:
        return _drawn(await _board(pilot))

    drawn = _drive(go)

    assert next(iter(drawn)) == "evt_002", list(drawn)
    _says_its_title(drawn["evt_002"], RETRY_TITLE)
    assert "coder-auth" in drawn["evt_002"], drawn["evt_002"]
    _says_its_number(drawn["evt_003"], NUMBERED["evt_003"])


def test_a_line_written_under_an_earlier_title_is_drawn_whole() -> None:
    """A run's later line whose text does not begin with the task's title now (one written
    before a rename) says its text whole: no ``#n`` beside a title, nothing cut that is not the
    title."""
    event = _line(3, CODER, "task_review", "Retry provider calls — tests pass", RETRY)
    roles = {CODER: "coder"}
    fold = board_mod.StreamFold(author=True, title=(1, RETRY_TITLE))

    drawn = board_mod.stream_line(event, roles, {CODER: "coder-auth"}, fold=fold).plain

    assert drawn.endswith("📤 sent to review  Retry provider calls — tests pass"), drawn
    assert "#1" not in drawn, drawn


def test_the_number_is_drawn_in_the_neutral_chip() -> None:
    """The ``#n`` is a chip in the theme's neutral chip colours (``chip_style``), quiet as the
    status chip is: nothing a reader takes for a warning."""
    event = _line(3, CODER, "task_review", f"{RETRY_TITLE} — tests pass", RETRY)
    fold = board_mod.StreamFold(author=True, title=(1, RETRY_TITLE))

    drawn = board_mod.stream_line(event, {CODER: "coder"}, {CODER: "coder-auth"}, fold=fold)

    start = drawn.plain.index(" #1 ")
    styles = {str(span.style) for span in drawn.spans if span.start == start}
    assert styles == {board_mod.chip_style("")}, styles
    assert drawn.plain.endswith(" #1  — tests pass"), drawn.plain


# --- the reader ----------------------------------------------------------------------------------


def test_the_reader_s_history_says_a_move_without_the_title_its_heading_says(
    runs: ProjectInfo,
) -> None:
    """The reader's heading names the task: its history says each move without the title
    (``🤝 claimed``, ``📤 sent to review — tests pass``), a note about it its own text."""

    async def go(pilot: Pilot[None]) -> str:
        panel = await _board(pilot)
        panel.open_reader(RETRY)
        await settle_page(pilot.app)
        return panel.reader_text

    text = _drive(go)

    heading, _, history = text.partition("\nhistory\n")
    assert heading.startswith(f"{RETRY_TITLE}\n#1 · doing"), heading
    assert RETRY_TITLE not in history, history
    said = [line.split("  ", 1)[1].split(" ", 2)[2] for line in history.splitlines()]
    assert said == [
        "📌 added",
        "🤝 claimed",
        "📤 sent to review — tests pass",
        "↩️ bounced back — flaky on CI",
        "💬 noted: the retry cap is 3",
        "🤝 claimed",
        "🔓 released (session pruned)",
    ], history


# --- the read ------------------------------------------------------------------------------------


def test_the_board_s_read_says_the_number_of_each_task_a_move_names_and_it_does_not_hold(
    runs: ProjectInfo,
) -> None:
    """``board_read``'s ``heads`` (#44's paged read): asked with ``known_heads``, the number and
    title of each task the task moves read name (the lines a run is made of) that the read did
    not hold and the board does not hold; one the board no longer has, no number, so the board
    holds it too and never asks again. A task only a note names, or only an earlier line the
    board passes (``task_ids``), is not asked for. Not asked, none."""
    with store_session() as store:
        store.add_team_event(_line(10, CODER, "task_released", "Old task (session pruned)", GONE))
        store.add_team_event(_line(11, CODER, "note", "the docs build is slow", "tsk_noted"))

    def read(**changes: Any) -> dict[str, tuple[int | None, str]]:
        kwargs: dict[str, Any] = {
            "project": runs,
            "closed": False,
            "sessions": (),
            "task_ids": {"tsk_earlier"},
            "exclude_kinds": team_service.CAPTAIN_AUDIT_KINDS,
        }
        return team_service.board_read(**{**kwargs, **changes}).heads

    assert read(known_heads=()) == {LOCKFILE: (2, LOCKFILE_TITLE), GONE: (None, "")}
    assert read(known_heads={LOCKFILE}) == {GONE: (None, "")}
    assert read(known_heads={LOCKFILE, GONE}) == {}
    assert read() == {}, "not asked for: none read"
    assert read(closed=True, known_heads=()) == {GONE: (None, "")}, "the done task read whole"
