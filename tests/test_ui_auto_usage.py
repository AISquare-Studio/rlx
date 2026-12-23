"""OA10 — the Accounts page's *Automatic usage management* tick, driven headless in the app.

The tick saves at once with Undo, survives a restart, and App settings shows the same thing
(its third *prefer*, and launches picking by room), both ways round. The line under it says
where a normal agent's launch goes now and why, on the readings the page shows, and reads in
a dark theme and a light one at 120 columns. Readings are scripted (tests/test_ui_accounts's
``no_network``); no Keychain, no network, no real account.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

import pytest
from textual.pilot import Pilot
from textual.widgets import Checkbox, Select, Static

from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.sidebar import AppSettingsSelected
from aisquare.cli.ui.views.accounts import AUTO_USAGE_LABEL, AccountsView
from aisquare.core import paths
from aisquare.core.config import load_config
from aisquare.models import AccountsOverview, ClaudeAccount, ClaudeUsage
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import settings as settings_service
from tests.test_ui_accounts import (  # noqa: F401 - the autouse fixtures, by name
    _overview,
    _status,
    fleet_app,
    no_network,
    no_real_tmux,
    open_accounts,
    settle,
    shown,
)
from tests.test_ui_agent_mark_contrast import contrast
from tests.test_ui_app_settings import AppHost, _config_toml
from tests.test_ui_app_settings import drive as drive_form
from tests.test_ui_app_settings import settle as settle_form

T = TypeVar("T")

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
WIDE = (120, 40)
"""The acceptance's width: the page beside the sidebar at 120 columns."""
READS = 4.5
"""WCAG AA for normal text (1.4.3): the line's ink on the ground under it."""

ON_LINE = "Using three@example.com first: its week resets in 10h with 96% left."
"""Three Max 5x at 0%, 2% and 4% of the week, resetting in 4 days, 2 days and 10 hours."""


def _reading(account: ClaudeAccount) -> ClaudeUsage:
    week, hours = {1: (0.0, 96), 2: (2.0, 48), 3: (4.0, 10)}[account.slot]
    return ClaudeUsage(
        available=True,
        session_percent=5.0,
        session_resets_at=NOW + timedelta(hours=3),
        week_percent=week,
        week_resets_at=NOW + timedelta(hours=hours),
        fetched_at=NOW,
    )


def _frame() -> AccountsOverview:
    return _overview(
        _status(1, "me@example.com"), _status(2, "two@example.com"), _status(3, "three@example.com")
    )


@pytest.fixture(autouse=True)
def scripted(no_network: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    no_network["usage"] = _reading
    monkeypatch.setattr(accounts_service, "_now", lambda: NOW)


def _run(scenario: Callable[[Pilot[None]], Awaitable[T]]) -> T:
    """``scenario`` against a mounted app at 120 columns whose Accounts reader answers the
    three accounts; each call a fresh start of the app, on the one home."""
    frame = _frame()

    async def run() -> T:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [], accounts=lambda: frame)
        async with app.run_test(size=WIDE) as pilot:
            await settle(app)
            return await scenario(pilot)

    return asyncio.run(run())


def _line(view: AccountsView) -> str:
    return shown(view.query_one("#auto-usage-line", Static))


def _tick(view: AccountsView) -> Checkbox:
    return view.query_one("#auto-usage", Checkbox)


async def _read(pilot: Pilot[None]) -> AccountsView:
    """The Accounts page, opened, its usage and the tick's line read."""
    view = await open_accounts(pilot)
    await settle(fleet_app(pilot))
    view.read_auto_usage()
    await settle(fleet_app(pilot))
    return view


def _toasts(pilot: Pilot[None]) -> list[str]:
    return [note.message for note in fleet_app(pilot)._notifications]


def test_the_tick_saves_at_once_says_where_launches_go_and_undoes() -> None:
    async def go(pilot: Pilot[None]) -> dict[str, object]:
        view = await _read(pilot)
        box = _tick(view)
        seen: dict[str, object] = {"before": (box.value, box.disabled, _line(view))}
        box.scroll_visible(animate=False, immediate=True)
        await pilot.pause()
        await pilot.click(box)
        await settle(fleet_app(pilot))
        seen["on"] = (box.value, _line(view), load_config().accounts.auto_usage)
        seen["toasts"] = _toasts(pilot)
        await pilot.press("ctrl+z")
        await settle(fleet_app(pilot))
        seen["undone"] = (box.value, _line(view), load_config().accounts.auto_usage)
        return seen

    seen = _run(go)
    off = accounts_service.AUTO_USAGE_OFF_BY_ROOM
    assert seen["before"] == (False, False, off)
    assert seen["on"] == (True, ON_LINE, True)
    assert "Saved automatic usage management: on · Undo: ctrl+z" in seen["toasts"]  # type: ignore[operator]
    assert seen["undone"] == (False, off, False)
    assert "auto_usage" not in paths.config_path().read_text(encoding="utf-8")


def test_the_tick_survives_a_restart_and_app_settings_agrees_both_ways() -> None:
    async def tick_it(pilot: Pilot[None]) -> None:
        view = await _read(pilot)
        _tick(view).value = True
        await settle(fleet_app(pilot))

    _run(tick_it)
    assert load_config().accounts.auto_usage is True

    async def restarted(pilot: Pilot[None]) -> dict[str, object]:
        app = fleet_app(pilot)
        view = await _read(pilot)
        seen: dict[str, object] = {"page": (_tick(view).value, _line(view))}
        app.post_message(AppSettingsSelected())
        await settle(app)
        prefer = app.query_one("#accounts-prefer", Select)
        pick = app.query_one("#accounts-pick", Select)
        seen["form"] = (prefer.value, pick.value)
        prefer.value = "priority"  # another order: the tick goes off
        await settle(app)
        view = await _read(pilot)
        seen["after"] = (_tick(view).value, _line(view), load_config().accounts.auto_usage)
        return seen

    seen = _run(restarted)
    assert seen["page"] == (True, ON_LINE)
    assert seen["form"] == ("auto", "headroom")
    assert seen["after"] == (False, accounts_service.AUTO_USAGE_OFF_BY_ROOM, False)


@pytest.mark.parametrize("theme", ["rlx", "textual-light"])
def test_the_tick_and_its_line_read_whole_at_120_columns(theme: str) -> None:
    """Every word of the label and the line drawn inside the screen, none cut off, each line's
    ink at AA contrast on the ground drawn under it, in the dark default and a light theme."""

    async def go(pilot: Pilot[None]) -> tuple[dict[str, tuple[str, bool]], list[str]]:
        app = fleet_app(pilot)
        app.theme = theme
        view = await _read(pilot)
        _tick(view).value = True
        await settle(app)
        drawn: dict[str, tuple[str, bool]] = {}
        low: list[str] = []
        for wid in ("#auto-usage", "#auto-usage-line"):
            widget = view.query_one(wid)
            widget.scroll_visible(animate=False, immediate=True)
            await pilot.pause()
            text = []
            for y in range(widget.size.height):
                for segment in widget.render_line(y):
                    text.append(segment.text)
                    style = segment.style
                    if style is None or style.color is None or style.bgcolor is None:
                        continue
                    if wid != "#auto-usage-line" or not segment.text.strip():
                        continue
                    ink, ground = style.color.get_truecolor(), style.bgcolor.get_truecolor()
                    if style.reverse:
                        ink, ground = ground, ink
                    ratio = contrast(
                        (ink.red, ink.green, ink.blue), (ground.red, ground.green, ground.blue)
                    )
                    if ratio < READS:
                        low.append(f"{segment.text!r}: {ratio:.2f}:1")
                text.append(" ")
            drawn[wid] = (" ".join("".join(text).split()), widget.region.right <= WIDE[0])
        return drawn, low

    drawn, low = _run(go)
    label, label_inside = drawn["#auto-usage"]
    line, line_inside = drawn["#auto-usage-line"]
    assert AUTO_USAGE_LABEL in label and label_inside
    assert line == ON_LINE and line_inside
    assert low == []


# --------------------------------------------------------------------------- App settings


def _choose(
    wid: str, value: str
) -> Callable[[Pilot[None], AppHost], Coroutine[Any, Any, dict[str, Any]]]:
    """A scenario: App settings opened, ``wid``'s select shown, set to ``value``, then ctrl+z,
    with ``[accounts]`` as the file holds it at each step and the selects as they show."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, Any]:
        await settle_form(pilot)

        def shown_now() -> tuple[object, object]:
            return (
                host.query_one("#accounts-prefer", Select).value,
                host.query_one("#accounts-pick", Select).value,
            )

        seen: dict[str, Any] = {"opened": shown_now()}
        select = host.query_one(f"#{wid}", Select)
        select.focus()
        select.value = value
        await settle_form(pilot)
        seen["chosen"] = (_config_toml().get("accounts", {}), shown_now())
        seen["said"] = host.notices[-1][0]
        await pilot.press("ctrl+z")
        await settle_form(pilot)
        seen["undone"] = (_config_toml().get("accounts", {}), shown_now())
        return seen

    return scenario


def test_app_settings_shows_the_tick_as_the_third_prefer_and_picking_by_room() -> None:
    """On, with ``pick = "default"`` stored: *prefer* shows the tick and *launches pick* shows
    the room, what launches do. Another prefer ticks it off, kept in the file as the person's
    choice (CF1); Undo puts all three back."""
    settings_service.set_value("accounts.pick", "default")
    settings_service.set_auto_usage(True)
    seen = drive_form(_choose("accounts-prefer", "reset-soonest"))
    assert seen["opened"] == ("auto", "headroom")
    assert seen["chosen"] == (
        {"pick": "default", "prefer": "reset-soonest", "auto_usage": False},
        ("reset-soonest", "default"),
    )
    assert seen["said"] == "Saved under the line, prefer · Undo: ctrl+z"
    assert seen["undone"] == ({"pick": "default", "auto_usage": True}, ("auto", "headroom"))


def test_app_settings_the_default_account_ticks_it_off_and_undo_ticks_it_on() -> None:
    settings_service.set_auto_usage(True)
    seen = drive_form(_choose("accounts-pick", "default"))
    assert seen["opened"] == ("auto", "headroom")
    assert seen["chosen"] == ({"pick": "default", "auto_usage": False}, ("priority", "default"))
    assert seen["undone"] == ({"auto_usage": True}, ("auto", "headroom"))


def test_app_settings_choosing_the_tick_keeps_the_stored_prefer() -> None:
    """Chosen in App settings, the tick goes on and the stored order stays, for when it goes
    off; Undo turns it off."""
    settings_service.set_value("accounts.prefer", "reset-soonest")
    seen = drive_form(_choose("accounts-prefer", "auto"))
    assert seen["opened"] == ("reset-soonest", "headroom")
    assert seen["chosen"] == ({"prefer": "reset-soonest", "auto_usage": True}, ("auto", "headroom"))
    assert seen["undone"] == ({"prefer": "reset-soonest"}, ("reset-soonest", "headroom"))
