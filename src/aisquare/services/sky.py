"""Start the local AISquare Sky app."""

import contextlib
import os
import signal
import subprocess
import sys
from pathlib import Path

from aisquare.core.config import load_config


def launch_sky(task: Path | None = None, *, captain: bool = False) -> subprocess.Popen[bytes]:
    """Open Sky with an optional local task."""
    location = load_config().sky.path
    if not location or not Path(location).expanduser().is_absolute():
        raise FileNotFoundError("Set sky.path to the absolute path of the Sky folder.")
    folder = Path(location).expanduser()
    if not (folder / "app/main.js").is_file():
        raise FileNotFoundError(f"Cannot find AISquare Sky in {folder}")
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
