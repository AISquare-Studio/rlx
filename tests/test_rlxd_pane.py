"""A PTY of rlxd's in the TUI (#89, handoff 1.9): live, typed into, sized and copied from, as a
tmux pane is (``services.rlxd_control`` behind ``cli.ui.terminal.TerminalPane``).

Against the real rlxd (``rlxd_interop``): tests/test_daemon_registry.py imports these, so
rlxd.yml's interop step runs them on every OS. Those that need a Unix terminal or a signal say
so. What a pane sends is held to what a tmux pane sends, byte for byte, by
:func:`test_every_key_paste_and_mouse_gesture_reaches_the_program_as_on_tmux`.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import signal
import statistics
import string
import subprocess
import sys
import tempfile
import time
import warnings
from collections.abc import Callable, Iterator, Sequence
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from textual import events
from textual.app import ComposeResult
from textual.pilot import Pilot
from textual.widgets import ContentSwitcher

from aisquare.cli.ui import terminal as terminal_module
from aisquare.cli.ui.terminal import SelectionHost, TerminalPane
from aisquare.cli.ui.views.agent import AgentView
from aisquare.core.config import load_config, save_config
from aisquare.core.keys import Translation
from aisquare.core.tmux import BUNDLED_CONF, Capture, TmuxError, TmuxServer
from aisquare.models import FleetAgent, FleetAgentStatus
from aisquare.services import rlxd_control, rlxd_host, rlxd_pipe, upgrade_daemons
from tests.pane_harness import drag, mouse_event, press, release
from tests.real_rlxd import Rlxd, rlxd  # noqa: F401 - the fixture, by name
from tests.test_fleet_on_real_rlxd import _asked_here, _until
from tests.test_terminal_pane import Host, run, screen_text, wait_until

SOCKET = "rlxd/pty"
ON_CI = bool(os.environ.get("CI"))
LIMIT = 15.0
"""Seconds one thing may take on a loaded CI machine."""

unix_only = pytest.mark.skipif(sys.platform == "win32", reason="a Unix terminal or signal")

#: Says each line it is told, after a first one that says it runs.
ECHO = (
    "import sys\nprint('ready', flush=True)\n"
    "for line in sys.stdin:\n    print('got:' + line.strip(), flush=True)\n"
)


class PaneCost(UserWarning):
    """A measurement, shown in CI's summary whether or not its test passes."""


class Ptys:
    """This home's rlxd, and the PTYs the tests put in panes."""

    def __init__(self, daemon: Rlxd) -> None:
        self.daemon = daemon
        self.host = rlxd_host.RlxdHost(SOCKET)

    def python(self, program: str, *, width: int = 120, height: int = 40) -> str:
        return self.run([sys.executable, "-c", program], width=width, height=height)

    def run(self, command: Sequence[str], *, width: int = 120, height: int = 40) -> str:
        return self.host.spawn_window(
            rlxd_host.SESSION,
            name="coder-1",
            cwd=Path(tempfile.gettempdir()),
            command=list(command),
            width=width,
            height=height,
        ).pane_id

    def text(self, pty_id: str) -> str:
        return "\n".join(self.host.screen_text(pty_id))

    def size(self, pty_id: str) -> tuple[int, int, str | None]:
        """Its size, and who owns that."""
        listed = self.host._info(pty_id)
        assert listed is not None
        return listed["cols"], listed["rows"], listed.get("size_owner")

    def ended(self, pty_id: str) -> bool:
        facts = self.host.pane_facts(pty_id)
        return facts is not None and facts.dead

    def resize(self, pty_id: str, cols: int, rows: int) -> None:
        """rlx.app's *Fit*: a plain resize, from another connection."""
        self.host.resize(pty_id, cols, rows)

    def claimed(self, pty_id: str, name: str, cols: int, rows: int) -> rlxd_pipe.RlxdPipe:
        """Another client, ``name``, that took the size as its person typed: until it is let
        go."""
        pipe = rlxd_pipe.RlxdPipe((str(self.daemon.binary),), client=name)
        params = {"pty_id": pty_id, "cols": cols, "rows": rows}
        _until("it is let in", lambda: pipe.ready)
        reply = pipe.ask_rlxd("pty.claim_size", params, LIMIT)
        assert reply is not None and reply["ok"], reply
        return pipe


def _pane_clipboard(value: str) -> None:
    config = load_config()
    config.fleet.pane_clipboard = value  # type: ignore[assignment]
    save_config(config)


@pytest.fixture
def ptys(rlxd: Rlxd, monkeypatch: pytest.MonkeyPatch) -> Iterator[Ptys]:  # noqa: F811
    rlxd.start()
    _asked_here(monkeypatch, rlxd.binary)
    yield Ptys(rlxd)
    terminal_module._CONTROLS.clear()


def _pane_on(pty_id: str, **how: Any) -> Host:
    return Host(rlxd_host.RlxdView(SOCKET), pty_id, **how)


def _client(pane: TerminalPane) -> rlxd_control.RlxdControl:
    link = pane._link
    assert link is not None and link.rlxd is not None, "no client shows this PTY"
    return link.rlxd


def _live(pane: TerminalPane) -> Callable[[], bool]:
    """A frame is on screen, at this pane's size, over a connection rlxd let in."""

    def live() -> bool:
        link, facts = pane._link, pane.facts
        if link is None or link.rlxd is None or facts is None or link.rlxd._pipe is None:
            return False
        fits = (facts.width, facts.height) == tuple(pane.content_size)
        return link.rlxd._pipe.ready and fits

    return live


def _newest_shows(frames: list[tuple[float, str]], word: str) -> bool:
    return bool(frames) and word in frames[-1][1]


def _stop(pid: int) -> None:
    """rlxd answers nothing more, and everything it holds stands, until :func:`_go_on`."""
    if sys.platform == "win32":
        raise AssertionError("no process is stopped on Windows: the test is Unix's")
    os.kill(pid, signal.SIGSTOP)


def _go_on(pid: int) -> None:
    if sys.platform == "win32":
        raise AssertionError("as _stop")
    os.kill(pid, signal.SIGCONT)


async def _shown(pilot: Pilot[None], pane: TerminalPane, text: str) -> None:
    await wait_until(pilot, lambda: text in "\n".join(screen_text(pane)), timeout=LIMIT)


async def _until_so(pilot: Pilot[None], holds: Callable[[], bool]) -> None:
    await wait_until(pilot, holds, timeout=LIMIT)


async def _never(pilot: Pilot[None], seconds: float, holds: Callable[[], bool]) -> None:
    """``holds`` the whole time."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        assert holds()
        await pilot.pause(0.02)


# --- frames -------------------------------------------------------------------------------


def test_rlxd_push_a_frame_reaches_the_tui_within_100_ms_of_output(ptys: Ptys) -> None:
    """Handoff 1.9's first Accept line. The program prints the time every 40 ms, and each frame
    is as late as the newest time it shows."""
    program = (
        "import time\n"
        "while True:\n    print('at', time.time_ns(), flush=True)\n    time.sleep(0.04)\n"
    )
    pty_id = ptys.python(program)
    late: list[float] = []

    async def drive() -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(80, 24)) as pilot:
            pane = app.pane
            await _until_so(pilot, _live(pane))
            await pilot.pause(0.5)
            show = pane._show_capture
            newest = [""]

            def timed(capture: Capture) -> bool:
                now = time.time_ns()
                stamps = [line.split()[1] for line in capture.lines if line.startswith("at ")]
                if stamps and stamps[-1] != newest[0] and stamps[-1].isdigit():
                    newest[0] = stamps[-1]
                    late.append((now - int(stamps[-1])) / 1e6)
                return show(capture)

            pane._show_capture = timed  # type: ignore[method-assign]
            await _until_so(pilot, lambda: len(late) >= 40)

    run(drive())
    ordered = sorted(late)
    said = f"output to frame on rlxd: median {statistics.median(late):.1f} ms, "
    said += f"p95 {ordered[int(len(late) * 0.95) - 1]:.1f} ms, worst {ordered[-1]:.1f} ms"
    warnings.warn(said, PaneCost, stacklevel=1)
    assert statistics.median(late) < 100, said
    if not ON_CI:  # a shared runner stalls for longer than that with nothing wrong
        assert ordered[int(len(late) * 0.95) - 1] < 100, said


def test_rlxd_push_a_key_is_on_screen_at_once_and_starts_no_process(
    ptys: Ptys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Typed through the pane, over one connection: none of it, and no frame, is a process."""
    pty_id = ptys.python(ECHO)
    ran: list[tuple[str, ...]] = []
    opened: list[str] = []
    process, spawn = upgrade_daemons.Rlxd._run, rlxd_pipe._spawn_pipe

    def noted(self: upgrade_daemons.Rlxd, *args: str, stdin: str = "") -> Any:
        ran.append(args)
        return process(self, *args, stdin=stdin)

    def noted_pipe(command: Sequence[str], client: str) -> subprocess.Popen[bytes]:
        opened.append(client)
        return spawn(command, client)

    latencies: list[float] = []

    async def drive() -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(80, 12)) as pilot:
            pane = app.pane
            monkeypatch.setattr(upgrade_daemons.Rlxd, "_run", noted)
            monkeypatch.setattr(rlxd_pipe, "_spawn_pipe", noted_pipe)
            pane.focus()
            await _shown(pilot, pane, "ready")
            await _until_so(pilot, _live(pane))
            sent: list[float] = []
            frames: list[tuple[float, str]] = []
            forward, show = pane._send_translation, pane._show_capture

            def send(translation: Any) -> None:
                sent.append(time.monotonic())
                forward(translation)

            def shown(capture: Capture) -> bool:
                changed = show(capture)
                frames.append((time.monotonic(), "\n".join(capture.lines)))
                return changed

            monkeypatch.setattr(pane, "_send_translation", send)
            monkeypatch.setattr(pane, "_show_capture", shown)
            typed = ""
            for letter in string.ascii_lowercase:
                typed += letter
                await pilot.press(letter)
                word = typed
                await _until_so(pilot, partial(_newest_shows, frames, word))
                at = sent[-1]
                first = next(when for when, text in frames if when >= at and word in text)
                latencies.append((first - at) * 1000)
            await pilot.press("enter")
            await _shown(pilot, pane, "got:" + string.ascii_lowercase)
            await pilot.pause(1.2)  # two idle looks among them

    run(drive())
    assert ran == [], "a process was run for a key or a frame"
    assert len(opened) <= 1, "one connection, opened before this looked or just after"
    said = f"key to frame on rlxd: median {statistics.median(latencies):.1f} ms, "
    said += f"worst {max(latencies):.1f} ms over {len(latencies)} keys"
    warnings.warn(said, PaneCost, stacklevel=1)
    if sys.platform != "win32":  # ConPTY paints on a clock of its own
        assert statistics.median(latencies) <= 15.0, said


@pytest.mark.parametrize("read", ["at-speed", "slowly"])
def test_rlxd_push_ctrl_c_stops_a_flood_though_the_pane_reads_slowly(
    ptys: Ptys, monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    """A program that prints for ever, and a TUI busy with other things: rlxd always has more to
    send it. The key that ends the flood does not wait for the end of it."""
    flood = "print('ready', flush=True)\nwhile True: print('a flood of words ' * 4)"
    pty_id = ptys.python(flood)
    heard = rlxd_control.RlxdControl._heard_event

    def slowly(self: rlxd_control.RlxdControl, event: dict[str, Any]) -> None:
        time.sleep(0.002)
        heard(self, event)

    if read == "slowly":
        monkeypatch.setattr(rlxd_control.RlxdControl, "_heard_event", slowly)
    took: list[float] = []

    async def drive() -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(80, 12)) as pilot:
            pane = app.pane
            pane.focus()
            await _shown(pilot, pane, "a flood of words")
            await pilot.pause(1.0)  # well behind by now
            asked = time.monotonic()
            await pilot.press("ctrl+c")
            while not await asyncio.to_thread(ptys.ended, pty_id):
                assert time.monotonic() - asked < LIMIT, "the flood goes on"
            took.append(time.monotonic() - asked)

    run(drive())
    said = f"Ctrl-C into a flood ended it in {took[0] * 1000:.0f} ms, its output read {read}"
    warnings.warn(said, PaneCost, stacklevel=1)
    assert took[0] < (LIMIT if ON_CI else 3.0), said


def test_a_pane_scrolled_far_back_fetches_one_screen_of_it(ptys: Ptys) -> None:
    program = "for i in range(3000): print('line', i)\nimport time; time.sleep(600)"
    pty_id = ptys.python(program)
    _until("it printed", lambda: "line 2999" in ptys.text(pty_id))

    async def drive() -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(60, 10)) as pilot:
            pane = app.pane
            await _shown(pilot, pane, "line 2999")
            await _until_so(pilot, _live(pane))
            rows: list[int] = []
            show = pane._show_capture

            def counted(capture: Capture) -> bool:
                rows.append(len(capture.lines))
                return show(capture)

            pane._show_capture = counted  # type: ignore[method-assign]
            answered = rlxd_host.frame_of
            longest: list[int] = []

            def measured(screen: Any, params: Any) -> Capture:
                longest.append(str(screen.get("text")).count("\n"))
                return answered(screen, params)

            rlxd_host.frame_of = measured
            try:
                pane.scroll_history(2000)
                await _until_so(pilot, lambda: screen_text(pane)[1].startswith("line "))
                top = int(screen_text(pane)[1].split()[1])
                assert 980 <= top <= 1000, screen_text(pane)
                assert pane._marker is not None and "2000" in pane._marker.text
                pane.focus()
                await pilot.press("x")  # any key is back to live
                await _shown(pilot, pane, "line 2999")
            finally:
                rlxd_host.frame_of = answered
            assert max(longest) <= 10, "a frame in history was more than one screen"

    run(drive())


def test_an_ended_program_and_a_pty_that_went_say_so_and_the_pane_goes_on(ptys: Ptys) -> None:
    ends = ptys.python("print('bye', flush=True)\nraise SystemExit(3)")
    goes = ptys.python(ECHO)
    _until("it ended", lambda: ptys.ended(ends))

    async def drive() -> None:
        app = _pane_on(ends)
        async with app.run_test(size=(60, 10)) as pilot:
            pane = app.pane
            await _until_so(pilot, lambda: pane.notice == "(exited 3)")
            assert "bye" in "\n".join(screen_text(pane))
            pane.attach(goes)
            await _shown(pilot, pane, "ready")
            assert pane.notice is None
            await asyncio.to_thread(ptys.host.kill_window, goes)
            await _until_so(pilot, lambda: pane.notice == "(pane gone)")
            assert any("(pane gone)" in said for said in app.notices)

    run(drive())


def test_a_pty_taller_than_the_pane_shows_the_rows_in_use(ptys: Ptys) -> None:
    """Sized by another client, read-only or ended, a PTY stays taller than the pane: its last
    rows alone, as tmux's pane shows until its resize, would be a blank pane."""
    few = ptys.python("print('few', flush=True)\nraise SystemExit(0)")
    many = ptys.python("for i in range(39): print('row', i, flush=True)\nraise SystemExit(0)")
    _until("both ended", lambda: ptys.ended(few) and ptys.ended(many))

    async def drive() -> None:
        app = _pane_on(few)
        async with app.run_test(size=(60, 10)) as pilot:
            pane = app.pane
            await _shown(pilot, pane, "few")
            assert screen_text(pane)[0] == "few"
            pane.attach(many)
            await _shown(pilot, pane, "row 37")
            assert "row 2\n" not in "\n".join(screen_text(pane)), "its end is what is in use"

    run(drive())


# --- on and off the screen ----------------------------------------------------------------


class Tabs(SelectionHost):
    """Two agents on rlxd, one tab in front of the other, as the shell shows them."""

    def __init__(self, first: str, second: str) -> None:
        super().__init__()
        self._ptys = first, second
        self.notices: list[str] = []

    def notify(self, message: str, **how: Any) -> None:
        self.notices.append(message)

    def compose(self) -> ComposeResult:
        with ContentSwitcher(initial="first", id="tabs"):
            for tab, pty_id in zip(("first", "second"), self._ptys, strict=True):
                yield TerminalPane(pty_id, server=rlxd_host.RlxdView(SOCKET), id=tab)


def test_a_hidden_pane_has_no_connection_and_owns_no_size(ptys: Ptys) -> None:
    one, two = ptys.python(ECHO), ptys.python(ECHO)

    async def drive() -> None:
        app = Tabs(one, two)
        async with app.run_test(size=(80, 20)) as pilot:
            tabs = app.query_one("#tabs", ContentSwitcher)
            first, second = (
                app.query_one("#first", TerminalPane),
                app.query_one("#second", TerminalPane),
            )
            await _until_so(pilot, _live(first))
            assert second._link is None, "a tab never shown opened one"
            pipe = _client(first)._pipe
            assert pipe is not None
            first.focus()
            # Typed, and the tab left at once: it arrives all the same.
            await pilot.press(*"last words")
            first._forward("key", "Enter")
            tabs.current = "second"
            await _until_so(pilot, _live(second))
            assert first._link is None
            await _until_so(pilot, lambda: pipe._process.poll() is not None)
            await asyncio.to_thread(
                _until, "what was typed arrived", lambda: "got:last words" in ptys.text(one)
            )
            assert ptys.size(one)[2] is None, "a pane off screen owns a size"
            tabs.current = "first"
            await _shown(pilot, first, "got:last words")
            await _until_so(pilot, _live(first))
            assert second._link is None

    run(drive())


# --- input --------------------------------------------------------------------------------

#: Asks for the mouse as it is told, then writes each byte it reads to a file, as it came. It
#: says ``ready`` once its terminal is raw: what was typed before that is another mode's.
RECORDER = r"""
import os, sys
if sys.platform == 'win32':
    import ctypes, msvcrt
    console = ctypes.WinDLL('kernel32')
    console.GetStdHandle.restype = ctypes.c_void_p
    console.SetConsoleMode(ctypes.c_void_p(console.GetStdHandle(-10)), 0x200)  # as VT, raw
    console.SetConsoleMode(ctypes.c_void_p(console.GetStdHandle(-11)), 0x1 | 0x4)  # VT out
    msvcrt.setmode(0, os.O_BINARY)
else:
    import tty
    tty.setraw(0)
os.write(1, sys.argv[2].encode('latin-1').decode('unicode_escape').encode('latin-1') + b'ready')
with open(sys.argv[1], 'ab', buffering=0) as kept:
    while data := os.read(0, 65536):
        kept.write(data)
"""


async def _every_gesture(pilot: Pilot[None], pane: TerminalPane, kept: Path) -> list[bytes]:
    """What the program read for each gesture, in turn."""
    seen: list[bytes] = []
    read = 0

    async def settled() -> None:
        nonlocal read
        size, since = -1, time.monotonic()
        while time.monotonic() - since < 0.15:
            await pilot.pause(0.01)
            now = kept.stat().st_size if kept.exists() else 0
            if now != size:
                size, since = now, time.monotonic()
        seen.append(kept.read_bytes()[read:] if kept.exists() else b"")
        read = max(size, 0)

    for key in (
        *"aZ9;$~'\"\\é日",
        *("enter", "tab", "backspace", "delete", "escape", "space", "shift+tab"),
        *("up", "down", "left", "right", "home", "end", "pageup", "pagedown", "insert"),
        *("f1", "f5", "ctrl+a", "ctrl+c", "ctrl+z", "alt+x", "shift+enter", "ctrl+up"),
    ):
        await pilot.press(key)
        await settled()
    for text in ("one line", "two\nlines", "tab\tand ; $HOME 'q' ~ #{x} é日", "x" * 5000):
        pane.post_message(events.Paste(text))
        await settled()
    for x, y in ((3, 2), (50, 9)):
        await press(pilot, pane, (x, y))
        await release(pilot, pane, (x, y))
        await settled()
    await drag(pilot, pane, (2, 1), (20, 4))
    await settled()
    for kind in (events.MouseScrollUp, events.MouseScrollDown):
        for _ in range(3):
            pilot.app.post_message(mouse_event(kind, pane, (10, 5), 0))
        await settled()
    return seen


@unix_only
@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed")
@pytest.mark.parametrize(
    "modes",
    [
        pytest.param(r"\x1b[?1000h\x1b[?1002h\x1b[?1006h\x1b[?2004h", id="claude-codes"),
        pytest.param(r"\x1b[?1000h", id="old-mouse-no-bracketed-paste"),
        pytest.param(r"\x1b[?1h\x1b=", id="application-keys-no-mouse"),
    ],
)
def test_every_key_paste_and_mouse_gesture_reaches_the_program_as_on_tmux(
    ptys: Ptys, tmp_path: Path, modes: str
) -> None:
    """The same gestures into the same program, in a pane on tmux and one on rlxd: the bytes it
    reads are the same, gesture by gesture."""
    conf = tmp_path / "tmux.conf"
    conf.write_text(BUNDLED_CONF, encoding="utf-8")
    server = TmuxServer(f"asq-test-{os.getpid()}-parity", conf=conf, control=True)
    terminal_module.forget_server_versions()
    read: dict[str, list[bytes]] = {}

    async def drive(host: Host, name: str, kept: Path) -> None:
        async with host.run_test(size=(100, 20)) as pilot:
            pane = host.pane
            pane.focus()
            await _shown(pilot, pane, "ready")
            await _until_so(
                pilot,
                lambda: (
                    pane.facts is not None
                    and (pane.facts.width, pane.facts.height) == tuple(pane.content_size)
                ),
            )
            read[name] = await _every_gesture(pilot, pane, kept)

    try:
        for name in ("tmux", "rlxd"):
            kept = tmp_path / f"{name}.bytes"
            command = [sys.executable, "-c", RECORDER, str(kept), modes]
            if name == "tmux":
                pane_id = server.spawn_window(
                    "parity", name="w", cwd=tmp_path, command=command, width=100, height=20
                ).pane_id
                run(drive(Host(server, pane_id), name, kept))
            else:
                run(drive(_pane_on(ptys.run(command, width=100, height=20)), name, kept))
    finally:
        with contextlib.suppress(TmuxError):
            server.run("kill-server")
        terminal_module.forget_server_versions()
    assert any(read["tmux"]), "the program read nothing: the comparison proves nothing"
    assert read["rlxd"] == read["tmux"]


def test_what_is_typed_and_pasted_reaches_the_program(ptys: Ptys) -> None:
    """On every OS, Windows' ConPTY among them."""
    pty_id = ptys.python(ECHO)

    async def drive() -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(90, 20)) as pilot:
            pane = app.pane
            pane.focus()
            await _shown(pilot, pane, "ready")
            await pilot.press(*"hello there", "enter")
            await _shown(pilot, pane, "got:hello there")
            pane.post_message(events.Paste("pasted words"))
            await _shown(pilot, pane, "pasted words")  # the terminal's echo of it
            await pilot.press("enter")
            await _shown(pilot, pane, "got:pasted words")
            assert app.notices == []

    run(drive())


def test_a_text_longer_than_one_write_arrives_whole_and_before_what_is_typed_after_it(
    ptys: Ptys, tmp_path: Path
) -> None:
    kept = tmp_path / "bytes"
    pty_id = ptys.run([sys.executable, "-c", RECORDER, str(kept), r"\x1b[?2004l"])
    # 480 KB, four writes; on Windows, whose console takes a key at a time, two.
    long = "".join(f"{n:07d}," for n in range(60_000 if sys.platform != "win32" else 16_000))

    async def drive() -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(80, 10)) as pilot:
            pane = app.pane
            pane.focus()
            await _shown(pilot, pane, "ready")
            pane.post_message(events.Paste(long))
            await pilot.press("z", "enter")
            await wait_until(
                pilot, lambda: kept.exists() and kept.read_bytes().endswith(b"z\r"), timeout=60.0
            )

    run(drive())
    assert kept.read_bytes() == long.encode() + b"z\r"


@unix_only
def test_input_that_went_with_its_connection_is_told_and_never_sent_again(
    ptys: Ptys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """rlxd is stopped with keys on their way to it, and the connection dies. It can't be asked
    what it ran, so nothing is sent again: a second Enter would submit twice."""
    kept = tmp_path / "bytes"
    pty_id = ptys.run([sys.executable, "-c", RECORDER, str(kept), ""])
    rlxd_pid = ptys.host._call("status", {})["pid"]
    asked: list[str] = []
    ask = rlxd_pipe.RlxdPipe.ask_on_pipe

    def noted(self: Any, method: str, params: Any, *rest: Any, **more: Any) -> bool:
        if method == "pty.write":
            asked.append(str(params.get("text")))
        return ask(self, method, params, *rest, **more)

    monkeypatch.setattr(rlxd_pipe.RlxdPipe, "ask_on_pipe", noted)

    async def drive() -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(80, 10)) as pilot:
            pane = app.pane
            pane.label = "coder-1"
            pane.focus()
            await _shown(pilot, pane, "ready")
            await _until_so(pilot, _live(pane))
            pane._forward("text", "a")
            await _until_so(pilot, lambda: kept.exists() and kept.read_bytes() == b"a")
            _stop(rlxd_pid)
            try:
                for _ in range(3):
                    pane._forward("text", "k")
                await pilot.pause(0.1)
                pipe = _client(pane)._pipe
                assert pipe is not None
                pipe._process.kill()
                await _until_so(pilot, lambda: bool(app.notices))
            finally:
                _go_on(rlxd_pid)
            [said] = app.notices
            assert "3 inputs sent to coder-1" in said and "not sent again" in said, said
            assert pane._inflight == []
            # And the pane is back by itself, live.
            _client(pane)._again_at = 0.0
            await _until_so(pilot, lambda: not _client(pane).read_only)
            await pilot.press("enter")
            await _until_so(pilot, lambda: kept.exists() and kept.read_bytes().endswith(b"\r"))

    run(drive())
    assert asked.count("k") == 3, "a key was asked of rlxd again"
    came = kept.read_bytes()
    assert came.startswith(b"a") and came.count(b"k") <= 3, came


@unix_only
def test_a_stuck_rlxd_never_holds_the_ui_up(ptys: Ptys) -> None:
    pty_id = ptys.python(ECHO)
    rlxd_pid = ptys.host._call("status", {})["pid"]
    gaps: list[float] = []

    async def drive() -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(80, 10)) as pilot:
            pane = app.pane
            pane.focus()
            await _until_so(pilot, _live(pane))
            _stop(rlxd_pid)
            try:
                last = time.monotonic()
                ends = last + 4.0
                while time.monotonic() < ends:
                    pane._forward("text", "x")
                    await asyncio.sleep(0.01)
                    now = time.monotonic()
                    gaps.append(now - last)
                    last = now
                assert _client(pane).read_only, "a silent connection was kept"
                assert pane._marker is not None and "read-only" in pane._marker.text
            finally:
                _go_on(rlxd_pid)
            _client(pane)._again_at = 0.0
            await _until_so(pilot, lambda: not _client(pane).read_only)
            await pilot.press("enter")
            await _shown(pilot, pane, "got:")

    run(drive())
    said = f"the UI's longest wait with rlxd stopped for 4 s: {max(gaps) * 1000:.0f} ms"
    warnings.warn(said, PaneCost, stacklevel=1)
    assert max(gaps) < (0.5 if ON_CI else 0.1), said


@unix_only
@pytest.mark.parametrize("how", ["hidden", "removed"])
def test_a_pane_that_leaves_a_stuck_rlxd_holds_nothing_up_and_leaves_nothing_behind(
    ptys: Ptys, how: str
) -> None:
    """A tab switched, and the TUI's end, with keys that rlxd will not answer."""
    one, two = ptys.python(ECHO), ptys.python(ECHO)
    rlxd_pid = ptys.host._call("status", {})["pid"]
    gaps: list[float] = []

    async def drive() -> None:
        app = Tabs(one, two)
        async with app.run_test(size=(80, 20)) as pilot:
            pane = app.query_one("#first", TerminalPane)
            await _shown(pilot, pane, "ready")
            await _until_so(pilot, _live(pane))
            pipe = _client(pane)._pipe
            assert pipe is not None

            async def beat() -> None:
                while True:
                    last = time.monotonic()
                    await asyncio.sleep(0.005)
                    gaps.append(time.monotonic() - last)

            _stop(rlxd_pid)
            heart = asyncio.create_task(beat())
            try:
                for _ in range(20):
                    pane._forward("text", "x" * 50_000)  # more than any OS holds for it
                if how == "hidden":
                    app.query_one("#tabs", ContentSwitcher).current = "second"
                else:
                    await pane.remove()
                await _until_so(pilot, lambda: pane._link is None)
                await _until_so(pilot, lambda: pipe._process.poll() is not None)
                await _until_so(pilot, lambda: pipe not in rlxd_pipe._FINISHING)
            finally:
                heart.cancel()
                _go_on(rlxd_pid)

    run(drive())
    said = f"the UI waited {max(gaps) * 1000:.0f} ms as a pane left a stuck rlxd ({how})"
    warnings.warn(said, PaneCost, stacklevel=1)
    assert max(gaps) < (0.5 if ON_CI else 0.15), said


def test_a_connection_that_takes_long_to_open_never_leaves_the_pane_read_only(
    ptys: Ptys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2 s to open, on a loaded machine: given up after one, the pane typed nothing for 60 s."""
    pty_id = ptys.python(ECHO)
    spawn = rlxd_pipe._spawn_pipe
    late = "import subprocess, sys, time; time.sleep(2); sys.exit(subprocess.call(sys.argv[1:]))"
    marks: list[str] = []

    def slowly(command: Sequence[str], client: str) -> subprocess.Popen[bytes]:
        return spawn([sys.executable, "-c", late, *command], client)

    monkeypatch.setattr(rlxd_pipe, "_spawn_pipe", slowly)

    async def drive() -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(80, 12)) as pilot:
            pane = app.pane
            pane.focus()
            await _shown(pilot, pane, "ready")  # by process, before it is open
            first = _client(pane)._pipe
            assert first is not None and not first.answered, "it opened at once: nothing is shown"

            def live() -> bool:
                if pane._marker is not None:
                    marks.append(pane._marker.text)
                return _live(pane)()

            await _until_so(pilot, live)
            assert _client(pane)._pipe is first, "the first one was given up"
            await pilot.press(*"hi", "enter")
            await _shown(pilot, pane, "got:hi")
            assert app.notices == []

    run(drive())
    assert "[read-only]" not in marks


def test_a_killed_connection_comes_back_and_types_again(ptys: Ptys) -> None:
    """On every OS: nothing of rlxd's is stopped here, only the pane's own process."""
    pty_id = ptys.python(ECHO)

    async def drive() -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(80, 12)) as pilot:
            pane = app.pane
            pane.focus()
            await _shown(pilot, pane, "ready")
            await _until_so(pilot, _live(pane))
            await pilot.press(*"one", "enter")
            await _shown(pilot, pane, "got:one")
            pipe = _client(pane)._pipe
            assert pipe is not None
            pipe._process.kill()
            await _until_so(pilot, lambda: _client(pane).read_only)
            await _until_so(pilot, lambda: pane._marker is not None)
            assert pane._marker is not None and pane._marker.text == "[read-only]"
            await pilot.press("z")
            [said] = app.notices
            assert "nothing was typed" in said, said
            await _until_so(pilot, lambda: not _client(pane).read_only)  # by itself, 5 s on
            await pilot.press(*"two", "enter")
            await _shown(pilot, pane, "got:two")
            assert ptys.size(pty_id)[2] == _client(pane).name

    run(drive())


def test_without_a_connection_the_pane_shows_the_agent_and_says_it_is_read_only(
    ptys: Ptys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An rlxd from before ``rlxd pipe``: its command line refuses the word, exit 2."""
    pty_id = ptys.python(ECHO)
    spawn = rlxd_pipe._spawn_pipe
    older = [True]

    def refused(command: Sequence[str], client: str) -> subprocess.Popen[bytes]:
        if older[0]:
            return spawn([sys.executable, "-c", "raise SystemExit(2)"], client)
        return spawn(command, client)

    monkeypatch.setattr(rlxd_pipe, "_spawn_pipe", refused)

    async def drive() -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(90, 12)) as pilot:
            pane = app.pane
            pane.focus()
            await _shown(pilot, pane, "ready")
            await _until_so(pilot, lambda: pane._marker is not None)
            assert pane._marker is not None
            assert pane._marker.text == "[read-only]", pane._marker
            await pilot.press(*"typed")
            [said] = app.notices
            assert "nothing was typed" in said and "tries again by itself" in said
            assert 50 < _client(pane)._again_at - time.monotonic() <= 60
            # The agent prints on, and the pane follows it.
            await asyncio.to_thread(ptys.host.send_literal, pty_id, "from elsewhere\r")
            await _shown(pilot, pane, "got:from elsewhere")
            assert "typed" not in ptys.text(pty_id)
            older[0] = False
            _client(pane)._again_at = 0.0
            await _until_so(pilot, _live(pane))
            await _until_so(pilot, lambda: pane._marker is None)
            await pilot.press(*"now", "enter")
            await _shown(pilot, pane, "got:now")

    run(drive())


# --- the size -----------------------------------------------------------------------------


def test_opening_a_pane_and_typing_size_the_pty_and_another_s_fit_stands_until_a_key(
    ptys: Ptys,
) -> None:
    """rlx-app's condition (#89): after its *Fit* the TUI sends nothing until its person acts."""
    pty_id = ptys.python(ECHO)

    async def drive() -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(90, 20)) as pilot:
            pane = app.pane
            pane.focus()
            await _until_so(pilot, _live(pane))
            width, height = pane.content_size
            assert ptys.size(pty_id) == (width, height, None), "looking on owns nothing"
            await pilot.press("a")
            me = _client(pane).name
            assert me == f"rlx-tui:{os.getpid()}:{me.rpartition(':')[2]}"
            await _until_so(pilot, lambda: ptys.size(pty_id) == (width, height, me))

            ptys.resize(pty_id, 60, 15)  # Fit
            await _until_so(pilot, lambda: pane.facts is not None and pane.facts.width == 60)
            await _never(pilot, 1.0, lambda: ptys.size(pty_id) == (60, 15, me))
            assert pane._marker is not None and "type to fit it here" in pane._marker.text

            claims = pane._claims
            for letter in "bcdef":
                pane._send_translation(Translation("literal", letter))
            await _until_so(pilot, lambda: ptys.size(pty_id) == (width, height, me))
            await _until_so(pilot, _live(pane))
            await pilot.press("g", "h")
            assert pane._claims == claims + 1, "a claim for every key, not once"
            await _until_so(pilot, lambda: pane._marker is None)

    run(drive())


def test_the_tuis_own_keys_and_tabs_leave_a_fit_and_a_key_into_the_pane_takes_it_back(
    ptys: Ptys,
) -> None:
    """rlx-app's precision (2026-12-14): only what goes INTO the pane takes the size back after a
    *Fit*. The escape key, the scroll keys, a copy, the focus click and a tab switched away and
    back are the TUI's own."""
    one, two = ptys.python(ECHO), ptys.python(ECHO)

    async def drive() -> None:
        app = Tabs(one, two)
        async with app.run_test(size=(80, 20)) as pilot:
            tabs = app.query_one("#tabs", ContentSwitcher)
            pane = app.query_one("#first", TerminalPane)
            pane.focus()
            await _until_so(pilot, _live(pane))
            await pilot.press("a")
            full = tuple(pane.content_size)
            me = _client(pane).name
            await _until_so(pilot, lambda: ptys.size(one) == (*full, me))
            claims = pane._claims
            ptys.resize(one, 50, 12)  # Fit
            await _until_so(pilot, lambda: pane.facts is not None and pane.facts.width == 50)

            def fits() -> bool:
                return ptys.size(one)[:2] == (50, 12)

            for key in (pane.escape_key, *pane.SCROLL_KEYS, "super+c"):
                await pilot.press(key)
            await _never(pilot, 0.5, fits)
            await press(pilot, pane, (5, 5))
            await release(pilot, pane, (5, 5))
            await pilot.click(pane, offset=(5, 5))
            await _never(pilot, 0.5, fits)
            tabs.current = "second"
            await _until_so(pilot, _live(app.query_one("#second", TerminalPane)))
            tabs.current = "first"
            await _until_so(pilot, lambda: pane._link is not None and pane.facts is not None)
            await _never(pilot, 1.0, fits)
            assert pane._claims == claims, "something that typed nothing claimed the size"

            pane.focus()
            await pilot.press("b")
            await _until_so(pilot, lambda: ptys.size(one)[:2] == full)
            assert pane._claims == claims + 1

    run(drive())


def test_a_terminal_resized_behind_another_tab_sizes_the_pty_when_its_tab_is_back(
    ptys: Ptys,
) -> None:
    one, two = ptys.python(ECHO), ptys.python(ECHO)

    async def drive() -> None:
        app = Tabs(one, two)
        async with app.run_test(size=(80, 20)) as pilot:
            tabs = app.query_one("#tabs", ContentSwitcher)
            pane = app.query_one("#first", TerminalPane)
            await _until_so(pilot, _live(pane))
            tabs.current = "second"
            await _until_so(pilot, lambda: pane._link is None)
            await pilot.resize_terminal(66, 18)
            tabs.current = "first"
            await _until_so(pilot, lambda: ptys.size(one)[:2] == (66, 18))
            await _until_so(pilot, _live(pane))
            assert ptys.size(one)[2] is None, "it claimed a size nobody typed for"

    run(drive())


def test_a_click_the_program_is_sent_takes_the_size_back(ptys: Ptys, tmp_path: Path) -> None:
    command = [sys.executable, "-c", RECORDER, str(tmp_path / "b"), r"\x1b[?1000h\x1b[?1006h"]
    pty_id = ptys.run(command)

    async def drive() -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(80, 20)) as pilot:
            pane = app.pane
            await _shown(pilot, pane, "ready")
            await _until_so(pilot, _live(pane))
            full = tuple(pane.content_size)
            ptys.resize(pty_id, 50, 12)  # Fit
            await _until_so(pilot, lambda: pane.facts is not None and pane.facts.width == 50)
            assert pane.facts is not None and pane.facts.mouse_on
            await press(pilot, pane, (5, 5))
            await release(pilot, pane, (5, 5))
            await _until_so(pilot, lambda: ptys.size(pty_id)[:2] == full)

    run(drive())


MOUSE = r"\x1b[?1000h\x1b[?1002h\x1b[?1006h"


async def _read(pilot: Pilot[None], kept: Path, wanted: bytes) -> None:
    """The program read ``wanted``, and nothing else since the last look."""
    await _until_so(pilot, lambda: kept.exists() and len(kept.read_bytes()) >= len(wanted))
    await pilot.pause(0.1)
    assert kept.read_bytes() == wanted
    kept.write_bytes(b"")


@pytest.mark.parametrize(
    ("rows", "down", "first"),
    [
        pytest.param(60, 0, 0, id="its-top-in-use"),
        pytest.param(21, 0, 0, id="one-blank-last-row"),
        pytest.param(60, 30, 11, id="its-middle-in-use"),
        pytest.param(60, 59, 40, id="its-end-in-use"),
    ],
)
def test_a_click_lands_on_the_row_it_was_made_on_in_a_pty_taller_than_the_pane(
    ptys: Ptys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: int, down: int, first: int
) -> None:
    """Another client keeps the PTY taller. The pane shows the rows in use from ``first`` on, so
    that is how far down a click's row is, not the whole difference."""
    kept = tmp_path / "bytes"
    modes = MOUSE + f"\\x1b[{down + 1};1H"
    pty_id = ptys.run([sys.executable, "-c", RECORDER, str(kept), modes], width=80, height=rows)
    other = ptys.claimed(pty_id, "rlxd-attach", 80, rows)

    async def drive() -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(80, 20)) as pilot:
            pane = app.pane
            await _shown(pilot, pane, "ready")
            await _until_so(pilot, lambda: pane.facts is not None and pane.facts.mouse_on)
            row = next(y for y, text in enumerate(screen_text(pane)) if "ready" in text)
            assert row == down - first, screen_text(pane)
            monkeypatch.setattr(pane, "_claim_size", lambda: None)  # it stays the other's
            await press(pilot, pane, (5, 4))
            await release(pilot, pane, (5, 4))
            at = first + 4 + 1
            await _read(pilot, kept, b"\x1b[<0;6;%dM\x1b[<0;6;%dm" % (at, at))

    run(drive())
    other.let_go()


def test_a_pane_left_with_a_button_down_tells_the_program_it_came_up(
    ptys: Ptys, tmp_path: Path
) -> None:
    """The connection is the hidden pane's alone: what is owed on it goes before it does."""
    files = [tmp_path / "one", tmp_path / "two"]
    ids = [ptys.run([sys.executable, "-c", RECORDER, str(file), MOUSE]) for file in files]

    async def drive() -> None:
        app = Tabs(ids[0], ids[1])
        async with app.run_test(size=(80, 20)) as pilot:
            tabs = app.query_one("#tabs", ContentSwitcher)
            for name, kept in zip(("first", "second"), files, strict=True):
                pane = app.query_one(f"#{name}", TerminalPane)
                await _shown(pilot, pane, "ready")
                await _until_so(pilot, _live(pane))
                await _until_so(pilot, lambda p=pane: p.facts.mouse_on)  # type: ignore[misc]
                await press(pilot, pane, (5, 4))
                await _read(pilot, kept, b"\x1b[<0;6;5M")
                if name == "first":
                    tabs.current = "second"
                else:
                    await pane.remove()
                await _read(pilot, kept, b"\x1b[<0;6;5m")
            assert app.notices == [], "nothing went missing, and it says so"

    run(drive())


def test_a_shift_click_and_a_double_click_are_the_tuis_own_and_leave_a_fit(
    ptys: Ptys, tmp_path: Path
) -> None:
    """rlx-app's condition (#89): a press the program is never sent takes no size. Nor does a
    double click that selects a word, where the program does not take the mouse."""
    kept = tmp_path / "bytes"
    mouse = ptys.run([sys.executable, "-c", RECORDER, str(kept), MOUSE])
    plain = ptys.python(ECHO)

    async def drive(pty_id: str, shift: bool) -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(80, 20)) as pilot:
            pane = app.pane
            await _shown(pilot, pane, "ready")
            await _until_so(pilot, _live(pane))
            await _until_so(pilot, lambda: pane.facts is not None and pane.facts.mouse_on is shift)
            ptys.resize(pty_id, 50, 12)  # Fit
            await _until_so(pilot, lambda: pane.facts is not None and pane.facts.width == 50)
            for _ in range(2):
                await press(pilot, pane, (2, 0), shift=shift)
                await release(pilot, pane, (2, 0), shift=shift)
            await _never(pilot, 0.6, lambda: ptys.size(pty_id) == (50, 12, None))
            assert pane._claims == 0
            if not shift:
                assert app.clipboard == "ready", "a double click selects the word, as on tmux"

    run(drive(mouse, True))
    run(drive(plain, False))
    assert not kept.exists() or kept.read_bytes() == b""


def test_a_pane_opened_on_a_pty_another_client_sizes_leaves_it_and_says_whose_it_is(
    ptys: Ptys, monkeypatch: pytest.MonkeyPatch
) -> None:
    pty_id = ptys.python(ECHO)
    others = {
        "rlx-tui:99999:ssh": "[sized by the other rlx (ssh)]",
        "rlxd-attach": "[sized by rlxd-attach]",
    }

    async def drive(name: str, corner: str, cols: int) -> None:
        other = await asyncio.to_thread(ptys.claimed, pty_id, name, cols, 20)
        app = _pane_on(pty_id)
        async with app.run_test(size=(90, 20)) as pilot:
            pane = app.pane
            pane.focus()
            await _shown(pilot, pane, "ready")
            await _until_so(pilot, lambda: pane._marker is not None and pane._marker.text == corner)
            assert ptys.size(pty_id) == (cols, 20, name), "opening it took the size"
            # The other lets go. Nobody acted here, so the size stands.
            other.let_go()
            await _until_so(pilot, lambda: ptys.size(pty_id)[2] is None)
            await _never(pilot, 0.6, lambda: ptys.size(pty_id) == (cols, 20, None))
            await pilot.press("x")
            await _until_so(
                pilot,
                lambda: ptys.size(pty_id) == (*pane.content_size, _client(pane).name),
            )

    for cols, (name, corner) in enumerate(others.items(), start=50):
        run(drive(name, corner, cols))


def test_resizing_the_terminal_sizes_the_pty_but_not_one_another_types_in(ptys: Ptys) -> None:
    pty_id = ptys.python(ECHO)

    async def drive() -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(90, 20)) as pilot:
            pane = app.pane
            await _until_so(pilot, _live(pane))
            await pilot.resize_terminal(70, 16)
            await _until_so(pilot, lambda: ptys.size(pty_id) == (70, 16, None))
            ptys.resize(pty_id, 50, 12)  # Fit, then the person resizes their terminal again
            await _until_so(pilot, lambda: pane.facts is not None and pane.facts.width == 50)
            await pilot.resize_terminal(80, 18)
            await _until_so(pilot, lambda: ptys.size(pty_id) == (80, 18, None))
            other = await asyncio.to_thread(ptys.claimed, pty_id, "rlxd-attach", 40, 10)
            await pilot.resize_terminal(70, 16)
            await _never(pilot, 0.6, lambda: ptys.size(pty_id) == (40, 10, "rlxd-attach"))
            other.let_go()
            assert pane.content_size.width == 70

    run(drive())


# --- copies -------------------------------------------------------------------------------

#: Asks for the mouse, and copies as Claude Code does outside tmux: OSC 52, as the button comes
#: up. A line typed at it (``c``) has it copy with no gesture.
COPIES = r"""
import base64, os, sys, termios, tty
tty.setraw(0)
os.write(1, b'\x1b[?1000h\x1b[?1006hready')
n = 0
while data := os.read(0, 4096):
    if data.endswith(b'm') or data == b'c':
        n += 1
        text = base64.b64encode(f'copy {n} 日'.encode())
        os.write(1, b'\x1b]52;c;' + text[:5]); os.write(1, text[5:] + b'\x07')
"""


@unix_only
def test_a_copy_the_program_makes_after_a_drag_reaches_the_clipboard_and_no_other(
    ptys: Ptys,
) -> None:
    _pane_clipboard("on")
    pty_id = ptys.run([sys.executable, "-c", COPIES])

    async def drive() -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(80, 10)) as pilot:
            pane = app.pane
            pane.focus()
            await _shown(pilot, pane, "ready")
            await _until_so(pilot, _live(pane))
            await _until_so(pilot, lambda: pane.facts is not None and pane.facts.mouse_on)
            before = app.clipboard
            await pilot.press("c")
            view = pane.server
            assert isinstance(view, rlxd_host.RlxdView)
            await _until_so(pilot, lambda: len(view.copies) == 1)
            await _never(pilot, 0.8, lambda: app.clipboard == before)
            await drag(pilot, pane, (2, 2), (12, 2))
            await _until_so(pilot, lambda: app.clipboard == "copy 2 日")

    run(drive())


@unix_only
def test_with_pane_clipboard_off_a_programs_copy_is_not_taken_and_its_person_is_told_once(
    ptys: Ptys,
) -> None:
    """Off is the default: nothing an agent prints reaches the clipboard, and who selected text
    in its pane learns why theirs did not, and how to copy it. The setting applies at once."""
    pty_id = ptys.run([sys.executable, "-c", COPIES])

    async def drive() -> None:
        app = _pane_on(pty_id)
        async with app.run_test(size=(80, 10)) as pilot:
            pane = app.pane
            pane.focus()
            await _shown(pilot, pane, "ready")
            await _until_so(pilot, lambda: pane.facts is not None and pane.facts.mouse_on)
            view, before = pane.server, app.clipboard
            assert isinstance(view, rlxd_host.RlxdView)
            await pilot.press("c")
            await _until_so(pilot, lambda: len(view.copies) == 1)
            await _never(pilot, 0.8, lambda: app.notices == [])  # no gesture asked for it
            for copies in (2, 3):
                await drag(pilot, pane, (2, 2), (12, 2))
                await _until_so(pilot, lambda n=copies: len(view.copies) == n)  # type: ignore[misc]
                await pilot.pause(0.8)
            assert app.clipboard == before
            [said] = app.notices
            assert "pane_clipboard" in said and "shift" in said, said
            assert all(text == "" for _, text in view.copies)
            _pane_clipboard("on")
            await pilot.pause(rlxd_host.CLIPBOARD_SECONDS)
            await drag(pilot, pane, (2, 2), (12, 2))
            await _until_so(pilot, lambda: app.clipboard == "copy 4 日")

    run(drive())


# --- in the agent's own view --------------------------------------------------------------


def test_the_agents_view_shows_it_live_and_types_into_it(ptys: Ptys) -> None:
    """The whole way: the fleet's row, the server its view is given, and the keys."""
    pty_id = ptys.python(ECHO)
    agent = FleetAgent.model_validate(
        {
            "id": "agt_v",
            "project_id": "prj_v",
            "label": "coder-1",
            "role": "coder",
            "binary": "claude",
            "tmux_socket": SOCKET,
            "host": "rlxd",
            "pty_id": pty_id,
            "pane_id": pty_id,  # what every read and key of it names, in memory (#88)
            "cwd": tempfile.gettempdir(),
            "created_at": "2026-12-14T10:00:00Z",
        }
    )

    class Shell(SelectionHost):
        def compose(self) -> ComposeResult:
            yield AgentView(FleetAgentStatus(agent=agent, state="working"))

    async def drive() -> None:
        app = Shell()
        async with app.run_test(size=(100, 30)) as pilot:
            pane = app.query_one(TerminalPane)
            await _shown(pilot, pane, "ready")
            pane.focus()
            await pilot.press(*"hi", "enter")
            await _shown(pilot, pane, "got:hi")
            assert "got:hi" in ptys.text(pty_id)

    run(drive())
