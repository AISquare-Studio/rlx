"""The rail (``cli.ui.rr``): ``rlx rr`` alone, and F3 in rlx with ``[experimental] rr`` on.

What the person sees is read off the drawn rows (``RailView.lines``), split at ``│`` as a
terminal shows them: the studios left of the first, the list between the first and the second,
the time after it. Made-up projects and people; each test's store is its own.
"""

from __future__ import annotations

import asyncio
import re
import socket
import subprocess
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from rich.cells import cell_len
from typer.testing import CliRunner

from aisquare.cli.app import app as cli
from aisquare.cli.rr import shell_ways
from aisquare.cli.ui import rr as rail
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.rr import PLACES, RailApp, RailModel, RailScreen, RailView, read_frame
from aisquare.core import program as prog
from aisquare.services import pending
from aisquare.services.pending import Dialog, PendingSources
from aisquare.services.rr_local import LocalRailSource
from aisquare.services.rr_source import Changes, Need, Posts, RailSource, Studio
from tests.rr_scenes import NOW, agent, line, project, task
from tests.ui_workers import settle_page

NAMES = ["shop", "billing", "design", "docs", "website", "reports", "ideas", "customer-portal-x"]
LONG = "Start. " + "one two three four five six seven " * 29 + "End?"


def _scene() -> dict[str, str]:
    """Eight studios with questions for me and for the team, a post, and lines in no post."""
    ids = {name: project(name) for name in NAMES}
    shop, design = ids["shop"], ids["design"]
    coder = agent(shop, "design-coder")
    wish = task(shop, "A wish list")
    line(
        shop,
        "Which of the two basket designs do you want?",
        kind="question",
        by=coder,
        task_id=wish.id,
        at=NOW - timedelta(minutes=50),
    )
    line(shop, LONG, kind="question", to="owner", by=coder, at=NOW - timedelta(minutes=40))
    line(shop, "Who reads the price list?", kind="question", to="all", by=coder)
    line(shop, "Two drafts are ready to look at.", by=coder, task_id=wish.id)
    line(shop, "The night was quiet, two checks were red.", by=coder)
    line(shop, "名前 and 🎉 and a tab\there", by=coder)
    line(design, "May the old size table go?", kind="question", to="owner")
    return ids


def _cols(rows: list[str], k: int) -> list[str]:
    parts = [row.split("│") for row in rows]
    return [part[k] if len(part) > max(k, 1) else "" for part in parts]  # no │: no column


def _plain(app: Any) -> list[str]:
    return [row.plain for row in app.screen.query_one(RailView).lines()]


async def _until(pilot: Any, fact: Callable[[], bool], seconds: float = 8.0) -> None:
    for _ in range(int(seconds / 0.05)):
        if fact():
            return
        await pilot.pause(0.05)
    assert fact(), "the fact never came"


async def _read(pilot: Any) -> None:
    """One read of the source, landed."""
    screen = pilot.app.screen
    assert isinstance(screen, RailScreen)
    await _until(pilot, lambda: screen._reading is None or screen._reading.is_finished)
    screen.read_source()
    reading = screen._reading
    await _until(pilot, lambda: reading is not None and reading.is_finished)
    await pilot.pause()


def _run(
    size: tuple[int, int],
    body: Callable[[Any], Awaitable[None]],
    app: Callable[[], Any] = RailApp,
) -> None:
    async def run() -> None:
        made = app()
        async with made.run_test(size=size) as pilot:
            if isinstance(made, FleetApp):
                await settle_page(made)
            else:
                await _until(pilot, lambda: made.model.read_at is not None)
                await pilot.pause()
            await body(pilot)

    asyncio.run(run())


@pytest.mark.parametrize("size", [(80, 24), (100, 30), (120, 30), (160, 45), (60, 16), (40, 10)])
def test_every_row_is_as_wide_as_the_window(size: tuple[int, int]) -> None:
    _scene()
    model = RailModel()
    model.take(read_frame(LocalRailSource(), None, None))
    for _ in range(3):
        model.next_need("me")
        rows = model.draw(*size)
        assert len(rows) == size[1]
        assert [cell_len(row.plain) for row in rows] == [size[0]] * size[1]
        assert not any("\t" in row.plain for row in rows)
    model.enter(wide=False)
    assert [cell_len(row.plain) for row in model.draw(*size)] == [size[0]] * size[1]


def test_a_window_too_small_says_so() -> None:
    rows = RailModel().draw(30, 8)
    said = " ".join(row.plain.strip() for row in rows).strip()
    assert said == "The rail needs a window of 40 by 10 at least."
    assert [cell_len(row.plain) for row in rows] == [30] * 8


class _Failing:
    """A source that answers once, then fails every read."""

    def __init__(self, real: RailSource) -> None:
        self.real, self.calls, self.broken = real, 0, False

    def _check(self) -> None:
        if self.broken:
            raise OSError("the store is locked")

    def studios(self) -> list[Studio]:
        self._check()
        return self.real.studios()

    def needs(self) -> list[Need]:
        self._check()
        return self.real.needs()

    def posts(self, studio_id: str, limit: int = 200, *, wait: bool = True) -> Posts:
        self._check()
        return self.real.posts(studio_id, limit, wait=wait)

    def changes(self, studio_id: str, since: tuple[str, int] | None) -> Changes:
        self._check()
        return self.real.changes(studio_id, since)


def test_a_failed_read_keeps_the_rows_and_says_since_when() -> None:
    _scene()
    source = _Failing(LocalRailSource())

    async def look(pilot: Any) -> None:
        before = _plain(pilot.app)[1:]
        source.broken = True
        await _read(pilot)
        rows = _plain(pilot.app)
        assert "read failed at" in rows[0] and "the rows are of" in rows[0]
        assert rows[1:] == before, "every row stays as it was"
        source.broken = False
        await _read(pilot)
        assert "read failed" not in _plain(pilot.app)[0]

    _run((100, 30), look, lambda: RailApp(source))


def test_lines_in_no_post_are_counted_and_never_on_top() -> None:
    _scene()

    async def look(pilot: Any) -> None:
        middle = [row.strip() for row in _cols(_plain(pilot.app), 1)]
        post = next(i for i, row in enumerate(middle) if row.endswith("A wish list"))
        unplaced = next(i for i, row in enumerate(middle) if row.startswith("In no post yet"))
        assert middle[unplaced] == "In no post yet: 4 lines", "two questions and two lines"
        assert unplaced > post, "below the posts, never above them"
        assert middle[unplaced + 1] == "design-coder: 名前 and 🎉 and a tab here"

    _run((100, 30), look)


@pytest.mark.parametrize("size", [(100, 30), (160, 45)])
def test_a_new_question_moves_nothing_until_n(size: tuple[int, int]) -> None:
    ids = _scene()

    async def look(pilot: Any) -> None:
        await pilot.press("1", "m")
        before = _plain(pilot.app)
        line(ids["shop"], "Can the photos load later?", kind="question", to="owner")
        line(ids["billing"], "A line in billing")
        await _read(pilot)
        rows = _plain(pilot.app)
        assert _cols(rows, 1)[3:] == _cols(before, 1)[3:], "the list stands still"
        assert "1 new" in _cols(rows, 1)[2]
        assert "◆3 for you" in before[0] and "◆4 for you" in rows[0], "the numbers at once"
        assert "+" in next(r for r in _cols(rows, 0) if "billing" in r)
        assert not any("Can the photos" in row for row in rows)
        await pilot.press("n")
        rows = _plain(pilot.app)
        assert any("Can the photos load later?" in row for row in _cols(rows, 1))
        assert "new" not in _cols(rows, 1)[2]

    _run(size, look)


def test_the_marked_row_survives_a_refresh_and_a_resize() -> None:
    _scene()

    async def look(pilot: Any) -> None:
        await pilot.press("1", "m")
        marked = [r for r in _cols(_plain(pilot.app), 1) if r.lstrip().startswith(">")]
        assert len(marked) == 1 and "Start." in marked[0]
        for size in ((100, 30), (160, 45), (80, 24)):
            await _read(pilot)
            await pilot.resize_terminal(*size)
            await pilot.pause()
            marked = [r for r in _cols(_plain(pilot.app), 1) if r.lstrip().startswith(">")]
            assert len(marked) == 1 and "Start." in marked[0], size

    _run((80, 24), look)


def test_the_marked_row_shows_without_colour() -> None:
    _scene()

    async def look(pilot: Any) -> None:
        await pilot.press("1", "down")
        middle = _cols(_plain(pilot.app), 1)
        marked = [row for row in middle if row.startswith(" >")]
        assert len(marked) == 1, "the > alone says which row is marked"
        assert "to answer: in design-coder's pane" in middle[middle.index(marked[0]) + 2]

    _run((80, 24), look)


def test_m_goes_to_the_next_question_for_you_then_to_the_next_studio() -> None:
    _scene()
    model = RailModel()
    model.take(read_frame(LocalRailSource(), None, None))

    def marked() -> tuple[str, str]:
        studio = model.studio(model.open_id)
        need = next(n for n in model.needs if f"need:{n.comment_id}" == model.mark)
        return (studio.name if studio else "", need.line[:20])

    seen = [marked()]  # a studio opens with its first row marked
    for _ in range(3):
        model.next_need("me")
        seen.append(marked())

    assert seen == [
        ("shop", "Which of the two bas"),
        ("shop", LONG[:20]),
        ("design", "May the old size tab"),
        ("shop", "Which of the two bas"),
    ]
    model.next_need("team")
    assert model.mark is not None and "Who reads" in next(
        n.line for n in model.needs if f"need:{n.comment_id}" == model.mark
    )


def test_the_rail_starts_no_check_no_usage_read_and_no_remote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``rlx rr`` runs the rail alone, not rlx: no process and no connection while it reads."""
    _scene()
    started: list[str] = []
    monkeypatch.setattr("aisquare.cli.fleet.interactive_terminal", lambda: True)
    monkeypatch.setattr(rail, "run_rail", lambda *_: started.append("rail"))
    monkeypatch.setattr("aisquare.cli.ui.app.run_ui", lambda **_: started.append("rlx"))
    assert CliRunner().invoke(cli, ["rr"]).exit_code == 0
    assert started == ["rail"]

    made: list[str] = []
    real_popen, real_connect = subprocess.Popen.__init__, socket.socket.connect

    def popen(self: Any, args: Any, *a: Any, **k: Any) -> None:
        made.append(f"process {args!r}")
        real_popen(self, args, *a, **k)

    def connect(self: socket.socket, address: Any) -> None:
        # asyncio's own pair of loopback sockets, how its loop wakes on Windows, is no network
        if not (isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1")):
            made.append(f"connection {address!r}")
        real_connect(self, address)

    monkeypatch.setattr(subprocess.Popen, "__init__", popen)
    monkeypatch.setattr(socket.socket, "connect", connect)

    async def look(pilot: Any) -> None:
        await _read(pilot)
        await pilot.press("1", "m", "n", "r")
        await _read(pilot)

    _run((100, 30), look)
    assert made == []


def test_rr_without_a_terminal_says_so() -> None:
    result = CliRunner().invoke(cli, ["rr"])
    assert result.exit_code != 0
    assert "the rail needs an interactive terminal" in result.output


def test_q_ends_rlx_rr() -> None:
    async def look(pilot: Any) -> None:
        await pilot.press("q")
        await pilot.pause()
        assert not pilot.app.is_running

    _scene()
    _run((80, 24), look)


def test_older_questions_stand_apart_and_enter_shows_them() -> None:
    shop = project("shop")
    line(
        shop,
        "Asked last week?",
        kind="question",
        to="owner",
        at=datetime.now(UTC) - timedelta(days=6),
    )
    model = RailModel()
    model.take(read_frame(LocalRailSource(), None, None))

    rows = [row.plain for row in model.draw(100, 30)]
    assert any("older: 1 · Enter shows them" in row for row in rows)
    assert "◆0 for you" in rows[0]
    assert model.mark == "older", "the first row, marked as the studio opens"
    model.enter(wide=False)
    assert any("Asked last week?" in row for row in (r.plain for r in model.draw(100, 30)))


def test_it_opens_on_the_studio_of_the_folder_you_start_in() -> None:
    _scene()

    async def look(pilot: Any) -> None:
        assert pilot.app.model.studio(pilot.app.model.open_id).name == "design"
        assert _plain(pilot.app)[0].startswith("rlx / rr / design")

    _run((100, 30), look, lambda: RailApp(start_folder="/tmp/rr-scenes/design/src/pages"))


def test_a_folder_of_no_studio_opens_the_first() -> None:
    _scene()

    async def look(pilot: Any) -> None:
        assert _plain(pilot.app)[0].startswith("rlx / rr / shop")

    _run((100, 30), look, lambda: RailApp(start_folder="/tmp/rr-scenes-other/design"))


def test_every_studio_can_be_reached() -> None:
    """Fourteen studios and nine digits: the arrows and Tab walk them all, round the ends."""
    names = [f"studio-{n:02d}" for n in range(1, 15)]
    for name in names:
        project(name)

    async def look(pilot: Any) -> None:
        seen = []
        for _ in range(14):
            seen.append(_plain(pilot.app)[0].split(" / ")[2].split()[0])
            await pilot.press("right")
        assert seen == names
        await pilot.press("left", "left", "tab", "shift+tab", "shift+tab")
        assert _plain(pilot.app)[0].startswith("rlx / rr / studio-12")
        assert any(row.startswith(">") for row in _cols(_plain(pilot.app), 0)), "and in sight"

    _run((80, 24), look)


def test_a_seat_with_no_name_is_answered_in_its_terminal() -> None:
    shop = project("shop")
    nameless = agent(shop, "", role="coder")
    line(shop, "May the old table go?", kind="question", to="owner", by=nameless)

    async def look(pilot: Any) -> None:
        await pilot.press("m")
        middle = [row.strip() for row in _cols(_plain(pilot.app), 1)]
        k = next(i for i, row in enumerate(middle) if row.startswith(">◆ May the old table"))
        assert middle[k + 1].startswith("an agent")
        assert middle[k + 2].startswith("to answer: in the asker's pane")
        assert re.match(r"then: close \d+, from a shell", middle[k + 3])
        assert not any("--to coder" in row for row in middle)

    _run((100, 30), look)


class _Slow:
    """A source whose first read takes long: a big store."""

    def __init__(self, real: RailSource, seconds: float) -> None:
        self.real, self.seconds, self.first = real, seconds, True

    def studios(self) -> list[Studio]:
        if self.first:
            self.first = False
            time.sleep(self.seconds)
        return self.real.studios()

    def needs(self) -> list[Need]:
        return self.real.needs()

    def posts(self, studio_id: str, limit: int = 200, *, wait: bool = True) -> Posts:
        return self.real.posts(studio_id, limit, wait=wait)

    def changes(self, studio_id: str, since: tuple[str, int] | None) -> Changes:
        return self.real.changes(studio_id, since)


def test_the_frame_is_on_screen_before_the_first_read_lands() -> None:
    """A big store takes seconds to read once: the frame is drawn at once, with "reading" where
    the lists come, and the lists fill in after."""
    _scene()
    source = _Slow(LocalRailSource(), 2.0)

    async def run() -> None:
        app = RailApp(source)
        async with app.run_test(size=(100, 30)) as pilot:
            started = time.monotonic()
            await _until(pilot, lambda: "reading the boards" in "".join(_plain(pilot.app)), 1.0)
            assert time.monotonic() - started < 1.0
            rows = _plain(pilot.app)
            assert len(rows) == 30 and all(cell_len(row) == 100 for row in rows)
            assert rows[0].startswith("rlx / rr") and "│" in rows[3]
            await _until(pilot, lambda: app.model.read_at is not None, 8.0)
            await pilot.pause()
            assert any("WAITS FOR YOU HERE" in row for row in _plain(pilot.app))

    asyncio.run(run())


def test_the_first_read_waits_for_the_studio_it_opens_on_alone() -> None:
    ids = _scene()
    source = LocalRailSource()

    frame = read_frame(source, None, None, folder="/tmp/rr-scenes/design")

    loaded = {s.name for s in frame.studios if frame.posts[s.id].ready}
    assert loaded == {"design"}
    for _ in NAMES:
        source.studios()
    assert all(source.posts(i, wait=False).ready for i in ids.values()), "then one per read"


def test_a_studio_not_read_yet_says_so_then_fills_in() -> None:
    ids = _scene()
    source = LocalRailSource()
    model = RailModel(start_folder="/tmp/rr-scenes/design")
    model.take(read_frame(source, None, None, folder=model.start_folder))
    assert model.open_id == ids["design"]

    model.open_studio(0)  # shop: not read yet
    middle = [row.strip() for row in _cols([r.plain for r in model.draw(100, 30)], 1)]
    assert "Reading the posts of this studio…" in middle

    model.take(read_frame(source, model.open_id, model.since))
    middle = [row.strip() for row in _cols([r.plain for r in model.draw(100, 30)], 1)]
    assert "Reading the posts of this studio…" not in middle
    assert any(row.endswith("A wish list") for row in middle)
    assert model.mark is not None, "and its first row is marked"


def test_the_first_read_starts_once_the_frame_is_drawn(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first read of a big store keeps the CPU busy: started before the first paint, it kept
    the window empty for seconds. It waits for the frame."""
    _scene()
    drawn_at_first_read: list[int] = []
    real = RailScreen.read_source

    def read(self: RailScreen) -> None:
        if not drawn_at_first_read:
            drawn_at_first_read.append(self.query_one(RailView).drawn)
        real(self)

    monkeypatch.setattr(RailScreen, "read_source", read)

    async def look(pilot: Any) -> None:
        pass

    _run((100, 30), look)
    assert drawn_at_first_read and drawn_at_first_read[0] > 0


@pytest.mark.parametrize("width", [40, 60, 80, 100, 160])
@pytest.mark.parametrize(
    ("door", "said"), [("f3", "dialogs: in their panes"), ("shell", "dialogs: rlx pending")]
)
def test_the_top_row_says_beside_its_numbers_that_dialogs_are_counted_apart(
    width: int, door: str, said: str
) -> None:
    """The rail starts no process, so it reads no pane: with a dialog open, rlx pending counts
    one more than the rail does, and the rail's top row says why, at every width."""
    ids = _scene()
    dialog = Dialog(
        id="dlg_1",
        project=ids["shop"],
        project_name="shop",
        agent="design-coder",
        text="Allow the test run?",
        since=NOW,
        kind="permission",
    )
    head = pending.list_local_waiting(sources=PendingSources(dialogs=lambda now: [dialog]))
    model = RailModel(ways=shell_ways() if door == "shell" else PLACES)
    model.take(read_frame(LocalRailSource(), None, None))

    top = model.draw(width, 24)[0].plain
    me = sum(s.counts.me for s in model.studios)
    team = sum(s.counts.team for s in model.studios)
    assert me + team + 1 == head.counts()["now"], "one dialog more in rlx pending"
    assert f"◆{me}" in top and f"◇{team}" in top
    assert top.rstrip().endswith(said)
    assert cell_len(top) == width


COMMAND = re.compile(r"\brlx (note|pending|rr)\b")
"""A command to type, as the rail could say it."""


def _every_row(model: RailModel) -> list[str]:
    """Every row the rail can show of the scene: the list with a question marked, its words
    (narrow and wide), and the help."""
    rows: list[str] = []
    model.next_need("me")
    for size in ((100, 30), (160, 45)):
        rows += [row.plain for row in model.draw(*size)]
    model.enter(wide=False)
    rows += [row.plain for row in model.draw(100, 30)]
    model.words_open, model.help_open = False, True
    rows += [row.plain for row in model.draw(100, 30)]
    return rows


def test_the_f3_door_names_no_command() -> None:
    """Inside rlx the app never points its person to the command line (R13): the rail says
    where an answer goes and what ends a question, as places."""
    _scene()
    model = RailModel(standalone=False)
    model.take(read_frame(LocalRailSource(), None, None))

    rows = _every_row(model)

    assert [row for row in rows if COMMAND.search(row)] == []
    said = " ".join(rows)
    assert "to answer: in design-coder's pane" in said
    assert re.search(r"then: close \d+, from a shell", said)
    assert re.search(r"Close \d+ from a shell\.", said)
    for words in (
        "To answer: type it in design-coder's pane, here in rlx.",
        "A reply in a pane does not close it.",
        "dialogs: in their panes",
        "You close it from a shell, by its number.",
    ):
        assert words in said
    assert "terminal" not in said, "one word for one thing: pane"


def test_the_shell_door_names_the_commands() -> None:
    """``rlx rr`` is started from a shell, and the person is at one when they leave it: there
    the rail names the commands, with the word rlx prints its commands by."""
    _scene()
    model = RailModel(ways=shell_ways())
    model.take(read_frame(LocalRailSource(), None, None))

    said = " ".join(_every_row(model))

    for words in (
        'to answer: rlx note "…" --to design-coder',
        "then: rlx pending close ",
        "dialogs: rlx pending",
        "rlx pending close N does.",
    ):
        assert words in said


@pytest.mark.parametrize("width", [139, 140, 160])
def test_the_marked_row_where_the_words_column_opens(width: int) -> None:
    """From 140 columns the words of the marked row stand in a fourth column: the mark is the
    same there, a > and one span of reverse over the list's cell alone; the words column holds
    the marked question's words, not a mark of its own."""
    _scene()
    model = RailModel()
    model.take(read_frame(LocalRailSource(), None, None))

    rows = model.draw(width, 30)

    marked = [
        row
        for row in rows
        if row.plain.split("│")[1:2] and row.plain.split("│")[1].startswith(" >")
    ]
    assert len(marked) == 1, "one marked row, its > there without colour"
    row = marked[0]
    cells = row.plain.split("│")
    start = len(cells[0]) + 2  # the studio's cell and " │ "
    end = start + len(cells[1]) - 2  # the list's cell, without its two spaces
    reversed_ = [(s.start, s.end) for s in row.spans if "reverse" in str(s.style)]
    assert reversed_ == [(start, end)], f"the reverse covers the list's cell alone: {reversed_}"
    if width >= 140:
        # The words column says by itself which row it is of: its first row starts with the
        # marked row's own mark and first words.
        first = rows[2].plain.split("│")[3].strip()
        own = cells[1].strip().removeprefix(">")
        assert first.split()[:4] == own.split()[:4], (first, own)
        assert first.startswith("◆ Which of the two basket designs")
    else:
        assert all(r.plain.count("│") <= 2 for r in rows), "no words column below 140"


@pytest.mark.parametrize("count", [1, 2])
def test_a_count_of_lines_says_line_for_one_and_lines_for_more(count: int) -> None:
    """'1 line', '2 lines', wherever the rail counts lines: the list's row of lines in no post,
    its words, and a post's words."""
    shop = project("shop")
    coder = agent(shop, "shop-coder")
    wish = task(shop, "A wish list")
    for n in range(count):
        line(shop, f"A line in no post, {n}.", by=coder)
        line(shop, f"A line of the post, {n}.", by=coder, task_id=wish.id)
    said = "1 line" if count == 1 else f"{count} lines"
    model = RailModel()
    model.take(read_frame(LocalRailSource(), None, None))

    middle = [row.strip() for row in _cols([r.plain for r in model.draw(100, 30)], 1)]
    model.mark = "unplaced"
    unplaced_words = _cols([r.plain for r in model.draw(160, 45)], 3)[2].strip()
    model.mark = next(key for key in model._keys() if key.startswith("post:"))
    post_words = [row.strip() for row in _cols([r.plain for r in model.draw(160, 45)], 3)]

    assert f"In no post yet: {said}" in middle
    assert unplaced_words == f"In no post yet: {said}"
    assert post_words[2:5] == ["A wish list", "", said]


def _bar(model: RailModel) -> str:
    """The bar at the top of the list, without its rule: '' when it says nothing."""
    return _cols([r.plain for r in model.draw(100, 30)], 1)[2].strip("─ ")


def test_an_ending_between_the_two_reads_is_cued_and_the_key_takes_it_for_good(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The close lands after the boards are read and before rlx pending's list is: the bar says
    that one ended; after the key the list no longer holds it, and the bar counts it no more,
    though the store's position of the ending is past the one the key let in. (The close's own
    line came after the boards were read, so the read after the key brings it as a new one.)"""
    shop, billing = project("shop"), project("billing")
    coder = agent(shop, "design-coder")
    asked = line(shop, "Which basket design do you want?", kind="question", to="owner", by=coder)
    source = LocalRailSource()
    model = RailModel()
    model.take(read_frame(source, None, None))
    opened = model.studio(model.open_id)
    assert opened is not None and opened.name == "shop"
    line(billing, "A line in another studio.")
    real = pending.list_local_waiting

    def read(*args: Any, **kwargs: Any) -> pending.PendingRead:
        monkeypatch.setattr(pending, "list_local_waiting", real)
        line(shop, "The second one.", kind="note", meta={"pending": "close", "reply_to": asked.id})
        return real(*args, **kwargs)

    monkeypatch.setattr(pending, "list_local_waiting", read)

    model.take(read_frame(source, model.open_id, model.since))
    assert _bar(model) == "1 ended  n"
    model.let_in()
    model.take(read_frame(source, model.open_id, model.since))
    assert "ended" not in _bar(model), _bar(model)
    assert model.shown is not None and asked.id not in {n.comment_id for n in model.shown.needs}


@pytest.mark.parametrize("door", ["app", "shell"])
def test_a_question_from_an_agent_with_no_session_points_at_no_pane(door: str) -> None:
    """rlx knows no pane of an agent with no session, so no row at either door points at one.
    At the shell the row names the command that prints the line to answer with; inside the
    app, which names no command, it says a shell."""
    shop = project("shop")
    line(shop, "Why is the retry red?", kind="question", to="owner", actor="agent")
    model = RailModel(ways=shell_ways() if door == "shell" else PLACES)
    model.take(read_frame(LocalRailSource(), None, None))
    model.next_need("me")

    rows = [r.plain for r in model.draw(160, 45)]
    middle = [row.strip() for row in _cols(rows, 1)]
    said = "\n".join(rows)

    assert any(row.endswith("an agent") for row in middle), "the asker, by no seat's name"
    assert "asker's pane" not in said and "in rlx" not in said
    if door == "shell":
        assert any(re.fullmatch(rf"to answer: {prog.word()} pending show \d+", r) for r in middle)
    else:
        assert "to answer: from a shell" in middle


def test_the_first_screen_says_which_post_a_question_is_of() -> None:
    """The first read reads the start studio's posts before it builds what waits: a question of
    a post names its post on the first screen, not only after the key."""
    shop = project("shop")
    tobin = agent(shop, "tobin-coder")
    wish = task(shop, "A wish list")
    line(
        shop, "Which host takes the build?", kind="question", to="owner", by=tobin, task_id=wish.id
    )
    model = RailModel()
    model.take(read_frame(LocalRailSource(), None, None))

    middle = [row.strip() for row in _cols([r.plain for r in model.draw(80, 30)], 1)]

    assert any(row.startswith("tobin-coder · in A wish list") for row in middle), middle[:8]


def test_a_studio_opened_before_its_board_is_read_names_its_questions_posts_when_it_fills_in() -> (
    None
):
    """A studio opened before its board is read: when its posts come in, its questions say
    which post they are of, too: the same questions, now with their post, and no news."""
    _scene()
    source = LocalRailSource()
    model = RailModel(start_folder="/tmp/rr-scenes/design")
    model.take(read_frame(source, None, None, folder=model.start_folder))
    model.open_studio(0)  # shop: not read yet

    model.take(read_frame(source, model.open_id, model.since))

    middle = [row.strip() for row in _cols([r.plain for r in model.draw(100, 30)], 1)]
    assert "design-coder · in A wish list" in middle
    assert _bar(model) == "", "no news: the same questions"
