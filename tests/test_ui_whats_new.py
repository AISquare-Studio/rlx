"""WN1: *What's new* in the app (``cli.ui.whats_new``): when it opens by itself, what it gives way
to, what its buttons do, and that it fits.

Every test runs a real ``FleetApp`` over the suite's own store, with the example's notes
(``tests/fixtures/whats_new``) as what the package ships: a home that ran 0.10.5, opened by 0.10.6.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import shutil
import threading
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

import pytest
from textual import events
from textual.app import App
from textual.color import Color
from textual.pilot import Pilot
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static, Switch
from textual.widgets._toast import Toast

from aisquare.cli.ui import icons, quit_menu, star_card, whats_new, whats_new_scene
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.quit_menu import QuitMenu
from aisquare.cli.ui.sidebar import SettingsSelected
from aisquare.cli.ui.star_ask import StarAsk
from aisquare.cli.ui.star_card import StarCard
from aisquare.cli.ui.theme import contrast_ratio
from aisquare.cli.ui.views import tmux_page
from aisquare.cli.ui.views.app_settings import AppSettingsView
from aisquare.cli.ui.views.settings_hub import SettingsHubView
from aisquare.cli.ui.views.your_week import YourWeekView
from aisquare.cli.ui.whats_new import PlaceLink, WhatsNewNotes, WhatsNewScreen
from aisquare.cli.ui.whats_new_scene import Scene
from aisquare.core.config import PowerSaverSettings, load_config, save_config
from aisquare.core.store import store_session
from aisquare.services import agent_marks, managers, quit_choices, star, updates
from aisquare.services import whats_new as service
from aisquare.services.whats_new import Frame, Highlight, News, Notes
from tests.test_ui_shell import (  # noqa: F401
    Script,
    no_real_tmux,
    script,
    seed,
    settle,
    shown,
    status,
)
from tests.ui_workers import laid_out, settle_page, settle_until

T = TypeVar("T")
FIXTURES = Path(__file__).parent / "fixtures" / "whats_new"
EXAMPLE = FIXTURES / "0.10.6.toml"

pytestmark = pytest.mark.usefixtures("no_real_tmux", "script")


@pytest.fixture
def updated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home 0.10.5 ran in, opened by a 0.10.6 that ships the example's notes, by a person at a
    terminal. The folder the notes are in."""
    folder = tmp_path / "shipped"
    folder.mkdir()
    shutil.copy(EXAMPLE, folder)
    monkeypatch.setattr(service, "FOLDER", folder)
    monkeypatch.setattr(service, "__version__", "0.10.6")
    monkeypatch.setattr(updates, "__version__", "0.10.6")
    with store_session() as store:
        store.set_ui_state(updates.STARTED_KEY, "0.10.5")
    monkeypatch.setattr(star, "_terminal", lambda: None)
    monkeypatch.setattr(agent_marks, "agent_marks_in", lambda *_args: ())
    monkeypatch.setattr(quit_choices, "no_restart_line", lambda: None)
    monkeypatch.setattr(whats_new, "LOOK_EVERY", 0.02)
    monkeypatch.setattr(whats_new, "KEYS_AFTER", 0.01)
    seed(tmp_path, ("prj_a", "alpha", "amber-otter"))
    return folder


AT_MOST = 120.0
"""Seconds one rlx here runs. Each takes about one, and a few on a slow machine."""


class Stuck(KeyboardInterrupt):
    """The app went on past :data:`AT_MOST`. A ``KeyboardInterrupt``: the loop lets no other out."""


@contextlib.contextmanager
def limited() -> Iterator[None]:
    """At most :data:`AT_MOST`, from another thread: a loop that hangs ends no wait of its own."""
    here = ctypes.c_ulong(threading.get_ident())

    def stop() -> None:
        ctypes.pythonapi.PyThreadState_SetAsyncExc(here, ctypes.py_object(Stuck))

    timer = threading.Timer(AT_MOST, stop)
    timer.daemon = True
    timer.start()
    try:
        yield
    except Stuck:
        pytest.fail(f"rlx hangs: still busy after {AT_MOST:g} seconds")
    finally:
        timer.cancel()


def drive(
    fn: Callable[[Pilot[None], FleetApp], Awaitable[T]],
    *,
    size: tuple[int, int] = (140, 40),
    **options: Any,
) -> T:
    """``fn`` in an rlx a person opened, but for what ``options`` change."""

    async def run() -> T:
        app = FleetApp(
            refresh_seconds=3600,
            doctor=lambda: [],
            **{"whats_new": True, "restart_check": updates.restart_after_update, **options},
        )
        async with app.run_test(size=size, notifications=True) as pilot:
            await pilot.pause()
            await settle(app)
            return await fn(pilot, app)

    with limited():
        return asyncio.run(run())


def dialog(app: App[Any]) -> WhatsNewScreen | None:
    return next((s for s in app.screen_stack if isinstance(s, WhatsNewScreen)), None)


async def opened(app: FleetApp) -> WhatsNewScreen:
    """The dialog, on the screen and taking keys."""

    def there() -> bool:
        found = dialog(app)
        return found is not None and app.screen is found and found.takes_keys and laid_out(app)

    await settle_until(app, there)
    found = dialog(app)
    assert found is not None
    return found


async def stays_away(app: FleetApp, pilot: Pilot[None], seconds: float = 0.4) -> None:
    """It does not open, in many times the wait between two looks."""
    for _ in range(int(seconds / 0.05)):
        await pilot.pause(0.05)
        assert dialog(app) is None


def seen() -> str | None:
    with store_session() as store:
        return store.ui_state(service.SEEN_KEY)


def texts(screen: ModalScreen[Any]) -> list[str]:
    """Every word of the dialog on the screen, from the top; not the scene's."""
    there = [one for one in screen.query(Static).results(Static) if type(one) is Static]
    return [said for one in there if one.region.area and (said := shown(one))]


# --- it opens once ----------------------------------------------------------------------------


@pytest.mark.parametrize("way", ["escape", "enter", "click"])
def test_it_opens_as_rlx_starts_closes_with_one_key_and_never_comes_back(
    updated: Path, way: str
) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> list[str]:
        screen = await opened(app)
        words = texts(screen)
        assert screen.focused is screen.query_one("#whats-new-ok")
        if way == "click":
            await pilot.click("#whats-new-ok")
        else:
            await pilot.press(way)
        await settle_until(app, lambda: dialog(app) is None)
        await stays_away(app, pilot)
        assert app._whats_new is not None and app._whats_new.shown
        return words

    async def none(pilot: Pilot[None], app: FleetApp) -> None:
        await stays_away(app, pilot)

    words = drive(go)
    assert words[:6] == [
        "// new in rlx 0.10.6",
        "Everyone comes back",
        "↑ ↓ look at each",
        "▸",
        "Quit, and your agents come back",
        "Quit with your agents. Open rlx again and each is back where it was.",
    ]
    assert "See this again: Settings ▸ What's new" in words
    assert seen() == "0.10.6"
    drive(none)


def test_it_leaves_no_mark_rings_nothing_and_says_no_toast(
    updated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rang: list[str] = []
    monkeypatch.setattr(App, "bell", lambda _app: rang.append("bell"))

    async def go(pilot: Pilot[None], app: FleetApp) -> list[str]:
        if app._whats_new is not None:
            await opened(app)
            await pilot.press("escape")
            await settle_until(app, lambda: dialog(app) is None)
        await settle_page(app)
        assert [str(toast.render()) for toast in app.screen.query(Toast)] == []
        return sorted(f"{type(one).__name__}#{one.id}" for one in app.screen.query("*"))

    after = drive(go)
    assert after == drive(go, whats_new=False), "the app looks as one that never showed it"
    assert rang == []


def test_a_release_without_notes_starts_as_ever(
    updated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No engine, no worker, no read of the store: the folder's list of names is all it costs."""
    (updated / "0.10.6.toml").unlink()
    looked: list[str] = []
    monkeypatch.setattr(service, "news_due", lambda: looked.append("due"))

    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        await stays_away(app, pilot)
        assert app._whats_new is None
        app.action_whats_new()  # by its name alone: nothing opens, nothing is said
        await settle_page(app)
        assert dialog(app) is None

    drive(go)
    assert (looked, seen()) == ([], None)


GOOD = 'title = "T"\n[[highlight]]\nname = "N"\ntext = "Words."\n'


def _acts(rows: str, *seconds: str) -> str:
    """Notes whose scene has ``rows`` for each of ``seconds``."""
    return GOOD + "".join(
        f"[[highlight.frame]]\nseconds = {one}\nrows = '''{rows}'''\n" for one in seconds
    )


@pytest.mark.parametrize(
    "text",
    [
        "title = ",
        _acts("[gren]ok[/]", "1"),
        _acts("ok", "nan", "1"),
        _acts("ok", "-1", "1"),
        _acts("a tab\there, \u200b and \U0001f389", "1"),
        _acts("\n".join(["x" * 300] * 40), "1"),
        GOOD + 'key = "no such key"\n',
        GOOD + 'place = "nowhere"\n',
        GOOD.replace("Words.", "[/] [bold] [@click=app.quit()]x[/] " * 60),
        'title = "T"\n' + GOOD.partition("\n")[2] * 30,
    ],
    ids=[
        "no TOML",
        "a colour rlx does not have",
        "no number of seconds",
        "less than none",
        "no cells",
        "far too large",
        "no such key",
        "no such place",
        "markup",
        "far too many",
    ],
)
def test_whatever_is_wrong_with_a_file_rlx_opens_and_runs_without_it(
    updated: Path, text: str
) -> None:
    """The package's own tests refuse such a file. One that got past them ended the app as the
    dialog was drawn, from Settings each time; and with less than no seconds the app hung."""
    (updated / EXAMPLE.name).write_text(text, encoding="utf-8")

    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        await stays_away(app, pilot)
        app.action_whats_new()
        await stays_away(app, pilot)
        assert app.is_running and len(app.screen_stack) == 1

    drive(go)
    assert seen() is None, "not shown, not on record"


def test_a_fresh_install_opens_nothing(updated: Path) -> None:
    with store_session() as store:
        store.replace_ui_state(updates.STARTED_KEY, "0.10.5", None)

    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        await stays_away(app, pilot)

    drive(go)
    drive(go)
    assert seen() is None


def test_two_windows_opened_together_show_it_once(updated: Path) -> None:
    """Both have found the notes and wait for the moment; it comes for both at once."""

    async def go() -> list[bool]:
        apps = [FleetApp(refresh_seconds=3600, doctor=lambda: [], whats_new=True) for _ in range(2)]
        updates.restart_after_update(False)
        async with apps[0].run_test(size=(140, 40)) as one, apps[1].run_test(size=(140, 40)) as two:
            for _ in range(40):
                await one.pause(0.02)
                await two.pause(0.02)
            return [dialog(app) is not None for app in apps]

    assert sorted(asyncio.run(go())) == [False, True]


def test_an_app_a_test_or_a_tool_builds_opens_nothing(updated: Path) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        await stays_away(app, pilot)

    drive(go, whats_new=False)
    assert seen() is None


@pytest.mark.parametrize("where", ["no terminal", "an agent's rlx"])
def test_where_no_person_sits_it_opens_nothing_and_stays_due(
    updated: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    if where == "no terminal":
        monkeypatch.setattr(star, "_terminal", lambda: "not a terminal")
    else:
        monkeypatch.setattr(agent_marks, "agent_marks_in", lambda *_args: ("AN_AGENT",))

    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        await stays_away(app, pilot)

    drive(go)
    assert seen() is None


# --- it gives way -----------------------------------------------------------------------------


class Question(ModalScreen[None]):
    def compose(self) -> Iterator[Static]:
        yield Static("a question")


async def _free_again(pilot: Pilot[None], app: FleetApp, free: Callable[[], object]) -> None:
    """It stays away while held, unrecorded; and opens once ``free`` lets go."""
    engine = app._whats_new
    assert engine is not None
    await settle_until(app, lambda: engine._news is not None)
    assert engine.gives_way_to() is not None
    await stays_away(app, pilot)
    assert seen() is None, "not shown, so not on record"
    free()
    await opened(app)


def test_it_waits_for_another_dialog_to_close(
    updated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Up as the app starts, before the notes are found.
    was = whats_new.WhatsNew.app_opened

    def with_a_question(engine: whats_new.WhatsNew) -> None:
        engine.app.push_screen(Question())
        was(engine)

    monkeypatch.setattr(whats_new.WhatsNew, "app_opened", with_a_question)

    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        assert isinstance(app.screen, Question), "the question keeps the screen"
        await _free_again(pilot, app, app.pop_screen)

    drive(go)


def test_it_waits_for_a_card_that_asks_something(
    updated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The star's card and *Your week*'s are questions, though no dialogs."""
    was = whats_new.WhatsNew._found

    def with_a_card(engine: whats_new.WhatsNew, news: News | None) -> None:
        assert star_card.show_card(
            engine.app, star.WIN, pressed=lambda: None, closed=lambda: None, timeout=600
        )
        engine.app.call_after_refresh(was, engine, news)

    monkeypatch.setattr(whats_new.WhatsNew, "_found", with_a_card)

    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        await settle_until(app, lambda: bool(app.screen.query(StarCard)))
        assert app._whats_new is not None
        assert app._whats_new.gives_way_to() == "a card asks something"
        await _free_again(pilot, app, app.screen.query_one(StarCard).card_not_now)

    drive(go)


@pytest.mark.parametrize("who", ["an agent that asks", "a manager that wraps up"])
def test_it_waits_while_an_agent_asks_the_person(
    updated: Path,
    script: Script,  # noqa: F811
    who: str,
) -> None:
    """One of several managers may need its person's answer before it can quit: a question too."""
    asks = status("prj_a", "coder-1", "coder", "attention")
    if who == "a manager that wraps up":
        docs = status("prj_a", "docs", "manager", "waiting")
        asks = docs.model_copy(update={"wrapping": managers.YOUR_ANSWER})
    script["prj_a"] = [asks]

    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        assert app._whats_new is not None
        assert app._whats_new.gives_way_to() == "an agent waits for an answer"

        def answered() -> None:
            script["prj_a"] = [status("prj_a", "coder-1", "coder", "working")]
            app.action_refresh_now()

        await _free_again(pilot, app, answered)

    drive(go)


def test_it_never_opens_over_a_field_the_person_types_in(
    updated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(whats_new, "QUIET", 0.0)
    was = whats_new.WhatsNew._found

    def with_a_field(engine: whats_new.WhatsNew, news: News | None) -> None:
        async def typing() -> None:
            screen = engine.app.screen
            field = Input(id="typed-in")
            await screen.mount(field)
            screen.set_focus(field)
            engine.person_is_here()
            was(engine, news)

        engine.app.call_later(typing)

    monkeypatch.setattr(whats_new.WhatsNew, "_found", with_a_field)

    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        assert app._whats_new is not None
        await settle_until(app, lambda: app._whats_new._news is not None)  # type: ignore[union-attr]
        await pilot.press("h", "i")
        assert app._whats_new.gives_way_to() == "the person types there"
        await _free_again(pilot, app, lambda: app.screen.set_focus(None))
        assert app.screen_stack[0].query_one("#typed-in", Input).value == "hi"

    drive(go)


@pytest.mark.parametrize("event", [events.Key("x", "x"), events.Paste("a paste")])
def test_it_waits_a_moment_after_a_key_or_a_paste(
    updated: Path, monkeypatch: pytest.MonkeyPatch, event: events.Event
) -> None:
    monkeypatch.setattr(whats_new, "QUIET", 60.0)
    was = whats_new.WhatsNew._found

    def after_a_key(engine: whats_new.WhatsNew, news: News | None) -> None:
        engine.app.screen.set_focus(None)
        engine.app.post_message(event)
        engine.app.call_later(was, engine, news)

    monkeypatch.setattr(whats_new.WhatsNew, "_found", after_a_key)

    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        assert app._whats_new is not None
        await settle_until(app, lambda: app._whats_new._news is not None)  # type: ignore[union-attr]
        assert app._whats_new.gives_way_to() == "a key was just pressed"
        await _free_again(pilot, app, lambda: monkeypatch.setattr(whats_new, "QUIET", 0.0))

    drive(go)


@pytest.mark.parametrize("size", [(69, 40), (80, 15), (40, 80)])
def test_it_never_opens_by_itself_where_it_does_not_fit_whole(
    updated: Path, size: tuple[int, int]
) -> None:
    """A phone's window, over SSH: narrow, or the keyboard over half of it."""

    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        assert app._whats_new is not None
        assert app._whats_new.gives_way_to() == "the window is too small"
        await stays_away(app, pilot)

    drive(go, size=size)
    assert seen() is None


def test_held_too_long_it_leaves_this_run_alone_and_the_next_start_tries_again(
    updated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(whats_new, "WAITS_AT_MOST", 0.1)
    held = "something"
    monkeypatch.setattr(whats_new.WhatsNew, "gives_way_to", lambda _engine: held)

    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        nonlocal held
        engine = app._whats_new
        assert engine is not None
        await pilot.pause(0.2)
        await settle_until(app, lambda: engine._news is None)
        held = None  # type: ignore[assignment]
        await stays_away(app, pilot)

    async def again(pilot: Pilot[None], app: FleetApp) -> None:
        await opened(app)

    drive(go)
    assert seen() is None
    drive(again)


def test_what_comes_up_as_it_is_written_down_goes_first_and_the_notes_stay_due(
    updated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The claim is a write off the UI thread: a dialog that opens meanwhile is not covered."""
    was = service.claim_news
    app_now: list[FleetApp] = []

    def claim(news: News) -> bool:
        ours = was(news)
        if len(app_now) == 1:
            app_now.append(app_now[0])
            app_now[0].call_from_thread(app_now[0].push_screen, Question())
        return ours

    monkeypatch.setattr(service, "claim_news", claim)
    monkeypatch.setattr(whats_new.WhatsNew, "person_is_here", lambda engine: None)
    opened_was = whats_new.WhatsNew.app_opened

    def app_opened(engine: whats_new.WhatsNew) -> None:
        app_now.append(engine.app)  # type: ignore[arg-type]
        opened_was(engine)

    monkeypatch.setattr(whats_new.WhatsNew, "app_opened", app_opened)

    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        await settle_until(app, lambda: isinstance(app.screen, Question))
        await settle_until(app, lambda: seen() is None)
        await stays_away(app, pilot)
        app.pop_screen()
        await opened(app)

    drive(go)
    assert seen() == "0.10.6"


def test_rlx_quit_while_it_waits_or_as_it_is_written_down_leaves_it_due(updated: Path) -> None:
    """A look or a claim that lands once the screens are gone shows nothing, breaks nothing, and
    the next start asks again."""

    async def go(pilot: Pilot[None], app: FleetApp) -> tuple[whats_new.WhatsNew, News]:
        engine = app._whats_new
        assert engine is not None
        await settle_until(app, lambda: engine._news)
        news = engine._news
        assert news is not None
        return engine, news

    engine, news = drive(go, size=(80, 15))
    assert not engine.app.screen_stack
    engine._look()
    assert engine.gives_way_to() == "rlx is closing"
    engine._claim_and_show(news)
    assert seen() is None and not engine.shown
    assert service.news_due() is not None


def test_a_key_already_on_its_way_does_not_close_it(
    updated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(whats_new, "KEYS_AFTER", 60.0)

    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        await settle_until(app, lambda: dialog(app) is not None and laid_out(app))
        await pilot.press("enter", "escape", "space", "q")
        screen = dialog(app)
        assert screen is not None
        screen._take_keys()
        await pilot.press("escape")
        await settle_until(app, lambda: dialog(app) is None)

    drive(go)


# --- what it opens ----------------------------------------------------------------------------


def _where(app: FleetApp) -> tuple[str, str]:
    """What is on the screen: the dialog on top, and the page under it."""
    view = app.current_view()
    return type(app.screen).__name__, f"{type(view).__name__}#{getattr(view, 'id', None)}"


@pytest.mark.parametrize("part", range(4))
def test_every_place_and_key_a_highlight_can_name_opens_something(
    updated: Path, monkeypatch: pytest.MonkeyPatch, part: int
) -> None:
    """Each from the app's first page, once: a place is worth naming only if a press moves."""
    # rlx's tmux page reads the real server's windows: that it was asked for is enough.
    asked: list[str] = []
    monkeypatch.setattr(tmux_page, "show_page", lambda _app: asked.append("tmux"))

    async def go(pilot: Pilot[None], app: FleetApp) -> dict[str, bool]:
        moved: dict[str, bool] = {}
        every = {**whats_new.highlight_places(), **whats_new.highlight_keys()}
        for name, place in list(every.items())[part::4]:
            assert place.there(app), name
            # Home and Welcome are left first: Settings is neither.
            app.sidebar.focus()
            if name in {"home", "w"}:
                await app.on_settings_selected(SettingsSelected())
            else:
                await app.go_home()
            await settle_page(app)
            before = _where(app)
            place.open(app)
            if name == "tmux":
                moved[name] = asked == ["tmux"]
                continue
            with contextlib.suppress(AssertionError):
                await settle_until(app, lambda before=before: _where(app) != before)  # type: ignore[misc]
            moved[name] = _where(app) != before
            while len(app.screen_stack) > 1:
                app.pop_screen()
            await settle_page(app)
        return moved

    moved = drive(go, whats_new=False)
    assert len(moved) >= 4
    assert {name for name, did in moved.items() if not did} == set()


def links(screen: ModalScreen[Any]) -> list[PlaceLink]:
    """The links on the screen."""
    return [link for link in screen.query(PlaceLink) if link.region.area]


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
@pytest.mark.parametrize("by", ["keys", "click"])
def test_a_highlight_s_link_closes_it_and_opens_the_place(
    updated: Path, by: str, size: tuple[int, int]
) -> None:
    """Beside the whole list each one's link; under the names the chosen one's."""

    async def go(pilot: Pilot[None], app: FleetApp) -> list[list[str]]:
        screen = await opened(app)
        said = [[str(link.label) for link in links(screen)]]
        plain = links(screen)[0].styles.text_style
        await pilot.press(*["down"] * 4)
        await settle_until(app, lambda: laid_out(app))
        said.append([str(link.label) for link in links(screen)])
        if by == "click":
            await pilot.click(links(screen)[-1])
        else:
            while screen.focused is not links(screen)[-1]:
                await pilot.press("tab")
            assert links(screen)[-1].styles.text_style != plain, "the keyboard's place shows"
            await pilot.press("enter")
        await settle_until(app, lambda: isinstance(app.current_view(), YourWeekView))
        assert dialog(app) is None
        return said

    quit_, week = "Quit… (Q) \u203a", "Settings ▸ Your week \u203a"
    whole = size == (140, 40)
    assert drive(go, size=size) == ([[quit_, week]] * 2 if whole else [[quit_], [week]])


def test_the_key_s_link_opens_what_the_key_opens(
    updated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(quit_choices, "plan", lambda: quit_choices.Plan())

    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        screen = await opened(app)
        screen.query(PlaceLink).first().press()
        await settle_until(app, lambda: isinstance(app.screen, QuitMenu))
        assert shown(app.screen.query_one("#quit-title", Static)) == "Quit rlx"

    drive(go)


def test_without_scenes_the_arrows_go_through_the_links_and_the_buttons(updated: Path) -> None:
    plain = _plain(service.read_file(EXAMPLE))

    async def go(pilot: Pilot[None], app: FleetApp) -> list[str]:
        whats_new.show_news(app, News(plain), by_itself=False)
        screen = await opened(app)
        assert screen.query_one(WhatsNewNotes).look == whats_new.LIST
        assert not screen.query_one(Scene).display and not screen.query_one(Scene).moving
        went = []
        for key in ("down", "down", "up", "up"):
            await pilot.press(key)
            assert isinstance(screen.focused, Button)
            went.append(str(screen.focused.label))
        return went

    there = ["Quit… (Q) \u203a", "Settings ▸ Your week \u203a"]
    assert drive(go, whats_new=False) == [*there, there[0], "Got it"]


@pytest.mark.parametrize("on", [True, False])
def test_remote_s_link_shows_only_while_remote_is_on(updated: Path, on: bool) -> None:
    news = News(
        Notes("0.10.6", "T", (Highlight("N", "W.", place="remote"), Highlight("M", "W.", key="R")))
    )

    async def go(pilot: Pilot[None], app: FleetApp) -> int:
        app.remote_on = on
        whats_new.show_news(app, news, by_itself=False)
        screen = await opened(app)
        return len(links(screen))

    assert drive(go, whats_new=False) == (2 if on else 0)


# --- restart agents ---------------------------------------------------------------------------


def _from_before(script: Script, *, minutes: int) -> None:  # noqa: F811
    row = status("prj_a", "coder-1", "coder", "working")
    at = datetime.now(UTC) - timedelta(minutes=minutes)
    agent = row.agent.model_copy(update={"created_at": at})
    script["prj_a"] = [row.model_copy(update={"agent": agent})]


def test_restart_agents_is_q_s_own_question_and_cancel_ends_there(
    updated: Path,
    script: Script,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _from_before(script, minutes=60)
    plan = quit_choices.Plan(running=(script["prj_a"][0].agent,))
    monkeypatch.setattr(quit_choices, "plan", lambda: plan)
    ran: list[str] = []
    monkeypatch.setattr(quit_menu, "start_restart", lambda *_a, **_k: ran.append("restart"))

    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        for answer in ("escape", "enter"):
            if answer == "escape":
                screen = await opened(app)
                assert whats_new.WHY_RESTART in texts(screen)
            else:
                app.action_whats_new()
                screen = await opened(app)
            await pilot.click("#whats-new-restart")
            await settle_until(
                app, lambda: isinstance(app.screen, QuitMenu) and app.screen.plan is not None
            )
            menu = app.screen
            assert isinstance(menu, QuitMenu)
            assert menu.asking == quit_menu.RESTART_AGENTS
            assert shown(menu.query_one("#quit-title", Static)) == "Restart agents"
            assert shown(menu.query_one("#quit-question", Static)) == plan.restart_question()
            assert not menu.query_one("#quit-options").display
            await pilot.press(answer)
            await settle_until(app, lambda: len(app.screen_stack) == 1)
            assert ran == ([] if answer == "escape" else ["restart"])
        await stays_away(app, pilot)

    drive(go)


@pytest.mark.parametrize("why", ["started since", "none runs", "over SSH", "an agent's rlx"])
def test_no_restart_is_offered_where_none_is_due_or_none_may_be(
    updated: Path,
    script: Script,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    why: str,
) -> None:
    if why != "none runs":
        _from_before(script, minutes=-60 if why == "started since" else 60)
    if why == "over SSH":
        monkeypatch.setattr(quit_choices, "no_restart_line", lambda: "from this Mac only")
    updates.restart_after_update(True)

    async def go(pilot: Pilot[None], app: FleetApp) -> list[str]:
        if why == "an agent's rlx":
            monkeypatch.setattr(quit_choices, "people_only_line", lambda *_args: "for people")
        app.action_whats_new()
        screen = await opened(app)
        assert not screen.query("#whats-new-restart")
        return texts(screen)

    assert whats_new.WHY_RESTART not in drive(go, whats_new=False)


# --- again, and off ---------------------------------------------------------------------------


def test_settings_shows_it_again_as_often_as_asked(updated: Path) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        await opened(app)
        await pilot.press("escape")
        await settle_until(app, lambda: dialog(app) is None)
        for _ in range(2):
            app.sidebar.focus()
            await app.on_settings_selected(SettingsSelected())
            await settle_page(app)
            hub = app.query_one(SettingsHubView)
            links = [str(button.label) for button in hub.query(".hub-link").results(Button)]
            assert links[links.index("Doctor") + 1] == "What's new", "the last link"
            hub.query_one("#hub-whats-new", Button).press()
            screen = await opened(app)
            assert "See this again: Settings ▸ What's new" not in texts(screen)
            await pilot.press("escape")
            await settle_until(app, lambda: dialog(app) is None)

    drive(go)


def test_the_command_palette_has_it_while_there_are_notes(updated: Path) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> list[bool]:
        found = []
        for _ in range(2):
            commands = {command.title: command for command in app.get_system_commands(app.screen)}
            found.append("What's new" in commands)
            if found[-1]:
                commands["What's new"].callback()
                commands["What's new"].callback()  # twice: one dialog
                await opened(app)
                await settle_page(app)
                assert len(app.screen_stack) == 2
                await pilot.press("escape")
                await settle_until(app, lambda: dialog(app) is None)
            shutil.rmtree(updated, ignore_errors=True)
        return found

    assert drive(go, whats_new=False) == [True, False]


def test_switched_off_it_never_opens_by_itself_and_settings_still_shows_it(updated: Path) -> None:
    config = load_config()
    config.ui.show_whats_new = False
    save_config(config)

    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        await stays_away(app, pilot)
        app.action_whats_new()
        await opened(app)

    drive(go)
    assert seen() is None


def test_the_switch_is_beside_the_release_check_and_is_saved_as_it_is_turned(updated: Path) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> bool:
        whats_new.highlight_places()["preferences"].open(app)
        await settle_until(app, lambda: isinstance(app.current_view(), AppSettingsView))
        await settle_page(app)
        switch = app.query_one("#ui-show-whats-new", Switch)
        assert switch.value is True
        switch.value = False
        await settle_page(app)
        return app.ui_shown.show_whats_new

    assert drive(go, whats_new=False) is False
    assert load_config().ui.show_whats_new is False


def test_the_star_ask_leaves_an_update_s_start_to_it(updated: Path) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> bool:
        if app._whats_new is not None:
            await opened(app)
        return StarAsk(app)._whats_new_shown()

    assert drive(go) is True
    assert drive(go, whats_new=False) is False


# --- its scenes -------------------------------------------------------------------------------

QUICK = (Frame(("one",), 0.02), Frame(("two",), 0.02), Frame(("three",), 0.02))
"""A scene over in a moment."""


def _acted(*scenes: tuple[Frame, ...]) -> News:
    """Notes with a highlight a scene."""
    listed = tuple(Highlight(f"H{at}", "Words.", scene=scene) for at, scene in enumerate(scenes))
    return News(Notes("0.10.6", "T", listed))


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What every scene drew, a first row a drawing."""
    drew: list[str] = []
    real = Scene.update

    def update(self: Scene, content: Any = "", *, layout: bool = True) -> None:
        drew.append(str(content).split("\n", maxsplit=1)[0].strip())
        real(self, content, layout=layout)

    monkeypatch.setattr(Scene, "update", update)
    return drew


def in_order(drew: list[str]) -> list[str]:
    """``drew`` without a drawing again of what showed."""
    return [row for at, row in enumerate(drew) if not at or drew[at - 1] != row]


def test_a_scene_plays_once_and_rests_on_its_last_frame(updated: Path, steps: list[str]) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        whats_new.show_news(app, _acted(QUICK), by_itself=False)
        scene = (await opened(app)).query_one(Scene)
        await settle_until(app, lambda: not scene.moving)
        rested = len(steps)
        await pilot.pause(0.3)
        assert len(steps) == rested and scene.at == 2
        assert "three" in shown(scene)

    drive(go, whats_new=False)
    assert in_order(steps) == ["one", "two", "three"]


@pytest.mark.parametrize("why", ["power saver", "no animation"])
def test_nothing_moves_with_power_saver_on_or_animation_off(
    updated: Path, steps: list[str], why: str
) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        if why == "power saver":
            app.sidebar.show_power_saver(PowerSaverSettings(enabled=True))
        else:
            app.animation_level = "none"
        whats_new.show_news(app, _acted(QUICK, QUICK), by_itself=False)
        scene = (await opened(app)).query_one(Scene)
        assert not scene.moving
        await pilot.press("down")
        assert not scene.moving

    drive(go, whats_new=False)
    assert in_order(steps) == ["three"]


def test_closed_midway_it_costs_nothing_more(updated: Path, steps: list[str]) -> None:
    slow = tuple(replace(frame, seconds=0.1) for frame in QUICK * 5)

    async def go(pilot: Pilot[None], app: FleetApp) -> int:
        whats_new.show_news(app, _acted(slow), by_itself=False)
        scene = (await opened(app)).query_one(Scene)
        assert scene.moving
        await pilot.press("escape")
        await settle_until(app, lambda: dialog(app) is None)
        drew = len(steps)
        await pilot.pause(0.4)
        return len(steps) - drew

    assert drive(go, whats_new=False) == 0


@pytest.mark.parametrize("size", [(140, 40), (80, 24)])
def test_up_and_down_choose_a_highlight_and_its_scene_and_enter_still_closes(
    updated: Path, size: tuple[int, int]
) -> None:
    example = service.read_file(EXAMPLE)

    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        screen = await opened(app)
        notes, scene = screen.query_one(WhatsNewNotes), screen.query_one(Scene)
        for key, at in [("up", 0), ("down", 1), ("down", 2), ("up", 1), *[("down", 4)] * 4]:
            before = notes.chosen
            await pilot.press(key)
            if at == 4 and notes.chosen < 4:
                continue
            assert notes.chosen == at, (key, before)
            assert scene.frames == example.highlights[at].scene
            assert screen.focused is screen.query_one("#whats-new-ok")
        await settle_until(app, lambda: laid_out(app))
        words = texts(screen)
        assert words[words.index("▸") + 1] == "Your week"
        if size == (80, 24):  # its words alone, under the names
            assert example.highlights[4].text in words and example.highlights[0].text not in words
        await pilot.press("enter")
        await settle_until(app, lambda: dialog(app) is None)

    drive(go, size=size)


@pytest.mark.parametrize("by", ["click", "tab"])
def test_a_click_on_a_highlight_or_the_keyboard_on_its_link_chooses_it(
    updated: Path, by: str
) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> int:
        screen = await opened(app)
        notes = screen.query_one(WhatsNewNotes)
        if by == "click":
            await pilot.click(screen.query(".whats-new-text")[3])
            await settle_until(app, lambda: notes.chosen)
        else:
            links(screen)[-1].focus()
            await settle_until(app, lambda: notes.chosen)
        return notes.chosen

    assert drive(go) == (3 if by == "click" else 4)


def test_a_highlight_without_a_scene_leaves_its_place_empty(updated: Path) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        whats_new.show_news(app, _acted(QUICK, (), QUICK), by_itself=False)
        screen = await opened(app)
        scene, box = screen.query_one(Scene), screen.query_one(WhatsNewNotes)
        assert scene.visible
        before = box.region
        await pilot.press("down")
        assert not scene.visible and not scene.moving
        await pilot.press("down")
        assert scene.visible and box.region == before

    drive(go, whats_new=False)


def test_a_window_made_smaller_moves_the_scene_and_does_not_start_it_again(updated: Path) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        screen = await opened(app)
        scene, box = screen.query_one(Scene), screen.query_one(WhatsNewNotes)
        await pilot.press("down")
        scene.stop()
        scene.at = 3

        async def resized(width: int, height: int, look: str) -> None:
            await pilot.resize_terminal(width, height)
            await settle_until(app, lambda: box.look == look and laid_out(app))

        for width, height, look in ((80, 24, whats_new.NAMES), (140, 40, whats_new.WIDE)):
            await resized(width, height, look)
            assert (scene.at, box.chosen) == (3, 1)
        await resized(74, 40, whats_new.LIST)
        assert not scene.moving and not scene.region.area

    drive(go)


def test_a_scene_is_drawn_in_every_theme_and_in_the_person_s_own_icons(updated: Path) -> None:
    """Each colour a frame can name is one every theme has, the terminal's own 16 too, and what
    stands for a state or a word reads on the dialog's ground."""

    async def go(pilot: Pilot[None], app: FleetApp) -> dict[str, list[str]]:
        faint: dict[str, list[str]] = {}
        frame = Frame(tuple(f"[{name}]word[/] ▶ λ █" for name in whats_new_scene.names()), 1)
        for name in app.available_themes:
            app.theme = name
            colours = whats_new_scene.inks(app)
            assert set(colours) == set(whats_new_scene.names())
            whats_new_scene.frame_content(frame, colours).render_segments(app.screen.visual_style)
            ground = Color.parse(star_card.star_card_inks(app.current_theme).ground)
            if app.current_theme.ansi:
                continue
            low = [
                ink
                for ink in ("text", "muted", "accent", "good", "bad", "manager", "coder", "tester")
                if contrast_ratio(Color.parse(colours[ink]), ground) < 3
            ]
            if low:
                faint[name] = low
        return faint

    assert drive(go, whats_new=False) == {}


def test_a_role_s_mark_is_the_icon_the_person_chose(monkeypatch: pytest.MonkeyPatch) -> None:
    colours = dict.fromkeys(whats_new_scene.names(), "red")
    frame = Frame((" ✦ manager ▶", " [good]✓[/] merged"), 1)

    def rows() -> list[str]:
        shown = str(whats_new_scene.frame_content(frame, colours)).split("\n")
        return [row.rstrip() for row in shown][:2]

    monkeypatch.setattr(icons, "ROLE_ICON", icons.SETS["C"].roles)
    assert rows() == [" ✦ manager ▶", " ✓ merged"]
    monkeypatch.setattr(icons, "ROLE_ICON", icons.SETS["A"].roles)
    assert rows() == [" ◆ manager ▶", " ✓ merged"], "a tick in a colour of its own stays a tick"


# --- it fits ----------------------------------------------------------------------------------

MOST = Notes(
    "0.10.7",
    "x" * 40,
    tuple(
        Highlight(
            f"Highlight {at} ".ljust(whats_new.NAME_AT_MOST, "x"),
            " ".join(["words"] * (24 if at else 12)),  # two full lines, beside its link too
            place=None if at else "preferences",
            scene=service.read_scene("bars-grow"),
        )
        for at in range(5)
    ),
)


def _plain(notes: Notes) -> Notes:
    return replace(notes, highlights=tuple(replace(one, scene=()) for one in notes.highlights))


def _cases() -> dict[str, tuple[News, bool]]:
    example = service.read_file(EXAMPLE)
    skipped = ("Amazon Ergo in your fleet", "Lighter on your machine", "Three more", "And four")
    return {
        "example": (News(example), False),
        "example, all of it": (News(example, since="0.10.2", skipped=skipped), True),
        "one": (News(replace(example, highlights=example.highlights[:1])), True),
        "no scenes": (News(_plain(MOST)), False),
        "no scenes, all of it": (News(_plain(MOST), since="0.10.2", skipped=("y" * 40,) * 6), True),
        "most": (News(MOST), False),
        "most, all of it": (News(MOST, since="0.10.2", skipped=("y" * 40,) * 6), True),
    }


def _measured(
    news: News, restart: bool, size: tuple[int, int], *, by_itself: bool = True
) -> dict[str, Any]:
    async def go(pilot: Pilot[None], app: FleetApp) -> dict[str, Any]:
        screen = WhatsNewScreen(news, restart=restart, by_itself=by_itself)
        await app.push_screen(screen)
        await settle_until(app, lambda: app.screen is screen and laid_out(app))
        box = screen.query_one(WhatsNewNotes)
        scroll = screen.query_one("#whats-new-highlights")
        cut = [
            shown(one)
            for one in box.query(Static).results(Static)
            if type(one) is Static
            and one.region.area
            and one.size.height < max(1, one.visual.get_height({}, one.size.width))
        ]
        buttons = [button.region for button in box.query("#whats-new-buttons Button")]
        return {
            "box": box.region,
            "screen": screen.region,
            "scrolls": scroll.max_scroll_y,
            "focusable": scroll.can_focus,
            "cut": cut,
            "buttons": buttons,
            "scene": screen.query_one(Scene).region,
            "look": box.look,
            "skipped": [shown(one) for one in box.query("#whats-new-skipped").results(Static)],
        }

    return drive(go, size=size, whats_new=False)


@pytest.mark.parametrize("size", [(80, 24), (100, 34), (160, 48)])
@pytest.mark.parametrize("case", list(_cases()))
def test_it_shows_whole_with_nothing_cut(updated: Path, case: str, size: tuple[int, int]) -> None:
    """The most a release can say, with every line that can come with it, at 80x24 too, and its
    scene whole beside it."""
    news, restart = _cases()[case]
    seen_there = _measured(news, restart, size)
    box, scene = seen_there["box"], seen_there["scene"]
    assert seen_there["screen"].contains_region(box), seen_there
    assert (seen_there["scrolls"], seen_there["cut"]) == (0, [])
    layout = whats_new.layout_for(news, restart, *size)
    assert layout is not None
    looks = {80: whats_new.NAMES, 100: whats_new.NAMES, 160: whats_new.WIDE}
    look = whats_new.LIST if "no scenes" in case else looks[size[0]]
    assert layout.look == seen_there["look"] == look
    assert box.height == whats_new.room_for(news, restart, layout).rows
    assert box.width == layout.width == (118 if layout.look == whats_new.WIDE else 78)
    assert (layout.setting == whats_new.ROOMY) or size == (80, 24)
    if layout.look != whats_new.LIST:
        assert box.contains_region(scene)
        assert scene.size == (whats_new_scene.BOX_WIDTH, whats_new_scene.BOX_ROWS)


def test_the_window_picks_how_it_is_set() -> None:
    example, _ = _cases()["example"]

    def look(width: int, height: int) -> str | None:
        layout = whats_new.layout_for(example, True, width, height)
        return None if layout is None else layout.look

    assert (look(118, 40), look(117, 40)) == (whats_new.WIDE, whats_new.NAMES)
    assert (look(78, 40), look(77, 40)) == (whats_new.NAMES, whats_new.LIST)
    assert look(160, 18) == whats_new.WIDE and look(80, 18) == whats_new.LIST
    assert look(80, 16) is None


@pytest.mark.parametrize("size", [(80, 14), (50, 20), (60, 16)])
def test_opened_by_hand_in_a_small_window_it_scrolls_and_keeps_its_buttons(
    updated: Path, size: tuple[int, int]
) -> None:
    news, restart = _cases()["most, all of it"]
    seen_there = _measured(news, restart, size, by_itself=False)
    assert seen_there["screen"].contains_region(seen_there["box"]), seen_there
    assert seen_there["scrolls"] > 0 and seen_there["focusable"]
    assert len(seen_there["buttons"]) == 2
    for region in seen_there["buttons"]:
        assert region.area and seen_there["box"].contains_region(region)


def test_the_releases_in_between_are_one_line(updated: Path) -> None:
    news, _ = _cases()["most, all of it"]
    assert _measured(news, True, (80, 24))["skipped"] == [
        f"Also since 0.10.2: {'y' * 40} and 5 more"
    ]
    example, _ = _cases()["example, all of it"]
    assert whats_new.skipped_words(example) == (
        "Also since 0.10.2: Amazon Ergo in your fleet and 3 more"
    )
    assert whats_new.skipped_words(replace(example, skipped=example.skipped[:2])) == (
        "Also since 0.10.2: Amazon Ergo in your fleet, Lighter on your machine"
    )
    assert whats_new.skipped_words(News(MOST)) == ""


def test_it_follows_a_window_made_smaller_and_a_theme_changed(updated: Path) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> None:
        screen = await opened(app)
        box = screen.query_one(WhatsNewNotes)
        assert not box.has_class("-short")
        await pilot.resize_terminal(80, 20)
        await settle_until(app, lambda: box.has_class("-short") and laid_out(app))
        assert screen.region.contains_region(box.region)
        before = box.styles.background
        app.theme = "textual-light"
        await settle_until(app, lambda: box.styles.background != before)

    drive(go)


# --- the person writing them ------------------------------------------------------------------


def test_the_preview_says_what_is_wrong_and_opens_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "0.10.7.toml"
    path.write_text('title = "T"\n', encoding="utf-8")
    assert whats_new.preview(path) == 1
    path.write_text(
        'title = "T"\n[[highlight]]\nname = "N"\ntext = "W"\nkey = "Z"\n', encoding="utf-8"
    )
    assert whats_new.preview(path) == 1
    said = capsys.readouterr().err
    assert "no [[highlight]]" in said and "no key 'Z'" in said


def test_the_preview_shows_a_file_as_the_app_would(monkeypatch: pytest.MonkeyPatch) -> None:
    shown_there: list[list[str]] = []

    def run(app: App[Any]) -> None:
        async def go() -> None:
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.pause(0.1)
                screen = dialog(app)
                assert screen is not None
                shown_there.append(texts(screen))
                screen._take_keys()
                await pilot.press("escape")

        asyncio.run(go())

    monkeypatch.setattr(App, "run", run)
    assert whats_new.preview(EXAMPLE) == 0
    assert "Everyone comes back" in shown_there[0]
