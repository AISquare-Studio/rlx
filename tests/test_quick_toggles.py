"""QT1: auto-stop in App settings, and a power saver quick toggle on the sidebar's bottom row.

Auto-stop (AS1, its off switch AS1b) was on by default with only ``rlx config set`` to turn it
off or change its five minutes. App settings ▸ Agent settings ▸ Advanced ▸ *Fleet* now holds its
switch, *stop when done* (``[fleet] auto_stop_finished``), and under it,
shown only while it is on, the idle time (``[fleet] auto_stop_idle_minutes``): a duration field
of the settings kit (``settings_kit.DurationInput``), 1 min to 24 h, typed as a person says it
and shown normalised, kept with Undo as every field is.

The power saver toggle is the first of a quick-toggle kind (``sidebar.QuickToggle``, which
silence's toggle now is too): one glyph just before silence's, muted while power saver is off,
lit while on; a click turns it through the switch App settings' and the tray's turn
(``settings.set_power_saver``), an agent's environment still refused; it follows a change made
elsewhere at the next frame; App settings ▸ Display can hide it, and on native Windows it never
shows.

The new names are read off their modules where a test reads them, so on rc each test fails on
its own.
"""

from __future__ import annotations

import asyncio
import functools
import math
import sys
import threading
import tomllib
from typing import Any

import pytest
from textual.color import Color
from textual.pilot import Pilot
from textual.widgets import Checkbox, Collapsible, Input, Switch, TabbedContent

from aisquare.cli.ui import icons, settings_kit
from aisquare.cli.ui import sidebar as sidebar_mod
from aisquare.cli.ui.app import FleetApp, HelpScreen
from aisquare.cli.ui.power_saver_mark import PowerSaverMark
from aisquare.cli.ui.settings_kit import HelpPanel, SettingRow, SettingsSearch, fit, section_of
from aisquare.cli.ui.sidebar import AppSettingsSelected, OthersSection, SettingsRow
from aisquare.cli.ui.views import app_settings as settings_mod
from aisquare.cli.ui.views.app_settings import AGENT_ADVANCED, DISPLAY_TAB, AppSettingsView
from aisquare.core import paths
from aisquare.core.config import FleetSettings, load_config
from aisquare.core.orchestrator import FLEET_AGENT_ENV_VAR
from aisquare.services import power_saver
from aisquare.services import settings as settings_service
from tests import toast_log
from tests.test_ui_app_settings import AppHost
from tests.test_ui_app_settings import drive as drive_settings
from tests.test_ui_app_settings import settle as settle_settings
from tests.test_ui_shell import (
    composited_text,
    drive,
    fleet_app,
    refreshed,
    settle,
    shown,
    to_the_sidebar,
)
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script
from tests.ui_workers import settle_page

#: Re-exported so pytest collects them here (the guards are autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

_BEFORE_ON_SAID = power_saver.before_on_said
"""The real one, which a test binds to a platform, as the power saver section's tests do."""

TOGGLE = "#power-saver-toggle"
WINDOWS = sys.platform == "win32"
"""Native Windows: rlx runs no agents there, and the toggle never shows (its own test below
takes each platform's view on any runner)."""


def _config_toml() -> dict[str, Any]:
    """What the config file holds; nothing when nothing was ever written."""
    path = paths.config_path()
    return tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


# --- the duration field (the settings kit) ---------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "minutes", "shown_as"),
    [
        ("5", 5, "5 min"),
        ("5m", 5, "5 min"),
        ("90 min", 90, "1 h 30 min"),
        ("2h", 120, "2 h"),
        ("1h30m", 90, "1 h 30 min"),
        ("1 H 30", 90, "1 h 30 min"),
        ("24h", 1440, "24 h"),
        ("1", 1, "1 min"),
        ("0.5 hours", 30, "30 min"),
    ],
)
def test_the_duration_field_reads_a_time_as_a_person_types_it_and_shows_it_normalised(
    typed: str, minutes: float, shown_as: str
) -> None:
    """A bare number is minutes; ``h`` and ``m`` (and their words) any case, the minutes after
    the hours with no unit too; shown as kept. 1 min and 24 h are the range's own ends, in."""
    assert settings_kit.parse_duration(typed) == minutes
    assert settings_kit.duration_text(minutes) == shown_as
    assert settings_kit.duration_minutes(typed, 1, 1440) == minutes


@pytest.mark.parametrize(
    ("typed", "why"),
    [
        ("0", "the idle time is 1 min to 24 h"),
        ("25h", "the idle time is 1 min to 24 h"),
        ("30h", "the idle time is 1 min to 24 h"),
        ("1441", "the idle time is 1 min to 24 h"),
        ("junk", '"junk" is not a length of time; try 5, 90 min, 2h or 1h30m'),
        ("5 parsecs", '"5 parsecs" is not a length of time'),
        ("1h 1h", '"1h 1h" is not a length of time'),
        ("-5", '"-5" is not a length of time'),
        ("nan", '"nan" is not a length of time'),
        ("inf", '"inf" is not a length of time'),
        ("1e400", '"1e400" is not a length of time'),
        ("9" * 400, "the idle time is 1 min to 24 h"),
        ("9" * 400 + "h", "the idle time is 1 min to 24 h"),
        ("1h " + "9" * 400 + "m", "the idle time is 1 min to 24 h"),
        ("-" + "9" * 400, "what was typed is not a length of time; try 5, 90 min, 2h or 1h30m"),
        ("", "nothing typed is a length of time"),
    ],
    ids=lambda value: value[:12] + ("..." if len(value) > 12 else ""),
)
def test_the_duration_field_refuses_a_time_off_its_range_and_words_it_cannot_read(
    typed: str, why: str
) -> None:
    with pytest.raises(ValueError) as refused:
        settings_kit.duration_minutes(typed, 1, 1440, "the idle time")
    assert str(refused.value).startswith(why), refused.value


def test_the_duration_field_is_a_kit_text_field_that_holds_a_time_whatever_its_words() -> None:
    """A :class:`~aisquare.cli.ui.save_model.CommitInput` (kept on Enter or on leaving it, with
    Undo), shown normalised from what it is given; ``90`` and ``1 h 30 min`` are one time, and
    what it cannot hold is refused in its own words."""
    from textual.app import App, ComposeResult

    from aisquare.cli.ui.save_model import CommitInput

    class One(App[None]):
        def compose(self) -> ComposeResult:
            yield settings_kit.DurationInput(90, low=1, high=1440, what="the idle time", id="d")

    async def go() -> dict[str, Any]:
        app = One()
        async with app.run_test() as pilot:
            field = app.query_one("#d", settings_kit.DurationInput)
            seen: dict[str, Any] = {
                "kind": isinstance(field, CommitInput),
                "shown": (field.value, field.minutes),
                "holds": [field.holds(w) for w in ("90", "1.5h", "91", "junk")],
            }
            field.value = "30h"
            await pilot.pause()
            try:
                seen["30h"] = field.minutes
            except ValueError as refused:
                seen["30h"] = str(refused)
            return seen

    seen = asyncio.run(go())
    assert seen == {
        "kind": True,
        "shown": ("1 h 30 min", 90),
        "holds": [True, True, False, False],
        "30h": "the idle time is 1 min to 24 h",
    }, seen


# --- auto-stop in App settings ---------------------------------------------------------------


async def _advanced(pilot: Pilot[None], host: AppHost) -> None:
    await settle_settings(pilot)
    host.query_one(f"#{AGENT_ADVANCED}", Collapsible).collapsed = False
    await settle_settings(pilot)


def test_auto_stop_is_a_switch_and_its_idle_time_in_the_fleet_section_on_and_five_minutes() -> None:
    """Where the other fleet behaviour sits (Agent settings ▸ Advanced ▸ *Fleet*), first in it:
    the switch on and the idle time five minutes, as the defaults are, the idle time a nested
    row under the switch."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, Any]:
        await _advanced(pilot, host)
        page = host.query_one(AppSettingsView)
        switch = host.query_one(f"#{settings_mod.AUTO_STOP}", Switch)
        field = host.query_one(f"#{settings_mod.AUTO_STOP_IDLE}", settings_kit.DurationInput)
        rows = [
            next(a for a in control.ancestors if isinstance(a, SettingRow))
            for control in (switch, field)
        ]
        found = [section_of(row, page) for row in rows]
        return {
            "switch": switch.value,
            "field": field.value,
            "shown": [bool(row.display) for row in rows],
            "nested": [row.has_class("-nested") for row in rows],
            "labels": [row.label_text for row in rows],
            "sections": [None if section is None else section.title for section in found],
        }

    seen = drive_settings(scenario)
    assert (seen["switch"], seen["field"]) == (True, "5 min"), seen
    assert FleetSettings().auto_stop_finished is True
    assert FleetSettings().auto_stop_idle_minutes == 5
    assert seen["shown"] == [True, True] and seen["nested"] == [False, True], seen
    assert seen["labels"] == ["stop when done", "after idle for"], seen
    assert seen["sections"] == ["Fleet", "Fleet"], seen


def test_the_switch_saves_off_hides_the_idle_time_and_ctrl_z_brings_both_back() -> None:
    """Off is saved at once (``auto_stop_finished = false``), and the idle time's row goes, as
    power saver's limits go while it is off: Search settings no longer lists it. ctrl+z: on
    again, a first change taken back to not set (CF1), and the row back."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, Any]:
        await _advanced(pilot, host)
        switch = host.query_one(f"#{settings_mod.AUTO_STOP}", Switch)
        row = host.query_one(f"#{settings_mod.AUTO_STOP_IDLE_ROW}", SettingRow)
        tabs = host.query_one("#app-settings-tabs", TabbedContent)
        switch.focus()
        switch.value = False
        await settle_settings(pilot)
        seen: dict[str, Any] = {
            "file off": _config_toml().get("fleet", {}),
            "row off": bool(row.display),
            "listed off": [f.row.label_text for f in settings_kit.index(tabs)],
            "said": [m for m, _ in host.notices if m.startswith("Saved ")],
        }
        await pilot.press("ctrl+z")
        await settle_settings(pilot)
        seen["file back"] = _config_toml().get("fleet", {})
        seen["back"] = (switch.value, bool(row.display), load_config().fleet.auto_stop_finished)
        seen["listed back"] = [f.row.label_text for f in settings_kit.index(tabs)]
        return seen

    seen = drive_settings(scenario)
    assert seen["file off"].get("auto_stop_finished") is False, seen["file off"]
    assert seen["row off"] is False
    assert "after idle for" not in seen["listed off"], "a hidden row is not listed"
    assert "stop when done" in seen["listed off"]
    assert seen["said"] == ["Saved auto-stop: off · Undo: ctrl+z"], seen["said"]
    assert "auto_stop_finished" not in seen["file back"], "a first change undone: not set"
    assert seen["back"] == (True, True, True), seen["back"]
    assert "after idle for" in seen["listed back"]


def test_a_time_no_float_holds_is_refused_and_shown_never_an_overflow() -> None:
    """A pasted number of 400 digits is ``inf`` to ``float``, and ``round`` of an infinity raises
    ``OverflowError``, which no page catches: off every range, and refused so. A file's ``inf``
    is shown as it is, and refused when kept."""
    huge = "9" * 400
    assert settings_kit.parse_duration(huge) == math.inf
    assert settings_kit.parse_duration(huge + "h") == math.inf
    assert settings_kit.duration_text(math.inf) == "inf min"
    assert settings_kit.duration_text(1e308) == "1e+308 min"
    for words, why in ((huge, "the idle time is 1 min to 24 h"), ("inf min", "not a length")):
        with pytest.raises(ValueError, match=why):
            settings_kit.duration_minutes(words, 1, 1440, "the idle time")


@pytest.mark.parametrize(
    "typed", ["9" * 400, "inf", "1e400", "nan"], ids=["400 nines", "inf", "1e400", "nan"]
)
def test_the_page_stays_up_and_refuses_a_time_too_long_for_a_float_or_no_number(typed: str) -> None:
    """Committed in the field: refused under the row in the field's words, nothing written, and
    the page still answers (a second, good time is then kept)."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, Any]:
        await _advanced(pilot, host)
        page = host.query_one(AppSettingsView)
        field = host.query_one(f"#{settings_mod.AUTO_STOP_IDLE}", Input)
        field.focus()
        await settle_settings(pilot)
        field.value = typed
        await pilot.press("enter")
        await settle_settings(pilot)
        seen: dict[str, Any] = {
            "refused": page.problem(field),
            "file": "auto_stop_idle_minutes" in _config_toml().get("fleet", {}),
        }
        field.value = "10"
        await pilot.press("enter")
        await settle_settings(pilot)
        seen["then"] = (
            load_config().fleet.auto_stop_idle_minutes,
            field.value,
            page.problem(field),
        )
        return seen

    seen = drive_settings(scenario)
    assert seen["refused"].startswith("not saved: "), seen
    assert ("1 min to 24 h" in seen["refused"]) is (typed == "9" * 400), seen
    assert seen["file"] is False, "nothing written"
    assert seen["then"] == (10, "10 min", ""), seen


def test_the_idle_time_saves_normalised_refuses_30h_under_its_row_and_ctrl_z_puts_it_back() -> None:
    """Typed as a person says it, kept on Enter and shown as kept; the same time typed again
    saves nothing; ``30h`` is refused in the kit's line under the row, nothing written; ctrl+z
    takes the kept time back (a first change: not set again, so five minutes, the default)."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> dict[str, Any]:
        await _advanced(pilot, host)
        page = host.query_one(AppSettingsView)
        field = host.query_one(f"#{settings_mod.AUTO_STOP_IDLE}", Input)
        seen: dict[str, Any] = {}

        async def typed(words: str) -> None:
            field.focus()
            await settle_settings(pilot)
            field.value = words
            await pilot.press("enter")
            await settle_settings(pilot)

        await typed("90 min")
        seen["kept"] = (load_config().fleet.auto_stop_idle_minutes, field.value)
        await typed("90")  # the same time in other words: nothing to save
        seen["same"] = (field.value, page.problem(field))
        await typed("30h")
        seen["refused"] = (
            page.problem(field),
            load_config().fleet.auto_stop_idle_minutes,
            field.value,
        )
        seen["said"] = [m for m, _ in host.notices if m.startswith("Saved ")]
        await pilot.press("ctrl+z")
        await settle_settings(pilot)
        seen["undone"] = (
            "auto_stop_idle_minutes" in _config_toml().get("fleet", {}),
            load_config().fleet.auto_stop_idle_minutes,
            field.value,
            page.problem(field),
        )
        return seen

    seen = drive_settings(scenario)
    assert seen["kept"] == (90, "1 h 30 min"), seen["kept"]
    assert seen["same"] == ("1 h 30 min", ""), seen["same"]
    assert seen["refused"] == ("not saved: the idle time is 1 min to 24 h", 90, "30h"), seen
    assert seen["said"] == ["Saved the idle time before a stop · Undo: ctrl+z"], seen["said"]
    assert seen["undone"] == (False, 5, "5 min", ""), seen["undone"]


@pytest.mark.parametrize("size", [(80, 24), (120, 40)], ids=["80x24", "120x40"])
def test_auto_stops_labels_are_short_lower_case_and_one_line_as_their_neighbours(
    size: tuple[int, int],
) -> None:
    """Beside *escape key* and *native agent teams off*: lower case, and each label one line in
    the label column, at 80x24 (where it is narrowest, beside the sidebar) and at 120x40. A
    longer one wrapped to two and three lines there."""

    async def go(pilot: Pilot[None]) -> list[tuple[str, int]]:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected())
        await settle(app)
        page = app.query_one(AppSettingsView)
        page.query_one(f"#{AGENT_ADVANCED}", Collapsible).collapsed = False
        await settle(app)
        seen = []
        for wid in (settings_mod.AUTO_STOP, settings_mod.AUTO_STOP_IDLE):
            control = page.query_one(f"#{wid}")
            control.scroll_visible(animate=False)
            await settle(app)
            row = next(a for a in control.ancestors if isinstance(a, SettingRow))
            assert row.label is not None
            seen.append((row.label_text, row.label.region.height))
        return seen

    seen = drive(go, size=size)
    assert seen == [("stop when done", 1), ("after idle for", 1)], seen


@pytest.mark.parametrize(
    ("query", "found"),
    [
        ("stop", "stop when done"),
        ("idle", f"stop when done{settings_kit.CRUMB}after idle for"),
        ("auto", "stop when done"),
    ],
)
def test_search_settings_finds_auto_stop(query: str, found: str) -> None:
    """*Search settings* finds both rows by their words (``stop``, ``idle``) and by what the
    panel says of them, and names where they are: Agent settings ▸ Fleet."""

    async def scenario(pilot: Pilot[None], host: AppHost) -> list[str]:
        await settle_settings(pilot)
        search = host.query_one(SettingsSearch)
        field = host.query_one(f"#{settings_kit.SEARCH_ID}", Input)
        field.value = query
        await settle_settings(pilot)
        return [entry.said for entry in search.results]

    said = drive_settings(scenario)
    crumb = settings_kit.CRUMB
    assert f"Agent settings{crumb}Fleet{crumb}{found}" in said, said


def test_the_panel_says_which_agents_stop_and_what_a_stop_keeps() -> None:
    """SU2: the panel says it, the keyboard on each row: which agents (a coder whose PR is in
    review, a tester that posted its verdict, a reviewer once no task waits in review), that a
    manager and the captain never are, that a stopped agent keeps its session and wakes when
    told, and that nothing it still runs is cut off. Whole at 120x40; at 80x24 the switch's are
    cut, whole in the panel's tooltip (tests/test_settings_help_panel.py)."""
    about, idle = settings_mod.AUTO_STOP_ABOUT, settings_mod.AUTO_STOP_IDLE_ABOUT
    for words in (
        "Auto-stop",
        "a coder whose PR is in review",
        "a tester that has posted its verdict",
        "a reviewer once no task waits in review",
        "Never a manager or the captain",
    ):
        assert words in about, words
    for words in ("keeps its session", "wakes when told", "Nothing it still runs is cut off"):
        assert words in idle, words

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected())
        await settle(app)
        page = app.query_one(AppSettingsView)
        page.query_one(f"#{AGENT_ADVANCED}", Collapsible).collapsed = False
        await settle(app)
        panel = page.query_one(HelpPanel)
        seen: dict[str, Any] = {}
        for wid in (settings_mod.AUTO_STOP, settings_mod.AUTO_STOP_IDLE):
            control = page.query_one(f"#{wid}")
            control.scroll_visible(animate=False)
            control.focus()
            await settle(app)
            seen[wid] = (panel.said, fit(panel.said, panel.content_size.width)[1])
        return seen

    seen = drive(go, size=(120, 40))
    assert seen == {
        settings_mod.AUTO_STOP: (about, False),
        settings_mod.AUTO_STOP_IDLE: (idle, False),
    }, seen


# --- the power saver quick toggle -------------------------------------------------------------


def _toggle(app: FleetApp) -> Any:
    return app.query_one(sidebar_mod.PowerSaverToggle)


def _toggle_seen(app: FleetApp) -> tuple[str, bool, str]:
    toggle = _toggle(app)
    return shown(toggle), toggle.has_class("-on"), str(toggle.tooltip)


def _tip(on: bool, cpu: int = 25, memory: int = 35) -> str:
    if on:
        return f"Power saver: on · {cpu}% CPU, {memory}% memory · click to turn off"
    return f"Power saver: off · click to keep agents under {cpu}% CPU, {memory}% memory"


@pytest.fixture
def on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    """Power saver's words as macOS says them: no Linux line on nice 19 (its own test below)."""
    monkeypatch.setattr(power_saver, "before_on_said", functools.partial(_BEFORE_ON_SAID, "darwin"))


@pytest.mark.skipif(WINDOWS, reason="no toggle on native Windows: its own test below")
@pytest.mark.usefixtures("on_macos")
def test_one_click_turns_power_saver_on_through_the_switchs_path_and_another_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through ``settings.set_power_saver``, the switch App settings' and the tray's turn, with
    the limits App settings holds (here 40% CPU, set first): the file says so at once, the glyph
    is lit (its ``-on`` class), its words say the state and the limits, and each click says what
    it did, naming no command (R13). The sidebar's ``power saver`` mark follows, as before."""
    settings_service.set_power_saver_limit("cpu_percent", 40)
    real = settings_service.set_power_saver
    asked: list[bool] = []

    def spied(on: bool) -> Any:
        asked.append(on)
        return real(on)

    monkeypatch.setattr(settings_service, "set_power_saver", spied)
    told = toast_log.record_from_start(monkeypatch, FleetApp)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await to_the_sidebar(app)
        mark = app.query_one(PowerSaverMark)
        seen: dict[str, Any] = {"before": _toggle_seen(app)}
        for state in ("on", "off"):
            await pilot.click(TOGGLE)
            await settle(app)
            seen[state] = (*_toggle_seen(app), load_config().power_saver, bool(mark.display))
        seen["told"] = [m for m in told if m.startswith("Power saver")]
        return seen

    seen = drive(go)
    glyph = icons.POWER_SAVER_ICON
    assert seen["before"] == (glyph, False, _tip(False, 40)), seen["before"]
    shown_on, lit_on, tip_on, file_on, mark_on = seen["on"]
    assert (shown_on, lit_on, tip_on, mark_on) == (glyph, True, _tip(True, 40), True), seen["on"]
    assert (file_on.enabled, file_on.cpu_percent, file_on.memory_percent) == (True, 40, 35)
    shown_off, lit_off, tip_off, file_off, mark_off = seen["off"]
    assert (shown_off, lit_off, tip_off, mark_off) == (glyph, False, _tip(False, 40), False)
    assert (file_off.enabled, file_off.cpu_percent) == (False, 40)
    assert asked == [True, False], "the switch's own path, once a click"
    assert seen["told"] == [
        "Power saver on: agents kept under 40% CPU, 35% memory, as best rlx can",
        "Power saver off: agents go back to normal at rlx's next tick",
    ], seen["told"]
    for words in (*seen["told"], tip_on, tip_off):
        assert "`" not in words and "rlx power-saver" not in words, words


@pytest.mark.skipif(WINDOWS, reason="no toggle on native Windows: its own test below")
def test_off_the_glyph_is_muted_on_it_is_lit_in_the_themes_accent_and_bold() -> None:
    """Off, as the row's other idle marks: the muted ink (silence's on, struck, is drawn in it).
    On, the theme's accent made to read on the sidebar (``$rlx-action``, the ink of its Spawn
    agent) and bold, so it is not said by colour alone."""

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await to_the_sidebar(app)
        toggle = _toggle(app)
        silence = app.query_one(sidebar_mod.SilenceToggle)
        silence.show(True)  # its muted ink, read off the same theme
        seen: dict[str, Any] = {}
        for on in (False, True):
            settings = load_config().power_saver.model_copy(update={"enabled": on})
            app.sidebar.show_power_saver(settings)
            await settle(app)
            seen["on" if on else "off"] = (toggle.styles.color, bool(toggle.styles.text_style.bold))
        seen["muted"] = silence.styles.color
        seen["accent"] = Color.parse(app.get_css_variables()["rlx-action"])
        return seen

    seen = drive(go)
    assert seen["off"] == (seen["muted"], False), seen
    assert seen["on"] == (seen["accent"], True), seen
    assert seen["muted"] != seen["accent"], seen


@pytest.mark.skipif(WINDOWS, reason="no toggle on native Windows: its own test below")
@pytest.mark.usefixtures("on_macos")
def test_the_toggle_follows_power_saver_turned_elsewhere_at_the_next_frame() -> None:
    """App settings' switch, the tray's item and ``rlx power-saver on|off`` all write the file;
    the toggle shows what the next frame reads, the limits with it."""

    async def go(pilot: Pilot[None]) -> list[tuple[str, bool, str]]:
        app = fleet_app(pilot)
        await settle(app)
        seen = [_toggle_seen(app)]
        settings_service.set_power_saver_limit("memory_percent", 50)
        settings_service.set_power_saver(True)  # as the tray's `rlx power-saver on` does
        seen.append(_toggle_seen(app))
        await refreshed(app)
        seen.append(_toggle_seen(app))
        settings_service.set_power_saver(False)
        await refreshed(app)
        seen.append(_toggle_seen(app))
        return seen

    glyph = icons.POWER_SAVER_ICON
    assert drive(go) == [
        (glyph, False, _tip(False)),
        (glyph, False, _tip(False)),  # until the next frame
        (glyph, True, _tip(True, memory=50)),
        (glyph, False, _tip(False, memory=50)),
    ]


@pytest.mark.skipif(WINDOWS, reason="no toggle on native Windows: its own test below")
@pytest.mark.usefixtures("on_macos")
def test_a_click_while_a_frame_is_read_is_not_undone_by_that_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The click lands after a frame's read found the file off, before that frame is painted
    (held right in its read of ``[power_saver]``): the frame leaves the toggle as clicked, and the
    next one reads it so."""
    real_read = settings_service.power_saver_setting
    armed, began, release = threading.Event(), threading.Event(), threading.Event()

    def held_read() -> Any:
        found = real_read()  # the file as the frame's read finds it, before the click
        if armed.is_set() and threading.current_thread() is not threading.main_thread():
            armed.clear()
            began.set()
            release.wait(60)
        return found

    monkeypatch.setattr(settings_service, "power_saver_setting", held_read)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await to_the_sidebar(app)
        armed.set()
        app.refresh_data()
        assert await asyncio.to_thread(began.wait, 30), "the frame's read never began"
        await pilot.click(TOGGLE)
        await settle_page(app, group="not-the-fleet-read")  # the click lands; the read holds
        seen: dict[str, Any] = {"clicked": _toggle(app).on}
        release.set()
        await settle(app)
        seen["painted"] = _toggle(app).on
        await refreshed(app)
        seen["later"] = (_toggle(app).on, load_config().power_saver.enabled)
        return seen

    assert drive(go) == {"clicked": True, "painted": True, "later": (True, True)}


@pytest.mark.skipif(WINDOWS, reason="no toggle on native Windows: its own test below")
def test_from_a_fleet_agents_environment_the_click_changes_nothing_and_says_whose_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Power saver is the owner's switch (PS1): an asq run in an agent's shell is refused by the
    switch's own path, nothing is written, the toggle shows the file (off), and a toast says so,
    as App settings' switch says it."""
    monkeypatch.setenv(FLEET_AGENT_ENV_VAR, "agt_an_agent")
    told = toast_log.record_from_start(monkeypatch, FleetApp)

    async def go(pilot: Pilot[None]) -> tuple[bool, list[str]]:
        app = fleet_app(pilot)
        await to_the_sidebar(app)
        await pilot.click(TOGGLE)
        await settle(app)
        return _toggle(app).on, [m for m in told if "power saver" in m]

    on, said = drive(go)
    assert on is False and load_config().power_saver.enabled is False
    assert len(said) == 1 and "owner" in said[0] and "nothing was changed" in said[0], said


@pytest.mark.skipif(WINDOWS, reason="no toggle on native Windows: its own test below")
def test_from_a_fleet_agents_environment_the_toast_says_where_it_is_turned_never_a_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R13 (QT1's tester): the refusal's toast named the command the owner types. asq never
    points a person at the command line: it says why this rlx may not, and where in rlx power
    saver is turned, in rlx's words. A shell, an agent's, is still told the command (its own
    test, ``test_shell_advice``)."""
    from aisquare.cli.ui.views.doctor import COMMAND

    monkeypatch.setenv(FLEET_AGENT_ENV_VAR, "agt_an_agent")
    told = toast_log.record_from_start(monkeypatch, FleetApp)

    async def go(pilot: Pilot[None]) -> list[str]:
        app = fleet_app(pilot)
        await to_the_sidebar(app)
        await pilot.click(TOGGLE)
        await settle(app)
        return [m for m in told if "power saver" in m]

    said = drive(go)
    assert said == [
        "power saver is the owner's switch, and this rlx runs in an agent's session, so nothing "
        "was changed: the tray's menu, or Power saver in rlx opened outside the agents' "
        "sessions, turns it on"
    ], said
    assert COMMAND.search(said[0]) is None and "`" not in said[0]
    assert load_config().power_saver.enabled is False


@pytest.mark.skipif(WINDOWS, reason="no toggle on native Windows: its own test below")
def test_a_config_that_will_not_be_written_leaves_power_saver_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(on: bool) -> Any:
        raise OSError("read-only file system")

    monkeypatch.setattr(settings_service, "set_power_saver", refuse)
    told = toast_log.record_from_start(monkeypatch, FleetApp)

    async def go(pilot: Pilot[None]) -> tuple[bool, list[str]]:
        app = fleet_app(pilot)
        await to_the_sidebar(app)
        await pilot.click(TOGGLE)
        await settle(app)
        return _toggle(app).on, [m for m in told if "power saver" in m]

    on, said = drive(go)
    assert on is False and load_config().power_saver.enabled is False
    assert said == [
        "could not write the config — power saver is left as it was: read-only file system"
    ], said


@pytest.mark.skipif(WINDOWS, reason="no toggle on native Windows: its own test below")
def test_display_hides_the_toggle_and_leaves_power_saver_as_it_is() -> None:
    """App settings ▸ Display ▸ *Show the power saver toggle*, on by default: off hides the glyph
    at once and is kept as the person's (CF1: written though the other way is the default);
    power saver, on here, stays on, its mark under the status line too. On again, it shows."""
    settings_service.set_power_saver(True)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        app.post_message(AppSettingsSelected())
        await settle(app)
        app.query_one("#app-settings-tabs", TabbedContent).active = DISPLAY_TAB
        await settle(app)
        box = app.query_one("#ui-show-power-saver-toggle", Checkbox)
        mark = app.query_one(PowerSaverMark)
        before = (box.value, bool(_toggle(app).display), str(box.label))
        seen: dict[str, Any] = {"before": before}
        await pilot.click("#ui-show-power-saver-toggle")
        await settle(app)
        seen["off"] = (
            bool(_toggle(app).display),
            _config_toml()["ui"].get("show_power_saver_toggle"),
            load_config().power_saver.enabled,
            bool(mark.display),
        )
        await pilot.click("#ui-show-power-saver-toggle")
        await settle(app)
        seen["on"] = (bool(_toggle(app).display), load_config().ui.show_power_saver_toggle)
        return seen

    seen = drive(go)
    assert seen["before"] == (True, True, "Show the power saver toggle"), seen
    assert seen["off"] == (False, False, True, True), seen["off"]
    assert seen["on"] == (True, True), seen["on"]


@pytest.mark.parametrize(
    ("platform", "shown_here"), [("linux", True), ("darwin", True), ("win32", False)]
)
def test_on_native_windows_the_toggle_is_never_shown_and_the_legend_names_it_not(
    platform: str, shown_here: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Linux, a macOS and a win32 ``sys.platform`` view: power saver does nothing on native
    Windows, so the toggle is not shown there whatever Display says, and the ``?`` legend does
    not name it; elsewhere Display decides. On Linux its words say, before a click lowers
    anything, that nice 19 lasts (as App settings' switch does)."""
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(power_saver, "before_on_said", functools.partial(_BEFORE_ON_SAID, platform))
    toggle = sidebar_mod.PowerSaverToggle()
    assert bool(toggle.display) is shown_here
    assert sidebar_mod.power_saver_toggle_shown(True) is shown_here
    assert sidebar_mod.power_saver_toggle_shown(False) is False
    legend = HelpScreen("f12").keys_text().plain
    assert ("power saver, just before" in legend) is shown_here, legend
    tip = str(toggle.tooltip)
    linux = power_saver.LINUX_KEPT_LOW
    assert tip.endswith(f" · {linux}") is (platform == "linux"), tip
    assert settings_mod.power_saver_toggle_about().startswith("Not shown") is (not shown_here)


def test_the_legend_names_the_toggle_beside_silences_with_its_own_glyph(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ``?`` screen's bottom-row legend, under *Beside Settings*: silence's lines, then the
    power saver toggle's, its glyph as drawn there (lit when on) and what a click does."""
    monkeypatch.setattr(sys, "platform", "darwin")
    legend = HelpScreen("f12").keys_text()
    plain = legend.plain
    silence = plain.index("silence, at the row's end")
    power = plain.index(f"  {icons.POWER_SAVER_ICON}")
    assert silence < power < plain.index("The line under"), plain
    assert (
        f" power saver, just before {icons.SOUND_ON_ICON}: one click turns it on, "
        f"{icons.POWER_SAVER_ICON} lit:\n"
        "              agents kept under its limits; another click, off\n"
        "              (App settings ▸ Display can hide it)\n"
    ) in plain


@pytest.mark.skipif(WINDOWS, reason="no toggle on native Windows: its own test below")
@pytest.mark.parametrize("size", [(60, 24), (80, 24), (120, 40)], ids=["60x24", "80x24", "120x40"])
@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
def test_the_bottom_row_fits_the_toggle_just_before_silences(
    size: tuple[int, int], on: bool
) -> None:
    """On the *Settings* row, its words and the doctor's ✗/⚠ whole, then the power saver glyph,
    then silence's, at the row's end: each one cell, inside the sidebar, on the row's line."""
    if on:
        settings_service.set_power_saver(True)

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await to_the_sidebar(app)
        app.query_one(SettingsRow).show_findings(1, 2)  # the doctor's widest badge
        await settle(app)
        row, power = app.query_one(SettingsRow), _toggle(app)
        silence = app.query_one(sidebar_mod.SilenceToggle)
        bar = app.query_one(OthersSection).query_one("#settings-bar")
        return {
            "regions": (row.region, power.region, silence.region, bar.content_region),
            "drawn": (composited_text(app, power).strip(), composited_text(app, silence).strip()),
            "words": composited_text(app, row).rstrip(),
            "lit": power.on,
        }

    seen = drive(go, size=size)
    row, power, silence, bar = seen["regions"]
    assert row.y == power.y == silence.y and row.height == power.height == 1, seen
    assert bar.contains_region(row) and bar.contains_region(power), seen
    assert row.right <= power.x and power.right <= silence.x and silence.right == bar.right, seen
    assert seen["drawn"] == (icons.POWER_SAVER_ICON, icons.SOUND_ON_ICON), seen
    assert seen["words"].endswith("Settings  ✗ 1  ⚠ 2"), seen["words"]
    assert seen["lit"] is on


def test_the_quick_toggle_is_one_kind_silences_toggle_and_power_savers_alike() -> None:
    """One component (``sidebar.QuickToggle``): silence's toggle moved onto it, and power saver's
    is its first new one; the next quick toggle is a subclass."""
    quick = sidebar_mod.QuickToggle
    assert issubclass(sidebar_mod.SilenceToggle, quick)
    assert issubclass(sidebar_mod.PowerSaverToggle, quick)
    assert isinstance(sidebar_mod.PowerSaverToggle().clicked(), sidebar_mod.PowerSaverToggled)
    assert isinstance(sidebar_mod.SilenceToggle().clicked(), sidebar_mod.SilenceToggled)
