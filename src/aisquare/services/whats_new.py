"""*What's new* (WN1): the few things worth knowing about a release, shown once after an update.

A release's notes are one small file in the package, ``assets/whats_new/<version>.toml``: a title
and one to five highlights (docs/whats-new.md says how to write one). A release without a file is
a normal release: nothing opens, and nothing is read but the folder's list of names. Nothing here
asks the network.

**When notes are due** (:func:`due`). The home remembers two things in the store's ``ui_state``:
the release that ran before this one, and since when this one does (``updates.BEFORE_KEY``,
written by the first start after an update), and the release that last showed its notes
(:data:`SEEN_KEY`). Notes are due when a file's version is newer than the last one shown (or, when
none ever was, than the release before) and no newer than the one that runs. So:

- a home that never ran another release, a fresh install, is told nothing: Welcome is for that;
- going back to an older release shows nothing, and coming forward again shows nothing twice;
- someone who skipped releases gets the newest notes, and the titles of the ones in between.

**Once per person and release** (:func:`claim`): the window that shows them first writes down that
it does, in one compare-and-set, so of two rlx windows opened together one shows them. Should
something come up in that moment, it gives them back (:func:`give_back`): not shown, not on record.
"""

from __future__ import annotations

import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from aisquare.core.store import store_session
from aisquare.core.version import __version__
from aisquare.models import FleetAgentStatus
from aisquare.services import first_run_mark, install_route, updates

FOLDER = Path(__file__).resolve().parents[1] / "assets" / "whats_new"
"""Where the package keeps the notes, a file a release. No folder at all: no release has any."""

SUFFIX = ".toml"

SEEN_KEY = "whats_new.seen"
"""``ui_state``: the release that ran when notes were last shown here."""

MOST_HIGHLIGHTS = 5
"""The most highlights a release has: what is read at a glance, and fits at 80x24."""


class NotesError(ValueError):
    """A notes file that cannot be read as one; the message says what is wrong with it."""


@dataclass(frozen=True)
class Highlight:
    """One thing worth knowing."""

    name: str
    text: str
    key: str | None = None
    """The key that opens it, as the app shows it (``Q``), or ``None``."""
    place: str | None = None
    """Where in the app it is (``your-week``), or ``None``. Never beside a key."""


@dataclass(frozen=True)
class Notes:
    """A release's notes: its file, read."""

    version: str
    title: str
    highlights: tuple[Highlight, ...]


@dataclass(frozen=True)
class News:
    """Notes to show, and what goes with them."""

    notes: Notes
    since: str | None = None
    """The release this home comes from; ``None`` when they are opened again by hand."""
    skipped: tuple[str, ...] = ()
    """The titles of the notes between ``since`` and these, newest first."""
    updated_at: datetime | None = None
    """When this release first ran here: an agent started before then runs as the last one did."""
    seen: str | None = None
    """What :data:`SEEN_KEY` held as they were found, for :func:`claim`."""


# --- the files ------------------------------------------------------------------------------


def versions(folder: Path | None = None) -> list[str]:
    """The releases that have notes in ``folder`` (the package's), newest first. A file whose name
    is no version is none."""
    try:
        names = [entry.name for entry in (folder or FOLDER).iterdir()]
    except OSError:
        return []
    found = [name.removesuffix(SUFFIX) for name in names if name.endswith(SUFFIX)]
    keyed = [(key, name) for name in found if (key := install_route.version_key(name)) is not None]
    return [name for _, name in sorted(keyed, reverse=True)]


def available(folder: Path | None = None) -> list[str]:
    """The releases with notes that the one running has, newest first: never one still to come."""
    return [
        version
        for version in versions(folder)
        if install_route.is_newer(version, __version__) is False
    ]


def read_notes(version: str, folder: Path | None = None) -> Notes:
    """``version``'s notes; :class:`NotesError` when its file does not read as notes."""
    return read_file((folder or FOLDER) / f"{version}{SUFFIX}")


def read_file(path: Path) -> Notes:
    """The notes in ``path``, named by their version."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # not there, not UTF-8, or no TOML
        raise NotesError(f"{path.name}: {exc}") from exc
    _only(path.name, data, {"title", "highlight"})
    listed = data.get("highlight")
    if not isinstance(listed, list) or not listed:
        raise NotesError(f"{path.name}: no [[highlight]]")
    return Notes(
        path.name.removesuffix(SUFFIX),
        _words(path.name, data, "title"),
        tuple(_highlight(f"{path.name}, highlight {at}", one) for at, one in enumerate(listed, 1)),
    )


def _highlight(where: str, data: object) -> Highlight:
    if not isinstance(data, dict):
        raise NotesError(f"{where}: not a [[highlight]] table")
    _only(where, data, {"name", "text", "key", "place"})
    if "key" in data and "place" in data:
        raise NotesError(f"{where}: a key or a place, not both")
    return Highlight(
        _words(where, data, "name"),
        _words(where, data, "text"),
        _words(where, data, "key") if "key" in data else None,
        _words(where, data, "place") if "place" in data else None,
    )


def _only(where: str, data: Mapping[str, Any], known: set[str]) -> None:
    unknown = sorted(set(data) - known)
    if unknown:
        raise NotesError(
            f"{where}: unknown {', '.join(unknown)} (known: {', '.join(sorted(known))})"
        )


def _words(where: str, data: Mapping[str, Any], field: str) -> str:
    """``field``'s words on one line, however the file breaks them."""
    value = data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise NotesError(f"{where}: no {field}")
    return " ".join(value.split())


# --- when they are due ----------------------------------------------------------------------


def due() -> News | None:
    """The notes this home has yet to be shown, or ``None``. Reads the store, so off the UI
    thread. Never raises: whatever cannot be read shows nothing."""
    have = available()
    if not have:
        return None
    try:
        with store_session() as store:
            if first_run_mark.is_pending(store):
                return None  # still on Welcome's first question
            seen = store.ui_state(SEEN_KEY)
            before = updates.release_before(store)
    except Exception:
        return None
    since = seen if seen is not None else (before.version if before is not None else None)
    if since is None:
        return None  # no release before this one on record: a fresh install
    news = [version for version in have if install_route.is_newer(version, since) is True]
    read = [notes for version in news if (notes := _read_or_none(version)) is not None]
    if not read:
        return None
    return News(
        read[0],
        since=since,
        skipped=tuple(notes.title for notes in read[1:]),
        updated_at=None if before is None else before.at,
        seen=seen,
    )


def again() -> News | None:
    """The newest notes this release has, to look at again; ``None`` when it has none."""
    notes = next((n for version in available() if (n := _read_or_none(version)) is not None), None)
    if notes is None:
        return None
    try:
        with store_session() as store:
            before = updates.release_before(store)
    except Exception:
        before = None
    return News(notes, updated_at=None if before is None else before.at)


def _read_or_none(version: str) -> Notes | None:
    try:
        return read_notes(version)
    except NotesError:  # the package's own files are checked by its tests
        return None


def claim(news: News) -> bool:
    """Write down that this window shows ``news``; whether it is the one that does. Of two that
    ask, one is told yes."""
    try:
        with store_session() as store:
            return store.replace_ui_state(SEEN_KEY, news.seen, __version__)
    except Exception:
        return False


def give_back(news: News) -> None:
    """Undo :func:`claim`: they were not shown after all, so the next start may."""
    try:
        with store_session() as store:
            store.replace_ui_state(SEEN_KEY, __version__, news.seen)
    except Exception:
        return


def from_before(news: News, agents: Iterable[FleetAgentStatus]) -> bool:
    """Whether an agent of ``agents`` runs that was started before this release first ran here:
    it goes on as the last release started it, until it is restarted."""
    from aisquare.services.fleet import PROCESS_STATES

    at = news.updated_at
    return at is not None and any(
        status.state in PROCESS_STATES and status.agent.created_at < at for status in agents
    )
