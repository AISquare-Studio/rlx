"""PS1: power saver in App settings ▸ User preferences, the reusable ``Slider``, and the sidebar's
mark while it is on.

The switch shows the two limits only while power saver is on; each limit is a ``Slider``
(``cli.ui.widgets.slider``: ←/→ a step, Home/End the ends, a click on its track), saved once it
rests, re-read when the form is. The slider knows nothing of power saver: SU1's settings kit
adopts it.
"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable

import pytest
from rich.text import Text
from textual.app import App, ComposeResult
from textual.pilot import Pilot
from textual.widgets import Label, Static, Switch, TabbedContent

from aisquare.cli.ui import app as ui_app
from aisquare.cli.ui.power_saver_mark import PowerSaverMark
from aisquare.cli.ui.sidebar import AppSettingsSelected
from aisquare.cli.ui.views import settings_power_saver as section_view
from aisquare.cli.ui.views.app_settings import PREFERENCES_TAB
from aisquare.cli.ui.views.settings_power_saver import PowerSaverSection
from aisquare.cli.ui.widgets.slider import Slider
from aisquare.core import paths
from aisquare.core.config import PowerSaverSettings, load_config
from aisquare.core.orchestrator import FLEET_AGENT_ENV_VAR
from aisquare.services import power_saver
from aisquare.services import settings as settings_service
from tests.test_ui_shell import drive, fleet_app, settle
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script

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
    whose words say what it does."""

    async def go(pilot: Pilot[None]) -> tuple[str | None, list[str], str]:
        app, section = await _section(pilot)
        prefs = app.query_one("#user-preferences")
        first = next(iter(prefs.query("*").results()), None)
        shown = [child.id or type(child).__name__ for child in section.children if child.display]
        label = section.query_one(".preference-label", Label).render()
        return (
            None if first is None else first.id,
            shown,
            label.plain if isinstance(label, Text) else str(label),
        )

    first, shown, label = drive(go, size=(120, 40))
    assert first == "settings-power-saver"
    assert shown == ["power-saver-title", "Horizontal"], "off: the title and the switch's row"
    assert label == "Limit rlx's CPU and memory"


def test_each_slider_steps_by_key_saves_once_it_rests_and_reads_again_with_the_form() -> None:
    settings_service.set_power_saver(True)

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app, section = await _section(pilot)
        cpu = section.query_one(f"#{section_view.CPU}", Slider)
        memory = section.query_one(f"#{section_view.MEMORY}", Slider)
        seen: dict[str, object] = {"shown": (cpu.value, memory.value)}
        cpu.focus()
        await pilot.press("right", "right")
        seen["before rest"] = _cpu()
        seen["cpu saved"] = await _saved(pilot, _cpu, 35)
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


def test_the_paint_starts_the_tick_in_a_worker_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """A pause waits out its grace and a turn-off resumes agents: the tick a frame picks runs
    off the UI thread, in its own named worker, never in the sidebar's read."""
    ticks: list[tuple[bool, str]] = []

    def tick(*, settings: PowerSaverSettings) -> None:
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

    def tick(*, settings: PowerSaverSettings) -> None:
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
