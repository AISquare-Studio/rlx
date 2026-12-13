"""Where a post goes, each on the person's click and no other way.

No network documents a link that carries a picture from this machine, so one click does what one
can: the network's own composer opens with the words in it, and the clipboard holds what it still
needs.

- **X** (``x.com/intent/tweet?text=``) documents its link, so the words arrive by themselves and
  the picture goes on the clipboard: paste it, then post.
- **LinkedIn** (``linkedin.com/feed/?shareActive=true&text=``) does not: its link may stop filling
  the words in any day. So the words go on the clipboard too, and the picture follows by *Copy
  picture*.
- **Instagram** and **TikTok** have no composer a link can open: the words are copied, the picture
  saved, and the post is made on the phone.

:func:`copy_picture` puts the PNG itself on this machine's clipboard (``core.clipboard``), off the
UI thread; over SSH, or with no tool that can, it says so and the person saves it instead.
:func:`save_picture` writes it to the Downloads folder, never over another file.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from aisquare.core import atomic, clipboard, paths
from aisquare.services.share import words
from aisquare.services.share.card import Shape
from aisquare.services.share.highlight import Highlight
from aisquare.services.share.words import Network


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
    carries_words: bool = False
    """Its link is documented to bring the words, so the clipboard is the picture's."""


NETWORKS: dict[Network, NetworkPlace] = {
    "linkedin": NetworkPlace(
        "LinkedIn", "https://www.linkedin.com/feed/?shareActive=true&text=", "portrait", 3000,
        "LinkedIn is open with your words. Now copy the picture, paste it in, and post.",
    ),
    "x": NetworkPlace(
        "X", "https://x.com/intent/tweet?text=", "portrait", 280,
        "Your words are in. Paste the picture, then post.",
        carries_words=True,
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


def words_first(network: Network) -> str:
    """What is left to do where the clipboard took the words: every network's way but X's, and
    X's where the picture could not be copied."""
    return f"{NETWORKS[network].name} is open with your words. Save the picture, add it, and post."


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


def copy_picture(png: bytes, name: str) -> bool:
    """Put the picture on this machine's clipboard: whether it is there. Not over SSH, where the
    clipboard would be the wrong machine's. Off the UI thread only."""
    kept = paths.share_dir() / name
    try:
        kept.parent.mkdir(parents=True, exist_ok=True)
        atomic.write_replacing(kept, png, durable=False)
    except OSError:
        return False
    return clipboard.write_picture(kept, png)
