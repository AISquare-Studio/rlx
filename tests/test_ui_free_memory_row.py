"""FS2: the app says in its sidebar that macOS holds gigabytes, and gives them back at a press.

fseventsd held 1.2 GB when rlx said so, once, on a board, in the early morning; nine hours later
it held 51 GB and nothing more had been said (``services.file_events``). The row under *⚙ Settings*
is there from 1 GB until the memory is back, whatever page is open. Every size here is a stand-in,
and so is every restart: the suite's fixture (``conftest.unread_file_events``) fails a test that
would show macOS's real dialog.
"""

from __future__ import annotations

import asyncio
import sys
import threading
from collections.abc import Awaitable, Callable
from typing import TypeVar

import pytest
from textual.pilot import Pilot

from aisquare.cli.ui import free_memory
from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.sidebar import (
    FREE_MEMORY_KEY,
    FreeMemoryRow,
    SettingsRow,
    StatusLine,
    free_memory_text,
)
from aisquare.cli.ui.views.doctor import names_a_command
from aisquare.core import file_events
from aisquare.services import file_events as file_events_service
from tests.test_ui_shell import Script, no_real_tmux, script, shown  # noqa: F401
from tests.ui_workers import settle_page, settle_until

T = TypeVar("T")
GB = 1024**3
MIB = 1024**2


class Mac:
    """What fseventsd holds, how often it was read, and macOS's answer to the restart."""

    def __init__(self) -> None:
        self.held: int | None = 3 * MIB
        self.reads = 0
        self.asked = 0
        self.answer: tuple[int, str] = (0, "")
        self.dialog = threading.Event()
        self.dialog.set()

    def read(self) -> int | None:
        self.reads += 1
        return self.held

    def ask(self) -> tuple[int, str]:
        self.asked += 1
        self.dialog.wait(30)
        if self.answer[0] == 0:
            self.held = 2 * MIB
        return self.answer


@pytest.fixture
def mac(monkeypatch: pytest.MonkeyPatch) -> Mac:
    found = Mac()
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(file_events, "footprint_bytes", found.read)
    monkeypatch.setattr(file_events_service, "_ask_macos", found.ask)
    from aisquare.core import spawn

    monkeypatch.setattr(spawn, "run_agents", lambda *a, **k: ())  # the person's own rlx
    return found


def _drive(
    fn: Callable[[Pilot[None], FleetApp], Awaitable[T]], *, size: tuple[int, int] = (140, 40)
) -> T:
    async def run() -> T:
        app = FleetApp(refresh_seconds=3600, doctor=lambda: [])
        async with app.run_test(size=size, notifications=True) as pilot:
            await settle_page(app)
            return await fn(pilot, app)

    return asyncio.run(run())


async def _tick(app: FleetApp) -> None:
    """The housekeeping tick, five minutes after the last look."""
    app._free_memory._look_at = 0.0
    app._housekeeping()
    await settle_page(app)


def _toasts(app: FleetApp) -> list[str]:
    return [str(note.message) for note in app._notifications]


@pytest.mark.usefixtures("no_real_tmux", "script")
def test_from_1_gb_the_row_is_there_with_the_size_as_it_is_now(mac: Mac) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> list[str | None]:
        row = app.query_one(FreeMemoryRow)
        seen: list[str | None] = []
        for held in (900 * MIB, GB * 5 // 4, 51 * GB, 3 * MIB):
            mac.held = held
            await _tick(app)
            seen.append(shown(row) if row.display else None)
        return seen

    assert _drive(go) == [None, "⚠ Free 1.2 GB of memory", "⚠ Free 51 GB of memory", None]


@pytest.mark.usefixtures("no_real_tmux", "script")
def test_a_toast_says_it_at_1_gb_and_at_each_doubling(mac: Mac) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> list[int]:
        counts = []
        for held in (GB, GB * 3 // 2, 2 * GB, 9 * GB, 10 * GB, 8 * GB - MIB, 3 * MIB, 2 * GB):
            mac.held = held
            await _tick(app)
            counts.append(sum("memory it does not need" in said for said in _toasts(app)))
        return counts

    assert _drive(go) == [1, 1, 2, 3, 3, 3, 3, 4]


@pytest.mark.usefixtures("no_real_tmux", "script")
@pytest.mark.parametrize("raises", [False, True])
def test_a_size_that_cannot_be_read_leaves_the_row_and_what_was_said(
    mac: Mac, monkeypatch: pytest.MonkeyPatch, raises: bool
) -> None:
    """``ps`` and ``top`` have 5 seconds each, which a Mac with its swap full can miss."""

    def unread() -> int | None:
        if raises:
            raise OSError("no more processes")
        return None

    async def go(pilot: Pilot[None], app: FleetApp) -> tuple[str | None, int, int]:
        mac.held = 12 * GB
        await _tick(app)
        with monkeypatch.context() as short:
            short.setattr(file_events, "footprint_bytes", unread)
            await _tick(app)
        row = app.query_one(FreeMemoryRow)
        there = shown(row) if row.display else None
        await _tick(app)
        said = sum("memory it does not need" in each for each in _toasts(app))
        app.query_one(FreeMemoryRow).activate()
        await settle_until(app, lambda: not row.display, timeout=5)
        return there, said, mac.asked

    assert _drive(go) == ("⚠ Free 12 GB of memory", 1, 1)


@pytest.mark.usefixtures("no_real_tmux", "script")
def test_a_size_that_wavers_around_1_gb_is_one_toast(mac: Mac) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> list[int]:
        counts = []
        for held in (GB, 900 * MIB, GB, 500 * MIB, GB, 2 * GB, 900 * MIB, GB):
            mac.held = held
            await _tick(app)
            counts.append(sum("memory it does not need" in said for said in _toasts(app)))
        return counts

    assert _drive(go) == [1, 1, 1, 1, 2, 3, 3, 4]


@pytest.mark.usefixtures("no_real_tmux", "script")
def test_the_row_pressed_while_the_doctors_dialog_is_up_asks_nothing_more(mac: Mac) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> tuple[int, str, list[str]]:
        mac.held = 12 * GB
        await _tick(app)
        mac.dialog.clear()
        doctors = threading.Thread(target=file_events_service.free)
        doctors.start()
        await settle_until(app, lambda: mac.asked == 1, timeout=5)
        row = app.query_one(FreeMemoryRow)
        row.activate()
        await settle_page(app)
        seen = mac.asked, shown(row), _toasts(app)
        mac.dialog.set()
        doctors.join(20)
        return seen

    asked, row, toasts = _drive(go)
    assert (asked, row) == (1, "⚠ Free 12 GB of memory")
    assert toasts[-1] == (
        "The memory was not freed: macOS is asking already, in the dialog that is up"
    )


@pytest.mark.usefixtures("no_real_tmux", "script")
@pytest.mark.parametrize("size", [(80, 24), (140, 40)])
def test_it_sits_under_settings_whole_in_the_sidebar(mac: Mac, size: tuple[int, int]) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> tuple[int, int, int, int]:
        mac.held = 51 * GB + GB // 3
        await _tick(app)
        await pilot.pause()
        row = app.query_one(FreeMemoryRow)
        settings, line = app.query_one(SettingsRow), app.query_one(StatusLine)
        width = free_memory_text(mac.held).cell_len
        return (
            row.region.y - settings.region.y,
            line.region.y - row.region.y,
            row.content_region.width - width,
            row.region.height,
        )

    below, above, spare, height = _drive(go, size=size)
    assert (below, above, height) == (1, 1, 1) and spare >= 0


@pytest.mark.usefixtures("no_real_tmux", "script")
def test_enter_on_the_row_asks_macos_once_and_the_row_goes(mac: Mac) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> tuple[str, int, int, bool, list[str]]:
        mac.held = 12 * GB
        await _tick(app)
        app.sidebar.focus()
        for _ in range(40):
            await pilot.press("down")
            if app.sidebar.selected_key == FREE_MEMORY_KEY:
                break
        assert app.sidebar.selected_key == FREE_MEMORY_KEY, "the arrows reach it"
        assert mac.asked == 0, "passing over it asks for nothing"
        mac.dialog.clear()
        row = app.query_one(FreeMemoryRow)
        await pilot.press("enter")
        await settle_until(app, lambda: mac.asked == 1, timeout=5, group="none")
        waiting = shown(row)
        await pilot.press("enter")
        row.activate()
        await pilot.pause()
        twice = mac.asked
        mac.dialog.set()
        await settle_until(app, lambda: not row.display, timeout=5)
        return waiting, twice, mac.asked, row.display, _toasts(app)

    waiting, twice, asked, there, toasts = _drive(go)
    assert waiting == "… waiting for macOS"
    assert (twice, asked, there) == (1, 1, False)
    assert toasts[-1] == "macOS gave back 12 GB of memory"


@pytest.mark.usefixtures("no_real_tmux", "script")
def test_a_dialog_closed_leaves_the_row_and_says_why(mac: Mac) -> None:
    mac.answer = (1, "execution error: User canceled. (-128)")

    async def go(pilot: Pilot[None], app: FleetApp) -> tuple[str, list[str], int]:
        mac.held = 2 * GB
        await _tick(app)
        await pilot.click(FreeMemoryRow)
        await settle_until(app, lambda: mac.asked == 1, timeout=5)
        await settle_page(app)
        row = app.query_one(FreeMemoryRow)
        said = shown(row)
        await pilot.click(FreeMemoryRow)  # and it can be pressed again
        await settle_until(app, lambda: mac.asked == 2, timeout=5)
        await settle_page(app)
        return said, _toasts(app), mac.asked

    said, toasts, asked = _drive(go)
    assert said == "⚠ Free 2 GB of memory" and asked == 2
    assert "The memory was not freed: macOS's dialog was closed, so nothing changed" in toasts, (
        toasts
    )


@pytest.mark.usefixtures("no_real_tmux", "script")
def test_quitting_with_the_dialog_up_closes_it_and_an_update_does_not_wait_for_it(
    mac: Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[int] = []

    def close() -> None:
        closed.append(1)
        mac.dialog.set()

    monkeypatch.setattr(file_events_service, "stop_asking", close)

    async def go(pilot: Pilot[None], app: FleetApp) -> list[str]:
        mac.held = 2 * GB
        await _tick(app)
        mac.dialog.clear()
        app.query_one(FreeMemoryRow).activate()
        await settle_until(app, lambda: mac.asked == 1, timeout=5, group="none")
        return app._holding_the_quit()

    assert _drive(go) == [] and closed == [1]


@pytest.mark.usefixtures("no_real_tmux", "script")
def test_an_app_that_starts_may_ask_though_one_quit_before_it(mac: Mac) -> None:
    file_events_service.stop_asking()  # the app this process ran before

    async def go(pilot: Pilot[None], app: FleetApp) -> bool:
        return file_events_service._closing

    assert _drive(go) is False


@pytest.mark.usefixtures("no_real_tmux", "script")
def test_one_freed_elsewhere_meanwhile_is_not_restarted_again(mac: Mac) -> None:
    """Two windows on one home: the other freed it since this one last looked."""

    async def go(pilot: Pilot[None], app: FleetApp) -> tuple[bool, list[str]]:
        mac.held = 8 * GB
        await _tick(app)
        mac.held = 3 * MIB
        row = app.query_one(FreeMemoryRow)
        row.activate()
        await settle_until(app, lambda: not row.display, timeout=5)
        return row.display, _toasts(app)

    there, toasts = _drive(go)
    assert mac.asked == 0 and there is False
    assert toasts[-1] == "macOS's file-event service holds 3 MB now"


@pytest.mark.usefixtures("no_real_tmux", "script")
def test_it_looks_every_five_minutes_and_only_on_macos(
    mac: Mac, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def go(pilot: Pilot[None], app: FleetApp) -> list[int]:
        reads = []
        for _ in range(3):  # three ticks at once: one look
            app._housekeeping()
            await settle_page(app)
            reads.append(mac.reads)
        monkeypatch.setattr(sys, "platform", "linux")
        await _tick(app)
        reads.append(mac.reads)
        return reads

    first, *rest = _drive(go)
    assert first == 1 and rest == [1, 1, 1]
    assert free_memory.LOOK_EVERY_SECONDS == 300.0


def test_what_the_app_says_of_it_names_no_command() -> None:
    from aisquare.cli.ui.sidebar import free_memory_tooltip

    for said in (free_memory_tooltip(2 * GB), free_memory.appeared_said(2 * GB)):
        assert not names_a_command(said) and "sudo" not in said and "2 GB" in said


def test_a_press_in_an_agents_session_asks_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The administrator dialog is the person's to ask for, never an agent's."""
    from aisquare.core import spawn

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(file_events, "footprint_bytes", lambda: 5 * GB)
    monkeypatch.setattr(spawn, "run_agents", lambda *a, **k: ("claude-code",))
    ok, said = file_events_service.free_if_heavy()
    assert not ok and "agent's session" in said
