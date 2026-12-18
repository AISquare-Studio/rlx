"""The person's own folders, and showing them a file there.

:func:`downloads_dir` is where a picture they asked to keep goes: the folder their browser and
everything else on the machine call Downloads, which is not always ``~/Downloads``.

- **macOS**: ``~/Downloads`` (Finder shows it translated; on disk it is this).
- **Linux**: ``XDG_DOWNLOAD_DIR`` as ``user-dirs.dirs`` names it, where a desktop in another
  language keeps it (``~/Téléchargements``); else ``~/Downloads``. A line that names the home itself
  is xdg-user-dirs' way of saying there is no such folder, and everything else on that desktop
  then saves in the home: so does this.
- **Windows**: the Downloads known folder, which a person may have moved to another drive or into
  OneDrive; else ``~/Downloads``.

:func:`show_in_folder` opens the file manager on a file: Finder and Explorer with it selected, a
Linux desktop on its folder. Never on a remote session, where the window would open on a machine
nobody is looking at. Off the UI thread only.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from aisquare.core.browser import REMOTE_MARKERS


def as_read(file: Path) -> str:
    """``file`` as a person reads it: from their home on."""
    try:
        return str(Path("~") / file.relative_to(Path.home()))
    except ValueError:
        return str(file)


SHOW_SECONDS = 8.0
"""How long the file manager's own command gets to take the file."""

_XDG_LINE = re.compile(r'^\s*XDG_DOWNLOAD_DIR\s*=\s*"((?:[^"\\]|\\.)*)"', re.MULTILINE)

_DOWNLOADS_ID = "374DE290-123F-4565-9164-39C4925E467B"
"""``FOLDERID_Downloads``."""


def xdg_downloads(home: Path, env: Mapping[str, str]) -> Path | None:
    """The folder ``user-dirs.dirs`` names for downloads, as its own format writes it: an absolute
    path, or one from ``$HOME``. ``None`` with no such file or line."""
    config = env.get("XDG_CONFIG_HOME", "")
    base = Path(config) if config and Path(config).is_absolute() else home / ".config"
    try:
        text = (base / "user-dirs.dirs").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = _XDG_LINE.findall(text)
    if not lines:
        return None
    value = re.sub(r"\\(.)", r"\1", lines[-1])
    if value == "$HOME" or value.startswith("$HOME/"):
        return home / value.removeprefix("$HOME").lstrip("/")
    return Path(value) if value.startswith("/") else None  # the format allows no other form


def _windows_downloads() -> Path | None:
    """The Downloads known folder, asked of the shell; ``None`` when it will not say."""
    if sys.platform != "win32":
        return None
    import ctypes
    import uuid
    from ctypes import wintypes

    class Guid(ctypes.Structure):
        _fields_ = (("bytes", ctypes.c_byte * 16),)

    wanted = Guid((ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(_DOWNLOADS_ID).bytes_le))
    found = wintypes.LPWSTR()
    try:
        said = ctypes.windll.shell32.SHGetKnownFolderPath(
            ctypes.byref(wanted), 0, None, ctypes.byref(found)
        )
        value = found.value if said == 0 else None
        ctypes.windll.ole32.CoTaskMemFree(found)
    except (AttributeError, OSError):
        return None
    return Path(value) if value else None


_known_folder: Callable[[], Path | None] = _windows_downloads
"""Windows' answer. Tests replace it."""


def downloads_dir(
    *, platform: str = sys.platform, home: Path | None = None, env: Mapping[str, str] | None = None
) -> Path:
    """Where the person's downloads go, whether or not the folder is there yet."""
    where = Path.home() if home is None else home
    named: Path | None = None
    if platform == "win32":
        named = _known_folder()
    elif platform != "darwin":
        named = xdg_downloads(where, os.environ if env is None else env)
    return where / "Downloads" if named is None else named


def show_command(file: Path, *, platform: str) -> tuple[str, ...] | str:
    """What shows ``file`` in this platform's file manager. Explorer reads its own command line,
    where a comma ends a path that is not in quotes (and no file there has a quote in its name)."""
    if platform == "darwin":
        return ("open", "-R", str(file))
    if platform == "win32":
        return f'explorer /select,"{file}"'
    return ("xdg-open", str(file.parent))


def _run_show(argv: tuple[str, ...] | str) -> bool:
    try:
        done = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=SHOW_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    # Explorer answers 1 whether or not it showed the file.
    return done.returncode == 0 or isinstance(argv, str)


_show: Callable[[tuple[str, ...] | str], bool] = _run_show
"""How the file manager is asked. Tests replace it: no test opens a window."""


def can_show(env: Mapping[str, str] | None = None, *, platform: str = sys.platform) -> bool:
    """Whether a file manager opened from here would be in front of the person."""
    seen = os.environ if env is None else env
    if any(seen.get(marker) for marker in REMOTE_MARKERS):
        return False
    return platform in ("darwin", "win32") or bool(
        seen.get("DISPLAY") or seen.get("WAYLAND_DISPLAY")
    )


def show_in_folder(file: Path) -> bool:
    """Show ``file`` in the file manager; whether one was asked."""
    return can_show() and _show(show_command(file, platform=sys.platform))
