"""Where a card can go, each on the person's own click and no other way.

rlx opens a page with the words in it and puts the picture where a paste finds it. The person
pastes, and the person posts: no network has a link that carries a picture from this machine, and
rlx signs in to none.

- **X** (``x.com/intent/tweet?text=``): its link is documented, so the words are there when it
  opens. The picture is on the clipboard.
- **LinkedIn** (``linkedin.com/feed/?shareActive=true&text=``): its link is not documented and may
  stop filling the words in any day. The picture is on the clipboard, and what is said next names
  *Copy words* for that day.
- **Instagram story**: no page of Instagram's takes a story from a browser. The story-size picture
  is saved, the words are copied and Instagram opens; the story is added on the phone, once the
  person has sent the picture there their own way. (A QR code cannot hold a picture, and one that
  links to it needs a server the phone can reach, so there is none.)

Anywhere else, a group chat among them: *Copy picture* and *Save picture*.

Where the picture cannot be put on the clipboard (over SSH, or with no tool that can), the words
are copied and the picture is saved instead, and that is said. Off the UI thread, all but
:func:`composer_link`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from aisquare.core import atomic, clipboard, folders, paths
from aisquare.services.share import words
from aisquare.services.share.card import Shape
from aisquare.services.share.highlight import Highlight
from aisquare.services.share.words import Network


@dataclass(frozen=True)
class NetworkPlace:
    """One place: what the app calls it, the page it opens, and the picture's shape there."""

    name: str
    page: str
    takes_words: bool
    """The page's address ends where the words go."""
    shape: Shape
    limit: int
    """The most characters a post holds."""
    how: str
    """What the click does and what is theirs to do, said before it."""
    next_step: str
    """What is left for the person once the click has done its part."""


NETWORKS: dict[Network, NetworkPlace] = {
    "linkedin": NetworkPlace(
        "LinkedIn",
        "https://www.linkedin.com/feed/?shareActive=true&text=",
        True,
        "portrait",
        3000,
        "rlx opens LinkedIn. You paste the picture, and you post.",
        "LinkedIn is open and the picture is copied. Paste it in, then post. If your words are not "
        "there, Copy words brings them.",
    ),
    "x": NetworkPlace(
        "X",
        "https://x.com/intent/tweet?text=",
        True,
        "portrait",
        280,
        "rlx opens X with your words. You paste the picture, and you post.",
        "X is open with your words and the picture is copied. Paste it in, then post.",
    ),
    "instagram": NetworkPlace(
        "Instagram story",
        "https://www.instagram.com/",
        False,
        "story",
        2200,
        "rlx saves the picture and opens Instagram. A story is added from your phone.",
        "Your words are copied. Send the picture to your phone, then add it to your story there.",
    ),
}


def composer_link(network: Network, text: str) -> str:
    """The address ``network`` opens at, with ``text`` in it where its page takes words."""
    place = NETWORKS[network]
    return place.page + quote(text, safe="") if place.takes_words else place.page


def weight(network: Network, text: str) -> int:
    """How long ``network`` counts ``text``."""
    return words.x_weight(text) if network == "x" else len(text)


def left(network: Network, text: str) -> int:
    """How many characters are left; below 0, how many too many."""
    return NETWORKS[network].limit - weight(network, text)


OPEN_WAIT = 5.0
"""Seconds the browser's launch gets before a command that asked for it may end."""


def _open_page(url: str) -> bool:
    from aisquare.core import browser

    return browser.open_url(url, needs_terminal=False, wait=OPEN_WAIT)


_open_url: Callable[[str], bool] = _open_page
"""How a page is opened: ``core.browser.open_url``. Tests replace it with a recorder: no test
opens a browser."""


def open_composer(network: Network, text: str) -> bool:
    """Open ``network``'s page; ``False`` where no browser can be opened from here."""
    try:
        return _open_url(composer_link(network, text))
    except Exception:
        return False


# --- the picture ----------------------------------------------------------------------------


def picture_name(week: Highlight, shape: Shape) -> str:
    """``rlx-2026-W50-portrait.png``: the period and the shape, nothing of the work."""
    return f"rlx-{week.key}-{shape}.png"


def save_picture(png: bytes, name: str, folder: Path | None = None) -> Path:
    """Write the picture as ``name`` in ``folder`` (the person's Downloads, ``core.folders``), with
    a number after it when that name is taken: never over another file. Raises ``OSError`` when it
    cannot be written."""
    where = folders.downloads_dir() if folder is None else folder
    where.mkdir(parents=True, exist_ok=True)
    stem, dot, ending = name.rpartition(".")
    target, number = where / name, 2
    while True:
        try:
            file = target.open("xb")  # made here or not at all: two saves at once are two files
            break
        except FileExistsError:
            target, number = where / f"{stem}-{number}{dot}{ending}", number + 1
    try:
        with file:
            file.write(png)
    except OSError:
        target.unlink(missing_ok=True)  # a full disk: no half of a picture is left
        raise
    return target


def copy_picture(png: bytes, name: str) -> bool:
    """Put the picture on this machine's clipboard: whether it is there. Not over SSH, where the
    clipboard would be the wrong machine's."""
    kept = paths.share_dir() / name
    try:
        kept.parent.mkdir(parents=True, exist_ok=True)
        atomic.write_replacing(kept, png, durable=False)
    except OSError:
        return False
    return clipboard.write_picture(kept, png)


# --- one click, whole -------------------------------------------------------------------------


@dataclass(frozen=True)
class Opened:
    """What one click did, for whoever says it."""

    opened: bool
    copied: bool
    """The picture is on the clipboard."""
    saved: Path | None = None
    """Where the picture was saved, when it was."""
    words_wanted: bool = False
    """The words should go on the clipboard too: it has no picture on it."""

    def said(self, network: Network) -> str:
        """What happened and what is left to do, in plain words."""
        place = NETWORKS[network]
        kept = f" It is saved at {folders.as_read(self.saved)}." if self.saved is not None else ""
        if not self.opened:
            return f"No browser can be opened from here. Your words are copied.{kept}"
        if network == "instagram" or self.copied:
            return place.next_step + (kept if network == "instagram" else "")
        return f"{place.name} is open with your words, copied too.{kept} Add it, then post."


def take_to(network: Network, text: str, png: bytes, name: str) -> Opened:
    """One click on ``network``: the picture copied (saved for a story, or where it cannot be
    copied), then the page opened with ``text``. ``words_wanted`` says whether the caller should
    copy the words, which the app does its own way. Raises ``OSError`` when a picture that has to
    be saved cannot be."""
    copied = network != "instagram" and copy_picture(png, name)
    saved = None if copied else save_picture(png, name)
    opened = open_composer(network, text)
    return Opened(opened, copied, saved, words_wanted=not copied or not opened)
