"""The Sky switch: start, stop, state and restart, on real processes with a stand-in for Sky."""

import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path

import pytest
from textual.app import App
from textual.widgets import Static, Switch

from aisquare.cli.ui.app import FleetApp, HarvisPanel
from aisquare.core import atomic, process_table, procs, state_file
from aisquare.core.config import load_config, save_config
from aisquare.core.locking import lock_exclusive, open_lock_file
from aisquare.core.state_file import update_state
from aisquare.services import lifecycle, sky
from aisquare.services.captain import actions, gate
from aisquare.services.sky import SkyState
from tests.ui_workers import settle_until

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="the fleet panel needs tmux")


def _until(condition: Callable[[], bool], seconds: float = 20) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "it did not happen in time"
        time.sleep(0.05)


@pytest.fixture
def sky_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A Sky folder whose ``npm start`` runs a windowless shell under Electron's name."""
    folder = tmp_path / "Sky app"
    (folder / "app").mkdir(parents=True)
    (folder / "app/main.js").touch()
    electron = folder / "node_modules/electron/dist/electron"
    electron.parent.mkdir(parents=True)
    bash = shutil.which("bash")
    assert bash is not None
    electron.symlink_to(bash)
    programs = tmp_path / "programs"
    programs.mkdir()
    npm = programs / "npm"
    npm.write_text(
        "#!/bin/sh\necho start >> starts.log\n"
        "\"$PWD\"/node_modules/electron/dist/electron -c 'while :; do sleep 0.1; done' . &\n"
        "wait $!\n"
    )
    npm.chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    config = load_config()
    config.sky.path = str(folder)
    save_config(config)
    yield folder
    sky.turn_off()


def _starts(folder: Path) -> int:
    log = folder / "starts.log"
    return len(log.read_text().splitlines()) if log.is_file() else 0


def _sky_pid() -> int:
    (pid,) = sky._sky_pids()
    return pid


def _keeper_pid() -> int:
    table = process_table.read()
    assert table is not None
    (pid,) = [
        pid
        for pid in table.children[os.getpid()]
        if (started := procs.invocation(pid)) is not None and sky.KEEPER_MODULE in started.argv
    ]
    return pid


@posix_only
def test_on_opens_sky_and_off_stops_it(sky_app: Path) -> None:
    assert sky.sky_state() == SkyState(is_open=False, is_kept_open=False)
    sky.turn_on()
    _until(lambda: sky.sky_state() == SkyState(is_open=True, is_kept_open=True))
    sky.turn_off()
    assert sky.sky_state() == SkyState(is_open=False, is_kept_open=False)
    assert not sky.wants_sky()


@posix_only
def test_sky_opens_again_when_it_dies(sky_app: Path) -> None:
    sky.turn_on()
    _until(lambda: sky.sky_state().is_open)
    first = _sky_pid()
    os.kill(first, signal.SIGKILL)
    _until(lambda: bool(sky._sky_pids()) and _sky_pid() != first)
    assert _starts(sky_app) == 2


@posix_only
def test_a_new_panel_keeps_the_open_sky(sky_app: Path) -> None:
    sky.turn_on()
    _until(lambda: sky.sky_state().is_open)
    first = _sky_pid()
    os.kill(_keeper_pid(), signal.SIGKILL)
    _until(lambda: sky.sky_state() == SkyState(is_open=True, is_kept_open=False))
    sky.resume()
    _until(lambda: sky.sky_state().is_kept_open)
    assert _sky_pid() == first
    assert _starts(sky_app) == 1


@posix_only
def test_off_stops_a_sky_that_another_command_opened(sky_app: Path) -> None:
    opened = sky.launch_sky()
    _until(lambda: sky.sky_state() == SkyState(is_open=True, is_kept_open=False))
    sky.turn_off()
    assert not sky.sky_state().on
    opened.wait(timeout=5)


@posix_only
def test_off_stops_a_sky_that_ignores_the_first_signal(
    sky_app: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    npm = Path(shutil.which("npm") or "")
    npm.write_text(npm.read_text().replace("'while", "'trap : TERM; while"))
    monkeypatch.setattr(sky, "_CLOSE_SECONDS", 0.5)
    opened = sky.launch_sky()
    _until(lambda: sky.sky_state().is_open)
    sky.turn_off()
    assert not sky.sky_state().on
    opened.wait(timeout=5)


@pytest.mark.parametrize("leaves", [True, False])
def test_a_second_keeper_waits_for_the_first_to_leave(
    monkeypatch: pytest.MonkeyPatch, leaves: bool
) -> None:
    ran: list[str] = []
    monkeypatch.setattr(sky, "_restart_until_off", lambda: ran.append("ran"))
    monkeypatch.setattr(sky, "_HANDOVER_SECONDS", sky._HANDOVER_SECONDS if leaves else 0.2)
    sky._keeper_lock_path().parent.mkdir(parents=True)
    first = open_lock_file(sky._keeper_lock_path())
    lock_exclusive(first)
    second = threading.Thread(target=sky.keep_open)
    second.start()
    if leaves:
        time.sleep(0.2)
        os.close(first)
    second.join(timeout=5)
    if not leaves:
        os.close(first)
    assert ran == (["ran"] if leaves else [])


def test_a_keeper_opens_no_second_sky(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sky, "_sky_pids", lambda: [4242])
    monkeypatch.setattr(procs, "alive", lambda pid: False)
    monkeypatch.setattr(sky, "launch_sky", lambda: pytest.fail("Sky is open already"))
    sky._stay_while_open()


def test_a_missing_sky_folder_saves_no_choice() -> None:
    with pytest.raises(FileNotFoundError, match=r"sky\.path"):
        sky.turn_on()
    assert not sky.wants_sky()


def test_resume_starts_nothing_while_the_choice_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sky, "_start_keeper", lambda: pytest.fail("the switch is off"))
    sky.resume()


@posix_only
def test_only_skys_main_process_counts(sky_app: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    electron = str(sky_app / "node_modules/electron/dist/electron")
    commands = {
        11: (electron, "."),
        12: (f"{electron} --type=renderer --lang=en",),
        13: (electron, "scripts/smoke.js"),
        14: ("/Applications/Other.app/Contents/MacOS/Electron", "."),
    }
    table = process_table.parse(
        "\n".join(f"{pid} 1 0.0 10 00:01 S {argv[0]}" for pid, argv in commands.items())
    )
    with monkeypatch.context() as patched:
        patched.setattr(process_table, "read", lambda: table)
        patched.setattr(procs, "invocation", lambda pid: procs.Invocation(commands[pid], {}))
        assert sky._sky_pids() == [11]


@pytest.mark.parametrize("window", [None, gate.Window("w", datetime.max)])
def test_the_gate_locks_when_a_kept_sky_ends(
    monkeypatch: pytest.MonkeyPatch, window: gate.Window | None
) -> None:
    locks: list[str] = []
    update_state("sky_keep_open", True)
    monkeypatch.setattr(sky, "_stay_while_open", lambda: update_state("sky_keep_open", None))
    monkeypatch.setattr(gate, "current_window", lambda: window)
    monkeypatch.setattr(actions, "lock", lambda: locks.append("locked"))
    sky.keep_open()
    assert locks == ([] if window is None else ["locked"])


def test_uninstall_turns_sky_off_first(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse() -> None:
        raise sky.SkyError("Sky did not stop.")

    update_state("sky_keep_open", True)
    monkeypatch.setattr(sky, "turn_off", refuse)
    with pytest.raises(lifecycle.UninstallRefused) as refused:
        lifecycle.uninstall(lifecycle.uninstall_plan())
    assert refused.value.error == "sky_running"


def _line(panel: HarvisPanel) -> str:
    return str(panel.query_one("#sky-state", Static).render())


@pytest.mark.anyio
async def test_the_switch_shows_the_processes_not_the_choice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    states = [SkyState(is_open=False, is_kept_open=False)]
    monkeypatch.setattr(sky, "sky_state", lambda: states[-1])
    monkeypatch.setattr(HarvisPanel, "READ_SECONDS", 0.05)
    update_state("sky_keep_open", True)
    shell: App[None] = App()
    async with shell.run_test():
        panel = HarvisPanel()
        await shell.push_screen(panel)
        switch = panel.query_one("#sky", Switch)
        await settle_until(shell, lambda: not switch.disabled)
        assert not switch.value
        assert _line(panel) == "Sky is off."
        for state, words in (
            (SkyState(is_open=False, is_kept_open=True), "not open yet"),
            (SkyState(is_open=True, is_kept_open=True), "opens it again"),
            (SkyState(is_open=True, is_kept_open=False), "off and on"),
        ):
            states.append(state)
            await settle_until(shell, lambda words=words: words in _line(panel))  # type: ignore[misc]
            assert switch.value


@pytest.mark.anyio
async def test_a_click_turns_sky_on_then_off(monkeypatch: pytest.MonkeyPatch) -> None:
    states = [SkyState(is_open=False, is_kept_open=False)]
    monkeypatch.setattr(sky, "sky_state", lambda: states[-1])
    monkeypatch.setattr(sky, "turn_on", lambda: states.append(SkyState(True, True)))
    monkeypatch.setattr(sky, "turn_off", lambda: states.append(SkyState(False, False)))
    shell: App[None] = App()
    async with shell.run_test() as pilot:
        panel = HarvisPanel()
        await shell.push_screen(panel)
        switch = panel.query_one("#sky", Switch)
        for on in (True, False):
            await settle_until(shell, lambda: not switch.disabled)
            await pilot.click("#sky")
            await settle_until(shell, lambda on=on: states[-1].on is on)  # type: ignore[misc]
            await settle_until(shell, lambda: not switch.disabled)
            assert switch.value is on


@pytest.mark.anyio
async def test_a_failed_start_says_why_and_shows_off(monkeypatch: pytest.MonkeyPatch) -> None:
    said: list[str] = []
    shell: App[None] = App()
    monkeypatch.setattr(shell, "notify", lambda message, **_: said.append(message))
    async with shell.run_test() as pilot:
        panel = HarvisPanel()
        await shell.push_screen(panel)
        switch = panel.query_one("#sky", Switch)
        await settle_until(shell, lambda: not switch.disabled)
        await pilot.click("#sky")
        await settle_until(shell, lambda: bool(said) and not switch.disabled)
        assert "sky.path" in said[0]
        assert not switch.value


@pytest.mark.anyio
@pytest.mark.parametrize("choice", [True, None])
async def test_the_fleet_panel_keeps_the_choice_when_it_starts_again(
    monkeypatch: pytest.MonkeyPatch, choice: bool | None
) -> None:
    resumed: list[str] = []
    monkeypatch.setattr(sky, "resume", lambda: resumed.append("resumed"))
    update_state("sky_keep_open", choice)
    app = FleetApp(refresh_seconds=3600, doctor=lambda: [], accounts=None)
    async with app.run_test() as pilot:
        if choice:
            await settle_until(app, lambda: bool(resumed))
        await pilot.pause()
    assert resumed == (["resumed"] if choice else [])


def test_missing_npm_stops_retries_and_explains_off(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from aisquare.cli.ui.app import _sky_line

    update_state("sky_keep_open", True)
    folder = Mock(return_value=Path.cwd())
    monkeypatch.setattr(sky, "sky_folder", folder)
    monkeypatch.setenv("PATH", "")
    start = Mock(side_effect=FileNotFoundError("Missing executable"))
    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(sky, "_happens", lambda condition, seconds: False)
    sky.keep_open()
    assert folder.call_count == 3
    start.assert_not_called()
    assert not sky.wants_sky()
    assert _sky_line(sky.sky_state()) == "Sky is off. Cannot find npm. Install Node.js."


def test_retry_limit_saves_failure_and_off_together(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    update_state("sky_keep_open", True)
    write = Mock(wraps=atomic.write_replacing)
    monkeypatch.setattr(state_file, "write_replacing", write)
    monkeypatch.setattr(sky, "_stay_while_open", lambda: "Start failed.")
    monkeypatch.setattr(sky, "_happens", lambda condition, seconds: False)
    sky.keep_open()
    write.assert_called_once()
    assert not sky.wants_sky()
    assert sky.sky_state().failure == "Start failed."


@posix_only
def test_resume_ignores_another_status_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    import fcntl

    started: list[bool] = []
    monkeypatch.setattr(sky, "_start_keeper", lambda: started.append(True))
    update_state("sky_keep_open", True)
    sky._keeper_lock_path().parent.mkdir(parents=True)
    reader = open_lock_file(sky._keeper_lock_path())
    try:
        fcntl.flock(reader, fcntl.LOCK_SH | fcntl.LOCK_NB)
        sky.resume()
        assert started == [True]
    finally:
        os.close(reader)


@posix_only
def test_off_bounds_wait_for_hung_npm(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    npm = Mock(pid=42)
    npm.poll.return_value = None
    npm.wait.side_effect = [subprocess.TimeoutExpired("npm", 1), -9]
    signals = Mock()
    choices = iter([True, False])
    monkeypatch.setattr(sky, "wants_sky", lambda: next(choices))
    monkeypatch.setattr(sky, "launch_sky", lambda: npm)
    monkeypatch.setattr(os, "killpg", signals)
    sky._stay_while_open()
    signals.assert_called_with(42, signal.SIGKILL)
    assert all(call.kwargs["timeout"] > 0 for call in npm.wait.call_args_list)


@posix_only
def test_off_spares_other_members_of_a_shared_group(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(sky, "_sky_pids", lambda: [42])
    monkeypatch.setattr(os, "getpgid", lambda pid: 99)
    monkeypatch.setattr(os, "killpg", lambda group, number: pytest.fail("shared group"))
    monkeypatch.setattr(os, "kill", lambda pid, number: sent.append((pid, number)))
    sky._signal_sky(signal.SIGTERM)
    assert sent == [(42, signal.SIGTERM)]


@posix_only
def test_keeper_needs_no_pid_or_writable_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    path = sky._keeper_lock_path()
    path.parent.mkdir(parents=True)
    path.touch()
    observed: list[bool] = []
    monkeypatch.setattr(sky, "open_lock_file", lambda path, **kw: os.open(path, os.O_RDONLY))
    monkeypatch.setattr(procs, "invocation", lambda pid: None)
    monkeypatch.setattr(sky, "_restart_until_off", lambda: observed.append(sky._keeper_runs()))
    sky.keep_open()
    assert observed == [True]


@posix_only
def test_off_stops_child_after_npm_exits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    npm = tmp_path / "npm"
    npm.write_text("#!/bin/sh\ntrap '' TERM\nsleep 30 &\necho $! > child.pid\n")
    npm.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(sky, "sky_folder", lambda: tmp_path)
    process = sky.launch_sky()
    process.wait(timeout=5)
    child = int((tmp_path / "child.pid").read_text())
    try:
        assert os.getpgid(child) == process.pid
        monkeypatch.setattr(sky, "launch_sky", lambda: process)
        monkeypatch.setattr(sky, "_KILL_SECONDS", 0.3)
        sky._stay_while_open()
        _until(lambda: not procs.alive(child), seconds=2)
    finally:
        if procs.alive(child):
            os.kill(child, signal.SIGKILL)
