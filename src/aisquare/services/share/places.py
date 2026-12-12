"""Where a post goes, each on the person's click and no other way.

No network documents a link that carries a picture from this machine, so one click does what one
can: the words go on the clipboard, the network's own composer opens with them in it, and the
picture follows by *Copy picture* and a paste. The words are copied whatever the link says: a
composer's link may stop filling them in any day, and then they are one paste away.

- **LinkedIn** (``linkedin.com/feed/?shareActive=true&text=``) and **X**
  (``x.com/intent/tweet?text=``, the documented one) open a composer.
- **Instagram** and **TikTok** have no composer a link can open: the words are copied, the picture
  saved, and the post is made on the phone.

:func:`copy_picture` puts the PNG itself on this machine's clipboard with the platform's own tool
(``osascript``, PowerShell, ``wl-copy``, ``xclip``), off the UI thread; over SSH, or with no such
tool, it says so and the person saves it instead. :func:`save_picture` writes it to the Downloads
folder, never over another file.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from aisquare.core import atomic, clipboard, paths
from aisquare.services.share import words
from aisquare.services.share.card import Shape
from aisquare.services.share.highlight import Highlight
from aisquare.services.share.words import Network

COPY_SECONDS = 8.0
"""How long the platform's tool gets to take the picture."""


@dataclass(frozen=True)
class NetworkPlace:
    """One network: what the app calls it, its composer's link, the picture's shape there."""

    name: str
    composer: str | None
    """The link its words are added to; ``None`` where none exists."""
    shape: Shape
    limit: int
    """The most characters a post holds."""
    next_step: str
    """What is left to do once the click has done its part."""


NETWORKS: dict[Network, NetworkPlace] = {
    "linkedin": NetworkPlace(
        "LinkedIn", "https://www.linkedin.com/feed/?shareActive=true&text=", "portrait", 3000,
        "LinkedIn is open with your words. Now copy the picture, paste it in, and post.",
    ),
    "x": NetworkPlace(
        "X", "https://x.com/intent/tweet?text=", "portrait", 280,
        "X is open with your words. Now copy the picture, paste it in, and post.",
    ),
    "instagram": NetworkPlace(
        "Instagram", None, "portrait", 2200,
        "Your words are copied and the picture is saved. Post it from your phone.",
    ),
    "tiktok": NetworkPlace(
        "TikTok", None, "story", 2200,
        "Your words are copied and the picture is saved. Post it as a photo from your phone.",
    ),
}  # fmt: skip


def composer_link(network: Network, text: str) -> str | None:
    """The address that opens ``network``'s composer with ``text`` in it; ``None`` for one that
    has no such address."""
    place = NETWORKS[network]
    return None if place.composer is None else place.composer + quote(text, safe="")


def weight(network: Network, text: str) -> int:
    """How long ``network`` counts ``text``."""
    return words.x_weight(text) if network == "x" else len(text)


def left(network: Network, text: str) -> int:
    """How many characters are left; below 0, how many too many."""
    return NETWORKS[network].limit - weight(network, text)


def _open_page(url: str) -> bool:
    from aisquare.core import browser

    return browser.open_url(url)


_open_url: Callable[[str], bool] = _open_page
"""How a composer is opened: ``core.browser.open_url``. Tests replace it with a recorder: no test
opens a browser."""


def open_composer(network: Network, text: str) -> bool:
    """Open ``network``'s composer with ``text``; ``False`` where it has none, or no browser can
    be opened from here."""
    link = composer_link(network, text)
    if link is None:
        return False
    try:
        return _open_url(link)
    except Exception:
        return False


# --- the picture ----------------------------------------------------------------------------


def picture_name(week: Highlight, shape: Shape) -> str:
    """``rlx-2026-W50-portrait.png``: the period and the shape, nothing of the work."""
    return f"rlx-{week.key}-{shape}.png"


def downloads() -> Path:
    """The person's Downloads folder; the share folder in rlx's home where there is none."""
    folder = Path.home() / "Downloads"
    return folder if folder.is_dir() else paths.share_dir()


def save_picture(png: bytes, name: str, folder: Path | None = None) -> Path:
    """Write the picture as ``name`` in ``folder`` (:func:`downloads`), with a number after it
    when that name is taken. Raises ``OSError`` when it cannot be written."""
    where = downloads() if folder is None else folder
    where.mkdir(parents=True, exist_ok=True)
    stem, dot, ending = name.rpartition(".")
    target, number = where / name, 2
    while target.exists():
        target, number = where / f"{stem}-{number}{dot}{ending}", number + 1
    atomic.write_replacing(target, png, durable=False)
    return target


def _run_copy(argv: Sequence[str], png: bytes | None) -> bool:
    try:
        done = subprocess.run(
            list(argv), input=png, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=COPY_SECONDS, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


_copy: Callable[[Sequence[str], bytes | None], bool] = _run_copy
"""How the platform's tool is run. Tests replace it: no test writes the clipboard."""

_APPLE = (
    "on run argv",
    "set the clipboard to (read (POSIX file (item 1 of argv)) as «class PNGf»)",
    "end run",
)
_WINDOWS = (
    "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
    "$picture = [System.Drawing.Image]::FromFile($args[0]); "
    "[System.Windows.Forms.Clipboard]::SetImage($picture)"
)


def copy_command(
    picture: Path,
    *,
    platform: str,
    env: Mapping[str, str],
    which: Callable[[str], str | None] = shutil.which,
) -> tuple[tuple[str, ...], bool] | None:
    """What puts ``picture`` on the clipboard here, and whether it reads the PNG on its stdin;
    ``None`` when nothing here can."""
    if platform == "darwin":
        lines = [part for line in _APPLE for part in ("-e", line)]
        return ("osascript", *lines, str(picture)), False
    if platform == "win32":
        shell = which("powershell") or "powershell"
        command = f"& {{ {_WINDOWS} }} '{str(picture).replace(chr(39), chr(39) * 2)}'"
        return (shell, "-NoProfile", "-STA", "-Command", command), False
    if env.get("WAYLAND_DISPLAY") and which("wl-copy"):
        return ("wl-copy", "--type", "image/png"), True
    if env.get("DISPLAY") and which("xclip"):
        return ("xclip", "-selection", "clipboard", "-t", "image/png", "-i", str(picture)), False
    return None


def copy_picture(png: bytes, name: str) -> bool:
    """Put the picture on this machine's clipboard: whether it is there. Not over SSH, where the
    clipboard would be the wrong machine's. Off the UI thread only."""
    if clipboard.session_is_remote(os.environ):
        return False
    kept = paths.share_dir() / name
    try:
        kept.parent.mkdir(parents=True, exist_ok=True)
        atomic.write_replacing(kept, png, durable=False)
    except OSError:
        return False
    command = copy_command(kept, platform=sys.platform, env=os.environ)
    if command is None:
        return False
    argv, piped = command
    return _copy(argv, png if piped else None)
