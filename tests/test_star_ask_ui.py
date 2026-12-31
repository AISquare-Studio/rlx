"""ST1 in the app: the ask, its four good moments, and what each click does.

The ask is its own card in the corner since SC1 (``cli.ui.star_card``, its look and its keyboard
in ``tests/test_star_card.py``); here, the engine's part through it: each moment's headline,
Star and its outcome in place, Not now and the time running out. ST1's toast stays for a screen
too narrow for the card: a calm toast with exactly one button, "★ Star rlx", drawn as a button,
and a ✕ dimmer than other toasts'; top-right with the others; 30 seconds, stopped under the
pointer.
Driven through real Textual apps: a ``ClipboardApp`` host for the toast and the engine's part
(``cli.ui.star_ask.StarAsk``), and a real ``FleetApp`` for the wiring of each good moment to the
app's own event (the frame read for a win, UP1's note for an update).

Every ``gh`` call goes to a scripted stand-in through the engine's seam and every page open to a
recorder, on a fake clock: no test asks GitHub, stars anything or opens a browser
(``tests/conftest.py::no_real_star`` fails one that tries). Never a need (RELAX): no bell, no
push, no needs-you mark is touched, and that is asserted.
"""

from __future__ import annotations

import asyncio
import math
import subprocess
import threading
import time
from collections.abc import Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, TypeVar, get_args
from uuid import uuid4

import pytest
from rich.color import Color as RichColor
from textual import events
from textual.app import App, ComposeResult
from textual.geometry import Region
from textual.notifications import Notification
from textual.pilot import Pilot
from textual.screen import ModalScreen
from textual.widgets import Static
from textual.widgets._toast import Toast

from aisquare.cli.ui import app as ui_app
from aisquare.cli.ui import star_ask, star_card, toasts
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.clipboard import ClipboardApp
from aisquare.cli.ui.star_ask import StarAsk
from aisquare.cli.ui.star_card import StarCard
from aisquare.cli.ui.toasts import DISMISS, WIDTH, AskToast, CalmToast
from aisquare.core.config import UiSettings
from aisquare.core.store import store_session
from aisquare.core.version import __version__
from aisquare.models import FleetAgentState, FleetAgentStatus, TeamEvent
from aisquare.services import remote_push, star, updates
from aisquare.services import settings as settings_service
from tests.test_ui_shell import Script, no_real_tmux, script, seed, status  # noqa: F401
from tests.toast_clock import ToastClock, toast_clock  # noqa: F401 - the fixture
from tests.ui_workers import laid_out, settle_page, settle_workers

T = TypeVar("T")
START = datetime(2026, 12, 6, 15, 0, tzinfo=UTC)
WORDS = "Loving rlx? A star on GitHub helps a lot."


class Clock:
    def __init__(self) -> None:
        self.at = START

    def __call__(self) -> datetime:
        return self.at

    def move(self, **delta: float) -> None:
        self.at += timedelta(**delta)


@dataclass
class Gh:
    check: tuple[int, str] = (1, "gh: Not Found (HTTP 404)")
    put: tuple[int, str] = (0, "")
    calls: list[list[str]] = field(default_factory=list)

    def __call__(self, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(args))
        code, said = self.put if "PUT" in args else self.check
        return subprocess.CompletedProcess(["gh", *args], code, "", said)


@dataclass
class Seams:
    clock: Clock
    gh: Gh
    pages: list[str]
    rang: list[str]
    pushed: list[str]


@pytest.fixture
def seams(monkeypatch: pytest.MonkeyPatch) -> Seams:
    """The engine's clock, ``gh`` and page opener, each a stand-in; a person at a terminal; and
    recorders on the bell and the phone's push, which the ask must never reach."""
    found = Seams(Clock(), Gh(), [], [], [])
    monkeypatch.setattr(star, "_now", found.clock)
    monkeypatch.setattr(star, "_gh", found.gh)
    monkeypatch.setattr(star, "_gh_found", lambda _name: "/stand-in/gh")

    def opener(url: str) -> bool:
        found.pages.append(url)
        return True

    monkeypatch.setattr(star, "_open_url", opener)
    monkeypatch.setattr(star, "_terminal", lambda: None)
    monkeypatch.setattr(App, "bell", lambda _app: found.rang.append("bell"))

    def pusher(name: str) -> Callable[..., None]:
        def record(*_args: object, **_kwargs: object) -> None:
            found.pushed.append(name)

        return record

    for name in ("encrypt_push_payload", "save_push_state", "load_push_state"):
        monkeypatch.setattr(remote_push, name, pusher(name))
    monkeypatch.setattr(star_ask, "NOTE_LOOK_SECONDS", 0.05)
    monkeypatch.setattr(star, "AFTER_NOTE_SECONDS", 0.1)
    return found


def _state(**fields: object) -> None:
    state = star.StarState(first_seen=START - timedelta(days=10), version=__version__)
    for name, value in fields.items():
        setattr(state, name, value)
    star.save_state(state)


def _done(count: int, *, at: datetime = START) -> None:
    """``count`` tasks reaching done on a board."""
    with store_session() as store:
        for _ in range(count):
            store.add_team_event(
                TeamEvent(
                    id=f"evt_{uuid4().hex}",
                    project_id="prj_a",
                    kind="task_done",
                    text="done",
                    created_at=at,
                )
            )


class Host(ClipboardApp[None]):
    """What ``StarAsk`` reads of an app: ``FleetApp``'s settings, frame and silence."""

    def __init__(self) -> None:
        super().__init__()
        self.ui_shown = UiSettings()
        self.snapshot: Any = SimpleNamespace(agents={})
        self.silenced = False

    def compose(self) -> ComposeResult:
        yield Static("pane " * 200, id="pane")


class Dialog(ModalScreen[None]):
    def compose(self) -> ComposeResult:
        yield Static("a dialog")


def drive(fn: Callable[[Host, Pilot[None]], Awaitable[T]], *, width: int = 120) -> T:
    async def run() -> T:
        app = Host()
        async with app.run_test(size=(width, 30), notifications=True) as pilot:
            await pilot.pause()
            return await fn(app, pilot)

    return asyncio.run(run())


async def until(pilot: Pilot[Any], done: Callable[[], bool], seconds: float = 8.0) -> bool:
    """Wait for ``done``, at most ``seconds``: a bound on a slow runner, never a window."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while not done() and loop.time() < deadline:
        await pilot.pause(0.02)
    return done()


def asks(app: App[Any]) -> list[Any]:
    """The asks on the screen: the card (SC1) while it stays, or ST1's toast."""
    cards = [card for card in app.screen.query(StarCard) if not card.gone]
    return [*cards, *app.screen.query(AskToast)]


def headline(ask: Any) -> str:
    """What the ask says first: the card's headline, or the toast's words."""
    if isinstance(ask, StarCard):
        return ask.headline
    return str(ask.render().plain.split("\n")[0])


def headlines(app: App[Any]) -> list[str]:
    return [headline(ask) for ask in asks(app)]


def close(ask: Any) -> None:
    """The ask closed unanswered: the card's Not now, or the toast's ✕."""
    if isinstance(ask, StarCard):
        ask.card_not_now()
    else:
        ask.close_now()


async def shown_card(app: App[Any], pilot: Pilot[Any]) -> StarCard:
    """The card on the screen, once laid out where it shows (as :func:`shown_ask`).

    Its Star button is read off the card, never queried: the card is on the screen a moment
    before its buttons are composed, and a query then raised ``NoMatches`` out of the wait
    instead of waiting (windows-py3.12, run 47894635149)."""

    def placed() -> bool:
        found = asks(app)
        return (
            len(found) == 1
            and isinstance(found[0], StarCard)
            and found[0].star_button.region.area > 0
            and laid_out(app)
        )

    assert await until(pilot, placed), "the card was never laid out on the screen"
    card = asks(app)[0]
    assert isinstance(card, StarCard)
    return card


def said(app: App[Any]) -> list[str]:
    return [n.message for n in app._notifications]


async def shown_ask(app: App[Any], pilot: Pilot[Any]) -> AskToast:
    """The one ask on the screen, once the screen has laid it out where it shows.

    A toast is on the screen's list a moment before it is laid out, its region empty until
    then. A click aimed from it in that moment fell outside the screen on CI's runners (runs
    47627679986 and 47627722219: ``OutOfBounds`` at x -2 or y -1), where the layout comes late.
    """

    def placed() -> bool:
        found = asks(app)
        return len(found) == 1 and found[0].region.area > 0 and laid_out(app)

    assert await until(pilot, placed), "the ask was never laid out on the screen"
    ask = asks(app)[0]
    assert isinstance(ask, AskToast)
    return ask


def on_button(ask: AskToast) -> tuple[int, int]:
    """A cell of the button, from the ask's own top-left: 2 cells into its content's last row.
    A click or hover given the ask and this offset aims where the ask is when it fires."""
    content, region = ask.content_region, ask.region
    return content.x - region.x + 2, content.bottom - 1 - region.y


def on_close(ask: AskToast) -> tuple[int, int]:
    """The ``✕``, from the ask's own top-left: its first row, 2 cells from its right edge."""
    return ask.region.width - 2, 0


def on_words(ask: AskToast) -> tuple[int, int]:
    """A cell of the words, from the ask's own top-left: 3 cells into its content's first row."""
    content, region = ask.content_region, ask.region
    return content.x - region.x + 3, content.y - region.y


async def ready(app: Host, pilot: Pilot[None], seams: Seams) -> StarAsk:
    """The engine opened in ``app``, its open recorded, and the 2 minutes after it passed."""
    asker = StarAsk(app)
    asker.star_opened()
    assert await until(pilot, lambda: asker.ready)
    seams.clock.move(minutes=5)
    return asker


def _row(state: str, label: str = "coder-1") -> FleetAgentStatus:
    return status("prj_a", label, "coder", state)


def _toast_now(app: App[Any], message: str) -> None:
    """A toast on the screen at once, as ``notify``'s would be once the app took it in."""
    app._notifications.add(Notification(message, "", "information", 60, markup=False))
    app._refresh_notifications()


def _clear(app: App[Any]) -> None:
    for notification in list(app._notifications):
        app._unnotify(notification)


async def _worked_half_an_hour(asker: StarAsk, seams: Seams) -> None:
    """63 frames 30 s apart with an agent working: more than ``star.CALM_AFTER_WORK``."""
    for _ in range(63):
        asker.star_frame({"prj_a": [_row("working")]})
        seams.clock.move(seconds=30)


def _rgb(color: RichColor | None) -> tuple[int, int, int]:
    assert color is not None and color.triplet is not None
    return color.triplet.red, color.triplet.green, color.triplet.blue


def _distance(a: tuple[int, int, int], b: tuple[int, int, int]) -> int:
    return sum(abs(x - y) for x, y in zip(a, b, strict=True))


# --- the toast --------------------------------------------------------------------------------


@pytest.mark.parametrize("width", [60, 120])
def test_the_ask_is_top_right_with_one_button_and_a_dimmer_close(width: int) -> None:
    async def go(app: Host, pilot: Pilot[None]) -> dict[str, Any]:
        app.notify("another toast", timeout=30)
        await pilot.pause(0.05)
        toasts.show_ask(
            app, WORDS, button=star.BUTTON, pressed=lambda: None, closed=lambda: None, timeout=30
        )
        ask = await shown_ask(app, pilot)
        plain = next(t for t in app.screen.query(CalmToast) if not isinstance(t, AskToast))
        lines = {}
        for name, toast in (("ask", ask), ("plain", plain)):
            size = toast.outer_size
            lines[name] = toast.render_lines(Region(0, 0, size.width, size.height))
        return {"ask": ask, "region": ask.region, "lines": lines, "screen": app.screen.size}

    seen = drive(go, width=width)
    region = seen["region"]
    assert region.right == seen["screen"].width and region.y >= 1, "top-right, with the others"
    assert region.width == min(WIDTH, width)
    rows = ["".join(s.text for s in line) for line in seen["lines"]["ask"]]
    assert WORDS.split()[0] in rows[0]
    button_rows = [row for row in rows if star.BUTTON in row]
    assert len(button_rows) == 1 and rows[-1] == button_rows[0], "one button, on its last row"
    assert sum(row.count("★") for row in rows) == 1
    # Drawn as a button: its own background, unlike the words beside it.
    last = seen["lines"]["ask"][-1]
    label = next(s for s in last if star.BUTTON in s.text)
    words = next(s for s in seen["lines"]["ask"][0] if "Loving" in s.text)
    assert label.style.bgcolor != words.style.bgcolor
    assert label.text == f" {star.BUTTON} "
    # The ✕ dimmer than another toast's: nearer its own ground.
    column = seen["ask"].outer_size.width - 1 - DISMISS // 2

    def close_of(line: Any) -> Any:
        cells = [s for s in line if s.text]
        at = 0
        for cell in cells:
            if at <= column < at + len(cell.text):
                return cell
            at += len(cell.text)
        raise AssertionError("no ✕")

    ask_x = close_of(seen["lines"]["ask"][0])
    plain_x = close_of(seen["lines"]["plain"][0])
    assert ask_x.text == plain_x.text == "✕"
    ground = _rgb(ask_x.style.bgcolor)
    assert _distance(_rgb(ask_x.style.color), ground) < _distance(_rgb(plain_x.style.color), ground)


def test_the_button_presses_once_and_the_close_and_the_time_do_not_press() -> None:
    async def go(app: Host, pilot: Pilot[None]) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for way in ("button", "close", "time"):
            got: list[str] = []

            def pressed(got: list[str] = got) -> None:
                got.append("pressed")

            def closed(got: list[str] = got) -> None:
                got.append("closed")

            toasts.show_ask(
                app,
                WORDS,
                button=star.BUTTON,
                pressed=pressed,
                closed=closed,
                timeout=0.4 if way == "time" else 30,
            )
            if way == "button":
                ask = await shown_ask(app, pilot)
                assert await pilot.click(ask, offset=on_button(ask))
            elif way == "close":
                ask = await shown_ask(app, pilot)
                assert await pilot.click(ask, offset=on_close(ask))
            else:  # the pointer off the toast, so its time runs
                await pilot.hover("#pane", offset=(0, 25))
            await until(pilot, lambda: bool(got) and not asks(app))  # noqa: B023
            await pilot.pause(0.05)
            out[way] = got
        return out

    outcomes = drive(go)
    assert outcomes == {"button": ["pressed"], "close": ["closed"], "time": ["closed"]}


def test_a_click_on_the_words_presses_nothing() -> None:
    async def go(app: Host, pilot: Pilot[None]) -> list[str]:
        got: list[str] = []
        toasts.show_ask(
            app,
            WORDS,
            button=star.BUTTON,
            pressed=lambda: got.append("pressed"),
            closed=lambda: got.append("closed"),
            timeout=30,
        )
        ask = await shown_ask(app, pilot)
        assert await pilot.click(ask, offset=on_words(ask))
        await pilot.pause(0.1)
        return [*got, *(["still shown"] if asks(app) else [])]

    assert drive(go) == ["still shown"]


def _at(x: int, y: int) -> dict[str, Any]:
    """A mouse event's fields at screen cell (x, y), button 1, as the driver gives them."""
    return {
        **{"x": x, "y": y, "delta_x": 0, "delta_y": 0, "button": 1},
        **{"shift": False, "meta": False, "ctrl": False, "screen_x": x, "screen_y": y},
    }


@pytest.mark.parametrize("released", ["on-the-words", "moved-under-the-pointer", "on-the-button"])
def test_a_press_on_the_button_presses_only_when_released_on_it(released: str) -> None:
    """A press that goes down on the button and comes up on the words presses nothing; down
    and up on it, it presses (tester-stability's NIT 1, mutant O4). The events come as the
    driver sends them, and Textual makes the release a click on the toast. A release moved to
    the words is a drag already; the case only the button's own look catches is the pointer
    held still while a new toast moves the ask down under it, so the same cell is its words."""

    async def go(app: Host, pilot: Pilot[None]) -> list[str]:
        got: list[str] = []
        toasts.show_ask(
            app,
            WORDS,
            button=star.BUTTON,
            pressed=lambda: got.append("pressed"),
            closed=lambda: got.append("closed"),
            timeout=30,
        )
        ask = await shown_ask(app, pilot)
        top = ask.region.offset
        press = top + on_button(ask)
        release = top + on_words(ask) if released == "on-the-words" else press
        app.post_message(events.MouseDown(app.screen, **_at(*press)))
        if released == "moved-under-the-pointer":
            await pilot.pause(0.05)
            _toast_now(app, "another word")  # newest on top: the ask moves down under it
            assert await until(pilot, lambda: laid_out(app) and ask.region.y > top.y)
            assert ask.region.contains(*press), "the pointer is still on the ask"
            assert ask.content_region.bottom - 1 != press[1], "but no longer on its button"
        else:
            app.post_message(events.MouseMove(app.screen, **_at(*release)))
        app.post_message(events.MouseUp(app.screen, **_at(*release)))
        await pilot.pause(0.2)
        return [*got, *(["still shown"] if asks(app) else [])]

    expected = ["pressed"] if released == "on-the-button" else ["still shown"]
    assert drive(go) == expected


def test_time_stops_under_the_pointer(toast_clock: ToastClock) -> None:  # noqa: F811
    """Under the pointer, the ask's time does not run out: still shown once twice its time has
    passed. On the test's clock (``tests.toast_clock``): an ask's time runs from when it is
    raised, laid out or not, and on wall time its 2 s were over before a busy runner had laid it
    out (py3.11-ambient-proxy-down, run 52901696931)."""

    async def go(app: Host, pilot: Pilot[None]) -> tuple[bool, bool, list[str]]:
        got: list[str] = []
        toasts.show_ask(
            app,
            WORDS,
            button=star.BUTTON,
            pressed=lambda: got.append("pressed"),
            closed=lambda: got.append("closed"),
            timeout=2.0,
        )
        ask = await shown_ask(app, pilot)
        assert await pilot.hover(ask, offset=on_words(ask))
        stopped = await until(pilot, lambda: math.isinf(ask._notification.time_left))
        toast_clock.advance(4.0)
        ask._expire()  # what its timer would do, had it kept one
        await settle_page(app)
        return stopped, bool(asks(app)), got

    assert drive(go) == (True, True, [])


# --- the engine in the app: the four good moments --------------------------------------------


def test_a_win_asks_once_three_tasks_are_done_and_another_reaches_done(
    tmp_path: Path, seams: Seams
) -> None:
    seed(tmp_path, ("prj_a", "a", "able-ant"))
    _state()

    async def go(app: Host, pilot: Pilot[None]) -> tuple[list[str], list[str], int]:
        asker = await ready(app, pilot, seams)
        asker.star_frame({}, board_seq=10)  # the first look: where to start
        _done(2)
        asker.star_frame({}, board_seq=12, tasks_done=2)
        await pilot.pause(0.3)
        before = headlines(app)
        _done(1)
        asker.star_frame({}, board_seq=13, tasks_done=1)
        await until(pilot, lambda: bool(asks(app)))
        return before, headlines(app), star.load_state().asks

    before, after, counted = drive(go)
    assert before == [], "two wins: no ask"
    assert after == [star_card.HEADLINES["win"]]
    assert len(seams.gh.calls) == 1, "one gh check, before it showed"
    # Read as the card shows: the ask is counted before it shows (Windows CI, run 49629776046,
    # read 0 here once the app had quit: the write was queued behind the card).
    assert counted == star.load_state().asks == 1


def test_a_calm_moment_asks_after_half_an_hour_of_work_when_every_agent_is_idle(
    seams: Seams,
) -> None:
    _state()

    async def go(app: Host, pilot: Pilot[None]) -> tuple[list[str], list[str]]:
        asker = await ready(app, pilot, seams)
        busy = {"prj_a": [_row("working")]}
        quiet = {"prj_a": [_row("waiting")]}
        for _ in range(30):  # 15 minutes of work, then quiet: not yet
            asker.star_frame(busy)
            seams.clock.move(seconds=30)
        asker.star_frame(quiet)
        await pilot.pause(0.3)
        early = headlines(app)
        for _ in range(31):
            asker.star_frame(busy)
            seams.clock.move(seconds=30)
        app.snapshot = SimpleNamespace(agents=quiet)
        asker.star_frame(quiet)
        await until(pilot, lambda: bool(asks(app)))
        return early, headlines(app)

    early, asked = drive(go)
    assert early == []
    assert asked == [star_card.HEADLINES["calm"]]


def test_a_frame_late_by_a_sleep_counts_no_half_hour_of_work(seams: Seams) -> None:
    _state()

    async def go(app: Host, pilot: Pilot[None]) -> timedelta:
        asker = await ready(app, pilot, seams)
        asker.star_frame({"prj_a": [_row("working")]})
        seams.clock.move(hours=3)
        asker.star_frame({"prj_a": [_row("waiting")]})
        await pilot.pause(0.2)
        assert asks(app) == []
        return asker.work

    assert drive(go) == star_ask.FRAME_GAP_AT_MOST


AT_REST = ("waiting", "exited")
"""The rows of a calm moment, as the review's ruling names them."""


@pytest.mark.parametrize("then", get_args(FleetAgentState))
def test_a_calm_moment_is_every_agent_at_rest_and_no_other_state(seams: Seams, then: str) -> None:
    """MINOR 1 of the review: after half an hour of work, only a frame whose every agent waits
    or has exited is "All quiet: your agents are done for now". An agent at its usage limit,
    paused, lost, unknown or asking for attention is not done; one still working is not."""
    _state()

    async def go(app: Host, pilot: Pilot[None]) -> list[str]:
        asker = await ready(app, pilot, seams)
        await _worked_half_an_hour(asker, seams)
        frame = {"prj_a": [_row(then)]}
        app.snapshot = SimpleNamespace(agents=frame)
        asker.star_frame(frame)
        await until(pilot, lambda: bool(asks(app)), seconds=8.0 if then in AT_REST else 0.5)
        return headlines(app)

    asked = drive(go)
    if then in AT_REST:
        assert asked == [star_card.HEADLINES["calm"]]
    else:
        assert asked == [], f"{then}: not done, so no 'All quiet'"
        assert seams.gh.calls == []


@pytest.mark.parametrize(
    "rows",
    [("waiting", "limited"), ("exited", "paused"), ("waiting", "unknown"), ()],
    ids=["one-limited", "one-paused", "one-unknown", "no-agents"],
)
def test_one_agent_not_at_rest_or_none_at_all_is_no_calm_moment(
    seams: Seams, rows: tuple[str, ...]
) -> None:
    _state()

    async def go(app: Host, pilot: Pilot[None]) -> int:
        asker = await ready(app, pilot, seams)
        await _worked_half_an_hour(asker, seams)
        frame = {"prj_a": [_row(state, f"coder-{n}") for n, state in enumerate(rows)]}
        app.snapshot = SimpleNamespace(agents=frame)
        asker.star_frame(frame)
        await pilot.pause(0.4)
        return len(asks(app))

    assert drive(go) == 0
    assert seams.gh.calls == []


def test_the_fifth_day_asks_once_the_two_minutes_after_the_open_have_passed(
    seams: Seams, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(star, "START_WAIT", timedelta(seconds=0.2))
    days = [(START - timedelta(days=n)).astimezone().date().isoformat() for n in (4, 3, 2, 1)]
    _state(open_days=days)

    async def go(app: Host, pilot: Pilot[None]) -> list[str]:
        asker = StarAsk(app)
        asker.star_opened()
        assert await until(pilot, lambda: asker.ready)
        seams.clock.move(minutes=1)
        await until(pilot, lambda: bool(asks(app)))
        return headlines(app)

    assert drive(go) == [star_card.HEADLINES["days"]]


def test_the_fifth_day_s_timer_itself_waits_out_the_minutes_after_the_open(
    seams: Seams, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NIT 5 (a05): the clock runs as time does and nothing moves it by hand, so the 5th
    day's look must itself come after ``star.START_WAIT`` (1.5 s here). One that came at 1 s
    found rlx opened too recently, and the day's ask was lost for good."""
    monkeypatch.setattr(star, "START_WAIT", timedelta(seconds=1.5))
    began = time.monotonic()
    monkeypatch.setattr(star, "_now", lambda: START + timedelta(seconds=time.monotonic() - began))
    days = [(START - timedelta(days=n)).astimezone().date().isoformat() for n in (4, 3, 2, 1)]
    _state(open_days=days)

    async def go(app: Host, pilot: Pilot[None]) -> list[str]:
        StarAsk(app).star_opened()
        await until(pilot, lambda: bool(asks(app)), seconds=10.0)
        return headlines(app)

    assert drive(go) == [star_card.HEADLINES["days"]]


def test_an_update_asks_only_after_its_note_has_gone_never_beside_it(
    seams: Seams, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The note stays well past the wait for it to show at all (``NOTE_SHOWS_WITHIN``, made
    short here): seen, it is waited out, however long it stays."""
    monkeypatch.setattr(star_ask, "NOTE_SHOWS_WITHIN", 0.2)
    _state()

    async def go(app: Host, pilot: Pilot[None]) -> tuple[list[str], list[str], list[str]]:
        asker = StarAsk(app)
        asker.star_opened()
        assert await until(pilot, lambda: asker.ready)
        app.notify(ui_app.RESTART_AFTER_UPDATE, timeout=60, markup=False)
        # Within the 2 minutes after the open: an update need not wait them.
        asker.star_updated(ui_app.RESTART_AFTER_UPDATE)
        await pilot.pause(1.0)  # five times the wait for the note to show
        beside = headlines(app)
        note = next(n for n in app._notifications if n.message == ui_app.RESTART_AFTER_UPDATE)
        app._unnotify(note)
        await until(pilot, lambda: bool(asks(app)))
        return beside, headlines(app), said(app)

    beside, asked, shown = drive(go)
    assert beside == []
    assert asked == [star_card.HEADLINES["updated"]]
    assert ui_app.RESTART_AFTER_UPDATE not in shown


def test_another_release_since_the_last_open_is_an_update_too(seams: Seams) -> None:
    _state(version="0.10.2")

    async def go(app: Host, pilot: Pilot[None]) -> list[str]:
        StarAsk(app).star_opened()
        await until(pilot, lambda: bool(asks(app)))
        return headlines(app)

    assert drive(go) == [star_card.HEADLINES["updated"]]


@pytest.mark.parametrize("bound", [0.5, 60.0], ids=["still-busy-at-the-bound", "control"])
def test_the_update_waits_for_every_toast_to_go_and_at_most_a_minute(
    seams: Seams, monkeypatch: pytest.MonkeyPatch, bound: float
) -> None:
    """MINOR 2 of the review: the update's ask waits until no other toast shows, then
    ``star.AFTER_NOTE_SECONDS``. Toasts still showing ``QUIET_WAIT_AT_MOST`` after the update
    was said (0.5 s here, against the control's minute): no ask for this update."""
    monkeypatch.setattr(star_ask, "QUIET_WAIT_AT_MOST", bound)
    _state(version="0.10.2")

    async def go(app: Host, pilot: Pilot[None]) -> tuple[int, int]:
        _toast_now(app, "another word")
        asker = StarAsk(app)
        asker.star_opened()
        assert await until(pilot, lambda: asker.ready)
        await pilot.pause(1.0)  # twice the short bound, ten times the wait after
        beside = len(asks(app))
        _clear(app)
        await until(pilot, lambda: bool(asks(app)), seconds=8.0 if bound > 1 else 0.8)
        return beside, len(asks(app))

    beside, after = drive(go)
    assert beside == 0, "never beside another toast"
    assert after == (1 if bound > 1 else 0)


def test_the_update_s_ask_comes_only_once_no_toast_has_shown_for_the_wait_after(
    seams: Seams, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wait after the last toast goes (``star.AFTER_NOTE_SECONDS``, 10 s; 0.5 s here) is
    waited in full, not just till the next look (tester-stability's 8903 MINOR 1, mutant F13).

    The ask is timed from the clear on the wall clock, the clock the engine's looks keep: the
    first look after the clear starts the quiet, so the ask cannot be seen sooner than the
    wait after the clear however slow the runner, while a look that skipped the wait asks a
    look or two after it (0.05 s each here). It comes at all within the slow runner's bound."""
    monkeypatch.setattr(star, "AFTER_NOTE_SECONDS", 0.5)
    _state(version="0.10.2")

    async def go(app: Host, pilot: Pilot[None]) -> tuple[int, float | None]:
        _toast_now(app, "another word")
        asker = StarAsk(app)
        asker.star_opened()
        assert await until(pilot, lambda: asker.ready)
        await pilot.pause(0.8)  # more than the wait after: the toast alone holds the ask back
        beside = len(asks(app))
        cleared = time.monotonic()
        _clear(app)
        if not await until(pilot, lambda: bool(asks(app))):
            return beside, None
        return beside, time.monotonic() - cleared

    beside, after = drive(go)
    assert beside == 0, "never beside another toast"
    assert after is not None, "no ask once the toast had gone"
    assert after >= star.AFTER_NOTE_SECONDS, f"the ask came {after:.2f} s after the clear"


def test_a_toast_that_comes_while_gh_is_asked_sends_the_update_s_ask_back_to_wait(
    seams: Seams, monkeypatch: pytest.MonkeyPatch
) -> None:
    _state(version="0.10.2")
    host: list[Host] = []

    def gh_meanwhile(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        host[0].call_from_thread(_toast_now, host[0], "another word")
        return seams.gh(args)

    monkeypatch.setattr(star, "_gh", gh_meanwhile)

    async def go(app: Host, pilot: Pilot[None]) -> tuple[int, int]:
        host.append(app)
        StarAsk(app).star_opened()
        assert await until(pilot, lambda: bool(seams.gh.calls))
        await pilot.pause(0.6)
        beside = len(asks(app))
        _clear(app)
        await until(pilot, lambda: bool(asks(app)))
        return beside, len(asks(app))

    assert drive(go) == (0, 1)
    assert len(seams.gh.calls) == 1, "the look after the wait used the day's answer"


# --- the app's own rules ----------------------------------------------------------------------


@pytest.mark.parametrize("rule", ["needs-you", "dialog", "silenced", "setting-off", "start-wait"])
def test_each_app_rule_blocks_the_ask_and_asks_gh_nothing(seams: Seams, rule: str) -> None:
    _state()

    async def go(app: Host, pilot: Pilot[None]) -> list[str]:
        asker = StarAsk(app)
        asker.star_opened()
        assert await until(pilot, lambda: asker.ready)
        if rule != "start-wait":
            seams.clock.move(minutes=5)
        if rule == "needs-you":
            app.snapshot = SimpleNamespace(agents={"prj_a": [_row("attention")]})
        elif rule == "dialog":
            await app.push_screen(Dialog())
        elif rule == "silenced":
            app.silenced = True
        elif rule == "setting-off":
            app.ui_shown = UiSettings(ask_for_star=False)
            assert asker.done_after() is None, "off: the frame reads nothing of the board"
        asker.consider(star.CALM)
        await pilot.pause(0.3)
        return headlines(app)

    assert drive(go) == []
    assert seams.gh.calls == []


def test_a_switch_turned_off_in_another_asq_is_read_before_gh(seams: Seams) -> None:
    """NIT 5 (a01), and tester-stability's MINOR 1 (b): this app's copy of the settings says
    on, ``config.toml`` says off (turned off in another asq, or by ``rlx config set``): the look
    reads the file before ``gh`` and asks nothing."""
    from aisquare.core.config import load_config

    _state()
    settings_service.set_display_choice("ask_for_star", False)
    assert load_config().ui.ask_for_star is False, "config.toml says off"

    async def go(app: Host, pilot: Pilot[None]) -> tuple[int, bool]:
        asker = await ready(app, pilot, seams)
        assert app.ui_shown.ask_for_star is True
        asker.consider(star.CALM)
        assert await until(pilot, lambda: not asker.looking)
        await pilot.pause(0.2)
        return len(asks(app)), asker.asked

    assert drive(go) == (0, False)
    assert seams.gh.calls == []


@pytest.mark.parametrize("meanwhile", ["needs-you", "dialog", "silenced", "setting-off", "asked"])
def test_a_rule_broken_while_gh_is_asked_holds_the_ask_back(
    seams: Seams, monkeypatch: pytest.MonkeyPatch, meanwhile: str
) -> None:
    """NIT 5 (a06), and tester-stability's MINOR 1 (a): the rules are read again after the look
    at ``gh``; what changed while it was held (a need, a dialog pushed, silence, the switch, an
    ask shown) holds this ask back."""
    _state()
    host: list[tuple[Host, StarAsk]] = []

    def gh_meanwhile(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        app, asker = host[0]
        if meanwhile == "needs-you":
            app.snapshot = SimpleNamespace(agents={"prj_a": [_row("attention")]})
        elif meanwhile == "dialog":
            app.call_from_thread(app.push_screen, Dialog())  # held until it is up
        elif meanwhile == "silenced":
            app.silenced = True
        elif meanwhile == "setting-off":
            app.ui_shown = UiSettings(ask_for_star=False)
        else:
            asker.asked = True
        return seams.gh(args)

    monkeypatch.setattr(star, "_gh", gh_meanwhile)

    async def go(app: Host, pilot: Pilot[None]) -> int:
        asker = await ready(app, pilot, seams)
        host.append((app, asker))
        asker.consider(star.CALM)
        assert await until(pilot, lambda: bool(seams.gh.calls) and not asker.looking)
        await pilot.pause(0.2)
        return len(asks(app))

    assert drive(go) == 0
    assert len(seams.gh.calls) == 1
    assert star.load_state().asks == 0, "no ask shown, none counted"


def asks_on_any_screen(app: App[Any]) -> int:
    """The asks on every screen of the stack: a card shown before a dialog came stays on the
    screen under it, where :func:`asks` (the screen on top) does not look."""
    cards = [card for screen in app.screen_stack for card in screen.query(StarCard)]
    return len([card for card in cards if not card.gone]) + sum(
        len(screen.query(AskToast)) for screen in app.screen_stack
    )


Held = tuple[threading.Event, threading.Event]
"""A held ``star.record_ask``: (its write begun, let go)."""


@pytest.fixture
def held_write(monkeypatch: pytest.MonkeyPatch) -> Iterator[Held]:
    """``star.record_ask`` held until the test lets it go: (begun, let go). A safety timer lets
    it go after 20 s, so a broken test fails its own waits and never hangs the run."""
    begun, let_go = threading.Event(), threading.Event()
    record = star.record_ask

    def held() -> bool:
        begun.set()
        let_go.wait(30)
        return record()

    monkeypatch.setattr(star, "record_ask", held)
    safety = threading.Timer(20, let_go.set)
    safety.start()
    yield begun, let_go
    let_go.set()
    safety.cancel()


def test_an_ask_is_counted_in_star_json_before_it_shows(seams: Seams, held_write: Held) -> None:
    """The ask is counted and rested in ``star.json`` before it shows. It showed first, with the
    write queued on a worker behind it, so a quit right as it showed could end the app before
    the write ran, and the next run asked again (Windows CI, run 49629776046: the card was up
    and ``star.json`` still said 0 asks). With the write held: nothing shows. Let go: the card,
    the count already in the file as it shows."""
    begun, let_go = held_write
    _state()

    async def go(app: Host, pilot: Pilot[None]) -> tuple[tuple[int, int], tuple[int, int]]:
        asker = await ready(app, pilot, seams)
        asker.consider(star.CALM)
        assert await until(pilot, begun.is_set), "the ask's write never began"
        await pilot.pause()
        held = (asks_on_any_screen(app), star.load_state().asks)
        let_go.set()
        assert await until(pilot, lambda: bool(asks(app)))
        return held, (asks_on_any_screen(app), star.load_state().asks)

    held, shown = drive(go)
    assert held == (0, 0), "nothing shows while the ask's count is being written"
    assert shown == (1, 1), "the card shows with its count in star.json"


@pytest.mark.parametrize("meanwhile", ["needs-you", "dialog", "silenced", "setting-off"])
def test_a_rule_broken_while_the_ask_is_written_holds_it_back_counted(
    seams: Seams, held_write: Held, meanwhile: str
) -> None:
    """A need, a dialog, silence or the switch turned off, come while the ask was being written:
    it does not show. It was counted and rested, as one closed: the app never asks at such a
    moment, and asks less rather than again."""
    begun, let_go = held_write
    _state()

    async def go(app: Host, pilot: Pilot[None]) -> tuple[int, bool]:
        asker = await ready(app, pilot, seams)
        asker.consider(star.CALM)
        assert await until(pilot, begun.is_set), "the ask's write never began"
        if meanwhile == "needs-you":
            app.snapshot = SimpleNamespace(agents={"prj_a": [_row("attention")]})
        elif meanwhile == "dialog":
            await app.push_screen(Dialog())
        elif meanwhile == "silenced":
            app.silenced = True
        else:
            app.ui_shown = UiSettings(ask_for_star=False)
        let_go.set()
        await settle_workers(app, group=star_ask.STAR_WORKER)
        await pilot.pause()
        return asks_on_any_screen(app), asker.asked

    assert drive(go) == (0, True), "not shown, and no other ask in this run"
    state = star.load_state()
    assert state.asks == 1 and state.snoozed_until is not None, "counted and rested"


@pytest.mark.parametrize("meanwhile", ["a-toast", "the-reopen-s-trouble"])
def test_an_update_rule_broken_while_its_ask_is_written_holds_it_back_counted(
    seams: Seams, held_write: Held, meanwhile: str
) -> None:
    """MINOR 4 of review 13282 and MINOR 2 of tester-fu4 (13305): the update's own two rules,
    read again as its ask shows after the write. Never beside another toast: one that came
    while the ask was looked at held it back, one raised while its count was written did not,
    and the ask showed beside it. Never after the one-click update's reopen found trouble
    with the agents (``reattach_said(True)``): said during the write, the ask showed after it.
    Now neither shows it: counted and rested, as for the app's other rules. Without either,
    the same ask shows (the control in
    :func:`test_another_release_since_the_last_open_is_an_update_too`)."""
    begun, let_go = held_write
    _state(version="0.10.2")

    async def go(app: Host, pilot: Pilot[None]) -> tuple[int, bool]:
        asker = StarAsk(app)
        asker.star_opened()
        assert await until(pilot, begun.is_set), "the update's ask's write never began"
        if meanwhile == "a-toast":
            _toast_now(app, "another word")
        else:
            asker.reattach_said(True)
        let_go.set()
        await settle_workers(app, group=star_ask.STAR_WORKER)
        await pilot.pause()
        return asks_on_any_screen(app), asker.asked

    assert drive(go) == (0, True), "not shown, and no other ask in this run"
    state = star.load_state()
    assert state.asks == 1 and state.snoozed_until is not None, "counted and rested"


def test_an_ask_whose_count_cannot_be_written_does_not_show(
    seams: Seams, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``star.json`` cannot be written (a home that refuses the write): no ask shows, since
    the next run would not know of it and would ask again."""
    _state()
    monkeypatch.setattr(star, "save_state", lambda _state, path=None: False)

    async def go(app: Host, pilot: Pilot[None]) -> tuple[int, bool]:
        asker = await ready(app, pilot, seams)
        asker.consider(star.CALM)
        assert await until(pilot, lambda: bool(seams.gh.calls) and not asker.looking)
        await settle_workers(app, group=star_ask.STAR_WORKER)
        await pilot.pause()
        return asks_on_any_screen(app), asker.asked

    assert drive(go) == (0, True)
    assert len(seams.gh.calls) == 1


def test_one_ask_per_run_and_a_look_that_finds_it_starred_never_asks(seams: Seams) -> None:
    _state()

    async def go(app: Host, pilot: Pilot[None]) -> int:
        asker = await ready(app, pilot, seams)
        asker.consider(star.CALM)
        await until(pilot, lambda: bool(asks(app)))
        close(asks(app)[0])
        await pilot.pause(0.05)
        star.save_state(star.StarState(first_seen=START - timedelta(days=10)))  # not even snoozed
        asker.consider(star.DAYS)
        await pilot.pause(0.3)
        return len(asks(app))

    assert drive(go) == 0
    assert len(seams.gh.calls) == 1

    star.reset_state()
    _state()
    seams.gh.check = (0, "")

    async def starred(app: Host, pilot: Pilot[None]) -> tuple[int, bool, int | None]:
        asker = await ready(app, pilot, seams)
        asker.consider(star.CALM)
        await until(pilot, lambda: asker.starred)
        return len(asks(app)), asker.starred, asker.done_after()

    assert drive(starred) == (0, True, None)
    assert star.load_state().starred is True


# --- what each click does ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "toast", "pages"),
    [
        ("gh-works", star.STARRED_SAID, []),
        ("gh-missing", star.OPENED_SAID, [star.PAGE]),
        ("logged-out", star.OPENED_SAID, [star.PAGE]),
        ("403", star.OPENED_SAID, [star.PAGE]),
        ("headless", star.ADDRESS_SAID, [star.PAGE]),
    ],
)
def test_clicking_star_does_what_its_case_says(
    seams: Seams, monkeypatch: pytest.MonkeyPatch, case: str, toast: str, pages: list[str]
) -> None:
    _state()
    if case == "gh-missing":
        monkeypatch.setattr(star, "_gh_found", lambda _name: None)
    elif case in ("logged-out", "headless"):
        seams.gh.put = (4, "To get started with GitHub CLI, please run:  gh auth login")
    elif case == "403":
        seams.gh.put = (1, "gh: Resource not accessible by personal access token (HTTP 403)")
    if case == "headless":

        def headless(url: str) -> bool:
            seams.pages.append(url)
            return False

        monkeypatch.setattr(star, "_open_url", headless)

    async def go(app: Host, pilot: Pilot[None]) -> tuple[str | None, list[str]]:
        asker = await ready(app, pilot, seams)
        asker.consider(star.DAYS)
        card = await shown_card(app, pilot)
        assert await pilot.click("#star-card-star")
        assert await until(pilot, lambda: card.outcome is not None)
        return card.outcome, said(app)

    outcome, toasts_said = drive(go)
    assert outcome == toast, "said in place, in the card"
    assert toasts_said == [], "no toast beside it"
    assert seams.pages == pages
    state = star.load_state()
    assert state.starred is (case == "gh-works")
    assert (state.opened_page_at is not None) is (case != "gh-works")


def test_the_close_snoozes_eight_days_and_the_next_good_moment_after_them_asks(
    seams: Seams,
) -> None:
    _state()

    async def go(app: Host, pilot: Pilot[None]) -> None:
        asker = await ready(app, pilot, seams)
        asker.consider(star.DAYS)
        await shown_card(app, pilot)
        assert await pilot.click("#star-card-not-now")
        assert await until(pilot, lambda: not asks(app))
        await settle_workers(app, group=star_ask.STAR_WORKER)  # the snooze, off the UI thread

    drive(go)
    closed_at = seams.clock.at
    assert star.load_state().snoozed_until == closed_at + timedelta(days=8)

    seams.clock.move(days=7)

    async def too_soon(app: Host, pilot: Pilot[None]) -> int:
        asker = await ready(app, pilot, seams)
        asker.consider(star.DAYS)
        await pilot.pause(0.3)
        return len(asks(app))

    assert drive(too_soon) == 0
    seams.clock.move(days=1)

    async def after(app: Host, pilot: Pilot[None]) -> int:
        asker = await ready(app, pilot, seams)
        asker.consider(star.DAYS)
        await until(pilot, lambda: bool(asks(app)))
        return len(asks(app))

    assert drive(after) == 1


def test_an_ask_left_to_time_out_snoozes_eight_days(
    seams: Seams, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(star, "ASK_SECONDS", 0.3)
    _state()

    async def go(app: Host, pilot: Pilot[None]) -> datetime:
        asker = await ready(app, pilot, seams)
        asker.consider(star.DAYS)
        await until(pilot, lambda: bool(asks(app)))
        shown_at = seams.clock.at
        seams.clock.move(minutes=1)
        await until(pilot, lambda: not asks(app))
        await settle_workers(app, group=star_ask.STAR_WORKER)  # the snooze, off the UI thread
        return shown_at

    drive(go)
    assert star.load_state().snoozed_until == seams.clock.at + timedelta(days=8)


def test_the_ask_is_never_a_need(seams: Seams) -> None:
    """RELAX: an ask shown, pressed and thanked rings no bell and pushes nothing to a phone;
    any toast is information; the engine imports nothing that writes a need, a push, a tray
    badge or an OS notification."""
    _state()

    async def go(app: Host, pilot: Pilot[None]) -> list[str]:
        asker = await ready(app, pilot, seams)
        asker.consider(star.DAYS)
        card = await shown_card(app, pilot)
        severities: list[str] = [t._notification.severity for t in app.screen.query(Toast)]
        assert await pilot.click("#star-card-star")
        assert await until(pilot, lambda: card.outcome == star.STARRED_SAID)
        return [*severities, *(n.severity for n in app._notifications)]

    assert set(drive(go)) <= {"information"}
    assert seams.rang == [] and seams.pushed == []
    for module in (star, star_ask, star_card):
        source = Path(module.__file__ or "").read_text()
        imports = [
            line for line in source.splitlines() if line.lstrip().startswith(("import ", "from "))
        ]
        for word in ("remote_push", "remote_needs", "tray", "notifier", "sound"):
            assert not [line for line in imports if word in line], (module.__name__, word)
        for call in (".bell(", "need_bell", "osascript", "notify-send"):
            assert call not in source, (module.__name__, call)


def test_star_json_is_read_and_written_off_the_ui_thread(
    seams: Seams, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NIT 2 of the review: the open, a look, the ask shown and closed: every read and write
    of ``star.json`` on a thread worker, none on the UI thread (atomic's rename retries on a
    contended Windows file)."""
    days = [(START - timedelta(days=n)).astimezone().date().isoformat() for n in (4, 3, 2, 1)]
    _state(open_days=days)
    on_ui: list[str] = []
    for name in ("load_state", "save_state"):
        real = getattr(star, name)

        def watched(*args: Any, _real: Any = real, _name: str = name, **kwargs: Any) -> Any:
            if threading.current_thread() is threading.main_thread():
                on_ui.append(_name)
            return _real(*args, **kwargs)

        monkeypatch.setattr(star, name, watched)

    async def go(app: Host, pilot: Pilot[None]) -> None:
        asker = await ready(app, pilot, seams)
        asker.consider(star.CALM)
        await until(pilot, lambda: bool(asks(app)))
        close(asks(app)[0])
        await settle_workers(app, group=star_ask.STAR_WORKER)

    drive(go)
    assert on_ui == []
    assert star.load_state().asks == 1


# --- the wiring in FleetApp -------------------------------------------------------------------


def test_the_frame_read_counts_the_tasks_done_in_its_own_session(tmp_path: Path) -> None:
    seed(tmp_path, ("prj_a", "a", "able-ant"))
    _done(1)

    unasked = ui_app._read_fleet(False)
    first = ui_app._read_fleet(False, done_after=-1)
    _done(2)
    later = ui_app._read_fleet(False, done_after=first.board_seq)

    assert (unasked.board_seq, unasked.tasks_done) == (None, 0), "not asked: nothing read"
    assert first.board_seq is not None and first.tasks_done == 0, "the first look: where only"
    assert later.board_seq == first.board_seq + 2 and later.tasks_done == 2


def test_a_failing_look_at_the_board_loses_no_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(tmp_path, ("prj_a", "a", "able-ant"))

    def broken(*_args: object) -> tuple[int, int]:
        raise RuntimeError("no such column")

    monkeypatch.setattr(ui_app, "read_done", broken)
    read = ui_app._read_fleet(False, done_after=0)

    assert read.error is None and [p.id for p in read.projects] == ["prj_a"]
    assert (read.board_seq, read.tasks_done) == (None, 0)


def _fleet(fn: Callable[[FleetApp, Pilot[None]], Awaitable[T]], **kwargs: Any) -> T:
    async def run() -> T:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [], **kwargs)
        async with app.run_test(size=(140, 40), notifications=True) as pilot:
            await settle_page(app)
            return await fn(app, pilot)

    return asyncio.run(run())


def test_an_app_a_test_builds_has_no_star_engine_and_reads_nothing_for_it(
    tmp_path: Path,
    script: Script,  # noqa: F811
) -> None:
    seed(tmp_path, ("prj_a", "a", "able-ant"))

    async def go(app: FleetApp, pilot: Pilot[None]) -> object:
        return app._star

    assert _fleet(go) is None


def test_in_fleetapp_a_task_reaching_done_asks_through_the_frame_read(
    tmp_path: Path,
    script: Script,  # noqa: F811
    seams: Seams,
) -> None:
    seed(tmp_path, ("prj_a", "a", "able-ant"))
    script["prj_a"] = [_row("waiting")]
    _state()
    _done(3, at=START - timedelta(days=1))

    async def go(app: FleetApp, pilot: Pilot[None]) -> list[str]:
        engine = app._star
        assert engine is not None
        assert await until(pilot, lambda: engine.ready)
        seams.clock.move(minutes=5)
        app.refresh_data()  # the first look learns where to start
        assert await until(pilot, lambda: engine.done_seq is not None)
        _done(1)
        app.refresh_data()
        await until(pilot, lambda: bool(asks(app)))
        return headlines(app)

    assert _fleet(go, star=True) == [star_card.HEADLINES["win"]]
    assert seams.rang == []


def test_in_fleetapp_the_update_note_is_followed_by_the_ask_not_joined(
    tmp_path: Path,
    script: Script,  # noqa: F811
    seams: Seams,
) -> None:
    seed(tmp_path, ("prj_a", "a", "able-ant"))
    script["prj_a"] = [_row("waiting")]
    _state()

    async def go(app: FleetApp, pilot: Pilot[None]) -> tuple[list[str], list[str]]:
        engine = app._star
        assert engine is not None
        assert await until(pilot, lambda: engine.ready)
        await pilot.pause(0.5)
        beside = headlines(app)
        note = next(n for n in app._notifications if n.message == ui_app.RESTART_AFTER_UPDATE)
        app._unnotify(note)
        await until(pilot, lambda: bool(asks(app)))
        return beside, headlines(app)

    beside, asked = _fleet(go, star=True, restart_check=lambda _alive: True)
    assert beside == []
    assert asked == [star_card.HEADLINES["updated"]]


@pytest.mark.parametrize("reopen", ["reattached", "failed", "no-record", "error"])
def test_in_fleetapp_the_update_s_ask_waits_for_the_reopen_and_never_follows_trouble(
    tmp_path: Path,
    script: Script,  # noqa: F811
    seams: Seams,
    monkeypatch: pytest.MonkeyPatch,
    reopen: str,
) -> None:
    """MINOR 2 of the review, its probe's shape: a one-click update's reopen (``after_update``)
    into a release ``star.json`` did not record. The release change says "updated" first
    (``star_updated(None)``); the reopen's word on the agents comes later. The ask waits for it,
    never shows beside it, and follows only a reopen that went well: a restart that failed,
    no record to take or an error is a warning or an error, and no ask follows it."""
    seed(tmp_path, ("prj_a", "a", "able-ant"))
    script["prj_a"] = [_row("waiting")]
    _state(version="0.10.2")
    word_due = threading.Event()

    def reattach() -> updates.Reattached | None:
        word_due.wait(10)
        if reopen == "error":
            raise RuntimeError("the record is unreadable")
        if reopen == "no-record":
            return None
        if reopen == "failed":
            return updates.Reattached(
                previous="0.10.2", version=__version__, failed=(("coder-2", "pane gone"),)
            )
        return updates.Reattached(previous="0.10.2", version=__version__, kept=("coder-1",))

    monkeypatch.setattr(updates, "reattach_after_update", reattach)

    async def go(app: FleetApp, pilot: Pilot[None]) -> tuple[int, int, list[str], list[str]]:
        engine = app._star
        assert engine is not None
        assert await until(pilot, lambda: engine.ready and engine._update_due)
        await pilot.pause(0.6)  # many looks, no toast up: the reopen's word has yet to come
        waiting = len(asks(app))
        word_due.set()
        assert await until(pilot, lambda: bool(said(app)))
        await pilot.pause(0.6)
        beside = len(asks(app))
        words = said(app)
        _clear(app)
        await until(pilot, lambda: bool(asks(app)), seconds=8.0 if reopen == "reattached" else 1.0)
        return waiting, beside, words, headlines(app)

    waiting, beside, words, asked = _fleet(go, star=True, after_update=True)
    assert (waiting, beside) == (0, 0), words
    if reopen == "reattached":
        assert asked == [star_card.HEADLINES["updated"]]
        assert len(seams.gh.calls) == 1
    else:
        assert asked == [], f"{reopen}: {words}"
        # Not even a look for an ask that could not show (tester-stability's 8903 NIT 1).
        assert seams.gh.calls == [], f"{reopen}: gh asked"


# --- the off switch in App settings -----------------------------------------------------------


@pytest.mark.parametrize("size", [(60, 24), (80, 24), (120, 40), (200, 50)])
def test_the_app_settings_row_reads_whole_at_every_width_and_saves_off(
    size: tuple[int, int],
    script: Script,  # noqa: F811
) -> None:
    """App settings ▸ Display ▸ *Ask for a GitHub star now and then*: one line, whole, inside
    its tab at a phone-narrow 60 columns as at 200 (the K2b rule for a page's rows); a click
    turns it off in the file, ``[ui] ask_for_star``."""
    from textual.widgets import Checkbox, TabbedContent

    from aisquare.cli.ui.sidebar import AppSettingsSelected
    from aisquare.cli.ui.views.app_settings import DISPLAY_TAB
    from aisquare.core.config import load_config
    from tests.test_ui_shell import drive as drive_shell
    from tests.test_ui_shell import fleet_app, settle

    async def go(pilot: Pilot[None]) -> tuple[bool, int, str, bool]:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected())
        await settle(app)
        app.query_one("#app-settings-tabs", TabbedContent).active = DISPLAY_TAB
        await settle(app)
        row = app.query_one("#ui-ask-for-star", Checkbox)
        row.scroll_visible(animate=False)
        await settle(app)
        display = app.query_one("#display-settings")
        whole = row.region.area > 0 and display.region.contains_region(row.region)
        label = str(row.label)
        await pilot.click("#ui-ask-for-star")
        await settle(app)
        return whole, row.region.height, label, load_config().ui.ask_for_star

    whole, height, label, on = drive_shell(go, size=size)
    assert label == "Ask for a GitHub star now and then"
    assert whole and height == 1
    assert on is False, "the click saved it off"
