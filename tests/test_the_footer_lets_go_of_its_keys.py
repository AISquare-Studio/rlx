"""The app's footer builds its keys anew each time the keys on offer change, so with every page that
is opened. Textual kept each of them for as long as the window kept its width: the app grew by a
third of a megabyte with each page, without an end (0.10.6 too)."""

from __future__ import annotations

import gc
from collections.abc import Callable
from functools import partial
from pathlib import Path
from weakref import WeakSet

import pytest
from textual.pilot import Pilot
from textual.widgets._footer import FooterKey

from aisquare.cli.ui.app import ShellFooter
from tests.test_ui_shell import drive, fleet_app, no_real_tmux, seed, settle
from tests.ui_workers import watch_until

__all__ = ["no_real_tmux"]


def _followers(footer: ShellFooter) -> object:
    """Textual's list of who follows the footer's ``compact``."""
    held = getattr(footer, "__watchers", None)
    return held.get("compact") if isinstance(held, dict) else held


def _keys(footer: ShellFooter) -> list[str]:
    return [f"{key.key} {key.description} {key.compact}" for key in footer.query(FooterKey)]


def _drawn_anew(footer: ShellFooter, before: set[int], shown: list[str]) -> bool:
    now = {id(key) for key in footer.query(FooterKey)}
    return _keys(footer) == shown and now != before


def test_the_keys_of_an_earlier_footer_are_freed_and_those_shown_still_follow(
    tmp_path: Path, no_real_tmux: object
) -> None:
    seed(tmp_path, ("prj_shop", "shop", None))

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        await settle(app)
        footer = app.query_one(ShellFooter)
        shown = _keys(footer)
        assert len(shown) > 5
        seen: WeakSet[FooterKey] = WeakSet(footer.query(FooterKey))
        for _ in range(8):
            before = {id(key) for key in footer.query(FooterKey)}
            app.screen.refresh_bindings()  # what a page that opens asks for
            await watch_until(partial(_drawn_anew, footer, before, shown), timeout=5.0)
            assert _drawn_anew(footer, before, shown)
            seen.update(footer.query(FooterKey))
        await settle(app)
        followers = _followers(footer)
        assert isinstance(followers, list), (
            "Textual keeps them elsewhere now: see ShellFooter._let_go_of_old_keys"
        )
        here = {id(key) for key in footer.query(FooterKey)}
        assert {id(key) for key, _ in followers} <= here
        gc.collect()
        assert len(seen) == len(here), f"{len(seen)} keys kept for {len(here)} shown"
        assert _keys(footer) == shown
        footer.compact = True
        await settle(app)
        assert len(followers) >= len(shown) - 1, "all but the palette's own key follow it"
        assert all(key.compact for key in footer.query(FooterKey)), "as before"

    drive(go, size=(140, 40))


def _none(footer: ShellFooter) -> None:
    delattr(footer, "__watchers")


def _of(value: object) -> Callable[[ShellFooter], None]:
    return lambda footer: setattr(footer, "__watchers", value)


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(_none, id="none"),
        pytest.param(_of([]), id="a list of all"),
        pytest.param(_of({}), id="no compact"),
        pytest.param(_of({"compact": ("a", "b")}), id="a tuple"),
        pytest.param(_of({"compact": [object()]}), id="others in it"),
    ],
)
def test_with_another_textual_the_footer_draws_as_before(
    tmp_path: Path, no_real_tmux: object, change: Callable[[ShellFooter], None]
) -> None:
    seed(tmp_path, ("prj_shop", "shop", None))

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        await settle(app)
        footer = app.query_one(ShellFooter)
        shown, held = _keys(footer), getattr(footer, "__watchers")
        change(footer)
        try:
            footer._let_go_of_old_keys()
        finally:
            setattr(footer, "__watchers", held)
        assert _keys(footer) == shown

    drive(go, size=(140, 40))
