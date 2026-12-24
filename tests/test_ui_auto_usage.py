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
from typing import Any, TypeVar, cast

import pytest
from textual.color import Color
from textual.pilot import Pilot
from textual.widgets import Checkbox, Select, Static

from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.sidebar import AppSettingsSelected
from aisquare.cli.ui.theme import contrast_ratio, on_faded_side
from aisquare.cli.ui.views import accounts as accounts_view
from aisquare.cli.ui.views.accounts import (
    AUTO_USAGE_LABEL,
    AccountsHeader,
    AccountsTable,
    AccountsView,
)
from aisquare.core import claude_accounts as core
from aisquare.core import paths
from aisquare.core.config import load_config
from aisquare.models import (
    MONTH_WINDOW,
    AccountsOverview,
    ClaudeAccount,
    ClaudeUsage,
    UsageWindow,
)
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import settings as settings_service
from tests.test_ui_accounts import (  # noqa: F401 - the autouse fixtures, by name
    _arranged,
    _overview,
    _status,
    accounts_read,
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
from tests.ui_workers import settle_until

T = TypeVar("T")

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
WIDE = (120, 40)
"""The acceptance's width: the page beside the sidebar at 120 columns."""
READS = 4.5
"""WCAG AA for normal text (1.4.3): the line's ink on the ground under it."""

ON_LINE = "Using three@example.com first: its week resets in 10h with 96% left."
"""Three Max 5x at 0%, 2% and 4% of the week, resetting in 4 days, 2 days and 10 hours."""


def _reading(account: ClaudeAccount) -> ClaudeUsage:
    week, hours = {1: (0.0, 96), 2: (2.0, 48), 3: (4.0, 10), 4: (6.0, 5)}[account.slot]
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


def _run(
    scenario: Callable[[Pilot[None]], Awaitable[T]],
    *,
    size: tuple[int, int] = WIDE,
    frames: list[AccountsOverview] | None = None,
) -> T:
    """``scenario`` against a mounted app at 120 columns (or ``size``) whose Accounts reader
    answers the three accounts (or ``frames``' first, as it is then); each call a fresh start of
    the app, on the one home."""
    frames = frames if frames is not None else [_frame()]

    async def run() -> T:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [], accounts=lambda: frames[0])
        async with app.run_test(size=size) as pilot:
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


# ------------------------------------------------------------------------- the tick's outline


OUTLINE_READS = 3.0
"""WCAG 2's floor for a control's outline (1.4.11), against the ground behind it."""


def _cells(app: FleetApp, box: Checkbox) -> list[tuple[str, str, str]]:
    """``box``'s row as the screen draws it, cell by cell: the character, its ink, its ground."""
    region = box.region
    assert region.height == 1 and app.screen.region.contains_region(region), region
    (strip,) = app.screen._compositor.render_full_update(simplify=True).strips[region.y]
    drawn = []
    for text, style, _ in strip.crop(region.x, region.right):
        assert style is not None and style.color is not None and style.bgcolor is not None
        ink, ground = style.color.get_truecolor().hex, style.bgcolor.get_truecolor().hex
        drawn += [(char, ink, ground) for char in text]
    return drawn


def _ratio(ink: str, ground: str) -> float:
    return contrast_ratio(Color.parse(ink), Color.parse(ground))


@pytest.mark.parametrize("size", [(190, 50), WIDE])
@pytest.mark.parametrize("theme", ["rlx", "textual-light"])
def test_the_tick_is_an_outlined_box_on_and_off(theme: str, size: tuple[int, int]) -> None:
    """``[ ]`` off and ``[✓]`` on, read off the screen: the outline at 3:1 or more on the ground
    behind it, with the keyboard in the sidebar (the page faded), at rest, hovered and focused;
    the ✓ too while the page has the keyboard. The label starts over its line's words."""

    async def go(pilot: Pilot[None]) -> dict[tuple[bool, str], list[tuple[str, str, str]]]:
        app = fleet_app(pilot)
        app.theme = theme
        view = await _read(pilot)
        box, line = _tick(view), view.query_one("#auto-usage-line", Static)
        sidebar, elsewhere = app.focused, view.query_one("#usage-refresh")
        assert sidebar is not None and view not in sidebar.ancestors
        seen = {}
        for on in (False, True):
            box.value = on
            await settle(app)
            app.clear_notifications()
            for state in ("faded", "rest", "hovered", "focused"):
                keyboard = {"faded": sidebar, "focused": box}.get(state, elsewhere)
                keyboard.focus()
                await pilot.hover(box if state == "hovered" else line)
                await pilot.pause()
                assert (box.has_focus, box.mouse_hover) == (state == "focused", state == "hovered")
                assert on_faded_side(box) == (state == "faded")
                seen[on, state] = _cells(app, box)
        assert line.region.x == box.region.x and line.styles.padding.left == 4
        return seen

    low = []
    for (on, state), cells in _run(go, size=size).items():
        text = "".join(char for char, _, _ in cells)
        assert text == f"[{'✓' if on else ' '}] {AUTO_USAGE_LABEL} ", (on, state)
        left, tick, right = (round(_ratio(ink, ground), 2) for _, ink, ground in cells[:3])
        read = [left, right, tick] if on and state != "faded" else [left, right]
        if min(read) < OUTLINE_READS:
            low.append((on, state, read))
    assert low == []


def test_the_whole_tick_takes_a_click_and_enter_and_space() -> None:
    """Each cell of the box and the label's two ends, by the mouse; Enter and Space."""

    async def go(pilot: Pilot[None]) -> list[bool]:
        app = fleet_app(pilot)
        view = await _read(pilot)
        box, seen = _tick(view), []
        for x in (0, 1, 2, 4, box.region.width - 1):
            await pilot.click(box, offset=(x, 0))
            await settle(app)
            seen.append(box.value)
        for key in ("enter", "space"):
            await pilot.press(key)
            await settle(app)
            seen.append(box.value)
        return seen

    assert _run(go) == [True, False, True, False, True, False, True]


@pytest.mark.parametrize("theme", ["rlx", "textual-light"])
def test_another_checkbox_on_the_page_keeps_its_look(theme: str) -> None:
    """One built as every other in the app is: Textual's half blocks, in the box's own fill."""

    async def go(pilot: Pilot[None]) -> tuple[list[list[tuple[str, str, str]]], str, str]:
        app = fleet_app(pilot)
        app.theme = theme
        view = await _read(pilot)
        other = Checkbox("Another", compact=True)
        await view.query_one("#accounts-body").mount(other, after="#auto-usage-line")
        view.query_one("#usage-refresh").focus()
        seen = []
        for on in (False, True):
            other.value = on
            await settle(app)
            seen.append(_cells(app, other))
        colours = app.theme_variables
        ground, fill = Color.parse(colours["surface"]), Color.parse(colours["panel"])
        return seen, ground.hex.lower(), fill.hex.lower()

    (off, on), ground, fill = _run(go)
    for cells, mark in ((off, " "), (on, "✓")):
        assert "".join(char for char, _, _ in cells) == f"▐{mark}▌ Another "
        assert cells[0] == ("▐", fill, ground) and cells[2] == ("▌", fill, ground)
        assert cells[1][2] == fill


# --------------------------------------------------------------------- the order on the page


def _starts(view: AccountsView) -> list[str]:
    """How the header and each row start, as drawn left to right: *↑*/*↓* or the place."""
    lines = [view.query_one(AccountsHeader), *(r.query_one(".account-line") for r in view.rows())]
    said = []
    for line in lines:
        cells = [each for each in line.children if each.display and each.region.width]
        count = 1 if cells[0].has_class("auto-place") else 2
        words = [str(getattr(c, "label", "")) or shown(cast(Static, c)) for c in cells[:count]]
        said.append(" ".join(words))
    return said


def _table(view: AccountsView) -> dict[str, object]:
    """The table as the person sees it: its rows' accounts, how each line starts, where each
    row's name starts, the note above it, and whether it is the narrow one."""
    return {
        "rows": [each.slot for each in view.rows()],
        "starts": _starts(view),
        "names": {each.cell("name").region.x for each in view.rows()},
        "note rows": view.query_one("#accounts-order", Static).region.height,
        "note": shown(view.query_one("#accounts-order", Static)),
        "narrow": view.query_one(AccountsTable).narrow,
    }


@pytest.mark.parametrize(("size", "narrow"), [((190, 50), False), ((120, 40), True)])
def test_on_the_arrows_give_way_to_the_places_and_off_they_are_back(
    size: tuple[int, int], narrow: bool
) -> None:
    """On, the rows sort by the tick's order and each starts with its place where its arrows
    were, nothing beside it moved and the note above no taller; off, the arrows and the stored
    order are back."""

    async def go(pilot: Pilot[None]) -> dict[str, dict[str, object]]:
        view = await _read(pilot)
        seen = {"before": _table(view)}
        for step, on in (("on", True), ("off", False)):
            _tick(view).value = on
            await settle(fleet_app(pilot))
            await pilot.pause()
            seen[step] = _table(view)
        return seen

    seen = _run(go, size=size)
    arrows = ["↑ ↓"] * 4
    assert seen["before"] == {
        "rows": [1, 2, 3],
        "starts": arrows,
        "names": seen["before"]["names"],
        "note rows": seen["before"]["note rows"],
        "note": accounts_view.ORDER_NOTE,
        "narrow": narrow,
    }
    assert seen["on"] == {
        "rows": [3, 2, 1],
        "starts": ["use", "1", "2", "3"],
        "names": seen["before"]["names"],
        "note rows": seen["before"]["note rows"],
        "note": accounts_view.AUTO_ORDER_NOTE,
        "narrow": narrow,
    }
    assert seen["off"] == seen["before"]


@pytest.mark.parametrize("size", [(190, 50), WIDE, (80, 40)])
def test_the_note_says_the_order_picks_the_agent_where_there_are_two(size: tuple[int, int]) -> None:
    """With a Codex account beside the Claude Code ones, the note above the table says, while the
    tick is on, that the person's order picks the agent, in no more rows than it took off."""
    codex = _status(4, "codex@example.com")
    codex = codex.model_copy(
        update={"account": codex.account.model_copy(update={"agent": "codex"})}
    )

    async def go(pilot: Pilot[None]) -> list[tuple[object, object]]:
        view = await _read(pilot)
        seen = [_table(view)]
        _tick(view).value = True
        await settle(fleet_app(pilot))
        await pilot.pause()
        seen.append(_table(view))
        return [(each["note"], each["note rows"]) for each in seen]

    three = list(_frame().accounts)
    (off, rows), (on, on_rows) = _run(go, size=size, frames=[_overview(*three, codex)])
    assert off == accounts_view.ORDER_NOTE
    assert on == accounts_view.AUTO_ORDER_NOTE_AGENTS
    assert str(on).startswith("Your order picks the agent")
    assert cast(int, on_rows) <= cast(int, rows)


def test_an_account_not_used_now_has_a_dash_last_and_its_hover_says_why() -> None:
    """Disabled in the next frame, the first account loses its place at once, with no usage
    read; its hover says why."""
    frames = [_frame()]
    statuses = list(frames[0].accounts)

    async def go(pilot: Pilot[None]) -> tuple[list[str], list[int], list[str | None]]:
        app = fleet_app(pilot)
        view = await _read(pilot)
        _tick(view).value = True
        await settle(app)
        frames[0] = _overview(*statuses[:2], _arranged(statuses[2], disabled=True))
        app.refresh_accounts()
        await accounts_read(app)
        await settle_until(app, lambda: view.rows()[0].slot != 3)
        tips = [each.query_one(".auto-place", Static).tooltip for each in view.rows()]
        return _starts(view), [each.slot for each in view.rows()], [str(tip) for tip in tips]

    starts, rows, tips = _run(go, frames=frames)
    assert (starts, rows) == (["use", "1", "2", "—"], [2, 1, 3])
    assert tips == [
        "Used first",
        "Used when the lower numbers have no room, or have their share of agents",
        "Not used now: it is disabled",
    ]


def test_each_agents_rows_are_together_and_numbered_apart(
    no_network: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Kimi Code account, enabled, between two of Claude Code's in the order: on, each agent's
    rows are together, from 1, the agent first in the order first; off, the order is as it
    was."""
    monkeypatch.setattr(core, "auto_selectable", lambda account: True)
    kimi = _status(4, "kimi@example.com")
    kimi = kimi.model_copy(update={"account": kimi.account.model_copy(update={"agent": "kimi"})})
    month = ClaudeUsage(
        available=True,
        windows=(
            UsageWindow(
                name=MONTH_WINDOW,
                minutes=30 * 24 * 60,
                used_percent=20.0,
                resets_at=NOW + timedelta(days=1),
            ),
        ),
        fetched_at=NOW,
    )
    no_network["usage"] = lambda account: month if account.agent == "kimi" else _reading(account)
    one, two, three = _frame().accounts

    async def go(pilot: Pilot[None]) -> list[tuple[list[int], list[str]]]:
        view = await _read(pilot)
        seen = []
        for on in (True, False):
            _tick(view).value = on
            await settle(fleet_app(pilot))
            await pilot.pause()
            seen.append(([row.slot for row in view.rows()], _starts(view)[1:]))
        return seen

    on, off = _run(go, size=(190, 50), frames=[_overview(one, kimi, two, three)])
    assert on == ([3, 2, 1, 4], ["1", "2", "3", "1"])
    assert off == ([1, 4, 2, 3], ["↑ ↓"] * 4)


def test_on_the_arrows_move_nothing_and_say_so(monkeypatch: pytest.MonkeyPatch) -> None:
    """A press that lands as the tick goes on (the arrows are gone once the page has read it)
    writes no order; off, the same press moves the account."""
    moved: list[tuple[str, str]] = []

    def move(ref: str, direction: str) -> list[Any]:
        moved.append((ref, direction))
        return []

    monkeypatch.setattr(accounts_service, "move", move)

    async def go(pilot: Pilot[None]) -> list[tuple[str, list[tuple[str, str]]]]:
        app = fleet_app(pilot)
        view = await _read(pilot)
        seen = []
        for on in (True, False):
            _tick(view).value = on
            await settle(app)
            row = view.row_of(2)
            assert row is not None
            view.act_on_row(row, "up")  # what a press sent before the arrows went comes to
            await settle(app)
            await pilot.pause()
            seen.append((shown(view.query_one("#accounts-notice", Static)), list(moved)))
        return seen

    on, off = _run(go)
    assert on == (accounts_view.AUTO_ORDER_MOVE, [])
    assert off == ("✓ slot 2 moved up in the priority order", [("2", "up")])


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
