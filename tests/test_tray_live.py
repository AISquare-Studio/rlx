"""The tray follows App settings at once (#93, the owner's sandbox feedback A and B).

A change to ``[tray]`` (its icon, its colour) redraws the running tray in place, with no
restart of the service or the app: the tray's process reads ``[tray]`` again
(``services.tray.Tray.follow``) when the kernel says ``config.toml`` changed
(``services.tray_watch``), as its menu opens, and on its timer.

No real tray: no status item, no menu bar, no session bus. A stand-in button (macOS) and a
stand-in bus (Linux) record each redraw; the kernel's watch is real, on the config file in the
test's own home (kqueue on macOS, inotify on Linux).
"""

from __future__ import annotations

import errno
import os
import select
import socket
import struct
import sys
import threading
from collections import deque
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from jeepney import HeaderFields, Message, MessageType
from pydantic import ValidationError

from aisquare.cli.ui.views.settings_tray import (
    COLOUR_OPTIONS,
    ICON_OPTIONS,
    MATCH_MENU_BAR,
    colour_options,
)
from aisquare.core import glyph, paths
from aisquare.core.config import TraySettings, load_config, save_config
from aisquare.services import tray_linux, tray_watch
from aisquare.services.tray import Look, Tray, look_of, tray_table
from tests.test_tray import Recorder, _call, _status

WAIT = 10.0
"""The longest a test waits for the kernel's news: a bound, never a sleep."""
WATCHED = sys.platform == "darwin" or sys.platform.startswith("linux")


def _save(**tray: Any) -> None:
    """``[tray]`` saved as App settings saves it: ``core.config.save_config``, a whole-file
    replace."""
    config = load_config()
    config.tray = TraySettings(**tray)
    save_config(config)


def _following() -> Tray:
    return Tray(platform="linux", config=paths.config_path())


# --- what the tray reads of the file -------------------------------------------------------------


@pytest.mark.parametrize(
    ("table", "look"),
    [
        ({}, Look("backslash", "default")),
        ({"icon": "mark"}, Look("mark", "default")),
        ({"colour": "white"}, Look("backslash", "white")),
        ({"icon": "mark", "colour": "auto"}, Look("mark", "auto")),
        ({"icon": "template"}, Look("backslash", "auto")),
        ({"icon": "sparkles", "colour": 7}, Look("backslash", "default")),
    ],
)
def test_the_tray_reads_its_look_as_the_config_does(table: dict[str, Any], look: Look) -> None:
    """The tray reads ``[tray]`` with ``tomllib``, not the config's models: it reads what they
    read, a release candidate's ``template`` included, and a value they refuse as the default."""
    assert look_of(table.get("icon"), table.get("colour")) == look
    try:
        settings = TraySettings.model_validate(table)
    except ValidationError:
        return  # the service then starts the tray with the defaults, which this reads
    assert (settings.icon, settings.colour) == (look.icon, look.colour)


def test_a_release_candidates_template_loads_and_saves_as_the_backslash_in_auto() -> None:
    config_path = paths.config_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text('config_version = 3\n\n[tray]\nicon = "template"\n', encoding="utf-8")
    loaded = load_config()
    assert (loaded.tray.icon, loaded.tray.colour) == ("backslash", "auto")
    save_config(loaded)
    written = config_path.read_text(encoding="utf-8")
    assert 'colour = "auto"' in written and "template" not in written


def test_the_tray_table_is_read_or_said_unreadable(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    assert tray_table(config) == {}, "no file: the defaults"
    config.write_text("[fleet]\nmax_agents = 3\n", encoding="utf-8")
    assert tray_table(config) == {}, "no [tray]: the defaults"
    config.write_text("tray = 3\n", encoding="utf-8")
    assert tray_table(config) == {}
    config.write_text('[tray]\nicon = "mark', encoding="utf-8")
    assert tray_table(config) is None, "half an edit: unreadable, so the tray keeps its look"
    config.write_bytes(b"\xef\xbb\xbf" + b'[tray]\nicon = "mark"\n')
    assert tray_table(config) == {"icon": "mark"}, "a UTF-8 mark, as core.config reads it"
    config.write_bytes('[tray]\ncolour = "black"\n'.encode("utf-16"))
    assert tray_table(config) == {"colour": "black"}, "UTF-16 with its mark"


def test_follow_reads_the_file_again_and_says_when_the_look_changed() -> None:
    shown = _following()
    assert shown.follow_config() is False, "no file: the defaults it shows"
    _save(icon="mark")
    assert shown.follow_config() is True and shown.look == Look("mark", "default")
    assert shown.follow_config() is False, "unchanged: nothing to redraw"
    _save(icon="mark", terminal="kitty")
    assert shown.follow_config() is False and shown.terminal == "kitty", "Open rlx's next click"
    _save(icon="mark", colour="white", terminal="kitty")
    assert shown.follow_config() is True and shown.look == Look("mark", "white")
    paths.config_path().write_text('[tray]\nicon = "backslash', encoding="utf-8")
    assert shown.follow_config() is False, "a hand edit half done changes nothing"
    assert (shown.look, shown.terminal) == (Look("mark", "white"), "kitty")
    paths.config_path().unlink()
    assert shown.follow_config() is True and shown.look == Look() and shown.terminal == ""
    assert Tray(platform="linux").follow_config() is False, "no config named: as it was passed"


# --- the kernel's watch ------------------------------------------------------------------------


def _ready(watch: tray_watch.Watch, wait: float = WAIT) -> bool:
    return bool(select.select([watch], [], [], wait)[0])


@pytest.fixture
def watched() -> Iterator[tray_watch.Watch]:
    if not WATCHED:
        pytest.skip("kqueue and inotify are macOS's and Linux's")
    config = paths.config_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    save_config(load_config())
    found = tray_watch.config_watch(config)
    assert found is not None
    yield found
    found.close()


def test_the_watch_says_each_save_and_nothing_else(watched: tray_watch.Watch) -> None:
    config = paths.config_path()
    assert not watched.saw_a_change(), "nothing yet"
    neighbour = config.parent / "rlx.db-wal"
    steps: list[tuple[str, Callable[[], object], bool]] = [
        ("App settings' save, which replaces the file", lambda: _save(icon="mark"), True),
        ("a second replace: the new file is watched", lambda: _save(colour="white"), True),
        ("a write in place", lambda: config.write_text("[tray]\n", encoding="utf-8"), True),
        ("its removal", config.unlink, True),
        # Its folder is watched while it is away: a neighbour is not news (#93 round 2).
        (
            "a neighbour while it is away",
            lambda: neighbour.write_text("x", encoding="utf-8"),
            False,
        ),
        ("its return", lambda: _save(colour="black"), True),
        ("a save after its return", lambda: _save(colour="auto"), True),
    ]
    for said, step, news in steps:
        step()
        if news:
            assert _ready(watched) and watched.saw_a_change(), said
        assert not (_ready(watched, 0) and watched.saw_a_change()), f"{said}: said once"
    neighbour.write_text("a neighbour", encoding="utf-8")
    assert not _ready(watched, 0), "with the file there, another file in the folder wakes nothing"


def test_no_watch_where_there_is_none(tmp_path: Path) -> None:
    assert tray_watch.config_watch(tmp_path / "config.toml", platform="win32") is None
    assert tray_watch.config_watch(tmp_path / "gone" / "config.toml") is None, "no folder to watch"


def _event(wd: int, mask: int, name: bytes = b"") -> bytes:
    padded = name + b"\0" * (-len(name) % 16 if name else 0)
    return struct.pack("iIII", wd, mask, 0, len(padded)) + padded


def test_inotify_records_are_read_for_the_watch_and_the_files_name() -> None:
    """Linux's records, read on any OS: the file's own watch (1) counts any of its events, and
    a watch it has since replaced (2) saying goodbye does not; the folder's (3), while the file
    is away, counts the file's name or the folder gone, never a neighbour such as rlx.db's."""
    name, watch = b"config.toml", tray_watch
    assert watch.news_for(_event(1, watch.IN_CLOSE_WRITE), 1), "a save in place"
    assert watch.news_for(_event(1, watch.IN_ATTRIB), 1), "a save that replaced it"
    assert not watch.news_for(_event(2, watch.IN_IGNORED), 1), "a replaced watch's goodbye"
    neighbour = _event(3, watch.IN_CREATE, b"rlx.db-wal")
    assert not watch.news_for(neighbour, 3, name)
    assert watch.news_for(neighbour + _event(3, watch.IN_MOVED_TO, name), 3, name)
    assert watch.news_for(_event(3, watch.IN_DELETE_SELF), 3, name), "the folder gone"
    assert watch.news_for(_event(-1, watch.IN_Q_OVERFLOW), 1), "news lost"
    assert not watch.news_for(b"", 1)
    assert not watch.news_for(neighbour[:10], 3, name), "a cut record is not read past"


# --- macOS: the status item's button, redrawn in place -------------------------------------------


class Button:
    """A stand-in for the status item's button: the images and tooltips it was given, in
    order."""

    def __init__(self) -> None:
        self.images: list[Any] = []
        self.tooltips: list[str] = []

    def setImage_(self, image: Any) -> None:  # AppKit's name
        self.images.append(image)

    def setToolTip_(self, text: str) -> None:  # AppKit's name
        self.tooltips.append(text)


def test_the_macos_button_is_redrawn_in_place_as_the_look_changes() -> None:
    pytest.importorskip("objc")
    from AppKit import NSMenu

    from aisquare.services import tray_macos

    shown = Recorder(_status())
    shown.platform, shown.config, shown.service_pid = "darwin", paths.config_path(), os.getppid()
    button = Button()
    delegate = tray_macos.delegate_for(shown, button)
    assert tray_macos.follow_config(shown, button) is False and button.images == []
    _save(colour="auto")
    assert tray_macos.follow_config(shown, button) is True
    assert button.images[-1].isTemplate(), "Match the menu bar: a template macOS paints"
    _save(icon="mark", colour="auto")
    delegate.menuNeedsUpdate_(NSMenu.new())  # the menu opening reads it too
    assert tuple(button.images[-1].size()) == (23.0, 18.0)
    _save(icon="mark", colour="white")
    delegate.check_(None)  # and the parent check, every 30 s, should a watch be missing
    assert not button.images[-1].isTemplate()
    assert len(button.images) == 3
    delegate.check_(None)
    assert len(button.images) == 3, "unchanged: not redrawn"
    # The tooltip follows the service's status at each look (PK1: a batch of agents brought
    # back is said there); with none to say, it is the product's name.
    assert button.tooltips and set(button.tooltips) == {"rlx"}


def test_the_macos_watch_thread_hands_each_change_on(watched: tray_watch.Watch) -> None:
    """The thread beside AppKit's run loop: it waits on the kernel, and hands each change on
    (to the main thread, ``AppHelper.callAfter``); a closed watch ends it."""
    pytest.importorskip("objc")
    from aisquare.services import tray_macos

    told = threading.Event()

    def then() -> None:
        told.set()
        watched.close()  # the next wait finds it closed: the thread ends

    thread = threading.Thread(target=tray_macos.watching, args=(watched, then), daemon=True)
    thread.start()
    _save(colour="white")
    assert told.wait(WAIT), "the change was handed on"
    thread.join(WAIT)
    assert not thread.is_alive()


# --- Linux: the StatusNotifierItem says NewIcon ------------------------------------------------


class Bus:
    """A stand-in for jeepney's connection: messages to receive, what was sent, and ``then``,
    which runs once, the first time the connection has nothing left to read (a change made
    while the tray runs, after it read the file at its start)."""

    def __init__(self, *inbox: Message, then: Callable[[], object] | None = None) -> None:
        self.sock, self._peer = socket.socketpair()
        self.inbox = deque(inbox)
        self.sent: list[Message] = []
        self._then = then

    def __enter__(self) -> Bus:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def send_and_get_reply(self, _message: Message, *, timeout: float | None = None) -> Any:
        """The host is there, takes the name and the item: every call's answer is yes."""
        return SimpleNamespace(
            body=(True,), header=SimpleNamespace(message_type=MessageType.method_return)
        )

    def receive(self, *, timeout: float | None = None) -> Message:
        if self.inbox:
            return self.inbox.popleft()
        then, self._then = self._then, None
        if then is not None:
            then()
        raise TimeoutError

    def send(self, message: Message) -> None:
        message.serialise(serial=7)  # the body is what its signature says, or this raises
        self.sent.append(message)

    def new_icons(self) -> int:
        return sum(
            1
            for m in self.sent
            if m.header.message_type is MessageType.signal
            and m.header.fields.get(HeaderFields.member) == "NewIcon"
        )

    def replies(self) -> int:
        return sum(1 for m in self.sent if m.header.message_type is MessageType.method_return)

    def close(self) -> None:
        self.sock.close()
        self._peer.close()


class Poke:
    """A stand-in watch: readable once poked; how often the loop asked it for its news. A
    socket, not a pipe: Windows' select takes sockets alone (WinError 10038), and the loop's
    tests run there too."""

    def __init__(self) -> None:
        self._read, self._write = socket.socketpair()
        self.closed = False
        self.asked = 0

    def fileno(self) -> int:
        return self._read.fileno()

    def poke(self) -> None:
        self._write.send(b"!")

    def saw_a_change(self) -> bool:
        self.asked += 1
        self._read.recv(64)
        return True

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self._read.close()
            self._write.close()


def _icon_pixmap(item: tray_linux.Item) -> Any:
    return item.item_properties()["IconPixmap"][1]


def _run_linux(
    monkeypatch: pytest.MonkeyPatch, bus: Bus, watch: Any, *, turns: int
) -> tray_linux.Item:
    """``LinuxTray.run`` on ``bus``, for ``turns`` turns of its loop, none of them waiting, with
    ``watch`` as the kernel's: the item it drew."""
    items: list[tray_linux.Item] = []

    class Kept(tray_linux.Item):
        def __init__(self, shown: Tray) -> None:
            super().__init__(shown)
            items.append(self)

    left = iter(range(turns))
    monkeypatch.setattr(tray_linux, "_die_with_the_service", lambda _tray: os.getppid())
    monkeypatch.setattr(tray_linux, "open_dbus_connection", lambda _bus: bus)
    monkeypatch.setattr(tray_watch, "config_watch", lambda _path, platform="": watch)
    monkeypatch.setattr(tray_linux, "Item", Kept)
    shown = Recorder(_status())
    shown.config = paths.config_path()
    alive = tray_linux.LinuxTray(alive=lambda: next(left, None) is not None, wait=0)
    assert alive.run(shown) == 0
    (item,) = items
    return item


def test_on_linux_the_bus_loop_redraws_as_the_watch_says_and_answers_the_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two turns: the first answers the host and hears the watch, the second redraws. Its
    timer cannot have done it: the second turn's wait is its last."""
    poke = Poke()

    def change() -> None:
        _save(icon="mark", colour="white")
        poke.poke()

    get_all = _call(
        tray_linux.ITEM_PATH, tray_linux.PROPERTIES, "GetAll", "s", (tray_linux.ITEM_INTERFACE,)
    )
    bus = Bus(get_all, then=change)
    item = _run_linux(monkeypatch, bus, poke, turns=2)
    assert bus.replies() == 1, "the host's call answered"
    assert poke.asked == 1, "the loop waited on the watch, and heard it"
    assert bus.new_icons() == 1
    assert _icon_pixmap(item) == tray_linux.pixmaps(Look("mark", "white"))
    assert poke.closed, "the watch is closed as the loop ends"


def test_on_linux_the_loops_wait_reads_the_file_should_the_watch_be_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = Bus(then=lambda: _save(colour="black"))
    item = _run_linux(monkeypatch, bus, None, turns=2)
    assert bus.new_icons() == 1, "redrawn on the turn after the wait's end"
    assert _icon_pixmap(item) == tray_linux.pixmaps(Look("backslash", "black"))


def test_on_linux_a_watch_that_fails_is_dropped_for_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A watch whose folder went says so by raising: the loop drops it, reads the file, and
    carries on with its wait, never the end of the tray."""

    class Gone(Poke):
        def saw_a_change(self) -> bool:
            super().saw_a_change()
            raise OSError(errno.ENOENT, "the folder is gone")

    gone = Gone()

    def change() -> None:
        _save(icon="mark")
        gone.poke()

    bus = Bus(then=change)
    _run_linux(monkeypatch, bus, gone, turns=3)
    assert bus.new_icons() == 1 and gone.closed


def test_on_linux_the_file_is_read_as_the_item_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    """A change between the service's read and the item's start is drawn on the first turn."""
    _save(icon="mark")
    bus = Bus()
    item = _run_linux(monkeypatch, bus, None, turns=1)
    assert bus.new_icons() == 1
    assert _icon_pixmap(item) == tray_linux.pixmaps(Look("mark"))


def test_on_linux_the_menu_opening_reads_the_file_too() -> None:
    shown = Recorder(_status())
    shown.config = paths.config_path()
    item = tray_linux.Item(shown)
    _save(icon="mark")
    out = item.handle(
        _call(tray_linux.MENU_PATH, tray_linux.MENU_INTERFACE, "AboutToShow", "i", (0,))
    )
    members = [m.header.fields.get(HeaderFields.member) for m in out]
    assert "NewIcon" in members
    assert item.follow_config() == [], "said once"


def test_on_linux_each_pixmap_is_square_and_auto_is_the_blue() -> None:
    """A StatusNotifierItem has no template: ``auto`` is the default's blue there."""
    for look in (Look("mark", "auto"), Look("backslash", "white")):
        sizes = [(w, h) for w, h, _ in tray_linux.pixmaps(look)]
        assert sizes == [(s, s) for s in tray_linux.ICON_SIZES]
    assert tray_linux.pixmaps(Look("mark", "auto")) == tray_linux.pixmaps(Look("mark"))
    _width, _height, argb = tray_linux.pixmaps(Look("backslash", "white"))[1]
    pixels = [argb[i : i + 4] for i in range(0, len(argb), 4)]
    assert {p[1:] for p in pixels if p[0]} == {b"\xff\xff\xff"}, "white where there is ink"


# --- App settings ▸ User preferences ▸ Tray ------------------------------------------------------


def test_the_colour_choices_are_said_in_rlxs_words_per_os() -> None:
    """B: Default (today's look), White and Black everywhere; Match the menu bar on macOS. On
    Linux a file's ``auto`` (written on a Mac) is kept, and said to be the Mac's."""
    assert colour_options("default", "darwin") == [*COLOUR_OPTIONS, (MATCH_MENU_BAR, "auto")]
    assert colour_options("default", "linux") == list(COLOUR_OPTIONS)
    assert colour_options("auto", "linux")[-1] == (f"{MATCH_MENU_BAR} (Mac)", "auto")
    assert [value for _, value in COLOUR_OPTIONS] == ["default", "white", "black"]
    assert COLOUR_OPTIONS[0][0] == "Default (rlx blue)"
    labels = [label for label, _ in [*ICON_OPTIONS, *colour_options("auto", "darwin")]]
    for jargon in ("auto", "template", "colour ="):
        assert not any(jargon in label.lower() for label in labels), (jargon, labels)
    assert all(len(label) <= 24 for label in labels), "the select fits the tab at 80x24"
    assert glyph.COLOURS == ("default", "white", "black", "auto"), "each offered somewhere"


# --- each OS's half, wired: the watch on the config the service named ---------------------------


def test_each_os_half_watches_the_config_it_was_handed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real watch, on the config the service named, made as the item starts and closed as
    its loop ends (``LinuxTray.run``, against a stand-in bus)."""
    if not WATCHED:
        pytest.skip("kqueue and inotify are macOS's and Linux's")
    save_config(load_config())
    made: list[tuple[Path, Any]] = []
    real = tray_watch.config_watch

    def recorded(path: Path, platform: str = sys.platform) -> Any:
        made.append((path, real(path, platform)))
        return made[-1][1]

    bus = Bus()
    left = iter(range(1))
    monkeypatch.setattr(tray_linux, "_die_with_the_service", lambda _tray: os.getppid())
    monkeypatch.setattr(tray_linux, "open_dbus_connection", lambda _bus: bus)
    monkeypatch.setattr(tray_watch, "config_watch", recorded)
    shown = Tray(platform="linux", config=paths.config_path(), service_pid=os.getppid())
    tray_linux.LinuxTray(alive=lambda: next(left, None) is not None, wait=0).run(shown)
    ((path, watch),) = made
    assert path == paths.config_path() and watch is not None
    with pytest.raises((OSError, ValueError)):
        select.select([watch], [], [], 0)  # closed with the loop


def test_the_macos_status_item_watches_the_config_it_was_handed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``MacTray.run``, with a stand-in status bar, app, timer and event loop (no status item is
    made): the file read once before the button is drawn, and a thread on the kernel's watch
    whose news goes to the main thread's redraw of that button."""
    pytest.importorskip("objc")
    from aisquare.services import tray_macos

    _save(colour="auto")
    button = Button()
    item = SimpleNamespace(button=lambda: button, setMenu_=lambda _menu: None)
    bar = SimpleNamespace(statusItemWithLength_=lambda _length: item)
    app = SimpleNamespace(setActivationPolicy_=lambda _policy: None)
    later: list[tuple[Any, ...]] = []
    threads: list[dict[str, Any]] = []

    class Thread:
        def __init__(self, **kwargs: Any) -> None:
            threads.append(kwargs)

        def start(self) -> None:
            threads[-1]["started"] = True

    monkeypatch.setattr(tray_macos, "NSStatusBar", SimpleNamespace(systemStatusBar=lambda: bar))
    monkeypatch.setattr(tray_macos, "NSApplication", SimpleNamespace(sharedApplication=lambda: app))
    monkeypatch.setattr(
        tray_macos,
        "NSTimer",
        SimpleNamespace(
            scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_=lambda *a: None
        ),
    )
    monkeypatch.setattr(
        tray_macos,
        "AppHelper",
        SimpleNamespace(runEventLoop=lambda: None, callAfter=lambda *a: later.append(a)),
    )
    monkeypatch.setattr(tray_macos, "threading", SimpleNamespace(Thread=Thread))
    shown = Tray(platform="darwin", config=paths.config_path(), service_pid=os.getppid())
    assert tray_macos.MacTray().run(shown) == 0
    assert button.images and button.images[0].isTemplate(), "read, then drawn: Match the menu bar"
    (thread,) = threads
    assert thread["target"] is tray_macos.watching and thread["started"] and thread["daemon"]
    watch, redraw = thread["args"]
    try:
        assert watch is not None
        redraw()
        assert later == [(tray_macos.follow_config, shown, button)], (
            "the redraw is the main thread's"
        )
    finally:
        watch.close()
