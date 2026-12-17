"""Start the local AISquare Sky app, and keep it open while its switch is on.

A process of its own (``services.sky_keeper``) keeps Sky open, so Sky stays open when the
fleet panel closes. One keeper runs for each rlx home: it holds a lock for as long as it runs.
"""

import contextlib
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from aisquare.core import paths, process_table, procs, selfcli
from aisquare.core.config import load_config
from aisquare.core.locking import acquire, open_lock_file
from aisquare.core.spawn import untraced_env
from aisquare.core.state_file import modify_state, read_state, update_state

KEEPER_MODULE = "aisquare.services.sky_keeper"
_KEEP_OPEN_KEY = "sky_keep_open"
_POLL_SECONDS = 0.5
_KEEPER_START_SECONDS = 15.0
_HANDOVER_SECONDS = 10.0
_CLOSE_SECONDS = 8.0
_KILL_SECONDS = 3.0
_STEADY_SECONDS = 60.0
_MAX_QUICK_ENDS = 3


class SkyError(Exception):
    """Sky did not start or stop. The message says which."""


class SkyState(NamedTuple):
    """What the running processes say about Sky."""

    is_open: bool
    is_kept_open: bool
    failure: str | None = None

    @property
    def on(self) -> bool:
        """Whether the switch shows On."""
        return self.is_open or self.is_kept_open


def sky_folder() -> Path:
    """Return the Sky folder that ``sky.path`` names."""
    location = load_config().sky.path
    if not location or not Path(location).expanduser().is_absolute():
        raise FileNotFoundError("Set sky.path to the absolute path of the Sky folder.")
    folder = Path(location).expanduser()
    if not (folder / "app/main.js").is_file():
        raise FileNotFoundError(f"Cannot find AISquare Sky in {folder}")
    return folder


def launch_sky(task: Path | None = None, *, captain: bool = False) -> subprocess.Popen[bytes]:
    """Open Sky with an optional local task."""
    folder = sky_folder()
    args = ["npm", "start"]
    if task is not None:
        if not task.is_file():
            raise FileNotFoundError(f"Cannot find task file {task}")
        args.extend(["--", "--task", str(task.resolve())])
        if captain:
            args.append("--captain-task")
    return subprocess.Popen(
        args,
        cwd=folder,
        env=untraced_env(),
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def close_sky(process: subprocess.Popen[bytes]) -> None:
    """Stop Sky and every program it started, such as Electron and Whisper."""
    if sys.platform == "win32":
        process.terminate()
        return
    # Sky starts in its own session, so its process id is also its group id.
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)


def sky_state() -> SkyState:
    """Read from the running processes whether Sky is open and whether rlx keeps it open."""
    failure = read_state().get(_KEEP_OPEN_KEY)
    return SkyState(
        is_open=bool(_sky_pids()),
        is_kept_open=_keeper_runs(),
        failure=failure if isinstance(failure, str) else None,
    )


def turn_on() -> None:
    """Open Sky and keep it open. Save the choice."""
    sky_folder()
    update_state(_KEEP_OPEN_KEY, True)
    _start_keeper()
    if not _happens(_keeper_runs, _KEEPER_START_SECONDS):
        raise SkyError("rlx could not start Sky. Turn the switch on again.")


def turn_off() -> None:
    """Stop Sky, whoever opened it, and stop keeping it open. Save the choice."""
    update_state(_KEEP_OPEN_KEY, None)
    _signal_sky(signal.SIGTERM)
    if _happens(_is_off, _CLOSE_SECONDS):
        return
    _signal_sky(getattr(signal, "SIGKILL", signal.SIGTERM))
    if not _happens(_is_off, _KILL_SECONDS):
        raise SkyError("Sky did not stop. Turn the switch off again.")


def wants_sky() -> bool:
    """Whether the saved choice is On."""
    return read_state().get(_KEEP_OPEN_KEY) is True


def resume() -> None:
    """Keep Sky open again when the saved choice is On and no keeper runs."""
    if wants_sky() and not _keeper_runs():
        _start_keeper()


def keep_open() -> None:
    """Open Sky again each time it ends, until the switch is off. Run by the keeper process."""
    lock_path = _keeper_lock_path()
    lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = open_lock_file(lock_path)
    try:
        # The keeper of a switch turned off a moment ago can still be on its way out.
        acquire(lock, wait_s=_HANDOVER_SECONDS)
    except TimeoutError:
        os.close(lock)
        return
    try:
        _restart_until_off()
    finally:
        os.close(lock)


def _restart_until_off() -> None:
    from aisquare.services.captain import actions, gate

    quick_ends = 0
    while wants_sky():
        started = time.monotonic()
        failure = _stay_while_open()
        if gate.current_window() is not None:
            actions.lock()
        steady = time.monotonic() - started >= _STEADY_SECONDS
        quick_ends = 0 if steady else quick_ends + 1
        if quick_ends >= _MAX_QUICK_ENDS:
            break
        _happens(lambda: not wants_sky(), 2.0**quick_ends)
    else:
        return

    reason = failure or "Sky stopped three times in a row."
    modify_state(_KEEP_OPEN_KEY, lambda choice: reason if choice is True else choice)


def _stay_while_open() -> str | None:
    """Return when Sky ends or the switch is off."""
    # Sky allows one instance, so a second launch only ends at once.
    if pids := _sky_pids():
        while wants_sky() and any(procs.alive(pid) for pid in pids):
            time.sleep(_POLL_SECONDS)
        return None
    try:
        process = launch_sky()
    except FileNotFoundError as error:
        return "Cannot find npm. Install Node.js." if error.filename == "npm" else str(error)
    except OSError as error:
        return str(error)
    while True:
        ended = process.poll() is not None
        if not wants_sky():
            break
        if ended:
            return None
        time.sleep(_POLL_SECONDS)

    # npm can exit before the children in its private group.
    close_sky(process)
    deadline = time.monotonic() + _KILL_SECONDS
    try:
        process.wait(timeout=_KILL_SECONDS)
        if sys.platform == "win32" or procs.group_gone(process.pid, deadline):
            return None
    except subprocess.TimeoutExpired:
        pass
    with contextlib.suppress(ProcessLookupError, subprocess.TimeoutExpired):
        if sys.platform == "win32":
            process.kill()
        else:
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=_KILL_SECONDS)
    return None


def _sky_pids() -> list[int]:
    """Return the main process of each Sky that runs from ``sky.path``."""
    location = load_config().sky.path
    table = process_table.read() if location else None
    if table is None:
        return []
    electron = (Path(location).expanduser() / "node_modules/electron/dist").resolve()
    return [
        pid
        for pid, process in table.procs.items()
        if process.name.lower() == "electron" and _is_sky(pid, electron)
    ]


def _is_sky(pid: int, electron: Path) -> bool:
    started = procs.invocation(pid)
    if started is None or not started.argv:
        return False
    program, *arguments = started.argv
    # Sky's start script passes "." for the app. Its test scripts and Electron's helpers do not.
    return Path(program).is_relative_to(electron) and "." in arguments


def _signal_sky(number: int) -> None:
    if sys.platform == "win32":
        return
    for pid in _sky_pids():
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, number)


def _is_off() -> bool:
    return not sky_state().on


def _happens(condition: Callable[[], bool], seconds: float) -> bool:
    """Wait at most ``seconds`` for ``condition``. Return whether it came true."""
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(_POLL_SECONDS)
    return True


def _keeper_lock_path() -> Path:
    return paths.aisquare_home() / "sky" / "keeper.lock"


def _keeper_runs() -> bool:
    """Whether a live process holds the keeper's lock."""
    try:
        lock = open_lock_file(_keeper_lock_path(), create=False)
    except FileNotFoundError:
        return False
    try:
        if sys.platform == "win32":
            acquire(lock, wait_s=0)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except (BlockingIOError, TimeoutError):
        return True
    finally:
        os.close(lock)
    return False


def _start_keeper() -> None:
    subprocess.Popen(
        selfcli.argv_for([], module=KEEPER_MODULE),
        env=untraced_env(),
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
