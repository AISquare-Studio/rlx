"""What the app shows while rlx's files are not there (``cli.ui.home_gone``, 0.10.8), at its start
and while it runs, and how a person starts without the disk."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from textual.widgets import Button, Input, Static

from aisquare.cli.ui import home_gone
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.home_gone import HomeGone, HomeGoneApp, StartEmpty
from aisquare.core import claude_accounts, home_away, home_mark, paths
from aisquare.services import home_place
from tests.test_home_away import Kept, kept
from tests.ui_workers import settle_until

__all__ = ["kept"]  # a fixture

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a link and POSIX modes")


def _away() -> home_away.Away:
    away = home_away.why_no_home()
    assert away is not None
    return away


def _text(app: object, query: str) -> str:
    return str(app.screen.query_one(query, Static).render())  # type: ignore[attr-defined]


def _shown(app: object) -> list[str]:
    buttons = app.screen.query(Button)  # type: ignore[attr-defined]
    return [str(button.label) for button in buttons if button.display]


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
def test_the_start_waits_for_the_disk_and_goes_on_by_itself(
    kept: Kept, monkeypatch: pytest.MonkeyPatch, size: tuple[int, int]
) -> None:
    async def on_the_page() -> None:
        monkeypatch.setattr(home_gone, "LOOK_SECONDS", 0.05)
        kept.pull()
        before = kept.everything()
        app = HomeGoneApp(_away())
        async with app.run_test(size=size) as pilot:
            await settle_until(app, lambda: isinstance(app.screen, HomeGone))
            assert str(kept.folder) in _text(app, "#home-fact")
            assert "is not connected" in _text(app, "#home-fact")
            assert _shown(app) == ["Try again", "Start empty…", "Quit"]
            assert all(b.region.bottom <= size[1] for b in app.screen.query(Button))
            await pilot.press("r")
            await settle_until(app, lambda: _text(app, "#home-said") == "Not yet.")
            assert kept.everything() == before, "the page makes nothing"
            kept.plug()
            await settle_until(app, lambda: app.return_value is not None)
        assert app.return_value == "back"

    asyncio.run(on_the_page())


def test_starting_without_the_disk_asks_for_the_words(kept: Kept) -> None:
    async def on_the_page() -> None:
        claude_accounts.create_account()
        place = home_mark.read_place()
        assert place is not None and place.highest >= 2
        kept.pull()
        app = HomeGoneApp(_away())
        async with app.run_test(size=(80, 24)) as pilot:
            await settle_until(app, lambda: isinstance(app.screen, HomeGone))
            app.screen.query_one("#home-empty", Button).press()
            await settle_until(app, lambda: isinstance(app.screen, StartEmpty))
            go = app.screen.query_one("#empty-go", Button)
            await pilot.press("enter")
            app.screen.query_one("#empty-words", Input).value = "yes"
            await pilot.press("enter")
            await pilot.pause()
            assert go.disabled and not kept.link.is_dir(), "no key and no other word does it"
            app.screen.query_one("#empty-words", Input).value = "Start  Empty"
            await settle_until(app, lambda: not go.disabled)
            await pilot.press("enter")
            await settle_until(app, lambda: app.return_value is not None)

        assert app.return_value == "back"
        assert kept.link.is_dir() and not kept.link.is_symlink()
        assert sorted(found.name for found in kept.link.iterdir()) == [paths.MARK]
        assert kept.link.stat().st_mode & 0o777 == 0o700
        assert home_mark.read_place() is None and home_away.why_no_home() is None
        assert claude_accounts.next_free_slot() == place.highest + 1, "above the old home's"

    asyncio.run(on_the_page())


def test_the_disk_s_home_is_left_alone_and_can_be_taken_up_again(kept: Kept) -> None:
    kept.pull()
    drawer = kept.disk.with_name("drawer")
    before = sorted(str(p.relative_to(drawer)) for p in drawer.rglob("*"))
    home_place.start_empty()
    kept.plug()

    assert home_away.why_no_home() is None, "rlx does not go back to it by itself"
    assert not kept.link.is_symlink()
    assert sorted(str(p.relative_to(kept.disk)) for p in kept.disk.rglob("*")) == before
    with pytest.raises(home_place.PlaceRefused, match="already"):
        home_place.start_home_in(str(kept.disk))
    with pytest.raises(home_place.PlaceRefused, match="there again"):
        home_place.start_empty()

    kept.link.rename(kept.person / "set-aside")
    home_place.start_home_in(str(kept.disk))
    assert kept.link.resolve() == kept.folder.resolve()
    assert home_away.why_no_home() is None


def test_a_start_without_the_disk_that_fails_leaves_the_link(
    kept: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept.pull()
    before = kept.everything()

    def refuse(home: Path, mark: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(home_place, "write_mark", refuse)
    with pytest.raises(home_place.PlaceRefused, match="No space left"):
        home_place.start_empty()
    assert kept.everything() == before and kept.link.is_symlink()


def test_files_that_are_there_and_changed_are_used_at_a_press(
    kept: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def on_the_page() -> None:
        monkeypatch.setattr(home_gone, "LOOK_SECONDS", 0.05)
        mark = home_mark.read_mark(kept.link)
        assert mark is not None
        home_mark.write_mark(kept.link, home_mark.Mark(mark.id, mark.count, computer="another"))
        app = HomeGoneApp(_away())
        async with app.run_test(size=(80, 24)):
            await settle_until(app, lambda: isinstance(app.screen, HomeGone))
            await settle_until(app, lambda: "Use these files" in _shown(app))
            assert "last used on another computer" in _text(app, "#home-fact")
            assert "move-home" not in _text(app, "#home-fact"), "a button, never a command"
            app.screen.query_one("#home-use", Button).press()
            await settle_until(app, lambda: app.return_value is not None)
        assert app.return_value == "back" and home_away.why_no_home() is None

    asyncio.run(on_the_page())


# --- an app that runs ---------------------------------------------------------------------------


def test_an_app_that_runs_says_so_and_opens_again_once_the_disk_is_back(
    kept: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def on_the_page() -> None:
        monkeypatch.setattr(home_gone, "LOOK_SECONDS", 0.05)
        app = FleetApp(refresh_seconds=0.05)
        async with app.run_test(size=(80, 24)) as pilot:
            await settle_until(app, lambda: app.snapshot is not None)
            assert app.store_error is None
            kept.pull()
            before = kept.everything()
            await settle_until(app, lambda: isinstance(app.screen, HomeGone))
            assert "is not connected" in _text(app, "#home-fact")
            assert _shown(app) == ["Try again", "Quit"], "starting empty is for the start alone"
            for _ in range(5):
                await pilot.pause(0.05)
            assert sum(isinstance(screen, HomeGone) for screen in app.screen_stack) == 1
            assert kept.everything() == before, "nothing is written where the disk was"
            kept.plug()
            await settle_until(app, lambda: app.hand_off is not None)
        assert app.hand_off == ("ui",)

    asyncio.run(on_the_page())


def test_a_home_of_every_day_never_shows_the_page(
    kept: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A home that is a plain folder, made again under a running app, is not "gone"."""
    monkeypatch.setenv(paths.RLX_HOME_ENV, str(kept.person / "plain"))
    watch = home_away.Watch()
    assert watch.left() is None, "no home yet"
    (kept.person / "plain").mkdir()
    assert watch.left() is None
    (kept.person / "plain").rename(kept.person / "was")
    assert watch.left() is None
    (kept.person / "plain").mkdir()
    assert watch.left() is None
