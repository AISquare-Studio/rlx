"""BF2, BF3 and BF5: the Stream's first folds, drawn through BF1's seam (``board.StreamFold``).

- BF2 (the B3 audit's item 1): a past day's date on the first line of that day shown alone, and
  on the line at the top of the view; every line keeps its time. Select mode and the detail
  pane keep the full date.
- BF3 (item 2): a task's status chip on its latest line shown alone, in the muted tone. It says
  the task's status now, which the Work table keeps.
- BF5 (item 4): an added task's line drops "→ coder", its suggested role, not an addressee. A
  note or a question keeps its "→".

Each folds the line as DRAWN: the filter reads the whole line (``board.stream_filter_text``), so
``/`` finds every line it found before. Through the real shell (a headless ``FleetApp``) on a
real store in the test's scratch home, as in ``test_the_stream_filter_reads_the_whole_line``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from textual.content import Content
from textual.pilot import Pilot
from textual.widgets import OptionList, Static

from aisquare.cli import watch
from aisquare.cli.ui import board as board_mod
from aisquare.cli.ui.board import BoardPanel
from aisquare.core import event_time
from aisquare.core.store import store_session
from aisquare.models import TeamEvent
from tests.test_the_stream_filter_reads_the_whole_line import (
    CODER,
    MANAGER,
    NOW,
    PROJECT_ID,
    _board,
    _drawn,
    _drive,
    _filter,
    _line,
    _post,
    _session,
    _task,
)
from tests.test_ui_shell import Script, seed
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script
from tests.ui_workers import settle_page

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

DAY_A = NOW - timedelta(days=4)
DAY_B = NOW - timedelta(days=3)
MINUTE = timedelta(minutes=1)
BLOCKED, DOING, REVIEW = "tsk_blocked", "tsk_doing", "tsk_review"

LINES = [
    # Day A: the manager adds three tasks for a coder; the coder claims the first.
    _line(1, MANAGER, "task_added", "fix the login race", DAY_A, task_id=BLOCKED, to_role="coder"),
    _line(2, MANAGER, "task_added", "wire the auth", DAY_A + MINUTE, task_id=DOING,
          to_role="coder"),
    _line(3, MANAGER, "task_added", "add the retry", DAY_A + 2 * MINUTE, task_id=REVIEW,
          to_role="coder"),
    _line(4, CODER, "task_claimed", "fix the login race", DAY_A + 10 * MINUTE, task_id=BLOCKED),
    # Day B: the coder hits a wall on it, takes the retry and sends it to review; a question.
    _line(5, CODER, "task_blocked", "fix the login race — no API key", DAY_B, task_id=BLOCKED),
    _line(6, CODER, "task_claimed", "add the retry", DAY_B + 5 * MINUTE, task_id=REVIEW),
    _line(7, CODER, "task_review", "add the retry", DAY_B + 30 * MINUTE, task_id=REVIEW),
    _line(8, MANAGER, "question", "staging or prod first?", DAY_B + 40 * MINUTE,
          to_role="coder"),
    # Today.
    _line(9, CODER, "task_claimed", "wire the auth", NOW - 9 * MINUTE, task_id=DOING),
    _line(10, CODER, "note", "tokens refresh now", NOW - 8 * MINUTE),
    _line(11, MANAGER, "note", "ship it after lunch", NOW - 7 * MINUTE, to_role="coder"),
    _line(12, None, "note", "prod, after lunch", NOW - 5 * MINUTE),
]  # fmt: skip
DAY_A_LINES = ["evt_001", "evt_002", "evt_003", "evt_004"]
DAY_B_LINES = ["evt_005", "evt_006", "evt_007", "evt_008"]
TODAY = ["evt_009", "evt_010", "evt_011", "evt_012"]


def _date(when: datetime) -> str:
    """A past day as the Stream dates it (``Nov 29``), before its line's time."""
    return watch.clock(when).removesuffix(watch.clock(when, now=when)).strip()


def _seeded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lines: list[TeamEvent]) -> None:
    (_project,) = seed(tmp_path, (PROJECT_ID, "stream", None))
    with store_session() as store:
        store.upsert_session(_session(MANAGER, "manager", "manager"))
        store.upsert_session(_session(CODER, "coder", "coder-auth"))
        store.upsert_task(_task(BLOCKED, 1, "fix the login race", "blocked"))
        store.upsert_task(_task(DOING, 2, "wire the auth", "doing"))
        store.upsert_task(_task(REVIEW, 3, "add the retry", "review"))
        for line in lines:
            store.add_team_event(line)
    monkeypatch.setattr(board_mod, "_now", lambda: NOW)
    monkeypatch.setattr(event_time, "_now", lambda: NOW)


@pytest.fixture
def days(tmp_path: Path, script: Script, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Two past days and today, three tasks, as the board reads them."""
    _seeded(tmp_path, monkeypatch, LINES)
    yield


async def _whole(pilot: Pilot[None]) -> tuple[BoardPanel, dict[str, str]]:
    panel = await _board(pilot)
    return panel, _drawn(panel)


# --- BF2: a past day's date once ----------------------------------------------------------------


def test_a_past_day_is_dated_on_its_first_line_alone_and_every_line_keeps_its_time(
    days: None,
) -> None:
    """The B3 audit's item 1 (BF2): 8 of 12 lines carried a date. Now one per past day, on its
    first line; the day's later lines keep their time, the date's width left blank so they line
    up under it. Today's lines never carried one."""

    async def go(pilot: Pilot[None]) -> dict[str, str]:
        _panel, drawn = await _whole(pilot)
        return drawn

    drawn = _drive(go)

    for day, lines in ((DAY_A, DAY_A_LINES), (DAY_B, DAY_B_LINES)):
        dated = [key for key in lines if _date(day) in drawn[key]]
        assert dated == lines[:1], f"{_date(day)}: dated on {dated}"
        stamp = len(watch.clock(day))
        for key in lines[1:]:
            line = next(line for line in LINES if line.id == key)
            hours = watch.clock(line.created_at, now=line.created_at)
            assert drawn[key].startswith(" " * (stamp - len(hours)) + hours), drawn[key]
    assert not [key for key in TODAY if _date(DAY_A) in drawn[key] or _date(DAY_B) in drawn[key]]


def test_a_view_scrolled_to_the_middle_of_a_past_day_dates_the_line_at_its_top(
    tmp_path: Path, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BF2: scrolled into the middle of a long past day, the view says which day: the line at its
    top is dated, and dated no more once the view moves on."""
    long_day = [
        _line(n, CODER if n % 3 else MANAGER, "note", f"step {n}", DAY_B + n * MINUTE)
        for n in range(1, 61)
    ]
    _seeded(tmp_path, monkeypatch, long_day)
    date = _date(DAY_B)

    async def go(pilot: Pilot[None]) -> list[list[str]]:
        panel = await _board(pilot)
        feed = panel.query_one("#feed", OptionList)
        seen = []
        for y in (10, 20):
            feed.scroll_to(y=y, animate=False)
            await settle_page(pilot.app)
            assert int(feed.scroll_y) == y
            drawn = _drawn(panel)
            seen.append([key for key, line in drawn.items() if date in line])
        return seen

    at_10, at_20 = _drive(go)

    assert at_10 == ["evt_001", "evt_011"], "the day's first line, and the line at the top"
    assert at_20 == ["evt_001", "evt_021"], "the line that was at the top is folded again"


def test_a_filtered_view_dates_the_first_line_it_shows_of_each_past_day(days: None) -> None:
    """BF2: ``/retry`` hides each past day's first line; the first it shows of each is dated,
    and only that one."""

    async def go(pilot: Pilot[None]) -> dict[str, str]:
        panel = await _board(pilot)
        await _filter(pilot, panel, "retry")
        return _drawn(panel)

    drawn = _drive(go)

    assert list(drawn) == ["evt_003", "evt_006", "evt_007"]
    assert [key for key, line in drawn.items() if _date(DAY_A) in line] == ["evt_003"]
    assert [key for key, line in drawn.items() if _date(DAY_B) in line] == ["evt_006"]


def test_when_the_cap_lets_a_past_day_s_first_line_go_the_top_line_rule_dates_the_next(
    tmp_path: Path, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BF2 at the cap (``FEED_LIMIT``): the cap lets a past day's first line go, and the line
    it leaves first, at the top of the view, is dated in its place. The eviction leaves the
    date to the top-line rule, the one place the line can be seen."""
    monkeypatch.setattr(BoardPanel, "FEED_LIMIT", 4)
    _seeded(
        tmp_path,
        monkeypatch,
        [_line(n, CODER, "note", f"step {n}", DAY_B + n * MINUTE) for n in range(1, 5)],
    )
    date = _date(DAY_B)

    async def go(pilot: Pilot[None]) -> tuple[list[str], list[str]]:
        panel = await _board(pilot)
        first = [key for key, line in _drawn(panel).items() if date in line]
        _post(_line(5, CODER, "note", "step 5", DAY_B + 5 * MINUTE))
        panel.refresh_data()
        await settle_page(pilot.app)
        return first, [key for key, line in _drawn(panel).items() if date in line]

    first, later = _drive(go)

    assert first == ["evt_001"]
    assert later == ["evt_002"], "the cap let evt_001 go: the line now at the top is dated"


def test_select_mode_and_the_detail_keep_every_line_s_full_date(days: None) -> None:
    """BF2 folds the Stream's lines alone: select mode's copy and a line's detail say its date."""

    async def go(pilot: Pilot[None]) -> tuple[str, str, str]:
        panel = await _board(pilot)
        feed = panel.query_one("#feed", OptionList)
        drawn = _drawn(panel)
        feed.highlighted = list(drawn).index("evt_007")
        await pilot.press("enter")
        await settle_page(pilot.app)
        detail = panel.detail_text
        await pilot.press("v")
        await settle_page(pilot.app)
        copy = str(panel.query_one("#feedstatic", Static).visual)
        await pilot.press("v")
        await settle_page(pilot.app)
        return drawn["evt_007"], detail, copy

    line, detail, copy = _drive(go)

    assert _date(DAY_B) not in line, "the Stream's line folds its date"
    assert f"at {watch.clock(DAY_B + 30 * MINUTE, seconds=True)} " in detail, detail
    rows = copy.splitlines()
    for key in (*DAY_A_LINES, *DAY_B_LINES):
        line = next(line for line in LINES if line.id == key)
        assert any(row.startswith(watch.clock(line.created_at)) for row in rows), key


# --- BF3: a task's status on its latest line, muted ---------------------------------------------


def _chip(prompt: Content, text: str) -> str | None:
    """The style of the span that draws ``text`` in ``prompt``, or ``None`` when none does."""
    plain = prompt.plain
    at = plain.find(text)
    if at < 0:
        return None
    return " ".join(
        str(span.style) for span in prompt.spans if span.start <= at and span.end >= at + len(text)
    )


def test_a_task_s_status_chip_is_on_its_latest_line_alone_in_the_muted_tone(days: None) -> None:
    """The B3 audit's item 2 (BF3): every line about a task carried its status now, a red
    ``⛔ blocked`` on lines about a card that is only waiting among them. Now its latest line
    alone, in the muted tone: no red, no bold."""

    async def go(pilot: Pilot[None]) -> dict[str, Content]:
        panel = await _board(pilot)
        feed = panel.query_one("#feed", OptionList)
        options = (feed.get_option_at_index(i) for i in range(feed.option_count))
        return {str(option.id): option.prompt for option in options}  # type: ignore[misc]

    prompts = _drive(go)

    chips = {
        key: word
        for key, prompt in prompts.items()
        for word in ("⛔ blocked", "👀 review", "▶ doing")
        if word in prompt.plain
    }
    assert chips == {"evt_005": "⛔ blocked", "evt_007": "👀 review", "evt_009": "▶ doing"}
    for key, word in chips.items():
        style = _chip(prompts[key], word)
        assert style is not None and "muted" in style, (key, style)
        assert "bold" not in style and "error" not in style and "tint" not in style, (key, style)


def test_a_task_s_chip_moves_to_the_newer_line_about_it_that_comes_in(days: None) -> None:
    """BF3: the chip is on the task's latest line shown; a newer one comes in and takes it."""

    async def go(pilot: Pilot[None]) -> tuple[dict[str, str], dict[str, str]]:
        panel = await _board(pilot)
        before = _drawn(panel)
        _post(_line(13, CODER, "note", "the key is here", NOW - MINUTE, task_id=BLOCKED))
        panel.refresh_data()
        await settle_page(pilot.app)
        return before, _drawn(panel)

    before, after = _drive(go)

    assert "⛔ blocked" in before["evt_005"]
    assert "⛔ blocked" not in after["evt_005"] and "⛔ blocked" in after["evt_013"]
    assert [key for key, line in after.items() if "⛔ blocked" in line] == ["evt_013"]


# --- BF5: no arrow on an added task's line ------------------------------------------------------


def test_an_added_task_s_line_drops_its_role_and_a_note_or_a_question_keeps_its_arrow(
    days: None,
) -> None:
    """The B3 audit's item 4 (BF5): "→ coder" on an added task is its suggested role, not an
    addressee. It goes from the line (its detail keeps it); a question and a note addressed to
    the coder keep their "→ coder"."""

    async def go(pilot: Pilot[None]) -> tuple[dict[str, str], str]:
        panel = await _board(pilot)
        drawn = _drawn(panel)
        feed = panel.query_one("#feed", OptionList)
        feed.highlighted = list(drawn).index("evt_001")
        await pilot.press("enter")
        await settle_page(pilot.app)
        return drawn, panel.detail_text

    drawn, detail = _drive(go)

    assert [key for key, line in drawn.items() if "→ coder" in line] == ["evt_008", "evt_011"]
    assert "addressed to: coder" in detail, "the detail keeps the role"


# --- the filter still finds what each fold leaves out -------------------------------------------


@pytest.mark.parametrize(
    ("wanted", "found", "unsaid"),
    [
        # A past day's later lines: no date.
        (_date(DAY_B), DAY_B_LINES, ["evt_006", "evt_007", "evt_008"]),
        # The blocked task's earlier lines: no chip.
        ("blocked", ["evt_001", "evt_004", "evt_005"], ["evt_001", "evt_004"]),
        ("review", ["evt_003", "evt_006", "evt_007"], ["evt_003", "evt_006"]),
        # The added tasks' lines: no "→ coder" (and B2's runs, no author, as before).
        (
            "coder",
            [*DAY_A_LINES, *DAY_B_LINES, "evt_009", "evt_010", "evt_011"],
            ["evt_001", "evt_002", "evt_003", "evt_006", "evt_007", "evt_010"],
        ),
    ],
    ids=["a-past-day-s-date", "blocked", "review", "coder"],
)
def test_the_filter_finds_every_line_it_found_before_the_folds(
    days: None, wanted: str, found: list[str], unsaid: list[str]
) -> None:
    """Acceptance 2: ``/`` finds the same lines as before BF2, BF3 and BF5, each whole line that
    holds the word, and some of them no longer draw it: a past day's later lines (no date), a
    task's earlier lines (no chip), an added task's line (no "→ coder")."""

    async def go(pilot: Pilot[None]) -> tuple[dict[str, str], dict[str, str], list[str]]:
        panel = await _board(pilot)
        whole = {
            event_id: board_mod.stream_filter_text(
                panel._events_by_id[event_id], panel._roles, panel._names, panel._statuses
            )
            for event_id in panel._feed_order
        }
        drawn = _drawn(panel)
        await _filter(pilot, panel, wanted)
        return whole, drawn, list(_drawn(panel))

    whole, drawn, kept = _drive(go)

    assert kept == found
    assert kept == [key for key, line in whole.items() if wanted.casefold() in line.casefold()]
    assert [key for key in kept if wanted.casefold() not in drawn[key].casefold()] == unsaid, (
        "the folds leave the word out of these, and the filter still finds them"
    )
