"""The Board's next folds (BF8-BF11, task #42): what the Board said more than once, or loudly.

From the B3 audit (``b3-audit.md``, items 7 and 8, read under the relax principle) and the hub's
two small calls (a) and (e):

- BF8: the needs-you lane's heading says what a row's key does, once; no row says it again
  (``tests/test_session_failures_need_you.py`` draws the rows at 100, 80 and 70 columns).
- BF9: the task reader's header leaves out the task's key (its title's slug: the title said
  again) and says a claim's lease only while it is ahead.
- BF10: a "sent to review" line no longer leads with 👀, the reviewer's own icon: in a coder's
  run its author is left out, and the line read as the reviewer's.
- BF11: done draws dimmer than doing in Work, in the theme's colours, in every theme.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from rich.style import Style as RichStyle
from textual._ansi_theme import ALABASTER, MONOKAI
from textual.color import Color
from textual.geometry import Region
from textual.theme import BUILTIN_THEMES, Theme
from textual.widgets import DataTable

from aisquare.cli import watch
from aisquare.cli.ui import board as board_mod
from aisquare.cli.ui.board import STATUS_ICONS, BoardPanel, StreamFold
from aisquare.cli.ui.sidebar import CUSTOM_ROLE_ICON, ROLE_ICON
from aisquare.cli.ui.theme import (
    FADED_TEXT_CONTRAST,
    GROUNDS,
    RLX_THEME,
    TEXT_CONTRAST,
    contrast_ratio,
    drawn_ink,
    faded,
)
from aisquare.core import event_time
from aisquare.models import ProjectInfo, TaskStatus, TeamEvent, TeamSession, TeamTask
from aisquare.services import team as team_service
from tests.ui_workers import settle_page

NOW = datetime(2026, 12, 3, 15, 0, tzinfo=UTC)
PROJECT = ProjectInfo(id="prj_folds", root=Path("/tmp/folds-project"))
THEMES: dict[str, Theme] = {**BUILTIN_THEMES, RLX_THEME.name: RLX_THEME}
"""Every theme ``t`` offers: Textual's built-ins and rlx."""
TERMINALS = sorted(name for name, theme in THEMES.items() if theme.ansi)
"""The themes of the terminal's own ANSI colours, whose ratios nobody knows."""
READABLE = sorted(set(THEMES) - set(TERMINALS))


def _session(sid: str, role: str) -> TeamSession:
    return TeamSession(
        id=sid,
        project_id=PROJECT.id,
        role=role,
        label=sid.removeprefix("ses_"),
        started_at=NOW - timedelta(hours=1),
        last_seen_at=NOW - timedelta(minutes=1),
        state="working",
    )


CODER = _session("ses_coder", "coder")
REVIEWER = _session("ses_reviewer", "reviewer")


def _task(number: int, status: TaskStatus, **changes: Any) -> TeamTask:
    task = TeamTask(
        id=f"tsk_{number:08d}",
        project_id=PROJECT.id,
        number=number,
        key=f"retry-flaky-provider-calls-{number}",
        title=f"Retry flaky provider calls {number}",
        status=status,
        role="coder",
        claimed_by=CODER.id if status in ("doing", "review", "blocked") else None,
        created_at=NOW - timedelta(hours=2),
        updated_at=NOW - timedelta(minutes=number),
    )
    return task.model_copy(update=changes)


# --- BF9: the reader's header ---------------------------------------------------------------------


def test_the_reader_s_header_leaves_out_the_key_the_title_already_says() -> None:
    """The key is the title's slug, for an idempotent re-add (``task show`` prints it): in the
    reader, under the title, it said the title again (the B3 audit's item 8)."""
    task = _task(3, "review", claim_expires_at=NOW + timedelta(minutes=20))

    header = watch._task_detail(task, {}, {CODER.id: "coder"}, now=NOW).plain

    title, facts = header.splitlines()[:2]
    assert title == task.title
    assert "key=" not in header and task.key not in header, header
    assert facts.startswith(f"#3 · review · {task.id} · claimed by coder"), facts
    assert facts.endswith(" · for coder"), facts


@pytest.mark.parametrize(
    ("lease", "said"),
    [
        (timedelta(minutes=20), True),
        (timedelta(seconds=1), True),
        (timedelta(0), False),
        (-timedelta(minutes=1), False),
        (-timedelta(days=4), False),
        (None, False),
    ],
    ids=["20 min ahead", "a second ahead", "now", "a minute past", "days past", "none"],
)
def test_a_lease_is_said_only_while_it_is_ahead(lease: timedelta | None, said: bool) -> None:
    """A lapsed lease bound nothing, and "lease until Nov 29 10:39" days later read as a claim
    still held (the B3 audit's item 8)."""
    expires = None if lease is None else NOW + lease
    task = _task(3, "doing", claim_expires_at=expires)

    header = watch._task_detail(task, {}, {CODER.id: "coder"}, now=NOW).plain

    assert ("lease until" in header) is said, header
    if said:
        assert expires is not None
        assert f"(lease until {watch.clock(expires, now=NOW)})" in header


def test_the_board_s_reader_says_neither_a_lapsed_lease_nor_the_key(scripted: Any) -> None:
    """Through the Board's own reader (Enter on a Work row), on its clock (``board._now``)."""
    lapsed = scripted["tasks"][0]
    assert lapsed.claim_expires_at is not None and lapsed.claim_expires_at < NOW

    async def run() -> str:
        app = watch._build_app_class(3600.0, PROJECT)()
        async with app.run_test(size=(140, 40)):
            await settle_page(app)
            panel: BoardPanel = app.query_one(BoardPanel)
            panel.open_reader(lapsed.id)
            await settle_page(app)
            return panel.reader_text

    text = asyncio.run(run())
    assert text.startswith(f"{lapsed.title}\n#{lapsed.number} · doing"), text
    assert "lease until" not in text and "key=" not in text, text


# --- BF10: "sent to review" in its author's voice -------------------------------------------------

AUTHOR_ICONS = frozenset({*ROLE_ICON.values(), CUSTOM_ROLE_ICON, "⌨️"})
"""Every icon a line's author is drawn with: a role's, a role the table does not know, and the
person's (``watch._who``)."""


def test_no_kind_s_mark_is_an_author_s_icon() -> None:
    """A line that continues its author's run leaves the author out (B2), so its kind's mark is
    the first on it: no kind may be marked with an author's icon. "sent to review" was 👀, the
    reviewer's (small call a, #6646's NIT-2)."""
    marks = {kind: emoji for kind, (emoji, _verb) in watch._KIND_VERB.items()}
    clash = {kind: emoji for kind, emoji in marks.items() if emoji in AUTHOR_ICONS}
    assert not clash, clash


def _sent_to_review() -> TeamEvent:
    return TeamEvent(
        seq=2,
        id="evt_2",
        project_id=PROJECT.id,
        session_id=CODER.id,
        kind="task_review",
        text="Retry flaky provider calls 3 — tests pass",
        task_id="tsk_00000003",
        created_at=NOW,
    )


def _first_mark(line: str, clock: str) -> str:
    """The first mark on a line after its time: what the eye takes for its author."""
    rest = line.removeprefix(clock).strip()
    return rest.split()[0]


def test_a_coder_s_sent_to_review_line_in_its_run_leads_with_no_reviewer_s_icon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In a coder's run, its "sent to review" line: the Stream's (asq and ``board -w``) and the
    select view's (``watch.feed_line``). Its first mark is the kind's, and no author's. Both
    read "today" from the test's clock, as its own ``clock`` does: on another day they put the
    date before the mark."""
    monkeypatch.setattr(event_time, "_now", lambda: NOW)
    event = _sent_to_review()
    roles = {CODER.id: "coder", REVIEWER.id: "reviewer"}
    clock = watch.clock(event.created_at, now=NOW)
    run = StreamFold(author=True)
    stream = board_mod.stream_line(event, roles, {CODER.id: "coder"}, fold=run).plain
    selected = watch.feed_line(event, roles, {CODER.id: "coder"}, follows=True).plain

    for line in (stream, selected):
        assert "coder" not in line.split("sent to review")[0], f"the author left out: {line}"
        mark = _first_mark(line, clock)
        assert mark not in AUTHOR_ICONS, f"{mark} is an author's icon: {line!r}"
        assert mark == watch._KIND_VERB["task_review"][0], line


# --- BF11: done dimmer than doing -----------------------------------------------------------------


def _terminal(theme: Theme) -> Any:
    """The ANSI theme Textual draws a Rich colour name through under ``theme``
    (``App.ansi_theme``)."""
    return MONOKAI if theme.dark else ALABASTER


def _inks(theme: Theme) -> dict[str, list[Color]]:
    """Doing's and done's ink in Work under ``theme``, on each of its grounds, as drawn."""
    styles = board_mod.work_icon_styles(theme, _terminal(theme))
    colours = theme.to_color_system().generate()
    foreground = Color.parse(colours["foreground"])
    return {
        status: [
            drawn_ink(styles[status], _terminal(theme), foreground, Color.parse(colours[ground]))
            for ground in GROUNDS
        ]
        for status in ("doing", "done")
    }


@pytest.mark.parametrize("name", READABLE)
def test_done_is_dimmer_than_doing_and_still_read_in_every_theme(name: str) -> None:
    """Small call (e), #6769: done and doing shared one green, only ▶ and ✓ told them apart.
    Done is now doing's ink dimmed toward the theme's ground, on each of the theme's grounds:
    less contrast than doing, still 3:1 at rest and on the faded side; doing reads at 4.5:1."""
    theme = THEMES[name]
    colours = theme.to_color_system().generate()
    inks = _inks(theme)
    for ground_name, doing, done in zip(GROUNDS, inks["doing"], inks["done"], strict=True):
        ground = Color.parse(colours[ground_name])
        doing_ratio, done_ratio = contrast_ratio(doing, ground), contrast_ratio(done, ground)
        where = f"{name} on {ground_name}: doing {doing_ratio:.2f}, done {done_ratio:.2f}"
        assert done_ratio < doing_ratio, where
        assert doing_ratio >= TEXT_CONTRAST, where
        assert done_ratio >= FADED_TEXT_CONTRAST, where
        assert contrast_ratio(faded(done, ground), ground) >= FADED_TEXT_CONTRAST, where


@pytest.mark.parametrize("name", TERMINALS)
def test_under_the_terminal_s_own_colours_done_is_doing_s_green_drawn_faint(name: str) -> None:
    """A theme of the terminal's ANSI colours: nobody knows their ratios, so the terminal draws
    both, doing in its green and done in its green, faint."""
    doing, done = (RichStyle.parse(STATUS_ICONS[status][1]) for status in ("doing", "done"))
    assert doing.color == done.color and doing.color is not None
    assert done.dim and not doing.dim
    assert board_mod.work_icon_styles(THEMES[name], _terminal(THEMES[name])) == {}


# --- BF11, as Work draws it -----------------------------------------------------------------------


@pytest.fixture
def scripted(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The tick's read handed in, as tests/test_board_colours.py scripts it: no store, no tmux.
    A task doing (its lease lapsed), one done, one dropped."""
    tasks = [
        _task(1, "doing", claim_expires_at=NOW - timedelta(minutes=5)),
        _task(2, "done"),
        _task(3, "dropped"),
    ]
    sessions = [CODER, REVIEWER]

    def board_read(**_kwargs: Any) -> team_service.BoardRead:
        statuses: dict[str, str] = {task.id: task.status for task in tasks}
        return team_service.BoardRead(PROJECT, sessions, tasks, [], {}, {}, statuses, {})

    monkeypatch.setattr(team_service, "board_read", board_read)
    monkeypatch.setattr(board_mod, "_now", lambda: NOW)
    monkeypatch.setattr(event_time, "_now", lambda: NOW)
    monkeypatch.setattr(team_service, "task_history", lambda task, **_k: [])
    monkeypatch.setattr(team_service, "stopped_because", lambda task: None)
    return {"tasks": tasks}


def _icon_cell(table: DataTable[Any], glyph: str) -> RichStyle:
    """The style Work's ``glyph`` icon is drawn in, as the screen gets it: through the app's
    line filters (``render_lines``: Textual's ANSI colours made truecolor by the app's ANSI
    theme and ``dim`` blended toward the ground, unless the theme is the terminal's own)."""
    whole = Region(0, 0, table.outer_size.width, table.outer_size.height)
    (style,) = {
        segment.style
        for strip in table.render_lines(whole)
        for segment in strip
        if glyph in segment.text
    }
    assert style is not None
    return style


@pytest.mark.parametrize("name", ["textual-dark", "textual-light", "ansi-dark"])
def test_work_draws_done_dimmer_than_doing_cell_by_cell(scripted: Any, name: str) -> None:
    """The acceptance: Work's two icon cells as ``board -w`` draws them, in a dark, a light and
    an ANSI theme, each reached by a live switch from another (``t``), so a switch draws them
    again. Done's ink has less contrast on its cell's ground than doing's; an ANSI theme hands
    both to the terminal, done faint."""

    async def run() -> dict[str, RichStyle]:
        app = watch._build_app_class(3600.0, PROJECT)()
        async with app.run_test(size=(140, 40)):
            app.theme = "textual-light" if name == "textual-dark" else "textual-dark"
            await settle_page(app)
            panel = app.query_one(BoardPanel)
            panel.action_toggle_done()
            await settle_page(app)
            app.theme = name
            await settle_page(app)
            table = panel.query_one("#tasks", DataTable)
            return {
                status: _icon_cell(table, STATUS_ICONS[status][0]) for status in ("doing", "done")
            }

    cells = asyncio.run(run())
    doing, done = cells["doing"], cells["done"]
    if THEMES[name].ansi:
        assert doing.color is not None and doing.color == done.color, (doing, done)
        assert done.dim and not doing.dim, (doing, done)
        return
    ratios = {}
    for status, style in (("doing", doing), ("done", done)):
        assert style.color is not None and style.bgcolor is not None
        assert style.color.triplet is not None and style.bgcolor.triplet is not None
        ink, ground = Color(*style.color.triplet), Color(*style.bgcolor.triplet)
        ratios[status] = contrast_ratio(ink, ground)
    assert ratios["done"] < ratios["doing"], ratios
    assert ratios["done"] >= FADED_TEXT_CONTRAST, ratios
    expected = board_mod.work_icon_styles(THEMES[name], _terminal(THEMES[name]))
    assert done.color is not None and done.color.triplet is not None
    assert Color(*done.color.triplet) == Color.parse(expected["done"]), "the theme's, now"
