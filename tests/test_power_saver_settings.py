"""PS1: power saver in App settings ▸ User preferences, the reusable ``Slider``, and the sidebar's
mark while it is on.

The switch shows the two limits only while power saver is on; each limit is a ``Slider``
(``cli.ui.widgets.slider``: ←/→ a step, Home/End the ends, a click on its track), saved once it
rests, re-read when the form is. The slider knows nothing of power saver: SU1's settings kit
adopts it.
"""

from __future__ import annotations

import functools
import sys
import threading
import time
from collections.abc import Callable

import pytest
from rich.text import Text
from textual.app import App, ComposeResult
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Static, Switch, TabbedContent

from aisquare.cli.ui import app as ui_app
from aisquare.cli.ui import settings_kit
from aisquare.cli.ui.power_saver_mark import PowerSaverMark
from aisquare.cli.ui.save_model import page_of
from aisquare.cli.ui.settings_kit import HelpPanel, Section, SettingRow, fit
from aisquare.cli.ui.sidebar import AppSettingsSelected
from aisquare.cli.ui.views import settings_power_saver as section_view
from aisquare.cli.ui.views.app_settings import PREFERENCES_TAB
from aisquare.cli.ui.views.settings_power_saver import PowerSaverSection
from aisquare.cli.ui.widgets.slider import Slider
from aisquare.core import paths
from aisquare.core.config import PowerSaverSettings, held_keys, load_config
from aisquare.core.orchestrator import FLEET_AGENT_ENV_VAR
from aisquare.services import power_saver
from aisquare.services import settings as settings_service
from tests.test_ui_shell import drive, fleet_app, settle
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script

_BEFORE_ON_SAID = power_saver.before_on_said
"""The real one, which a test binds to a platform (as the CLI's tests do), so a section that
asked for ``why=True`` would get the long line and fail on what it shows, not on a TypeError."""

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

#: The most a test waits for the sliders' save (``SAVE_AFTER`` after they rest), polling the
#: file: never a fixed wait used as the sync.
SAVED_WITHIN = 10.0


async def _saved(pilot: Pilot[None], read: Callable[[], int], want: int) -> int:
    """What ``read`` (the file's value) gives once it is ``want``, asked every 50 ms for at most
    :data:`SAVED_WITHIN`; what it last gave, if never."""
    deadline = time.monotonic() + SAVED_WITHIN
    while (got := read()) != want and time.monotonic() < deadline:
        await pilot.pause(0.05)
    return got


def _cpu() -> int:
    return load_config().power_saver.cpu_percent


def _memory() -> int:
    return load_config().power_saver.memory_percent


# --- the Slider, alone ------------------------------------------------------------------------


class OneSlider(App[None]):
    def __init__(self, slider: Slider) -> None:
        super().__init__()
        self.slider = slider
        self.changes: list[int] = []

    def compose(self) -> ComposeResult:
        yield self.slider

    def on_slider_changed(self, event: Slider.Changed) -> None:
        assert event.control is self.slider
        self.changes.append(event.value)


def _percent(value: int) -> str:
    return f"{value}% of it"


def _run(slider: Slider, steps: object, size: tuple[int, int] = (60, 5)) -> OneSlider:
    app = OneSlider(slider)

    async def go() -> None:
        async with app.run_test(size=size) as pilot:
            await steps(pilot, app.slider)  # type: ignore[operator]

    import asyncio

    asyncio.run(go())
    return app


@pytest.mark.parametrize(
    ("given", "kept"), [(27, 25), (28, 30), (3, 10), (200, 80), (80, 80), (10, 10)]
)
def test_a_value_is_kept_on_a_step_inside_the_range(given: int, kept: int) -> None:
    assert Slider(given, minimum=10, maximum=80, step=5).value == kept


def test_the_keys_step_and_reach_each_end_and_each_change_is_posted_once() -> None:
    async def steps(pilot: Pilot[None], slider: Slider) -> None:
        slider.focus()
        for key in ("right", "right", "left", "end", "right", "home", "left"):
            await pilot.press(key)
        await pilot.pause()

    app = _run(Slider(25, minimum=10, maximum=80, step=5, formatter=_percent), steps)
    assert app.changes == [30, 35, 30, 80, 10], "at an end a step further changes nothing"
    assert app.slider.value == 10


def test_nothing_is_posted_for_the_value_it_was_made_with() -> None:
    async def steps(pilot: Pilot[None], slider: Slider) -> None:
        await pilot.pause()

    assert _run(Slider(25, minimum=10, maximum=80, step=5), steps).changes == []


@pytest.mark.parametrize("compact", [False, True], ids=["bordered", "compact"])
def test_a_click_on_the_track_sets_the_value_under_it_and_one_on_the_words_does_not(
    compact: bool,
) -> None:
    seen: dict[str, int] = {}

    async def steps(pilot: Pilot[None], slider: Slider) -> None:
        content = slider.content_region
        inset = (content.x - slider.region.x, content.y - slider.region.y)
        track = slider._track_width(content.width)
        seen["track"] = track
        await pilot.click(Slider, offset=(inset[0] + track - 1, inset[1]))
        seen["last"] = slider.value
        await pilot.click(Slider, offset=(inset[0], inset[1]))
        seen["first"] = slider.value
        middle = track // 2
        await pilot.click(Slider, offset=(inset[0] + middle, inset[1]))
        seen["middle"] = slider.value
        seen["under the middle"] = slider.value_at(middle, track)
        await pilot.click(Slider, offset=(inset[0] + track + 3, inset[1]))  # on the words
        seen["words"] = slider.value

    slider = Slider(25, minimum=10, maximum=80, step=5, formatter=_percent, compact=compact)
    _run(slider, steps)
    assert seen["last"] == 80 and seen["first"] == 10
    value = seen["middle"]
    assert value == seen["under the middle"] and 10 < value < 80
    assert seen["words"] == value, "the words are no track"


def test_the_value_is_drawn_after_the_track_in_the_formatters_words() -> None:
    seen: list[str] = []

    async def steps(pilot: Pilot[None], slider: Slider) -> None:
        seen.append(slider.render().plain)
        slider.set_formatter(lambda value: f"{value} things")
        seen.append(slider.render().plain)

    _run(Slider(25, minimum=10, maximum=80, step=5, formatter=_percent, compact=True), steps)
    assert seen[0].rstrip().endswith("25% of it")
    assert seen[1].rstrip().endswith("25 things")
    assert "●" in seen[0] and "━" in seen[0] and "─" in seen[0]


def test_the_slider_knows_nothing_of_power_saver() -> None:
    """SU1 adopts it: it imports nothing of rlx's, and no name in its code is power saver's."""
    import ast
    from pathlib import Path

    from aisquare.cli.ui.widgets import slider as module

    tree = ast.parse(Path(module.__file__ or "").read_text(encoding="utf-8"))
    imported = {
        node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    } | {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert not [name for name in imported if name.startswith("aisquare")], imported
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    }
    assert not [name for name in names if "power" in name.lower()], names


# --- the section, in App settings ------------------------------------------------------------


async def _section(pilot: Pilot[None]) -> tuple[ui_app.FleetApp, PowerSaverSection]:
    app = fleet_app(pilot)
    app.post_message(AppSettingsSelected())
    await settle(app)
    app.query_one(TabbedContent).active = PREFERENCES_TAB
    await settle(app)
    section = app.query_one(PowerSaverSection)
    section.scroll_visible(animate=False, top=True)
    await settle(app)
    return app, section


def _row_of(control: Slider) -> object:
    """The kit's row a control sits in: its line's parent."""
    line = control.parent
    return None if line is None else line.parent


def _limits_shown(section: PowerSaverSection) -> bool:
    return bool(section.query_one(f"#{section_view.LIMITS}").display)


def test_the_switch_shows_the_limits_only_while_on_saves_at_once_and_the_mark_follows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Saved at once, the limits shown while on, and the sidebar's mark with it: from the
    switch, not a frame later (here no frame reads ``[power_saver]``, so only the switch can
    show it)."""
    monkeypatch.setattr(ui_app, "_power_saver_frame", lambda *, enforce: (None, False))

    async def go(pilot: Pilot[None]) -> list[tuple[bool, bool, bool]]:
        app, section = await _section(pilot)
        mark = app.query_one(PowerSaverMark)

        def now() -> tuple[bool, bool, bool]:
            return load_config().power_saver.enabled, _limits_shown(section), bool(mark.display)

        seen = [now()]
        for _ in range(2):
            await pilot.click(f"#{section_view.SWITCH}")
            await settle(app)
            seen.append(now())
        return seen

    on, off = (True, True, True), (False, False, False)
    assert drive(go, size=(120, 40)) == [off, on, off]


def test_power_saver_is_the_first_section_of_user_preferences_and_off_is_one_row() -> None:
    """The design's place (the manager's review): first in the tab, in sight as it
    opens, since it is turned on as a meeting starts; off, its title and the switch's row,
    whose words say what it does. Built of the settings' kit: its Section, a SettingRow with
    the kit's compact Switch, found by Search settings like every other setting."""

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app, section = await _section(pilot)
        prefs = app.query_one("#user-preferences")
        first = next(iter(prefs.query("*").results()), None)
        row = section.query_one(f"#{section_view.SWITCH_ROW}", SettingRow)
        found = settings_kit.index(app.screen)
        return {
            "first": None if first is None else first.id,
            "shown": [type(child).__name__ for child in section.children if child.display],
            "title": section.query_one(f"#{section_view.TITLE_ID}", Section).title,
            "label": row.label_text,
            "switch": (type(row.control).__name__, row.control.region.height),
            "searched": row in [entry.row for entry in found],
            "limits searched": [
                entry.row.label_text for entry in found if entry.section == "Power saver"
            ],
        }

    seen = drive(go, size=(120, 40))
    assert seen["first"] == "settings-power-saver"
    assert seen["shown"] == ["Section", "SettingRow"], "off: the title and the switch's row"
    assert seen["title"] == "Power saver"
    assert seen["label"] == "Limit rlx's CPU and memory"
    assert seen["switch"] == ("Switch", 1), "the kit's compact, one-line Switch"
    assert seen["searched"], "Search settings finds it as it finds every other row"
    assert seen["limits searched"] == ["Limit rlx's CPU and memory"], "off: no hidden slider"


def test_on_each_slider_is_a_kit_row_its_percent_on_the_track_what_it_comes_to_under_it() -> None:
    """On, a SettingRow per slider: the 26-cell control column holds the track and its percent,
    and the status line under it says what that comes to on this machine, again as it moves."""
    settings_service.set_power_saver(True)

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        _, section = await _section(pilot)
        section._machine = power_saver.Machine(14, 48 * 1024 * 1024)
        section._say_limits()
        cpu = section.query_one(f"#{section_view.CPU}", Slider)
        memory = section.query_one(f"#{section_view.MEMORY}", Slider)
        help_of = {
            key: str(section.query_one(f"#{key}", Static).render())
            for key in (section_view.CPU_HELP, section_view.MEMORY_HELP)
        }
        seen: dict[str, object] = {
            "rows": [type(_row_of(slider)).__name__ for slider in (cpu, memory)],
            "widths": (cpu.region.width, memory.region.width),
            "tracks": (str(cpu.render()).rstrip(), str(memory.render()).rstrip()),
            "help": help_of,
        }
        cpu.focus()
        await pilot.press("right")
        await pilot.pause()
        seen["moved"] = str(section.query_one(f"#{section_view.CPU_HELP}", Static).render())
        return seen

    seen = drive(go, size=(120, 40))
    assert seen["rows"] == ["SettingRow", "SettingRow"]
    assert seen["widths"] == (settings_kit.CONTROL_WIDTH, settings_kit.CONTROL_WIDTH)
    tracks = seen["tracks"]
    assert isinstance(tracks, tuple)
    cpu_track, memory_track = (str(track) for track in tracks)
    assert cpu_track.endswith(" 25%") and memory_track.endswith(" 35%")
    assert len(cpu_track) == len(memory_track), "the two tracks one length"
    assert seen["help"] == {
        section_view.CPU_HELP: "about 3.5 of 14 cores",
        section_view.MEMORY_HELP: "about 17 of 48 GB",
    }
    assert seen["moved"] == "about 4.2 of 14 cores", "said again as the slider moves"


def test_the_section_follows_the_file_while_it_shows() -> None:
    """The tray or ``rlx power-saver on`` turns the switch while App settings is open: the
    section shows it within a read or two, and opens its limits. A read begun before a save
    of the section's own is stale and never undoes it."""

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        _, section = await _section(pilot)
        switch = section.query_one(f"#{section_view.SWITCH}", Switch)
        limits = section.query_one(f"#{section_view.LIMITS}")
        seen: dict[str, object] = {"before": (switch.value, limits.display)}
        settings_service.set_power_saver(True)  # the tray's item, say
        for _ in range(int(SAVED_WITHIN / 0.1)):
            if switch.value:
                break
            await pilot.pause(0.1)
        seen["followed"] = (switch.value, limits.display)
        stale = section._saves
        section._keep_power_saver(lambda: settings_service.set_power_saver(False))
        section._show(section._shown)
        section.follow_power_saver_file(PowerSaverSettings(enabled=True), stale)
        seen["stale read"] = switch.value
        return seen

    seen = drive(go, size=(120, 40))
    assert seen["before"] == (False, False)
    assert seen["followed"] == (True, True), "the file's switch, shown while open"
    assert seen["stale read"] is False, "a read from before the section's own save is dropped"


@pytest.mark.skipif(sys.platform == "win32", reason="no power saver toggle on native Windows")
def test_the_bottom_bars_toggle_moves_the_open_switch_at_once_not_at_its_file_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SF1 (QT1's tester): a click on the bottom bar's power saver toggle tells App settings'
    switch as it saves, so the switch and its limits show it at once. Here the section never
    reads the file (its read every ``FILE_EVERY`` put off for an hour): before, the switch
    caught up only at that read. A slider resting at a value not saved yet stays where it
    rests through the click, and saves as it would have (its rest put off too, then run)."""
    monkeypatch.setattr(section_view, "FILE_EVERY", 3600.0)
    monkeypatch.setattr(section_view, "SAVE_AFTER", 3600.0)

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app, section = await _section(pilot)
        switch = section.query_one(f"#{section_view.SWITCH}", Switch)
        seen: dict[str, object] = {"before": (switch.value, _limits_shown(section))}
        await pilot.click("#power-saver-toggle")
        await settle(app)
        seen["on"] = (switch.value, _limits_shown(section), load_config().power_saver.enabled)
        cpu = section.query_one(f"#{section_view.CPU}", Slider)
        cpu.focus()
        await pilot.press("right")  # 30%, resting, not saved yet
        await settle(app)
        await pilot.click("#power-saver-toggle")
        await settle(app)
        seen["off"] = (
            switch.value,
            _limits_shown(section),
            cpu.value,
            load_config().power_saver.enabled,
        )
        section._save_pending()
        seen["rested"] = load_config().power_saver
        page = page_of(section)
        assert page is not None
        page.action_undo_change()  # the slider's change, taken back
        await settle(app)
        seen["undone"] = load_config().power_saver
        seen["switch after"] = switch.value
        return seen

    seen = drive(go, size=(120, 40))
    assert seen["before"] == (False, False)
    assert seen["on"] == (True, True, True), "the switch moves with the click, its limits open"
    assert seen["off"] == (False, False, 30, False), "and back, the resting slider kept"
    rested = seen["rested"]
    assert isinstance(rested, PowerSaverSettings)
    assert (rested.enabled, rested.cpu_percent) == (False, 30)
    undone = seen["undone"]
    assert isinstance(undone, PowerSaverSettings)
    assert (undone.enabled, undone.cpu_percent, seen["switch after"]) == (False, 25, False), (
        "the slider's Undo takes the slider back and leaves power saver as the toggle left it"
    )


@pytest.mark.skipif(sys.platform == "win32", reason="no power saver toggle on native Windows")
def test_the_toggle_from_another_page_starts_no_live_reads_on_the_hidden_section(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """App settings stays mounted behind another page once opened. The bottom bar's toggle
    turned on from that other page shows power saver on the hidden section (SF1), and must
    start no "rlx now" reads there: the live line is read while the section shows. Shown
    again, it reads (reviewer of SF1)."""
    reads: list[int] = []

    def counted() -> power_saver.Now:
        reads.append(1)
        return power_saver.Now(
            PowerSaverSettings(enabled=True),
            None,
            power_saver.Verdict(False, False),
            power_saver.State(),
            False,
        )

    monkeypatch.setattr(section_view, "read_now", counted)
    monkeypatch.setattr(section_view, "FILE_EVERY", 3600.0)

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app, section = await _section(pilot)
        switch = section.query_one(f"#{section_view.SWITCH}", Switch)
        await app.action_welcome()  # another page: App settings hidden, still mounted
        await settle(app)
        await pilot.click("#power-saver-toggle")
        await settle(app)
        seen: dict[str, object] = {
            "hidden": (switch.value, section._now_timer is None, len(reads)),
        }
        app.post_message(AppSettingsSelected())
        await settle(app)
        seen["shown"] = (section._now_timer is not None, len(reads) >= 1)
        return seen

    seen = drive(go, size=(120, 40))
    assert seen["hidden"] == (True, True, 0), "switched on, and no live read while hidden"
    assert seen["shown"] == (True, True), "shown again, the live line reads"


def test_each_slider_steps_by_key_saves_once_it_rests_and_reads_again_with_the_form(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two steps of the CPU slider, the file read between them and its rest: its rest is held
    (``SAVE_AFTER`` an hour) for that read, then run as its timer runs it. On the real 0.6 s, a
    runner slow enough to take longer than that between two key presses rested and saved the
    first step, and the read found 30 (CI run 49077501286, captain-off). The memory slider rests
    on the real timer."""
    settings_service.set_power_saver(True)
    rest = section_view.SAVE_AFTER
    monkeypatch.setattr(section_view, "SAVE_AFTER", 3600.0)

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app, section = await _section(pilot)
        cpu = section.query_one(f"#{section_view.CPU}", Slider)
        memory = section.query_one(f"#{section_view.MEMORY}", Slider)
        seen: dict[str, object] = {"shown": (cpu.value, memory.value)}
        cpu.focus()
        await pilot.press("right", "right")
        seen["before rest"] = _cpu()
        section._save_pending()  # its rest, as its timer runs it
        seen["cpu saved"] = await _saved(pilot, _cpu, 35)
        monkeypatch.setattr(section_view, "SAVE_AFTER", rest)
        memory.focus()
        await pilot.press("end")
        seen["memory at the end"] = await _saved(pilot, _memory, 80)
        await pilot.press("home")
        seen["memory saved"] = await _saved(pilot, _memory, 20)
        # Changed in the file by another surface (the CLI, the tray): the form reads it again.
        settings_service.set_power_saver_limit("cpu_percent", 60)
        section.reread(load_config())
        await settle(app)
        seen["reread"] = cpu.value
        return seen

    seen = drive(go, size=(120, 40))
    assert seen == {
        "shown": (25, 35),
        "before rest": 25,
        "cpu saved": 35,
        "memory at the end": 80,
        "memory saved": 20,
        "reread": 60,
    }


def _power_saver_keys() -> list[str]:
    """The ``[power_saver]`` keys the file holds: the person's (CF1)."""
    return [key[1] for key in settings_service.power_saver_held(held_keys())]


def test_ctrl_z_of_a_first_change_takes_its_key_back_to_not_set_and_sets_no_other() -> None:
    """CF1: the first change ever made to the switch or a limit, undone, leaves its key out of
    the file, so it follows the default again, and writes no key it never touched. A key the
    file held before keeps its value through an Undo (the switch's second change)."""

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app, section = await _section(pilot)
        seen: dict[str, object] = {}
        await pilot.click(f"#{section_view.SWITCH}")
        await settle(app)
        seen["on"] = _power_saver_keys()
        await pilot.press("ctrl+z")
        await settle(app)
        seen["undone"] = (_power_saver_keys(), load_config().power_saver.enabled)
        await pilot.click(f"#{section_view.SWITCH}")  # on: its key set again
        await settle(app)
        await pilot.click(f"#{section_view.SWITCH}")  # off: the file holds the key already
        await settle(app)
        await pilot.press("ctrl+z")
        await settle(app)
        seen["second undone"] = (_power_saver_keys(), load_config().power_saver.enabled)
        section.query_one(f"#{section_view.CPU}", Slider).focus()
        await pilot.press("right")
        seen["cpu saved"] = await _saved(pilot, _cpu, 30)
        seen["cpu keys"] = _power_saver_keys()
        await pilot.press("ctrl+z")
        await settle(app)
        seen["cpu undone"] = (_power_saver_keys(), _cpu())
        return seen

    assert drive(go, size=(120, 40)) == {
        "on": ["enabled"],
        "undone": ([], False),
        "second undone": (["enabled"], True),
        "cpu saved": 30,
        "cpu keys": ["cpu_percent", "enabled"],
        "cpu undone": (["enabled"], 25),
    }


def test_a_click_on_a_limits_track_sets_and_saves_it() -> None:
    settings_service.set_power_saver(True)

    async def go(pilot: Pilot[None]) -> tuple[int, int]:
        _, section = await _section(pilot)
        memory = section.query_one(f"#{section_view.MEMORY}", Slider)
        content = memory.content_region
        track = memory._track_width(content.width)
        x, y = content.x - memory.region.x, content.y - memory.region.y
        await pilot.click(f"#{section_view.MEMORY}", offset=(x + track - 1, y))
        return memory.value, await _saved(pilot, _memory, 80)

    assert drive(go, size=(120, 40)) == (80, 80)


def test_a_clamped_value_in_the_file_is_said_under_the_limits() -> None:
    config = paths.config_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        "config_version = 3\n[power_saver]\nenabled = true\ncpu_percent = 95\n", encoding="utf-8"
    )

    async def go(pilot: Pilot[None]) -> tuple[int, str, bool]:
        _, section = await _section(pilot)
        clamped = section.query_one(f"#{section_view.CLAMPED}", Static)
        words = clamped.render()
        plain = words.plain if isinstance(words, Text) else str(words)
        return section.query_one(f"#{section_view.CPU}", Slider).value, plain, clamped.display

    value, said, shown = drive(go, size=(120, 40))
    assert value == 80 and shown
    assert "cpu_percent was 95: it is 10 to 80 in steps of 5, so 80 is used" in said


def test_on_linux_the_note_says_before_on_that_nice_19_lasts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Said before anything is lowered: under the switch while it is off, in sight (shown, with
    a height of its own, the limits still hidden), and still there once it is on. The manager's
    decision is that Linux keeps nice 19 for 0.10.4. The control: macOS shows no such note.

    It is the switch row's own line, right under the switch: the row keeps the kit's one blank
    line after it, as every row does (``test_settings_line_up_and_search``, which the Linux CI
    legs run with it shown), so off nothing follows the row in the section, and on the limits
    come one blank line down."""
    monkeypatch.setattr(power_saver, "before_on_said", functools.partial(_BEFORE_ON_SAID, "darwin"))

    async def none(pilot: Pilot[None]) -> int:
        _, section = await _section(pilot)
        return len(section.query(f"#{section_view.BEFORE_ON}"))

    assert drive(none, size=(120, 40)) == 0
    monkeypatch.setattr(power_saver, "before_on_said", functools.partial(_BEFORE_ON_SAID, "linux"))

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app, section = await _section(pilot)
        row = section.query_one(f"#{section_view.SWITCH_ROW}", SettingRow)
        note = section.query_one(f"#{section_view.BEFORE_ON}", Static)
        words = note.render()

        def placed() -> tuple[object, ...]:
            line = row.control.parent
            assert isinstance(line, Widget)
            after = _next_shown(row)
            return (
                note.display and note.region.height > 0,
                _limits_shown(section),
                note.region.y == line.region.bottom and note.region.bottom <= row.region.bottom,
                None if after is None else after.region.y - row.region.bottom,
            )

        seen: dict[str, object] = {
            "off": placed(),
            "words": " ".join((words.plain if isinstance(words, Text) else str(words)).split()),
        }
        await pilot.click(f"#{section_view.SWITCH}")
        await settle(app)
        seen["on"] = placed()
        return seen

    assert drive(go, size=(120, 40)) == {
        "off": (True, False, True, None),
        "words": power_saver.LINUX_KEPT_LOW,
        "on": (True, True, True, 1),
    }


def test_the_panel_says_what_each_setting_does_and_the_section_draws_only_what_is_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SU2: what each setting does is the page's panel's, never drawn in the section. The mouse
    on the switch says the switch's words; the title, the section's line; the keyboard on a
    slider (the mouse resting on the panel), that limit's words, with why it is best effort:
    over either limit, spawns and test runs wait (the gate takes both). Each fits the panel's
    two lines at 80x24. What is drawn is what is so, each one short line there: Linux's nice 19
    until it ends under the switch, what each limit comes to, rlx now (on Windows, that it runs
    no agents there), and best effort."""
    monkeypatch.setattr(power_saver, "before_on_said", functools.partial(_BEFORE_ON_SAID, "linux"))
    settings_service.set_power_saver(True)
    abouts = (
        section_view.SWITCH_ABOUT,
        section_view.CPU_ABOUT,
        section_view.MEMORY_ABOUT,
        section_view.TITLE[1],
    )
    so = (
        section_view.BEFORE_ON,
        section_view.CPU_HELP,
        section_view.MEMORY_HELP,
        section_view.NOW_LINE,
        section_view.NOTE,
    )

    def words(widget: Widget) -> str:
        shown = widget.render()
        return " ".join((shown.plain if isinstance(shown, Text) else str(shown)).split())

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app, section = await _section(pilot)
        panel = app.query_one(HelpPanel)
        drawn = " ".join(words(widget) for widget in section.query(Static) if widget.display)
        seen: dict[str, object] = {
            "explained": [row.explained for row in section.query(SettingRow)],
            "drawn": [about for about in abouts if about in drawn],
            "cut": [fit(about, panel.content_size.width)[1] for about in abouts],
            "lines": {wid: section.query_one(f"#{wid}").region.height for wid in so},
            "best effort": words(section.query_one(f"#{section_view.NOTE}")),
        }
        said: dict[str, str] = {}
        for name, where in (("switch", section_view.SWITCH), ("title", section_view.TITLE_ID)):
            await pilot.hover(f"#{where}")
            await settle(app)
            said[name] = panel.said
        await pilot.hover(panel)
        await settle(app)
        for slider in (section_view.CPU, section_view.MEMORY):
            section.query_one(f"#{slider}").focus()
            await settle(app)
            said[slider] = panel.said
        seen["said"] = said
        return seen

    for limit in (section_view.CPU_ABOUT, section_view.MEMORY_ABOUT):
        assert limit.startswith("Over it, spawns and test runs wait"), "over either, both wait"
    seen = drive(go, size=(80, 24))
    assert seen["explained"] == list(abouts[:3]), "each row's words, for the panel"
    assert seen["drawn"] == [], "no row's words nor the section's line drawn in the section"
    assert seen["cut"] == [False] * 4, "each whole in the panel's two lines at 80x24"
    assert seen["lines"] == {wid: 1 for wid in so}, "what is so: one line each"
    assert seen["best effort"] == power_saver.BEST_EFFORT
    assert seen["said"] == {
        "switch": section_view.SWITCH_ABOUT,
        "title": section_view.TITLE[1],
        section_view.CPU: section_view.CPU_ABOUT,
        section_view.MEMORY: section_view.MEMORY_ABOUT,
    }


def _next_shown(widget: Widget) -> Widget | None:
    """The next shown sibling of ``widget``: what the blank line after a row is measured to."""
    parent = widget.parent
    assert isinstance(parent, Widget)
    siblings = list(parent.children)
    for after in siblings[siblings.index(widget) + 1 :]:
        if after.display and after.region.area:
            return after
    return None


def test_at_80x24_the_limits_fit_inside_the_tab_beside_the_sidebar() -> None:
    settings_service.set_power_saver(True)

    async def go(pilot: Pilot[None]) -> list[bool]:
        app, section = await _section(pilot)
        tab = app.query_one(f"#{PREFERENCES_TAB}")
        fits = []
        for wid in (section_view.SWITCH, section_view.CPU, section_view.MEMORY):
            widget = section.query_one(f"#{wid}")
            fits.append(widget.region.right <= tab.region.right and widget.region.width > 0)
        cpu = section.query_one(f"#{section_view.CPU}", Slider)
        fits.append(cpu.render().plain.rstrip().endswith("cores") or "%" in cpu.render().plain)
        return fits

    assert all(drive(go, size=(80, 24)))


def test_a_switch_the_config_will_not_take_is_refused_and_put_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(on: bool) -> PowerSaverSettings:
        raise OSError("read-only file system")

    monkeypatch.setattr(settings_service, "set_power_saver", refuse)

    async def go(pilot: Pilot[None]) -> tuple[bool, bool]:
        app, section = await _section(pilot)
        await pilot.click(f"#{section_view.SWITCH}")
        await settle(app)
        return section.query_one(f"#{section_view.SWITCH}", Switch).value, _limits_shown(section)

    assert drive(go, size=(120, 40)) == (False, False)
    assert load_config().power_saver.enabled is False


def test_from_a_fleet_agents_environment_the_switch_is_refused_in_the_owners_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(FLEET_AGENT_ENV_VAR, "agt_an_agent")

    async def go(pilot: Pilot[None]) -> bool:
        app, section = await _section(pilot)
        await pilot.click(f"#{section_view.SWITCH}")
        await settle(app)
        return section.query_one(f"#{section_view.SWITCH}", Switch).value

    assert drive(go, size=(120, 40)) is False
    assert load_config().power_saver.enabled is False


# --- the sidebar's mark, and the TUI's tick ---------------------------------------------------


def test_the_sidebar_says_power_saver_while_it_is_on() -> None:
    async def go(pilot: Pilot[None]) -> list[tuple[bool, str | None]]:
        app = fleet_app(pilot)
        mark = app.query_one(PowerSaverMark)
        seen: list[tuple[bool, str | None]] = [(bool(mark.display), None)]
        app.sidebar.show_power_saver(PowerSaverSettings(enabled=True, cpu_percent=30))
        await settle(app)
        tip = mark.tooltip if isinstance(mark.tooltip, str) else None
        seen.append((bool(mark.display), tip))
        app.sidebar.show_power_saver(PowerSaverSettings())
        await settle(app)
        seen.append((bool(mark.display), None))
        return seen

    seen = drive(go)
    assert [shown for shown, _ in seen] == [False, True, False]
    tip = seen[1][1]
    assert tip is not None and "30% CPU and 35% memory" in tip


def test_a_frame_with_no_service_picks_the_tick_and_never_runs_it_in_its_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(power_saver, "_tui_ticked", None)
    ticked: list[bool] = []
    monkeypatch.setattr(power_saver, "tick_power_saver", lambda **_: ticked.append(True))
    settings_service.set_power_saver(True)
    found, due = ui_app._power_saver_frame(enforce=False)
    assert found is not None and found.enabled and due is False, "a service ticks it"
    found, due = ui_app._power_saver_frame(enforce=True)
    assert due is (sys.platform != "win32")
    assert ticked == [], "decided in the frame's read, never ticked there"

    paths.config_path().write_text("[power_saver\n", encoding="utf-8")
    assert ui_app._power_saver_frame(enforce=True) == (None, False), "unreadable: the mark stays"


@pytest.mark.skipif(sys.platform == "win32", reason="rlx runs no agents on Windows: no tick")
def test_a_service_hosting_means_the_real_frame_never_picks_the_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through the real frame read: a service that hosts for this rlx ticks power saver, so no
    asq does; with none, the frame picks it."""
    from aisquare.services import service_host

    settings_service.set_power_saver(True)
    monkeypatch.setattr(power_saver, "tui_tick_due", lambda settings: True)
    monkeypatch.setattr(service_host, "hosting", lambda live: object())
    read = ui_app._read_frame(show_captured=False, captain=False)
    assert read.power_saver is not None and read.power_saver.enabled
    assert read.power_saver_due is False, "the service ticks it"
    monkeypatch.setattr(service_host, "hosting", lambda live: None)
    assert ui_app._read_frame(show_captured=False, captain=False).power_saver_due is True


def test_the_first_frame_never_picks_the_tick_on_the_ui_thread_a_threaded_frame_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """asq reads its first frame on the UI thread (``on_mount``): power saver's switch for the
    mark, never whether to tick, let alone the tick. A frame read in a thread picks it."""
    asked: list[bool] = []
    ticked: list[bool] = []

    def due(settings: PowerSaverSettings) -> bool:
        asked.append(threading.current_thread() is threading.main_thread())
        return True

    def tick(*, settings: PowerSaverSettings, by: str) -> None:
        ticked.append(threading.current_thread() is threading.main_thread())

    settings_service.set_power_saver(True)
    monkeypatch.setattr(power_saver, "tui_tick_due", due)
    monkeypatch.setattr(power_saver, "tick_power_saver", tick)

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app = fleet_app(pilot)
        seen: dict[str, object] = {"first": (list(asked), list(ticked))}
        app.refresh_data()
        await settle(app)
        seen["threaded"] = (list(asked), list(ticked))
        return seen

    seen = drive(go)
    assert seen["first"] == ([], []), "the first frame neither picks nor ticks"
    if sys.platform != "win32":
        assert seen["threaded"] == ([False], [False]), "picked in the read's thread, ticked in one"


def test_the_real_frame_paints_the_mark_with_no_section_open() -> None:
    """The file says on (the tray, the CLI): asq's own frame shows the mark, with App settings
    never opened."""
    settings_service.set_power_saver(True)

    async def go(pilot: Pilot[None]) -> tuple[bool, bool]:
        app = fleet_app(pilot)
        sections = bool(app.query(PowerSaverSection))
        return sections, bool(app.query_one(PowerSaverMark).display)

    sections, shown = drive(go)
    assert sections is False and shown is True


def test_the_paint_starts_the_tick_in_a_worker_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """A pause waits out its grace and a turn-off resumes agents: the tick a frame picks runs
    off the UI thread, in its own named worker, never in the sidebar's read."""
    ticks: list[tuple[bool, str]] = []

    def tick(*, settings: PowerSaverSettings, by: str) -> None:
        assert by == "asq"
        ticks.append((threading.current_thread() is threading.main_thread(), str(settings.enabled)))

    monkeypatch.setattr(power_saver, "tick_power_saver", tick)
    monkeypatch.setattr(
        ui_app, "_power_saver_frame", lambda *, enforce: (PowerSaverSettings(enabled=True), True)
    )

    async def go(pilot: Pilot[None]) -> None:
        await settle(fleet_app(pilot))

    drive(go)
    assert ticks and all(not on_main and on == "True" for on_main, on in ticks)


def test_one_tick_at_a_time_a_frame_while_one_runs_starts_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()
    ticks: list[int] = []

    def tick(*, settings: PowerSaverSettings, by: str) -> None:
        ticks.append(1)
        release.wait(10)

    monkeypatch.setattr(power_saver, "tick_power_saver", tick)

    async def go(pilot: Pilot[None]) -> str:
        app = fleet_app(pilot)
        await settle(app)
        settings = PowerSaverSettings(enabled=True)
        app._tick_power_saver(settings)
        worker = app._power_saver_worker
        assert worker is not None
        app._tick_power_saver(settings)  # the first still runs: none
        assert app._power_saver_worker is worker
        release.set()
        await worker.wait()
        return worker.name

    assert drive(go) == ui_app.POWER_SAVER_WORKER
    assert ticks == [1]
